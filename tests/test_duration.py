from datetime import date, timedelta
import json
import unittest

from income_agent import research


KEY = 'annual_rate_shock_vs_cash_bp'


class BondDurationTests(unittest.TestCase):
    def setUp(self):
        self.idea = {'title': 'Downgraded bonds (Nasdaq: FALN)', 'category': 'credit'}
        today = date.today()
        self.meta = {'source': 'https://www.ishares.com/us/products/283855/FALN',
                     'as_of': today.isoformat()}
        self.figures = {
            'price': dict(self.meta, value=25.04),
            'income_per_unit_run_rate_annual': dict(self.meta, value=1.788432),
            'duration': dict(self.meta, kind='effective', instrument='bond_fund',
                             ticker='FALN', years=4.36, as_of=(today - timedelta(days=1)).isoformat()),
            'cash_benchmark': {'name': 'Savings', 'rate_pct': 5.5, 'url': 'https://bank.example/',
                               'as_of': today.isoformat()}}

    def report(self, **inputs):
        parsed = research.parse_figures(json.dumps(self.figures))
        return research.parse_summary(json.dumps({'metrics_inputs': inputs}), [],
                                      {'marginal_tax_rate': .32, 'currency': 'AUD'}, self.idea, parsed)

    def test_run_rate_and_rendering(self):
        report = self.report()
        metrics = report['metrics']
        self.assertEqual(metrics['values']['after_tax_yield_pct'], 4.8568)
        self.assertAlmostEqual(metrics['values'][KEY], 25.61, places=2)
        self.assertIn('breakeven_price_vs_cash', metrics['values'])
        row = next(r for r in metrics['rows'] if r['value'] == '25.61 bp')
        self.assertIn('regular run-rate', row['basis'])
        markdown = research.report_markdown(self.idea, report, [])
        for cell in row.values():
            self.assertIn(cell, markdown)

    def test_trailing_and_annual_cost(self):
        del self.figures['income_per_unit_run_rate_annual']
        self.figures['gross_cash_yield_pct'] = dict(self.meta, value=6.98)
        values = self.report()['metrics']['values']
        self.assertEqual(values['after_tax_yield_pct'], 4.7464)
        self.assertAlmostEqual(values[KEY], 23.08, places=2)
        values = self.report(holding_years=3, round_trip_cost_pct=.6)['metrics']['values']
        self.assertAlmostEqual(values[KEY], .8064 * 100 / 4.36, places=4)
        self.assertAlmostEqual(values['breakeven_fall_vs_cash_pct'], .8064 * 3)
        for gross in (5.5, 4):
            self.figures['gross_cash_yield_pct']['value'] = gross
            self.assertNotIn(KEY, self.report()['metrics']['values'])

    def test_reject_bad_observations(self):
        original = self.figures['duration']
        for field, cases in {
            'years': [None, True, 0, -1, float('inf'), float('nan'), '4.36%'],
            'source': ['', 'https://other.example/fund'],
            'ticker': ['OTHER', ''], 'instrument': ['equity'], 'kind': ['spread', 'maturity'],
            'as_of': ['', 'invalid', '2099-01-01', '2000-01-01'],
        }.items():
            for case in cases:
                with self.subTest(field=field, case=case):
                    self.figures['duration'] = {**original, field: case}
                    self.assertNotIn(KEY, self.report()['metrics']['values'])

    def test_ineligible_and_legacy(self):
        self.idea['category'] = 'equity'
        self.assertNotIn(KEY, self.report()['metrics']['values'])
        self.idea['category'] = 'credit'
        benchmark = self.figures.pop('cash_benchmark')
        self.assertNotIn(KEY, self.report()['metrics']['values'])
        self.figures['cash_benchmark'] = benchmark
        del self.figures['duration']
        legacy = self.report(effective_duration_years=4.36)['metrics']['values']
        self.assertNotIn(KEY, legacy)
        self.assertIn('breakeven_price_vs_cash', legacy)
