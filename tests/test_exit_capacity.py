import unittest

from income_agent import metrics, research


class ExitCapacity(unittest.TestCase):
    def test_scope(self):
        for title in ('ASX: EVO', 'SNCHA', 'CVCHB', 'ASX property trust', 'Listed trust',
                      'Closed-end fund', 'Exchange-traded corporate bond', 'Ordinary shares'):
            self.assertTrue(research._exit_candidate(dict(title=title)), title)
        for title in ('ILB', 'FLOT', 'JEPQ', 'Term deposit', 'DHA property lease',
                      'Options on shares', 'Unlisted trust', 'Forex', 'Owner-operated business',
                      'Corporate bond ETF', 'Rental property'):
            self.assertFalse(research._exit_candidate(dict(title=title)), title)

    def test_windows(self):
        idea = dict(title='EVO')
        config = {'profile': {'jurisdiction': 'Australia'}}
        line = 'Exit capacity AUD 13,464 single-day scenario'
        notes = [dict(step='risks', body='x' * 2700 + '\n' + line + '\n' + 'y' * 10000)]
        risks = research.step_prompt(config, idea, 'risks', [], '', True)
        for phrase in ('Exit capacity', '20 sessions', '10% participation', '5%', 'single-day scenario'):
            self.assertIn(phrase, risks)
        play = research.step_prompt(config, idea, 'playbook', notes, '', True)
        task, data = research.summary_prompt(idea, notes)
        self.assertIn('Reuse the risks Exit capacity', play)
        self.assertIn('Only if present in the notes', task)
        for prompt in (play, data):
            self.assertIn(line, prompt)
            self.assertNotIn('y' * 9500, prompt)

    def test_macquarie(self):
        tiers = [dict(up_to=250000, rate_pct=5.5), dict(up_to=2000000, rate_pct=5.3),
                 dict(up_to=None, rate_pct=4.85)]
        for capital, interest in [(100000, 5500), (715611, 13750 + 465611 * .053),
                                  (3000000, 13750 + 92750 + 48500)]:
            self.assertAlmostEqual(metrics._blended_rate(tiers, capital), interest * 100 / capital)
        for bad in [tiers[::-1], tiers[:2] + [dict(rate_pct=4)], tiers[:2][::-1],
                    tiers[:2] + [dict(up_to=None, rate_pct=-1)]]:
            self.assertIsNone(metrics._blended_rate(bad, 100000))
