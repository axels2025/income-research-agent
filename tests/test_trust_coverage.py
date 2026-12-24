import unittest
from unittest.mock import patch

from income_agent import research, trust_coverage as trust

CTY = {'title': 'The City of London Investment Trust plc (CTY)'}
ROW = ('RESERVE|2026-06-30|22.50 GBp/share|22.15 GBp/share|10.2 GBp/share|5.70 GBp/share|'
       'not deducted|https://data.fca.org.uk/artefacts/NSM/DirectUpload/NI-000151727/NI-000151727.pdf|'
       'before payment of the fourth interim dividend')


def notes(row=ROW):
    return [{'step': 'mechanics', 'body': 'x' * 9100 + '\n' + row, 'sources': []}]


def prompt(idea, stage):
    return research.step_prompt({'profile': {'jurisdiction': 'Australia'}}, idea, stage, notes(), '', True)


class Trust(unittest.TestCase):
    def test_filing(self):
        self.assertTrue(trust.eligible(CTY))
        for stage in ('mechanics', 'evidence'):
            self.assertIn('revenue reserve per share', prompt(CTY, stage))
        task, data = research.summary_prompt(CTY, notes())
        self.assertIn('kill_criteria', task)
        for value in ('1.016×', '1.56%', 'reported 0.46 years', 'adjusted 0.20 years'):
            self.assertIn(value, data)
            self.assertIn(value, prompt(CTY, 'risks'))

    def test_limits(self):
        for old, new, expected in [
                ('not deducted', 'already deducted', 'adjusted 0.46'),
                ('not deducted', 'unknown', 'adjusted unknown'),
                ('10.2 GBp/share', '?', 'reported unknown'),
                ('10.2', '1', 'shortfall 4.70'),
                ('10.2 GBp/share', '30 GBPm/total', 'inconsistent units'),
                ('22.15', '0', 'nonpositive'), ('22.50', '-1', 'no cushion'),
                ('22.50', 'NaN', 'invalid amount'),
                ('GBp/share', 'GBPm/total', 'adjusted 0.20')]:
            self.assertIn(expected, trust.check(notes(ROW.replace(old, new))))
        other = notes(ROW.replace('10.2', '11.2'))
        other[0]['step'] = 'evidence'
        self.assertIn('conflicting', trust.check(notes() + other))

    def test_exclusions(self):
        for title in ('Greencoat UK Wind (UKW)', 'TwentyFour Income Fund (TFIF)',
                      'KKR Credit Income Fund (KKC)', 'Perpetual Credit Income Trust (PCI)',
                      'Real Estate Investment Trust', 'Investment Trust ETF', 'ABC Unit Trust',
                      'Ares Capital business development company', 'ABC Trust', 'ABC REIT'):
            idea = {'title': title}
            self.assertFalse(trust.eligible(idea))
            original = prompt(idea, 'risks'), research.summary_prompt(idea, notes())
            self.assertIn('distribution coverage', original[0])
            with patch.object(trust, 'eligible', return_value=False):
                self.assertEqual(original, (prompt(idea, 'risks'), research.summary_prompt(idea, notes())))
