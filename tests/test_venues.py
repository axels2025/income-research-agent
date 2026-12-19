import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from income_agent.runtime import Worker
from income_agent.settings import load_settings
from income_agent.state import open_db, get_control, set_control, upsert_idea


class VenueTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.config = load_settings('config/agent.toml')
        self.reopen()

    def reopen(self):
        self.db = open_db(self.root / 'state.db')
        self.addCleanup(self.db.close)
        self.worker = Worker(self.db, self.config, self.root, backend=Mock())
        self.worker.headlines = lambda *args: []
        self.worker.web_enabled = lambda: True
        self.worker.ask = Mock(return_value=Mock(text='{"ideas":[]}', used_web=True))

    def test_rotation(self):
        venues = self.config['discovery']['venues']
        set_control(self.db, 'venue_cursor', 'bad')
        self.worker.ask.return_value.text = '{}'
        with self.assertRaises(ValueError):
            self.worker.discover({})
        self.assertEqual(get_control(self.db, 'venue_cursor'), 'bad')
        self.worker.ask.return_value.text = '{"ideas":[]}'
        self.assertEqual(self.worker.discover({})['venue'], venues[0]['name'])
        self.db.close()
        self.reopen()
        self.assertEqual(self.worker.discover({})['venue'], venues[1]['name'])
        del venues[1:]
        self.assertEqual(self.worker.discover({})['venue'], venues[0]['name'])
        venues.clear()
        self.assertNotIn('venue', self.worker.discover({}))

    def test_prompt(self):
        from income_agent.research import discovery_prompt
        venue = self.config['discovery']['venues'][0]
        for web in (True, False):
            prompt = discovery_prompt(self.config, '', [], web, venue=venue)
            self.assertIn(venue['instruction'], prompt)
            self.assertIn('genuine uncertainty', prompt)
            self.assertIn('Never inflate', prompt)

    def test_invalid(self):
        path = self.root / 'invalid.toml'
        for value in ('1', '[{}]', '[{name="X", instruction=" "}]'):
            path.write_text('[runtime]\nlease_seconds = 9000\n[discovery]\nvenues = ' + value)
            with self.assertRaisesRegex(ValueError, 'venues'):
                load_settings(path)

    def test_selection(self):
        upsert_idea(self.db, {'title': 'Zero', 'score': 0})
        self.worker.select_next()
        self.assertEqual(self.db.execute('SELECT status FROM ideas').fetchone()[0], 'discovered')
        self.assertIsNone(get_control(self.db, 'exploration_bucket'))
        self.assertFalse(self.db.execute("SELECT 1 FROM events WHERE kind='exploration'").fetchone())
        upsert_idea(self.db, {'title': 'Low', 'score': 2})
        self.worker.select_next()
        self.assertTrue(get_control(self.db, 'exploration_bucket'))

    def test_override(self):
        upsert_idea(self.db, {'title': 'High', 'score': 9})
        upsert_idea(self.db, {'title': 'Owner', 'score': 0}, origin='owner')
        self.worker.select_next()
        self.assertEqual(self.db.execute("SELECT title FROM ideas WHERE status='researching'").fetchone()[0], 'Owner')
