"""Offline tests for the deterministic income calculator (metrics.py)."""

import json
from pathlib import Path
import re
import unittest

from income_agent import metrics, research

ROOT = Path(__file__).resolve().parents[1]
PROFILE = {'jurisdiction': 'Australia', 'currency': 'AUD', 'marginal_tax_rate': 0.32,
           'tax_rates_for_sensitivity': [0.0, 0.32, 0.47]}
BENCH = {'name': 'Macquarie Savings', 'rate_pct': 5.5, 'url': 'https://www.macquarie.com.au/savings',
         'conditions': 'ongoing, no conditions'}
WMX = {'price': 1.55, 'income_per_unit_run_rate_annual': 0.0816, 'income_per_unit_trailing_12m': 0.0698,
       'quote_currency': 'AUD', 'income_currency': 'AUD',
       'payments_per_year': 12, 'round_trip_cost_pct': 0.805, 'holding_years': 1,
       'franking_company_tax_rate_pct': 30, 'franked_share_pct': 100, 'cash_benchmark': BENCH,
       'stress_scenarios': [{'name': 'Bad year', 'capital_change_pct': -20, 'income_change_pct': -30}]}


def warned(result, text):
    return any(text.lower() in w.lower() for w in result['warnings'])


class CashBands(unittest.TestCase):
    bands = [{'up_to': 50000, 'rate_pct': 5.75}, {'up_to': 250000, 'rate_pct': 5.25}]

    def calculate(self, capital=100000, layered=False, **extra):
        bank = dict(BENCH, name='AMP', rate_pct=5.75, as_of='2026-12-01')
        figures = research.parse_figures(json.dumps(dict(
            cash_benchmark=dict(bank, **extra), layered_benefit=layered)))
        if 'tiers' in extra:
            prompt = research.figures_for_prompt(figures)
            self.assertLessEqual(len(prompt), 3000)
            self.assertEqual(json.loads(prompt)['cash_benchmark']['tiers'], extra['tiers'])
        inputs, warnings = research.merge_figures(dict(
            capital=capital, gross_cash_yield_pct=5.5, round_trip_cost_pct=0,
            cash_benchmark=bank), figures)
        return metrics.compute(inputs, PROFILE, {'verdict': 'pilot'}, extra_warnings=warnings)

    def test_marginal(self):
        values = self.calculate(tiers=self.bands)['values']
        self.assertEqual(values['benchmark_rate_pct'], 5.5)
        self.assertEqual(values['benchmark_after_tax_pct'], 3.74)
        self.assertEqual(values['excess_after_tax_pp'], 0)
        for amount, rate in [(40000, 5.75), (50000, 5.75), (250000, 5.35)]:
            self.assertEqual(self.calculate(amount, tiers=self.bands)['values']['benchmark_rate_pct'], rate)

    def test_incomplete(self):
        for bands in [[], None, self.bands[:1], self.bands[::-1], [{}]]:
            result = self.calculate(tiers=bands)
            self.assertTrue(warned(result, 'full amount'))
            self.assertNotIn('benchmark_rate_pct', result['values'])

    def test_conditions(self):
        for condition, check in [('first A$50,000 only', True), ('deposit protection up to A$250,000', False)]:
            result = self.calculate(300000, conditions=condition)
            self.assertEqual(warned(result, 'full amount'), check)
            self.assertEqual(result['values']['benchmark_rate_pct'], 5.75)

    def test_cashback(self):
        result = self.calculate(layered=True, tiers=self.bands)
        self.assertNotIn('excess_after_tax_pp', result['values'])
        self.assertFalse(warned(result, 'Verdict is pilot'))


class TestFrankingThreshold(unittest.TestCase):
    divi = dict(WMX, price=11.5759, income_per_unit_run_rate_annual=.588,
                income_per_unit_trailing_12m=.61512838, round_trip_cost_pct=.68,
                cash_benchmark=dict(BENCH, rate_pct=5.55), franked_share_pct=None)

    def rows(self, result):
        return next((t['rows'] for t in result['tables']
                     if t['title'].startswith('Usable franking')), [])

    def test_documented_shocks(self):
        def run(items):
            return metrics.compute(dict(payoff_type='short_option', gross_cash_yield_pct=11.58,
                                        cash_benchmark=BENCH, stress_scenarios=items), PROFILE)

        shock = dict(name='March 2020 proxy', capital_change_pct=-26.8, income_change_pct=None)
        result = run([dict(shock, basis=b) for b in ('price', 'total_return', 'unknown')])
        price, total, unclear = result['tables'][1]['rows']
        self.assertEqual(price[-1], '−A$22,666')
        self.assertIn('income assumed unchanged', price)
        self.assertEqual(total[3:], ['−A$26,800', 'unknown', '−A$32,300 before tax'])
        self.assertEqual(unclear[-1], 'unknown')
        self.assertNotIn('breakeven_fall_vs_cash_pct', result['values'])
        self.assertIn('before unknown trading costs', result['tables'][1]['title'])
        self.assertEqual(next(r['value'] for r in result['rows']
                              if r['label'] == 'Cost drag per year'), 'unknown')
        for items in ([], [None, {}, dict(shock, capital_change_pct='bad')]):
            self.assertIn('No documented stress', str(run(items)['warnings']))

    def test_divi_round_trip(self):
        result = metrics.compute(self.divi, PROFILE)
        regular, trailing = self.rows(result)
        self.assertEqual(regular[1:5], ['1 yr', '0.68% pa', '67.55%', 'unknown'])
        self.assertEqual(result['values']['franking_credit_pct'], 0)
        for row, payment in ((regular, .588), (trailing, .61512838)):
            expected = (6.55 / (payment / 11.5759 * 100) - 1) * 700 / 3
            self.assertEqual(row[3], f'{expected:.2f}%')
            self.assertIn(' | '.join(row), '\n'.join(metrics.markdown_lines(result)))
            inputs = dict(self.divi, franked_share_pct=float(row[3][:-1]))
            if row == trailing:
                inputs.pop('income_per_unit_run_rate_annual')
            values = metrics.compute(inputs, PROFILE)['values']
            self.assertAlmostEqual(values['excess_after_tax_pp'], 0, delta=.01)

    def test_headroom_and_costs(self):
        inputs = dict(self.divi, franked_share_pct=76.5)
        result = metrics.compute(inputs, PROFILE)
        control = metrics.compute(inputs, dict(PROFILE, jurisdiction=''))
        self.assertEqual(json.dumps(result['values']), json.dumps(control['values']))
        self.assertEqual(self.rows(result)[0][4], '+8.95')
        longer = metrics.compute(dict(inputs, holding_years=5), PROFILE)
        self.assertLess(float(self.rows(longer)[0][3][:-1]), 32)

    def test_limits(self):
        for rate in (None, 0, -1, 100):
            result = metrics.compute(dict(self.divi, franking_company_tax_rate_pct=rate), PROFILE)
            self.assertTrue(warned(result, 'franking threshold skipped'))
            self.assertFalse(self.rows(result))
        for profile in (dict(PROFILE, jurisdiction='Canada'),
                        *(dict(PROFILE, marginal_tax_rate=m) for m in (-1, 1, None))):
            self.assertFalse(self.rows(metrics.compute(self.divi, profile)))
        self.assertFalse(self.rows(metrics.compute(dict(self.divi, cash_benchmark=None), PROFILE)))
        for y, required in ((0, None), (10, '0.00%'), (1, '>100%')):
            rows = self.rows(metrics.compute(dict(self.divi, price=None, gross_cash_yield_pct=y), PROFILE))
            self.assertEqual(rows[0][3] if rows else None, required)


class TestIncomeBases(unittest.TestCase):
    def inputs(self, trailing=.495993, annual=.598, count=4):
        def figure(value):
            return dict(value=value, source='https://example.org/fund', as_of='2026-12-01')

        raw = dict(price=figure(12.53), payments_per_year=figure(4),
                   income_per_unit_trailing_12m=dict(figure(trailing), count=count),
                   income_per_unit_run_rate_annual=figure(annual),
                   quote_currency='AUD', income_currency='AUD')
        return research.merge_figures(dict(capital=100000, round_trip_cost_pct=.23,
                                           cash_benchmark=dict(BENCH, rate_pct=5.55)),
                                      research.parse_figures(json.dumps(raw)))[0]

    def test_ggov(self):
        inputs = self.inputs()
        result = metrics.compute(inputs, PROFILE)
        v = result['values']
        a, b = v['after_tax_yield_trailing_pct'], v['after_tax_yield_run_rate_pct']
        self.assertAlmostEqual(a, 2.46, places=2)
        self.assertAlmostEqual(b, 3.02, places=2)
        self.assertAlmostEqual((b - a) * 1000, 554, delta=1)
        self.assertTrue(warned(result, 'unusually high'))
        self.assertFalse(warned(result, 'beats cash'))
        self.assertIn('Income basis comparison', '\n'.join(metrics.markdown_lines(result)))
        self.assertEqual(len(result['tables'][-1]['columns']), 5)
        inputs.update(effective_duration_years=7, cash_benchmark=dict(BENCH, rate_pct=3))
        inputs['_provenance'].update({'effective_duration_years': {}, 'cash_benchmark.rate_pct': {}})
        full = metrics.compute(inputs, PROFILE, idea={'category': 'bonds'})
        inputs['_provenance']['income_per_unit_trailing_12m'].pop('count')
        old = metrics.compute(inputs, PROFILE, idea={'category': 'bonds'})
        self.assertIn('annual_rate_shock_vs_cash_bp', old['values'])
        self.assertEqual(old['values'], {k: full['values'][k] for k in old['values']})
        self.assertEqual(old['rows'], full['rows'])
        self.assertEqual(old['tables'], full['tables'][:-1])

    def test_cash_both_directions(self):
        high = metrics.compute(self.inputs(.5, .9), PROFILE)
        cut = metrics.compute(self.inputs(.9, .5), PROFILE)
        self.assertTrue(warned(high, 'only the annualised run-rate beats cash'))
        self.assertTrue(warned(cut, 'only the trailing 12 months beats cash'))
        self.assertTrue(warned(cut, 'possible distribution cut'))

    def test_equal_and_missing_cash(self):
        equal = metrics.compute(self.inputs(.5, .5), PROFILE)
        self.assertEqual(equal['warnings'], [
            'No documented stress scenario supplied; loss comparison with cash not computed.',
            'franking threshold skipped: company tax rate unknown or invalid.'])
        self.assertEqual(len(equal['tables'][-1]['rows']), 2)
        result = metrics.compute(dict(self.inputs(.5, .9), cash_benchmark=None), PROFILE)
        self.assertEqual(len(result['tables'][-1]['columns']), 4)
        self.assertFalse(warned(result, 'beats cash'))
        self.assertNotIn('excess_after_tax_trailing_pp', result['values'])

    def test_eligibility_and_single_basis(self):
        for inputs in (self.inputs(count=3), self.inputs(count=None), self.inputs(50),
                       dict(self.inputs(), income_currency='USD')):
            result = metrics.compute(dict(inputs, gross_cash_yield_pct=5), PROFILE)
            self.assertNotIn('after_tax_yield_run_rate_pct', result['values'])
        for key in ('income_per_unit_run_rate_annual', 'income_per_unit_trailing_12m'):
            legacy = dict(WMX, **{key: None})
            merged = dict(legacy, _provenance=self.inputs()['_provenance'])
            before, after = metrics.compute(legacy, PROFILE), metrics.compute(merged, PROFILE)
            for section in ('values', 'rows', 'tables', 'warnings'):
                self.assertEqual(before[section], after[section])

    def test_franking(self):
        inputs = dict(self.inputs(), franked_share_pct=100, franking_company_tax_rate_pct=30)
        v = metrics.compute(inputs, PROFILE)['values']
        for basis in ('trailing', 'run_rate'):
            expected = v[f'gross_yield_{basis}_pct'] / .7 * .68 - .23
            self.assertAlmostEqual(v[f'after_tax_yield_{basis}_pct'], expected, delta=.0001)


class TestParse(unittest.TestCase):
    def test_fx_validation(self):
        inputs = dict(WMX, quote_currency='USD', income_currency='USD')
        for bad in ({'source': ''}, {'as_of': '2026-02-30'}, {'pair': 'AUD per USD'},
                    {'value': 0}, {'value': -1}, {'value': float('inf')}, {'value': float('nan')}):
            fx = {'value': .65, 'source': 'https://example.org', 'pair': 'USD per AUD',
                  'as_of': '2026-12-11', **bad}
            result = metrics.compute(dict(inputs, quote_units_per_profile_currency=fx), PROFILE)
            self.assertNotIn('units', result['values'])
            self.assertTrue(warned(result, 'FX evidence'))
        for code in (None, 'EUR'):
            mixed = dict(inputs, income_currency=code)
            result = metrics.compute(mixed, PROFILE)
            self.assertNotIn('breakeven_price_vs_cash', result['values'])
            self.assertNotIn('gross_yield_pct', result['values'])
            direct = metrics.compute(dict(mixed, gross_cash_yield_pct=4), PROFILE)
            self.assertEqual(direct['values']['gross_yield_pct'], 4)

    def test_num(self):
        self.assertEqual(metrics.num(1.55), 1.55)
        self.assertEqual(metrics.num('A$1.55'), 1.55)
        self.assertEqual(metrics.num('5.5%'), 5.5)
        self.assertEqual(metrics.num('5,265'), 5265)
        self.assertEqual(metrics.num('-20'), -20)
        for bad in (None, 'unknown', '', True, [1], {'a': 1}, '8.16c', '8.16¢', 'abc', float('nan')):
            self.assertIsNone(metrics.num(bad), bad)


class TestWMX(unittest.TestCase):
    def setUp(self):
        self.r = metrics.compute(WMX, PROFILE)
        self.v = self.r['values']

    def close(self, key, expected, tol=0.01):
        self.assertIsNotNone(self.v.get(key), key)
        self.assertAlmostEqual(self.v[key], expected, delta=tol, msg=key)

    def test_yields_and_benchmark(self):
        self.close('gross_yield_run_rate_pct', 5.26)
        self.close('gross_yield_trailing_pct', 4.50)
        self.close('gross_yield_pct', 5.26)
        self.close('net_yield_before_tax_pct', 4.46)
        self.close('grossed_up_yield_pct', 7.52)
        self.close('after_tax_yield_pct', 4.31)
        self.close('benchmark_after_tax_pct', 3.74)
        self.close('excess_after_tax_pp', 0.57)
        self.close('excess_before_tax_pp', -1.04)

    def test_breakevens_and_costs(self):
        # Break-even vs zero uses AFTER-tax net income (before-tax would give 1.481).
        self.close('breakeven_price_vs_zero', 1.483, 0.0005)
        self.close('breakeven_fall_vs_zero_pct', 4.31)
        self.close('breakeven_fall_vs_cash_pct', 0.57)
        self.close('breakeven_price_vs_cash', 1.541, 0.0005)
        # Months = cost / monthly BEFORE-tax cash income: 0.805 / (5.2645 / 12).
        self.close('months_to_recover_costs', 1.835, 0.01)
        self.close('cash_per_year', 5264.5, 1)
        self.close('cash_per_payment', 438.7, 0.1)
        self.close('units', 64516, 1)

    def test_tables(self):
        titles = [t['title'] for t in self.r['tables']]
        self.assertEqual(len(self.r['tables']), 4, titles)
        sens, stress, grid, threshold = self.r['tables']
        self.assertEqual(len(threshold['rows']), 2)
        self.assertEqual(len(sens['rows']), 3)
        self.assertEqual(len(sens['columns']), 4)
        self.assertEqual(len(stress['rows']), 1)
        self.assertEqual(len(stress['columns']), 6)
        self.assertEqual(len(grid['rows']), 4)
        self.assertTrue(all(len(row) == 5 for row in grid['rows']))
        # Cell (income unchanged, price -10%): -10 + 7.5207*0.68 - 0.805 = -5.69
        self.assertEqual(grid['columns'][2], 'Price -10%')
        self.assertEqual(grid['rows'][0][2], '-5.69')
        # Every table title states its tax basis.
        self.assertTrue(all('tax' in t.lower() for t in titles))
        # Bad year: 100k * (-20 + 7.5207*0.68*0.7 - 0.805)/100 = -17,225 after tax.
        self.assertEqual(stress['rows'][0][4], '−A$17,225')

    def test_assumptions_and_no_spurious_warnings(self):
        self.assertTrue(any('45-day' in a for a in self.r['assumptions']))
        self.assertTrue(any('32%' in a for a in self.r['assumptions']))
        self.assertEqual(self.r['warnings'], [])
        labels = [row['label'] for row in self.r['rows']]
        self.assertIn('Yield after tax and costs', labels)

    def test_small_cost_is_not_flagged_as_fraction(self):
        r = metrics.compute(dict(WMX, round_trip_cost_pct=0.1), PROFILE)
        self.assertFalse(warned(r, 'fraction'))


class TestOtherIdeas(unittest.TestCase):
    def test_unfranked_mxt(self):
        v = metrics.compute({'price': 1.575, 'income_per_unit_trailing_12m': 0.1647,
                             'franking_company_tax_rate_pct': 0}, PROFILE)['values']
        self.assertAlmostEqual(v['gross_yield_pct'], 10.46, delta=0.01)
        self.assertAlmostEqual(v['after_tax_yield_before_costs_pct'], 7.11, delta=0.01)

    def test_credit_fund_without_price(self):
        r = metrics.compute({'gross_cash_yield_pct': 8, 'round_trip_cost_pct': 0,
                             'cash_benchmark': BENCH}, PROFILE)
        v = r['values']
        self.assertAlmostEqual(v['breakeven_fall_vs_zero_pct'], 5.44, delta=0.01)
        self.assertNotIn('breakeven_price_vs_zero', v)
        self.assertNotIn('units', v)
        self.assertEqual(v['months_to_recover_costs'], 0.0)

    def test_cash_secured_put_skips_linear_breakevens(self):
        inputs = {'gross_cash_yield_pct': 14.4, 'round_trip_cost_pct': 0.2, 'cash_benchmark': BENCH,
                  'payoff_type': 'short_option',
                  'stress_scenarios': [{'name': '2008', 'capital_change_pct': -35, 'income_change_pct': 0}]}
        for r in (metrics.compute(inputs, PROFILE),
                  metrics.compute(dict(inputs, payoff_type=None), PROFILE, idea={'category': 'options'})):
            v = r['values']
            self.assertAlmostEqual(v['after_tax_yield_pct'], 14.4 * 0.68 - 0.2, delta=0.001)
            self.assertAlmostEqual(v['excess_after_tax_pp'], 14.4 * 0.68 - 0.2 - 3.74, delta=0.001)
            for key in ('breakeven_fall_vs_zero_pct', 'breakeven_price_vs_zero',
                        'breakeven_fall_vs_cash_pct', 'breakeven_price_vs_cash'):
                self.assertNotIn(key, v)
            self.assertFalse(any('Price -10%' in t['columns'] for t in r['tables']))
            self.assertTrue(warned(r, 'break-even depends on strike/premium'))

    def test_bad_inputs_never_raise(self):
        for inputs in (None, [], 'garbage', {'price': 'unknown'}, {'price': -1, 'income_per_unit_run_rate_annual': 0.1},
                       {'cash_benchmark': 'x', 'stress_scenarios': 'y', 'gross_cash_yield_pct': {}},
                       {'gross_cash_yield_pct': 6, 'stress_scenarios': [1, None, {'name': 'x'}]}):
            r = metrics.compute(inputs, PROFILE)
            self.assertEqual(set(r), {'values', 'rows', 'tables', 'assumptions', 'warnings', 'inputs'})
            self.assertTrue(r['warnings'], inputs)
            metrics.markdown_lines(r)
        self.assertTrue(warned(metrics.compute({'price': -1}, PROFILE), 'not positive'))
        self.assertTrue(warned(metrics.compute([], PROFILE), 'not an object'))
        partial = metrics.compute({'gross_cash_yield_pct': 6}, PROFILE)
        self.assertIn('after_tax_yield_pct', partial['values'])
        self.assertTrue(warned(partial, 'No cash benchmark'))

    def test_default_profile_warning(self):
        r = metrics.compute(WMX, None)
        self.assertTrue(warned(r, 'default tax assumptions'))
        self.assertAlmostEqual(r['values']['after_tax_yield_pct'], 4.31, delta=0.01)


class TestWarnings(unittest.TestCase):
    def test_contradiction_only_from_verdict_reason(self):
        reason = {'verdict': 'avoid', 'verdict_reason': 'The 5.26% yield was below an advertised '
                  '5.50% Macquarie savings rate, with equity-like risk.'}
        self.assertTrue(warned(metrics.compute(WMX, PROFILE, reason), 'below cash'))
        worse = dict(WMX, cash_benchmark=dict(BENCH, rate_pct=7.18))  # excess about -0.5 pp
        r = metrics.compute(worse, PROFILE, reason)
        self.assertAlmostEqual(r['values']['excess_after_tax_pp'], -0.57, delta=0.1)
        self.assertFalse(warned(r, 'below cash'))
        # The same words elsewhere in the report do not trigger the check.
        other = {'verdict': 'avoid', 'verdict_reason': 'Capital risk too high.',
                 'risk_summary': 'Yield was below the savings rate.'}
        self.assertFalse(warned(metrics.compute(WMX, PROFILE, other), 'below cash'))
        claim = {'verdict': 'watch', 'verdict_reason': 'It beats the cash rate comfortably.'}
        self.assertTrue(warned(metrics.compute(worse, PROFILE, claim), 'beats cash'))

    def test_pilot_below_cash(self):
        worse = dict(WMX, cash_benchmark=dict(BENCH, rate_pct=7.18))
        self.assertTrue(warned(metrics.compute(worse, PROFILE, {'verdict': 'pilot'}), 'below cash'))

    def test_intro_rate_and_url(self):
        r = metrics.compute(dict(WMX, cash_benchmark={'name': 'Rabobank', 'rate_pct': 6.4,
                                                      'conditions': '4-month introductory rate'}), PROFILE)
        self.assertTrue(warned(r, 'intro/bonus'))
        self.assertTrue(warned(r, 'https'))
        self.assertTrue(warned(metrics.compute(dict(WMX, cash_benchmark=dict(BENCH, rate_pct=22)), PROFILE),
                               'outside 0–15'))

    def test_annualised_mismatch(self):
        ok = metrics.compute(WMX, PROFILE, {'income': {'annualised': '5.26% cash, 7.52% grossed up'}})
        self.assertFalse(warned(ok, 'annualised'))
        bad = metrics.compute(WMX, PROFILE, {'income': {'annualised': 'about 7.1% on NTA'}})
        self.assertTrue(warned(bad, 'annualised'))

    def test_fraction_and_cents(self):
        r = metrics.compute({'gross_cash_yield_pct': 0.08, 'cash_benchmark': dict(BENCH, rate_pct=0.055),
                             'franked_share_pct': 0.5, 'franking_company_tax_rate_pct': 0.3}, PROFILE)
        joined = ' '.join(r['warnings'])
        for name in ('gross_cash_yield_pct', 'cash_benchmark.rate_pct', 'franked_share_pct',
                     'franking_company_tax_rate_pct'):
            self.assertIn(name, joined)
        self.assertEqual(r['values']['gross_yield_pct'], 0.08)  # never rescaled
        cents = metrics.compute({'price': 1.55, 'income_per_unit_run_rate_annual': 8.16}, PROFILE)
        self.assertTrue(warned(cents, 'cents'))

    def test_high_confidence_with_open_questions(self):
        r = metrics.compute(WMX, PROFILE, {'confidence': 'high', 'open_questions': ['a', 'b', 'c']})
        self.assertTrue(warned(r, 'Confidence is "high"'))

    def test_franking_jurisdiction_and_45_day(self):
        us = dict(PROFILE, jurisdiction='United States')
        self.assertTrue(warned(metrics.compute(WMX, us), 'Australian tax residents'))
        self.assertTrue(warned(metrics.compute(dict(WMX, holding_years=0.1), PROFILE), '45-day'))


class TestReport(unittest.TestCase):
    def summary(self, **extra):
        data = {'verdict': 'avoid', 'verdict_reason': 'Capital risk.', 'metrics_inputs': WMX,
                'income': {'annualised': '5.26%'}}
        data.update(extra)
        return json.dumps(data)

    def test_parse_summary_attaches_metrics_and_markdown(self):
        report = research.parse_summary(self.summary(), [], PROFILE, {'category': 'dividends'})
        self.assertAlmostEqual(report['metrics']['values']['excess_after_tax_pp'], 0.57, delta=0.01)
        md = research.report_markdown({'title': 'WMX'}, report, [])
        self.assertIn('## Key numbers (computed)', md)
        self.assertIn('| Yield after tax and costs | 4.31 % |', md)
        self.assertIn('Extracted inputs', md)
        self.assertLess(md.index('Key numbers'), md.index('**Capital:**'))

    def test_non_dict_metrics_inputs(self):
        report = research.parse_summary(self.summary(metrics_inputs=['x']), [], PROFILE)
        self.assertEqual(report['metrics_inputs'], {})
        self.assertTrue(warned(report['metrics'], 'not an object'))
        missing = research.parse_summary('{"verdict": "watch"}', [])
        self.assertTrue(missing['metrics']['warnings'])

    def test_old_report_without_metrics_renders(self):
        md = research.report_markdown({'title': 'Old'}, {'verdict': 'watch', 'risk_rating': 3}, [])
        self.assertNotIn('Key numbers', md)
        self.assertIn('## Sources', md)

    def test_prompts_demand_after_tax_comparison(self):
        task, _ = research.summary_prompt({'title': 'X'}, [])
        self.assertIn('metrics_inputs', task)
        self.assertIn('ONE ongoing, unconditional cash benchmark', task)
        self.assertIn('never compare pre-tax income with cash', task)
        for step in ('evidence', 'playbook'):
            text = research.STEPS[research.STEP_KEYS.index(step)][2]
            self.assertIn('after-tax comparison', text)
        config = {'profile': dict(PROFILE, risk_tolerance='low', goal='g', capital='c', constraints=[])}
        self.assertIn('marginal tax rate: 32%', research.profile_text(config))


PUTY = {'name': 'Cboe PUTY index', 'url': 'https://cdn.cboe.com/putY.pdf', 'kind': 'live',
        'currency': 'AUD', 'start': '2007-01', 'end': '2026-10',
        'annualised_total_return_pct': 6.9, 'annualised_volatility_pct': 10.0,
        'max_drawdown_pct': -28.9, 'longest_drawdown_months': 30, 'worst_calendar_year_pct': -24.0,
        'same_period_cash_return_pct': 1.3, 'sharpe_published': 0.56, 'sortino_published': 0.7,
        'fees_included': True}
OPTION = {'payoff_type': 'short_option', 'round_trip_cost_pct': 0, 'cash_benchmark': BENCH}


class TestTrackRecord(unittest.TestCase):
    def run_tr(self, report=None, idea=None, **changes):
        tr = dict(PUTY, **changes)
        return metrics.compute(dict(OPTION, track_record=tr), PROFILE, report, idea)

    def close(self, v, key, expected, tol=0.01):
        self.assertIsNotNone(v.get(key), key)
        self.assertAlmostEqual(v[key], expected, delta=tol, msg=key)

    def test_worked_example_period_matched(self):
        r = self.run_tr()
        v = r['values']
        # No cash yield for an option idea, yet the track-record block runs.
        self.assertNotIn('gross_yield_pct', v)
        self.close(v, 'tr_excess_vs_period_cash_pp', 5.6)
        self.close(v, 'tr_excess_after_tax_pp', 3.81)
        self.close(v, 'tr_after_tax_return_pct', 4.69)
        self.close(v, 'tr_years_of_edge_to_repay_mdd', 7.59)
        self.close(v, 'tr_return_to_drawdown', 0.24)
        self.close(v, 'tr_forward_return_est_pct', 11.1)
        self.close(v, 'tr_forward_excess_after_tax_pp', 3.81)
        self.close(v, 'tr_sharpe', 0.56)
        self.close(v, 'tr_arithmetic_mean_est_pct', 7.4)
        self.close(v, 'tr_prob_negative_year_pct', 22.96)      # Φ(−0.74)
        self.close(v, 'tr_prob_below_cash_year_pct', 27.09)    # Φ(−0.61)
        self.close(v, 'tr_mdd_loss_on_capital', -28900, 0.5)
        self.close(v, 'tr_years', 19.83)
        self.assertFalse(warned(r, 'Same-period cash return unknown'))
        self.assertFalse(warned(r, 'differs from the published'))
        self.assertFalse(warned(r, 'does not cover'))
        titles = [t['title'] for t in r['tables']]
        self.assertIn('Track record vs cash: Cboe PUTY index', titles)
        table = next(t for t in r['tables'] if t['title'].startswith('Track record vs cash'))
        cells = {row[0]: row[1] for row in table['rows']}
        self.assertEqual(cells['Years of after-tax edge to repay the max drawdown'], '7.6')
        self.assertIn('2007-01 to 2026-10', cells['Period'])
        sens = next(t for t in r['tables'] if 'tax-rate sensitivity (same-period cash)' in t['title'])
        self.assertEqual(sens['rows'][0], ['0%', '5.60', '5.2'])
        self.assertTrue(any('SAME period' in a for a in r['assumptions']))
        self.assertTrue(any('no tax credit' in a for a in r['assumptions']))

    def test_sharpe_against_period_cash_and_published_mismatch(self):
        r = self.run_tr(same_period_cash_return_pct=3.0)
        self.close(r['values'], 'tr_sharpe', 0.39)
        self.assertTrue(warned(r, 'differs from the published'))

    def test_fallback_to_todays_cash_warns(self):
        r = self.run_tr(same_period_cash_return_pct=None)
        v = r['values']
        self.assertTrue(warned(r, "compares a historical return with today's cash rate"))
        self.close(v, 'tr_excess_vs_period_cash_pp', 1.4)
        self.close(v, 'tr_excess_after_tax_pp', 0.95)
        self.close(v, 'tr_years_of_edge_to_repay_mdd', 30.36)
        self.assertNotIn('tr_forward_return_est_pct', v)
        self.assertTrue(any('biased' in t['title'] for t in r['tables']))

    def test_no_edge_means_never_and_no_tax_credit(self):
        r = self.run_tr(report={'verdict': 'pursue'}, annualised_total_return_pct=1.0)
        v = r['values']
        self.close(v, 'tr_excess_after_tax_pp', -0.3)  # negative excess is not tax-relieved
        self.assertNotIn('tr_years_of_edge_to_repay_mdd', v)
        table = next(t for t in r['tables'] if t['title'].startswith('Track record vs cash'))
        self.assertIn(['Years of after-tax edge to repay the max drawdown',
                       'never (no edge over cash)', '|max drawdown| ÷ after-tax excess'], table['rows'])
        self.assertTrue(warned(r, 'trailed cash'))
        self.assertTrue(warned(r, 'takes never'))

    def test_pilot_with_long_repay_warns(self):
        r = self.run_tr(report={'verdict': 'pilot'}, same_period_cash_return_pct=None)
        self.assertTrue(warned(r, 'takes 30.4 years'))
        ok = self.run_tr(report={'verdict': 'pilot'})
        self.assertFalse(warned(ok, 'maximum drawdown from the after-tax edge'))
        self.assertFalse(warned(self.run_tr(report={'verdict': 'avoid'}, annualised_total_return_pct=1.0),
                                'trailed cash'))

    def test_record_quality_checks(self):
        r = self.run_tr(max_drawdown_pct=28.9, kind='backtest', currency='USD', start='2018-01',
                        url='http://x', fees_included=False, worst_calendar_year_pct=-35)
        for text in ('treated as −28.9', 'backtest', 'USD', 'covers only 8.8 years',
                     '2008', 'https', 'excludes fund fees', 'deeper than the maximum drawdown'):
            self.assertTrue(warned(r, text), text)
        self.close(r['values'], 'tr_max_drawdown_pct', -28.9)
        short = self.run_tr(end='2021-06')
        self.assertTrue(warned(short, '2022 stress period'))
        self.assertTrue(warned(self.run_tr(annualised_total_return_pct=0.069), 'looks like a fraction'))
        self.assertTrue(warned(self.run_tr(max_drawdown_pct=-150), 'below −100'))
        self.assertTrue(warned(self.run_tr(start='soon'), 'no usable start/end'))

    def test_garbage_never_raises(self):
        for tr in ('x', [], {}, {'annualised_total_return_pct': 'n/a', 'max_drawdown_pct': {},
                                'annualised_volatility_pct': -3, 'start': None, 'end': [1]},
                   {'annualised_total_return_pct': 5, 'annualised_volatility_pct': 0,
                    'max_drawdown_pct': 0}):
            r = metrics.compute(dict(OPTION, track_record=tr), PROFILE)
            self.assertEqual(set(r), {'values', 'rows', 'tables', 'assumptions', 'warnings', 'inputs'})
            self.assertFalse(warned(r, 'Calculator error'), tr)
            metrics.markdown_lines(r)
        self.assertTrue(warned(metrics.compute(dict(OPTION, track_record='x'), PROFILE), 'not an object'))

    def test_no_track_record_output_unchanged(self):
        base = metrics.compute(WMX, PROFILE, {'verdict': 'pilot'})
        with_null = metrics.compute(dict(WMX, track_record=None), PROFILE, {'verdict': 'pilot'})
        for key in ('values', 'rows', 'tables', 'assumptions', 'warnings'):
            self.assertEqual(base[key], with_null[key], key)
        self.assertFalse(any(k.startswith('tr_') for k in base['values']))
        self.assertFalse(any('Track record' in t['title'] for t in base['tables']))
        self.assertFalse(any('track' in a.lower() for a in base['assumptions'] + base['warnings']))
        self.assertEqual([t['title'][:20] for t in base['tables']],
                         ['Tax-rate sensitivity', 'Stress scenarios (ca', '1-year total return ',
                          'Usable franking to m'])
        self.assertEqual(len(base['rows']), 22)  # same as v0.2.0

    def test_parse_summary_round_trip(self):
        data = {'verdict': 'avoid', 'verdict_reason': 'Edge over cash too small for the drawdown.',
                'metrics_inputs': dict(OPTION, track_record=PUTY)}
        report = research.parse_summary(json.dumps(data), [], PROFILE, {'category': 'options'})
        self.assertAlmostEqual(report['metrics']['values']['tr_excess_after_tax_pp'], 3.81, delta=0.01)
        md = research.report_markdown({'title': 'XSP puts'}, report, [])
        self.assertIn('**Track record vs cash: Cboe PUTY index**', md)
        self.assertIn('| Years of after-tax edge to repay the max drawdown | 7.6 |', md)

    def test_prompts_ask_for_same_period_cash(self):
        task, _ = research.summary_prompt({'title': 'X'}, [])
        self.assertIn('"track_record"', task)
        self.assertIn('same_period_cash_return_pct', task)
        self.assertIn('never mix', task)
        self.assertIn('already include collateral interest', task)
        evidence = research.STEPS[research.STEP_KEYS.index('evidence')][2]
        self.assertIn('same-period cash return', evidence)
        self.assertIn("not today's rate", evidence)
        practical = research.STEPS[research.STEP_KEYS.index('practical')][2]
        self.assertIn('round-trip cost', practical)
        practical.format(jurisdiction='Australia')  # no stray braces


class TestIntroNegation(unittest.TestCase):
    def check(self, conditions, name='Macquarie Savings'):
        r = metrics.compute({'cash_benchmark': dict(BENCH, name=name, conditions=conditions)}, PROFILE)
        return warned(r, 'intro/bonus')

    def test_negated_conditions_do_not_warn(self):
        for text in ('no introductory rate or bonus activity requirement', 'Bonus-free ongoing rate',
                     'not a promotional rate', 'Ongoing variable rate without honeymoon period',
                     'non-promotional standard rate'):
            self.assertFalse(self.check(text), text)

    def test_positive_mentions_still_warn(self):
        for text in ('Bonus rate 5.5% if you deposit $200', 'No intro rate; includes a 0.5% bonus',
                     'no fees but bonus rate requires growth', '4-month introductory rate'):
            self.assertTrue(self.check(text), text)
        self.assertTrue(self.check('ongoing', name='Bonus Saver'))


class TestPolicyRateCheck(unittest.TestCase):
    PROV = {'policy_rate_pct': {'value': 4.85, 'source': 'https://www.rba.gov.au/', 'as_of': '2026-12-08'}}

    def run_with(self, rate, policy):
        inputs = dict(WMX, cash_benchmark=dict(BENCH, rate_pct=rate), _provenance=self.PROV)
        if policy is not ...:
            inputs['policy_rate_pct'] = policy
        return metrics.compute(inputs, PROFILE)

    def test_fires_only_more_than_one_pp_below_policy(self):
        r = self.run_with(3.5, 4.85)
        self.assertTrue(warned(r, 'Cash benchmark 3.5% is 1.35 pp below the policy rate 4.85% '
                                  '(as of 2026-12-08); a higher ongoing cash option may exist.'))
        self.assertEqual(r['values']['benchmark_rate_pct'], 3.5)  # informational only
        self.assertFalse(warned(self.run_with(4.0, 4.85), 'policy rate'))
        for policy in (..., None, 'unknown', 'n/a'):
            self.assertFalse(warned(self.run_with(3.0, policy), 'policy rate'), policy)

    def test_extra_warnings_and_provenance_rendering(self):
        inputs = dict(WMX, policy_rate_pct=4.85, _provenance=self.PROV)
        r = metrics.compute(inputs, PROFILE, extra_warnings=['Key figures: sources disagree on price'])
        self.assertEqual(r['warnings'][-1], 'Key figures: sources disagree on price')
        md = '\n'.join(metrics.markdown_lines(r))
        self.assertIn('**Figure sources**', md)
        self.assertIn('`policy_rate_pct` = 4.85: https://www.rba.gov.au/ (as of 2026-12-08)', md)
        self.assertNotIn('`_provenance`', md)
        broken = metrics.compute('x', PROFILE, extra_warnings=['kept'])
        self.assertIn('kept', broken['warnings'])


class TestDashboardRendering(unittest.TestCase):
    """Runs the real renderMetrics with a minimal fake DOM (skipped without node)."""

    def render(self, metrics_obj):
        import shutil
        import subprocess
        if not shutil.which('node'):
            self.skipTest('node not installed')
        js = (ROOT / 'src' / 'income_agent' / 'static' / 'app.js').read_text()
        parts = [re.search(r'^const node = .*$', js, re.M).group(0)]
        for fn in ('dataTable', 'renderMetrics'):
            parts.append(re.search(r'^function ' + fn + r'\(.*?^\}$', js, re.M | re.S).group(0))
        script = '''
class El { constructor(t) { this.tag = t; this.kids = []; this.textContent = ''; }
  append(...k) { this.kids.push(...k); } }
const document = { createElement: (t) => new El(t),
  createTextNode: (s) => { const e = new El('#text'); e.textContent = s; return e; } };
''' + '\n'.join(parts) + '''
const root = new El('div');
renderMetrics(root, JSON.parse(require('fs').readFileSync(0, 'utf8')));
const out = []; const walk = (e) => { if (e.textContent) out.push(e.textContent); e.kids.forEach(walk); };
walk(root); console.log(JSON.stringify(out));
'''
        done = subprocess.run(['node', '-e', script], input=json.dumps(metrics_obj), text=True,
                              capture_output=True, timeout=30)
        self.assertEqual(done.returncode, 0, done.stderr)
        return json.loads(done.stdout)

    def test_old_and_new_reports_render(self):
        old = self.render(metrics.compute(WMX, PROFILE))
        self.assertIn('Key numbers (computed)', old)
        self.assertIn('4.31 %', old)
        self.assertFalse(any('Track record' in t for t in old))
        new = self.render(metrics.compute(dict(OPTION, track_record=PUTY), PROFILE))
        self.assertIn('Track record vs cash: Cboe PUTY index', new)
        self.assertIn('7.6', new)

    def test_figure_sources_list(self):
        prov = {'price': {'value': 10.57, 'source': 'https://www.asx.com.au/x', 'as_of': '2026-12-11'},
                'policy_rate_pct': {'value': 4.85, 'source': 'javascript:alert(1)', 'as_of': '2026-12-08'}}
        out = self.render(metrics.compute(dict(WMX, _provenance=prov), PROFILE))
        self.assertIn('Figure sources', out)
        self.assertIn('www.asx.com.au/x', out)  # https → link text
        self.assertIn('javascript:alert(1)', out)  # non-https → plain text only
        self.assertNotIn('_provenance', out)
        js = (ROOT / 'src' / 'income_agent' / 'static' / 'app.js').read_text()
        self.assertIn("src.startsWith('https://')", js)


class TestDashboardSafety(unittest.TestCase):
    def test_no_html_injection_sinks(self):
        js = (ROOT / 'src' / 'income_agent' / 'static' / 'app.js').read_text()
        self.assertIsNone(re.search(r'\.innerHTML\s*=', js))
        self.assertIsNone(re.search(r'insertAdjacentHTML|outerHTML\s*=', js))
        self.assertIn('function renderMetrics', js)


if __name__ == '__main__':
    unittest.main()


class WithdrawalCases(unittest.TestCase):
    rule = dict(kind='balance_growth', minimum_growth=1, interest_counts_toward_growth=False,
                fallback_rate_pct=0, source='https://example.org/rules', as_of='2026-12-01')

    def calculate(self, **data):
        figures = research.parse_figures(json.dumps(data))
        inputs, warnings = research.merge_figures(dict(
            capital=100000, gross_cash_yield_pct=5.6, round_trip_cost_pct=0,
            payments_per_year=12, cash_benchmark=BENCH), figures)
        return metrics.compute(inputs, PROFILE, extra_warnings=warnings)

    def test_growth(self):
        figures = research.parse_figures(json.dumps(dict(
            withdrawal_condition=self.rule, gross_cash_yield_pct=dict(
                value=5.6, source=self.rule['source'], as_of=self.rule['as_of']))))
        task, data = research.summary_prompt(dict(title='Savings'), [], figures, PROFILE)
        self.assertIn('withdrawal restriction', task)
        self.assertIn('3,491', data)
        result = self.calculate(withdrawal_condition=self.rule)
        values = result['values']
        self.assertEqual(values['gross_yield_pct'], 5.6)
        self.assertEqual(values['after_tax_yield_pct'], 3.808)
        self.assertAlmostEqual(values['one_missed_month_after_tax_pct'], 3.491, places=3)
        self.assertEqual(values['monthly_spendable'], 0)
        rows = str(result['rows'])
        for phrase in ('Interest earned per month', 'Interest earned per payment',
                       '1.00 before paying tax', '3,808', '3,491', '3.740%'):
            self.assertIn(phrase, rows)

    def test_unrestricted(self):
        ordinary = self.calculate()
        deposit = self.calculate(deposit_only=True)
        self.assertEqual(ordinary, deposit)
        self.assertIn('Cash income per month', str(ordinary['rows']))
        self.assertNotIn('withdrawal', str(ordinary).lower())

    def test_interest_counts(self):
        rule = dict(self.rule, interest_counts_toward_growth=True, minimum_growth=200)
        result = self.calculate(withdrawal_condition=rule)
        self.assertAlmostEqual(result['values']['monthly_spendable'], 266.6667, places=3)

    def test_forbidden(self):
        result = self.calculate(withdrawal_condition=dict(self.rule, kind='no_withdrawals',
                                                          fallback_rate_pct=2))
        self.assertIn('cannot restore', str(result['rows']))
        self.assertAlmostEqual(result['values']['one_missed_month_after_tax_pct'], 3.604)

    def test_missing_evidence(self):
        for field in ('source', 'fallback_rate_pct'):
            rule = self.rule.copy()
            del rule[field]
            result = self.calculate(withdrawal_condition=rule)
            self.assertTrue(warned(result, 'Spendable income unknown'))
            self.assertIn('unknown', str(result['rows'][-1]))
