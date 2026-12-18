import unittest
from pathlib import Path

from income_agent import research
from selfimprove import guard


def config(n=8):
    return {'runtime': {'max_ideas_per_discovery': n},
            'discovery': {'themes': ['options income'], 'seed_ideas': ['covered calls'], 'queries': []}}


class TestDiscoveryPrompt(unittest.TestCase):
    def test_open_minded_with_reserved_slots(self):
        text = research.discovery_prompt(config(8), '', ['Existing idea'], web=True)
        self.assertIn('starting points, not limits', text)
        self.assertIn('at least 2 of the 8 ideas', text)
        self.assertIn('options income', text)
        self.assertIn('at least 1 of the 3 ideas', research.discovery_prompt(config(3), '', [], web=False))

    def test_research_prompts_keep_required_evidence_rules(self):
        text = (Path(research.__file__)).read_text()
        for phrase in guard.REQUIRED_RESEARCH_PHRASES:
            self.assertIn(phrase, text)


if __name__ == '__main__':
    unittest.main()
