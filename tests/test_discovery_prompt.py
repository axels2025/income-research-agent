import unittest
from pathlib import Path

from income_agent import research
from selfimprove import guard


def config(n=8):
    return {'runtime': {'max_ideas_per_discovery': n},
            'discovery': {'themes': ['options income'], 'seed_ideas': ['covered calls'], 'queries': []}}


class TestDiscoveryPrompt(unittest.TestCase):
    def test_shared_demand_rule(self):
        prompt = research.discovery_prompt(config(), '', [], web=True)
        for term in ('operating businesses', 'Demand unknown', 'HTTPS source in url',
                     'population and period', 'top hosts', 'Advertised earnings',
                     'below-cash dollar gap or finalist Loss', 'Unknown demand alone allows 3–4'):
            self.assertIn(term, prompt)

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



    def test_stress_screen(self):
        prompt = research.discovery_prompt(config(), '', [], web=True)
        self.assertNotIn('documented losses dwarf', prompt)
        self.assertEqual(prompt.count('more than about 10 years'), 1)
        for phrase in ('archived exchange', 'no premium', 'never raise them',
                       'price or NAV excluding distributions', 'Name sources tried'):
            self.assertIn(phrase, prompt)
        for prefix in ('Loss -36.8% price Feb-Mar20; +A$1170/yr; 31y; rejected',
                       'Loss unknown (issuer, ASX checked)'):
            row, = research.screening_log([dict(name='Fund', market='ASX', outcome='rejected',
                                                url='https://example.org', reason=prefix + ' extra'*40)])
            self.assertTrue(row['reason'].startswith(prefix))
            self.assertEqual(len(row['reason']), 160)


if __name__ == '__main__':
    unittest.main()
