import json
import unittest
from datetime import date

from income_agent import research as r


class IndicativeTests(unittest.TestCase):
    def setUp(self):
        self.close = dict(value=1.056, source='https://vendor.com/a', currency='GBP',
                          security='LSE:TFIF', as_of=date.today().isoformat(),
                          basis='unadjusted_close')
        self.pair = dict(self.close, tier='secondary', second_timestamp='16:35',
                         **{'second_' + k: v for k, v in self.close.items()})
        self.pair.update(second_source='https://other.org/a', second_basis='unstated_last')

    def report(self, price, headline='Indicative 5.15% at reported price'):
        figures = r.parse_figures(json.dumps(dict(price=price, income_currency='GBP',
            quote_currency='GBP', income_per_unit_run_rate_annual=dict(self.close, value=.08))))
        inputs = dict(capital=100000, cash_benchmark=dict(rate_pct=5.5),
                      stress_scenarios=[dict(name='loss', capital_change_pct=-20, basis=b)
                                        for b in ('price', 'total_return')])
        return r.parse_summary(json.dumps(dict(one_liner=headline, metrics_inputs=inputs)),
                               [], dict(currency='AUD', marginal_tax_rate=.32), figures=figures)

    def test_pair(self):
        report = self.report(self.pair)
        m = report['metrics']
        self.assertEqual(m['inputs']['_provenance']['price']['tier'], 'indicative')
        self.assertEqual(m['inputs']['price'], 1.056)
        self.assertIn('unverified', report['one_liner'])
        self.assertIn('indicative', m['tables'][0]['title'])
        v = m['values']
        self.assertEqual(round(v['gross_yield_run_rate_pct'], 2), 7.58)
        self.assertEqual(round(v['after_tax_yield_pct'], 2), 5.15)
        self.assertEqual(round(v['excess_after_tax_pp'] * 1000), 1412)

    def test_null(self):
        report = self.report(None)
        self.assertIn('unverified', report['one_liner'])
        self.assertNotIn('gross_yield_pct', report['metrics']['values'])
        price, total = report['metrics']['tables'][0]['rows']
        self.assertIn('20,000', price[1])
        self.assertEqual(price[-3:], ['unknown'] * 3)
        self.assertIn('25,500', total[-1])
        self.assertIn('before tax', total[-1])
        for title in ('2p per share', 'Deposit 5%', 'Coupon 5%', 'Offset 5%'):
            self.assertEqual(self.report(None, title)['one_liner'], title)

    def test_limits(self):
        for change in (dict(second_basis='adjusted_close'), dict(second_timestamp='15:00'),
                       dict(second_as_of='2000-01-01'), dict(second_source=self.close['source']),
                       dict(second_value=1.2), dict(primary_conflict=True)):
            self.assertIsNone(r._secondary_close(dict(self.pair, **change), 'GBP')[0])
        self.assertEqual(r._secondary_close(dict(self.pair, second_basis='unadjusted_close'),
                                            'GBP')[0]['tier'], 'secondary')
        self.assertNotIn('unverified', self.report(self.close)['one_liner'])
