import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from income_agent import llm, state
from income_agent.runtime import Deferred, Worker
from income_agent.settings import load_settings


class SearchRecovery(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.db = state.open_db(self.root / 'test.db')
        self.addCleanup(self.db.close)
        self.config = load_settings(Path('config/agent.toml'))
        self.backend = Mock()
        self.backend.complete.return_value = llm.Answer('notes', used_web=True)
        self.time = 100000
        self.restart()
        with self.db:
            state.upsert_idea(self.db, {'title': 'Test fund'})
            self.worker.select_next()
        self.task = state.claim(self.db, 600, 5)

    def restart(self):
        self.worker = Worker(self.db, self.config, self.root, self.backend, lambda url: b'')
        self.worker.clock = lambda: self.time

    def ask(self, web=True):
        return self.worker.ask(self.task, 'prompt', web)

    def latch(self, retry=None):
        with self.db:
            state.set_control(self.db, 'web_search_unavailable', 'old failure')
            if retry is not None:
                state.set_control(self.db, 'web_search_retry_at', retry)

    def events(self):
        return ' '.join(row[0] for row in self.db.execute(
            "SELECT message FROM events WHERE kind='web_search'"))

    @patch('income_agent.llm.codex_config', return_value=('dummy-value', []))
    @patch('income_agent.llm.subprocess.run')
    def test_transcript_and_redacted_rejection(self, run, config):
        self.worker.backend = llm.CodexBackend(self.worker.runtime)
        result = subprocess.CompletedProcess([], 1, '', 'web search: web_search unsupported\n429 Too Many Requests')
        run.return_value = result
        with self.assertRaises(llm.ModelError) as caught:
            self.ask()
        self.assertIs(type(caught.exception), llm.ModelError)
        self.assertFalse(state.get_control(self.db, 'web_search_unavailable'))
        result.stderr = 'API_KEY=hidden\ndummy-value\nError: tool web_search is not supported'
        with self.assertRaises(llm.ModelError) as caught:
            self.ask()
        self.assertIsInstance(caught.exception.__cause__, llm.WebSearchUnavailable)
        for value in (self.events(), state.get_control(self.db, 'web_search_unavailable')):
            self.assertIn('not supported', value)
            self.assertNotIn('hidden', value)
            self.assertNotIn('dummy-value', value)
        self.assertEqual(state.calls_today(self.db), 2)

    def test_restart_and_recovery(self):
        self.assertEqual(self.worker.runtime['max_model_calls_per_day'], 0)
        self.backend.complete.side_effect = [llm.WebSearchUnavailable('disabled'),
                                             llm.Answer('rss'), llm.Answer('rss'),
                                             llm.Answer('live', used_web=True)]
        with self.assertRaises(llm.ModelError):
            self.worker.research_step(self.task)
        self.worker.research_step(self.task)
        self.restart()
        self.time += 21599
        self.worker.research_step(self.task)
        self.time += 1
        self.worker.research_step(self.task)
        calls = self.backend.complete.call_args_list
        self.assertEqual([c.args[2] for c in calls], [True, False, False, True])
        self.assertIn('Search the web thoroughly', calls[-1].args[1])
        self.assertEqual(state.notes_for(self.db, self.task['idea_id'])[0]['mode'], 'web search')
        self.assertIn('Attempting', self.events())
        self.assertIn('restored', self.events())
        self.assertFalse(state.get_control(self.db, 'web_search_unavailable'))
        self.assertFalse(state.get_control(self.db, 'web_search_retry_at'))
        self.assertEqual(state.calls_today(self.db), 4)

    def test_legacy_immediate_and_renewal(self):
        self.latch()
        self.backend.complete.side_effect = [llm.WebSearchUnavailable('disabled'), llm.Answer('rss')]
        with self.assertRaises(llm.ModelError):
            self.ask()
        self.assertTrue(self.backend.complete.call_args.args[2])
        self.assertEqual(float(state.get_control(self.db, 'web_search_retry_at')), self.time + 21600)
        self.ask()
        self.assertFalse(self.backend.complete.call_args.args[2])
        self.assertEqual(state.calls_today(self.db), 2)

    def check_transient(self, error):
        self.latch('123')
        self.backend.complete.side_effect = error
        with self.assertRaises(type(error)):
            self.ask()
        self.assertTrue(self.worker.web_enabled())
        self.assertEqual(state.get_control(self.db, 'web_search_retry_at'), '123')
        self.assertEqual(state.get_control(self.db, 'web_search_unavailable'), 'old failure')
        self.assertNotIn('restored', self.events())
        self.assertEqual(state.calls_today(self.db), 1)

    def test_timeout(self):
        self.check_transient(llm.ModelTimeoutError('timeout'))

    def test_generic_error(self):
        self.check_transient(llm.ModelError('429'))

    def test_deferred_and_summary(self):
        self.latch('bad')
        self.ask(False)
        self.assertFalse(self.backend.complete.call_args.args[2])
        self.worker.runtime['max_model_calls_per_day'] = 1
        with self.assertRaises(Deferred):
            self.ask()
        self.assertTrue(self.worker.web_enabled())
        self.assertEqual(state.get_control(self.db, 'web_search_retry_at'), 'bad')
        self.assertEqual(state.get_control(self.db, 'web_search_unavailable'), 'old failure')
        self.assertEqual(state.calls_today(self.db), 1)
        self.assertFalse(self.events())

    def test_manual_reset_and_disabled(self):
        self.latch(self.time + 100)
        with self.db:
            state.set_control(self.db, 'web_search_unavailable', '')
        self.assertTrue(self.worker.web_enabled())
        self.worker.runtime['web_search'] = False
        self.ask()
        self.assertFalse(self.backend.complete.call_args.args[2])
