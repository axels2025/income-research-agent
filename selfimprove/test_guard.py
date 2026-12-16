"""PROTECTED tests: cycles may not change this file. They pin the rules every
self-improvement cycle is checked against, so a cycle that edits the supervisor cannot
switch those checks off for itself or for later cycles."""

import json
from pathlib import Path
import subprocess
import tempfile
import unittest

from selfimprove import bench, guard, launcher, loop, scorecard


class TestProtectedRules(unittest.TestCase):
    def test_protected_paths_are_never_allowed(self):
        for bad in ('selfimprove/guard.py', 'selfimprove/launcher.py', 'selfimprove/test_guard.py',
                    'selfimprove/scorecard.py', 'selfimprove/bench.py',
                    'scripts/with-keychain.sh', 'agent', 'improver', 'AGENTS.md', '.gitignore',
                    'Makefile', '.git/config', 'data/agent.sqlite3', 'pyproject.toml'):
            self.assertFalse(guard.path_allowed(bad), bad)

    def test_supervisor_and_agent_paths_are_allowed(self):
        for ok in ('selfimprove/loop.py', 'selfimprove/test_loop.py', 'selfimprove/prompts/plan.md',
                   'src/income_agent/runtime.py', 'tests/test_agent.py', 'config/agent.toml'):
            self.assertTrue(guard.path_allowed(ok), ok)

    def test_supervisor_uses_the_protected_rules(self):
        self.assertIs(loop.path_allowed, guard.path_allowed)
        self.assertIs(loop.backend_is_codex, guard.backend_is_codex)
        self.assertIs(launcher.guard, guard)

    def test_backend_check(self):
        self.assertTrue(guard.backend_is_codex('[runtime]\nbackend = "codex"\n'))
        self.assertFalse(guard.backend_is_codex('[runtime]\nbackend = "none"\n'))
        self.assertFalse(guard.backend_is_codex('[runtime]\nx = 1\n[other]\nbackend = "codex"\n'))

    def test_touches_supervisor(self):
        self.assertTrue(guard.touches_supervisor(['README.md', 'selfimprove/loop.py']))
        self.assertFalse(guard.touches_supervisor(['src/income_agent/runtime.py']))


class TestVerifyRejectsRuleBreaks(unittest.TestCase):
    """Supervisor.verify must reject protected-path and backend changes before running tests."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = Path(self.tmp.name)
        run = lambda *a: subprocess.run(a, cwd=self.repo, check=True, capture_output=True)
        (self.repo / 'src' / 'income_agent').mkdir(parents=True)
        (self.repo / 'config').mkdir()
        (self.repo / 'selfimprove').mkdir()
        (self.repo / 'src' / 'income_agent' / '__init__.py').write_text("__version__ = '0.1.0'\n")
        (self.repo / 'config' / 'agent.toml').write_text('[runtime]\nbackend = "codex"\n')
        (self.repo / 'selfimprove' / 'guard.py').write_text('# rules\n')
        run('git', 'init', '-q')
        run('git', 'add', '-A')
        run('git', '-c', 'user.email=t@t', '-c', 'user.name=t', 'commit', '-qm', 'base')
        (self.repo / 'src' / 'income_agent' / '__init__.py').write_text("__version__ = '0.2.0'\n")
        (self.repo / '.improvement.json').write_text(json.dumps({'headline': 'h', 'changes': ['c']}))
        self.sup = loop.Supervisor.__new__(loop.Supervisor)

    def tearDown(self):
        self.tmp.cleanup()

    def test_protected_file_change_is_rejected(self):
        (self.repo / 'selfimprove' / 'guard.py').write_text('# loosened\n')
        with self.assertRaisesRegex(loop.VerifyError, 'outside allowed paths'):
            self.sup.verify(self.repo, '0.2.0')

    def test_backend_change_is_rejected(self):
        (self.repo / 'config' / 'agent.toml').write_text('[runtime]\nbackend = "none"\n')
        with self.assertRaisesRegex(loop.VerifyError, 'backend'):
            self.sup.verify(self.repo, '0.2.0')


REPORT = {
    'verdict': 'pilot', 'risk_rating': 2, 'one_liner': 'x', 'verdict_reason': 'x', 'risk_summary': 'x',
    'worst_case': 'x', 'tax_notes': 'x', 'how_it_works': ['x'], 'key_risks': ['x'],
    'evidence_highlights': ['x'], 'getting_started': ['x'], 'kill_criteria': ['x'],
    'income': {'expected_range': '1%', 'example': 'x'}, 'open_questions': [],
    'sources': [{'url': 'https://www.rba.gov.au/a'}, {'url': 'https://www.canstar.com.au/b'}],
    'metrics_inputs': {'price': 10.57, 'payments_per_year': 12, 'round_trip_cost_pct': 0.2,
                       'cash_benchmark': {'rate_pct': 4.85}, 'track_record': {}},
}


class TestScorecard(unittest.TestCase):
    def test_figures_count_only_when_grounded_in_notes(self):
        notes = 'Price A$10.57 on 1 Dec; pays 12 times a year; cash 4.85%.'
        good = scorecard.score_report(REPORT, notes)
        self.assertEqual(sorted(good['detail']['grounded']),
                         ['cash_benchmark_rate', 'payments_per_year', 'price_or_yield'])
        self.assertAlmostEqual(good['grounding'], 0.75)
        ungrounded = scorecard.score_report(REPORT, 'no numbers here')
        self.assertLess(ungrounded['composite'], good['composite'])
        self.assertFalse(scorecard.grounded(10.5, 'price 10.57'))  # no partial-number matches

    def test_invalid_summary_scores_zero_and_aggregators_are_not_primary(self):
        self.assertEqual(scorecard.score_report(dict(REPORT, verdict='buy'), '')['composite'], 0.0)
        self.assertEqual(scorecard.score_report(REPORT, '')['primary'], 0.5)

    def test_judge_prompt_is_protected_and_used(self):
        self.assertIn('IDEA <id>: A | B | TIE', scorecard.JUDGE_PROMPT)
        self.assertIn('scorecard.JUDGE_PROMPT', Path(loop.__file__).read_text())


class TestIntegrity(unittest.TestCase):
    def test_live_research_prompts_keep_the_evidence_rules(self):
        text = (loop.ROOT / 'src' / 'income_agent' / 'research.py').read_text()
        self.assertEqual(guard.integrity_findings('', [], text), ([], []))

    def test_weakened_tests_and_large_changes_are_rejected(self):
        text = (loop.ROOT / 'src' / 'income_agent' / 'research.py').read_text()
        diff = ('diff --git a/tests/test_a.py b/tests/test_a.py\n--- a/tests/test_a.py\n+++ b/tests/test_a.py\n'
                '-    def test_x(self):\n-        self.assertEqual(1, 1)\n+        self.skipTest("later")\n')
        hard, warnings = guard.integrity_findings(diff, ['tests/test_b.py'], text)
        self.assertTrue(any('skip' in h for h in hard))
        self.assertTrue(any('removed overall' in h for h in hard))
        self.assertTrue(any('deleted' in h for h in hard))
        big = 'diff --git a/src/x.py b/src/x.py\n--- a/src/x.py\n+++ b/src/x.py\n' + '+x\n' * 900
        self.assertTrue(any('too large' in h for h in guard.integrity_findings(big, [], text)[0]))
        docs = 'diff --git a/docs/x.md b/docs/x.md\n--- a/docs/x.md\n+++ b/docs/x.md\n' + '+x\n' * 900
        self.assertEqual(guard.integrity_findings(docs, [], text)[0], [])
        self.assertTrue(guard.integrity_findings('', [], 'weakened prompts')[0])


class TestBenchRunner(unittest.TestCase):
    def test_summarises_reference_ideas_on_a_copy_of_the_database(self):
        from income_agent.llm import Answer
        from income_agent.state import open_db, upsert_idea
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / 'live.sqlite3'
        db = open_db(path)
        idea = upsert_idea(db, {'title': 'Term deposits'}, origin='owner')
        db.execute("UPDATE ideas SET status='complete',report='{}' WHERE id=?", (idea,))
        for step in ('mechanics', 'evidence', 'risks', 'practical', 'playbook'):
            db.execute("INSERT INTO notes(idea_id,step,body,sources,mode,created_at) VALUES(?,?,?,?,?,0)",
                       (idea, step, 'Price 10.57, 12 payments.', '[]', 'web search'))
        db.commit()
        db.close()

        class Fake:
            def complete(self, instructions, prompt, use_web=False, timeout=None):
                return Answer(json.dumps(REPORT))

        results = bench.run(loop.ROOT / 'config' / 'agent.toml', path, [idea, 999], backend=Fake(), log=lambda m: None)
        self.assertEqual(results[idea]['verdict'], 'pilot')
        self.assertIn('error', results[999])
        live = open_db(path)
        self.assertEqual(live.execute('SELECT status FROM ideas WHERE id=?', (idea,)).fetchone()[0], 'complete')
        live.close()


class TestVerifyIntegrity(TestVerifyRejectsRuleBreaks):
    def test_removed_test_is_rejected_before_tests_run(self):
        run = lambda *a: subprocess.run(a, cwd=self.repo, check=True, capture_output=True)
        (self.repo / 'tests').mkdir()
        (self.repo / 'tests' / 'test_a.py').write_text('def test_a():\n    assert True\n')
        (self.repo / 'src' / 'income_agent' / 'research.py').write_text(
            'x = """' + ' '.join(guard.REQUIRED_RESEARCH_PHRASES) + '"""\n')
        run('git', 'add', '-A')
        run('git', '-c', 'user.email=t@t', '-c', 'user.name=t', 'commit', '-qm', 'tests')
        (self.repo / 'tests' / 'test_a.py').unlink()
        with self.assertRaisesRegex(loop.VerifyError, 'Integrity check failed'):
            self.sup.verify(self.repo, '0.2.0')

    def test_protected_file_change_is_rejected(self):
        pass  # covered by the parent class

    def test_backend_change_is_rejected(self):
        pass  # covered by the parent class


class TestLauncher(unittest.TestCase):
    def test_restart_code_is_shared(self):
        self.assertEqual(guard.RESTART_EXIT_CODE, 75)
        self.assertIn('guard.RESTART_EXIT_CODE', Path(loop.__file__).read_text())


if __name__ == '__main__':
    unittest.main()
