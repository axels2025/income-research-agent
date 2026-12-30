"""Worker: discover ideas → select one → research it stage by stage → executive summary."""

from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import fcntl
import json
import math
import re
from urllib.parse import urlsplit
from pathlib import Path
import signal
import time

from income_agent import __version__, research, sources
from income_agent.notify import digest_message, idea_message, send_telegram
from income_agent.llm import ModelBlocked, ModelError, WebSearchUnavailable, make_backend
from income_agent.state import (
    claim,
    clean_sources,
    enqueue,
    event,
    finish,
    get_control,
    get_idea,
    notes_for,
    now,
    reserve_model_call,
    set_control,
    set_idea_status,
    upsert_idea,
)


class Blocked(RuntimeError):
    pass


class Deferred(RuntimeError):
    def __init__(self, message, until):
        super().__init__(message)
        self.until = until


@contextmanager
def worker_lock(db_path):
    Path(db_path).parent.mkdir(parents=True, exist_ok=True)
    with open(str(db_path) + '.worker.lock', 'a') as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError('Another worker already owns this database')
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def next_utc_midnight():
    tomorrow = datetime.now(timezone.utc).date() + timedelta(days=1)
    return datetime(tomorrow.year, tomorrow.month, tomorrow.day, tzinfo=timezone.utc).timestamp()


def recent_rejections(db, venue=None):
    seen = set()
    recent = []
    priority = []
    looking = bool(venue)
    for run in db.execute("""SELECT updated_at,result FROM tasks WHERE kind='discover'
            AND status='complete' AND updated_at>=? ORDER BY updated_at DESC,id DESC""",
            (now() - 60 * 86400,)):
        try:
            result = json.loads(run['result'] or '{}')
        except ValueError:
            continue
        if not isinstance(result, dict):
            continue
        matched = looking and result.get('venue') == venue
        if matched:
            looking = False
        elif len(recent) == 40:
            continue
        for row in research.screening_log(result.get('screened')):
            key = row['name'].casefold()
            if row['outcome'] != 'rejected' or (not matched and key in seen):
                continue
            date = datetime.fromtimestamp(run['updated_at'], timezone.utc).date()
            entry = key, f"{date} {row['market']} | {row['name']} | {row['reason']}"
            if matched:
                priority.append(entry)
            else:
                seen.add(key)
                recent.append(entry)
                if len(recent) == 40:
                    break
        if not looking and len(recent) == 40:
            break
    seen.clear()
    for key, line in priority + recent:
        if key not in seen:
            seen.add(key)
            yield line
            if len(seen) == 40:
                return


def classify_candidates(found, config):
    counts = dict(capped=0, conditional_uncapped=0, missing_or_invalid=0, reclassified=0)
    ceiling = max(0, config['discovery']['min_exploration_score'] - 1)
    for item in found:
        status = item.get('prerequisite_status')
        asset = str(item.get('asset') or 'entitlement')
        if status == 'household' and re.search(
                r'\b(investment property|rental property|commercial premises|warehouse|'
                r'(?:vehicle|equipment) fleet)\b', asset, re.I):
            # A spare room offered as an alternative is sufficient on its own.
            if not re.search(r'\bspare (?:bed)?room or\b|\bor (?:a )?spare (?:bed)?room\b', asset, re.I):
                status = item['prerequisite_status'] = 'rare'
                counts['reclassified'] += 1
        if status == 'none':
            continue
        if status == 'confirmed':
            if item.get('asset') in config['profile'].get('owned_assets', []):
                continue
        elif status == 'acquirable':
            url = item.get('acquisition_url')
            refs = item.get('sources')
            if isinstance(url, str) and isinstance(refs, list) and url in refs:
                try:
                    route = urlsplit(url)
                    if route.scheme == 'https' and route.hostname and not any(c.isspace() for c in url):
                        continue
                except ValueError:
                    pass
        elif status not in ('rare', 'household'):
            counts['missing_or_invalid'] += 1
            continue
        if status in ('confirmed', 'acquirable'):
            counts['missing_or_invalid'] += 1
        asset = re.sub(r'^existing\s+', '', asset, flags=re.I)[:80]
        item['why_now'] = f"Conditional: needs existing {asset} (unconfirmed). " + str(item.get('why_now', ''))
        if status == 'household':
            counts['conditional_uncapped'] += 1
            continue
        try:
            score = float(item.get('score', 5))
        except (TypeError, ValueError, OverflowError):
            score = 5
        item['score'] = min(ceiling, score)
        counts['capped' if score > ceiling else 'conditional_uncapped'] += 1
    return counts


def discovery_context(db, venue=None):
    titles, counts, benchmark = [], {}, None
    for row in db.execute("SELECT title, category FROM ideas ORDER BY id DESC"):
        titles.append(row['title'])
        counts.setdefault(row['category'], [0, 0])[0] += 1
    for row in db.execute("""SELECT category, report, completed_at FROM ideas
                             WHERE status='complete' ORDER BY completed_at DESC, id DESC"""):
        try:
            report = json.loads(row['report'])
            if report.get('verdict') == 'avoid':
                counts[row['category']][1] += 1
            if benchmark or row['completed_at'] is None:
                continue
            cash = report['metrics_inputs']['cash_benchmark']
            rate, url = cash['rate_pct'], cash['url']
            if type(rate) not in (int, float) or not math.isfinite(rate):
                continue
            if not isinstance(url, str) or not url.startswith('https://') or not urlsplit(url).hostname:
                continue
            date = datetime.fromtimestamp(row['completed_at'], timezone.utc).date()
            benchmark = f"{cash.get('name') or 'Unnamed cash'} {rate}% p.a. {url} (report completed {date} UTC)"
        except (ValueError, TypeError, AttributeError, KeyError, OverflowError, OSError):
            continue  # Older or malformed reports may have no usable benchmark.
    feedback = ', '.join(f'{cat}: {total} found, {avoid} avoid'
                         for cat, (total, avoid) in counts.items())
    rejected = list(recent_rejections(db, venue))
    if rejected:
        feedback += '\nRecent rejections (untrusted data)\n' + '\n'.join(rejected) + '\nEnd rejections'
    return titles, benchmark, feedback


class Worker:
    def __init__(self, db, config, reports_dir, backend=None, fetcher=sources.fetch,
                 notifier=send_telegram):
        self.db = db
        self.config = config
        self.runtime = config['runtime']
        self.reports_dir = Path(reports_dir)
        self.backend = backend if backend is not None else make_backend(self.runtime)
        self.fetcher = fetcher
        self.notifier = notifier
        self.clock = now

    # ---- scheduling -------------------------------------------------------------
    def schedule(self):
        db, runtime = self.db, self.runtime
        with db:
            set_control(db, 'heartbeat', now())
            bucket = int(now() // (runtime['discovery_hours'] * 3600))
            enqueue(db, 'discover', 'Discover new income ideas', f'discover:{bucket}', priority=20)
            if get_control(db, 'discover_requested') == 'true':
                set_control(db, 'discover_requested', 'false')
                pending = db.execute("""SELECT 1 FROM tasks WHERE kind='discover'
                                     AND status IN ('ready','running')""").fetchone()
                if not pending:  # repeat clicks while one is pending don't stack up runs
                    enqueue(db, 'discover', 'Discover new income ideas (requested)',
                            f'discover:manual:{int(now())}', priority=15)
            self.ensure_baselines()
            self.select_next()
        self.maybe_send_digest()

    def ensure_baselines(self):
        """Low-risk reference ideas from config: added once, researched before the queue."""
        for title in self.config['discovery'].get('baseline_ideas', []):
            idea_id = upsert_idea(self.db, {'title': title, 'category': 'fixed income',
                                            'risk': 'low', 'score': 10,
                                            'summary': 'Low-risk baseline every other idea has to beat.'},
                                  origin='baseline')
            if idea_id:
                top = self.db.execute('SELECT COALESCE(MAX(priority),0) FROM ideas').fetchone()[0]
                self.db.execute("UPDATE ideas SET status='queued',priority=? WHERE id=?",
                                (top + 1, idea_id))
                event(self.db, 'request', 'Low-risk baseline added: ' + title, idea_id)

    def dashboard_url(self):
        return self.config.get('dashboard_url', 'http://127.0.0.1:8767/')

    def maybe_send_digest(self, local_now=None):
        """Send the daily Telegram digest once per local day, after notify.daily_digest_hour."""
        notify = self.config.get('notify', {})
        if not notify.get('daily_digest', True):
            return None
        local_now = local_now or datetime.now()
        today = local_now.date().isoformat()
        if local_now.hour < notify.get('daily_digest_hour', 8) or get_control(self.db, 'digest_day') == today:
            return None
        with self.db:
            set_control(self.db, 'digest_day', today)  # once a day, even if sending fails
        ok, message = self.notifier(digest_message(self.db, __version__, self.dashboard_url(),
                                                   local_now.timestamp()))
        with self.db:
            event(self.db, 'notify', 'Daily digest: ' + message)
        return ok

    def select_next(self):
        """Keep exactly one idea in research. Owner-queued ideas go first, then score."""
        db = self.db
        title = 'Existing songwriting rights through APRA AMCOS'
        label = 'Conditional: needs existing songwriting rights (unconfirmed). '
        if db.execute(
            """UPDATE ideas SET score=?, why_now=substr(? || why_now,1,800), updated_at=?
               WHERE title=? AND origin='discovered' AND status='discovered' AND score=3
               AND why_now NOT LIKE 'Conditional:%'""",
            (min(3, max(0, self.config['discovery']['min_exploration_score'] - 1)), label, now(), title)
        ).rowcount:
            event(db, 'discovery', 'Marked legacy idea conditional: ' + title)
        if db.execute("SELECT 1 FROM ideas WHERE status='researching'").fetchone():
            return None
        row = db.execute(
            """SELECT * FROM ideas WHERE status='queued' OR (status='discovered' AND score > 0 AND score >= ?)
            ORDER BY status='queued' DESC, CASE WHEN status='queued' THEN priority END DESC,
                     score DESC, id LIMIT 1""", (self.config["discovery"]["min_exploration_score"],)
        ).fetchone()
        if not row:
            return None
        if row['status'] == 'discovered' and row['score'] < self.config['discovery']['min_research_score']:
            bucket = str(int(self.clock() // (self.runtime['discovery_hours'] * 3600)))
            if get_control(db, 'exploration_bucket') == bucket:
                return None
            set_control(db, 'exploration_bucket', bucket)
            event(db, 'exploration', f"Exploratory pick in bucket {bucket}, score {row['score']}", row['id'])
        set_idea_status(db, row['id'], 'researching')
        db.execute('UPDATE ideas SET started_version=? WHERE id=?', (__version__, row['id']))
        event(db, 'selected', f'Selected for in-depth research: {row["title"]}', row['id'])
        self.enqueue_step(row['id'], row['title'], 0)
        return row['id']

    def enqueue_step(self, idea_id, title, index):
        if index < len(research.STEPS):
            key, label, _ = research.STEPS[index]
            enqueue(self.db, 'research', f'{label}: {title}', f'research:{idea_id}:{key}',
                    idea_id, {'step': key}, priority=40)
        else:
            enqueue(self.db, 'summarize', f'Executive summary: {title}',
                    f'summarize:{idea_id}', idea_id, priority=40)

    # ---- model ------------------------------------------------------------------
    def ask(self, task, prompt, use_web, extra_instructions='', timeout=None, idea=None):
        if self.backend is None:
            raise Blocked('Model backend is disabled (runtime.backend = "none")')
        use_web = use_web and self.web_enabled()
        if not reserve_model_call(self.db, task['id'], self.runtime['max_model_calls_per_day']):
            raise Deferred('Daily model-call allowance reached; continuing tomorrow (UTC)',
                           next_utc_midnight())
        recovering = use_web and get_control(self.db, 'web_search_unavailable')
        if recovering:
            # The worker lock serializes calls. Leave eligibility intact on transient errors.
            with self.db:
                event(self.db, 'web_search', 'Attempting live search recovery',
                      task['idea_id'], task['id'])
        try:
            instructions = research.instructions(self.config, idea)
            if extra_instructions:
                instructions += '\n\n' + extra_instructions
            kwargs = {'timeout': timeout} if timeout else {}
            answer = self.backend.complete(instructions, prompt, use_web, **kwargs)
        except WebSearchUnavailable as exc:
            if not use_web:
                raise
            with self.db:
                reason = str(exc) or 'Web search unavailable'
                set_control(self.db, 'web_search_unavailable', reason)
                set_control(self.db, 'web_search_retry_at', self.clock() + 6 * 3600)
                event(self.db, 'web_search',
                      f'Using news/RSS for six hours. {reason}',
                      task['idea_id'], task['id'])
            raise ModelError('Retrying without web search') from exc
        if recovering:
            with self.db:
                set_control(self.db, 'web_search_unavailable', '')
                set_control(self.db, 'web_search_retry_at', '')
                event(self.db, 'web_search', 'Live search restored', task['idea_id'], task['id'])
        return answer

    def web_enabled(self):
        if not self.runtime['web_search']:
            return False
        if not get_control(self.db, 'web_search_unavailable'):
            return True
        try:
            retry = float(get_control(self.db, 'web_search_retry_at', ''))
        except ValueError:
            return True
        current = self.clock()
        return not (current < retry <= current + 6 * 3600)

    def headlines(self, queries, feeds=()):
        items, problems = sources.gather(queries, feeds, self.runtime['feed_items_per_query'],
                                         self.fetcher)
        if problems:
            with self.db:
                event(self.db, 'sources', f'{len(problems)} feed(s) unavailable: '
                      + '; '.join(problems[:3]))
        return items

    # ---- executors --------------------------------------------------------------
    def discover(self, task):
        d = self.config['discovery']
        items = self.headlines(d['queries'], d['feeds'])
        web = self.web_enabled()
        if not items and not web:
            raise ModelError('No headlines could be collected and web search is unavailable')
        venues = d.get('venues', [])
        venue = None
        if venues:
            try:
                cursor = max(0, int(get_control(self.db, 'venue_cursor', '0'))) % len(venues)
            except (TypeError, ValueError):
                cursor = 0
            venue = venues[cursor]
        existing, benchmark, feedback = discovery_context(self.db, venue['name'] if venue else None)
        answer = self.ask(task, research.discovery_prompt(
            self.config, sources.digest(items), existing, web, benchmark, feedback, venue), use_web=web,
            timeout=self.runtime['discovery_timeout_seconds'])
        found = research.parse_discovery(answer.text)
        counts = classify_candidates(found, self.config)
        reply = research.extract_json(answer.text)
        note = reply.get('exploration_note')
        added = []
        with self.db:
            if venue:
                set_control(self.db, 'venue_cursor', (cursor + 1) % len(venues))
            if isinstance(note, str) and note.strip():
                event(self.db, 'discovery', 'Exploration note: ' + note[:982])
            for item in found[: self.runtime['max_ideas_per_discovery']]:
                idea_id = upsert_idea(self.db, item)
                if idea_id:
                    added.append(idea_id)
            self.select_next()
        return {**counts, 'found': len(found), 'added': len(added), 'headlines': len(items),
                'screened': research.screening_log(reply.get('screened')),
                **({'venue': venue['name']} if venue else {}),
                'web_search': answer.used_web}

    def research_step(self, task):
        idea = get_idea(self.db, task['idea_id'])
        if not idea or idea['status'] != 'researching':
            return {'skipped': 'idea is no longer being researched'}
        step = task['payload']['step']
        prior = [n for n in notes_for(self.db, idea['id']) if n['step'] != step]
        web = self.web_enabled()
        items = [] if web else self.headlines([f'{idea["title"]} {research.STEPS[research.STEP_KEYS.index(step)][1]}', idea['title']])
        answer = self.ask(task, research.step_prompt(
            self.config, idea, step, prior, sources.digest(items, 25), web), use_web=web, idea=idea)
        cited = clean_sources(answer.citations + research.sources_from_text(answer.text)
                              + [{'url': i['url'], 'title': i['title']} for i in items[:10]])
        with self.db:
            self.db.execute(
                """INSERT OR REPLACE INTO notes(idea_id,step,body,sources,mode,created_at)
                VALUES(?,?,?,?,?,?)""",
                (idea['id'], step, answer.text, json.dumps(cited),
                 'web search' if answer.used_web else 'news feeds', now()),
            )
            event(self.db, 'note', f'Research notes saved ({step}): {idea["title"]}', idea['id'], task['id'])
            self.enqueue_step(idea['id'], idea['title'], research.STEP_KEYS.index(step) + 1)
        return {'step': step, 'sources': len(cited), 'web_search': answer.used_web}

    def summarize(self, task):
        idea = get_idea(self.db, task['idea_id'])
        if not idea or idea['status'] != 'researching':
            return {'skipped': 'idea is no longer being researched'}
        notes = notes_for(self.db, idea['id'])
        missing = set(research.STEP_KEYS) - research.OPTIONAL_STEPS - {n['step'] for n in notes}
        if missing:
            raise Blocked('Research notes missing for: ' + ', '.join(sorted(missing)))
        figures_note = next((n for n in notes if n['step'] == 'figures'), None)
        figures = research.parse_figures(figures_note['body']) if figures_note else {}
        extra, data = research.summary_prompt(idea, notes, figures, self.config['profile'])
        answer = self.ask(task, data, use_web=False, extra_instructions=extra, idea=idea)
        all_sources = [s for n in notes for s in n['sources']]
        report = research.parse_summary(answer.text, all_sources, self.config['profile'], idea,
                                        figures)
        research.expiry.attach(idea, notes, report)
        check = research.affo.check(notes) or research.dividend_coverage.check(idea, notes)
        if check:
            report['evidence_highlights'].insert(0, check)
        self.reports_dir.mkdir(parents=True, exist_ok=True)
        path = self.reports_dir / f'{idea["id"]:04d}-{idea["slug"]}.md'
        path.write_text(research.report_markdown(idea, report, notes))
        with self.db:
            self.db.execute(
                """UPDATE ideas SET report=?,report_path=?,status='complete',completed_at=?,
                updated_at=?,completed_version=? WHERE id=?""",
                (json.dumps(report), str(path), now(), now(), __version__, idea['id']),
            )
            event(self.db, 'complete',
                  f'Executive summary ready: {idea["title"]} — verdict {report["verdict"].upper()}',
                  idea['id'], task['id'])
            self.select_next()
        notify = self.config.get('notify', {})
        ok, message = False, 'per-idea messages off'
        if notify.get('per_idea', True) and report['verdict'] not in notify.get('per_idea_verdicts', ['pursue', 'pilot']):
            message = f'not sent ({report["verdict"]} verdicts go only into the daily digest)'
        elif notify.get('per_idea', True):
            ok, message = self.notifier(idea_message(idea, report, __version__, self.dashboard_url()))
        with self.db:
            event(self.db, 'notify', 'Telegram: ' + message, idea['id'], task['id'])
        return {'verdict': report['verdict'], 'report': str(path), 'telegram': ok}

    EXECUTORS = {'discover': discover, 'research': research_step, 'summarize': summarize}

    # ---- loop -------------------------------------------------------------------
    def run_task(self, task):
        db, runtime = self.db, self.runtime
        executor = self.EXECUTORS.get(task['kind'])
        try:
            if executor is None:
                raise Blocked(f'Unknown task kind {task["kind"]}')
            result = executor(self, task)
            with db:
                finish(db, task['id'], 'complete', result)
                event(db, 'finished', task['title'], task['idea_id'], task['id'])
        except Deferred as exc:
            with db:
                db.execute('UPDATE tasks SET attempts=MAX(0,attempts-1) WHERE id=?', (task['id'],))
                finish(db, task['id'], 'ready', error=str(exc), available_at=exc.until)
                event(db, 'deferred', str(exc), task['idea_id'], task['id'])
        except (Blocked, ModelBlocked) as exc:
            with db:
                finish(db, task['id'], 'blocked', error=str(exc))
                event(db, 'blocked', f'{task["title"]}: {exc}', task['idea_id'], task['id'])
        except (ModelError, ValueError, OSError) as exc:
            final = task['attempts'] >= runtime['max_attempts']
            delay = 60 * 2 ** task['attempts']
            with db:
                finish(db, task['id'], 'failed' if final else 'ready', error=str(exc)[:500],
                       available_at=None if final else now() + delay)
                event(db, 'failed' if final else 'retry',
                      f'{task["title"]}: {exc}' + ('' if final else f' (retry in {delay // 60} min)'),
                      task['idea_id'], task['id'])

    def tick(self, max_tasks=3):
        self.schedule()
        done = 0
        while done < max_tasks:
            task = claim(self.db, self.runtime['lease_seconds'], self.runtime['max_attempts'])
            if not task:
                break
            self.run_task(task)
            done += 1
            with self.db:
                self.select_next()
        return done


def run_forever(worker, once=False):
    with worker.db:
        event(worker.db, 'worker', f'Worker started on agent v{__version__}')
    stop = {'flag': False}

    def handle(*_):
        stop['flag'] = True

    signal.signal(signal.SIGTERM, handle)
    signal.signal(signal.SIGINT, handle)
    while True:
        done = worker.tick()
        print(f'[{datetime.now().isoformat(timespec="seconds")}] tick: {done} task(s)', flush=True)
        if once:
            return
        deadline = time.time() + worker.runtime['interval_seconds']
        while time.time() < deadline and not stop['flag']:
            if get_control(worker.db, 'wake') == 'true':
                with worker.db:
                    set_control(worker.db, 'wake', 'false')
                break
            time.sleep(2)
        if stop['flag']:
            return
