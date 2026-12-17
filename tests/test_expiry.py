import json
import unittest

from income_agent import expiry, metrics, research


class ExpiryTests(unittest.TestCase):
    def setUp(self):
        self.idea = dict(title='BHP', category='options')
        self.record = dict(underlying='BHP', currency='AUD', reference_price=50,
                           shares=2000, premium=170, premium_basis='aggregate',
                           included_costs='none', status='illustrative',
                           evidence_urls=['https://example.org/rules'],
                           legs=[dict(type=kind, side=side, strike=strike, contracts=20,
                                      multiplier=100, expiry='2027-01-21')
                                 for kind, side, strike in [('put', 'long', 47.5),
                                                            ('call', 'short', 52.5)]])

    def notes(self):
        return [dict(step='mechanics', body='Before\n```expiry\n' +
                     json.dumps(self.record) + '\n```\nAfter')]

    def report(self):
        report = research.parse_summary('{"income":{"expected_range":"unknown","annualised":"unknown"}}',
                                        [], idea=self.idea)
        expiry.attach(self.idea, self.notes(), report)
        return report

    def test_bhp_isolated(self):
        task, data = research.summary_prompt(self.idea, self.notes())
        self.assertIn('one downside and one upside', task)
        self.assertNotIn('170', data)
        report = self.report()
        m = report['metrics']
        rows = m['tables'][-1]['rows']
        self.assertEqual(len(rows), 7)
        self.assertEqual([rows[i][-1] for i in (0, 3, 6)],
                         ['+15170.00', '+170.00', '-14830.00'])
        self.assertEqual(rows[2][2], '-4830.00')
        self.assertEqual(rows[4][2], '+5170.00')
        self.assertIn('49.9150', str(m['assumptions']))
        self.assertIn('52.5850', str(m['assumptions']))
        label = 'Illustrative — not executable quotes'
        self.assertIn(label, m['tables'][-1]['title'])
        self.assertIn(label, '\n'.join(metrics.markdown_lines(m)))
        self.assertEqual(report['income'], dict(expected_range='unknown', annualised='unknown'))
        self.assertFalse(report['metrics_inputs'])
        self.assertNotIn('gross_yield_pct', m['values'])
        self.assertNotIn('cash_benchmark', m['inputs'])

    def test_basis(self):
        original = self.report()['metrics']['tables']
        self.record.update(premium_basis='per_share', premium=0.085)
        self.assertEqual(self.report()['metrics']['tables'], original)
        self.record.update(premium=170)
        self.assertIn('implausible', str(self.report()['metrics']['warnings']))

    def test_debit_and_zero(self):
        self.record.update(premium=-200)
        self.assertIn('above 47.4000', str(self.report()['metrics']['assumptions']))
        self.record.update(premium=0)
        self.assertEqual(self.report()['metrics']['tables'][-1]['rows'][3][-1], '+0.00')

    def test_covered_call(self):
        self.record['legs'].pop(0)
        m = self.report()['metrics']
        self.assertEqual(m['tables'][-1]['rows'][0][2], '-19830.00')
        self.assertIn('maximum loss 99830.00', str(m['assumptions']))

    def test_cash_put(self):
        self.record['legs'].pop()
        self.record['legs'][0]['side'] = 'short'
        self.record.update(shares=0)
        m = self.report()['metrics']
        self.assertIn('Reserved cash 95000.00', str(m['assumptions']))
        self.assertIn('Break-even 47.4150', str(m['assumptions']))
        self.assertEqual(m['tables'][-1]['rows'][0][2], '-14830.00')
        self.assertEqual(m['tables'][-1]['rows'][-1][2], '+170.00')

    def test_invalid(self):
        leg = self.record['legs'][1]
        for key, value in [('expiry', '2027-02-21'), ('contracts', 19), ('multiplier', True),
                           ('type', 'put'), ('strike', 45), ('currency', 'USD')]:
            with self.subTest(key=key):
                old = leg[key] if key in leg else 'AUD'
                leg[key] = value
                self.assertIn('Expiry payoff unknown', str(self.report()['metrics']['warnings']))
                leg[key] = old
        self.record.update(shares=0)
        self.record['legs'].pop(0)
        self.assertIn('unsupported', str(self.report()['metrics']['warnings']))
        del self.record['legs']
        self.assertIn('unknown', str(self.report()['metrics']['warnings']))

    def test_unrelated_and_missing(self):
        expiry.attach(self.idea, [], {})
        self.idea['category'] = 'equity'
        expiry.attach(self.idea, self.notes(), {})
        self.assertNotIn('one downside and one upside', research.summary_prompt(self.idea, [])[0])
