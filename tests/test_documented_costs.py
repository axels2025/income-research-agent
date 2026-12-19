import json
import unittest

from income_agent import metrics, research


DUTY = dict(kind='purchase_tax', side='buy', pct=.5,
            source='https://example.org/duty', as_of='2026-10-01')
PROFILE = dict(currency='AUD', marginal_tax_rate=.32)
BASE = dict(capital=100000, price=1.17, income_per_unit_run_rate_annual=.1068,
            holding_years=5, cash_benchmark=dict(rate_pct=5.5))


class Costs(unittest.TestCase):
    def calc(self, *items, **kwargs):
        return metrics.compute(dict(BASE, documented_costs=list(items), **kwargs), PROFILE)

    def test_ukw(self):
        result = self.calc(DUTY)
        self.assertAlmostEqual(result['values']['first_year_edge'], 1967, delta=1)
        self.assertAlmostEqual(result['values']['first_year_breakeven_fall_pct'], 1.97, places=2)
        self.assertIn('before remaining unknown', result['tables'][-1]['title'])
        self.assertNotIn('before unknown trading', result['tables'][-1]['title'])
        items = [dict(DUTY, kind=k, pct=p) for k, p in
                 [('brokerage', .1), ('levy', .006), ('fx_conversion', .06),
                  ('quoted_spread', .0855)]]
        values = self.calc(DUTY, *items)['values']
        self.assertAlmostEqual(values['first_year_edge'], 1715, delta=1)
        self.assertAlmostEqual(values['first_year_breakeven_fall_pct'], 1.72, places=2)
        self.assertEqual(values['cost_drag_pct'], 0)
        self.assertLess(self.calc(dict(DUTY, pct=3))['values']['first_year_edge'], 0)
        self.assertEqual(self.calc(dict(DUTY, pct=0))['values']['documented_cost_floor'], 0)

    def test_missing_and_total(self):
        for result in (self.calc(), self.calc(DUTY, DUTY), self.calc(dict(DUTY, source='http://x')),
                       self.calc(DUTY, payoff_type='short_option'), self.calc(DUTY, cash_benchmark={})):
            self.assertNotIn('first_year_edge', result['values'])
        result = self.calc(DUTY, round_trip_cost_pct=.2)
        self.assertTrue(any('exceed round_trip' in w for w in result['warnings']))
        self.assertEqual(result['values'], self.calc(round_trip_cost_pct=.2)['values'])

    def test_pipeline(self):
        summary = json.dumps(dict(metrics_inputs=dict(BASE, documented_costs=[DUTY])))
        self.assertNotIn('at most', research.parse_summary(summary, [], PROFILE)['verdict_reason'])
        report = research.parse_summary(summary, [], PROFILE, figures=dict(documented_costs=[DUTY]))
        self.assertIn('at most AUD 1,967', report['verdict_reason'])
        fee = dict(DUTY, amount=50, currency='GBP')
        fee.pop('pct')
        figures = research.parse_figures(json.dumps(dict(documented_costs=[fee])))
        self.assertEqual(json.loads(research.figures_for_prompt(figures))['documented_costs'], [fee])
        inputs, _ = research.merge_figures(BASE, figures)
        self.assertIn('purchase_tax_buy', inputs['_provenance'])
        self.assertIn('unconverted', str(metrics.compute(inputs, PROFILE)['tables']))
        fx = dict(pair='GBP per AUD', value=.5, source=DUTY['source'], as_of=DUTY['as_of'])
        result = self.calc(fee, quote_currency='GBP', income_currency='GBP',
                           quote_units_per_profile_currency=fx)
        self.assertEqual(result['values']['documented_cost_floor'], 100)
        self.assertNotIn('documented_costs', research.merge_figures(inputs, {})[0])
