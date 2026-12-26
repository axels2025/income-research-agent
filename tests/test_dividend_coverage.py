import json
import unittest
from copy import deepcopy
from pathlib import Path

from income_agent import dividend_coverage as cash, research


class Coverage(unittest.TestCase):
    def setUp(self):
        self.idea = {'title': 'ABC common dividends'}
        self.rows = [
            ['FY', '2025-01-01', '2025-12-31', '25', '5', '10'],
            ['YTD', '2026-01-01', '2026-09-30', '21', '3', '8'],
            ['PRIOR_YTD', '2025-01-01', '2025-09-30', '19', '3', '7']]
        for row in self.rows:
            row.extend(['https://issuer.example/release', 'Cash flows p2'])
        self.block = ['ABC', 'USD', 'millions', '2025-12-31', self.rows]
        self.ref = deepcopy(self.block)
        for row in self.ref[-1]:
            row[6] = 'https://issuer.example/filing'

    def notes(self):
        return [{'step': step, 'body': '```fcf\n' + json.dumps(data) + '\n```', 'sources': []}
                for step, data in [('mechanics', self.block), ('evidence', self.ref)]]

    def result_text(self):
        return cash.check(self.idea, self.notes())

    def test_saved_reports(self):
        blocks = json.loads(Path(__file__).with_name('dividend_blocks.json').read_text())
        results = {}
        for key, (self.block, self.ref) in blocks.items():
            results[key] = self.result_text()
        self.assertEqual(sum('coverage unknown' not in r for r in results.values()), 5)
        for key, phrases in {
            '0052': ('FCF 23.650', 'dividends 11.612', 'unverified single transcription'),
            '0082': ('FCF -520328', 'dividends 393450', 'not covered'),
            '0084': ('FCF 10471', 'dividends 7881', ', corroborated)', 'different definition'),
            '0086': ('Issuer FCF does not reconcile',),
            '0081': ('No transcription supplied by either stage',),
            '0090': ('No transcription supplied by either stage',),
            'ROL': ('FCF 671.818', 'dividends 351.597', '1.9108×', '47.66%'),
            'FNV': ('FCF 1856.2', 'dividends 311.9', '5.9513×'),
        }.items():
            for phrase in phrases:
                self.assertIn(phrase, results[key])
        self.assertNotIn('fall to', results['0082'])
        self.block, self.ref = blocks['0084']
        self.ref[-1][0][-1] = '8201'
        self.assertIn('Conflicting', self.result_text())
        self.ref = deepcopy(self.block)
        self.assertIn('does not reconcile', self.result_text())

    def test_fallback_and_basis(self):
        notes = self.notes()
        self.assertIn('unverified single', cash.check(self.idea, notes[1:]))
        notes[0]['body'] = '```fcf\nbad\n```'
        self.assertIn('unknown', cash.check(self.idea, notes))
        task, _ = research.summary_prompt(self.idea, notes)
        for phrase in ('forward coverage', 'less favourable', 'one-off cash-flow benefit'):
            self.assertIn(phrase, task)
        task, _ = research.summary_prompt({'title': 'Dividend REIT'}, notes)
        self.assertNotIn('less favourable basis', task)
        self.ref = []
        self.block[-1] = self.rows[:1]
        for paid in ('0', '21'):
            self.rows[0][5] = paid
            self.assertNotIn('fall to', self.result_text())
        self.rows[0][5] = '20'
        self.assertIn('paid: 0.00%', self.result_text())

    def test_roll(self):
        result = self.result_text()
        for phrase in ('2026-09-30', 'corroborated', 'FCF 22', 'coverage 2.0000×',
                       'payout 50.0000%', 'cash left 11'):
            self.assertIn(phrase, result)
        task, data = research.summary_prompt(self.idea, self.notes())
        self.assertIn(result, data)
        self.assertIn('exact status', task)
        self.ref[-1] = self.ref[-1][:1]
        self.assertIn('partially corroborated', self.result_text())

    def test_vz_scenario(self):
        # Cycle 38 report §3.3, USD billions. Plan supplies rounded FY FCF
        # 20.1 only. FY split and 11.5 dividends are synthetic assumptions.
        self.block[:3] = ['VZ', 'USD', 'billions']
        self.ref = []
        self.rows[0][3:6] = ['37.1', '17', '11.5']
        self.rows[0].append('20.1')
        self.rows[1][3:6] = ['29.936', '11.926', '8.804']
        self.rows[2][3:6] = ['28.023', '12.263', '8.569']
        result = self.result_text()
        self.assertIn('FCF 22.350', result)
        self.assertIn('coverage 1.9046×', result)
        self.assertIn('payout 52.5056%', result)
        self.assertIn('unverified single transcription', result)

    def test_invalid(self):
        self.ref = []
        for index, field, value in [(0, 1, '2025-02-01'), (1, 2, '2025-09-30'),
                                    (2, 2, '2025-08-30'), (0, 4, '-5'), (1, 5, '-2'),
                                    (1, 6, 'http://example.com'), (0, 7, '')]:
            with self.subTest(value=value):
                row = self.rows[index]
                original = row[field]
                row[field] = value
                self.assertIn('unknown', self.result_text())
                row[field] = original
        self.rows[0].append('19')
        self.assertIn('unknown', self.result_text())
        self.rows.pop()
        self.assertIn('unknown', self.result_text())

    def test_conflicts(self):
        for index, value in [(1, 'AUD'), (2, 'units')]:
            self.ref[index] = value
            self.assertIn('Conflicting', self.result_text())
            self.ref[index] = self.block[index]
        self.ref[-1][1][3] = '22'
        self.assertNotIn('×', self.result_text())

    def test_annual(self):
        self.ref = []
        self.block[-1] = self.rows[:1]
        self.rows[0][3] = '-2'
        result = self.result_text()
        self.assertIn('2025-12-31 (FY,', result)
        self.assertIn('FCF -7', result)
        self.assertIn('dividends not covered by FCF', result)
        self.rows[0][5] = '0'
        self.assertIn('coverage not applicable', self.result_text())

    def test_exclusion(self):
        notes = self.notes()
        record = ['ABC', 'USD', 'AFFO', 'original', 'diluted AFFO/share',
                  'regular common dividend/share', 'https://issuer.example/q4',
                  'p3', [['2025-12-31', 'FY2025Q4', '2', '1']]]
        notes[0]['body'] += '\n```affo\n' + json.dumps(record) + '\n```'
        self.assertTrue(research.affo.extract(notes[0]['body']))
        self.assertEqual(cash.check(self.idea, notes), '')
        for label in ('ETF', 'REIT', 'Bank', 'Trust', 'LIC', 'Insurer', 'Fund'):
            self.assertEqual(cash.check({'title': label+' dividends'}, self.notes()), '')

    def test_listed_business(self):
        idea = dict(title='Service Corporation International (NYSE: SCI)',
                    category='business', summary='Pays US$1.44 annually')
        self.assertTrue(cash.eligible(idea))
        self.assertIn('No transcription', cash.check(idea, []))
        for title in ('Title insurance (NYSE: FNF)', 'Partnership (NYSE: EPD)',
                      'MLP', 'Royalty trust', 'REIT', 'Fund', 'Bond', 'Private business'):
            self.assertFalse(cash.eligible(dict(idea, title=title)))

    def test_pg_cash_flows(self):
        rows = [
            ['FY', '2025-07-01', '2026-06-30', '19556', '4409', '10232'],
            ['YTD', '2026-07-01', '2026-09-30', '5767', '1366', '2603'],
            ['PRIOR_YTD', '2025-07-01', '2025-09-30', '5408', '1200', '2549']]
        for row in rows:
            row.extend(['https://issuer.example/results', 'Cash flows'])
        self.block = ['PG', 'USD', 'millions', '2026-06-30', rows, 'all_shareholder_cash']
        self.ref = deepcopy(self.block)
        for row in self.ref[4]:
            row[6] = 'https://filing.example/report'
        for phrase in ('2026-09-30', 'FCF 15340', 'including preferred', '10286',
                       '1.4913×', '67.0535%', 'cash left 5054', 'not below this figure'):
            self.assertIn(phrase, self.result_text())
        task, _ = research.summary_prompt(self.idea, self.notes())
        self.assertIn('only for the same payment scope', task)

    def test_scope_disagreement(self):
        original = self.result_text()
        self.block.append('common')
        self.assertEqual(original, self.result_text())
        self.ref.append('all_shareholder_cash')
        self.assertIn('including preferred', self.result_text())
        self.assertIn(', corroborated)', self.result_text())
        self.rows[0][5] = '11'
        self.assertIn('Conflicting', self.result_text())
        self.ref = []
        self.block[-1] = 'mixed'
        self.assertIn('unknown', self.result_text())
        self.block[-1] = 'all_shareholder_cash'
        for ocf in ('10', '-10'):
            self.rows[0][3] = ocf
            self.assertIn('not covered', self.result_text())
            self.assertNotIn('not below', self.result_text())

    def test_category_alone(self):
        self.assertFalse(cash.eligible(dict(title='Private business', category='dividends',
                                            summary='Pays annually')))
