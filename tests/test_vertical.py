import json
import unittest

from income_agent import expiry, research


class VerticalTests(unittest.TestCase):
    def setUp(self):
        # Idea 60 worked example, illustrative date.
        self.r = dict(underlying='VIX', currency='USD', status='illustrative', shares=0,
                      evidence_urls=['https://www.cboe.com/tradable_products/vix/vix_options/specifications'],
                      exercise='european', settlement='cash', settlement_reference='VRO',
                      gross_credit=0.40, credit_basis='per_unit', total_costs=None,
                      legs=[dict(type='put', side=side, strike=k, multiplier=100,
                                 contracts=1, expiry='2027-01-20')
                            for side, k in [('short', 16), ('long', 14)]])

    def report(self, **changes):
        idea = dict(title='Example', category='options')
        notes = [dict(step='mechanics', body='```expiry\n' + json.dumps(self.r | changes) + '\n```')]
        report = research.parse_summary('{"income":{"annualised":"unknown"}}', [], idea=idea)
        expiry.attach(idea, notes, report)
        self.md = research.report_markdown(idea, report, notes)
        return report

    def test_saved_example(self):
        report = self.report()
        table = report['metrics']['tables'][-1]
        self.assertEqual(table['columns'][0], 'VRO')
        self.assertEqual(dict(table['rows']), {'12.0000': '-160.00', '14.0000': '-160.00',
                         '15.6000': '+0.00', '16.0000': '+40.00', '18.0000': '+40.00'})
        for s in ('gross, before costs', '+40.00', '-160.00', 'break-even VRO 15.6000'):
            self.assertIn(s, self.md)
        self.assertFalse(report['metrics_inputs'])
        self.assertEqual(report['income']['annualised'], 'unknown')
        self.assertEqual(table, self.report(reference_price=999)['metrics']['tables'][-1])

    def test_costs(self):
        self.r['legs'][0]['strike'] = 20
        self.r['legs'][1]['strike'] = 15
        self.r.update(gross_credit=1, total_costs=10)
        self.assertIn(["18.0000", "-110.00"], self.report()["metrics"]["tables"][-1]["rows"])
        self.report()
        for s in ('90.00', '410.00', '19.1000', '4.56x'):
            self.assertIn(s, self.md)
        for fee, best in [(100, '+0.00'), (110, '-10.00')]:
            highlight = self.report(total_costs=fee)['evidence_highlights'][0]
            self.assertIn('No profitable outcome', highlight)
            self.assertIn(best, highlight)
            self.assertNotIn('break-even', highlight)
            self.assertNotIn('loss/gain', highlight)

    def test_call(self):
        for leg in self.r['legs']:
            leg.update(type='call', contracts=2, strike=30-leg['strike'])
        self.r.update(underlying='TLT', exercise='american', settlement='physical',
                      settlement_reference='Closing price', total_costs=10)
        table = self.report()['metrics']['tables'][-1]
        self.assertEqual(table['rows'][1:4], [['14.0000', '+70.00'], ['14.3500', '+0.00'],
                                               ['16.0000', '-330.00']])
        self.assertIn('Early assignment', self.md)
        self.assertIn('share delivery', self.md)
        self.assertEqual(table, self.report(credit_basis='aggregate', gross_credit=80)['metrics']['tables'][-1])

    def test_invalid(self):
        a, b = self.r['legs']
        for change in [dict(gross_credit=x) for x in (0, -1, 2, float('inf'))] + [
                dict(premium=12), dict(total_costs=-1), dict(settlement_reference='VIX'),
                dict(exercise='american'), dict(settlement='physical'), dict(legs=[a,b,a,b]),
                *[dict(legs=[a, b | v]) for v in (dict(contracts=2), dict(multiplier=50),
                  dict(expiry='2027-02-17'), dict(strike=17), dict(currency='AUD'))]]:
            with self.subTest(change=change):
                self.assertIn('Expiry payoff unknown', str(self.report(**change)['metrics']['warnings']))
