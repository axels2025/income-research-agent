"""Offline tests: fake model and fake feeds; no network, no credentials."""

import time
from datetime import date, timedelta
import errno
import io
import json
import os
from pathlib import Path
import signal
import tempfile
import threading
import unittest
from unittest import mock
from http.server import ThreadingHTTPServer
from urllib import request
from urllib.error import HTTPError, URLError

from income_agent import dashboard, llm, research, sources
from income_agent.llm import Answer, ModelBlocked, WebSearchUnavailable
from income_agent.runtime import Worker
from income_agent.settings import load_settings
from income_agent.state import (calls_today, claim, enqueue, get_idea, notes_for, open_db,
                                set_idea_status, upsert_idea)

ROOT = Path(__file__).resolve().parents[1]
CONFIG = ROOT / 'config' / 'agent.toml'

RSS = b"""<?xml version="1.0"?><rss><channel>
<item><title>Selling puts for income: what the data says</title><link>https://example.com/puts</link>
<description>&lt;b&gt;Put writing&lt;/b&gt; index beat</description><pubDate>Mon, 01 Dec 2026</pubDate></item>
<item><title>Monthly ETF yields climb</title><link>https://example.com/etf</link></item>
</channel></rss>"""

DISCOVERY = {'ideas': [
    {'title': 'Cash-secured puts on index ETFs', 'category': 'options', 'frequency': 'monthly',
     'estimated_yield': '1% per month (claimed)', 'risk': 'medium', 'summary': 'Sell puts.',
     'score': 8, 'sources': ['https://example.com/puts']},
    {'title': 'Monthly distribution bond ETF ladder', 'category': 'fixed income', 'frequency': 'monthly',
     'risk': 'low', 'summary': 'Bonds.', 'score': 6},
]}

SUMMARY = {
    'title': 'x', 'one_liner': 'Sell puts on ETFs for premium.', 'verdict': 'pilot',
    'verdict_reason': 'Works, but tail risk.', 'income': {'frequency': 'monthly', 'expected_range': '0.5-1%'},
    'risk_rating': 4, 'risk_summary': 'Equity-like drawdowns.', 'worst_case': '-30% in 2008.',
    'how_it_works': ['Sell 30-45 DTE puts'], 'key_risks': ['Crash'], 'getting_started': ['Paper trade'],
    'confidence': 'medium', 'sources': [{'title': 'CBOE', 'url': 'https://cboe.com/put'}],
}


SUMMARY_WITH_METRICS = dict(SUMMARY, metrics_inputs={
    'gross_cash_yield_pct': 14.4, 'round_trip_cost_pct': 0.2, 'payoff_type': 'short_option',
    'cash_benchmark': {'name': 'Ongoing savings', 'rate_pct': 5.5, 'url': 'https://bank.example/rates'},
    'stress_scenarios': [{'name': '2008 proxy', 'basis': 'price', 'capital_change_pct': -35, 'income_change_pct': 0}]})


# Shaped like the UYLD run (idea 7): the summary dropped T12M income and the benchmark.
FIGURES = {
    'price': {'value': 10.57, 'source': 'https://www.asx.com.au/markets/etp/UYLD', 'as_of': '2026-12-11'},
    'income_per_unit_trailing_12m': {'value': '1.08266', 'source': 'https://www.globalxetfs.com.au/uyld',
                                     'as_of': '2026-12-11', 'count': 12,
                                     'note': '2026-12-01 0.0812; 2026-11-03 0.0805; ...'},
    'payments_per_year': {'value': 12, 'source': 'https://www.globalxetfs.com.au/uyld', 'as_of': '2026-12-11'},
    'round_trip_cost_pct': {'value': 0.35, 'source': 'https://broker.example.com/fees', 'as_of': '2026-12-11'},
    'policy_rate_pct': {'value': 4.85, 'source': 'https://www.rba.gov.au/media-releases/2026/mr-26-19.html',
                        'as_of': '2026-12-08'},
    'cash_benchmark': {'name': 'Ongoing saver', 'rate_pct': 4.5, 'url': 'https://bank.example.com/saver',
                       'as_of': '2026-12-12', 'conditions': 'ongoing, unconditional'},
    'track_record': {'name': 'Cboe BXM', 'url': 'https://www.cboe.com/bxm', 'as_of': '2026-11-30',
                     'kind': 'live', 'currency': 'USD', 'start': '2007-01', 'end': '2026-10',
                     'annualised_total_return_pct': 6.1, 'max_drawdown_pct': -35.8,
                     'annualised_volatility_pct': 10.4, 'same_period_cash_return_pct': 1.6},
    'discrepancies': [{'field': 'gross yield', 'values': '10.0% vs 13.1%', 'sources': 'aggregators'}],
}
FIGURES_NOTE = ('## Data sheet\n- Verified.\n```json\n' + json.dumps(FIGURES)
                + '\n```\n## Sources\n- https://www.globalxetfs.com.au/uyld')
SUMMARY_NO_FIGURES = dict(SUMMARY, verdict='avoid', metrics_inputs={
    'price': 10.57, 'income_per_unit_trailing_12m': None, 'round_trip_cost_pct': 0.35,
    'cash_benchmark': {'name': 'Illustrative savings', 'rate_pct': None, 'url': ''}})


class FakeBackend:
    def __init__(self, fail_web=False, summary=None, fail_figures=0, figures_note=FIGURES_NOTE):
        self.calls = []
        self.figures_note = figures_note
        self.fail_web = fail_web
        self.fail_figures = fail_figures
        self.summary = SUMMARY_WITH_METRICS if summary is None else summary

    def complete(self, instructions, prompt, use_web=False, timeout=None):
        self.calls.append((prompt, use_web))
        self.timeouts = getattr(self, 'timeouts', []) + [timeout]
        if self.fail_web and use_web:
            raise WebSearchUnavailable('Codex web search is unavailable')
        if 'Research stage: Key figures check' in prompt:
            if self.fail_figures:
                self.fail_figures -= 1
                raise llm.ModelError('HTTP 500 from model')
            return Answer(self.figures_note, [], use_web)
        if any('Reply with only a JSON object:\n{"' + key + '"' in prompt
               for key in ('ideas', 'screened')):
            return Answer('```json\n' + json.dumps(DISCOVERY) + '\n```', [], use_web)
        if instructions.endswith('}') or '<research_notes>' in prompt:
            return Answer(json.dumps(self.summary))
        return Answer('## Findings\n- Point with https://example.org/data.\n## Sources\n- https://example.org/data',
                      [{'url': 'https://cite.example/a', 'title': 'Cited'}], use_web)


def fake_fetch(url):
    return RSS


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.config = load_settings(CONFIG)
        self.config['notify']['daily_digest'] = False  # tested explicitly in TestNotify
        self.config['discovery']['baseline_ideas'] = []  # tested explicitly in TestBaseline
        self.db = open_db(self.dir / 'agent.sqlite3')

    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()

    def worker(self, backend=None):
        self.sent = []
        return Worker(self.db, self.config, self.dir / 'reports', backend or FakeBackend(), fake_fetch,
                      lambda text: (self.sent.append(text), (True, 'sent'))[1])


class TestDiscoveryFloor(Base):
    def test_selection_and_restart(self):
        w = self.worker()
        w.clock = lambda: 1
        low, near, eligible = [upsert_idea(self.db, dict(title=str(i), score=i))
                               for i in (1, 4.9, 5)]
        owner = upsert_idea(self.db, dict(title='Owner', score=0), origin='owner')
        self.config['discovery']['baseline_ideas'] = ['Baseline']
        w.ensure_baselines()
        self.db.execute("UPDATE ideas SET score=0 WHERE origin='baseline'")
        baseline = self.db.execute("SELECT id FROM ideas WHERE origin='baseline'").fetchone()[0]
        for expected in (baseline, owner, eligible, near):
            self.assertEqual(w.select_next(), expected)
            self.assertIsNone(w.select_next())
            set_idea_status(self.db, expected, 'complete')
        self.db.commit()
        self.db.close()
        self.db = open_db(self.dir / 'agent.sqlite3')
        w = self.worker()
        w.clock = lambda: 300
        self.assertIsNone(w.select_next())
        self.assertEqual(get_idea(self.db, low)['status'], 'discovered')
        self.assertEqual(self.db.execute("SELECT idea_id FROM events WHERE kind='exploration'").fetchall()[0][0], near)
        w.clock = lambda: self.config['runtime']['discovery_hours'] * 3600
        self.assertIsNone(w.select_next())
        w.config["discovery"]["min_exploration_score"] = 1
        self.assertEqual(w.select_next(), low)

    def test_capital_screen(self):
        for web in (True, False):
            for venue in (None, dict(name='ASX', instruction='Compare funds')):
                prompt = research.discovery_prompt(self.config, '', [], web, venue=venue)
                for phrase in ('annualised total return', 'worst documented loss', 'same-period',
                               'return of capital', 'yield to maturity', '0–2', '3–4',
                               '2 percentage points', 'unknown for each', 'incomparable'):
                    self.assertIn(phrase, prompt)

    def test_discovery_explores_supported_payout_first(self):
        summary = 'Issuer evidence. ' * 60 + 'NAV return supports payout. Worst loss unknown.'
        reply = dict(ideas=[dict(title='Unsupported trust', score=2, summary='Unexplained payout gap'),
                            dict(title='Covered income fund', score=4, summary=summary)])
        backend = FakeBackend()
        with mock.patch.dict(DISCOVERY, reply):
            self.worker(backend).discover({'id': 1})
        self.assertEqual(len(backend.timeouts), 1)
        row = self.db.execute("SELECT * FROM ideas WHERE status='researching'").fetchone()
        self.assertEqual(row['summary'], summary)
        self.assertIn(summary, research.idea_brief(dict(row)))

    def test_context(self):
        from income_agent.runtime import discovery_context

        def prompt():
            titles, cash, feedback = discovery_context(self.db)
            return research.discovery_prompt(self.config, '', titles, True, cash, feedback)

        self.assertIn('Cash benchmark: unknown', prompt())
        for i in range(85):
            upsert_idea(self.db, dict(title=f'Instrument {i}', category='credit'))
        self.db.execute("UPDATE ideas SET status='complete', completed_at=id, report='bad'")
        self.assertIn('Cash benchmark: unknown', prompt())
        for i, rate in enumerate([3.25, True, 'bad'], 1):
            report = dict(verdict='avoid', metrics_inputs=dict(cash_benchmark=dict(
                name='Saver', rate_pct=rate, url='https://bank.example/rates')))
            self.db.execute('UPDATE ideas SET report=? WHERE id=?', (json.dumps(report), i))
        result = prompt()
        self.assertIn('Saver 3.25% p.a. https://bank.example/rates (report completed 1970-01-01', result)
        self.assertIn('Instrument 0', result)
        self.assertIn('credit: 85 found, 3 avoid', result)
        for phrase in ('8–10', '5–7', '0–2 for a demonstrated uncompensated shortfall', 'same A$100,000', 'diversification', 'European listings'):
            self.assertIn(phrase, result)


class TestDecisionFigures(Base):
    def test_note_windows(self):
        idea = dict(title='Parkhound parking rental', category='other')
        block = '## Decision-critical figures\nOccupancy 72.831% on 2026-01-31'
        for stage, following in [('risks', 'practical'), ('playbook', 'figures')]:
            notes = [dict(step=stage, body=block + ' detail' * 1500 + 'lost-tail')]
            task, data = research.summary_prompt(idea, notes)
            for prompt in (data, research.step_prompt(self.config, idea, following, notes, '', True)):
                self.assertIn(block, prompt)
                self.assertNotIn('lost-tail', prompt)
            self.assertIn('In kill_criteria copy each', task)
            self.assertIn('current value unknown', task)
        for phrase in ('Never invent', 'write "unknown"'):
            self.assertIn(phrase, research.instructions(self.config))

    def test_stage_scope(self):
        for title, eligible in [('Insurer common shares', True),
                                ('Bank holding company stock', True),
                                ('CVCHB insurer hybrid notes', False),
                                ('CTY investment trust holding insurer shares', False),
                                ('Parkhound parking rental', False)]:
            for stage in ('risks', 'playbook'):
                prompt = research.step_prompt(self.config, dict(title=title), stage, [], '', True)
                self.assertIn('Decision-critical figures', prompt)
                self.assertIn('first 3,000', prompt)
                self.assertEqual('zero-remittance stress' in prompt, eligible)


class TestResearchSize(Base):
    def measure(self, length):
        # Seven calls including system text, measured before scoping. Analysis
        # prompts and profile are identical for v0.54.0 and v0.55.0.
        for title, category, short, full, typical_passive in [
                ('Bank term deposit', 'fixed income', 56267, 164229, True),
                ('Listed bond fund (ASX: BND)', 'fixed income', 57254, 165216, True),
                ('Quarterly dividend shares (NYSE: ABC)', 'dividends', 63284, 171246, True),
                ('VICI Properties REIT (NYSE: VICI)', 'real assets', 59054, 167016, False),
                ('Owner-operated laundromat', 'business', 56295, 164257, False)]:
            with self.subTest(title=title):
                calls = []
                notes = [key.ljust(length, chr(65+i)) for i, key in enumerate(research.STEP_KEYS)]

                def complete(instructions, prompt, use_web, **kwargs):
                    calls.append((instructions, prompt))
                    if len(calls) == 7:
                        return Answer(json.dumps(SUMMARY))
                    body = notes[len(calls)-1]
                    if len(calls) == 6:
                        body += ('\n```json\n{"policy_rate_pct":{"value":4,"source":"https://bank.example/r",'
                                 '"as_of":"2026-11-01"}}\n```')
                    return Answer(body)

                worker = self.worker(mock.Mock(complete=complete))
                with self.db:
                    ident = upsert_idea(self.db, dict(title=title, category=category))
                    set_idea_status(self.db, ident, 'researching')
                    worker.enqueue_step(ident, title, 0)
                for _ in range(7):
                    worker.run_task(claim(self.db, 1800, 3))
                self.assertEqual(get_idea(self.db, ident)['status'], 'complete')
                self.assertEqual(len(calls), 7)
                self.assertIn('<key_figures>', calls[-1][1])
                for i, (system, prompt) in enumerate(calls):
                    self.assertIn('Never invent', system)
                    self.assertEqual('Small and semi-passive businesses' in system, category == 'business')
                    for j, note in enumerate(notes):
                        limit = 9000 if i == 6 else 4000
                        self.assertEqual(note[:limit] in prompt, j < i and i != 1)
                        if len(note) > limit:
                            self.assertNotIn(note[:limit+1], prompt)
                size = sum(len(system) + len(prompt) for system, prompt in calls)
                baseline = short if length == 100 else full
                self.assertLess(size, baseline)
                if typical_passive:
                    self.assertGreaterEqual(baseline - size, 12000)
                    self.assertLessEqual(size, baseline * 0.93)

    def test_short_notes(self):
        self.measure(100)

    def test_full_notes(self):
        self.measure(10000)


class TestResearchScope(Base):
    def prompt(self, idea, stage):
        return research.step_prompt(self.config, idea, stage, [], '', True)

    def test_affo_blocks_and_independent_transcriptions(self):
        for idea, enabled in [
                (dict(title='VICI Properties (NYSE: VICI)'), True),
                (dict(title='American Tower (NYSE: AMT)', summary='Tower rents'), True),
                (dict(title='Issuer', category='real assets'), True),
                (dict(title='Issuer', category='REIT'), True),
                (dict(title='Issuer', summary='Real estate investment trust'), True),
                (dict(title='DHA lease'), True),
                (dict(title='Digital Realty'), True),
                (dict(title='Term deposit'), False),
                (dict(title='Floating-rate bond ETF'), False),
                (dict(title='Operating company dividend shares'), False)]:
            with self.subTest(idea=idea):
                mechanics = self.prompt(idea, 'mechanics')
                evidence = research.step_prompt(self.config, idea, 'evidence',
                                                [dict(step='mechanics', body='secret first result')], '', True)
                self.assertNotIn('secret first result', evidence)
                self.assertEqual(research.affo.FORMAT in mechanics, enabled)
                self.assertEqual('latest issuer supplement' in mechanics, enabled)
                self.assertEqual(research.affo.EVIDENCE_FORMAT in evidence, enabled)
                self.assertEqual('distinct earlier issuer supplement' in evidence, enabled)
        self.assertIn(research.dividend_coverage.FORMAT,
                      self.prompt(dict(title='Operating company dividend shares'), 'evidence'))

    def test_owner_scope_and_discovery_profile(self):
        self.config['profile']['constraints'].append('Keep this general rule')
        full = research.instructions(self.config)
        self.assertIn('Small and semi-passive businesses', full)
        for title in ('Term deposit', 'Dividend ETF', 'Bond fund', 'Floating-rate note',
                      'Common shares', 'VICI (NYSE: VICI)', 'Tower rent (NYSE: AMT)',
                      'Issuer (Nasdaq: ABC)', 'Savings ETF', 'Mortgage bond fund'):
            idea = dict(title=title)
            self.assertNotIn('For material owner work', self.prompt(idea, 'practical'), title)
            self.assertNotIn('Reuse the practical', self.prompt(idea, 'playbook'), title)
            self.assertNotIn('For material owner work', research.summary_prompt(idea, [])[0], title)
            self.assertIn('Keep this general rule', research.instructions(self.config, idea))
        for title in ('DHA lease', 'Airbnb rental with deposit', 'Parkhound driveway',
                      'Mortgage offset', 'Household battery contract', 'Share your car',
                      'Owner-operated business', 'Solar savings', 'Unknown income source'):
            idea = dict(title=title)
            self.assertEqual(research.instructions(self.config, idea), full)
            self.assertIn('For material owner work', self.prompt(idea, 'practical'), title)
            self.assertIn('Reuse the practical', self.prompt(idea, 'playbook'), title)
            self.assertIn('For material owner work', research.summary_prompt(idea, [])[0], title)

    def test_profile_constraint_types(self):
        path = self.dir / 'profile.toml'
        prefix = '[runtime]\nlease_seconds = 1800\n[profile]\nconstraints = '
        path.write_text(prefix + '["Always", {owner_work = "Sometimes"}]')
        config = load_settings(path)
        self.assertIn('Constraint: Sometimes', research.instructions(config))
        self.assertIn('Constraint: Always', research.instructions(config, dict(title='Fund')))
        for bad in ('{owner_work = 1}', '{unknown = "text"}'):
            path.write_text(prefix + f'[{bad}]')
            with self.assertRaisesRegex(ValueError, 'profile.constraints'):
                load_settings(path)

    def test_figures_scope_and_shared_rules(self):
        for title, deposit in [('Term deposits', True), ('High interest savings account', True),
                               ('Savings ETF', False), ('Mortgage offset', False),
                               ('Fixed income fund', False), ('Unknown', False)]:
            prompt = self.prompt(dict(title=title), 'figures')
            for phrase in ('second_basis', 'Distribution exception', 'skipped_months',
                           'effective duration', 'excluding one-off', 'ex-date has passed'):
                self.assertEqual(phrase in prompt, not deposit, title)
            for phrase in ('documented_costs', 'round_trip_cost_pct', 'cash_benchmark.tiers',
                           'ongoing, unconditional', 'policy_rate_pct', 'never estimate'):
                self.assertIn(phrase, prompt)
            if deposit:
                self.assertIn('withdrawal_condition', prompt)
        self.assertIn('benefit_tax_treatment', self.prompt(dict(title='Mortgage offset'), 'figures'))
        mixed = self.prompt(dict(title='Savings account vs bond fund'), 'figures')
        self.assertIn('withdrawal_condition', mixed)
        self.assertIn('skipped_months', mixed)
        fund = self.prompt(dict(title='Bond ETF'), 'figures')
        self.assertNotIn('withdrawal_condition', fund)
        self.assertNotIn('benefit_tax_treatment', fund)

    def test_summary_units_and_sources(self):
        for figures in (None, research.parse_figures(FIGURES_NOTE)):
            task, _ = research.summary_prompt(dict(title='Fund'), [], figures)
            for key in (*research.TR_NUMERIC, research.TRAILING, research.RUN_RATE,
                        'quote_units_per_profile_currency', 'input_sources', 'round_trip_cost_pct'):
                self.assertIn(f'"{key}"', task)
            for phrase in ('ex-date has passed', 'never estimate', 'dollars, not cents',
                           'never mix periods', 'already include collateral interest',
                           'never compare pre-tax income with cash', 'null if incomplete'):
                self.assertIn(phrase, task)
            self.assertNotIn('paid in the last 12 months', task)


class TestOwnerEconomics(Base):
    def test_practical_note_windows(self):
        idea = dict(title='Rent a spare garage', category='other')
        block = '## Owner economics\nIncremental cash $875.30, after labour $275.30\nTerm 12 months, automatic renewal\nPayback year 3'
        padding = 'detail ' * 1500
        for body, visible in [(block + padding, True), (padding + block, False)]:
            notes = [dict(step='practical', body=body)]
            task, data = research.summary_prompt(idea, notes)
            play = research.step_prompt(self.config, idea, 'playbook', notes, '', True)
            for prompt in (data, play):
                self.assertEqual(block in prompt, visible)
            self.assertIn('Reuse the practical', play)
        practical = research.step_prompt(self.config, idea, 'practical', [], '', True)
        for phrase in ('first 3,000', 'Never deduct owner time', 'missing inputs',
                       'incremental cash', 'economic benefit', 'routine plus setup',
                       'renewal mechanism, notice periods and exit fee', 'primary source or unknown',
                       'first non-negative cumulative year', 'number of renewals',
                       'zero or negative write never', 'inputs are missing write unknown',
                       'Exclude one-off incentives', 'ongoing results by region'):
            self.assertIn(phrase, practical)
        for phrase in ('never deduct the same hours twice', 'unsupported results unknown',
                       'Never mix scenarios', 'verdict_reason', 'one compact clause',
                       'cash versus after-labour payback year', 'renewal count by region',
                       'time-only loss', 'term alongside exit rights', 'unchanged provider terms',
                       'conditional year-one incentive effect'):
            self.assertIn(phrase, task)
        for prompt in (practical, task):
            self.assertIn('exclude passive investments', prompt)
            self.assertIn('after-tax personal assumption', prompt)


class TestForex(Base):
    def test_unchanged_prompts(self):
        import hashlib
        hashes = []
        for idea in [dict(title='German dividend ETF', summary='EUR/AUD risk'),
                     dict(title='SVOL', category='trading system', summary='AUD/USD currency risk')]:
            with mock.patch.object(research, 'date') as clock:
                clock.today.return_value = date(2026, 12, 18)
                parts = [research.step_prompt(self.config, idea, key, [], '', True)
                         for key in research.STEP_KEYS]
                parts.extend(research.summary_prompt(idea, []))
            self.assertIn("skipped_months", str(parts))
            self.assertIn("constant latest-payment equivalents", str(parts))
            hashes.append(hashlib.sha256(json.dumps(parts).encode()).hexdigest())
        self.assertEqual(hashes, [
            'b52554f69d1d185cb48096edf66286222d10c83cf77d6c04503b50fe16ef6876',
            '6c328b189c277fda8836d3812835522e703835f947573f5336a0bdceee527e99'])

    def test_forex_isolation(self):
        from income_agent import forex
        examples = [('Digital Realty data-centre rent (NYSE: DLR)', 'Data-centre and colocation rents fund a quarterly REIT dividend, but the common shares also carry development, power availability and refinancing risk. At unchanged FX and payout, AUD 100k would generate about AUD 758 a quarter gross or AUD 516 net at 32% if fully taxable and foreign withholding is fully creditable. A financing or leasing downturn could force a dividend cut and a deep equity drawdown; the payout is too modest to make this a defensive income holding.'),
                    ('Quarterly long SPX box spreads', 'With IBKR options permissions, a fully funded long box entered as one package in European-style, cash-settled SPX options locks in a USD payoff at expiry; each quarter, only the payoff above the original debit and costs is income, and the rest is returned capital. A stronger AUD can turn a positive USD return into an AUD loss, while early exit can be costly and entering or unwinding the legs separately creates unintended market exposure. Per AUD 100k, net income is unknown without an executable quote, an FX plan and confirmation of Australian tax treatment; unattractive if it cannot beat simpler fixed income after those costs.'),
                    ('iShares downgraded corporate bonds (Nasdaq: FALN)', "FALN buys bonds that were formerly investment grade but are now rated high yield; their old ratings do not protect against default. The trailing payout equates to about AUD 396 per month after 32% tax per AUD 100,000 if repeated, assuming flat FX and full credit for any withholding, but recession-driven defaults and wider credit spreads can produce losses well in excess of a year's income, compounded if the USD weakens.")]
        for title, summary in examples:
            idea = dict(title=title, summary=summary)
            self.assertFalse(forex.eligible(idea))
            prompts = [research.step_prompt(self.config, idea, key, [], '', True)
                       for key in research.STEP_KEYS]
            prompts.extend(research.summary_prompt(idea, []))
            for prompt in prompts:
                for instruction in [*forex.STAGES.values(), forex.SUMMARY]:
                    self.assertNotIn(instruction, prompt)
        with self.db:
            upsert_idea(self.db, dict(title=examples[0][0], summary=examples[0][1]), origin='owner')
        backend = FakeBackend(summary=dict(verdict='avoid'), figures_note='No evidence')
        self.worker(backend).tick(max_tasks=10)
        self.assertGreaterEqual(len(backend.calls), 8)
        for prompt, _ in backend.calls[1:8]:
            for instruction in [*forex.STAGES.values(), forex.SUMMARY]:
                self.assertNotIn(instruction, prompt)

    def test_trading_context(self):
        from income_agent import forex
        for phrase in ['FX', 'forex', 'EUR/USD', 'Covered-call strategy with AUD/USD movements',
                       'Trading costs and FX conversion fees', 'A systematic ETF strategy at unchanged FX',
                       'AUD/USD trends could reduce income', 'forex conversion fees', 'forex movements',
                       'forex costs', 'FX trading costs', 'BDC/CEF income strategy', 'ETF/LIC strategy',
                       'fully funded account', 'cash-funded account', 'trend-following ETF with FX risk',
                       'exposed to a yen carry trade unwind', 'stable FX system', 'FX. Trading',
                       'FX with signals', 'FX and trading', 'FX at trading', 'FX after trading']:
            self.assertFalse(forex.eligible(dict(summary=phrase)), phrase)
        for phrase in ['FX system', 'EUR/USD strategy', 'Grid EA on EURUSD', 'trades EUR/USD',
                       'trading forex', 'forex trading', 'systematic currency trading',
                       'currency carry strategy', 'funded trader', 'funded-account challenge',
                       'forex system with AUD/USD risk and FX costs', 'verified Myfxbook accounts']:
            self.assertTrue(forex.eligible(dict(title=phrase)), phrase)

    def test_forex(self):
        from income_agent import forex
        for title in ['myfxbook-verified EUR/USD trend system', 'FTMO funded-account payouts',
                      'Forex course', 'EUR/USD trend', 'currency carry trade']:
            self.assertTrue(forex.eligible(dict(summary=title)))
        for title in ['currency', 'currency-hedged', 'AUD/USD risk', 'FX risk', 'Netflix']:
            self.assertFalse(forex.eligible(dict(title=title)))
        with self.db:
            upsert_idea(self.db, dict(title='Forex course promotion'), origin='owner')
        backend = FakeBackend(summary=dict(verdict='avoid'), figures_note='No evidence')
        with mock.patch.object(backend, 'complete', wraps=backend.complete) as calls:
            self.worker(backend).tick(max_tasks=10)
        prompts = [p for p, web in backend.calls]
        self.assertIn('Worldwide systematic forex', prompts[0])
        self.assertIn('no forex candidate', prompts[0])
        self.assertIn('forex EA blown account drawdown', prompts[0])
        self.assertIn('forex EA blown account drawdown', self.config['discovery']['queries'])
        for index, key in enumerate(research.STEP_KEYS, 1):
            self.assertIn(forex.STAGES[key], prompts[index])
        task = calls.call_args_list[7].args[0]
        for phrase in ['Marketing-only evidence cannot justify pursue or pilot', 'withdrawal rule',
                       'median month', 'worst month', 'share of losing months', 'longest losing streak',
                       'Never invent', 'write "unknown"', 'worst cases', 'Cite sources by URL']:
            self.assertIn(phrase, task)

    def test_account(self):
        raw = dict(price=None, income_per_unit_trailing_12m=None,
                   income_per_unit_run_rate_annual=None, payments_per_year=None,
                   track_record=dict(FIGURES['track_record'], name='FX account',
                                     url='https://example.org/account', fees_included=True))
        figures = research.parse_figures('```json\n' + json.dumps(raw) + '\n```')
        inputs, _ = research.merge_figures({}, figures)
        self.assertTrue(inputs['track_record']['fees_included'])
        report = research.parse_summary('{"verdict":"watch"}', [], self.config['profile'],
                                        dict(title='FX account'), figures)
        self.assertNotIn('gross_yield_pct', report['metrics']['values'])


class TestNotify(Base):
    def test_daily_digest_once_per_day_after_the_hour(self):
        from datetime import datetime
        w = self.worker()
        w.tick(max_tasks=20)  # discover + research one idea to completion (digest still off)
        self.config['notify'].update(daily_digest=True, daily_digest_hour=8)
        self.sent.clear()
        self.assertIsNone(w.maybe_send_digest(datetime(2026, 12, 15, 7, 59)))
        self.assertTrue(w.maybe_send_digest(datetime.now().replace(hour=8, minute=5)))
        self.assertIsNone(w.maybe_send_digest(datetime.now().replace(hour=20)))
        self.assertEqual(len(self.sent), 1)
        digest = self.sent[0]
        self.assertIn('Income Desk daily digest', digest)
        self.assertIn('Researched (', digest)
        self.assertIn('PILOT', digest)
        self.assertIn('#idea-', digest)

    def test_quiet_day_digest_still_reads_well(self):
        from income_agent.notify import digest_message
        text = digest_message(self.db, '9.9.9', 'http://x/', 1797300000)
        self.assertIn('No idea finished research', text)
        self.assertIn('Agent v9.9.9', text)

    def test_per_idea_messages_can_be_turned_off(self):
        self.config['notify']['per_idea'] = False
        w = self.worker()
        w.tick(max_tasks=20)
        self.assertFalse(any('Verdict:' in m for m in self.sent))

    def test_notify_settings_are_validated(self):
        import tomllib
        bad = CONFIG.read_text() if hasattr(CONFIG, 'read_text') else open(CONFIG).read()
        path = self.dir / 'bad.toml'
        path.write_text(bad.replace('daily_digest_hour = 8', 'daily_digest_hour = 25'))
        with self.assertRaises(ValueError):
            load_settings(path)


class TestVerdictFilterAndBaseline(Base):
    def test_avoid_verdict_is_not_sent_per_idea_but_counted_in_digest(self):
        from income_agent.notify import digest_message
        import json as _json
        backend = FakeBackend()
        backend.summary = dict(SUMMARY_WITH_METRICS, verdict='avoid')
        w = self.worker(backend)
        w.tick(max_tasks=20)
        self.assertFalse(any('Verdict:' in m for m in self.sent))
        note = self.db.execute("SELECT message FROM events WHERE kind='notify' ORDER BY id DESC").fetchone()[0]
        self.assertIn('not sent (avoid', note)
        text = digest_message(self.db, '1', 'http://x/', time.time())
        self.assertIn('2 rated AVOID', text)
        self.assertNotIn('AVOID, risk', text)

    def test_pilot_verdict_is_sent(self):
        w = self.worker()
        w.tick(max_tasks=20)
        self.assertTrue(any('Verdict: PILOT' in m for m in self.sent))

    def test_verdict_list_is_validated(self):
        path = self.dir / 'bad.toml'
        path.write_text(CONFIG.read_text().replace('per_idea_verdicts = ["pursue", "pilot"]',
                                                   'per_idea_verdicts = ["great"]'))
        with self.assertRaises(ValueError):
            load_settings(path)

    def test_baseline_is_added_once_researched_first_and_listed_first(self):
        from income_agent.dashboard import snapshot
        self.config['discovery']['baseline_ideas'] = ['Term deposit baseline']
        w = self.worker()
        w.tick(max_tasks=1)  # discovery runs; the baseline is selected ahead of discovered ideas
        w.schedule()
        rows = self.db.execute("SELECT title,origin,status FROM ideas WHERE origin='baseline'").fetchall()
        self.assertEqual([(r[0], r[2]) for r in rows], [('Term deposit baseline', 'researching')])
        for _ in range(3):
            w.tick(max_tasks=20)
        ideas = snapshot(self.db, self.config)['ideas']
        done = [i for i in ideas if i['status'] == 'complete']
        self.assertEqual(done[0]['title'], 'Term deposit baseline')
        extra, _ = research.summary_prompt({'title': 'x', 'origin': 'baseline'}, [])
        self.assertIn('LOW-RISK BASELINE', extra)
        extra, _ = research.summary_prompt({'title': 'x', 'origin': 'discovered'}, [])
        self.assertNotIn('LOW-RISK BASELINE', extra)


class TestQualityOnDashboard(Base):
    def test_measured_result_is_shown(self):
        from income_agent.dashboard import snapshot
        self.db.execute("""INSERT INTO improvements(status,evidence,started_at,updated_at)
                        VALUES('kept','12 known-answer cases: 0.5 → 0.7',1,1)""")
        self.assertIn('0.5 → 0.7', snapshot(self.db, self.config)['improvements'][0]['evidence'])


class TestModelSettings(Base):
    def command(self, **runtime):
        from pathlib import Path
        from unittest.mock import patch

        def run(cmd, **kwargs):
            Path(cmd[cmd.index('-o') + 1]).write_text('ok')
            return llm.subprocess.CompletedProcess(cmd, 0, '', '')
        with patch.dict(llm.os.environ, OPENAI_API_KEY='fake'), \
                patch.object(llm.shutil, 'which', return_value='/bin/codex'), \
                patch.object(llm.subprocess, 'run', side_effect=run) as call:
            llm.CodexBackend(dict(self.config['runtime'], **runtime)).complete('i', 'p')
        return call.call_args.args[0]

    def test_model_and_effort_reach_codex(self):
        cmd = self.command(model='gpt-x', reasoning_effort='high')
        self.assertEqual(cmd[cmd.index('-m') + 1], 'gpt-x')
        self.assertIn('model_reasoning_effort="high"', cmd)
        self.assertNotIn('-m', self.command(model='', reasoning_effort=''))


class TestDiscoveryRequests(Base):
    def test_timeout_diagnostics_follow_normal_retry_path(self):
        backend = llm.CodexBackend(self.config['runtime'])
        worker = self.worker(backend)
        failure = llm.subprocess.TimeoutExpired('codex', 1500, stderr=(
            b'waiting ' * 60 + b'fake-value sk-example\nAuthorization: Bearer hidden\nsearch stalled'))
        with mock.patch.object(llm, 'codex_config', return_value=('fake-value', [])), \
             mock.patch.object(llm.subprocess, 'run', side_effect=failure) as run:
            worker.tick(max_tasks=1)
            self.assertEqual(run.call_count, 1)
            failure.stderr = None
            failure.output = 'stdout fallback'
            with self.assertRaisesRegex(llm.ModelTimeoutError, 'stdout fallback'):
                backend.complete('', '')
        self.assertEqual(calls_today(self.db), 1)
        msg = self.db.execute("SELECT message FROM events WHERE kind='retry'").fetchone()[0]
        self.assertIn('elapsed ', msg)
        self.assertIn('timeout 1500s', msg)
        self.assertIn('search stalled', msg)
        self.assertLessEqual(len(msg.split(' — ')[1].split(' (retry')[0]), 300)
        for secret in ('fake-value', 'sk-example', 'hidden'):
            self.assertNotIn(secret, msg)

    def test_repeat_clicks_queue_one_run_and_status_reports_it(self):
        from income_agent.dashboard import control, discovery_status
        w = self.worker()
        w.tick(max_tasks=1)  # scheduled discovery runs
        self.assertEqual(discovery_status(self.db, self.config['runtime'])['state'], 'idle')
        control(self.db, {'action': 'discover'})
        self.assertEqual(discovery_status(self.db, self.config['runtime'])['state'], 'requested')
        w.schedule()
        control(self.db, {'action': 'discover'})
        w.schedule()
        pending = self.db.execute("""SELECT count(*) FROM tasks WHERE kind='discover'
                                  AND status='ready'""").fetchone()[0]
        self.assertEqual(pending, 1)
        status = discovery_status(self.db, self.config['runtime'])
        self.assertIsNotNone(status['last_at'])
        self.assertEqual(status['per_day'], 3.0)

    def test_discovery_gets_longer_model_timeout_than_research(self):
        backend = FakeBackend()
        w = self.worker(backend)
        w.tick(max_tasks=2)  # discovery, then the first research stage
        rt = self.config['runtime']
        self.assertEqual(backend.timeouts[0], rt['discovery_timeout_seconds'])
        self.assertIsNone(backend.timeouts[1])  # research stages use the backend default
        self.assertGreater(rt['lease_seconds'], rt['discovery_timeout_seconds'])


class TestPipeline(Base):
    def test_discovery_persists_calculations_in_one_call(self):
        backend = FakeBackend()
        worker = self.worker(backend)
        screened = [
            dict(name='Harbour issue', market='Bonds', url='https://example.org/harbour',
                 calc='Quoted maturity yield 6.1%, running 4.4%', outcome='returned',
                 reason='Review credit exposure'),
            dict(name='Valley units', market='Trusts', url='https://example.org/valley',
                 calc='Regular 0.84 / 28 = 3%', outcome='rejected',
                 reason='-A$814/yr vs cash, no sourced compensation'),
        ]
        idea = dict(title=screened[0]['name'], score=7, prerequisite_status='none')
        enqueue(self.db, 'discover', 'search', 'discover:calculations')
        self.db.commit()
        with mock.patch.dict(DISCOVERY, dict(screened=screened, ideas=[idea]), clear=True):
            worker.run_task(claim(self.db, 600, 3))
        result, = self.db.execute("SELECT result FROM tasks WHERE kind='discover'").fetchone()
        self.assertEqual(json.loads(result)['screened'], screened)
        self.assertEqual(dict(self.db.execute('SELECT title,score FROM ideas')), {idea['title']: 7})
        self.assertEqual(len(backend.calls), 1)
        self.assertEqual(calls_today(self.db), 1)

    def test_full_pipeline_discovers_researches_one_idea_and_summarises(self):
        backend = FakeBackend()
        w = self.worker(backend)
        for _ in range(5):
            w.tick(max_tasks=10)
        ideas = {r['title']: dict(r) for r in self.db.execute('SELECT * FROM ideas')}
        self.assertEqual(len(ideas), 2)
        first = ideas['Cash-secured puts on index ETFs']
        self.assertEqual(first['status'], 'complete')
        idea = get_idea(self.db, first['id'])
        self.assertEqual(idea['report']['verdict'], 'pilot')
        self.assertEqual(len(notes_for(self.db, first['id'])), len(research.STEPS))
        self.assertTrue(Path(first['report_path']).read_text().startswith('# Cash-secured puts'))
        urls = {s['url'] for s in idea['report']['sources']}
        self.assertIn('https://cite.example/a', urls)
        from income_agent import __version__
        self.assertEqual((first['started_version'], first['completed_version']), (__version__, __version__))
        self.assertTrue(any('Verdict: PILOT' in m and '#idea-' in m for m in self.sent))
        # The second idea is picked up only after the first finished: one at a time.
        self.assertIn(ideas['Monthly distribution bond ETF ladder']['status'], {'researching', 'complete'})
        self.assertLessEqual(self.db.execute("SELECT count(*) FROM ideas WHERE status='researching'").fetchone()[0], 1)

    def test_metrics_cost_no_extra_model_calls(self):
        # Exactly 7 model calls per idea (6 stages incl. key figures + summary), with and
        # without metrics_inputs. A figures note without JSON leaves the summary as before.
        for n, summary in enumerate((SUMMARY, SUMMARY_WITH_METRICS)):
            self.db.close()
            self.db = open_db(self.dir / f'agent-{n}.sqlite3')
            backend = FakeBackend(summary=summary, figures_note='## Data sheet\nNothing verified.')
            w = self.worker(backend)
            for _ in range(5):
                w.tick(max_tasks=10)
            title = 'Cash-secured puts on index ETFs'
            idea_calls = [p for p, _ in backend.calls if f'Idea: {title}\n' in p]
            self.assertEqual(len(idea_calls), 7)
            row = self.db.execute('SELECT id FROM ideas WHERE title=?', (title,)).fetchone()
            report = get_idea(self.db, row[0])['report']
            self.assertIn('metrics', report)
            if summary is SUMMARY_WITH_METRICS:
                self.assertAlmostEqual(report['metrics']['values']['after_tax_yield_pct'],
                                       14.4 * 0.68 - 0.2, places=3)
                # category "options": linear break-evens are skipped.
                self.assertNotIn('breakeven_fall_vs_zero_pct', report['metrics']['values'])
                md = Path(get_idea(self.db, row[0])['report_path']).read_text()
                self.assertIn('2008 proxy (price)', md)
                self.assertIn('2008 proxy (price)', json.dumps(report['metrics']['tables']))
                self.assertIn('Key numbers (computed)', md)

    def test_tax_rate_settings_validated(self):
        self.assertEqual(self.config['profile']['marginal_tax_rate'], 0.32)
        bad = self.dir / 'bad.toml'
        bad.write_text(CONFIG.read_text().replace('marginal_tax_rate = 0.32', 'marginal_tax_rate = 0.9'))
        with self.assertRaises(ValueError):
            load_settings(bad)
        bad.write_text(CONFIG.read_text().replace('[0.0, 0.32, 0.47]', '[0.0, "x"]'))
        with self.assertRaises(ValueError):
            load_settings(bad)

    def test_only_one_idea_researched_at_a_time(self):
        with self.db:
            for t in ('A income idea', 'B income idea', 'C income idea'):
                upsert_idea(self.db, {'title': t, 'score': 5})
        w = self.worker()
        w.schedule()
        w.schedule()
        self.assertEqual(self.db.execute("SELECT count(*) FROM ideas WHERE status='researching'").fetchone()[0], 1)

    def test_owner_idea_goes_first(self):
        with self.db:
            upsert_idea(self.db, {'title': 'High score idea', 'score': 10})
            upsert_idea(self.db, {'title': 'My own idea'}, origin='owner')
        self.worker().schedule()
        row = self.db.execute("SELECT title FROM ideas WHERE status='researching'").fetchone()
        self.assertEqual(row[0], 'My own idea')

    def test_zero_call_limit_means_unlimited(self):
        from income_agent.state import reserve_model_call
        for task_id in range(50):
            self.assertTrue(reserve_model_call(self.db, task_id, 0))
        self.assertEqual(calls_today(self.db), 50)

    def test_daily_allowance_defers_without_burning_attempts(self):
        self.config['runtime']['max_model_calls_per_day'] = 1
        w = self.worker()
        w.tick(max_tasks=5)
        self.assertEqual(calls_today(self.db), 1)
        deferred = self.db.execute("SELECT * FROM tasks WHERE kind='research'").fetchone()
        self.assertEqual(deferred['status'], 'ready')
        self.assertGreater(deferred['available_at'], 0)
        self.assertEqual(deferred['attempts'], 0)

    def test_web_search_rejection_falls_back_to_feeds(self):
        backend = FakeBackend(fail_web=True)
        w = self.worker(backend)
        w.tick(max_tasks=1)  # discovery fails once on web search
        self.assertTrue(self.db.execute("SELECT value FROM controls WHERE key='web_search_unavailable'").fetchone())
        self.db.execute("UPDATE tasks SET available_at=0")
        self.db.commit()
        w.tick(max_tasks=1)
        self.assertEqual(self.db.execute('SELECT count(*) FROM ideas').fetchone()[0], 2)
        self.assertFalse(backend.calls[-1][1])

    def test_config_problem_blocks_task(self):
        class Blocking:
            def complete(self, *a, **k):
                raise ModelBlocked('OPENAI_API_KEY is not set')
        w = self.worker(Blocking())
        w.tick(max_tasks=1)
        row = self.db.execute("SELECT status,error FROM tasks WHERE kind='discover'").fetchone()
        self.assertEqual(row['status'], 'blocked')

    def test_dismissed_idea_stops_research(self):
        w = self.worker()
        w.tick(max_tasks=1)
        idea_id = self.db.execute("SELECT id FROM ideas WHERE status='researching'").fetchone()[0]
        dashboard.idea_action(self.db, {'action': 'dismiss', 'id': idea_id})
        self.assertEqual(get_idea(self.db, idea_id)['status'], 'dismissed')
        w.tick(max_tasks=10)
        self.assertEqual(notes_for(self.db, idea_id), [])


def disclosure(previous=False):
    rows = [[end, label, value, '1.22'] for end, label, value in (
        ('2025-12-31', 'FY2025Q4', '1.34'), ('2026-03-31', 'FY2026Q1', '1.92'),
        ('2026-06-30', 'FY2026Q2', '2.47'), ('2026-09-30', 'FY2026Q3', '1.81'))]
    return ['DLR', 'USD', 'AFFO', 'original', 'diluted AFFO/share',
            'regular common dividend/share', 'https://example.org/' + ('old' if previous else 'new'),
            'page 5', rows]


def fenced(block):
    return '```affo\n' + json.dumps(block) + '\n```'


class TestAffo(unittest.TestCase):
    def compare(self, main, other):
        return research.affo.check([{'step': 'mechanics', 'body': fenced(main)},
                                    {'step': 'evidence', 'body': other}])

    def test_ratios(self):
        other = disclosure(True)
        for expected in ('4/4', '7.54', '4.88', '64.7%', '1.55×', 'FY2025Q4 91.0%'):
            self.assertIn(expected, self.compare(disclosure(), fenced(other)))
        other[-1].pop()
        self.assertIn('partially corroborated (3/4', self.compare(disclosure(), fenced(other)))

    def test_unavailable(self):
        good = fenced(disclosure(True))
        for body in ('```affo\n{\n```', good + '\n' + good, fenced(disclosure())):
            self.assertIn('unavailable', self.compare(disclosure(), body))
        for index, value in enumerate(('XYZ', 'AUD', 'different', 'restated', 'basic', 'special')):
            block = disclosure()
            block[index] = value
            self.assertIn('unavailable', self.compare(block, good))
        for replacement in ([], [disclosure()[-1][0]]):
            block = disclosure()
            block[-1][1:2] = replacement
            self.assertIn('unavailable', self.compare(block, good))
        block = disclosure()
        block[-1][0][0] = '2025-12-30'
        self.assertIn('unavailable', self.compare(block, good))
        self.assertEqual(research.affo.check([{'step': 'mechanics', 'body': 'legacy'}]), '')

    def test_exceptional(self):
        for column, value, expected in ((2, '0', 'uncovered'), (2, '-1', 'uncovered'),
                                        (3, '0', 'Coverage undefined')):
            main, other = disclosure(), disclosure(True)
            for row in main[-1] + other[-1]:
                row[column] = value
            self.assertIn(expected, self.compare(main, fenced(other)))


class TestKeyFiguresStage(Base):
    def test_conflict_survives_summary(self):
        class BlindBackend(FakeBackend):
            def complete(self, instructions, prompt, use_web=False, timeout=None):
                answer = super().complete(instructions, prompt, use_web, timeout)
                if 'Research stage: How it works' in prompt:
                    block = disclosure()
                    block[-1][0][2] = '1.92'
                    return Answer('Wrong 1.92 payout 60.1%\n' + 'notes\n' * 3000 + fenced(block))
                if 'Research stage: Returns & evidence' in prompt:
                    return Answer(fenced(disclosure(True)))
                return answer

        idea_id = self.start_idea([])
        backend = BlindBackend(summary=dict(SUMMARY, evidence_highlights=['60.1% payout, 19.8×']))
        worker = self.worker(backend)
        worker.enqueue_step(idea_id, self.TITLE, 0)
        self.run_ticks(worker)
        prompts = self.idea_calls(backend, self.TITLE)
        self.assertEqual(len(prompts), 7)
        self.assertNotIn('1.92', prompts[1])
        self.assertNotIn('60.1%', prompts[1])
        self.assertIn('AFFO conflict', prompts[-1])
        idea = get_idea(self.db, idea_id)
        self.assertEqual(idea['status'], 'complete')
        warning = idea['report']['evidence_highlights'][0]
        self.assertIn('FY2025Q4', warning)
        self.assertIn('1.92/1.22 vs 1.34/1.22', warning)
        self.assertIn(warning, Path(idea['report_path']).read_text())
        self.assertEqual(calls_today(self.db), len(backend.calls))

    TITLE = 'In-flight income idea'

    def start_idea(self, steps):
        with self.db:
            idea_id = upsert_idea(self.db, {'title': self.TITLE, 'score': 9})
            set_idea_status(self.db, idea_id, 'researching')
            for step in steps:
                self.db.execute('INSERT INTO notes(idea_id,step,body,sources,mode,created_at) '
                                "VALUES(?,?,?,?,?,0)", (idea_id, step, f'## {step}\n- notes', '[]', 'web search'))
        return idea_id

    def run_ticks(self, w, n=8):
        for _ in range(n):
            w.tick(max_tasks=10)
            with self.db:
                self.db.execute("UPDATE tasks SET available_at=0 WHERE status='ready'")

    def idea_calls(self, backend, title):
        return [p for p, _ in backend.calls if f'Idea: {title}\n' in p]

    def psa_report(self, mode):
        self.TITLE = 'Public Storage PSA'
        idea_id = self.start_idea(research.STEP_KEYS)
        source = {'source': 'https://example.org/psa', 'as_of': '2026-12-11'}
        figures = {'price': dict(source, value=324.66),
                   'income_per_unit_run_rate_annual': dict(source, value=12)}
        fx = dict(source, source='https://example.org/fx', pair='USD per AUD', value=0.65)
        if mode != 'legacy':
            figures.update(quote_currency='USD', income_currency='USD')
        if mode == 'verified':
            figures['quote_units_per_profile_currency'] = fx
        summary = dict(SUMMARY, metrics_inputs={
            'quote_currency': None, 'income_currency': None,
            'cash_benchmark': {'name': 'Savings', 'rate_pct': 5.5, 'url': 'https://example.org/cash'},
            'quote_units_per_profile_currency': fx})
        with self.db:
            self.db.execute("UPDATE notes SET body=? WHERE idea_id=? AND step='figures'",
                            (json.dumps(figures), idea_id))
            enqueue(self.db, 'summarize', self.TITLE, f'summarize:{idea_id}', idea_id, priority=40)
        backend = FakeBackend(summary=summary)
        self.run_ticks(self.worker(backend), 1)
        idea = get_idea(self.db, idea_id)
        self.assertEqual(idea['status'], 'complete')
        return idea['report']['metrics'], Path(idea['report_path']).read_text()

    def test_psa_synthetic_fx(self):
        m, md = self.psa_report('verified')
        v = m['values']
        self.assertAlmostEqual(v['units'], 200.2094, places=3)
        self.assertAlmostEqual(v['gross_yield_pct'], 1200 / 324.66, places=3)
        self.assertAlmostEqual(v['after_tax_yield_pct'], 816 / 324.66, places=3)
        self.assertAlmostEqual(v['cash_per_year'] * .68, 2513, delta=1)
        for text in ('USD 316.500', 'USD 328.642', 'A$3,696', '200.21',
                     '0.65 USD per AUD on 2026-12-11', 'https://example.org/fx',
                     'fractional units', 'unchanged FX'):
            self.assertIn(text, md)
        for price in ('259.728', '292.194', '324.660', '357.126'):
            self.assertIn(f'(USD {price})', md)
        self.assertNotIn('A$328.642', md)

    def test_psa_summary_only_fx(self):
        m, md = self.psa_report('missing')
        self.assertNotIn('units', m['values'])
        self.assertIn('Units omitted', md)
        self.assertIn('USD 328.642', md)

    def test_psa_legacy(self):
        m, md = self.psa_report('legacy')
        self.assertNotIn('units', m['values'])
        self.assertAlmostEqual(m['values']['gross_yield_pct'], 1200 / 324.66, places=3)
        self.assertNotIn('A$328.642', md)

    def test_full_pipeline_fills_key_numbers_from_figures(self):
        backend = FakeBackend(summary=SUMMARY_NO_FIGURES)
        w = self.worker(backend)
        for _ in range(5):
            w.tick(max_tasks=10)
        title = 'Cash-secured puts on index ETFs'
        self.assertEqual(len(self.idea_calls(backend, title)), 7)
        idea_id = self.db.execute('SELECT id FROM ideas WHERE title=?', (title,)).fetchone()[0]
        task = self.db.execute('SELECT * FROM tasks WHERE dedupe_key=?', (f'research:{idea_id}:figures',)).fetchone()
        self.assertEqual(task['status'], 'complete')
        self.assertEqual(calls_today(self.db), len(backend.calls))
        report = get_idea(self.db, idea_id)['report']
        m = report['metrics']
        self.assertAlmostEqual(m['values']['gross_yield_trailing_pct'], 1.08266 / 10.57 * 100, places=3)
        self.assertIn('excess_after_tax_pp', m['values'])
        self.assertEqual(m['values']['benchmark_rate_pct'], 4.5)
        self.assertFalse(any('Gross cash yield unknown' in x for x in m['warnings']))
        self.assertFalse(any('No cash benchmark rate' in x for x in m['warnings']))
        self.assertTrue(any('sources disagree on gross yield' in x for x in m['warnings']))
        prov = report['metrics_inputs']['_provenance']
        self.assertEqual(prov['income_per_unit_trailing_12m']['as_of'], '2026-12-11')
        self.assertIn('cash_benchmark.rate_pct', prov)
        self.assertIn('track_record', prov)
        self.assertIn('key_figures', report)
        self.assertTrue(any(t['title'].startswith('Track record vs cash: Cboe BXM') for t in m['tables']))
        md = Path(get_idea(self.db, idea_id)['report_path']).read_text()
        self.assertIn('**Figure sources**', md)
        self.assertNotIn('`_provenance`', md)
        summary_prompt = [p for p in self.idea_calls(backend, title) if '<research_notes>' in p][0]
        self.assertIn('<key_figures>', summary_prompt)
        self.assertIn('[key figures JSON: see <key_figures>]', summary_prompt)

    def test_idea_with_summary_already_queued_still_summarises_without_figures(self):
        idea_id = self.start_idea(['mechanics', 'evidence', 'risks', 'practical', 'playbook'])
        with self.db:
            enqueue(self.db, 'summarize', f'Executive summary: {self.TITLE}', f'summarize:{idea_id}',
                    idea_id, priority=40)
        backend = FakeBackend()
        self.run_ticks(self.worker(backend), 3)
        self.assertEqual(get_idea(self.db, idea_id)['status'], 'complete')
        self.assertEqual(len(self.idea_calls(backend, self.TITLE)), 1)  # summary only: 6 for the idea
        self.assertIsNone(self.db.execute('SELECT 1 FROM tasks WHERE dedupe_key=?',
                                          (f'research:{idea_id}:figures',)).fetchone())
        self.assertNotIn('key_figures', get_idea(self.db, idea_id)['report'])
        self.assertEqual(calls_today(self.db), len(backend.calls))

    def test_mid_research_idea_gets_figures_after_playbook_and_failures_count(self):
        idea_id = self.start_idea(['mechanics', 'evidence', 'risks', 'practical'])
        with self.db:
            enqueue(self.db, 'research', f'Implementation playbook: {self.TITLE}',
                    f'research:{idea_id}:playbook', idea_id, {'step': 'playbook'}, priority=40)
        backend = FakeBackend(fail_figures=1)
        self.run_ticks(self.worker(backend))
        self.assertEqual(get_idea(self.db, idea_id)['status'], 'complete')
        task = self.db.execute('SELECT * FROM tasks WHERE dedupe_key=?', (f'research:{idea_id}:figures',)).fetchone()
        self.assertEqual((task['status'], task['attempts']), ('complete', 2))
        # playbook + failed figures + figures + summary; the failed call is counted too.
        self.assertEqual(len(self.idea_calls(backend, self.TITLE)), 4)
        self.assertEqual(calls_today(self.db), len(backend.calls))
        steps = [n['step'] for n in notes_for(self.db, idea_id)]
        self.assertEqual(steps[-2:], ['playbook', 'figures'])
        self.assertIn('_provenance', get_idea(self.db, idea_id)['report']['metrics_inputs'])

    def test_missing_required_note_still_blocks(self):
        idea_id = self.start_idea(['mechanics', 'evidence', 'risks', 'practical', 'figures'])
        with self.db:
            enqueue(self.db, 'summarize', f'Executive summary: {self.TITLE}', f'summarize:{idea_id}',
                    idea_id, priority=40)
        self.run_ticks(self.worker(), 1)
        row = self.db.execute('SELECT status,error FROM tasks WHERE dedupe_key=?', (f'summarize:{idea_id}',)).fetchone()
        self.assertEqual(row['status'], 'blocked')
        self.assertIn('playbook', row['error'])


def figures_text(**changes):
    data = json.loads(json.dumps(FIGURES))
    data.update(changes)
    return '```json\n' + json.dumps(data) + '\n```'


class TestSecondaryIncome(unittest.TestCase):
    def setUp(self):
        self.rows = [[(date.today() - timedelta(days=i)).isoformat(), .19, False]
                     for i in (10, 100, 190, 280)]

    def calculate(self, **changes):
        raw = dict(tier='secondary', source='https://a.example', second_source='https://b.example',
                   currency='AUD', second_currency='AUD', security='ASX:IFRA',
                   second_security='ASX:IFRA', payments=self.rows, second_payments=self.rows)
        raw.update(changes)
        meta = dict(source='https://issuer.example', as_of=date.today().isoformat())
        data = dict(quote_currency='AUD', income_currency='AUD', price=dict(meta, value=25.30),
                    payments_per_year=dict(meta, value=4), income_per_unit_trailing_12m=raw,
                    cash_benchmark=dict(meta, name='Savings', rate_pct=5.5))
        figures = research.parse_figures(json.dumps(data))
        inputs = dict(capital=100000, income_per_unit_trailing_12m=.9,
                      income_per_unit_run_rate_annual=.9, gross_cash_yield_pct=6)
        backend = FakeBackend(summary={'metrics_inputs': inputs})
        idea = {'title': 'IFRA'}
        answer = backend.complete(*research.summary_prompt(idea, [], figures))
        profile = dict(currency='AUD', marginal_tax_rate=.32)
        return research.parse_summary(answer.text, [], profile, idea, figures)['metrics']

    def test_ifra(self):
        result = self.calculate()
        v = result['values']
        self.assertAlmostEqual(v['gross_yield_trailing_pct'], 3.004, places=3)
        self.assertAlmostEqual(v['after_tax_yield_pct'], 2.043, places=3)
        self.assertAlmostEqual(v['excess_after_tax_pp'], -1.697, places=3)
        self.assertIn('breakeven_price_vs_cash', v)
        self.assertTrue(result['tables'])
        self.assertIn('not confirmed by issuer', ' '.join(result['warnings']))
        item = result['inputs']['_provenance'][research.TRAILING]
        self.assertEqual((item['tier'], item['count'], item['value']), ('secondary', 4, .76))
        self.assertEqual(item['second_source'], 'https://b.example')

    def test_special_and_rounding(self):
        rows = [[self.rows[0][0], .185, True]] + self.rows[1:]
        inputs = self.calculate(second_payments=rows)['inputs']
        self.assertEqual(inputs[research.TRAILING], .755)
        self.assertIsNone(inputs.get(research.RUN_RATE))

    def test_rejections(self):
        future = (date.today() + timedelta(days=1)).isoformat()
        for changes in [dict(second_source='https://sub.a.example'), dict(second_currency='USD'),
                        dict(second_security='ASX:OTHER'), dict(second_payments=self.rows[1:]),
                        dict(second_payments=self.rows[1:] + [self.rows[1]]),
                        dict(second_payments=self.rows[1:] + [[future, .19, False]]),
                        dict(second_payments=self.rows[1:] + [[self.rows[0][0], .2, False]])]:
            with self.subTest(changes=changes):
                result = self.calculate(**changes)
                self.assertIn('not used', ' '.join(result['warnings']))
                self.assertNotIn('after_tax_yield_pct', result['values'])


class TestSecondaryClose(unittest.TestCase):
    def setUp(self):
        self.today = date.today().isoformat()
        obs = dict(value=282.70, security='NYSE:MCD', currency='USD',
                   basis='unadjusted_close', source='https://finance.yahoo.com/MCD',
                   as_of=self.today)
        self.price = dict(obs, tier='secondary', **{'second_' + k: v for k, v in obs.items()})
        self.price.update(second_value=282.71, second_source='https://stockanalysis.com/MCD')

    def calculate(self, price):
        evidence = dict(source='https://issuer.example/data', as_of=self.today)
        data = dict(price=price, quote_currency='USD', income_currency='USD',
                    income_per_unit_run_rate_annual=dict(evidence, value=7.72),
                    income_per_unit_trailing_12m=dict(evidence, value=7.5),
                    cash_benchmark=dict(evidence, name='Savings', rate_pct=5.55),
                    quote_units_per_profile_currency=dict(evidence, pair='USD per AUD', value=.65))
        backend = FakeBackend(figures_note=json.dumps(data),
                              summary={'metrics_inputs': {'capital': 100000, 'price': 282.71}})
        figures = research.parse_figures(backend.complete('', 'Research stage: Key figures check').text)
        instructions, prompt = research.summary_prompt({'title': 'MCD'}, [], figures)
        answer = backend.complete(instructions, prompt)
        profile = dict(currency='AUD', marginal_tax_rate=.32)
        return research.parse_summary(answer.text, [], profile, {'title': 'MCD'}, figures)['metrics']

    def test_mcd(self):
        result = self.calculate(self.price)
        values = result['values']
        self.assertAlmostEqual(values['gross_yield_run_rate_pct'], 2.73, places=2)
        self.assertAlmostEqual(values['gross_yield_trailing_pct'], 7.5 / 282.71 * 100, places=3)
        self.assertAlmostEqual(values['after_tax_yield_pct'], 1.86, places=2)
        self.assertAlmostEqual(values['excess_after_tax_pp'] * 1000, -1917, delta=1)
        self.assertAlmostEqual(values['units'], 65000 / 282.71, places=3)
        self.assertIn('breakeven_price_vs_cash', values)
        self.assertTrue(result['tables'])
        checks = ' '.join(result['warnings'])
        self.assertNotIn('Gross cash yield unknown', checks)
        self.assertIn('upstream feed', checks)
        for key in ('source', 'second_source'):
            self.assertIn(self.price[key], checks)
        inputs = result['inputs']
        price = inputs['_provenance']['price']
        self.assertEqual(price['tier'], 'secondary')
        self.assertEqual(price['second_value'], 282.70)
        self.assertEqual(price['second_source'], self.price['source'])
        duration = dict(kind='effective', instrument='bond_fund', ticker='MCD', years=5,
                        source=price['source'], as_of=self.today)
        self.assertIsNone(research._bond_duration(duration, {'title': 'MCD'}, inputs))

    def test_rejections(self):
        cases = [({'second_source': 'https://au.finance.yahoo.com/MCD'}, 'distinct'),
                 ({'second_source': 'http://other.com'}, 'https'),
                 ({'second_as_of': '2001-01-01'}, 'dates differ'),
                 ({'second_basis': 'Adj Close'}, 'unadjusted'),
                 ({'basis': 'intraday'}, 'unadjusted'),
                 ({'second_security': 'ASX:MCD'}, 'security'),
                 ({'second_currency': 'AUD'}, 'currency'),
                 ({'second_value': 290}, 'tolerance'),
                 ({'value': 0}, 'positive'), ({'second_value': float('inf')}, 'finite')]
        for offset in (-8, 1):
            day = (date.today() + timedelta(days=offset)).isoformat()
            cases.append((dict(as_of=day, second_as_of=day), 'stale'))
        cases.extend(({k: None}, 'missing') for k in self.price if k.startswith('second_'))
        for changes, reason in cases:
            with self.subTest(changes=changes):
                result = self.calculate(dict(self.price, **changes))
                self.assertIsNone(result['inputs'].get('price'))
                checks = ' '.join(result['warnings'])
                self.assertIn(reason, checks)
                if reason == 'tolerance':
                    for part in ('290', '282.7', 'finance.yahoo.com', 'stockanalysis.com'):
                        self.assertIn(part, checks)

    def test_boundaries_and_legacy(self):
        day = (date.today() - timedelta(days=7)).isoformat()
        for low, high in [(100, 100.5), (1, 1.02)]:
            price = dict(self.price, value=high, second_value=low, as_of=day, second_as_of=day,
                         source='https://marketindex.com.au/a', second_source='https://asx.com.au/a')
            self.assertEqual(self.calculate(price)['inputs']['price'], high)
        legacy = dict(value=100, source='https://issuer.example/nav', as_of='2020-01')
        parsed = research.parse_figures(json.dumps(dict(price=legacy)))
        self.assertEqual(parsed['fields']['price'], dict(legacy, note=''))
        primary = dict(legacy, tier='primary', second_value=200)
        self.assertEqual(research.parse_figures(json.dumps(dict(price=primary))), parsed)


class TestFigures(unittest.TestCase):
    def test_parse_unwraps_values_and_keeps_provenance(self):
        f = research.parse_figures(FIGURES_NOTE)
        t12 = f['fields']['income_per_unit_trailing_12m']
        self.assertEqual(t12['value'], 1.08266)  # string "1.08266" coerced by metrics.num
        self.assertEqual((t12['source'], t12['as_of'], t12['count']),
                         ('https://www.globalxetfs.com.au/uyld', '2026-12-11', 12))
        self.assertEqual(f['cash_benchmark']['rate_pct'], 4.5)
        self.assertEqual(f['track_record']['max_drawdown_pct'], -35.8)
        self.assertEqual(len(f['discrepancies']), 1)
        self.assertEqual(f['warnings'], [])

    def test_parse_garbage_returns_empty(self):
        for text in ('no json here', '', None, '```json\n[1,2]\n```', '{"price": '):
            self.assertEqual(research.parse_figures(text), {}, text)

    def test_parse_unit_guards(self):
        f = research.parse_figures(figures_text(
            price={'value': 1.55, 'source': 'https://x.example/p', 'as_of': '2026-12-01'},
            income_per_unit_run_rate_annual={'value': '8.16c', 'source': 'https://x.example/d', 'as_of': '2026-12-01'},
            income_per_unit_trailing_12m={'value': 8.16, 'source': 'https://x.example/d', 'as_of': '2026-12-01',
                                          'count': 12},
            policy_rate_pct={'value': 0.0485, 'source': 'https://rba.example/', 'as_of': '2026-12-08'},
            gross_cash_yield_pct={'value': 'unknown', 'source': 'https://x.example/', 'as_of': '2026-12-01'},
            round_trip_cost_pct={'value': 0.1, 'source': 'http://insecure.example/', 'as_of': '2026-12-01'},
            cash_benchmark={'name': 'Saver', 'rate_pct': 0.045, 'url': 'https://b.example/', 'as_of': '2026-12-01'}))
        fields = f['fields']
        self.assertNotIn('income_per_unit_run_rate_annual', fields)  # cents string rejected
        self.assertNotIn('income_per_unit_trailing_12m', fields)  # 526 % yield: cents, not dollars
        self.assertNotIn('policy_rate_pct', fields)  # fraction
        self.assertNotIn('gross_cash_yield_pct', fields)
        self.assertEqual(fields['round_trip_cost_pct']['source'], '')  # non-https dropped
        self.assertNotIn('cash_benchmark', f)
        joined = ' '.join(f['warnings'])
        self.assertIn('cents instead of dollars', joined)
        self.assertIn('policy_rate_pct = 0.0485 looks like a fraction', joined)
        self.assertIn('cash_benchmark.rate_pct = 0.045 looks like a fraction', joined)

    def test_regular_distributions(self):
        amounts = [.132470, .035221, .050700, .043779, .047623, .040251,
                   .035108, .050236, .056704, .048721, .048259, .055524]
        records = [[f'2026-{i:02}-{day:02}', amount] for i, (day, amount) in
                   enumerate(zip([2, 2, 2, 1, 1, 1, 1, 3, 1, 1, 2, 1], amounts), 1)]
        meta = dict(source='https://issuer.example/history', as_of='2026-12-18')
        raw = dict(meta, history_type='issuer', coverage_start='2025-12-18', count=12,
                   value=.644596, payments=records, variable_distribution=True,
                   regime_start='2026-02-02', regime_source=meta['source'])

        def parse(**changes):
            return research.parse_figures(figures_text(
                quote_currency='AUD', income_currency='AUD', price=dict(meta, value=7.07),
                cash_benchmark=dict(FIGURES['cash_benchmark'], rate_pct=5.75),
                income_per_unit_trailing_12m=dict(raw, **changes)))

        figures = parse()
        profile = dict(currency='AUD', marginal_tax_rate=.32)
        inputs, _ = research.merge_figures({}, figures)
        result = research.metrics.compute(inputs, profile)
        report = '\n'.join(research.metrics.markdown_lines(result))
        task, data = research.summary_prompt({'title': 'YMAX'}, [], figures, profile)
        for phrase in ['0.046557', '7.90%', '5.37%', '+1.46 pp', '0.048259', '0.035108',
                       '464.', '337.', '534.', 'Frequency change', '11 monthly']:
            self.assertIn(phrase, report)
            self.assertIn(phrase, data)
        self.assertIn('verdict_reason', task)
        self.assertNotIn('After tax', research.metrics.compute(inputs, {'currency': 'AUD'})['tables'][0]['columns'])
        self.assertEqual(research.figures_for_prompt(figures),
                         research.figures_for_prompt(parse(variable_distribution=False)))
        for bad in [dict(regime_source=''), dict(payments=records[:-1]), dict(value=.65),
                    dict(exceptions=[dict(date=records[-1][0], amount=.01, reason='special')])]:
            item = parse(**bad)['fields'][research.TRAILING]
            self.assertNotIn('regular', item)
            self.assertIn('value', item)
        adjusted = parse(exceptions=[dict(date=records[-1][0], amount=.01, reason='special',
                                          source=meta['source'])])
        self.assertAlmostEqual(adjusted['fields'][research.TRAILING]['regular']['observations'][-1][1],
                               .045524)

    def test_confirmed_skips(self):
        meta = dict(source='https://issuer.example/history', as_of='2026-12-31')
        records = [[f'2026-{i:02}-10', .128] for i in range(1, 10)] + [['2026-12-10', .1305]]
        history = dict(meta, value=1.2825, count=10, history_type='issuer',
                       coverage_start='2025-12-31', payments=records,
                       skipped_months=['2026-10', '2026-11'])

        def calculate(raw, frequency=12, annual=1.55):
            note = figures_text(quote_currency='USD', income_currency='USD', price=dict(meta, value=25.35), round_trip_cost_pct=None,
                                payments_per_year=dict(meta, value=frequency),
                                income_per_unit_trailing_12m=raw,
                                income_per_unit_run_rate_annual=dict(meta, value=annual),
                                cash_benchmark=dict(FIGURES['cash_benchmark'], rate_pct=5.5))
            inputs, _ = research.merge_figures({}, research.parse_figures(note))
            return research.metrics.compute(inputs, {'marginal_tax_rate': .32})

        schp = dict(history, as_of='2026-12-18', coverage_start='2025-12-18',
                    skipped_months=['2026-01', '2026-02', '2026-03'],
                    payments=[['2025-12-19', .1766], ['2026-04-01', .0274], ['2026-05-01', .0958],
                              ['2026-06-01', .2031], ['2026-07-01', .2214], ['2026-08-03', .2160],
                              ['2026-09-01', .0773], ['2026-10-01', .0560], ['2026-11-02', .0799],
                              ['2026-12-01', .1290]])
        self.assertIn('gross_yield_trailing_pct', calculate(schp)['values'])
        partial = dict(schp, skipped_months=['2026-02', '2026-03'])
        self.assertNotIn('gross_yield_trailing_pct', calculate(partial)['values'])
        shifted = dict(partial, january_ex_date='2025-12-19', variable_distribution=True)
        self.assertIn('gross_yield_regular_pct', calculate(shifted)['values'])
        self.assertNotIn('gross_yield_trailing_pct',
                         calculate(dict(schp, skipped_months=['2026-01', '2026-02']))['values'])
        skipped = calculate(dict(history, variable_distribution=True))
        self.assertIn('periods missed 2', str(skipped))
        self.assertIn('0.106875', str(skipped))
        result = calculate(history)
        for key, expected in [('after_tax_yield_trailing_pct', 3.44),
                              ('excess_after_tax_trailing_pp', -.30),
                              ('after_tax_yield_run_rate_pct', 4.16),
                              ('excess_after_tax_run_rate_pp', .42)]:
            self.assertAlmostEqual(result['values'][key], expected, places=2)
        for phrase in ('10 of 12', '11 latest-sized', 'Income bases diverge',
                       'Only the annualised run-rate beats cash', 'before unknown trading costs',
                       'assumes every scheduled payment'):
            self.assertIn(phrase, str(result))
        for change in [dict(count=13), dict(value=1), dict(skipped_months=[]),
                       dict(coverage_start='2026-02-01'), dict(payments=records[1:] + [records[1]]),
                       dict(payments=records[1:] + [['2025-12-31', .128]])]:
            self.assertNotIn('after_tax_yield_trailing_pct', calculate(dict(history, **change))['values'])
        quarterly = dict(history, count=3, payments=records[:9:3], value=.384,
                         skipped_months=['2026-10'])
        result = calculate(quarterly, 4, 25.35 * .055)
        self.assertIn('3 of 4', str(result))
        self.assertIn('5 latest-sized', str(result))
        self.assertIn('Exceeds the schedule', str(result))
        self.assertIn('11 latest-sized', str(calculate(history, 12, 25.35 * .055 * 1.2)))
        self.assertNotIn('latest-sized', str(calculate(dict(meta, count=12, value=1.55))))

    def test_trailing_count_must_match_frequency(self):
        t12 = dict(FIGURES['income_per_unit_trailing_12m'], count=13)
        f = research.parse_figures(figures_text(income_per_unit_trailing_12m=t12))
        self.assertNotIn('income_per_unit_trailing_12m', f['fields'])
        self.assertTrue(any('sums 13 declarations but payments_per_year is 12' in w for w in f['warnings']))

    def test_merge_fills_gaps_with_provenance(self):
        inputs, warnings = research.merge_figures({'price': None, 'cash_benchmark': {'rate_pct': None}},
                                                  research.parse_figures(FIGURES_NOTE))
        self.assertEqual(inputs['income_per_unit_trailing_12m'], 1.08266)
        self.assertEqual(inputs['cash_benchmark']['url'], 'https://bank.example.com/saver')
        self.assertEqual(inputs['policy_rate_pct'], 4.85)
        self.assertEqual(set(inputs['_provenance']) >= {'price', 'income_per_unit_trailing_12m',
                                                        'cash_benchmark.rate_pct', 'track_record'}, True)
        self.assertFalse(any('replaced' in w or 'kept' in w for w in warnings))

    def test_merge_replaces_unsourced_summary_values(self):
        figures = research.parse_figures(FIGURES_NOTE)
        inputs, warnings = research.merge_figures(
            {'price': 9.0, 'cash_benchmark': {'name': 'Illustrative', 'rate_pct': 4.0},
             'track_record': {'name': 'Remembered', 'annualised_total_return_pct': 9}}, figures)
        self.assertEqual(inputs['price'], 10.57)
        self.assertEqual(inputs['cash_benchmark']['rate_pct'], 4.5)
        self.assertEqual(inputs['track_record']['name'], 'Cboe BXM')
        joined = ' '.join(warnings)
        self.assertIn('unsourced summary value 9 replaced by key figure 10.57', joined)
        self.assertIn('unsourced summary rate 4% replaced by key figure 4.5%', joined)
        self.assertIn('unsourced summary record replaced', joined)

    def test_merge_keeps_sourced_summary_value_and_flags_conflict(self):
        figures = research.parse_figures(FIGURES_NOTE)
        inputs, warnings = research.merge_figures(
            {'price': 9.0, 'payments_per_year': 12.2,
             'input_sources': {'price': 'https://own.example/p', 'payments_per_year': 'https://own.example/d'},
             'cash_benchmark': {'name': 'Big4 saver', 'rate_pct': 4.0, 'url': 'https://big4.example/'}}, figures)
        self.assertEqual(inputs['price'], 9.0)
        # Within 5 %: the sources agree, so the verified figure is used and recorded; no Check.
        self.assertEqual(inputs['payments_per_year'], 12)
        self.assertIn('payments_per_year', inputs['_provenance'])
        self.assertEqual(inputs['cash_benchmark']['rate_pct'], 4.0)
        self.assertNotIn('price', inputs['_provenance'])
        joined = ' '.join(warnings)
        self.assertIn('summary value 9 (https://own.example/p) differs from key figure 10.57', joined)
        self.assertIn('summary rate 4% (Big4 saver, https://big4.example/) differs', joined)
        self.assertNotIn('payments_per_year', joined)

    def test_merge_ignores_figures_without_source_or_date(self):
        f = research.parse_figures(figures_text(
            price={'value': 10.57, 'source': '', 'as_of': '2026-12-11'},
            cash_benchmark={'name': 'Saver', 'rate_pct': 4.5, 'url': 'https://b.example/', 'as_of': ''}))
        inputs, warnings = research.merge_figures({}, f)
        self.assertNotIn('price', inputs)
        self.assertNotIn('cash_benchmark', inputs)
        self.assertTrue(any('Key figure price ignored' in w for w in warnings))

    def test_parse_summary_merges_before_compute(self):
        figures = research.parse_figures(FIGURES_NOTE)
        r = research.parse_summary(json.dumps(SUMMARY_NO_FIGURES), [],
                                   {'jurisdiction': 'Australia', 'currency': 'AUD', 'marginal_tax_rate': 0.32},
                                   {'category': 'dividends'}, figures)
        v = r['metrics']['values']
        self.assertAlmostEqual(v['after_tax_yield_pct'], 1.08266 / 10.57 * 100 * 0.68 - 0.35, places=3)
        self.assertIn('breakeven_fall_vs_cash_pct', v)
        self.assertEqual(r['key_figures'], figures)
        # Without figures the same summary gives the old empty result.
        old = research.parse_summary(json.dumps(SUMMARY_NO_FIGURES), [], None, None)
        self.assertTrue(any('Gross cash yield unknown' in w for w in old['metrics']['warnings']))
        self.assertNotIn('key_figures', old)

    def test_prompts(self):
        notes = [{'step': 'mechanics', 'body': 'How it works'}, {'step': 'figures', 'body': FIGURES_NOTE}]
        task, data = research.summary_prompt({'title': 'UYLD'}, notes, research.parse_figures(FIGURES_NOTE))
        self.assertIn('Rules for key_figures', task)
        self.assertIn('<key_figures>', data)
        self.assertEqual(data.count('"income_per_unit_trailing_12m"'), 1)  # JSON not sent twice
        task, data = research.summary_prompt({'title': 'UYLD'}, notes[:1])
        self.assertNotIn('key_figures', task + data)
        big = research.parse_figures(figures_text(discrepancies=[
            {'field': f'f{i}', 'values': 'x' * 200, 'sources': 'y'} for i in range(5)]))
        for item in big['fields'].values():
            item['note'] = 'n' * 600
        self.assertLessEqual(len(research.figures_for_prompt(big)), research.FIGURES_PROMPT_LIMIT)
        config = load_settings(CONFIG)
        p = research.step_prompt(config, {'title': 'UYLD'}, 'figures', [], '', True)
        self.assertIn('Research stage: Key figures check', p)
        self.assertIn('in Australia', p)
        self.assertNotIn('{jurisdiction}', p)
        self.assertIn('Research date: ', p)
        self.assertEqual(research.STEP_KEYS[-1], 'figures')


class TestParsing(unittest.TestCase):
    def test_extract_json_fenced_and_bare(self):
        self.assertEqual(research.extract_json('x ```json\n{"a": 1}\n``` y'), {'a': 1})
        self.assertEqual(research.extract_json('Here: {"a": {"b": 2}} done'), {'a': {'b': 2}})
        with self.assertRaises(ValueError):
            research.extract_json('no json')

    def test_summary_normalisation(self):
        r = research.parse_summary('{"verdict": "YOLO", "risk_rating": 9, "sources": ["javascript:x"]}', [])
        self.assertEqual(r['verdict'], 'watch')
        self.assertEqual(r['risk_rating'], 5)
        self.assertEqual(r['sources'], [])

    def test_feed_parsing_and_html_stripping(self):
        items = sources.parse_feed(RSS)
        self.assertEqual(items[0]['summary'], 'Put writing index beat')
        self.assertEqual(len(items), 2)

    def test_url_checks_reject_non_https_and_private(self):
        with self.assertRaises(sources.FetchBlocked):
            sources.check_url('http://example.com')
        with self.assertRaises(sources.FetchBlocked):
            sources.check_url('https://127.0.0.1/')

    def test_codex_config_requires_openai_key_and_cli(self):
        with mock.patch.dict(os.environ, {}, clear=True), mock.patch.object(llm.shutil, 'which', return_value=None):
            self.assertEqual(llm.codex_config(), ('', [
                'Codex CLI is not installed or not on PATH', 'OPENAI_API_KEY is not set']))
        with mock.patch.dict(os.environ, {'OPENAI_API_KEY': 'test-key'}, clear=True), \
                mock.patch.object(llm.shutil, 'which', return_value='/usr/bin/codex'):
            self.assertEqual(llm.codex_config(), ('test-key', []))


class TestState(Base):
    def test_dedupe(self):
        with self.db:
            self.assertIsNotNone(upsert_idea(self.db, {'title': 'The Wheel strategy'}))
            self.assertIsNone(upsert_idea(self.db, {'title': 'wheel strategy!'}))
            self.assertIsNotNone(enqueue(self.db, 'discover', 't', 'k'))
            self.assertIsNone(enqueue(self.db, 'discover', 't', 'k'))

    def test_pause_blocks_claims(self):
        with self.db:
            enqueue(self.db, 'discover', 't', 'k')
        dashboard.control(self.db, {'action': 'pause'})
        self.assertIsNone(claim(self.db, 300, 3))
        dashboard.control(self.db, {'action': 'resume'})
        self.assertIsNotNone(claim(self.db, 300, 3))


class TestDashboard(Base):
    def test_auth_and_state(self):
        handler = dashboard.make_handler(str(CONFIG), str(self.dir / 'agent.sqlite3'), 'secret-token')
        try:
            server = ThreadingHTTPServer(('127.0.0.1', 0), handler)
        except PermissionError:  # sandboxed agent runs; the supervisor's own test run has sockets
            self.skipTest('local sockets are blocked in this sandbox')
        threading.Thread(target=server.serve_forever, daemon=True).start()
        base = f'http://127.0.0.1:{server.server_address[1]}'
        try:
            with self.assertRaises(HTTPError) as ctx:
                request.urlopen(base + '/api/state')
            self.assertEqual(ctx.exception.code, 401)
            auth = {'Authorization': 'Bearer secret-token'}
            req = request.Request(base + '/api/ideas', data=json.dumps({'action': 'add', 'title': 'Covered calls'}).encode(),
                                  headers={**auth, 'Content-Type': 'application/json'})
            request.urlopen(req)
            state = json.load(request.urlopen(request.Request(base + '/api/state', headers=auth)))
            self.assertEqual(state['ideas'][0]['title'], 'Covered calls')
            self.assertEqual(state['ideas'][0]['status'], 'queued')
            detail = json.load(request.urlopen(request.Request(base + f'/api/ideas/{state["ideas"][0]["id"]}', headers=auth)))
            self.assertEqual(detail['notes'], [])
            page = request.urlopen(base + '/').read().decode()
            self.assertIn('Income ideas', page)
        finally:
            server.shutdown()
            server.server_close()


def _in_use(*_):
    raise OSError(errno.EADDRINUSE, 'Address already in use')


class _FakeResponse(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()


class _FakeOpener:
    def __init__(self, body=None, error=None):
        self.body, self.error, self.calls = body, error, []

    def open(self, url, timeout=None):
        self.calls.append((url, timeout))
        if self.error:
            raise self.error
        return _FakeResponse(self.body)


class TestDashboardPort(unittest.TestCase):
    """Offline: no real sockets; a second Income Desk dashboard must not cause a crash loop."""

    def setUp(self):
        self.sleeps, self.logs, self.probes = [], [], []

    def bind(self, factory, occupant, **kw):
        def probe(host, port):
            self.probes.append((host, port))
            return occupant
        return dashboard.bind_server('127.0.0.1', 8767, object(), factory=factory, probe=probe,
                                     sleep=self.sleeps.append,
                                     log=lambda msg, **_: self.logs.append(msg), **kw)

    def test_free_port_binds_once_without_probe_or_sleep(self):
        calls = []
        result = self.bind(lambda *a: calls.append(a) or 'server', None)
        self.assertEqual(result, 'server')
        self.assertEqual(len(calls), 1)
        self.assertEqual(self.probes, [])
        self.assertEqual(self.sleeps, [])

    def test_waits_for_other_income_desk_then_takes_over(self):
        attempts = iter([_in_use, _in_use, lambda *a: 'server'])
        result = self.bind(lambda *a: next(attempts)(*a),
                           {'status': 'ok', 'app': 'income-desk', 'version': '0.4.9'})
        self.assertEqual(result, 'server')
        self.assertEqual(self.sleeps, [5, 5])
        self.assertEqual(len(self.logs), 1)  # rate-limited
        self.assertIn('version 0.4.9', self.logs[0])
        self.assertIn('lsof -nP -iTCP:8767 -sTCP:LISTEN', self.logs[0])

    def test_wait_log_repeats_after_interval_and_names_legacy(self):
        attempts = iter([_in_use, _in_use, _in_use, lambda *a: 'server'])
        ticks = iter([0, 100, 700, 700])
        self.bind(lambda *a: next(attempts)(*a), {'status': 'ok'}, clock=lambda: next(ticks))
        self.assertEqual(len(self.logs), 2)
        self.assertIn('legacy/unknown', self.logs[0])

    def test_foreign_program_fails_fast(self):
        with self.assertRaises(ValueError) as ctx:
            self.bind(_in_use, None)
        self.assertIn('try --port 8768', str(ctx.exception))
        self.assertEqual(self.sleeps, [])

    def test_other_os_errors_propagate(self):
        def denied(*_):
            raise PermissionError(errno.EACCES, 'denied')
        with self.assertRaises(PermissionError):
            self.bind(denied, {'app': 'income-desk'})
        self.assertEqual(self.probes, [])

    def test_default_factory_uses_daemon_threads(self):
        self.assertTrue(dashboard._Server.daemon_threads)
        self.assertTrue(issubclass(dashboard._Server, ThreadingHTTPServer))

    def test_occupant_probe(self):
        new = {'status': 'ok', 'app': 'income-desk', 'version': '0.6.0'}
        opener = _FakeOpener(json.dumps(new).encode())
        self.assertEqual(dashboard.income_desk_occupant('0.0.0.0', 8767, opener=opener), new)
        self.assertEqual(opener.calls[0][0], 'http://127.0.0.1:8767/healthz')
        self.assertLessEqual(opener.calls[0][1], 2)
        legacy = _FakeOpener(b'{"status": "ok"}')
        self.assertEqual(dashboard.income_desk_occupant('127.0.0.1', 8767, opener=legacy), {'status': 'ok'})
        for opener in (_FakeOpener(b'{"hello": 1}'), _FakeOpener(b'not json'), _FakeOpener(b'[1]'),
                       _FakeOpener(b'{"status": "ok", "app": "other"}'),
                       _FakeOpener(error=URLError('refused')), _FakeOpener(error=TimeoutError())):
            self.assertIsNone(dashboard.income_desk_occupant('localhost', 8767, opener=opener))
        ipv6 = _FakeOpener(error=URLError('x'))
        dashboard.income_desk_occupant('::', 8767, opener=ipv6)
        self.assertEqual(ipv6.calls[0][0], 'http://[::1]:8767/healthz')

    def test_default_probe_bypasses_proxies(self):
        built = []

        def fake_build(*handlers):
            built.extend(handlers)
            return _FakeOpener(error=URLError('x'))
        with mock.patch.object(dashboard.urllib.request, 'build_opener', fake_build), \
                mock.patch.dict(os.environ, {'http_proxy': 'http://proxy.invalid:3128'}):
            self.assertIsNone(dashboard.income_desk_occupant('127.0.0.1', 8767))
        proxies = [h for h in built if isinstance(h, request.ProxyHandler)]
        self.assertEqual(len(proxies), 1)
        self.assertEqual(proxies[0].proxies, {})

    def test_healthz_identifies_app_without_token(self):
        handler_cls = dashboard.make_handler(str(CONFIG), '/nonexistent/agent.sqlite3', 'secret-token')
        handler = handler_cls.__new__(handler_cls)
        handler.path, handler.command, handler.requestline = '/healthz', 'GET', 'GET /healthz HTTP/1.1'
        handler.request_version, handler.client_address = 'HTTP/1.1', ('127.0.0.1', 0)
        handler.headers, handler.wfile = {'Host': '127.0.0.1:8767'}, io.BytesIO()
        handler.do_GET()
        raw = handler.wfile.getvalue().decode()
        self.assertIn(' 200 ', raw.splitlines()[0])
        body = json.loads(raw.split('\r\n\r\n', 1)[1])
        self.assertEqual(body, {'status': 'ok', 'app': 'income-desk', 'version': dashboard.__version__})

    def test_stop_while_waiting_exits_cleanly(self):
        real_bind = dashboard.bind_server

        def interrupted(*_):
            raise KeyboardInterrupt  # what the SIGTERM handler raises

        def waiting_bind(host, port, handler):
            return real_bind(host, port, handler, factory=_in_use,
                             probe=lambda *_: {'app': 'income-desk', 'version': '0.4.0'},
                             sleep=interrupted, log=lambda *a, **k: None)
        previous = signal.getsignal(signal.SIGTERM)
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(dashboard, 'bind_server', waiting_bind), \
                mock.patch.dict(os.environ, {'INCOME_DASHBOARD_TOKEN': ''}), \
                mock.patch('builtins.print'):
            try:
                self.assertIsNone(dashboard.serve(str(CONFIG), str(Path(tmp) / 'agent.sqlite3')))
                handler = signal.getsignal(signal.SIGTERM)
                self.assertNotEqual(handler, previous)
                with self.assertRaises(KeyboardInterrupt):
                    handler(signal.SIGTERM, None)
            finally:
                signal.signal(signal.SIGTERM, previous)


if __name__ == '__main__':
    unittest.main()


class TestFunding(Base):
    def test_funding_scope(self):
        for title, summary in [
                ('AGNC Investment', 'Mortgage REIT funded by repo'),
                ('Realty Income (O)', 'Monthly net lease REIT dividends'),
                ('Ares Capital (ARCC)', 'BDC lending to private companies'),
                ('Enterprise Products Partners (EPD)', 'Pipeline partnership distributions'),
                ('Greencoat UK Wind (UKW)', 'Geared listed investment trust'),
                ('Utility common shares', 'Quarterly dividend')]:
            idea = dict(title=title, summary=summary)
            for stage in ('risks', 'playbook'):
                prompt = research.step_prompt(self.config, idea, stage, [], '', True)
                self.assertIn('three funding lines inside that same block', prompt)
                self.assertIn('write unknown and name', prompt)
                phrases = ('overnight share', 'remaining maturity', 'Treasury repo',
                           'currency and collateral scope', 'never interpolate',
                           'cash and securities', 'versus prior quarter') if title.startswith('AGNC') else (
                               'committed undrawn', 'expiry and covenant', 'fixed/floating')
                for phrase in phrases:
                    self.assertIn(phrase, prompt)
        for title in ('MBB mortgage ETF', 'GGOV government bond ETF', 'MMKT cash ETF',
                      'AYUHE subordinated note', 'Mortgage offset', 'Spacer parking rental',
                      'SVOL volatility ETF', 'German dividend ETF', 'Bank shares',
                      'Term deposit', 'Forex options', 'Insurer dividends'):
            self.assertFalse(research._funding_check(dict(title=title, summary='Monthly income')))

    def test_funding_windows(self):
        idea = dict(title='AGNC mortgage REIT')
        block = '## Decision-critical figures\nLiquidity/repo unknown, missing cash breakdown'
        padding = 'detail ' * 1500
        for body, visible in [(block + padding, True), (padding + block, False)]:
            notes = [dict(step='risks', body=body)]
            task, data = research.summary_prompt(idea, notes)
            play = research.step_prompt(self.config, idea, 'playbook', notes, '', True)
            for prompt in (data, play):
                self.assertEqual(block in prompt, visible)
            self.assertIn('In kill_criteria copy', task)
