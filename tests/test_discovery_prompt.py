import unittest
from pathlib import Path

from income_agent import research
from selfimprove import guard


def config(n=8):
    return {'runtime': {'max_ideas_per_discovery': n},
            'discovery': {'themes': ['options income'], 'seed_ideas': ['covered calls'], 'queries': []}}


class TestDiscoveryPrompt(unittest.TestCase):
    def test_calculation_precedes_screening_and_scoring(self):
        for web in (True, False):
            with self.subTest(web=web):
                prompt = research.discovery_prompt(config(), '', [], web)
                rules, schema = prompt.split('Reply with only a JSON object:\n')
                calculation, selection = rules.split('Filter by cadence and comparison yield vs hurdle')
                for phrase in ('log comparison yield in calc', 'Missing inputs unknown',
                               'clean price P', 'face F', 'annual coupon C', 'years T',
                               'dated exact yield to maturity at P',
                               'label (C+(F-P)/T)/((F+P)/2) approximate',
                               'pull to face', 'label flat reference rate',
                               'lower applicable maturity/call yield',
                               'running income C/P separately from redemption',
                               'trailing regular income/price', 'rises or cuts',
                               'declared new regular level or consecutive matching payments',
                               'Omit specials and capital returns',
                               'entry/spread/exit costs over 3 years unless longer required',
                               'remaining term (no exit cost at redemption)'):
                    self.assertIn(phrase, calculation)
                scoring = selection.split('Score 8–10', 1)[1].split('\n\n', 1)[0]
                self.assertIn('annual gap vs cash rechecked this run (A$100,000 after tax and costs)', scoring)
                self.assertIn('rejection prefix and 0–2 cap on logged comparison yield for securities '
                              '(including dated bonds and notes)', scoring)
                fields = ['"screened"', '"calc"', '"outcome"', '"ideas"', '"score"']
                positions = [schema.index(field) for field in fields]
                self.assertEqual(positions, sorted(positions))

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
