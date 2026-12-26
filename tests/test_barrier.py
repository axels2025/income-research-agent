import unittest
from unittest.mock import patch

from income_agent import research as r


def prompt(idea, stage, notes=()):
    return r.step_prompt({'profile': {'jurisdiction': 'Australia'}}, idea, stage, notes, '', True)


class BarrierTests(unittest.TestCase):
    def test_scope(self):
        for name in ('autocallable', 'express certificate', 'reverse convertible', 'Aktienanleihe',
                     'bonus certificate', 'barrier note', 'contingent coupon'):
            self.assertTrue(r._price_barrier({'title': 'ETF', 'summary': name}))
        for title in ('RAMHA notes', 'MA2HA', 'ordinary bonds', 'covered-call ETF', 'bank deposit',
                      'barriers to entry', 'barrier', 'AT1 contingent coupon'):
            idea = {'title': title, 'category': 'structured products'}

            def prompts():
                return [prompt(idea, k) for k in r.STEP_KEYS], r.summary_prompt(idea, [])

            actual = prompts()
            with patch.object(r, '_price_barrier', return_value=False):
                self.assertEqual(actual, prompts(), title)

    def test_visibility(self):
        idea = {'title': 'Autocallable ETF'}
        block = 'Barrier cushion 2026-01-02 initial 100 B70 S80 12.5% hypothetical -20% ends 64'
        notes = [{'step': 'risks', 'body': 'Decision-critical figures\n' + 'x' * 2800 +
                  '\n' + block + '\n' + 'y' * 10000, 'sources': []}]
        self.assertIn(block, prompt(idea, 'playbook', notes))
        task, data = r.summary_prompt(idea, notes)
        self.assertIn(block, data)
        for key in ('metrics_inputs', 'stress_scenarios', 'expected_range', 'annualised',
                    'nearest dated Barrier cushion'):
            self.assertIn(key, task.split(' In one sentence in income.reliability')[-1])
        self.assertIn('dated inputs within the first 3,000', prompt(idea, 'mechanics'))
        for phrase in ('Inside Decision-critical figures', '100*(1-B/S)', 'worst-of',
                       'breach status unknown', 'maturity-only', 'memory', '5%, 10%, 20%',
                       'maturity payoff', 'purchase price', 'never extrapolate', 'cushion unknown',
                       'covers only near-maturity'):
            self.assertIn(phrase, prompt(idea, 'risks'))
