import json
import unittest
from copy import deepcopy
from pathlib import Path

from income_agent import affo, research


class MultipleDisclosures(unittest.TestCase):
    def setUp(self):
        mechanics, evidence = Path(__file__).with_name('realty_affo.md').read_text().split('\n\n')
        self.notes = [{'step': 'mechanics', 'body': mechanics},
                      {'step': 'evidence', 'body': evidence}]
        self.records = json.loads(evidence.split('```')[1][4:])

    def check(self, records):
        self.notes[1]['body'] = '```affo\n' + json.dumps(records) + '\n```'
        return affo.check(self.notes)

    def test_realty_summary(self):
        task, data = research.summary_prompt(dict(title='O', category='REIT', thesis='test'), self.notes)
        self.assertIn('partially corroborated (n/4)', task)
        self.assertIn('partially corroborated (3/4 matched: FY2025Q4, FY2026Q1, FY2026Q2)', data)
        self.assertIn('AFFO 4.42, regular dividends 3.2430. Payout 73.4%. Coverage 1.36×', data)

    def test_document_and_quarter_identity(self):
        same, earlier = self.records[:2]
        same[6] += '?copy=1'
        self.assertIn('unavailable', self.check([same]))
        other = deepcopy(earlier)
        other[6] += '.pdf'
        other[2] = other[2].upper().replace('-', '._ -')
        self.assertIn('1/4 matched', self.check([same, earlier, other]))
        other[8][0][2] = '2'
        self.assertIn('conflict', self.check([earlier, other]))
        same[8][0][3] = '0'
        self.assertIn('conflict', self.check([same, earlier]))

    def test_invalid_records(self):
        for index, value in [(0, 'X'), (1, 'AUD'), (3, 'restated'), (8, []),
                             (8, [['bad']]), (6, 'http://example.org')]:
            records = deepcopy(self.records)
            records[-1][index] = value
            self.assertIn('unavailable', self.check(records))
        for qualifier in ('adjusted', 'normalized'):
            records = deepcopy(self.records)
            records[1][2] = records[1][2].replace('AFFO', qualifier + '-AFFO')
            self.assertIn('unavailable', self.check(records))
        self.records[1][8][0][0] = '2026-06-29'
        self.assertIn('unavailable', self.check(self.records))

    def test_bounds(self):
        self.assertIn('unavailable', self.check(self.records + self.records[:3]))
        record = self.records[1]
        record[8] += self.records[0][8]
        self.assertIn('2/4 matched', self.check([record] * 4))
        self.assertIn('unavailable', self.check([record] * 5))
        self.notes[0]['body'] = self.notes[0]['body'].replace('["O"', '[["O"').replace(']]]', ']]]]')
        self.assertIn('unavailable', self.check([record]))
