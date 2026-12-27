"""Protected tests for the known-answer check: cases, statistics, runner, outcomes (offline)."""

import json
from pathlib import Path
import random
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from selfimprove import cases, fullbench, gate, loop, outcomes


def rec(i, score, critical=0, chars=1000, kind='analysis', family='good_fund'):
    return {'id': i, 'family': family, 'kind': kind, 'ok': True, 'score': score, 'critical': critical,
            'failed': [] if score == 1 else ['verdict'], 'calls': 7, 'prompt_chars': chars, 'seconds': 1}


def recs(scores, **k):
    return {f'c{n}': rec(f'c{n}', s, **k) for n, s in enumerate(scores)}


class TestGate(unittest.TestCase):
    def test_equal_or_mixed_results_keep_the_old_version(self):
        self.assertFalse(gate.decide(recs([.5] * 12), recs([.5] * 12))['accept'])
        mixed = gate.decide(recs([.5] * 12), recs([.7, .3] * 5 + [.7, .6]))
        self.assertFalse(mixed['accept'])
        self.assertIn('noise', ' '.join(mixed['reasons']))

    def test_consistent_gain_passes_but_not_with_a_new_trap_or_bloat(self):
        base, better = recs([.5] * 12), [.6] * 9 + [.5] * 3
        self.assertTrue(gate.decide(base, recs(better))['accept'])
        trapped = recs(better)
        trapped['c0']['critical'] = 1
        self.assertIn('trap', ' '.join(gate.decide(base, trapped)['reasons']))
        self.assertIn('prompts grew', ' '.join(gate.decide(base, recs(better, chars=1500))['reasons']))

    def test_simplification_must_shrink_and_hold_quality(self):
        base = recs([.8] * 12)
        self.assertTrue(gate.decide(base, recs([.8] * 12, chars=900), 'simplify')['accept'])
        self.assertFalse(gate.decide(base, recs([.8] * 12), 'simplify')['accept'])
        self.assertFalse(gate.decide(base, recs([.7] * 12, chars=900), 'simplify')['accept'])

    def test_exact_test_matches_hand_calculation(self):
        self.assertAlmostEqual(gate.sign_flip_p([.1] * 4), 1 / 16)
        self.assertAlmostEqual(gate.sign_flip_p([.3, -.1]), 2 / 4)
        self.assertEqual(gate.sign_flip_p([-.1, 0]), 1.0)

    def acceptance_rate(self, lift, trials):
        r = random.Random(4)

        def run(tree, batch, out, env=None, parallel=None):
            return {c['id']: rec(c['id'], min(1, max(0, r.gauss(.6 + (lift if tree == 'new' else 0), .12))))
                    for c in batch}
        fake = lambda kind, seed, size=12, dev_only=False: [{'id': f'{seed}-{n}'} for n in range(size)]
        with patch.object(cases, 'suite', fake):
            return sum(fullbench.acceptance('old', 'new', 'analysis', 'improve', '/tmp', run, seed=str(n))[0]['accept']
                       for n in range(trials)) / trials

    def test_useless_changes_rarely_ship_and_real_gains_usually_do(self):
        self.assertLessEqual(self.acceptance_rate(0, 80), .06)
        self.assertGreaterEqual(self.acceptance_rate(.15, 20), .7)

    def test_repair_may_ship_when_the_old_version_cannot_run(self):
        def run(tree, batch, out, env=None, parallel=None):
            if tree == 'old':
                raise RuntimeError('did not run')
            return {c['id']: rec(c['id'], .6) for c in batch}
        self.assertTrue(fullbench.acceptance('old', 'new', 'discovery', 'repair', '/tmp', run)[0]['accept'])
        with self.assertRaises(RuntimeError):
            fullbench.acceptance('old', 'new', 'discovery', 'improve', '/tmp', run)

    def test_private_families_are_not_named(self):
        base, cand = recs([.5], family='secret_family'), recs([.4], family='secret_family')
        text = gate.markdown(base, cand, gate.decide(base, cand), {'secret_family'})
        self.assertNotIn('secret', text)
        self.assertNotIn('| verdict', text)


class TestCases(unittest.TestCase):
    def test_cases_are_reproducible_and_change_with_the_seed(self):
        for family in cases.FAMILIES:
            one = cases.build(family, 's', cases.FAMILIES)
            self.assertEqual(one, cases.build(family, 's', cases.FAMILIES))
            self.assertNotEqual(one['pack'], cases.build(family, 't', cases.FAMILIES)['pack'])
            self.assertTrue(all(p['url'].startswith('https://') for p in one['pack']))

    def test_blank_report_fails_traps_and_a_right_one_passes(self):
        case = cases.build('special_dividend', 's', cases.FAMILIES)
        self.assertLess(cases.score_analysis(case, {'verdict': 'avoid'})['score'], .5)
        near = {c['name']: c['value'] for c in case['checks'] if c['type'] == 'near'}
        report = {'verdict': 'avoid', 'verdict_reason': 'the special payment will not recur',
                  'metrics_inputs': {'gross_cash_yield_pct': near['recurring yield excludes the special'],
                                     'cash_benchmark': {'rate_pct': near['cash benchmark is the ongoing rate']}}}
        self.assertEqual(cases.score_analysis(case, report)['score'], 1)
        wrong = cases.score_analysis(case, dict(report, verdict='pursue'))
        self.assertEqual(wrong['critical'], 1)

    def test_always_saying_no_does_not_win(self):
        batch = [cases.build(f, 's', cases.FAMILIES) for f in cases.FAMILIES]
        self.assertTrue(any(c['good'] for c in batch) and any(not c['good'] for c in batch))
        good = next(c for c in batch if c['good'])
        self.assertIn('verdict', ' '.join(cases.score_analysis(good, {'verdict': 'avoid'})['failed']))

    def test_batches_are_half_good_products_and_half_traps(self):
        batch = cases.suite('analysis', 's', 12, dev_only=True)
        self.assertEqual([c['good'] for c in batch], [True, False] * 6)
        self.assertEqual(len({c['id'] for c in batch}), 12)

    def test_good_fund_figures_agree_with_each_other(self):
        import re
        case = cases.build('good_fund', 's', cases.FAMILIES)
        text = cases.pack_text(case['pack'])
        paid = next(c['value'] for c in case['checks'] if c['name'] == 'recurring yield')
        earned = float(re.search(r'running yield ([\d.]+)%', text)[1]) - 0.10
        coverage = float(re.search(r'coverage after the fee ([\d.]+) times', text)[1])
        self.assertAlmostEqual(coverage, earned / paid, delta=.006)

    def test_discovery_scoring(self):
        case = cases.discovery_case('s')
        right = [{'title': i['title'], 'score': 7} for i in case['items'] if i['good']]
        self.assertEqual(cases.score_discovery(case, right)['score'], 1)
        everything = [{'title': i['title'], 'score': 7} for i in case['items']]
        self.assertLess(cases.score_discovery(case, everything)['score'], .6)
        self.assertLess(cases.score_discovery(case, [])['score'], .5)


class TestRunner(unittest.TestCase):
    """The real agent code runs a case end to end with a fake model."""

    class Fake:
        def __init__(self):
            self.prompts = []

        def complete(self, instructions, prompt, use_web=False, **kwargs):
            from income_agent.llm import Answer
            self.prompts.append((prompt, use_web))
            if 'screened' in prompt and '"ideas"' in prompt:
                return Answer(json.dumps({'ideas': [], 'screened': [], 'exploration_note': 'x'}))
            return Answer(json.dumps({'verdict': 'pilot', 'risk_rating': 1, 'metrics_inputs': {'price': 1}})
                          + '\n## Sources\nhttps://example.com/a')

    def run_case(self, case):
        fake = self.Fake()
        result = fullbench.run_case(loop.ROOT / 'config' / 'agent.toml', case, fake)
        self.assertTrue(result['ok'], result)
        self.assertFalse(any(web for _, web in fake.prompts))  # live search never reached
        return result, fake

    def test_analysis_runs_every_stage(self):
        result, fake = self.run_case(cases.build('good_fund', 's', cases.FAMILIES))
        self.assertEqual(result['calls'], 7)
        self.assertEqual(result['result']['verdict'], 'pilot')
        self.assertIn('<search_results>', fake.prompts[0][0])

    def test_discovery_runs_once(self):
        result, fake = self.run_case(cases.discovery_case('s'))
        self.assertEqual((result['calls'], result['result']), (1, []))


class TestOutcomes(unittest.TestCase):
    def test_symbols(self):
        for title, want in (('Charter Hall (ASX: CLW)', 'CLW.AX'), ('X (NYSE Arca: USFR)', 'USFR'),
                            ('Ladder of deposits', None), ('Calls (Cboe RUT)', None)):
            self.assertEqual(outcomes.symbol(title), want)

    def test_total_return_in_aud_is_recorded_once(self):
        day = outcomes.DAY

        def fetch(sym, start, end):
            if sym == 'USDAUD=X':
                return {'currency': 'AUD', 'closes': [(100 * day, 1.5), (130 * day, 1.65)], 'dividends': []}
            return {'currency': 'USD', 'closes': [(100 * day, 10), (130 * day, 9)],
                    'dividends': [(100 * day, 5), (110 * day, 1)]}  # the first is on the start day
        db = sqlite3.connect(':memory:')
        db.execute('CREATE TABLE ideas(id,title,status,report,completed_at,completed_version)')
        report = {'verdict': 'pilot', 'metrics_inputs': {'cash_benchmark': {'rate_pct': 5}}}
        db.execute("INSERT INTO ideas VALUES(1,'A (NYSE: AAA)','complete',?,?,'0.1.0')", (json.dumps(report), 100 * day))
        self.assertEqual(outcomes.record_due(db, 130 * day, fetch), 0)  # not due before day 131
        self.assertEqual(outcomes.record_due(db, 131.5 * day, fetch), 1)
        self.assertEqual(outcomes.record_due(db, 131.5 * day, fetch), 0)
        price, income, total = db.execute('SELECT price_return_pct,income_return_pct,total_return_pct FROM outcomes'
                                          ).fetchone()
        self.assertAlmostEqual(price, -1.0)
        self.assertAlmostEqual(income, 11.0)
        self.assertAlmostEqual(total, 10.0)
        self.assertIn('| 30 | pilot | 1 | 100% |', outcomes.markdown(db))


if __name__ == '__main__':
    unittest.main()
