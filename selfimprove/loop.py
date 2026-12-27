"""Self-improvement supervisor for Income Desk.

Runs the research worker and dashboard as child processes and, between research runs,
drives improvement cycles with the Codex CLI:

  evaluate & plan → independent critique → implement (adjusted plan) + tests
  → automatic verification → known-answer check against the old version (proven or dropped)
  → deploy (commit, tag, push, restart) → release review of the first live run

A change to how the agent researches ships only when paired results on fresh cases with
known answers show that it helps (gate.py, fullbench.py). "Not proven" keeps the old
version. Repairs and simplifications must be no worse than the last proven version, so
small losses cannot add up. After several unproven cycles the loop turns to removing text
that earns nothing.

Before every cycle a health check asks whether the last cycle and the latest research run
worked. A new problem triggers a repair cycle (fixed once; a failed repair is escalated
to the owner). Verification failures get one implementer fix pass; usage limits and
timeouts pause and resume the cycle; a post-deploy smoke test rolls back a broken
release immediately. This package is protected: improvement agents may not modify it.
"""

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import random
import re
import shutil
import signal
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from urllib import request
from urllib.error import URLError

from selfimprove import cases, fullbench, gate, guard, outcomes, scorecard
from selfimprove.guard import backend_is_codex, path_allowed  # protected rules

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / 'data'
DB_PATH = DATA / 'agent.sqlite3'
CYCLES = DATA / 'cycles'
WORKTREES = ROOT / '.worktrees'
PROMPTS = Path(__file__).parent / 'prompts'
VERSION_FILE = ROOT / 'src' / 'income_agent' / '__init__.py'

SETTINGS = dict(
    max_cycles_per_day=int(os.environ.get('IMPROVER_MAX_CYCLES_PER_DAY', 3)),
    min_minutes_between_cycles=int(os.environ.get('IMPROVER_MIN_MINUTES', 60)),
    review_timeout_hours=float(os.environ.get('IMPROVER_REVIEW_TIMEOUT_HOURS', 8)),
    poll_seconds=30,
    github_remote='origin',
)
UPDATE_STATE = DATA / 'supervisor_update.json'  # read by the protected launcher
TIMEOUTS = {'plan': 2700, 'critique': 2100, 'implement': 3600, 'fix': 2400, 'review': 2100}
REQUESTS = DATA / 'owner-requests.md'  # owner's improvement requests (`./agent request`), outside git
LEDGER = DATA / 'eval' / 'ledger.jsonl'  # results on the public case families, for planners
IDLE_HOURS = 8  # without a new researched idea, start a cycle after this long anyway
# Failures worth waiting out and resuming rather than repairing.
TRANSIENT = re.compile(r'hit your .*limit|usage limit|rate.?limit|overloaded|\b529\b|timed out|'
                       r'connection (reset|refused|error)|network|quota|out of (credits|extra usage)|'
                       r'stream disconnected', re.I)
TRANSIENT_RETRY_MINUTES = 30
REPAIR_GAP_MINUTES = 15
SMOKE_SECONDS = 180


IMPROVE_MODE = """MODE: improvement. First read {cycle_dir}/health.md. If it lists problems
(a failed cycle, failed/blocked/stuck research tasks, a stale worker, crashes), the
improvement you choose MUST fix the most serious one's root cause; only when it reports
no problems are you free to pick the most valuable research or analysis improvement."""
DISCOVERY_FOCUS = 'focus:discovery'  # improvements.trigger of a discovery-focused improvement cycle
SIMPLIFY_FOCUS = 'focus:simplify'
STALLED_AFTER = 2  # unproven cycles in a row before one cycle removes text instead
SIMPLIFY_MODE = """MODE: improvement, focus SIMPLIFY. First read {cycle_dir}/health.md; a listed problem
comes first. Recent additions did not prove useful, and every research prompt has grown for
weeks. REMOVE or merge instructions in src/income_agent/research.py (and the rule modules it
uses) that no measured result supports: special cases for one product, repeated or
conflicting rules, formats nothing reads. Keep the evidence and honesty rules. The change
must shrink the prompts by at least 5% and is shipped only if quality on known-answer cases
stays within a small margin of the last proven version. Add no new rules."""
DISCOVERY_EVERY = 3  # one improvement cycle in this many focuses on how ideas are found
DISCOVERY_MODE = """MODE: improvement, focus DISCOVERY (how the agent finds ideas). First read
{cycle_dir}/health.md. If it lists problems (a failed cycle, failed/blocked/stuck research
tasks, a stale worker, crashes), the improvement you choose MUST fix the most serious one's
root cause. Otherwise improve idea DISCOVERY, not the analysis of one idea: read
{cycle_dir}/discovery.md (recent discovery runs, what they added, the category/risk mix,
crowded and thin areas, research verdicts of discovered ideas, the sources ideas came from),
config/agent.toml [discovery] and income_agent.research.discovery_prompt / Worker.discover.
run.md is background only in this mode.
Discovery must be open-minded: the themes, seed ideas and queries are starting points, not
limits. Ask where good monthly/quarterly income ideas actually originate that the agent
never looks (other countries and exchanges, regulator and exchange listings, filings, fund
and issuer pages, practitioner communities, niche asset classes, business-like income),
why most discovered ideas end as "avoid", what is repeated or missing, and how ideas are
ranked before research. Choose the single most valuable change to HOW IDEAS ARE FOUND OR
SELECTED (prompt, sources, queries/feeds, themes, dedupe, ranking, exploration of new
areas), keeping the evidence and honest-scoring rules. Acceptance criteria must be
observable in the next discovery run(s)."""
REPAIR_MODE = """MODE: repair. The supervisor's health check found that something did not work:
{trigger}. Read {cycle_dir}/health.md and the files it points to (earlier cycle folders
under data/cycles/, data/worker.log, the run and history files). Find the root cause and
plan the smallest change that fixes it and keeps it fixed (add a regression test). If the
failed item was an improvement cycle whose plan was sound, deliver that improvement
properly this time and avoid the mistake that made it fail."""


class VerifyError(RuntimeError):
    """The implementation broke a deploy rule; the implementer gets one chance to fix it."""

IMPROVEMENTS_SCHEMA = """
    CREATE TABLE IF NOT EXISTS improvements (
        id INTEGER PRIMARY KEY, version TEXT NOT NULL DEFAULT '', base_version TEXT NOT NULL DEFAULT '',
        status TEXT NOT NULL, step TEXT NOT NULL DEFAULT '', headline TEXT NOT NULL DEFAULT '',
        summary TEXT NOT NULL DEFAULT '', changes TEXT NOT NULL DEFAULT '[]',
        expected_effect TEXT NOT NULL DEFAULT '', evaluated_idea_id INTEGER, review_idea_id INTEGER,
        plan TEXT NOT NULL DEFAULT '', critique TEXT NOT NULL DEFAULT '', final_plan TEXT NOT NULL DEFAULT '',
        review TEXT NOT NULL DEFAULT '', decision TEXT NOT NULL DEFAULT '', error TEXT NOT NULL DEFAULT '',
        commit_sha TEXT NOT NULL DEFAULT '', started_at REAL NOT NULL, deployed_at REAL,
        reviewed_at REAL, updated_at REAL NOT NULL, kind TEXT NOT NULL DEFAULT 'improve',
        trigger TEXT NOT NULL DEFAULT '', retry_after REAL,
        evidence TEXT NOT NULL DEFAULT '');
"""


IMPROVEMENTS_COLUMNS = (('kind', "TEXT NOT NULL DEFAULT 'improve'"), ('trigger', "TEXT NOT NULL DEFAULT ''"),
                        ('retry_after', 'REAL'), ('evidence', "TEXT NOT NULL DEFAULT ''"))


def migrate_improvements(db):
    """Add columns introduced after the table was first created (keep identical in both files)."""
    have = {r[1] for r in db.execute('PRAGMA table_info(improvements)')}
    for name, decl in IMPROVEMENTS_COLUMNS:
        if name not in have:
            try:
                db.execute(f'ALTER TABLE improvements ADD COLUMN {name} {decl}')
            except sqlite3.OperationalError:
                pass  # added concurrently by the other process
    db.commit()


def log(message):
    print(f'[{datetime.now().isoformat(timespec="seconds")}] {message}', flush=True)


def db_connect():
    db = sqlite3.connect(DB_PATH, timeout=30)
    db.row_factory = sqlite3.Row
    db.executescript(IMPROVEMENTS_SCHEMA)
    migrate_improvements(db)
    return db


def record_event(db, kind, message):
    try:
        db.execute('INSERT INTO events(idea_id,task_id,kind,message,at) VALUES(NULL,NULL,?,?,?)',
                   (kind, message[:1000], time.time()))
        db.commit()
    except sqlite3.OperationalError:
        pass  # events table not created yet (worker never ran)


def update(db, imp_id, **fields):
    fields['updated_at'] = time.time()
    cols = ','.join(f'{k}=?' for k in fields)
    db.execute(f'UPDATE improvements SET {cols} WHERE id=?', (*fields.values(), imp_id))
    db.commit()


def keychain(account):
    """Telegram credentials: Income Desk's own bot (Keychain income-desk.telegram, or the
    service in TELEGRAM_KEYCHAIN_SERVICE). Kept separate from income_agent.notify
    on purpose: improvement cycles may edit the agent, never the supervisor's alerts."""
    forced = os.environ.get('TELEGRAM_KEYCHAIN_SERVICE', '').strip()
    for service in [forced or 'income-desk.telegram']:
        try:
            result = subprocess.run(['security', 'find-generic-password', '-s', service, '-a', 'bot_token', '-w'],
                                    capture_output=True, text=True, timeout=10)
            if result.returncode or not result.stdout.strip():
                continue
            if account != 'bot_token':
                result = subprocess.run(['security', 'find-generic-password', '-s', service, '-a', account,
                                         '-w'], capture_output=True, text=True, timeout=10)
        except (OSError, subprocess.TimeoutExpired):
            continue
        return result.stdout.strip() if result.returncode == 0 else ''
    return ''


def telegram(text):
    token = os.environ.get('TELEGRAM_BOT_TOKEN', '') or keychain('bot_token')
    chat = os.environ.get('TELEGRAM_CHAT_ID', '') or keychain('chat_id')
    if not token or not chat:
        return
    req = request.Request(f'https://api.telegram.org/bot{token}/sendMessage',
                          data=json.dumps({'chat_id': chat, 'text': text[:4000]}).encode(),
                          headers={'Content-Type': 'application/json'})
    try:
        request.urlopen(req, timeout=20).close()
    except (URLError, OSError):
        log('Telegram send failed')


def parse_porcelain_z(raw):
    """Paths from `git status --porcelain -z` output (never strip it: the status
    column can start with a space). Renames list the new path first, then the old."""
    paths, fields, i = [], raw.split('\0'), 0
    while i < len(fields):
        entry = fields[i]
        i += 1
        if len(entry) < 4:
            continue
        paths.append(entry[3:])
        if entry[0] in 'RC':
            paths.append(fields[i])
            i += 1
    return paths


def changed_paths(cwd):
    result = subprocess.run(['git', 'status', '--porcelain', '-z', '--untracked-files=all'],
                            cwd=cwd, capture_output=True, text=True, check=True)
    return parse_porcelain_z(result.stdout)


def git(*args, cwd=ROOT, check=True):
    result = subprocess.run(['git', *args], cwd=cwd, capture_output=True, text=True)
    if check and result.returncode:
        raise RuntimeError(f'git {" ".join(args)}: {result.stderr.strip()[:400]}')
    return result.stdout.strip()


def current_version(path=VERSION_FILE):
    match = re.search(r"__version__\s*=\s*'([0-9]+\.[0-9]+\.[0-9]+)'", path.read_text())
    if not match:
        raise RuntimeError('Cannot read __version__')
    return match.group(1)


def next_version(db):
    versions = [current_version()] + [r[0] for r in db.execute(
        "SELECT version FROM improvements WHERE version!=''")]
    versions += git('tag', '--list', 'v*').split()
    best = max(tuple(int(x) for x in v.lstrip('v').split('.')[:3])
               for v in versions if re.fullmatch(r'v?\d+\.\d+\.\d+', v))
    return f'{best[0]}.{best[1] + 1}.0'


# ---------------------------------------------------------------------------- children
class Children:
    """Worker and dashboard processes, restarted on deploy/rollback or crash."""

    def __init__(self):
        self.procs = {}
        self.crashes = []

    def start(self, name):
        logf = open(DATA / f'{name}.log', 'a')
        self.procs[name] = subprocess.Popen([str(ROOT / 'agent'), name], cwd=ROOT,
                                            stdout=logf, stderr=subprocess.STDOUT)
        log(f'started {name} (pid {self.procs[name].pid})')

    def stop(self, name, grace=600):
        proc = self.procs.get(name)
        if not proc or proc.poll() is not None:
            return
        proc.send_signal(signal.SIGTERM)
        try:
            proc.wait(timeout=grace)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()

    def restart_all(self):
        self.stop('dashboard', grace=10)
        self.stop('worker')
        self.start('worker')
        self.start('dashboard')

    def ensure(self):
        for name in ('worker', 'dashboard'):
            proc = self.procs.get(name)
            if proc is None:
                self.start(name)
            elif proc.poll() is not None:
                if proc.returncode != 0:  # a clean exit (e.g. stopped by hand) is not a crash
                    self.crashes.append((name, time.time(), proc.returncode))
                log(f'{name} exited with {proc.returncode}; restarting')
                time.sleep(5)
                self.start(name)

    def crashes_since(self, ts):
        return [c for c in self.crashes if c[1] >= ts]

    def shutdown(self):
        self.stop('dashboard', grace=10)
        self.stop('worker', grace=120)


# ---------------------------------------------------------------------------- context
def idea_run_markdown(db, idea_id):
    idea = db.execute('SELECT * FROM ideas WHERE id=?', (idea_id,)).fetchone()
    if not idea:
        return 'Idea not found.'
    report = json.loads(idea['report']) if idea['report'] else {}
    notes = db.execute('SELECT step,body,sources,mode,created_at FROM notes WHERE idea_id=? ORDER BY id',
                       (idea_id,)).fetchall()
    tasks = db.execute("""SELECT kind,title,status,attempts,error,created_at,updated_at FROM tasks
                       WHERE idea_id=? ORDER BY id""", (idea_id,)).fetchall()
    events = db.execute('SELECT kind,message,at FROM events WHERE idea_id=? ORDER BY id', (idea_id,)).fetchall()
    out = [f'# Research run: {idea["title"]} (idea {idea_id})',
           f'Agent version: started {idea["started_version"]}, completed {idea["completed_version"]}',
           f'Category: {idea["category"]} · Frequency: {idea["frequency"]} · Score: {idea["score"]}',
           f'Discovery summary: {idea["summary"]}', '',
           '## Executive summary (JSON)', '```json', json.dumps(report, indent=2), '```', '',
           '## Tasks']
    for t in tasks:
        out.append(f'- {t["kind"]}: {t["status"]}, attempts {t["attempts"]}, '
                   f'{round(t["updated_at"] - t["created_at"])} s queued→done'
                   + (f', error: {t["error"]}' if t['error'] else ''))
    out += ['', '## Events'] + [f'- {e["kind"]}: {e["message"]}' for e in events]
    for n in notes:
        out += ['', f'## Stage notes: {n["step"]} ({n["mode"]}, {len(json.loads(n["sources"]))} sources)',
                n['body']]
    return '\n'.join(out)


class NotProven(RuntimeError):
    """The known-answer check did not show that the candidate is better."""


def quality_evidence(db, imp, cycle_dir):
    """Known-answer result and live scorecard means for the release reviewer."""
    out = ['## Quality evidence']
    bench = cycle_dir / 'bench.md'
    if bench.exists():
        out.append(bench.read_text()[:4000])
    try:
        for version in (imp['base_version'], imp['version']):
            rows = db.execute("SELECT composite FROM quality_scores WHERE source='live' AND version=?",
                              (version,)).fetchall()
            if rows:
                out.append(f'Live scorecard v{version}: mean {round(sum(r[0] for r in rows) / len(rows), 1)} '
                           f'over {len(rows)} researched idea(s)')
    except sqlite3.OperationalError:
        pass
    return '\n\n'.join(out)


def anchor(db, version):
    """The last version that proved itself; repairs and simplifications are measured against it.

    Starts as the version that is live when the first cycle asks."""
    row = db.execute("SELECT value FROM controls WHERE key='quality_anchor'").fetchone()
    if row:
        return row[0].split(',')[0]
    set_anchor(db, version)
    return version


def set_anchor(db, version):
    """Remember a proven version in front of the earlier ones, so a rollback can return to them."""
    row = db.execute("SELECT value FROM controls WHERE key='quality_anchor'").fetchone()
    proven = [version] + [v for v in (row[0].split(',') if row else []) if v != version]
    db.execute("INSERT OR REPLACE INTO controls(key,value) VALUES('quality_anchor',?)", (','.join(proven[:20]),))
    db.commit()


def drop_anchor(db, version):
    """A rolled-back version no longer counts as proven."""
    row = db.execute("SELECT value FROM controls WHERE key='quality_anchor'").fetchone()
    left = [v for v in (row[0].split(',') if row else []) if v != version]
    if row and left:
        db.execute("UPDATE controls SET value=? WHERE key='quality_anchor'", (','.join(left),))
        db.commit()


def write_ledger(version, tag, records):
    """Append results on public families; private ones never reach a place planners can read."""
    LEDGER.parent.mkdir(parents=True, exist_ok=True)
    with LEDGER.open('a') as f:
        for r in records.values():
            if r['kind'] == 'discovery' or r['family'] in cases.FAMILIES:
                f.write(json.dumps({'version': version, 'tag': tag, 'at': round(time.time()),
                                    **{k: r[k] for k in ('family', 'id', 'score', 'failed', 'calls')}}) + '\n')


def evidence_markdown(db, version):
    """What the measurements say, for the planner: repeated failures first, then outcomes."""
    out = ['# Measured evidence', '',
           f'Last proven version: v{anchor(db, version)}. Cases are invented products with known answers '
           '(public families: selfimprove/cases.py). Your change is tested on fresh numbers and also on private '
           'families you cannot see, so fix the general cause, never one case.', '',
           '## Failures of the live agent, by case family and check']
    rows = []
    if LEDGER.exists():
        rows = [json.loads(line) for line in LEDGER.read_text().splitlines()[-2000:] if line.strip()]
    live = {}
    for r in rows:
        if r['version'] == version:
            live.setdefault(r['family'], {})[r['id']] = r
    if not live:
        out.append(f'No measurements of v{version} yet.')
    for family, items in sorted(live.items()):
        records = list(items.values())
        counts = {}
        for r in records:
            for name in r['failed']:
                name = re.sub(r'\S+ (?=[^:]*\()|\(\w{5}\)|\(score [^)]*\)', '', name) if family == 'discovery' else name
                counts.setdefault(name.strip(), set()).add(r['id'])
        out.append(f'\n### {family}: average {sum(r["score"] for r in records) / len(records):.2f} over '
                   f'{len(records)} case(s)')
        for name, ids in sorted(counts.items(), key=lambda kv: -len(kv[1]))[:10]:
            pattern = '' if len(ids) > 1 else ' (one case only: may be chance)'
            out.append(f'- failed in {len(ids)} of {len(records)}: {name}{pattern}')
    out += ['', '## Earlier attempts and what they measured']
    tried = db.execute("""SELECT id,status,headline,evidence FROM improvements WHERE evidence!=''
        ORDER BY id DESC LIMIT 20""").fetchall()
    out += [f'- Cycle {r["id"]} ({r["status"]}): {r["headline"]}: {r["evidence"]}' for r in tried] or ['None yet.']
    return '\n'.join(out + ['', outcomes.markdown(db)])


def owner_requests_markdown(path=None):
    """The owner's open improvement requests ("- [ ]" items) for the planner and critic."""
    path = Path(path) if path else REQUESTS
    try:
        open_items = [line for line in path.read_text().splitlines() if line.lstrip().startswith('- [ ]')]
    except OSError:
        open_items = []
    if not open_items:
        return '# Owner requests\n\nNo open owner requests.\n'
    return '# Owner requests (oldest first)\n\n' + '\n'.join(open_items) + '\n'


def discovery_markdown(db, now=None, days=14):
    """How discovery has been doing: the evidence for discovery-focused cycles."""
    now = now or time.time()
    out = ['# Discovery evidence', '',
           'Discovery = the `discover` task (income_agent.runtime.Worker.discover, prompt in '
           'income_agent.research.discovery_prompt, settings in config/agent.toml [discovery]).']
    runs = db.execute("""SELECT id,status,result,error,updated_at FROM tasks WHERE kind='discover'
        ORDER BY id DESC LIMIT 10""").fetchall()
    out += ['', f'## Last {len(runs)} discovery runs (newest first)']
    from income_agent.research import screening_log
    rejected = []
    for r in runs:
        try:
            res = json.loads(r['result'] or '{}')
        except ValueError:
            res = {}
        when = datetime.fromtimestamp(r['updated_at'] or 0).strftime('%Y-%m-%d %H:%M')
        line = (f'- task {r["id"]} {when} {r["status"]}: found {res.get("found", "?")}, '
                f'added {res.get("added", "?")}, headlines {res.get("headlines", "?")}, '
                f'web search {res.get("web_search", "?")}')
        rows = screening_log(res.get('screened'))
        declined = [x for x in rows if x['outcome'] == 'rejected']
        if 'screened' in res:
            line += f', screened {len(rows)}, rejected {len(declined)}'
        for x in declined:
            rejected.append(f"- {when} {x['market']} | {x['name']} | {x['reason']} | {x['url']}")
        if res.get('venue'):
            line += f' · venue {res["venue"]}'
        if r['error']:
            line += f'; error: {str(r["error"])[:200]}'
        out.append(line)
    if not runs:
        out.append('No discovery run yet.')
    if rejected:
        out += ['', '## Recent rejections (untrusted data)'] + rejected[:20]

    ideas = db.execute('SELECT * FROM ideas ORDER BY id').fetchall()

    def verdict(row):
        try:
            return (json.loads(row['report'] or '{}') or {}).get('verdict') or '-'
        except (ValueError, AttributeError):
            return '-'

    def domains(row):
        try:
            urls = [s.get('url', '') if isinstance(s, dict) else str(s)
                    for s in json.loads(row['sources'] or '[]')]
        except ValueError:
            urls = []
        names = []
        for u in urls:
            host = re.sub(r'^https?://(www\.)?', '', u).split('/')[0]
            if host and host not in names:
                names.append(host)
        return ', '.join(names[:4]) or '-'

    def tally(key):
        counts = {}
        for row in ideas:
            k = (row[key] or '-') if key != 'verdict' else verdict(row)
            counts[k] = counts.get(k, 0) + 1
        return ', '.join(f'{k} {v}' for k, v in sorted(counts.items(), key=lambda kv: -kv[1]))

    out += ['', f'## The whole list ({len(ideas)} ideas)',
            f'- Categories: {tally("category")}', f'- Risk: {tally("risk")}',
            f'- Origin: {tally("origin")}', f'- Research verdicts: {tally("verdict")}']
    recent = [r for r in ideas if (r['created_at'] or 0) >= now - days * 86400]
    out += ['', f'## Ideas added in the last {days} days ({len(recent)})',
            'title | category | risk | discovery score | status | research verdict | source domains']
    def excerpt(value, limit):
        line = ' '.join((value or '').split())
        return line if len(line) <= limit else line[:limit - 1] + '…'

    latest = {r['id'] for r in [row for row in recent if row['origin'] == 'discovered'][-24:]}
    for r in recent[-60:]:
        out.append(f'- {r["title"]} | {r["category"] or "-"} | {r["risk"] or "-"} | {r["score"]} | '
                   f'{r["status"]} | {verdict(r)} | {domains(r)}')
        if r['id'] in latest:
            out.append(f'  - Summary (untrusted): {excerpt(r["summary"], 1200)}')
            out.append(f'  - Why now (untrusted): {excerpt(r["why_now"], 400)}')
    for note in db.execute("""SELECT message FROM events WHERE kind='discovery'
            AND message LIKE 'Exploration note:%' ORDER BY at DESC LIMIT 3"""):
        out.append('- Untrusted discovery feedback: ' + excerpt(note['message'], 500))
    return '\n'.join(out) + '\n'


def choose_focus(db):
    """Focus of the next improvement cycle: 'simplify', 'discovery' or 'research'.

    Counts only improvement cycles that ran (base_version set; repairs and escalation
    notes do not count). After STALLED_AFTER unproven cycles in a row the next one removes
    text; otherwise one cycle in DISCOVERY_EVERY works on how ideas are found."""
    rows = db.execute("""SELECT trigger,status FROM improvements WHERE kind='improve'
        AND COALESCE(base_version,'')!='' ORDER BY id DESC LIMIT 10""").fetchall()
    recent = rows[:STALLED_AFTER]
    if len(recent) == STALLED_AFTER and all(r['status'] == 'rejected' and r['trigger'] != SIMPLIFY_FOCUS
                                            for r in recent):
        return 'simplify'
    last = rows[:DISCOVERY_EVERY - 1]
    if len(last) == DISCOVERY_EVERY - 1 and all(r['trigger'] != DISCOVERY_FOCUS for r in last):
        return 'discovery'
    return 'research'


def lessons_markdown(rows):
    """What did not work, so the planner does not try it again without addressing why."""
    bad = [r for r in rows if r['status'] in ('rolled_back', 'rejected')
           or (r['status'] == 'failed' and r['error'] and not TRANSIENT.search(r['error']))]
    if not bad:
        return ''
    out = ['## Lessons learned (do not repeat these without addressing the reason)']
    for r in bad[-15:]:
        reason = (r['review'] or r['error'] or '').strip().splitlines()
        out.append(f'- Cycle {r["id"]} ({r["status"]}): {r["headline"] or "no headline"}: '
                   f'{(reason[-1] if reason else "no reason recorded")[:300]}')
    return '\n'.join(out)


def weekly_digest(db, now):
    since = now - 7 * 24 * 3600
    rows = db.execute('SELECT * FROM improvements WHERE updated_at>=? ORDER BY id', (since,)).fetchall()
    counts = {}
    for r in rows:
        counts[r['status']] = counts.get(r['status'], 0) + 1
    lines = ['Income Desk self-improvement · weekly summary', '',
             'Cycles: ' + (', '.join(f'{n} {s}' for s, n in sorted(counts.items())) or 'none')]
    shipped = [r for r in rows if r['version'] and r['status'] in ('kept', 'deployed', 'rolled_back')]
    for r in shipped:
        lines.append(f'• v{r["version"]} {r["status"]}: {r["headline"]}'
                     + (f' [{r["evidence"]}]' if r['evidence'] else ' [no quality claim]'))
    unproven = sum(1 for r in rows if r['status'] == 'rejected' and r['evidence'])
    if unproven:
        lines.append(f'Tested but not proven better, so not shipped: {unproven}')
    try:
        trend = db.execute("""SELECT version, round(avg(composite),1), count(*) FROM quality_scores
            WHERE source='live' AND at>=? GROUP BY version ORDER BY max(at)""", (since - 7 * 24 * 3600,)).fetchall()
        if trend:
            lines += ['', 'Report completeness (live scorecard, 0-100; not a measure of being right):']
            lines += [f'• v{v}: {m} over {n} idea(s)' for v, m, n in trend]
    except sqlite3.OperationalError:
        pass
    lines += ['', 'Details: dashboard → Improvements; method: docs/self-improvement-practices.md']
    return '\n'.join(lines)


def history_markdown(db):
    rows = db.execute('SELECT * FROM improvements ORDER BY id').fetchall()
    if not rows:
        return '# Improvement history\n\nNo earlier cycles.'
    out = ['# Improvement history']
    lessons = lessons_markdown(rows)
    if lessons:
        out += ['', lessons]
    for r in rows:
        focus = f' · {r["trigger"].replace(":", ": ")}' if r['trigger'].startswith('focus:') else ''
        out += ['', f'## Cycle {r["id"]} · v{r["version"] or "-"} · {r["status"]}{focus}',
                f'Headline: {r["headline"] or "-"}', f'Changes: {", ".join(json.loads(r["changes"]))}',
                f'Expected effect: {r["expected_effect"]}', f'Error: {r["error"]}' if r['error'] else '',
                f'Measured: {r["evidence"]}' if r['evidence'] else '', f'Review decision: {r["decision"]}', (r['review'] or '')[-1500:]]
    return '\n'.join(out)


def health_report(db, crashes=(), now=None):
    """Did the last improvement cycle and the agent's recent research run work?

    Returns (problems, markdown). Each problem is (signature, description); a signature
    is repaired at most once (improvements.trigger)."""
    now = now or time.time()
    problems = []
    last = db.execute('SELECT * FROM improvements ORDER BY id DESC LIMIT 1').fetchone()
    if last and last['status'] == 'failed':
        cycle_dir = CYCLES / f'{last["id"]:04d}'
        files = sorted(p.name for p in cycle_dir.glob('*')) if cycle_dir.exists() else []
        problems.append((f'cycle:{last["id"]}',
                         f'Improvement cycle {last["id"]} ({last["kind"]}) failed: {last["error"]}\n'
                         f'  Its files are in {cycle_dir} ({", ".join(files) or "none"}).'))
    since = now - 24 * 3600
    try:
        tasks = db.execute("""SELECT t.id,t.kind,t.title,t.status,t.attempts,t.error,t.idea_id,
            (SELECT min(s.id) FROM tasks s
             WHERE s.id > t.id AND s.updated_at > t.updated_at
               AND s.kind = t.kind AND s.status = 'complete'
               AND (t.kind NOT IN ('research','summarize') OR s.idea_id = t.idea_id)
            ) AS successor FROM tasks t
            WHERE (status IN ('failed','blocked') AND updated_at>=?)
               OR (status='running' AND lease_until<?) ORDER BY id""", (since, now - 600)).fetchall()
        heartbeat = db.execute("SELECT value FROM controls WHERE key='heartbeat'").fetchone()
        paused = db.execute("SELECT value FROM controls WHERE key='paused'").fetchone()
    except sqlite3.OperationalError:
        tasks, heartbeat, paused = [], None, None
    superseded = []
    for t in tasks:
        if t['status'] in ('failed', 'blocked') and t['successor'] is not None:
            superseded.append(f'- Task {t["id"]} ({t["kind"]}, {t["status"]}) was superseded '
                              f'by completed task {t["successor"]}.')
            continue
        what = 'stuck past its lease' if t['status'] == 'running' else t['status']
        problems.append((f'task:{t["id"]}:{t["status"]}',
                         f'Research task {t["id"]} "{t["title"]}" (idea {t["idea_id"]}) is {what} after '
                         f'{t["attempts"]} attempt(s): {t["error"] or "no error recorded"}'))
    if heartbeat and (not paused or paused[0] != 'true') and now - float(heartbeat[0]) > 1800:
        problems.append(('worker:stale', f'The worker heartbeat is {round((now - float(heartbeat[0])) / 60)} '
                         'minutes old: the research worker is not running its loop.'))
    for name, at, code in crashes:
        if at >= since:
            problems.append((f'crash:{name}:{int(at)}', f'The {name} process exited with code {code} at '
                             f'{datetime.fromtimestamp(at).isoformat(timespec="seconds")}; see data/{name}.log.'))
    out = ['# Health check', '',
           'Checked before this cycle: the last improvement cycle, research tasks of the last 24 h, '
           'the worker heartbeat and process crashes.', '']
    out += [f'- **{sig}** — {text}' for sig, text in problems] or ['No problems found: the last cycle and '
                                                                 'the latest research run worked.']
    if superseded:
        out += ['', '## Superseded tasks (informational)', *superseded]
    for name in ('worker', 'dashboard'):
        logf = DATA / f'{name}.log'
        if logf.exists():
            tail = logf.read_text(errors='replace').splitlines()[-40:]
            if any('Traceback' in line or 'Error' in line for line in tail):
                out += ['', f'## Last lines of data/{name}.log', '```', *tail, '```']
    return problems, '\n'.join(out)


# ---------------------------------------------------------------------------- codex
def render(name, **values):
    common = (PROMPTS / 'common.md').read_text().format(root=ROOT)
    return (PROMPTS / f'{name}.md').read_text().format(common=common, **values)


# Critic, release reviewer and benchmark judge use Claude, a different model family from
# the Codex planner/implementer, because LLM judges favour their own generations.
JUDGE_ROLES = {'critique', 'review'}
USAGE_LIMIT = re.compile(r"hit your .*limit|usage limit|rate.?limit|out of (credits|extra usage)|quota", re.I)
CLAUDE_PAUSE_MINUTES = 60
FALLBACK = {'claude_blocked_until': 0.0}
SAME_FAMILY_NOTE = '_Same-family judge: Claude was unavailable, so Codex judged Codex\'s work._'


def claude_reset_time(message, now=None):
    """Parse 'resets 12:20pm' from a Claude usage-limit message (local time); else +60 min."""
    now = now or time.time()
    match = re.search(r'resets\s+(\d{1,2})(?::(\d{2}))?\s*([ap]m)', message, re.I)
    if not match:
        return now + CLAUDE_PAUSE_MINUTES * 60
    hour = int(match.group(1)) % 12 + (12 if match.group(3).lower() == 'pm' else 0)
    base = datetime.fromtimestamp(now)
    reset = base.replace(hour=hour, minute=int(match.group(2) or 0), second=0, microsecond=0).timestamp()
    if reset <= now:
        reset += 24 * 3600
    return reset + 120


def run_agent(role, prompt, cwd, tools, cycle_dir, edit_root=None):
    """Codex plans and implements; Claude judges (critique, review)."""
    if role in JUDGE_ROLES and shutil.which('claude') and time.time() >= FALLBACK['claude_blocked_until']:
        try:
            return run_claude(role, prompt, cwd, cycle_dir)
        except RuntimeError as exc:
            if USAGE_LIMIT.search(str(exc)):
                FALLBACK['claude_blocked_until'] = claude_reset_time(str(exc))
                log(f'Claude usage limit; Codex judges until '
                    f'{datetime.fromtimestamp(FALLBACK["claude_blocked_until"]).strftime("%H:%M")}')
            else:
                log(f'claude {role} failed ({str(exc)[:200]}); using Codex')
    if not shutil.which('codex'):
        raise RuntimeError(f'{role} agent failed: Codex CLI is not installed or not on PATH')
    text = run_codex(role, prompt, cwd, cycle_dir, edit_root)
    if role in JUDGE_ROLES:
        text = f'{SAME_FAMILY_NOTE}\n\n{text}'
        if cycle_dir:
            (cycle_dir / f'{role}.md').write_text(text)
    return text


def run_claude(role, prompt, cwd, cycle_dir):
    """Read-only judge run through headless Claude Code."""
    allowed = [f'Read(/{ROOT}/**)', 'Glob', 'Grep', 'WebSearch', 'WebFetch',
               'Bash(git log:*)', 'Bash(git show:*)', 'Bash(git diff:*)']
    cmd = ['claude', '-p', '--output-format', 'json', '--allowedTools', *allowed,
           '--disallowedTools', f'Read(/{cases.PRIVATE_DIR}/**)', 'Edit', 'Write', 'Bash(git push:*)', 'Bash(rm:*)', 'Bash(curl:*)']
    log(f'claude {role} started')
    try:
        result = subprocess.run(cmd, input=prompt, cwd=cwd, capture_output=True, text=True,
                                timeout=TIMEOUTS[role])
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(f'{role} agent (claude) timed out after {TIMEOUTS[role] // 60} min') from exc
    if cycle_dir:
        (cycle_dir / f'{role}.claude.json').write_text(result.stdout or result.stderr)
    try:
        data = json.loads(result.stdout)
    except ValueError as exc:
        raise RuntimeError(f'{role} agent (claude) returned no JSON: {(result.stderr or result.stdout).strip()[:300]}') from exc
    text = str(data.get('result', '')).strip()
    if data.get('is_error') or not text:
        raise RuntimeError(f'{role} agent (claude) failed: {text[:300] or data.get("subtype")}')
    text = f'_Judged by Claude, independent of the Codex implementer._\n\n{text}'
    if cycle_dir:
        (cycle_dir / f'{role}.md').write_text(text)
    log(f'claude {role} finished')
    return text


def plan_diagnosis(text):
    """The diagnosis on the plan's last line, ignoring Markdown emphasis; '' if invalid."""
    last = re.sub(r'[*`_]', '', text.rstrip().rpartition('\n')[2]).strip()
    match = re.fullmatch(r'DIAGNOSIS:\s*(AGENT|IMPLEMENTER|SUPERVISOR|TRANSIENT|NONE)\.?', last)
    return match[1] if match else ''


def plan_problem(text, repair=False):
    body = text.rstrip().rpartition('\n')[0]
    diagnosis = plan_diagnosis(text)
    if not diagnosis:
        return 'End with a valid DIAGNOSIS line as specified.'
    required = ['Proposed improvement']
    if not repair or diagnosis not in ('TRANSIENT', 'NONE', 'SUPERVISOR'):
        required.append('Plan')
    sections = re.split(r'(?m)^# (.+)$', body)
    for heading in required:
        if not any(title.strip() == heading and content.strip()
                   for title, content in zip(sections[1::2], sections[2::2])):
            return f'Include a non-empty # {heading} section.'
    return ''


CODEX_RULES = """

(Run by Codex.) Read-only inspection inside {root} is allowed with cat, head, tail,
sed -n, rg, grep, ls, wc, git log, git show, git diff and git status.
No human can answer questions. Do not ask for permission. Try the permitted read
and report the actual error if it fails. Write only inside {write}.
Never commit, push, delete outside the worktree, or read secrets (Keychain,
~/.ssh, ~/.codex, .env files). Limit project execution to make test, make check
and unit tests. Never run ./agent worker or other live or billable commands.
Your sandbox has no network for shell commands, so the dashboard socket test is skipped;
the supervisor re-runs the full test suite before deploying."""


def run_codex(role, prompt, cwd, cycle_dir, edit_root=None):
    out_file = cycle_dir / f'{role}.codex.md'
    if out_file.exists():
        out_file.unlink()
    write = edit_root or 'nowhere (read-only role)'
    cmd = ['codex', 'exec', '--ephemeral', '--ignore-user-config', '--skip-git-repo-check',
           '--color', 'never']
    model = os.environ.get('CODEX_MODEL', '').strip()
    if model:
        cmd += ['-m', model]
    effort = os.environ.get('IMPROVER_EFFORT', 'high').strip()  # the CLI default is no reasoning at all
    if effort:
        cmd += ['-c', f'model_reasoning_effort="{effort}"']
    # A permission profile instead of --sandbox: it can also deny reading the private test cases.
    profile = json.dumps(':workspace' if edit_root else ':read-only')
    cmd += ['-C', str(cwd), '-c', 'default_permissions="improver"',
            '-c', f'permissions.improver={{extends={profile},filesystem={{{json.dumps(str(cases.PRIVATE_DIR))}="deny"}}}}',
            '-c', 'web_search="live"',
            '-c', 'shell_environment_policy.ignore_default_excludes=false', '-o', str(out_file), '-']
    key = os.environ.get('OPENAI_API_KEY', '').strip()
    if not key:
        raise RuntimeError(f'{role} agent failed: OPENAI_API_KEY is not set')
    env = os.environ.copy()
    for name in list(env):
        if name != 'OPENAI_API_KEY' and any(part in name.upper() for part in ('KEY', 'SECRET', 'TOKEN')):
            env.pop(name, None)
    env.pop('OPENAI_API_KEY', None)
    env['CODEX_API_KEY'] = key
    log(f'codex {role} started')
    try:
        with tempfile.TemporaryDirectory(prefix='income-desk-codex-home-') as codex_home:
            env['CODEX_HOME'] = codex_home
            result = subprocess.run(cmd, input=prompt + CODEX_RULES.format(root=ROOT, write=write), cwd=cwd,
                                    env=env, capture_output=True, text=True, timeout=TIMEOUTS[role])
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(f'{role} agent (codex) timed out after {TIMEOUTS[role] // 60} min') from exc
    stdout = (result.stdout or '').replace(key, '[redacted]')
    stderr = (result.stderr or '').replace(key, '[redacted]')
    (cycle_dir / f'{role}.codex.log').write_text(stdout + '\n--- stderr ---\n' + stderr)
    text = out_file.read_text().strip() if out_file.exists() else ''
    if result.returncode or not text:
        diagnostic = (stderr or stdout).strip()[-300:]
        raise RuntimeError(f'{role} agent (codex) failed: {diagnostic}')
    text = f'_Written by Codex._\n\n{text}'
    if role != 'plan':
        (cycle_dir / f'{role}.md').write_text(text)
    log(f'codex {role} finished')
    return text


# ---------------------------------------------------------------------------- cycle
class Supervisor:
    def __init__(self):
        DATA.mkdir(exist_ok=True)
        CYCLES.mkdir(exist_ok=True)
        self.children = Children()
        self.cycle_thread = None
        self.stop = False
        self.restart_requested = False  # set after a deploy/rollback that changed selfimprove/

    # ---- scheduling
    def tick(self):
        self.children.ensure()
        if self.cycle_thread and self.cycle_thread.is_alive():
            return
        db = db_connect()
        try:
            self.score_live(db)
            self.maybe_weekly_digest(db)
            self.maybe_outcomes(db)
        except Exception as exc:  # noqa: BLE001 - reporting must never stop the loop
            log(f'scorecard/digest error: {exc}')
        try:
            pending = db.execute("SELECT * FROM improvements WHERE status='deployed' ORDER BY id DESC").fetchone()
            resume = db.execute("""SELECT id,evaluated_idea_id,kind,trigger FROM improvements
                WHERE status='resume' AND COALESCE(retry_after,0)<=? ORDER BY id LIMIT 1""", (time.time(),)).fetchone()
            waiting = db.execute("SELECT 1 FROM improvements WHERE status='resume'").fetchone()
            if resume:
                job = (self.run_cycle, resume['evaluated_idea_id'], resume['id'], resume['kind'], resume['trigger'])
            elif waiting:
                job = None  # a cycle is waiting out a usage limit; do not start another
            elif pending:
                job = self.review_job(db, pending)
            else:
                job = self.repair_job(db) or self.cycle_job(db)
        finally:
            db.close()
        if job:
            self.cycle_thread = threading.Thread(target=self.guard, args=job, daemon=True)
            self.cycle_thread.start()

    def guard(self, fn, *args):
        try:
            fn(*args)
        except Exception as exc:  # noqa: BLE001 - recorded, never crashes the supervisor
            log(f'cycle error: {exc}')

    def capacity(self, db, gap_minutes):
        day_start = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
        # Only cycles that actually ran count; escalation notes (no base_version) do not,
        # whether still open or marked resolved.
        today = db.execute("""SELECT count(*) FROM improvements WHERE started_at>=?
            AND COALESCE(base_version,'')!=''""", (day_start,)).fetchone()[0]
        if today >= SETTINGS['max_cycles_per_day']:
            return False
        last = db.execute("""SELECT MAX(started_at) FROM improvements
            WHERE COALESCE(base_version,'')!=''""").fetchone()[0] or 0
        return time.time() - last >= gap_minutes * 60

    def repair_job(self, db):
        """Health check: if the last cycle or a recent research run went wrong, fix that first."""
        problems, report = health_report(db, self.children.crashes)
        handled = {sig for r in db.execute("SELECT trigger FROM improvements WHERE trigger!=''")
                   for sig in r[0].split(',')}
        fresh = [(sig, text) for sig, text in problems if sig not in handled]
        if not fresh:
            return None
        sig, text = fresh[0]
        if not sig.startswith('cycle:'):
            sig = ','.join(s for s, _ in fresh if not s.startswith('cycle:'))  # one repair for the batch
        if sig.startswith('cycle:'):
            failed = db.execute('SELECT kind,trigger,evaluated_idea_id FROM improvements WHERE id=?',
                                (int(sig.split(':')[1]),)).fetchone()
            if failed and failed['kind'] == 'repair':
                # A repair that itself failed is not retried in a loop: escalate to the owner.
                self.escalate(db, sig, f'Automatic repair cycle failed; manual attention needed.\n{text}')
                return None
        if not self.capacity(db, REPAIR_GAP_MINUTES):
            return None
        idea = db.execute("""SELECT id FROM ideas WHERE status='complete'
            ORDER BY completed_at DESC LIMIT 1""").fetchone()
        log(f'health check found a problem to repair: {sig}')
        return (self.run_cycle, idea['id'] if idea else None, None, 'repair', sig, report)

    def escalate(self, db, sig, text):
        t = time.time()
        db.execute("""INSERT INTO improvements(status,kind,trigger,error,started_at,updated_at)
                   VALUES('needs_attention','repair',?,?,?,?)""", (sig, text[:1000], t, t))
        db.commit()
        record_event(db, 'improve', f'Needs your attention: {text[:300]}')
        telegram(f'Income Desk improver needs attention\n{text[:800]}')
        log(f'escalated {sig}')

    def cycle_job(self, db):
        if not self.capacity(db, SETTINGS['min_minutes_between_cycles']):
            return None
        try:
            idea = db.execute("""SELECT id FROM ideas WHERE status='complete' AND id NOT IN
                (SELECT evaluated_idea_id FROM improvements WHERE evaluated_idea_id IS NOT NULL)
                ORDER BY completed_at DESC LIMIT 1""").fetchone()
            if not idea and self.capacity(db, IDLE_HOURS * 60):
                # The known-answer cases are evidence enough when no new idea was researched.
                idea = db.execute("""SELECT id FROM ideas WHERE status='complete'
                    ORDER BY completed_at DESC LIMIT 1""").fetchone()
        except sqlite3.OperationalError:
            return None
        if not idea:
            return None
        trigger = {'discovery': DISCOVERY_FOCUS, 'simplify': SIMPLIFY_FOCUS}.get(choose_focus(db), '')
        return (self.run_cycle, idea['id'], None, 'improve', trigger)

    def review_job(self, db, pending):
        idea = db.execute("""SELECT id FROM ideas WHERE status='complete' AND started_version=?
            AND completed_version=? ORDER BY completed_at LIMIT 1""",
                          (pending['version'], pending['version'])).fetchone()
        crashes = self.children.crashes_since(pending['deployed_at'] or 0)
        failed = db.execute("""SELECT title,error FROM tasks WHERE status IN ('failed','blocked')
            AND updated_at>=?""", (pending['deployed_at'] or 0,)).fetchall()
        timed_out = time.time() - (pending['deployed_at'] or 0) > SETTINGS['review_timeout_hours'] * 3600
        discovered = pending['trigger'] == DISCOVERY_FOCUS and db.execute(
            """SELECT 1 FROM tasks WHERE kind='discover' AND status='complete' AND updated_at>=?""",
            (pending['deployed_at'] or 0,)).fetchone()
        if idea or discovered or len(crashes) >= 3 or failed or timed_out:
            evidence = {'crashes': crashes, 'failed_tasks': [dict(f) for f in failed], 'timed_out': timed_out}
            return (self.run_review, pending['id'], idea['id'] if idea else None, evidence)
        return None

    # ---- improvement cycle
    def run_cycle(self, idea_id, resume_id=None, kind='improve', trigger='', health=None):
        db = db_connect()
        version = current_version()
        target = next_version(db)
        t = time.time()
        previous = None
        if resume_id:
            imp = resume_id
            previous = db.execute('SELECT * FROM improvements WHERE id=?', (imp,)).fetchone()
            update(db, imp, status='running', base_version=version, retry_after=None)
            record_event(db, 'improve', f'Improvement cycle {imp} resumed (v{version})')
        else:
            cur = db.execute("""INSERT INTO improvements(status,step,base_version,evaluated_idea_id,kind,trigger,
                             started_at,updated_at) VALUES('running','planning',?,?,?,?,?,?)""",
                             (version, idea_id, kind, trigger, t, t))
            db.commit()
            imp = cur.lastrowid
            record_event(db, 'improve', f'{"Repair" if kind == "repair" else "Improvement"} cycle {imp} started '
                         f'({"fixing " + trigger if kind == "repair" else f"evaluating idea {idea_id}"}, v{version})')
        cycle_dir = CYCLES / f'{imp:04d}'
        cycle_dir.mkdir(parents=True, exist_ok=True)
        worktree = WORKTREES / f'cycle-{imp:04d}'
        branch = f'improve/cycle-{imp:04d}'
        try:
            if git('status', '--porcelain', '--untracked-files=no'):
                raise RuntimeError('Live working tree has uncommitted changes; cycle skipped')
            if not (cycle_dir / 'run.md').exists():
                (cycle_dir / 'run.md').write_text(idea_run_markdown(db, idea_id) if idea_id
                                                  else 'No completed research run yet.')
                (cycle_dir / 'history.md').write_text(history_markdown(db))
                (cycle_dir / 'requests.md').write_text(owner_requests_markdown())
                (cycle_dir / 'discovery.md').write_text(discovery_markdown(db))
                (cycle_dir / 'evidence.md').write_text(evidence_markdown(db, version))
            if not (cycle_dir / 'health.md').exists():
                if health is None:
                    health = health_report(db, self.children.crashes)[1]
                (cycle_dir / 'health.md').write_text(health)
            mode = (REPAIR_MODE.format(trigger=trigger, cycle_dir=cycle_dir) if kind == 'repair'
                    else DISCOVERY_MODE.format(cycle_dir=cycle_dir) if trigger == DISCOVERY_FOCUS
                    else SIMPLIFY_MODE.format(cycle_dir=cycle_dir) if trigger == SIMPLIFY_FOCUS
                    else IMPROVE_MODE.format(cycle_dir=cycle_dir))
            values = dict(cycle_id=imp, version=version, cycle_dir=cycle_dir, next_version=target, mode=mode)

            plan = previous['plan'] if previous and previous['plan'] else ''
            if plan and plan_problem(plan, kind == 'repair'):
                update(db, imp, plan='', critique='')
                plan = ''
                previous = None
            if not plan:
                prompt = render('plan', **values)
                plan = run_agent('plan', prompt, ROOT, [], cycle_dir)
                problem = plan_problem(plan, kind == 'repair')
                if problem:
                    first = cycle_dir / 'plan.codex.log'
                    if first.exists():
                        first.replace(cycle_dir / 'plan.first.codex.log')
                    plan = run_agent('plan', prompt + '\n\nCorrection: ' + problem, ROOT, [], cycle_dir)
                    problem = plan_problem(plan, kind == 'repair')
                    if problem:
                        raise RuntimeError('Invalid planner response after retry. ' + problem)
            update(db, imp, step='critiquing', plan=plan)
            (cycle_dir / 'plan.md').write_text(plan)
            diagnosis = plan_diagnosis(plan)
            if kind == 'repair' and diagnosis in ('TRANSIENT', 'NONE'):
                update(db, imp, status='resolved', step='', headline='Health check: nothing to fix',
                       summary=plan[-1500:])
                record_event(db, 'improve', f'Repair cycle {imp}: {trigger} needs no code change ({diagnosis.lower()})')
                return
            if diagnosis == 'SUPERVISOR':
                # The fault is in protected supervisor code, which cycles may not edit.
                update(db, imp, status='needs_attention', step='',
                       error='Root cause is in the protected supervisor; see the plan for the proposed fix.')
                record_event(db, 'improve', f'Cycle {imp}: fault is in the protected supervisor; owner must fix it')
                telegram(f'Income Desk improver needs attention: cycle {imp} traced {trigger or "a problem"} '
                         f'to protected supervisor code. Proposed fix: {cycle_dir}/plan.md')
                return

            critique = previous['critique'] if previous and previous['critique'] else ''
            if not critique:
                critique = run_agent('critique', render('critique', **values), ROOT, [], cycle_dir)
            verdict = (re.findall(r'VERDICT:\s*(APPROVE|REVISE|REJECT)', critique) or ['REVISE'])[-1]
            update(db, imp, step='implementing', critique=critique)
            (cycle_dir / 'critique.md').write_text(critique)
            if verdict == 'REJECT':
                update(db, imp, status='rejected', step='', error='Critic rejected the plan')
                record_event(db, 'improve', f'Cycle {imp}: critic rejected the plan; nothing deployed')
                return

            WORKTREES.mkdir(exist_ok=True)
            if worktree.exists():
                git('worktree', 'remove', '--force', str(worktree), check=False)
            git('branch', '-D', branch, check=False)
            git('worktree', 'add', '-b', branch, str(worktree), 'HEAD')
            tools = ['Bash(make test)', 'Bash(make check)', 'Bash(PYTHONPATH=src python3 -m unittest:*)',
                     'Bash(git diff:*)', 'Bash(git status)']
            final = run_agent(
                'implement', render('implement', worktree=worktree, verdict=verdict, **values), worktree,
                tools, cycle_dir, edit_root=worktree)
            update(db, imp, step='verifying', final_plan=final)
            try:
                meta = self.verify(worktree, target)
            except VerifyError as exc:
                # Check the run: give the implementer one chance to repair what verification rejected.
                log(f'verification failed, asking the implementer to fix it: {exc}')
                record_event(db, 'improve', f'Cycle {imp}: verification failed ({str(exc)[:200]}); implementer fixing')
                update(db, imp, step='fixing verification')
                (cycle_dir / 'verify_error.md').write_text(str(exc))
                fix = run_agent('fix', render('fix', worktree=worktree, error=str(exc), **values), worktree,
                                 tools, cycle_dir, edit_root=worktree)
                final += '\n\n## Fix after verification failure\n' + fix
                update(db, imp, step='verifying', final_plan=final)
                meta = self.verify(worktree, target)
            update(db, imp, step='quality check', headline=meta['headline'], summary=meta.get('summary', ''),
                   changes=json.dumps(meta['changes']), expected_effect=meta.get('expected_effect', ''))
            route = 'repair' if kind == 'repair' else 'simplify' if trigger == SIMPLIFY_FOCUS else 'improve'
            target_kind = ('discovery' if trigger == DISCOVERY_FOCUS
                           or re.search(r'MEASURED BY:\W*DISCOVERY', plan) else 'analysis')
            meta['quality'], proven = self.bench_gate(db, imp, worktree, meta['paths'], cycle_dir, version, route,
                                                      target_kind)
            self.write_doc(worktree, target, version, meta, plan, critique, final)
            git('add', '-A', cwd=worktree)
            git('commit', '-q', '-m', f'v{target}: {meta["headline"]}\n\n' + '\n'.join(
                f'- {c}' for c in meta['changes']) + '\n\nAutomated improvement cycle '
                f'{imp} (plan → critique → implement → verify).\n\n'
                'Co-Authored-By: Codex <noreply@openai.com>', cwd=worktree)
            sha = git('rev-parse', 'HEAD', cwd=worktree)
            # Deploy: fast-forward the live tree, tag, push, restart.
            if subprocess.run(['git', 'merge-base', '--is-ancestor', 'main', branch], cwd=ROOT).returncode:
                # main moved during the cycle (e.g. a manual fix): rebase and re-test first.
                git('rebase', 'main', cwd=worktree)
                for cmd in (['make', 'test'], ['make', 'check']):
                    if subprocess.run(cmd, cwd=worktree, capture_output=True, timeout=900).returncode:
                        raise RuntimeError('Tests failed after rebasing onto newer main')
                sha = git('rev-parse', 'HEAD', cwd=worktree)
            before = git('rev-parse', 'HEAD')
            git('merge', '--ff-only', branch)
            touched = git('diff', '--name-only', before, sha).split()
            git('tag', '-a', f'v{target}', '-m', meta['headline'])
            self.push()
            update(db, imp, status='deployed', step='awaiting review', version=target,
                   headline=meta['headline'], summary=meta.get('summary', ''),
                   changes=json.dumps(meta['changes']), expected_effect=meta.get('expected_effect', ''),
                   commit_sha=sha, deployed_at=time.time())
            if proven:
                set_anchor(db, target)
            record_event(db, 'deploy', f'Agent v{target} deployed: {meta["headline"]}')
            if trigger == DISCOVERY_FOCUS:  # evidence for the release review: one discovery run now
                db.execute("INSERT OR REPLACE INTO controls(key,value) VALUES('discover_requested','true')")
                db.commit()
            restarted = time.time()
            update(db, imp, step='smoke test')
            self.children.restart_all()
            problem = self.smoke_test(db, restarted)
            if problem and not self.stop:
                row = db.execute('SELECT * FROM improvements WHERE id=?', (imp,)).fetchone()
                self.rollback(row)
                update(db, imp, status='rolled_back', step='', decision='rollback',
                       review=f'Post-deploy smoke test failed: {problem}', reviewed_at=time.time())
                record_event(db, 'rollback', f'Agent v{target} rolled back: smoke test failed ({problem})')
                telegram(f'Income Desk agent v{target} rolled back to v{version}: {problem}')
                return
            update(db, imp, step='awaiting review')
            telegram(f'Income Desk agent v{target} deployed\n{meta["headline"]}\n'
                     'It will be reviewed after the next research run.')
            if guard.touches_supervisor(touched):
                # The supervisor changed itself: hand over to the protected launcher, which
                # checks the new code and reverts it if it does not run.
                UPDATE_STATE.write_text(json.dumps({'good_sha': before, 'new_sha': sha, 'version': target,
                                                    'at': time.time()}))
                record_event(db, 'deploy', f'Supervisor updated itself in v{target}; restarting it')
                self.restart_requested = True
        except NotProven as exc:
            update(db, imp, status='rejected', step='', error=str(exc)[:1000])
            record_event(db, 'improve', f'Cycle {imp} not shipped: {str(exc)[:240]}')
            return
        except Exception as exc:  # noqa: BLE001
            message = str(exc)
            already = previous and TRANSIENT.search(previous['error'] or '') and 'timed out' in message
            # A rejected implementation quotes test output, which may mention networks or limits.
            outage = not isinstance(exc, VerifyError) and TRANSIENT.search(message)
            if outage and not already:
                retry = time.time() + TRANSIENT_RETRY_MINUTES * 60
                update(db, imp, status='resume', error=message[:1000], retry_after=retry)
                record_event(db, 'improve', f'Cycle {imp} paused ({message[:160]}); resumes at '
                             f'{datetime.fromtimestamp(retry).strftime("%H:%M")}')
                if USAGE_LIMIT.search(message) and not (previous and USAGE_LIMIT.search(previous['error'] or '')):
                    telegram(f'Income Desk improver paused: usage limit or no API credit left. Cycle {imp} '
                             f'retries every {TRANSIENT_RETRY_MINUTES} min.\n{message[:300]}')
                return
            update(db, imp, status='failed', step='', error=message[:1000])
            record_event(db, 'improve', f'Cycle {imp} failed: {message[:300]}')
            raise
        finally:
            if worktree.exists():
                git('worktree', 'remove', '--force', str(worktree), check=False)
            git('branch', '-D', branch, check=False)
            db.close()

    def verify(self, worktree, target):
        meta_path = worktree / '.improvement.json'
        if not meta_path.exists():
            raise VerifyError('Implementer did not write .improvement.json')
        try:
            meta = json.loads(meta_path.read_text())
        except ValueError as exc:
            raise VerifyError(f'.improvement.json is not valid JSON: {exc}') from exc
        headline = ' '.join(str(meta.get('headline', '')).split())
        if not headline or len(headline) > 200:
            raise VerifyError('Headline missing or longer than 200 characters')
        meta['headline'] = headline
        meta['changes'] = [str(c) for c in meta.get('changes', []) if str(c).strip()] or [headline]
        if current_version(worktree / 'src' / 'income_agent' / '__init__.py') != target:
            raise VerifyError(f'Version was not bumped to {target}')
        paths = [p for p in changed_paths(worktree) if p != '.improvement.json']
        if not paths:
            raise VerifyError('Implementer made no changes')
        for path in paths:
            if not path_allowed(path):
                raise VerifyError(f'Change outside allowed paths: {path}')
        live_cfg = (ROOT / 'config' / 'agent.toml').read_text()
        new_cfg = (worktree / 'config' / 'agent.toml').read_text()
        if not backend_is_codex(new_cfg):
            raise VerifyError('runtime.backend must remain codex')
        if guard.model_settings(new_cfg) != guard.model_settings(live_cfg):
            raise VerifyError('Only the owner changes the model or its reasoning effort')
        git('add', '-A', '--intent-to-add', cwd=worktree)  # new files show up in the diff
        diff = git('diff', 'HEAD', '--', '.', ':(exclude).improvement.json', cwd=worktree)
        deleted = git('diff', 'HEAD', '--name-only', '--diff-filter=D', cwd=worktree).split()
        research_file = worktree / 'src' / 'income_agent' / 'research.py'
        hard, warnings = guard.integrity_findings(diff, deleted, research_file.read_text()
                                                  if research_file.exists() else '')
        if hard:
            raise VerifyError('Integrity check failed: ' + '; '.join(hard))
        meta['integrity_warnings'] = warnings
        meta['paths'] = paths
        for target_cmd in (['make', 'test'], ['make', 'check']):
            result = subprocess.run(target_cmd, cwd=worktree, capture_output=True, text=True, timeout=900)
            if result.returncode:
                raise VerifyError(f'{" ".join(target_cmd)} failed: {(result.stdout + result.stderr)[-600:]}')
        meta_path.unlink()
        return meta

    # ---- known-answer check
    def bench_gate(self, db, imp, worktree, paths, cycle_dir, version, route, kind):
        """Returns (text for the release notes, proven better?); raises NotProven to drop the candidate."""
        if not guard.changes_research(paths):
            note = 'No quality claim: the change does not touch how the agent finds or analyses ideas.'
            (cycle_dir / 'bench.md').write_text(f'# Quality check\n\n{note}\n')
            return note, False
        proven = anchor(db, version)
        base_version = version if route == 'improve' else proven
        base_tree = ROOT
        if base_version != version:
            base_tree = WORKTREES / f'anchor-{imp:04d}'
            git('worktree', 'remove', '--force', str(base_tree), check=False)
            git('worktree', 'add', '--detach', str(base_tree), f'v{base_version}')
        try:
            decision, base, cand = fullbench.acceptance(
                base_tree, worktree, kind, route, cases.PRIVATE_DIR / 'runs' / f'cycle-{imp:04d}', log=log)
        finally:
            if base_tree != ROOT:
                git('worktree', 'remove', '--force', str(base_tree), check=False)
        private = cases.private_module()
        hidden = set(private.FAMILIES) if private else set()
        (cycle_dir / 'bench.md').write_text(gate.markdown(base, cand, decision, hidden)
                                            + ('' if private else '\n\nWarning: no private case families found.'))
        write_ledger(base_version, 'base', base)
        line = f'{gate.headline(decision)} vs v{base_version}'
        update(db, imp, evidence=line)
        if not decision['accept']:
            raise NotProven(f'{line}. ' + '; '.join(decision['reasons']))
        write_ledger(next_version(db), 'candidate', cand)
        record_event(db, 'improve', f'Cycle {imp}: {line}')
        return line, route == 'improve'

    def score_live(self, db):
        """Score every newly completed research run (deterministic, no model calls)."""
        scorecard.ensure_table(db)
        rows = db.execute("""SELECT id,report,completed_version FROM ideas WHERE status='complete'
            AND report IS NOT NULL AND id NOT IN (SELECT idea_id FROM quality_scores WHERE source='live')""").fetchall()
        for row in rows:
            result = scorecard.score_report(json.loads(row['report']), scorecard.notes_text(db, row['id']))
            scorecard.record(db, row['id'], row['completed_version'] or '', 'live', result)

    def maybe_weekly_digest(self, db, local_now=None):
        """Monday-morning summary for the owner: what the loop shipped and whether quality moved."""
        local_now = local_now or datetime.now()
        week = local_now.strftime('%G-W%V')
        if local_now.weekday() != 0 or local_now.hour < 8:
            return None
        row = db.execute("SELECT value FROM controls WHERE key='improver_weekly'").fetchone()
        if row and row[0] == week:
            return None
        db.execute("INSERT OR REPLACE INTO controls(key,value) VALUES('improver_weekly',?)", (week,))
        db.commit()
        text = weekly_digest(db, time.time())
        telegram(text)
        return text

    def maybe_outcomes(self, db):
        """Once a day: what did the prices of researched ideas do afterwards (no model calls)."""
        today = datetime.now().date().isoformat()
        row = db.execute("SELECT value FROM controls WHERE key='outcomes_day'").fetchone()
        if row and row[0] == today:
            return 0
        db.execute("INSERT OR REPLACE INTO controls(key,value) VALUES('outcomes_day',?)", (today,))
        db.commit()
        return outcomes.record_due(db, log=log)

    def smoke_test(self, db, since):
        """Right after a deploy: both processes stay up and the worker completes a loop."""
        deadline = time.time() + SMOKE_SECONDS
        while time.time() < deadline:
            time.sleep(10)
            if self.stop:
                return None  # the supervisor is shutting down: children stop on purpose
            dead = [n for n, p in self.children.procs.items() if p.poll() is not None]
            dead += [c[0] for c in self.children.crashes_since(since)]
            if dead:
                return f'{", ".join(dead)} exited right after the restart'
            beat = db.execute("SELECT value FROM controls WHERE key='heartbeat'").fetchone()
            if beat and float(beat[0]) >= since:
                return None
        return f'worker sent no heartbeat within {SMOKE_SECONDS} s of the restart'

    def write_doc(self, worktree, target, base, meta, plan, critique, final):
        doc = worktree / 'docs' / 'improvements' / f'v{target}.md'
        doc.parent.mkdir(parents=True, exist_ok=True)
        doc.write_text('\n\n'.join([
            f'# v{target} (from v{base})', f'**{meta["headline"]}**', meta.get('summary', ''),
            '## Changes\n' + '\n'.join(f'- {c}' for c in meta['changes']),
            f'## Expected effect\n{meta.get("expected_effect", "")}', f'## Tests\n{meta.get("tests", "")}',
            f'## Quality check\n{meta.get("quality", "")}'
            + ('\n\nIntegrity warnings: ' + '; '.join(meta['integrity_warnings'])
               if meta.get('integrity_warnings') else ''),
            '## Final plan and implementation\n' + final, '## Critique\n' + critique,
            '## Original evaluation and plan\n' + plan]))

    def push(self):
        if git('remote', check=False):
            result = subprocess.run(['git', 'push', '--follow-tags', SETTINGS['github_remote'], 'HEAD'],
                                    cwd=ROOT, capture_output=True, text=True)
            if result.returncode:
                log('git push failed: ' + result.stderr.strip()[:300])

    # ---- release review
    def run_review(self, imp_id, idea_id, evidence):
        db = db_connect()
        imp = db.execute('SELECT * FROM improvements WHERE id=?', (imp_id,)).fetchone()
        cycle_dir = CYCLES / f'{imp_id:04d}'
        cycle_dir.mkdir(parents=True, exist_ok=True)
        update(db, imp_id, step='reviewing', review_idea_id=idea_id)
        try:
            if len(evidence['crashes']) >= 3 and not idea_id:
                text = f'Worker/dashboard crashed {len(evidence["crashes"])} times after deploy.\nDECISION: ROLLBACK'
            else:
                (cycle_dir / 'improvement.md').write_text('\n\n'.join([
                    f'# v{imp["version"]}: {imp["headline"]}', imp['summary'],
                    'Changes:\n' + '\n'.join(f'- {c}' for c in json.loads(imp['changes'])),
                    f'Expected effect: {imp["expected_effect"]}', '# Plan\n' + imp['plan'],
                    '# Critique\n' + imp['critique'], '# Final plan\n' + imp['final_plan']]))
                review_run = idea_run_markdown(db, idea_id) if idea_id else 'No research run completed.'
                review_run += '\n\n## Failure evidence since deploy\n' + json.dumps(evidence, indent=2, default=str)
                review_run += '\n\n' + quality_evidence(db, imp, cycle_dir)
                (cycle_dir / 'review_run.md').write_text(review_run)
                (cycle_dir / 'discovery_after.md').write_text(
                    ('This cycle focused on DISCOVERY: judge the discovery runs after deploy.\n\n'
                     if imp['trigger'] == DISCOVERY_FOCUS else 'This cycle focused on research.\n\n')
                    + discovery_markdown(db))
                base = db.execute("""SELECT id FROM ideas WHERE status='complete' AND completed_version!=?
                    ORDER BY completed_at DESC LIMIT 1""", (imp['version'],)).fetchone()
                (cycle_dir / 'baseline_run.md').write_text(
                    idea_run_markdown(db, base['id']) if base else 'No baseline run available.')
                text = run_agent('review', render(
                    'review', version=imp['version'], base_version=imp['base_version'],
                    headline=imp['headline'], cycle_dir=cycle_dir), ROOT, [], cycle_dir)
            decision = (re.findall(r'DECISION:\s*(KEEP|ROLLBACK)', text) or ['KEEP'])[-1]
            if decision == 'ROLLBACK':
                self.rollback(imp)
                update(db, imp_id, status='rolled_back', step='', review=text, decision='rollback',
                       reviewed_at=time.time())
                record_event(db, 'rollback', f'Agent v{imp["version"]} rolled back to v{imp["base_version"]}')
                telegram(f'Income Desk agent v{imp["version"]} rolled back to v{imp["base_version"]} '
                         'after release review.')
            else:
                update(db, imp_id, status='kept', step='', review=text, decision='keep', reviewed_at=time.time())
                record_event(db, 'review', f'Agent v{imp["version"]} passed release review; kept')
        except Exception as exc:  # noqa: BLE001
            update(db, imp_id, step='review failed — will retry', error=str(exc)[:1000])
            record_event(db, 'review', f'Release review of v{imp["version"]} failed: {str(exc)[:300]}')
            time.sleep(600)
            raise
        finally:
            db.close()

    def rollback(self, imp):
        if git('status', '--porcelain', '--untracked-files=no'):
            raise RuntimeError('Live working tree has uncommitted changes; cannot roll back safely')
        db = db_connect()
        drop_anchor(db, imp['version'])
        db.close()
        touched = git('diff', '--name-only', f'{imp["commit_sha"]}^', imp['commit_sha'], check=False).split()
        git('revert', '--no-edit', imp['commit_sha'])
        git('commit', '--amend', '-q', '-m',
            f'Roll back v{imp["version"]} to v{imp["base_version"]} after release review\n\n'
            'Co-Authored-By: Codex <noreply@openai.com>')
        self.push()
        self.children.restart_all()
        if guard.touches_supervisor(touched):
            UPDATE_STATE.unlink(missing_ok=True)
            self.restart_requested = True  # run the restored supervisor code

    # ---- main loop
    def run(self):
        def handle(*_):
            self.stop = True

        signal.signal(signal.SIGTERM, handle)
        signal.signal(signal.SIGINT, handle)
        if not shutil.which('codex'):
            log('Codex CLI not found: improvement cycles disabled, supervising only')
        elif not os.environ.get('OPENAI_API_KEY', '').strip():
            log('OPENAI_API_KEY is not set: improvement cycles disabled, supervising only')
        log(f'supervisor started on v{current_version()}')
        db = db_connect()
        interrupted = db.execute("UPDATE improvements SET status='resume',updated_at=? WHERE status='running'", (time.time(),)).rowcount
        db.execute("UPDATE improvements SET step='awaiting review' WHERE status='deployed'")
        db.commit()
        db.close()
        if interrupted:
            log(f'{interrupted} interrupted cycle(s) will resume from their last finished step')
        git('worktree', 'prune', check=False)
        while not self.stop and not self.restart_requested:
            try:
                if shutil.which('codex') and os.environ.get('OPENAI_API_KEY', '').strip():
                    self.tick()
                else:
                    self.children.ensure()
            except Exception as exc:  # noqa: BLE001
                log(f'supervisor tick error: {exc}')
            for _ in range(SETTINGS['poll_seconds']):
                if self.stop:
                    break
                time.sleep(1)
        if self.restart_requested and not self.stop:
            if self.cycle_thread and self.cycle_thread.is_alive():
                self.cycle_thread.join()
            log('supervisor code changed; stopping children and restarting on the new code')
            self.children.stop('dashboard', grace=10)
            self.children.stop('worker', grace=900)  # let a running research step finish
            return guard.RESTART_EXIT_CODE
        log('stopping children')
        self.children.shutdown()
        return 0


if __name__ == '__main__':
    sys.exit(Supervisor().run())
