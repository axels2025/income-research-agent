import json
import unittest

from income_agent import metrics, research


class AvoidedInterest(unittest.TestCase):
    def calculate(self, evidence=None, **overrides):
        inputs = dict(capital=100000, gross_cash_yield_pct=6.44, payments_per_year=0,
                      round_trip_cost_pct=0, cash_benchmark={'rate_pct': 5.5},
                      stress_scenarios=[{'income_change_pct': -59.8}])
        inputs.update(overrides)
        proof = dict(value='avoided_private_cost', source='https://tax.example/interest',
                     as_of='2026-10-01', note='Private home interest is non-deductible.')
        proof.update(evidence or {})
        figures = research.parse_figures(json.dumps({'benefit_tax_treatment': proof}))
        merged, warnings = research.merge_figures(inputs, figures)
        return metrics.compute(merged, dict(marginal_tax_rate=.32, jurisdiction='Australia',
                                            tax_rates_for_sensitivity=[0, .32, .47]),
                               extra_warnings=warnings)

    def test_offset(self):
        result = self.calculate()
        self.assertAlmostEqual(result['values']['excess_after_tax_pp'], 2.7)
        sensitivity, stress = result['tables']
        for row, gap in zip(sensitivity['rows'], [.94, 2.7, 3.525], strict=True):
            self.assertEqual(float(row[1]), 6.44)
            self.assertAlmostEqual(float(row[-1]), gap, delta=.006)
        self.assertIn('2,589', stress['rows'][0][-2])
        self.assertIn('1,151', stress['rows'][0][-1])
        self.assertIn('held constant', stress['columns'][-1])
        self.assertNotIn('breakeven_fall_vs_cash_pct', result['values'])
        self.assertIn('Interest avoided', str(result['rows']))

    def test_fallback(self):
        for evidence, inputs in [
            ({'source': ''}, {}), ({'value': 'unknown'}, {}), ({'note': ''}, {}),
            ({'as_of': '2026-02-30'}, {}), ({}, {'price': 100}),
            ({}, {'payments_per_year': 12}), ({}, {'franked_share_pct': 50}),
            ({}, {'payoff_type': 'short_option'}),
            ({'note': 'US municipal bond fund exempt in US'}, {'price': 50, 'payments_per_year': 4}),
        ]:
            result = self.calculate(evidence, **inputs)
            self.assertIn('benefit_tax_treatment', str(result['warnings']))
            self.assertAlmostEqual(result['values']['after_tax_yield_pct'], 4.3792)

    def test_summary_alone(self):
        inputs = dict(gross_cash_yield_pct=6.44, payments_per_year=0)
        ordinary = metrics.compute(inputs)
        claimed = metrics.compute(dict(inputs, benefit_tax_treatment='avoided_private_cost'))
        self.assertIn('benefit_tax_treatment', str(claimed['warnings']))
        for key in ('values', 'rows', 'tables', 'assumptions'):
            self.assertEqual(ordinary[key], claimed[key])
