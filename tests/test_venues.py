import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from income_agent.runtime import Worker
from income_agent.settings import load_settings
from income_agent.state import open_db, get_control, set_control, upsert_idea


class VenueTests(unittest.TestCase):
    def test_european_screening_scope(self):
        from income_agent.research import discovery_prompt, screening_log
        for venue in [None, *self.config['discovery']['venues']]:
            european = bool(venue and venue['name'] == 'European exchanges')
            for web in (True, False):
                prompt = discovery_prompt(self.config, '', [], web, venue=venue)
                self.assertNotIn('European listings as a gap', prompt)
                for term in ('European listings (no quota)', 'Skip ordinary Bunds',
                             'instrument hurdle', 'Monthly, Qtrly, Freq unknown',
                             'never raises a score', 'unknown yields and sourced non-yield benefits',
                             'Cite dated public evidence', 'directory-stage annual rejects'):
                    self.assertIn(term, prompt)
                for term in ('extraETF', 'justETF', 'Börse Stuttgart', 'Börse Frankfurt',
                             'BondGuide', 'exact ISIN or share class', 'Annualised coupons',
                             'at least five fresh confirmed', 'clearing both cadence and hurdle'):
                    self.assertEqual(term in prompt, european, term)
        prefix = '-A$571/yr vs cash, no sourced compensation Qtrly issuer calendar '
        row, = screening_log([dict(name='Example', market='Germany', outcome='rejected',
                                   reason=prefix + 'x'*200, url='https://example.org')])
        self.assertEqual(row['reason'], prefix + 'x'*(160-len(prefix)))

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.config = load_settings('config/agent.toml')
        self.reopen()

    def reopen(self):
        self.db = open_db(self.root / 'state.db')
        self.addCleanup(self.db.close)
        self.worker = Worker(self.db, self.config, self.root, backend=Mock())
        self.worker.headlines = lambda *args: []
        self.worker.web_enabled = lambda: True
        self.worker.ask = Mock(return_value=Mock(text='{"ideas":[]}', used_web=True))

    def test_contract_search(self):
        venue, = [v for v in self.config['discovery']['venues'] if v['name'] == 'Contract income']
        for term in ('paying customer', 'council tenders', 'two payer-side', 'access limits', 'licensing'):
            self.assertIn(term, venue['instruction'])

    def test_screening_memory(self):
        from income_agent.state import enqueue, claim
        row = dict(name='Rare Note', market='ASX', outcome='rejected',
                   reason='No\nprice', url='https://example.org/a')
        names = [v['name'] for v in self.config['discovery']['venues']]
        set_control(self.db, 'venue_cursor', names.index('Listed income notes'))
        def run(index, **extra):
            self.worker.ask.return_value.text = json.dumps(dict(ideas=[], **extra))
            enqueue(self.db, 'discover', 'search', f'discover:{index}')
            self.db.commit()
            self.worker.run_task(claim(self.db, 600, 3))
            self.assertEqual(self.worker.ask.call_count, index)
            return self.worker.ask.call_args.args[1]

        gap = '-A$2394/yr vs cash, no sourced compensation'
        demand = gap + ' Demand unknown (council tenders checked)'
        run(1, screened=[dict(row, name='SCI', reason=demand + ' ' + 'x'*200)] + [row] * 25)
        result = json.loads(self.db.execute('SELECT result FROM tasks').fetchone()[0])
        self.assertEqual(result['venue'], 'Listed income notes')
        self.assertEqual(len(result['screened']), 20)
        self.assertTrue(result['screened'][0]['reason'].startswith(gap))
        feedback = run(2)
        self.assertEqual(len(result['screened'][0]['reason']), 160)
        self.assertIn('SCI | ' + demand, feedback)
        self.assertIn('SCI | ' + gap, feedback)
        self.assertEqual(feedback.count('Rare Note | No price'), 1)
        self.db.execute("UPDATE tasks SET updated_at=1 WHERE id=1")
        self.db.execute("UPDATE tasks SET result='{}' WHERE id=2")
        self.db.commit()
        self.assertNotIn('Rare Note', run(3, screened='bad'))

    def test_screening_validation(self):
        from income_agent.research import screening_log
        row = dict(name='a'*200, market='b'*200, outcome='returned',
                   reason='c'*200, url='https://example.org')
        for value in (None, {}, 'bad', [None, {}, dict(row, url='http://example.org')]):
            self.assertEqual(screening_log(value), [])
        item, = screening_log([row])
        self.assertEqual([len(item[k]) for k in ('name', 'market', 'reason')], [100, 60, 160])

    def test_optional_calculation_preserves_rejection_and_validation(self):
        from income_agent.research import screening_log
        prefix = '-A$863/yr vs cash, no sourced compensation'
        row = dict(name='Example', market='Exchange', url='https://example.org/security',
                   outcome='rejected', reason=prefix)
        self.assertEqual(screening_log([row]), [row])
        for calc in (None, 42, [], {}, '', ' \n\t'):
            with self.subTest(calc=calc):
                self.assertEqual(screening_log([dict(row, calc=calc)]), [row])
        long = dict(row, calc='  annual\n  payment\t' + 'x'*200, reason=prefix + 'y'*200)
        item, = screening_log([long])
        self.assertEqual(item['calc'], ('annual payment ' + 'x'*200)[:160])
        self.assertEqual(item['reason'], long['reason'][:160])
        for field in row:
            with self.subTest(field=field):
                self.assertEqual(screening_log([dict(long, **{field: ' '})]), [])

    def test_discovery_selection_from_supplied_scores(self):
        self.worker.ask.return_value.text = json.dumps({'ideas': [
            dict(title='SCI', score=2),
            dict(title='Indexed note', score=3, why_now='Contractual indexation https://example.org/note. When does it reset?')
        ]})
        self.worker.discover({})
        self.assertEqual(dict(self.db.execute('SELECT title,status FROM ideas')),
                         {'SCI': 'discovered', 'Indexed note': 'researching'})

    def test_shortfall_prompt(self):
        from income_agent.research import discovery_prompt
        for web in (True, False):
            for venue in (None, self.config['discovery']['venues'][0]):
                prompt = discovery_prompt(self.config, '', [], web, venue=venue)
                self.assertNotIn('0–4 for inferior economics', prompt)
                for phrase in ('pre-tax yield hurdle', 'never raises a score', 'switch issuer type',
                               'number clearing it', 'A$200/year', 'cash rechecked this run',
                               '0–2 for a demonstrated uncompensated shortfall', 'HTTPS source and researchable question',
                               'driveway licensing', 'Unknown or incomparable income stays unknown',
                               'omit from ideas', 'annual dollar gap', 'Only outside the uncompensated shortfall cap'):
                    self.assertIn(phrase, prompt)

    def test_rotation(self):
        venues = self.config['discovery']['venues']
        set_control(self.db, 'venue_cursor', 'bad')
        self.worker.ask.return_value.text = '{}'
        with self.assertRaises(ValueError):
            self.worker.discover({})
        self.assertEqual(get_control(self.db, 'venue_cursor'), 'bad')
        self.worker.ask.return_value.text = '{"ideas":[]}'
        self.assertEqual(self.worker.discover({})['venue'], venues[0]['name'])
        self.db.close()
        self.reopen()
        self.assertEqual(self.worker.discover({})['venue'], venues[1]['name'])
        del venues[1:]
        self.assertEqual(self.worker.discover({})['venue'], venues[0]['name'])
        venues.clear()
        self.assertNotIn('venue', self.worker.discover({}))

    def test_prompt(self):
        from income_agent.research import discovery_prompt
        venue = self.config['discovery']['venues'][0]
        for web in (True, False):
            prompt = discovery_prompt(self.config, '', [], web, venue=venue)
            self.assertIn(venue['instruction'], prompt)
            self.assertIn('genuine uncertainty', prompt)
            self.assertIn('Never inflate', prompt)

    def test_invalid(self):
        path = self.root / 'invalid.toml'
        for value in ('1', '[{}]', '[{name="X", instruction=" "}]'):
            path.write_text('[runtime]\nlease_seconds = 9000\n[discovery]\nvenues = ' + value)
            with self.assertRaisesRegex(ValueError, 'venues'):
                load_settings(path)

    def test_selection(self):
        upsert_idea(self.db, {'title': 'Zero', 'score': 0})
        self.worker.select_next()
        self.assertEqual(self.db.execute('SELECT status FROM ideas').fetchone()[0], 'discovered')
        self.assertIsNone(get_control(self.db, 'exploration_bucket'))
        self.assertFalse(self.db.execute("SELECT 1 FROM events WHERE kind='exploration'").fetchone())
        upsert_idea(self.db, {'title': 'Low', 'score': 2})
        self.assertIsNone(self.worker.select_next())
        self.assertIsNone(get_control(self.db, "exploration_bucket"))
        self.assertEqual(self.db.execute("SELECT status FROM ideas WHERE score=2").fetchone()[0], "discovered")
        upsert_idea(self.db, {"title": "Eligible", "score": 3})
        self.worker.select_next()
        self.assertTrue(get_control(self.db, 'exploration_bucket'))

    def test_override(self):
        upsert_idea(self.db, {'title': 'High', 'score': 9})
        upsert_idea(self.db, {'title': 'Owner', 'score': 0}, origin='owner')
        self.worker.select_next()
        self.assertEqual(self.db.execute("SELECT title FROM ideas WHERE status='researching'").fetchone()[0], 'Owner')

    def test_invalid_exploration_floor(self):
        path = self.root / 'floor.toml'
        for value in ('true', '-1', '6', 'nan'):
            path.write_text('[runtime]\nlease_seconds=9000\n[discovery]\nmin_exploration_score=' + value)
            with self.assertRaisesRegex(ValueError, 'min_exploration_score'):
                load_settings(path)

    def test_etf_rotation_memory(self):
        from income_agent.state import enqueue, claim
        names = [v['name'] for v in self.config['discovery']['venues']]
        index = names.index('Australian income ETFs')
        set_control(self.db, 'venue_cursor', index)
        gap = '-A$12345/yr vs cash, no sourced compensation Qtrly '
        note = 'x' * 510 + ' Issuers: Example 2, cadence failures 1 ' + 'y' * 600
        def run(i, count):
            rows = [dict(name=f'Fund{i}-{j}', market='ASX ETF, currency carry',
                         reason=gap + 'x'*200, outcome='rejected', url='https://example.org/a')
                    for j in range(count)]
            self.worker.ask.return_value.text = json.dumps(
                dict(ideas=[], screened=rows, exploration_note=note))
            enqueue(self.db, 'discover', 'search', f'discover:{i}')
            self.db.commit()
            self.worker.run_task(claim(self.db, 600, 3))
            self.assertEqual(self.worker.ask.call_count, i)
            return self.worker.ask.call_args.args[1]

        prompt = run(1, 5)
        saved = self.db.execute("SELECT message FROM events WHERE message LIKE 'Exploration note:%'").fetchone()
        self.assertEqual(saved[0], ('Exploration note: ' + note)[:1000])
        for phrase in ('three independent issuers', 'Betashares', 'historical exchange yields',
                       'actual ASX distribution announcements', 'specific shortfalls',
                       'five fresh distinct confirmed monthly or quarterly ETFs'):
            self.assertIn(phrase, prompt)
        for phrase in ('cdn.cboe.com', 'absent from the existing list', 'irregular realised gains',
                       'final annual tax statements', 'Freq unknown', 'after-tax cash hurdle'):
            self.assertIn(phrase, prompt)
        self.assertEqual(int(get_control(self.db, 'venue_cursor')), index + 1)
        for i in range(2, 5):
            other = run(i, 20)
            self.assertNotIn('cdn.cboe.com', other)
            for name in ('Betashares', 'Vanguard Australia', 'VanEck', 'Global X'):
                self.assertNotIn(name, other)
            for phrase in ('at most two per issuer', 'incompatible or unverified payment',
                           'switch issuer when', 'cadence failures',
                           'government bonds, business listings, contracts and practitioner sources'):
                self.assertIn(phrase, other)
        set_control(self.db, 'venue_cursor', index)
        prompt = run(5, 0)
        self.assertEqual(prompt.count('ASX ETF, currency carry | Fund'), 40)
        for j in range(5):
            self.assertIn(f'Fund1-{j} | ' + gap + 'x'*(160-len(gap)), prompt)
        self.assertIn('Fund4-19 |', prompt)
        self.assertNotIn('Fund2-0 |', prompt)
        self.assertIn('state what changed in reason', prompt)

    def test_property_replay(self):
        asset = 'Existing residential investment property meeting DHA location and specification'
        self.worker.ask.return_value.text = json.dumps(dict(ideas=[
            dict(title='DHA lease', asset=asset, prerequisite_status='household', score=4)]))
        result = self.worker.discover({})
        self.assertEqual((result['reclassified'], result['capped']), (1, 1))
        self.assertEqual(self.db.execute('SELECT score FROM ideas').fetchone()[0], 2)
        self.assertIsNone(self.worker.select_next())
        for phrase in ('first seek a purchase route', 'annual dollar gap', 'sourced total price',
                       'only for confirmed or ordinary household', 'affordability is unknown'):
            self.assertIn(phrase, self.worker.ask.call_args.args[1])

    def test_standalone_assets(self):
        from income_agent.runtime import classify_candidates
        url = 'https://example.org/business'
        assets = ['commercial premises', 'specialist equipment fleet', 'vehicle fleet',
                  'Existing furnished spare bedroom or independently habitable residential accommodation',
                  'spare room or rental property', 'home battery']
        items = [dict(asset=a, score=6, prerequisite_status='household',
                      summary='Unlike investment property') for a in assets]
        items.extend([dict(asset='leased commercial premises', score=6, prerequisite_status=s,
                           summary='A$350,000 laundromat', acquisition_url=url, sources=[url])
                      for s in ('none', 'acquirable')])
        counts = classify_candidates(items, self.config)
        self.assertEqual(counts['reclassified'], 3)
        self.assertEqual([i['score'] for i in items], [2, 2, 2, 6, 6, 6, 6, 6])

    def test_entitlement_replay(self):
        ideas = [dict(title=name, asset=name, score=3, prerequisite_status='household')
                 for name in ('Parkhound driveway', 'AGL battery', 'Mortgage offset')]
        ideas.extend([dict(title='APRA catalogue', score=9, prerequisite_status='rare',
                           asset='copyright', why_now='x'*1200),
                      dict(title='Legacy', score=4), dict(title='Invalid', prerequisite_status=[]),
                      dict(title='Unknown demand', score=4, prerequisite_status='none')])
        self.worker.ask.return_value.text = json.dumps(dict(ideas=ideas))
        result = self.worker.discover({})
        self.assertEqual(result['reclassified'], 0)
        self.assertEqual((result['capped'], result['conditional_uncapped'], result['missing_or_invalid']),
                         (1, 3, 2))
        rows = {r['title']: r for r in self.db.execute('SELECT * FROM ideas')}
        for item in ideas[:3]:
            self.assertEqual(rows[item['title']]['score'], 3)
        self.assertEqual(rows['Legacy']['score'], 4)
        self.assertEqual(rows['Unknown demand']['score'], 4)
        self.assertEqual(rows['APRA catalogue']['score'], 2)
        self.assertTrue(rows['APRA catalogue']['why_now'].startswith('Conditional: needs existing copyright'))
        self.assertIn('accessible route to the same mechanism is a distinct idea',
                      self.worker.ask.call_args.args[1])

    def test_legacy_rights(self):
        upsert_idea(self.db, dict(title='Existing songwriting rights through APRA AMCOS', score=3))
        for _ in range(2):
            self.assertIsNone(self.worker.select_next())
        row = self.db.execute('SELECT * FROM ideas').fetchone()
        self.assertEqual(row['score'], 2)
        self.assertEqual(row['why_now'].count('Conditional:'), 1)
        self.db.execute("UPDATE ideas SET status='queued'")
        self.worker.select_next()
        self.assertEqual(self.db.execute('SELECT status FROM ideas').fetchone()[0], 'researching')

    def test_purchase_and_confirmation(self):
        from income_agent.runtime import classify_candidates
        from income_agent.research import profile_text
        self.config['profile']['owned_assets'] = ['patent']
        self.assertIn('patent', profile_text(self.config))
        url = 'https://example.org/rights'
        for floor in (0, 1, 4):
            self.config['discovery']['min_exploration_score'] = floor
            items = [dict(prerequisite_status='acquirable', acquisition_url=url, sources=[url], score=7),
                     dict(prerequisite_status='confirmed', asset='patent', score=6),
                     dict(prerequisite_status='acquirable', score=9),
                     dict(prerequisite_status='rare', score=1)]
            classify_candidates(items, self.config)
            cap = max(0, floor-1)
            self.assertEqual([i['score'] for i in items], [7, 6, cap, min(cap, 1)])
