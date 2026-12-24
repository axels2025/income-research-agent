import json
import unittest

from income_agent import metrics, research


class DividendIncome(unittest.TestCase):
    def test_scenarios(self):
        for start, gap, annual, cumulative, flat, parity in [
                (2950, '-1,982', '8', '13', '-7,900', '5.2%'),
                (2659, '-5,476', '10', '18', '-10,810', '7.4%')]:
            table = metrics.dividend_table(start, 3740)
            self.assertIn(parity, table['title'])
            self.assertEqual(table['rows'][0][2:], [flat, '>30', '>30'])
            self.assertEqual(table['rows'][2][2:], [gap, annual, cumulative])
            self.assertEqual(table['rows'][4][1], f'{start * .75:,.0f}')
        self.assertIsNone(metrics.dividend_table(3740, 3740))
        self.assertIsNone(metrics.dividend_table(4000, 3740))

    def test_scope(self):
        for title, category, expected in [
                ('City of London Investment Trust (LSE: CTY)', 'dividends', True),
                ('PepsiCo food and beverage dividends (NASDAQ: PEP)', 'dividends', True),
                ('Realty Income diversified commercial property rents (NYSE: O)', 'real assets', True),
                ('Equity dividend ETF', 'funds', True), ('Australian LIC', 'funds', True),
                ('Perpetual Credit Income Trust (ASX: PCI)', 'credit', False),
                ('TwentyFour Income Fund (LSE: TFIF)', 'credit', False),
                ('International equity options income through JPMorgan JEPQ (NASDAQ: JEPQ)', 'options', False),
                ('Australian Unity Series E senior bonds (ASX: AYUHE)', 'credit', False)]:
            result = research.dividend_comparison(dict(title=title, category=category), {}, {})
            self.assertEqual(bool(result), expected, title)

    def test_verified_inputs(self):
        source = dict(source='https://example.org', as_of='2026-12-01')
        figures = dict(fields={'price': dict(source, value=100),
                               research.RUN_RATE: dict(source, value=2.95)},
                       quote_currency='GBP', income_currency='GBP',
                       cash_benchmark=dict(url=source['source'], name='Cash', conditions='',
                                           as_of=source['as_of'], rate_pct=3.74))

        def comparison():
            return research.dividend_comparison(dict(title='Investment Trust'), figures,
                                                dict(currency='AUD', marginal_tax_rate=0))

        table = comparison()
        idea = dict(title="Investment Trust", category="dividends", summary="")
        profile = dict(currency="AUD", marginal_tax_rate=0)
        task, data = research.summary_prompt(idea, [], figures, profile)
        self.assertIn(json.dumps(table), data)
        self.assertIn("calculated scenario", task)
        report = research.parse_summary(json.dumps(dict(verdict="watch", verdict_reason="Risk",
                                                       metrics_inputs={})), [], profile, idea, figures)
        self.assertIn(table, report["metrics"]["tables"])
        self.assertEqual(table, metrics.dividend_table(2950, 3740))
        self.assertIn(table['note'], metrics.markdown_lines(dict(tables=[table])))
        figures['income_currency'] = 'USD'
        self.assertIn('currencies', comparison())
        figures['fields']['price']['source'] = ''
        self.assertIn('price', comparison())
