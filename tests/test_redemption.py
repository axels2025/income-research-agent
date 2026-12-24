import json
import unittest

from income_agent import research as r, metrics


class Redemption(unittest.TestCase):
    def setUp(self):
        self.idea = dict(title='CVC floating rate notes (ASX: CVCHB)')
        self.profile = dict(currency='AUD', marginal_tax_rate=.32)
        self.terms = dict(purchase_price=101.5, redemption_amount=100, convention='clean',
                          annual_coupon=101.5*.04 + 2399/.68/985, coupon_date='2026-12-24',
                          price_date='2026-12-24', maturity='2028-12-23',
                          price_source='https://exchange.example/price',
                          coupon_source='https://issuer.example/dec',
                          terms_source='https://issuer.example/terms')
        self.note = dict(price=None, redemption=self.terms, cash_benchmark=dict(
            name='Savings', rate_pct=4, as_of='2026-12-24', url='https://cash.example'))

    def cases(self, **updates):
        self.terms.update(updates)
        return metrics.redemption_rows(r.parse_figures(json.dumps(self.note)), self.profile)

    def test_report(self):
        body = json.dumps(self.note)
        figures = r.parse_figures(body)
        task, data = r.summary_prompt(self.idea, [dict(step='figures', body=body, label='Figures')],
                                      figures, self.profile)
        report = r.parse_summary('{}', [], self.profile, self.idea, figures)
        markdown = r.report_markdown(self.idea, report, [])
        for part in ('2,399.00', '1,660.25', '1,896.65', 'no relief', 'if deductible',
                     'before unknown purchase costs', '2026-12-24 price, not executable'):
            self.assertIn(part, data)
            self.assertIn(part, markdown)
        self.assertIn('income.example', task)
        self.assertNotIn('price', figures['fields'])
        self.assertIsNone(report['metrics']['values'].get('gross_yield_pct'))

    def test_term_and_costs(self):
        self.assertIn('1,647.90', self.cases(maturity='2028-12-11')[1]['value'])
        self.assertIn('total to maturity', self.cases(maturity='2027-06-01')[1]['value'])
        rows = self.cases(maturity='2028-12-23', redemption_amount=103)
        self.assertIn('2,901.35', rows[1]['value'])
        rows = self.cases(redemption_amount=101.5)
        self.assertEqual(rows[0]['value'], rows[1]['value'])
        rows = self.cases(purchase_cost=10, cost_source='https://fees.example')
        self.assertIn('2,393.73', rows[1]['value'])

    def test_missing(self):
        self.assertEqual(self.cases(convention='dirty')[0]['value'], 'unknown')
        self.assertEqual(self.cases(maturity=None), [])
        self.assertEqual(self.cases(maturity='2028-12-11', price_source=''), [])
        self.assertEqual(r.parse_figures('{}'), r.parse_figures('{"redemption":null}'))

    def test_titles(self):
        for ticker in 'CVCHB AYUHE RAMHA MA2HA'.split():
            self.assertTrue(r.individual_note(dict(title='ASX: ' + ticker)))
        for title in ['FLOT', 'ILB', 'GGOV', 'FALN', 'MINT', 'PFXF', 'term deposit',
                      'perpetual bond', 'AT1 bond', 'ordinary shares', 'bond ETF']:
            self.assertFalse(r.individual_note(dict(title=title)))
