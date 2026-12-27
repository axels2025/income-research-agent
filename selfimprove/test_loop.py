"""Protected tests for the self-improvement supervisor (no Codex calls or network)."""

import sqlite3
import unittest
import tempfile
from pathlib import Path
from unittest.mock import patch

from selfimprove import loop


class PlannerTests(unittest.TestCase):
    valid = '# Proposed improvement\nFix allowlist\n# Plan\nAdd tests\nDIAGNOSIS: AGENT'
    invalid = """_Written by Codex._

# Evaluation

The command allowlist prevents reading README.md, the cycle evidence files and Git history. No separate repository text reader is available. I cannot verify research quality, health problems or outstanding owner requests.

# Proposed improvement

Defer selection until the required evidence is accessible.

# Plan

Obtain read-only access to the specified files and Git history, then complete the health assessment, request prioritisation, financial fact-checking and implementation plan.

# Expected effect & acceptance criteria

A single evidence-backed improvement with measurable acceptance criteria and offline regression tests.

# Risks

Selecting an improvement now could overlook a mandatory repair or repeat a rejected proposal. The health diagnosis remains unverified.

DIAGNOSIS: UNKNOWN"""

    def test_structure(self):
        self.assertTrue(loop.plan_problem(self.invalid))
        self.assertFalse(loop.plan_problem(self.valid))
        self.assertTrue(loop.plan_problem(self.valid.replace('Add tests', '')))
        self.assertTrue(loop.plan_problem(self.valid.replace('Fix allowlist', '')))
        short = '# Proposed improvement\nWait\nDIAGNOSIS: TRANSIENT'
        self.assertFalse(loop.plan_problem(short, repair=True))
        self.assertTrue(loop.plan_problem(short))

    def test_rules(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(loop.os.environ, OPENAI_API_KEY='fake'):
            root = Path(tmp)
            def run(cmd, **kwargs):
                Path(cmd[cmd.index('-o') + 1]).write_text('output')
                return loop.subprocess.CompletedProcess(cmd, 0, '', '')

            for role, edit, mode in [('plan', None, ':read-only'), ('implement', root, ':workspace')]:
                with patch.object(loop.subprocess, 'run', side_effect=run) as call:
                    loop.run_codex(role, '', root, root, edit)
                cmd = call.call_args.args[0]
                self.assertNotIn('--sandbox', cmd)  # it would override the profile below
                self.assertIn('default_permissions="improver"', cmd)
                rules = next(c for c in cmd if c.startswith('permissions.improver='))
                self.assertIn(f'extends="{mode}"', rules)
                self.assertIn(f'"{loop.cases.PRIVATE_DIR}"="deny"', rules)
                for phrase in ('cat', 'git log', 'Never commit, push', 'or read secrets',
                               'Write only inside ' + (str(root) if edit else 'nowhere')):
                    self.assertIn(phrase, call.call_args.kwargs['input'])

    def cycle(self, second):
        from income_agent.state import open_db
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            folder = root / '0001'
            folder.mkdir()
            (folder / 'run.md').touch()
            path = root / 'test.db'
            answers = iter([self.invalid, second, 'VERDICT: REJECT'])
            def agent(role, *args):
                answer = next(answers)
                (folder / f'{role}.codex.log').write_text(answer)
                return answer

            with patch.multiple(loop, CYCLES=root, WORKTREES=root, git=lambda *a, **k: '',
                                db_connect=lambda: open_db(path)), patch.object(
                                    loop, 'run_agent', side_effect=agent) as calls:
                try:
                    loop.Supervisor.run_cycle(None, None, health='ok')
                except RuntimeError as exc:
                    self.assertIn('Invalid planner response', str(exc))
            self.assertEqual((folder / 'plan.first.codex.log').read_text(), self.invalid)
            self.assertIn('valid DIAGNOSIS', calls.call_args_list[1].args[1])
            db = open_db(path)
            row = db.execute('SELECT * FROM improvements').fetchone()
            db.close()
            return row, [call.args[0] for call in calls.call_args_list]

    def test_retry(self):
        row, roles = self.cycle(self.valid)
        self.assertEqual(roles, ['plan', 'plan', 'critique'])
        self.assertEqual(row['plan'], self.valid)

    def test_failure(self):
        row, roles = self.cycle('network rate limit')
        self.assertEqual(roles, ['plan', 'plan'])
        self.assertEqual(row['status'], 'failed')
        self.assertFalse(row['plan'])


class TestOutagesAndRejections(unittest.TestCase):
    """An outside outage pauses a cycle; a rejected implementation fails it."""

    def run_cycle(self, agent, verify=None, git=lambda *a, **k: ''):
        from income_agent.state import open_db
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / 'test.db'
            supervisor = loop.Supervisor.__new__(loop.Supervisor)
            supervisor.children = loop.Children()
            if verify:
                supervisor.verify = verify
            with patch.multiple(loop, CYCLES=root, WORKTREES=root / 'trees', git=git,
                                db_connect=lambda: open_db(path), run_agent=agent,
                                telegram=lambda text: None):
                try:
                    supervisor.run_cycle(None, health='ok')
                except RuntimeError:
                    pass
            db = open_db(path)
            row = db.execute('SELECT * FROM improvements').fetchone()
            db.close()
            return row

    def test_exhausted_quota_pauses_instead_of_failing(self):
        for message in ('Quota exceeded. Check your plan and billing details.',
                        'You exceeded your current quota, please check your plan',
                        'insufficient_quota', 'Your workspace is out of credits',
                        'stream disconnected before completion'):
            def agent(*args, message=message, **kwargs):
                raise RuntimeError(f'plan agent (codex) failed: {message}')
            row = self.run_cycle(agent)
            self.assertEqual(row['status'], 'resume', message)
            self.assertTrue(row['retry_after'])

    def test_rejected_implementation_is_never_mistaken_for_an_outage(self):
        answers = {'plan': PlannerTests.valid, 'critique': 'VERDICT: APPROVE'}

        def verify(*args):
            raise loop.VerifyError('make test failed: AssertionError: network rate limit, timed out')

        row = self.run_cycle(lambda role, *a, **k: answers.get(role, 'done'), verify)
        self.assertEqual(row['status'], 'failed')

    def test_decorated_diagnosis_is_accepted_and_understood(self):
        body = '# Proposed improvement\nFix it\n# Plan\nAdd tests\n'
        for last in ('**DIAGNOSIS: NONE**', '`DIAGNOSIS: NONE`', 'DIAGNOSIS: **NONE**',
                     '**DIAGNOSIS:** NONE', 'DIAGNOSIS: NONE.'):
            self.assertEqual(loop.plan_problem(body + last), '', last)
        for last in ('DIAGNOSIS: UNKNOWN', 'DIAGNOSIS: AGENT | NONE', 'I think DIAGNOSIS: NONE'):
            self.assertTrue(loop.plan_problem(body + last), last)
        row = self.run_cycle(lambda role, *a, **k: body + '**DIAGNOSIS: SUPERVISOR**')
        self.assertEqual(row['status'], 'needs_attention')


class TestLoop(unittest.TestCase):
    def test_porcelain_paths_keep_first_character(self):
        raw = ' M README.md\0 M config/agent.toml\0?? tests/new.py\0R  docs/b.md\0docs/a.md\0'
        self.assertEqual(loop.parse_porcelain_z(raw),
                         ['README.md', 'config/agent.toml', 'tests/new.py', 'docs/b.md', 'docs/a.md'])

    def test_prompts_render(self):
        values = dict(cycle_id=1, version='0.1.0', cycle_dir='/tmp/c', next_version='0.2.0',
                      mode=loop.REPAIR_MODE.format(trigger='cycle:3', cycle_dir='/tmp/c'))
        for name in ('plan', 'critique'):
            self.assertIn('health.md', loop.render(name, **values))
        self.assertIn('DIAGNOSIS:', loop.render('plan', **values))
        self.assertIn('boom', loop.render('fix', worktree='/tmp/w', error='boom', **values))
        text = loop.render('implement', worktree='/tmp/w', verdict='REVISE', **values)
        self.assertIn('"headline"', text)
        self.assertIn('0.2.0', text)
        self.assertIn('DECISION: KEEP', loop.render('review', version='0.2.0', base_version='0.1.0',
                                                    headline='h', cycle_dir='/tmp/c'))

    def test_path_rules(self):
        for ok in ('src/income_agent/research.py', 'tests/test_x.py', 'docs/a.md', 'config/agent.toml',
                   'README.md', 'src/income_agent/static/app.js'):
            self.assertTrue(loop.path_allowed(ok), ok)
        for bad in ('selfimprove/guard.py', 'scripts/with-keychain.sh', 'agent', 'improver', 'AGENTS.md',
                    '.gitignore', 'Makefile', 'pyproject.toml', 'data/agent.sqlite3'):
            self.assertFalse(loop.path_allowed(bad), bad)

    def test_next_version_skips_used_numbers(self):
        db = sqlite3.connect(':memory:')
        db.executescript(loop.IMPROVEMENTS_SCHEMA)
        db.execute("INSERT INTO improvements(version,status,started_at,updated_at) VALUES('0.7.0','rolled_back',0,0)")
        saved = (loop.current_version, loop.git)
        loop.current_version = lambda *a: '0.6.0'  # independent of the installed version
        loop.git = lambda *a, **k: ''
        try:
            self.assertEqual(loop.next_version(db), '0.8.0')
        finally:
            loop.current_version, loop.git = saved

    def test_backend_check_reads_only_the_runtime_table(self):
        live = (loop.ROOT / 'config' / 'agent.toml').read_text()
        self.assertTrue(loop.backend_is_codex(live))
        self.assertFalse(loop.backend_is_codex(live.replace('backend = "codex"', 'backend = "none"')))
        self.assertFalse(loop.backend_is_codex('[runtime]\nweb_search = true\n[other]\nbackend = "codex"\n'))
        self.assertFalse(loop.backend_is_codex('[other]\nbackend = "codex"\n'))
        self.assertTrue(loop.backend_is_codex('[runtime]\nx = [1, 2]\nbackend = "codex"  # note\n'))

    def test_schema_matches_agent(self):
        from income_agent.state import IMPROVEMENTS_SCHEMA
        self.assertEqual(' '.join(IMPROVEMENTS_SCHEMA.split()), ' '.join(loop.IMPROVEMENTS_SCHEMA.split()))


class TestModelRouting(unittest.TestCase):
    def setUp(self):
        self.calls = []
        self.saved = (loop.run_codex, loop.run_claude, loop.shutil.which, dict(loop.FALLBACK))
        loop.shutil.which = lambda name: f'/bin/{name}'
        loop.run_codex = lambda role, *a, **k: self.calls.append(('codex', role)) or 'codex text'
        loop.run_claude = lambda role, *a, **k: self.calls.append(('claude', role)) or 'claude text'
        loop.FALLBACK['claude_blocked_until'] = 0.0

    def tearDown(self):
        loop.run_codex, loop.run_claude, loop.shutil.which, saved = self.saved
        loop.FALLBACK.update(saved)

    def test_codex_builds_and_claude_judges(self):
        for role in ('plan', 'implement', 'fix'):
            self.assertEqual(loop.run_agent(role, 'p', '/tmp', [], None), 'codex text')
        for role in ('critique', 'review'):
            self.assertEqual(loop.run_agent(role, 'p', '/tmp', [], None), 'claude text')
        self.assertEqual([c[0] for c in self.calls], ['codex'] * 3 + ['claude'] * 2)

    def test_claude_limit_falls_back_to_codex_and_is_flagged(self):
        def limited(*a, **k):
            raise RuntimeError("You've hit your usage limit · resets 3pm")
        loop.run_claude = limited
        text = loop.run_agent('review', 'p', '/tmp', [], None)
        self.assertIn(loop.SAME_FAMILY_NOTE, text)
        self.assertGreater(loop.FALLBACK['claude_blocked_until'], loop.time.time())

    def test_missing_codex_fails_closed(self):
        loop.shutil.which = lambda name: None
        with self.assertRaises(RuntimeError):
            loop.run_agent('plan', 'p', '/tmp', [], None)
        self.assertEqual(self.calls, [])


class TestQualityGate(unittest.TestCase):
    """bench_gate with the known-answer runner replaced (no model calls)."""

    def setUp(self):
        from income_agent.state import open_db
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.db = open_db(self.dir / 'a.sqlite3')
        self.addCleanup(self.db.close)
        self.db.row_factory = sqlite3.Row
        self.db.execute("""INSERT INTO improvements(id,status,headline,started_at,updated_at)
                        VALUES(7,'running','Better yields',1,1)""")
        self.sup = loop.Supervisor.__new__(loop.Supervisor)
        self.git = []
        for name, value in (('LEDGER', self.dir / 'ledger.jsonl'), ('record_event', lambda *a, **k: None),
                            ('WORKTREES', self.dir), ('git', lambda *a, **k: self.git.append(a) or '')):
            p = patch.object(loop, name, value)
            p.start()
            self.addCleanup(p.stop)

    def gate(self, accept, route='improve', paths=('src/income_agent/research.py',)):
        def record(score, family):
            return {'id': family + '-1', 'family': family, 'kind': 'analysis', 'score': score, 'critical': 0,
                    'failed': ['recurring yield'], 'calls': 7, 'prompt_chars': 10}
        base = {f: record(.5, f) for f in ('good_fund', 'hidden')}
        cand = {f: record(.7, f) for f in ('good_fund', 'hidden')}
        decision = dict(loop.gate.decide(base, cand), accept=accept, reasons=[] if accept else ['noise'])
        with patch.object(loop.fullbench, 'acceptance', return_value=(decision, base, cand)) as self.run:
            return self.sup.bench_gate(self.db, 7, self.dir / 'wt', list(paths), self.dir, '0.7.0', route, 'analysis')

    def test_dashboard_change_needs_no_proof_and_claims_none(self):
        text, proven = self.gate(True, paths=['src/income_agent/dashboard.py'])
        self.assertIn('No quality claim', text)
        self.assertFalse(proven)
        self.run.assert_not_called()

    def test_unproven_change_is_dropped_and_remembered(self):
        with self.assertRaisesRegex(loop.NotProven, 'noise'):
            self.gate(False)
        self.assertIn('0.500 → 0.700', loop.evidence_markdown(self.db, '0.7.0'))

    def test_proven_change_and_private_results_stay_private(self):
        self.assertTrue(self.gate(True)[1])
        self.assertNotIn('hidden', loop.LEDGER.read_text())
        self.assertIn('good_fund', loop.evidence_markdown(self.db, '0.7.0'))

    def test_repairs_are_measured_against_the_last_proven_version(self):
        loop.set_anchor(self.db, '0.5.0')
        self.assertFalse(self.gate(True, 'repair')[1])
        self.assertIn(('worktree', 'add', '--detach', str(self.dir / 'anchor-0007'), 'v0.5.0'), self.git)
        self.gate(True)
        self.assertEqual(self.run.call_args.args[0], loop.ROOT)

    def test_reference_version_starts_live_and_survives_a_rollback(self):
        self.assertEqual(loop.anchor(self.db, '0.7.0'), '0.7.0')
        self.assertEqual(loop.anchor(self.db, '0.8.0'), '0.7.0')  # 0.8.0 shipped as a repair, unproven
        loop.set_anchor(self.db, '0.9.0')
        loop.drop_anchor(self.db, '0.9.0')
        self.assertEqual(loop.anchor(self.db, '0.8.0'), '0.7.0')


class TestLessonsAndDigest(unittest.TestCase):
    def setUp(self):
        import tempfile
        from income_agent.state import open_db
        self.tmp = tempfile.TemporaryDirectory()
        self.db = open_db(f'{self.tmp.name}/a.sqlite3')
        self.db.row_factory = sqlite3.Row
        loop.migrate_improvements(self.db)

    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()

    def add(self, status, headline, error='', review='', version=''):
        t = loop.time.time()
        self.db.execute("""INSERT INTO improvements(status,headline,error,review,version,started_at,updated_at)
                        VALUES(?,?,?,?,?,?,?)""", (status, headline, error, review, version, t, t))
        self.db.commit()

    def test_lessons_list_rejected_and_rolled_back_but_not_transient(self):
        self.add('rolled_back', 'Faster figures', review='Reports lost sources.\nDECISION: ROLLBACK')
        self.add('rejected', 'Bigger prompt', error='Quality check: 80 → 60')
        self.add('failed', 'Usage', error='Codex research call timed out')
        self.add('kept', 'Good one', version='0.8.0')
        text = loop.history_markdown(self.db)
        self.assertIn('Lessons learned', text)
        self.assertIn('Faster figures', text)
        self.assertIn('Bigger prompt', text)
        lessons = text.split('## Cycle')[0]
        self.assertNotIn('Usage', lessons)

    def test_weekly_digest_once_on_monday_morning(self):
        from datetime import datetime
        self.add('kept', 'Good one', version='0.8.0')
        sent = []
        saved, loop.telegram = loop.telegram, sent.append
        try:
            sup = loop.Supervisor.__new__(loop.Supervisor)
            self.assertIsNone(sup.maybe_weekly_digest(self.db, datetime(2026, 12, 21, 7, 0)))   # Monday, too early
            self.assertIn('v0.8.0 kept', sup.maybe_weekly_digest(self.db, datetime(2026, 12, 21, 9, 0)))
            self.assertIsNone(sup.maybe_weekly_digest(self.db, datetime(2026, 12, 21, 15, 0)))  # once a week
            self.assertIsNone(sup.maybe_weekly_digest(self.db, datetime(2026, 12, 22, 9, 0)))   # Tuesday
            self.assertEqual(len(sent), 1)
        finally:
            loop.telegram = saved


class TestHealth(unittest.TestCase):
    def setUp(self):
        import tempfile
        from income_agent.state import open_db
        self.tmp = tempfile.TemporaryDirectory()
        self.db = open_db(f'{self.tmp.name}/a.sqlite3')
        self.db.row_factory = sqlite3.Row
        loop.migrate_improvements(self.db)
        self.sent = []
        self._telegram, loop.telegram = loop.telegram, self.sent.append
        self.sup = loop.Supervisor.__new__(loop.Supervisor)
        self.sup.children = loop.Children()

    def tearDown(self):
        loop.telegram = self._telegram
        self.db.close()
        self.tmp.cleanup()

    def add_cycle(self, status, kind='improve', error='', started=0):
        self.db.execute("""INSERT INTO improvements(status,kind,error,started_at,updated_at)
                        VALUES(?,?,?,?,?)""", (status, kind, error, started, started))
        self.db.commit()

    def add_task(self, kind, status, idea=None, age=10):
        at = loop.time.time() - age
        return self.db.execute("""INSERT INTO tasks
            (kind,title,dedupe_key,payload,status,idea_id,created_at,updated_at,lease_until)
            VALUES(?, 'test', hex(randomblob(8)), '{}', ?, ?, ?, ?, ?)""",
            (kind, status, idea, at, at, at)).lastrowid

    def test_discovery_recovery_is_informational(self):
        self.add_task('discover', 'failed')
        self.add_task('discover', 'blocked')
        self.add_task('discover', 'complete', age=1)
        problems, report = loop.health_report(self.db)
        self.assertEqual(problems, [])
        self.assertIn('## Superseded tasks', report)
        self.assertIn('Task 1 (discover, failed)', report)
        self.assertIn('Task 2 (discover, blocked)', report)
        self.assertIsNone(self.sup.repair_job(self.db))

    def test_unresolved_and_stuck_tasks_keep_signatures(self):
        self.add_task('discover', 'failed')
        self.add_task('discover', 'complete', age=20)
        self.add_task('research', 'failed', 1)
        self.add_task('research', 'complete', 2, age=1)
        self.add_task('summarize', 'blocked', 1)
        self.add_task('summarize', 'complete', 2, age=1)
        self.add_task('research', 'running', 2, age=900)
        self.add_task('research', 'complete', 2, age=1)
        self.assertEqual([s for s, _ in loop.health_report(self.db)[0]],
                         ['task:1:failed', 'task:3:failed', 'task:5:blocked', 'task:7:running'])
        self.add_task('research', 'complete', 1, age=1)
        self.add_task('summarize', 'complete', 1, age=1)
        self.assertEqual([s for s, _ in loop.health_report(self.db)[0]],
                         ['task:1:failed', 'task:7:running'])

    def test_healthy_run_has_no_problems(self):
        self.add_cycle('kept')
        problems, text = loop.health_report(self.db)
        self.assertEqual(problems, [])
        self.assertIn('No problems found', text)
        self.assertIsNone(self.sup.repair_job(self.db))

    def test_failed_cycle_and_failed_task_are_reported(self):
        self.add_cycle('failed', error='Change outside allowed paths: x')
        t = loop.time.time()
        self.db.execute("""INSERT INTO tasks(kind,title,dedupe_key,payload,status,attempts,error,created_at,updated_at)
                        VALUES('research','Risks','k','{}','blocked',1,'content filter',?,?)""", (t, t))
        self.db.commit()
        sigs = [sig for sig, _ in loop.health_report(self.db)[0]]
        self.assertEqual(sigs[0], 'cycle:1')
        self.assertTrue(sigs[1].startswith('task:'))

    def test_failed_cycle_triggers_one_repair(self):
        self.add_cycle('failed', error='make test failed')
        job = self.sup.repair_job(self.db)
        self.assertEqual(job[3:5], ('repair', 'cycle:1'))
        self.db.execute("INSERT INTO improvements(status,kind,trigger,started_at,updated_at) "
                        "VALUES('resolved','repair','cycle:1',0,0)")
        self.db.commit()
        self.assertIsNone(self.sup.repair_job(self.db))  # same problem is repaired only once

    def test_failed_repair_escalates_instead_of_looping(self):
        self.add_cycle('failed', kind='repair', error='still broken')
        self.assertIsNone(self.sup.repair_job(self.db))
        row = self.db.execute("SELECT * FROM improvements ORDER BY id DESC LIMIT 1").fetchone()
        self.assertEqual((row['status'], row['trigger']), ('needs_attention', 'cycle:1'))
        self.assertEqual(len(self.sent), 1)
        self.assertIsNone(self.sup.repair_job(self.db))
        self.assertEqual(len(self.sent), 1)  # escalated once

    def test_escalation_notes_do_not_use_up_daily_cycles(self):
        t = loop.time.time() - 1
        for status in ('needs_attention', 'resolved'):
            for _ in range(loop.SETTINGS['max_cycles_per_day']):
                self.db.execute("""INSERT INTO improvements(status,kind,trigger,base_version,started_at,updated_at)
                                VALUES(?,'repair','cycle:9','',?,?)""", (status, t, t))
        self.db.commit()
        self.assertTrue(self.sup.capacity(self.db, 0))
        for _ in range(loop.SETTINGS['max_cycles_per_day']):
            self.db.execute("""INSERT INTO improvements(status,kind,base_version,started_at,updated_at)
                            VALUES('failed','improve','0.6.0',?,?)""", (t, t))
        self.db.commit()
        self.assertFalse(self.sup.capacity(self.db, 0))

    def test_smoke_test_ignores_shutdown(self):
        class Dead:
            def poll(self):
                return 0
        self.sup.children.procs = {'worker': Dead()}
        self.sup.stop = True
        loop.time.sleep, saved = (lambda s: None), loop.time.sleep
        try:
            self.assertIsNone(self.sup.smoke_test(self.db, 0))
            self.sup.stop = False
            self.assertIn('worker exited', self.sup.smoke_test(self.db, 0))
        finally:
            loop.time.sleep = saved

    def test_transient_errors(self):
        self.assertTrue(loop.TRANSIENT.search("plan agent failed: You've hit your 5-hour limit · resets 12:20pm"))
        self.assertTrue(loop.TRANSIENT.search('implement agent timed out after 60 min'))
        self.assertFalse(loop.TRANSIENT.search('Change outside allowed paths: README.md'))


if __name__ == '__main__':
    unittest.main()


class TestDiscoveryFocus(unittest.TestCase):
    def setUp(self):
        import tempfile
        from income_agent.state import open_db
        self.tmp = tempfile.TemporaryDirectory()
        self.db = open_db(f'{self.tmp.name}/a.sqlite3')
        self.db.row_factory = sqlite3.Row
        loop.migrate_improvements(self.db)

    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()

    def add_cycle(self, kind='improve', trigger='', base='0.1.0', status='kept'):
        self.db.execute("""INSERT INTO improvements(status,kind,trigger,base_version,started_at,updated_at)
                        VALUES(?,?,?,?,1,1)""", (status, kind, trigger, base))
        self.db.commit()

    def test_one_cycle_in_three_focuses_on_discovery(self):
        self.assertEqual(loop.choose_focus(self.db), 'research')       # no history yet
        self.add_cycle()
        self.assertEqual(loop.choose_focus(self.db), 'research')
        self.add_cycle()
        self.add_cycle(kind='repair')                                   # repairs don't count
        self.add_cycle(kind='repair', base='', status='needs_attention')  # nor escalation notes
        self.assertEqual(loop.choose_focus(self.db), 'discovery')
        self.add_cycle(trigger=loop.DISCOVERY_FOCUS, status='rejected')  # a failed attempt counts
        self.assertEqual(loop.choose_focus(self.db), 'research')
        self.add_cycle()
        self.assertEqual(loop.choose_focus(self.db), 'research')
        self.add_cycle()
        self.assertEqual(loop.choose_focus(self.db), 'discovery')

    def test_unproven_cycles_in_a_row_lead_to_simplifying(self):
        self.add_cycle(status='rejected')
        self.add_cycle(status='rejected')
        self.assertEqual(loop.choose_focus(self.db), 'simplify')
        self.add_cycle(trigger=loop.SIMPLIFY_FOCUS, status='rejected')
        self.assertEqual(loop.choose_focus(self.db), 'discovery')
        self.assertIn('at least 5%', loop.SIMPLIFY_MODE.format(cycle_dir='/tmp/c'))

    def test_cycle_runs_without_a_new_idea_after_a_while(self):
        from income_agent.state import upsert_idea
        idea = upsert_idea(self.db, {'title': 'Idea A'})
        self.db.execute("UPDATE ideas SET status='complete',completed_at=1 WHERE id=?", (idea,))
        self.add_cycle()
        self.db.execute('UPDATE improvements SET evaluated_idea_id=?', (idea,))
        sup = loop.Supervisor.__new__(loop.Supervisor)
        self.assertEqual(sup.cycle_job(self.db)[1], idea)
        self.db.execute('UPDATE improvements SET started_at=?', (loop.time.time() - 2 * 3600,))
        self.assertIsNone(sup.cycle_job(self.db))

    def test_cycle_job_passes_focus_and_history_shows_it(self):
        from income_agent.state import upsert_idea
        idea = upsert_idea(self.db, {'title': 'Idea A', 'category': 'options'})
        self.db.execute("UPDATE ideas SET status='complete',completed_at=1 WHERE id=?", (idea,))
        self.add_cycle()
        self.add_cycle()
        saved = loop.SETTINGS['min_minutes_between_cycles']
        loop.SETTINGS['min_minutes_between_cycles'] = 0
        try:
            sup = loop.Supervisor.__new__(loop.Supervisor)
            job = sup.cycle_job(self.db)
        finally:
            loop.SETTINGS['min_minutes_between_cycles'] = saved
        self.assertEqual(job[1:], (idea, None, 'improve', loop.DISCOVERY_FOCUS))
        self.add_cycle(trigger=loop.DISCOVERY_FOCUS)
        self.assertIn('focus: discovery', loop.history_markdown(self.db))

    def test_discovery_mode_prompt_renders(self):
        mode = loop.DISCOVERY_MODE.format(cycle_dir='/tmp/c')
        self.assertIn('/tmp/c/discovery.md', mode)
        self.assertIn('open-minded', mode)
        for name in ('plan', 'critique'):
            text = loop.render(name, cycle_id=1, version='0.1.0', cycle_dir='/tmp/c',
                               next_version='0.2.0', mode=mode)
            self.assertIn('discovery.md', text)
        self.assertIn('discovery_after.md', loop.render('review', version='0.2.0', base_version='0.1.0',
                                                        headline='h', cycle_dir='/tmp/c'))

    def test_screening_evidence(self):
        import json
        row = dict(name='Note A', market='ASX', outcome='rejected',
                   reason='No\nprice', url='https://example.org/a')
        self.db.execute("""INSERT INTO tasks(kind,title,dedupe_key,payload,status,result,created_at,updated_at)
            VALUES('discover','d','discover:1','{}','complete',?,1,1)""",
            (json.dumps({'screened': [row, dict(row, outcome='returned')]}),))
        md = loop.discovery_markdown(self.db)
        self.assertIn('screened 2, rejected 1', md)
        self.assertIn('ASX | Note A | No price', md)

    def test_discovery_markdown_summarises_runs_and_ideas(self):
        import json
        from income_agent.state import upsert_idea
        self.db.execute("""INSERT INTO tasks(kind,title,dedupe_key,payload,status,result,created_at,updated_at)
            VALUES('discover','d','discover:1','{}','complete',?,?,?)""",
            (json.dumps({'found': 4, 'added': 3, 'headlines': 30, 'web_search': True, 'venue': 'ASX'}), loop.time.time(),
             loop.time.time()))
        idea = upsert_idea(self.db, {'title': 'Covered call ETF', 'category': 'options', 'risk': 'medium',
                                     'summary': 'NAV\nloss', 'why_now': 'ASX\ncomparison ' + 'x' * 500,
                                     'sources': [{'url': 'https://www.example.com/a'}]})
        self.db.execute("UPDATE ideas SET status='complete',report=? WHERE id=?",
                        (json.dumps({'verdict': 'avoid'}), idea))
        self.db.commit()
        md = loop.discovery_markdown(self.db)
        self.assertIn('venue ASX', md)
        self.assertIn('NAV loss', md)
        self.assertIn('ASX comparison', md)
        self.assertNotIn('x' * 401, md)
        self.assertIn('found 4, added 3', md)
        self.assertIn('Covered call ETF | options | medium', md)
        self.assertIn('example.com', md)
        self.assertIn('avoid 1', md)
        self.assertIn('No discovery run yet', loop.discovery_markdown(
            self._empty_db()))

    def _empty_db(self):
        from income_agent.state import open_db
        db = open_db(f'{self.tmp.name}/b.sqlite3')
        db.row_factory = sqlite3.Row
        return db
