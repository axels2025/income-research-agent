import json
import unittest
from copy import deepcopy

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
