import contextlib
import datetime as dt
import io
import tempfile
import unittest
from pathlib import Path

from income_agent.cli import owner_request
from selfimprove import loop


class TestOwnerRequests(unittest.TestCase):
    def test_add_list_and_only_open_items_reach_cycles(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'owner-requests.md'
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(owner_request(path, 'Research  forex\nsystems', dt.date(2026, 12, 18)), 0)
                owner_request(path, 'Second idea', dt.date(2026, 12, 19))
                owner_request(path, '   ')  # blank text lists, adds nothing
            text = path.read_text()
            self.assertIn('- [ ] 2026-12-18: Research forex systems', text)
            self.assertEqual(sum(l.startswith('- [ ]') for l in text.splitlines()), 2)

            path.write_text(text.replace('- [ ] 2026-12-18', '- [x] 2026-12-18'))
            md = loop.owner_requests_markdown(path)
            self.assertNotIn('forex', md)
            self.assertIn('Second idea', md)

    def test_missing_file_means_no_requests(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertIn('No open owner requests', loop.owner_requests_markdown(Path(tmp) / 'none.md'))


if __name__ == '__main__':
    unittest.main()
