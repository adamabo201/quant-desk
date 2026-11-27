import json
import re
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse

from lab.trading import live
from lab.analyst import documents as analyst
from tests.trading.test_live import PRINTED, history

IDEA = {'venue': 'alpaca', 'bear_case': 'Guidance was already priced in and the stock is extended after the run-up', 'risk_check': {'verdict': 'approve', 'reason': 'stop wider than 1 ATR; no event in horizon'}, 'invalidation': 'closes below the breakout level', 'id': 'nvda-1', 'symbol': 'NVDA', 'side': 'long', 'stop_pct': 5, 'target_pct': 10, 'horizon_days': 5,
        'conviction': 0.8, 'thesis': 'AI capex upgrade cycle; standout +4% on guidance', 'sources': ['https://example.com/a']}
KALSHI = {'venue': 'kalshi', 'bear_case': 'Guidance was already priced in and the stock is extended after the run-up', 'risk_check': {'verdict': 'approve', 'reason': 'stop wider than 1 ATR; no event in horizon'}, 'invalidation': 'closes below the breakout level', 'id': 'cpi', 'ticker': 'KXCPI-26SEP-T0.5', 'question': 'CPI above 0.5%?', 'probability': 0.55,
          'low': 0.45, 'high': 0.65, 'thesis': 'Gasoline up 3% in September', 'sources': []}


class Broker:
    """Snapshots at a settable price, and the bot's own orders as Alpaca's orders endpoint reports them."""

    def __init__(self, p):
        self.p, self.orders, self.held, self.t = p, [], {}, PRINTED

    def snapshots(self, symbols):  # a two-sided quote at the trade: the price check passes (#2005 holds an unquoted one)
        return {s: {'latestTrade': {'p': self.p, 't': self.t}, 'latestQuote': {'bp': self.p, 'ap': self.p}, **history(self.p)} for s in symbols}

    def get(self, path):
        if path == '/v2/positions':
            return [{'symbol': k, 'qty': str(v), 'side': 'long' if v > 0 else 'short'} for k, v in self.held.items() if v]
        assert path.startswith('/v2/orders?'), path
        q = parse_qs(urlparse(path).query)
        after, symbols = live._ts(q['after'][0]), q['symbols'][0].split(',')
        return [o for o in self.orders if o['symbol'] in symbols and live._ts(o['submitted_at']) > after]

    def order(self, symbol, side, qty, at, price=None, filled=None, status='filled', client='lab-rec'):
        filled = qty if filled is None else filled
        self.orders.append({'symbol': symbol, 'side': side, 'qty': str(qty), 'filled_qty': str(filled), 'status': status,
                            'filled_avg_price': str(self.p if price is None else price) if filled else None,
                            'client_order_id': f'{client}-{len(self.orders)}', 'submitted_at': at.isoformat(),
                            'filled_at': at.isoformat() if filled else None})
        self.held[symbol] = self.held.get(symbol, 0) + (filled if side == 'buy' else -filled)

    def trade(self, journal, at, price=None):
        """The reconciler: bring the account to the AI sleeve's target with market orders that fill."""
        want = journal['sleeves']['ai-ideas']['shares']
        for s in sorted(set(want) | set(self.held)):
            delta = want.get(s, 0) - self.held.get(s, 0)
            if delta:
                self.order(s, 'buy' if delta > 0 else 'sell', abs(delta), at + timedelta(seconds=2), price)


def analyst_clock(holder, at: datetime):
    """Patch lab.analyst.documents's clock (document stamps and analyst.load's max-age check) to ``holder.analyst_now``, starting
    at ``at``; a test moves it by setting ``holder.analyst_now``."""
    holder.analyst_now = at

    class Frozen(datetime):
        @classmethod
        def now(cls, tz=None):
            return holder.analyst_now.astimezone(tz) if tz else holder.analyst_now.replace(tzinfo=None)
    return patch.object(analyst, 'datetime', Frozen)


class Analyst(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.p = patch.object(analyst, 'STATE', Path(self.tmp.name))
        self.p.start()
        # The tests simulate 2026-09-25 onwards and stamp documents with those dates, but analyst.load judges a
        # document's age against the clock: on the real one they go stale (reviews after 12 h, ideas after 36 h)
        # and the tests fail on the next day's deploy. Freeze lab.analyst.documents's clock at the simulated start instead.
        self.clock = analyst_clock(self, datetime(2026, 9, 25, 14, 0, tzinfo=timezone.utc))
        self.clock.start()

    def tearDown(self):
        self.clock.stop()
        self.p.stop()
        self.tmp.cleanup()

    def test_1_5r_asymmetry_constraint_and_alpha_pillars(self):
        # 1.5R constraint check
        bad = {**IDEA, 'stop_pct': 5, 'target_pct': 6}  # 6 < 7.5 (1.2R)
        with self.assertRaisesRegex(ValueError, 'at least 1.5x stop_pct'):
            analyst.check_idea_asymmetry(bad)
        good = {**IDEA, 'stop_pct': 4, 'target_pct': 6}  # 6 >= 6.0 (1.5R)
        analyst.check_idea_asymmetry(good)  # does not raise

        # validate with enforce_asymmetry=True
        with self.assertRaisesRegex(ValueError, 'at least 1.5x stop_pct'):
            analyst.validate('ideas', {'items': [bad]}, enforce_asymmetry=True)
        doc = analyst.validate('ideas', {'items': [good]}, enforce_asymmetry=True)
        self.assertEqual(doc['items'][0]['target_pct'], 6.0)

        # check constants exist
        self.assertEqual(analyst.MIN_REWARD_RISK_RATIO, 1.5)
        self.assertEqual(len(analyst.ALPHA_PILLARS), 4)

        # check learning guidance
        with tempfile.TemporaryDirectory() as d:
            from lab.analyst import scorecard as analyst_scorecard
            learn = analyst.learning(Path(d), scorecard=analyst_scorecard.build([]))  # #2031: slim_ai_ideas's one build
            self.assertIn('guidance', learn)
            self.assertEqual(learn['guidance']['min_reward_risk_ratio'], 1.5)
            self.assertEqual(len(learn['guidance']['alpha_pillars']), 4)
            self.assertIn('passivity_warning', learn['guidance'])
            self.assertEqual(learn['scorecard']['all']['status'], 'insufficient')

    def test_validation_rejects_junk_and_unbounded_risk(self):
        for bad, msg in (({**IDEA, 'symbol': 'GLND'}, 'liquid universe'), ({**IDEA, 'stop_pct': 0}, 'stop_pct'),
                         ({**KALSHI, 'ticker': 'NOTKALSHI'}, 'Kalshi ticker'), ({**KALSHI, 'probability': 0.9}, 'low <= probability')):
            with self.assertRaisesRegex(ValueError, msg):
                analyst.validate('ideas', {'items': [bad]})
        doc = analyst.validate('ideas', {'items': [IDEA, KALSHI]})
        self.assertEqual([i['venue'] for i in doc['items']], ['alpaca', 'kalshi'])

    def test_kalshi_ideas_become_forecasts_for_the_scanner(self):
        analyst.save('ideas', analyst.validate('ideas', {'items': [KALSHI]}))
        f = analyst.kalshi_forecasts()[0]
        self.assertEqual((f['market'], f['probability'], f['author']), ('KXCPI-26SEP-T0.5', 0.55, 'desk analyst'))

    def test_analyst_forecasts_give_way_to_curated_ones(self):
        from lab.scanners import engine as scanners
        analyst.save('ideas', analyst.validate('ideas', {'items': [KALSHI, {**KALSHI, 'id': 'gdp', 'ticker': 'KXGDP-26Q3-T2'}]}))
        # A valid pair, as the image carries it: curated forecasts are read only from a copy that passes the build's
        # check (lab/predmarkets/forecast_feed.py, #44).
        curated = [{'id': 'cpi-curated', 'market': 'KXCPI-26SEP-T0.5', 'probability': 0.5, 'status': 'active',
                    'question': 'q', 'low': 0.4, 'high': 0.6, 'thesis': 't', 'sources': [{'url': 'https://example.org'}],
                    'author': 'routine', 'updated_at': '2026-09-25T00:00:00Z', 'review_by': '2026-10-01'}]
        report = {'at': '2026-09-25T00:00:00Z', 'trigger': 'scheduled', 'summary': 's', 'changes': [], 'notes': []}
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / 'forecasts.json'
            path.write_text(json.dumps(curated))
            (Path(d) / 'last_review.json').write_text(json.dumps(report))
            with patch.object(scanners, 'FORECASTS', path):
                ids = [f['id'] for f in scanners.load_forecasts()]
        self.assertEqual(ids, ['cpi-curated', 'analyst-KXGDP-26Q3-T2'])  # one analyst forecast per ticker

    def test_every_document_carries_its_model_and_prompt_version_or_null(self):
        """ADR 0014 rule 3 (#889): a post's own ``model`` and ``prompt_version`` are stored and served on the brief,
        ideas and reviews; a malformed value is dropped to null, never a rejection; without a ``model`` the brief keeps
        its label and ideas and reviews serve null (nothing is guessed)."""
        brief = {'headline': 'h', 'sentiment': 'Mixed', 'points': []}
        posts = {'brief': brief, 'ideas': {'items': [IDEA]}, 'reviews': {'items': []}}
        stamped = {'model': 'claude-sonnet-5-5', 'prompt_version': 'abc1234'}
        for kind, body in posts.items():
            doc = analyst.validate(kind, {**body, **stamped})
            self.assertEqual((doc['model'], doc['prompt_version']), ('claude-sonnet-5-5', 'abc1234'), kind)
            bare = analyst.validate(kind, body)
            self.assertEqual((bare['model'], bare['prompt_version']),
                             (analyst.BRIEF_MODEL_LABEL if kind == 'brief' else None, None), kind)
            for bad in ('abc123', 'g' * 8, 'ABC1234', '0' * 13, 12345678, ['abc1234'], ''):
                doc = analyst.validate(kind, {**body, 'model': 'claude-opus-5-5', 'prompt_version': bad})
                self.assertEqual((doc['model'], doc['prompt_version']), ('claude-opus-5-5', None), (kind, bad))
            doc = analyst.validate(kind, {**body, 'model': {'id': 'x'}, 'prompt_version': ' 0123456789ab '})
            self.assertEqual((doc['model'], doc['prompt_version']),
                             (analyst.BRIEF_MODEL_LABEL if kind == 'brief' else None, '0123456789ab'), kind)
            self.assertEqual(len(analyst.validate(kind, {**body, 'model': 'm' * 200})['model']), analyst.MODEL_MAX)
        # The fields ride along a receipted post (the receipt branch re-validates the rest of the body).
        doc = analyst.validate('brief', {**brief, **stamped, 'receipt': RECEIPT})
        self.assertEqual((doc['model'], doc['prompt_version'], doc['receipt']['lesson']), ('claude-sonnet-5-5', 'abc1234', RECEIPT['lesson']))

    def test_brief_optional_fields_default_and_types_are_checked(self):
        doc = analyst.validate('brief', {'headline': 'Oil falls on truce', 'sentiment': 'Mixed',
                                         'points': [{'title': 'Oil', 'detail': 'WTI -4% [1]', 'refs': [1, 'x']}]})
        self.assertEqual((doc['standouts'], doc['our_book'], doc['watch'], doc['sources'], doc['summary']), ([], '', [], [], ''))
        with self.assertRaisesRegex(ValueError, 'keep it under 450'):  # terse by contract: rejected, not cut mid-sentence
            analyst.validate('brief', {'headline': 'h', 'sentiment': 'Mixed', 'points': [], 'summary': 'x' * 5000})
        with self.assertRaisesRegex(ValueError, 'keep it under 140'):
            analyst.validate('brief', {'headline': 'x' * 200, 'sentiment': 'Mixed', 'points': []})
        with self.assertRaisesRegex(ValueError, 'at most 5 points'):
            analyst.validate('brief', {'headline': 'h', 'sentiment': 'Mixed', 'points': [{'title': 't', 'detail': 'd'}] * 6})
        with self.assertRaisesRegex(ValueError, 'text fields must be strings'):
            analyst.validate('brief', {'headline': 'h', 'sentiment': 'Mixed', 'points': [], 'summary': ['a']})
        self.assertEqual((doc['points'][0]['refs'], doc['source']), ([1], 'analyst'))
        self.assertEqual(analyst.validate('brief', {'headline': 'h', 'sentiment': 'Ecstatic', 'points': []})['sentiment'], 'Unknown')
        for bad, msg in (({'headline': 'h', 'sentiment': 'Mixed'}, 'missing'),
                         ({'headline': 'h', 'sentiment': 'Mixed', 'points': [], 'our_book': {'x': 1}}, 'text fields must be strings'),
                         ({'headline': 'h', 'sentiment': 'Mixed', 'points': 'text'}, 'points must be a list'),
                         ({'headline': 'h', 'sentiment': 'Mixed', 'points': [], 'watch': {'what': 1}}, 'watch must be a list')):
            with self.assertRaisesRegex(ValueError, msg):
                analyst.validate('brief', bad)

    def test_ai_idea_is_booked_from_fills_and_charged_stressed_costs(self):
        analyst.save('ideas', analyst.validate('ideas', {'items': [IDEA]}))
        journal, now, api = {'sleeves': {}}, datetime(2026, 9, 25, 14, 0, tzinfo=timezone.utc), Broker(200.0)
        first = live.refresh_ai_sleeve(api, journal, 100_000, now)
        want = int(100_000 * live.AI_ALLOCATION * live.AI_MAX_IDEA_SHARE // 200)
        self.assertEqual((first['open'], first['pending']), (0, 1))  # booked, not held yet...
        self.assertEqual(journal['sleeves']['ai-ideas']['shares'], {'NVDA': want})  # ...but targeted, so the order goes out
        self.assertNotIn('entry_price', journal['ai_ideas']['ideas']['nvda-1'])
        api.order('NVDA', 'buy', want, now + timedelta(seconds=5), price=201.0, filled=4, status='partially_filled')
        working = live.refresh_ai_sleeve(api, journal, 100_000, now + timedelta(minutes=5))
        self.assertEqual((working['pending'], journal['ai_ideas']['ideas']['nvda-1']['filled_so_far']), (1, 4))
        api.orders[-1]['status'] = 'canceled'  # the stale order is cancelled; the reconciler sends the rest
        api.order('NVDA', 'buy', want - 4, now + timedelta(minutes=6), price=202.0)
        api.order('NVDA', 'buy', 50, now + timedelta(minutes=7), price=150.0, client='probe')  # not the bot's order: ignored
        out = live.refresh_ai_sleeve(api, journal, 100_000, now + timedelta(minutes=10))
        idea = journal['ai_ideas']['ideas']['nvda-1']
        self.assertEqual((out['confirmed'], idea['status'], idea['shares']), (['nvda-1'], 'open', want))
        entry = round((4 * 201.0 + (want - 4) * 202.0) / want, 4)
        self.assertAlmostEqual(idea['entry_price'], entry)  # the fills' VWAP, not the 200 snapshot
        api.p = 190.0  # -5.8% from the entry fill: stopped
        stop = live.refresh_ai_sleeve(api, journal, 100_000, now + timedelta(minutes=15))
        self.assertEqual((stop['exiting'], stop['closed'], journal['sleeves']['ai-ideas']['shares']), (['NVDA'], [], {}))
        api.order('NVDA', 'sell', want, now + timedelta(minutes=16), price=189.0)
        done = live.refresh_ai_sleeve(api, journal, 100_000, now + timedelta(minutes=20))
        c = journal['ai_ideas']['closed'][-1]
        self.assertEqual((done['closed'][0][:2], c['exit_price'], c['exit_basis']), (('NVDA', 'stop'), 189.0, 'fills'))
        gross = (189.0 - entry) * want
        costs = (entry + 189.0) * want * live.AI_COST_BPS['stock'] / 1e4  # NVDA is a single stock: 10 bp/side
        self.assertAlmostEqual(c['gross_pnl'], round(gross, 2))
        self.assertAlmostEqual(c['pnl'], round(gross - costs, 2))
        self.assertEqual((done['realized'], done['gross_realized'], done['trades']), (c['pnl'], c['gross_pnl'], 1))
        again = live.refresh_ai_sleeve(api, journal, 100_000, now + timedelta(minutes=25))
        self.assertEqual(again['opened'], [])  # a closed idea is not re-entered from the same post

    def test_an_unfilled_exit_stays_open_while_the_account_still_holds_the_shares(self):
        analyst.save('ideas', analyst.validate('ideas', {'items': [IDEA]}))
        journal, now, api = {'sleeves': {}}, datetime(2026, 9, 25, 14, 0, tzinfo=timezone.utc), Broker(200.0)
        live.refresh_ai_sleeve(api, journal, 100_000, now)
        api.trade(journal, now)
        live.refresh_ai_sleeve(api, journal, 100_000, now + timedelta(minutes=5))
        api.p = 180.0  # stopped
        live.refresh_ai_sleeve(api, journal, 100_000, now + timedelta(minutes=10))
        api.order('NVDA', 'sell', 5, now + timedelta(minutes=11), filled=0, status='rejected')  # the exit order fails
        next_day = live.refresh_ai_sleeve(api, journal, 100_000, now + timedelta(days=1))
        self.assertEqual(next_day['closed'], [])  # not booked: the shares are still in the account
        self.assertIn('still held', journal['ai_ideas']['ideas']['nvda-1']['exit_waiting'])
        api.held['NVDA'] = 0  # sold later (e.g. by hand or a later reconcile outside the bot's tagged orders)
        self.assertEqual(next_day['exits_waiting']['NVDA']['days'], 0.0)
        done = live.refresh_ai_sleeve(api, journal, 100_000, now + timedelta(days=1, minutes=5))
        self.assertEqual(done['closed'][0][:2], ('NVDA', 'stop'))
        self.assertEqual(journal['ai_ideas']['closed'][-1]['status'], 'exit unpriced')  # sold outside the bot's orders
        self.assertEqual((done['trades'], done['alpha']['n']), (0, 0))  # so it stays out of the record

    def _open_idea_then_review(self, reviews):
        """Open the NVDA idea from fills, post ``reviews`` two hours later and run the sleeve once more."""
        (analyst.STATE / 'reviews.json').unlink(missing_ok=True)  # each subtest starts without reviews
        analyst.save('ideas', analyst.validate('ideas', {'items': [IDEA]}))
        journal, now, api = {'sleeves': {}}, datetime(2026, 9, 25, 14, 0, tzinfo=timezone.utc), Broker(200.0)
        live.refresh_ai_sleeve(api, journal, 100_000, now)
        api.trade(journal, now)
        live.refresh_ai_sleeve(api, journal, 100_000, now + timedelta(minutes=5))
        self.assertEqual(journal['ai_ideas']['ideas']['nvda-1']['status'], 'open')
        with patch.object(analyst, '_now', return_value=(now + timedelta(hours=2)).isoformat()):
            analyst.save('reviews', analyst.validate('reviews', {'items': reviews}))
        out = live.refresh_ai_sleeve(api, journal, 100_000, now + timedelta(hours=2, minutes=5))
        return out, journal

    def test_the_analysts_later_exit_review_closes_its_own_idea(self):
        out, journal = self._open_idea_then_review([{'venue': 'alpaca', 'symbol': 'NVDA', 'verdict': 'exit', 'sleeve': 'ai-ideas',
                                                     'idea_id': 'nvda-1', 'why': 'guidance cut; thesis broken'}])
        idea = journal['ai_ideas']['ideas']['nvda-1']
        self.assertEqual((out['exits_now'], idea['status'], idea['exit_reason']), (['NVDA'], 'exiting', 'analyst exit'))
        self.assertEqual(idea['exit_why'], 'guidance cut; thesis broken')
        self.assertEqual(journal['sleeves']['ai-ideas']['shares'], {})  # off the target, so the reconciler sells it

    def test_an_exit_review_of_a_strategy_position_in_the_same_symbol_does_not_close_the_ai_idea(self):
        # A trend sleeve also holds NVDA; the analyst says exit to THAT position (sleeve named, or no sleeve at
        # all as in posts from before the field existed), or to another AI idea, or on another venue.
        for review in ({'sleeve': 'etf-sma-trend'}, {}, {'sleeve': 'ai-ideas', 'idea_id': 'other-idea'},
                       {'idea_id': 'other-idea'}, {'venue': 'kalshi', 'sleeve': 'ai-ideas', 'idea_id': 'nvda-1'},
                       {'sleeve': 'etf-sma-trend', 'idea_id': 'nvda-1'}):
            with self.subTest(review=review):
                out, journal = self._open_idea_then_review([{'venue': 'alpaca', 'symbol': 'NVDA', 'verdict': 'exit',
                                                             'why': 'trend broke', **review}])
                idea = journal['ai_ideas']['ideas']['nvda-1']
                self.assertEqual((out['exits_now'], idea['status']), ([], 'open'))
                self.assertEqual(journal['sleeves']['ai-ideas']['shares'], {'NVDA': idea['shares']})  # still targeted

    def test_an_ai_ideas_exit_review_closes_the_idea_by_sleeve_or_by_id(self):
        for review in ({'sleeve': 'ai-ideas'}, {'idea_id': 'nvda-1'}, {'sleeve': 'ai-ideas', 'idea_id': 'nvda-1', 'symbol': 'nvda'}):
            with self.subTest(review=review):
                out, journal = self._open_idea_then_review([{'venue': 'alpaca', 'symbol': 'NVDA', 'verdict': 'exit', 'why': 'broken', **review}])
                self.assertEqual((out['exits_now'], journal['ai_ideas']['ideas']['nvda-1']['exit_reason']), (['NVDA'], 'analyst exit'))

    def test_an_exit_review_posted_before_the_entry_fill_does_not_close_the_idea(self):
        review = [{'venue': 'alpaca', 'symbol': 'NVDA', 'verdict': 'exit', 'sleeve': 'ai-ideas', 'idea_id': 'nvda-1', 'why': 'x'}]
        analyst.save('ideas', analyst.validate('ideas', {'items': [IDEA]}))
        journal, now, api = {'sleeves': {}}, datetime(2026, 9, 25, 14, 0, tzinfo=timezone.utc), Broker(200.0)
        live.refresh_ai_sleeve(api, journal, 100_000, now)  # booked pending
        with patch.object(analyst, '_now', return_value=(now + timedelta(seconds=1)).isoformat()):
            analyst.save('reviews', analyst.validate('reviews', {'items': review}))  # aimed at the idea, before its fill
        api.trade(journal, now)  # the entry fills at now + 2 s
        for minutes in (5, 10):  # the run that confirms the entry, and the next one
            out = live.refresh_ai_sleeve(api, journal, 100_000, now + timedelta(minutes=minutes))
            idea = journal['ai_ideas']['ideas']['nvda-1']
            self.assertEqual((out['exits_now'], idea['status']), ([], 'open'))
        self.assertLess(analyst.load('reviews')['at'], idea['entered_at'])
        with patch.object(analyst, '_now', return_value=(now + timedelta(hours=1)).isoformat()):
            analyst.save('reviews', analyst.validate('reviews', {'items': review}))  # the same call after the entry
        out = live.refresh_ai_sleeve(api, journal, 100_000, now + timedelta(hours=1, minutes=5))
        self.assertEqual((out['exits_now'], journal['ai_ideas']['ideas']['nvda-1']['exit_reason']), (['NVDA'], 'analyst exit'))

    def test_a_stale_exit_review_does_not_close_the_idea(self):
        self.analyst_now = datetime(2026, 9, 25, 16, 1, tzinfo=timezone.utc) + timedelta(hours=12)  # the 16:00 review is 12 h 1 min old
        out, journal = self._open_idea_then_review([{'venue': 'alpaca', 'symbol': 'NVDA', 'verdict': 'exit', 'sleeve': 'ai-ideas',
                                                     'idea_id': 'nvda-1', 'why': 'x'}])
        self.assertEqual((out['exits_now'], journal['ai_ideas']['ideas']['nvda-1']['status']), ([], 'open'))

    def test_a_migrated_legacy_idea_closes_on_its_id(self):
        # Open ideas were keyed "<post date>:<id>" before ids alone; refresh_ai_sleeve re-keys them by id, and the
        # analyst names the idea by the ``id`` it sees in ai_ideas.open.
        analyst.save('ideas', analyst.validate('ideas', {'items': [IDEA]}))
        journal, now, api = {'sleeves': {}}, datetime(2026, 9, 25, 14, 0, tzinfo=timezone.utc), Broker(200.0)
        live.refresh_ai_sleeve(api, journal, 100_000, now)
        api.trade(journal, now)
        live.refresh_ai_sleeve(api, journal, 100_000, now + timedelta(minutes=5))
        ideas = journal['ai_ideas']['ideas']
        ideas['2026-09-24:nvda-1'] = {**ideas.pop('nvda-1'), 'key': '2026-09-24:nvda-1'}  # the record as an older run stored it
        with patch.object(analyst, '_now', return_value=(now + timedelta(hours=2)).isoformat()):
            analyst.save('reviews', analyst.validate('reviews', {'items': [
                {'venue': 'alpaca', 'symbol': 'NVDA', 'verdict': 'exit', 'sleeve': 'ai-ideas', 'idea_id': 'nvda-1', 'why': 'broken'}]}))
        out = live.refresh_ai_sleeve(api, journal, 100_000, now + timedelta(hours=2, minutes=5))
        self.assertEqual(list(ideas), ['nvda-1'])  # re-keyed, not duplicated
        self.assertEqual((out['exits_now'], ideas['nvda-1']['status'], ideas['nvda-1'].get('exit_reason')), (['NVDA'], 'exiting', 'analyst exit'))

    def test_ai_exit_call_finds_the_review_aimed_at_the_idea_among_others(self):
        idea = {'id': 'btc-1', 'symbol': 'BTC/USD'}
        strategy = {'venue': 'alpaca', 'symbol': 'BTC/USD', 'verdict': 'exit', 'why': 'trend sleeve: trend broke'}
        keep = {'venue': 'alpaca', 'symbol': 'BTC/USD', 'verdict': 'keep', 'sleeve': 'ai-ideas', 'idea_id': 'btc-1', 'why': 'fine'}
        other = {'venue': 'alpaca', 'symbol': 'BTC/USD', 'verdict': 'exit', 'sleeve': 'ai-ideas', 'idea_id': 'btc-2', 'why': 'other idea'}
        mine = {'venue': 'alpaca', 'symbol': 'btcusd', 'verdict': 'exit', 'sleeve': 'ai-ideas', 'idea_id': 'btc-1', 'why': 'broken'}
        at = '2026-09-25T16:00:00+00:00'
        self.assertIs(live.ai_exit_call({'at': at, 'items': [strategy, keep, other, mine]}, 'btc-1', idea), mine)
        self.assertIsNone(live.ai_exit_call({'at': at, 'items': [strategy, keep, other]}, 'btc-1', idea))
        self.assertIsNone(live.ai_exit_call({'items': [mine]}, 'btc-1', idea))  # an undated document is never acted on
        self.assertIsNone(live.ai_exit_call({}, 'btc-1', idea))  # no reviews at all

    def test_review_venue_is_case_insensitive(self):
        doc = analyst.validate('reviews', {'items': [{'venue': ' Alpaca ', 'symbol': 'NVDA', 'verdict': 'exit', 'why': 'x'}]})
        self.assertEqual(doc['items'][0]['venue'], 'alpaca')
        out, journal = self._open_idea_then_review([{'venue': 'ALPACA', 'symbol': 'NVDA', 'verdict': 'exit', 'sleeve': 'AI-Ideas',
                                                     'idea_id': 'nvda-1', 'why': 'thesis broken'}])
        self.assertEqual((out['exits_now'], journal['ai_ideas']['ideas']['nvda-1']['exit_reason']), (['NVDA'], 'analyst exit'))
        # A stored document from before validation lowercased the venue is matched the same way.
        idea = {'symbol': 'NVDA', 'id': 'nvda-1'}
        for venue, sleeve, closes in (('Alpaca', 'AI-Ideas', True), ('Kalshi', 'ai-ideas', False), ('Alpaca', 'ETF-SMA-Trend', False)):
            raw = {'at': 'x', 'items': [{'venue': venue, 'symbol': 'NVDA', 'verdict': 'exit', 'sleeve': sleeve, 'why': 'x'}]}
            self.assertEqual(live.ai_exit_call(raw, 'nvda-1', idea) is not None, closes, (venue, sleeve))

    def test_reviews_carry_optional_sleeve_and_idea_id(self):
        doc = analyst.validate('reviews', {'items': [
            {'venue': 'alpaca', 'symbol': 'NVDA', 'verdict': 'exit', 'why': 'x', 'sleeve': ' AI-Ideas ', 'idea_id': 'nvda-1'},
            {'venue': 'alpaca', 'symbol': 'SPY', 'verdict': 'keep', 'why': 'y'}]})
        self.assertEqual((doc['items'][0]['sleeve'], doc['items'][0]['idea_id']), ('ai-ideas', 'nvda-1'))
        self.assertNotIn('sleeve', doc['items'][1])
        self.assertNotIn('idea_id', doc['items'][1])
        for bad in ({'sleeve': 3}, {'idea_id': ''}, {'idea_id': ['nvda-1']}):
            with self.assertRaisesRegex(ValueError, 'must be a non-empty string'):
                analyst.validate('reviews', {'items': [{'venue': 'alpaca', 'symbol': 'NVDA', 'verdict': 'exit', 'why': 'x', **bad}]})

    BOOK = {'ideas': {'nvda-1': {'id': 'nvda-1', 'key': 'nvda-1', 'symbol': 'NVDA', 'status': 'open'},
                      'btc-1': {'id': 'btc-1', 'key': 'btc-1', 'symbol': 'BTC/USD', 'status': 'exiting'},
                      'amd-1': {'id': 'amd-1', 'key': 'amd-1', 'symbol': 'AMD', 'status': 'pending'}},
            'closed': [{'id': 'aapl-1', 'symbol': 'AAPL', 'status': 'closed'}]}

    def test_an_exit_review_that_would_close_nothing_is_rejected_against_the_ai_book(self):
        # Issue #33: an exit review for a symbol an AI idea holds must name its book, and an AI-ideas exit review must name
        # an AI idea in that symbol; otherwise the analyst's exit silently does nothing. Only the bad item is rejected.
        exit_ = lambda **kw: {'venue': 'alpaca', 'verdict': 'exit', 'why': 'thesis broken', **kw}
        good = exit_(symbol='NVDA', sleeve='ai-ideas', idea_id='nvda-1')
        for review, msg in ((exit_(symbol='NVDA', sleeve='ai-ideas'), "^sleeve 'ai-ideas' without idea_id: the playbook requires idea_id "
                                                                      r"\(the bot would otherwise close every AI idea in NVDA\).*open: nvda-1"),
                            (exit_(symbol='btcusd', sleeve='AI-Ideas'), r'open: btc-1\)$'),  # exiting ideas listed, symbols normalised
                            (exit_(symbol='NVDA', sleeve='ai-ideas', idea_id='nvda-2'), 'idea_id nvda-2 is not an AI idea in NVDA'),
                            (exit_(symbol='NVDA', idea_id='aapl-1'), 'idea_id aapl-1 is not an AI idea in NVDA'),
                            (exit_(symbol='MSFT', sleeve='ai-ideas', idea_id='msft-1'), 'open: none'),
                            (exit_(symbol='AMD', sleeve='ai-ideas', idea_id='amd-1'), '^idea amd-1 not entered yet; re-post after entry$')):
            with self.subTest(review=review):
                doc = analyst.validate('reviews', {'items': [exit_(symbol='SPY'), review, good]}, ai_book=self.BOOK)
                self.assertEqual([(r['index'], r['symbol']) for r in doc['rejected']], [(1, review['symbol'])])
                self.assertRegex(doc['rejected'][0]['reason'], msg)
                self.assertEqual(doc['items'], [analyst.validate('reviews', {'items': [x]})['items'][0] for x in (exit_(symbol='SPY'), good)])
        fine = [good, exit_(symbol='NVDA', sleeve='etf-sma-trend'),
                exit_(symbol='NVDA', idea_id='nvda-1'), exit_(symbol='AAPL', sleeve='ai-ideas', idea_id='aapl-1'),  # closed just before: late
                exit_(symbol='BTC/USD', sleeve='ai-ideas', idea_id='btc-1'),  # already exiting: harmless
                exit_(symbol='SPY'), exit_(symbol='NVDA', venue='kalshi'), {**exit_(symbol='NVDA'), 'verdict': 'watch'},
                # Orchestrator decision on QA's item 1: an exit naming neither sleeve nor idea_id is a strategy review, never
                # rejected here and never applied to an AI idea, even when an AI idea holds the symbol.
                exit_(symbol='NVDA'), exit_(symbol='btcusd'), exit_(symbol='AMD')]
        doc = analyst.validate('reviews', {'items': fine}, ai_book=self.BOOK)
        self.assertEqual((len(doc['items']), doc['rejected']), (11, []))
        for odd in ({'ideas': [{'id': 'nvda-1', 'symbol': 'NVDA'}], 'closed': []}, {'ideas': {}, 'closed': 'x'}, {'ideas': None}):
            with self.subTest(book=odd):  # a book of an unexpected shape skips the check instead of refusing the post
                self.assertEqual(analyst.validate('reviews', {'items': [exit_(symbol='NVDA', sleeve='ai-ideas')]}, ai_book=odd)['rejected'], [])
        unchecked = analyst.validate('reviews', {'items': [exit_(symbol='NVDA')]})  # no book: not checked
        self.assertEqual((len(unchecked['items']), unchecked['rejected']), (1, []))

    def test_qa_the_playbooks_whole_set_repost_closes_the_fixed_exit_once(self):
        # QA #77: the playbook re-posts the WHOLE set with the rejected item fixed (a post replaces the previous one).
        # The fixed exit closes the idea, and re-posting the same set later neither exits twice nor loses the idea.
        keep = {'venue': 'alpaca', 'symbol': 'SPY', 'verdict': 'keep', 'why': 'strategy position'}
        bad = {'venue': 'alpaca', 'symbol': 'NVDA', 'verdict': 'exit', 'sleeve': 'ai-ideas', 'why': 'thesis broken'}
        out, journal = self._open_idea_then_review([keep, bad])  # validated without a book: the bad item still closes
        self.assertEqual(out['exits_now'], ['NVDA'])  # (the inbox is what rejects it; the bot honours sleeve alone)
        (analyst.STATE / 'reviews.json').unlink(missing_ok=True)
        journal, now, api = {'sleeves': {}}, datetime(2026, 9, 25, 14, 0, tzinfo=timezone.utc), Broker(200.0)
        analyst.save('ideas', analyst.validate('ideas', {'items': [IDEA]}))
        live.refresh_ai_sleeve(api, journal, 100_000, now)
        api.trade(journal, now)
        live.refresh_ai_sleeve(api, journal, 100_000, now + timedelta(minutes=5))
        book = journal['ai_ideas']
        with patch.object(analyst, '_now', return_value=(now + timedelta(hours=2)).isoformat()):
            first = analyst.tally_rejected(analyst.validate('reviews', {'items': [keep, bad]}, ai_book=book))
        self.assertEqual(([r['index'] for r in first['rejected']], len(first['items'])), ([1], 1))
        analyst.save('reviews', first)
        run = live.refresh_ai_sleeve(api, journal, 100_000, now + timedelta(hours=2, minutes=5))
        self.assertEqual((run['exits_now'], book['ideas']['nvda-1']['status']), ([], 'open'))  # nothing closed yet
        fixed = [keep, {**bad, 'idea_id': 'nvda-1'}]
        for minutes, want in ((130, ['NVDA']), (140, [])):  # the fixed whole set, then the same set again
            with patch.object(analyst, '_now', return_value=(now + timedelta(minutes=minutes)).isoformat()):
                doc = analyst.tally_rejected(analyst.validate('reviews', {'items': fixed}, ai_book=book))
            analyst.save('reviews', doc)
            self.assertEqual((doc['rejected'], doc['rejected_total'], len(doc['items'])), ([], 1, 2))
            run = live.refresh_ai_sleeve(api, journal, 100_000, now + timedelta(minutes=minutes + 5))
            self.assertEqual(run['exits_now'], want)
        self.assertEqual((book['ideas']['nvda-1']['status'], book['ideas']['nvda-1']['exit_reason']), ('exiting', 'analyst exit'))

    def test_rejected_exit_reviews_are_totalled_across_posts(self):
        exit_ = lambda **kw: {'venue': 'alpaca', 'verdict': 'exit', 'why': 'thesis broken', **kw}
        totals = []
        for items in ([exit_(symbol='NVDA', idea_id='nvda-9'), exit_(symbol='NVDA', sleeve='ai-ideas')], [exit_(symbol='NVDA')],
                      [exit_(symbol='AMD', sleeve='ai-ideas', idea_id='amd-1')]):
            doc = analyst.tally_rejected(analyst.validate('reviews', {'items': items}, ai_book=self.BOOK))
            analyst.save('reviews', doc)
            totals.append(doc['rejected_total'])
        self.assertEqual(totals, [2, 2, 3])
        self.assertIn('1 exit review rejected', analyst.describe('reviews', doc))

    def test_a_failing_ignored_exit_count_never_costs_the_run_its_stops_or_targets(self):
        # Risk review of #77: the count is reporting; if it raises, the same run's stops and targets still fire.
        for price, reason in ((180.0, 'stop'), (230.0, 'target')):
            with self.subTest(reason=reason), patch.object(live, 'ignored_exit_reviews', side_effect=RuntimeError('boom')), \
                    self.assertLogs('lab.trading.live', 'ERROR'):
                (analyst.STATE / 'reviews.json').unlink(missing_ok=True)
                analyst.save('ideas', analyst.validate('ideas', {'items': [IDEA]}))
                journal, now, api = {'sleeves': {}}, datetime(2026, 9, 25, 14, 0, tzinfo=timezone.utc), Broker(200.0)
                live.refresh_ai_sleeve(api, journal, 100_000, now)
                api.trade(journal, now)
                live.refresh_ai_sleeve(api, journal, 100_000, now + timedelta(minutes=5))
                with patch.object(analyst, '_now', return_value=(now + timedelta(hours=2)).isoformat()):
                    analyst.save('reviews', analyst.validate('reviews', {'items': [
                        {'venue': 'alpaca', 'symbol': 'NVDA', 'verdict': 'exit', 'why': 'no book named'}]}))
                api.p = price
                out = live.refresh_ai_sleeve(api, journal, 100_000, now + timedelta(hours=2, minutes=5))
                idea = journal['ai_ideas']['ideas']['nvda-1']
                self.assertEqual((out['exits_now'], idea['status'], idea['exit_reason']), (['NVDA'], 'exiting', reason))
                self.assertEqual((out['exit_reviews_ignored'], out['exit_reviews_ignored_error']), (None, 'RuntimeError: boom'))

    def test_a_review_is_counted_as_ignored_even_when_a_stop_fires_in_the_same_run(self):
        # The count runs after the exit pass, against the ideas open before it.
        (analyst.STATE / 'reviews.json').unlink(missing_ok=True)
        analyst.save('ideas', analyst.validate('ideas', {'items': [IDEA]}))
        journal, now, api = {'sleeves': {}}, datetime(2026, 9, 25, 14, 0, tzinfo=timezone.utc), Broker(200.0)
        live.refresh_ai_sleeve(api, journal, 100_000, now)
        api.trade(journal, now)
        live.refresh_ai_sleeve(api, journal, 100_000, now + timedelta(minutes=5))
        with patch.object(analyst, '_now', return_value=(now + timedelta(hours=2)).isoformat()):
            analyst.save('reviews', analyst.validate('reviews', {'items': [
                {'venue': 'alpaca', 'symbol': 'NVDA', 'verdict': 'exit', 'why': 'no book named'}]}))
        api.p = 180.0
        out = live.refresh_ai_sleeve(api, journal, 100_000, now + timedelta(hours=2, minutes=5))
        self.assertEqual((out['exits_now'], out['exit_reviews_ignored']), (['NVDA'], 1))
        self.assertNotIn('exit_reviews_ignored_error', out)

    def test_ignored_exit_reviews_are_counted_once_per_post(self):
        # Issue #33: exit reviews that closed nothing although the AI idea was open are counted for the terminal.
        out, journal = self._open_idea_then_review([
            {'venue': 'alpaca', 'symbol': 'NVDA', 'verdict': 'exit', 'why': 'no book named'},
            {'venue': 'alpaca', 'symbol': 'NVDA', 'verdict': 'exit', 'idea_id': 'other-idea', 'why': 'wrong idea'},
            {'venue': 'alpaca', 'symbol': 'NVDA', 'verdict': 'exit', 'sleeve': 'etf-sma-trend', 'why': 'a strategy position'},
            {'venue': 'alpaca', 'symbol': 'SPY', 'verdict': 'exit', 'why': 'no AI idea holds SPY'},
            {'venue': 'alpaca', 'symbol': 'NVDA', 'verdict': 'keep', 'why': 'not an exit'}])
        self.assertEqual((out['exits_now'], out['exit_reviews_ignored']), ([], 2))
        tally = journal['ai_ideas']['exit_reviews_ignored']
        self.assertEqual([(r['symbol'], r['why'], r['open_ids']) for r in tally['recent']],
                         [('NVDA', 'no sleeve/idea_id', ['nvda-1']), ('NVDA', 'idea_id other-idea is not the open idea', ['nvda-1'])])
        api = Broker(200.0)
        api.held = {'NVDA': journal['ai_ideas']['ideas']['nvda-1']['shares']}
        again = live.refresh_ai_sleeve(api, journal, 100_000, datetime(2026, 9, 25, 16, 10, tzinfo=timezone.utc))
        self.assertEqual(again['exit_reviews_ignored'], 2)  # the same post is not counted twice
        self.assertEqual(live.ai_book_view(journal['ai_ideas'], {})['exit_reviews_ignored']['n'], 2)
        closed, journal = self._open_idea_then_review([{'venue': 'alpaca', 'symbol': 'NVDA', 'verdict': 'exit', 'sleeve': 'ai-ideas',
                                                        'idea_id': 'nvda-1', 'why': 'thesis broken'}])
        self.assertEqual((closed['exits_now'], closed['exit_reviews_ignored']), (['NVDA'], 0))  # a well-aimed exit is not ignored

    def test_unfilled_idea_is_dropped_after_its_day_and_never_counts(self):
        analyst.save('ideas', analyst.validate('ideas', {'items': [IDEA]}))
        journal, now, api = {'sleeves': {}}, datetime(2026, 9, 25, 14, 0, tzinfo=timezone.utc), Broker(200.0)
        live.refresh_ai_sleeve(api, journal, 100_000, now)
        api.order('NVDA', 'buy', 10, now + timedelta(seconds=5), filled=0, status='rejected')  # an order error
        same_day = live.refresh_ai_sleeve(api, journal, 100_000, now + timedelta(hours=2))
        self.assertEqual((same_day['pending'], same_day['not_filled']), (1, []))  # the reconciler may still retry today
        next_day = live.refresh_ai_sleeve(api, journal, 100_000, now + timedelta(days=1))
        self.assertEqual((next_day['not_filled'], next_day['pending'], next_day['open']), (['nvda-1'], 0, 0))
        self.assertEqual(journal['ai_ideas']['closed'][-1]['status'], 'not filled')
        self.assertEqual((next_day['realized'], next_day['trades'], next_day['opened']), (0, 0, []))  # not re-entered from the same post
        self.assertEqual(journal['sleeves']['ai-ideas']['shares'], {})

    def test_netted_orders_attribute_fills_pro_rata(self):
        t0 = '2026-09-25T14:00:00+00:00'
        waiting = {'a': {'symbol': 'SPY', 'side': 'long', 'status': 'pending', 'booked_at': t0, 'shares': 30},
                   'b': {'symbol': 'SPY', 'side': 'long', 'status': 'pending', 'booked_at': t0, 'shares': 10}}
        order = {'symbol': 'SPY', 'side': 'buy', 'qty': '20', 'filled_qty': '20', 'filled_avg_price': '500', 'status': 'filled',
                 'submitted_at': '2026-09-25T14:00:03.123456789Z', 'client_order_id': 'lab-rec-1'}
        got = live.allocate_fills(waiting, [order])  # another sleeve sold 20 as the ideas bought 40: the account bought 20
        self.assertEqual((got['a']['filled'], got['b']['filled'], got['a']['value']), (15.0, 5.0, 7500.0))
        got = live.allocate_fills(waiting, [{**order, 'qty': '100', 'filled_qty': '100'}])  # other sleeves bought too
        self.assertEqual((got['a']['filled'], got['b']['filled']), (30.0, 10.0))  # each idea gets exactly its need
        got = live.allocate_fills(waiting, [{**order, 'filled_qty': '10', 'status': 'partially_filled'}])
        self.assertEqual((got['a']['filled'], got['a']['working']), (7.5, True))
        for other in ({'side': 'sell'}, {'submitted_at': '2026-09-25T13:59:00Z'}, {'symbol': 'QQQ'}):
            self.assertEqual(live.allocate_fills(waiting, [{**order, **other}])['a']['filled'], 0.0)
        # Through the sleeve: a netted order fills 4 of 10; at the day's end the idea opens with the 4 it got.
        analyst.save('ideas', analyst.validate('ideas', {'items': [IDEA]}))
        journal, now, api = {'sleeves': {}}, datetime(2026, 9, 25, 14, 0, tzinfo=timezone.utc), Broker(200.0)
        live.refresh_ai_sleeve(api, journal, 100_000, now)
        api.order('NVDA', 'buy', 4, now + timedelta(seconds=5), price=199.0)
        self.assertEqual(live.refresh_ai_sleeve(api, journal, 100_000, now + timedelta(minutes=5))['pending'], 1)
        live.refresh_ai_sleeve(api, journal, 100_000, now + timedelta(days=1))
        idea = journal['ai_ideas']['ideas']['nvda-1']
        self.assertEqual((idea['status'], idea['shares'], idea['requested_shares'], idea['entry_price']), ('open', 4, 10, 199.0))

    def test_reposts_extend_ideas_and_the_sleeve_never_exceeds_its_budget(self):
        journal, now, api = {'sleeves': {}}, datetime(2026, 9, 25, 14, 0, tzinfo=timezone.utc), Broker(100.0)
        for day in range(3):  # the analyst reposts the same idea plus five new ones every day
            items = [IDEA] + [{**IDEA, 'id': f'd{day}-{n}', 'symbol': s} for n, s in enumerate(['AAPL', 'MSFT', 'AMZN', 'META', 'GOOGL'])]
            with patch.object(analyst, '_now', return_value=(now + timedelta(days=day)).isoformat()):
                analyst.save('ideas', analyst.validate('ideas', {'items': items}))
            live.refresh_ai_sleeve(api, journal, 100_000, now + timedelta(days=day, minutes=1))
            api.trade(journal, now + timedelta(days=day, minutes=1))
        gross = sum(abs(q) * 100.0 for q in journal['sleeves']['ai-ideas']['shares'].values())
        self.assertLessEqual(gross, 100_000 * live.AI_ALLOCATION)
        self.assertEqual(sum(i['symbol'] == 'NVDA' for i in journal['ai_ideas']['ideas'].values()), 1)  # extended, not stacked
        nvda = journal['ai_ideas']['ideas']['nvda-1']
        self.assertEqual((nvda['horizon_from'][:10], nvda['status']), ('2026-09-27', 'open'))

    def _repost(self, journal, api, day, **over):
        """Post the NVDA idea (with ``over``) ``day`` days after 2026-09-25 14:00 and run the sleeve a minute later."""
        at = datetime(2026, 9, 25, 14, 0, tzinfo=timezone.utc) + timedelta(days=day)
        self.analyst_now = at
        with patch.object(analyst, '_now', return_value=at.isoformat()):
            analyst.save('ideas', analyst.validate('ideas', {'items': [{**IDEA, **over}]}))
        return live.refresh_ai_sleeve(api, journal, 100_000, at + timedelta(minutes=1))

    def _open_nvda(self):
        journal, api = {'sleeves': {}}, Broker(100.0)
        self._repost(journal, api, 0)
        start = datetime(2026, 9, 25, 14, 1, tzinfo=timezone.utc)
        api.trade(journal, start)
        live.refresh_ai_sleeve(api, journal, 100_000, start + timedelta(minutes=4))
        idea = journal['ai_ideas']['ideas']['nvda-1']
        self.assertEqual((idea['status'], idea['stop_pct'], idea['horizon_days']), ('open', 5, 5))
        return journal, api, idea, start

    def test_a_repost_never_widens_the_stop_beyond_the_first_posts(self):
        # #1974: a repost replaced stop_pct, so the model could widen an open idea's stop up to 25% from entry.
        journal, api, idea, start = self._open_nvda()
        self._repost(journal, api, 1, stop_pct=20, target_pct=40)
        self.assertEqual((idea['stop_pct'], idea['target_pct']), (5, 40))  # a target may move; the stop may not widen
        self.assertIn('stop 20% kept at 5%', idea['repost_capped'])
        api.p = 85.0  # -15%: inside the stop the repost asked for, past the first post's
        live.refresh_ai_sleeve(api, journal, 100_000, start + timedelta(days=1, minutes=5))
        self.assertEqual((idea['status'], idea['exit_reason']), ('exiting', 'stop'))
        journal, api, idea, start = self._open_nvda()
        self._repost(journal, api, 1, stop_pct=3, target_pct=6)
        self.assertEqual((idea['stop_pct'], idea.get('repost_capped')), (3, None))  # tightening is the model's call

    def test_daily_reposts_cannot_keep_an_idea_past_two_first_horizons(self):
        # #1974: each repost restarted the horizon from now, so a daily repost kept an idea open forever.
        journal, api, idea, start = self._open_nvda()
        for day in range(1, 8):
            self._repost(journal, api, day)
        entry = live._ts(idea['entered_at'])
        self.assertEqual((live._ts(idea['horizon_from']), idea['horizon_days']), (entry, live.AI_MAX_LIFE * 5))
        self.assertIn('horizon ends 10 days after entry', idea['repost_capped'])
        live.refresh_ai_sleeve(api, journal, 100_000, entry + timedelta(days=9, hours=23))
        self.assertEqual(idea['status'], 'open')
        live.refresh_ai_sleeve(api, journal, 100_000, entry + timedelta(days=10, minutes=1))
        self.assertEqual((idea['status'], idea['exit_reason']), ('exiting', 'horizon'))

    def test_a_later_post_on_the_other_side_of_an_open_idea_is_passed_over(self):
        # #1986: an open long and a later post's short in the same name both booked (the record showed two opposing ideas).
        journal, api, idea, start = self._open_nvda()
        out = self._repost(journal, api, 1, id='nvda-short', side='short')
        self.assertEqual(out['opened'], [])
        self.assertEqual(out['skipped']['nvda-short'], 'opposite side: long nvda-1 is open in NVDA')
        self.assertEqual(list(journal['ai_ideas']['ideas']), ['nvda-1'])
        self.assertEqual(journal['sleeves']['ai-ideas']['shares'], {'NVDA': idea['shares']})
        self.assertEqual([r['reason_code'] for r in journal['vetoes']['outbox'] if 'reason_code' in r], ['opposite_side_open'])
        out = self._repost(journal, api, 2, id='nvda-2')  # the same side in a new id is not this rule's business
        self.assertNotIn('nvda-2', out.get('skipped', {}))

    def test_the_other_side_of_a_pending_or_exiting_idea_is_passed_over(self):
        # #1998: the #1986 refusal was tested only against an open idea; it holds against a pending and an exiting one.
        journal, api = {'sleeves': {}}, Broker(100.0)
        self._repost(journal, api, 0)  # booked pending, nothing filled yet
        self.assertEqual(journal['ai_ideas']['ideas']['nvda-1']['status'], 'pending')
        out = self._repost(journal, api, 0.02, id='nvda-short', side='short')  # a later post, the same day
        self.assertEqual((out['opened'], out['skipped']['nvda-short']), ([], 'opposite side: long nvda-1 is pending in NVDA'))
        journal, api, idea, start = self._open_nvda()
        api.p = 90.0  # -10%: past the 5% stop
        live.refresh_ai_sleeve(api, journal, 100_000, start + timedelta(minutes=9))
        self.assertEqual(idea['status'], 'exiting')
        out = self._repost(journal, api, 0.02, id='nvda-short', side='short')
        self.assertEqual((out['opened'], out['skipped']['nvda-short']), ([], 'opposite side: long nvda-1 is exiting in NVDA'))
        self.assertEqual(list(journal['ai_ideas']['ideas']), ['nvda-1'])

    def test_one_post_with_both_sides_of_a_name_books_only_the_first(self):
        # #1998: holds are decided before sizing; the first side of a name in one post still passes the second over.
        journal, api = {'sleeves': {}}, Broker(100.0)
        analyst.save('ideas', analyst.validate('ideas', {'items': [IDEA, {**IDEA, 'id': 'nvda-short', 'side': 'short'}]}))
        out = live.refresh_ai_sleeve(api, journal, 100_000, datetime(2026, 9, 25, 14, 1, tzinfo=timezone.utc))
        self.assertEqual((out['opened'], out['skipped']), (['nvda-1'], {'nvda-short': 'opposite side: long nvda-1 is booked first in NVDA'}))

    def test_a_held_idea_takes_no_conviction_weight_from_the_ideas_booked_beside_it(self):
        # #1998: an idea passed over as opposite_side_open still counted in the conviction total, so AAPL booked beside
        # it got half the room it should have. Budget 5,000 (5% of 100k), NVDA open at 20 x 100 leaves 3,000; AAPL,
        # alone in the total, takes min(3,000, the 2,000 per-idea cap) = 20 shares, not 3,000 x 0.8 / 1.6 = 15.
        journal, api, idea, start = self._open_nvda()
        self.assertEqual(idea['shares'], 20)
        aapl = {**IDEA, 'id': 'aapl-1', 'symbol': 'AAPL'}
        at = start + timedelta(minutes=29)
        self.analyst_now = at
        with patch.object(analyst, '_now', return_value=at.isoformat()):
            analyst.save('ideas', analyst.validate('ideas', {'items': [{**IDEA, 'id': 'nvda-short', 'side': 'short'}, aapl]}))
        out = live.refresh_ai_sleeve(api, journal, 100_000, at + timedelta(minutes=1))
        self.assertEqual((out['opened'], list(out['skipped'])), (['aapl-1'], ['nvda-short']))
        self.assertEqual(journal['ai_ideas']['ideas']['aapl-1']['shares'], 20)

    def test_an_idea_with_no_fresh_quote_is_held_and_booked_once_one_confirms_its_price(self):
        # #2005: a trade print with no two-sided quote (no market data to confirm it) booked an idea that quoted no
        # price. Now it is held (price_check) and read again next run; #3540: an idea that quoted its price is held too.
        class NoQuote(Broker):
            quote = False

            def snapshots(self, symbols):
                return {s: {'latestTrade': {'p': self.p, 't': PRINTED}, **({'latestQuote': {'bp': self.p, 'ap': self.p}} if self.quote else {}),
                            **history(self.p)} for s in symbols}
        journal, api = {'sleeves': {}}, NoQuote(100.0)
        out = self._repost(journal, api, 0)
        self.assertEqual((out['opened'], out['skipped']), ([], {'nvda-1': 'price check: no valid two-sided quote'}))
        self.assertEqual(journal['sleeves']['ai-ideas']['shares'], {})
        api.quote = True
        out = live.refresh_ai_sleeve(api, journal, 100_000, datetime(2026, 9, 25, 14, 6, tzinfo=timezone.utc))
        self.assertEqual(out['opened'], ['nvda-1'])
        journal, api = {'sleeves': {}}, NoQuote(100.0)
        out = self._repost(journal, api, 0, price=100.0)  # it quotes its price: on develop booked unconfirmed
        self.assertEqual((out['opened'], out['skipped']), ([], {'nvda-1': 'price check: no valid two-sided quote'}))

    def test_an_exit_is_never_held_for_want_of_a_quote(self):
        # #2005: the hold is for entries only; a stop on an open idea fires on the trade print alone.
        journal, api, idea, start = self._open_nvda()
        api.snapshots = lambda symbols: {s: {'latestTrade': {'p': 90.0, 't': PRINTED}} for s in symbols}
        live.refresh_ai_sleeve(api, journal, 100_000, start + timedelta(minutes=9))
        self.assertEqual((idea['status'], idea['exit_reason']), ('exiting', 'stop'))
        self.assertEqual(journal['sleeves']['ai-ideas']['shares'], {})

    def test_a_short_the_post_time_rule_refuses_is_refused_at_booking_too(self):
        # #2005: booking checked shortable and easy_to_borrow only; analyst.borrow_checked (pretrade.short_restriction)
        # also refuses a name Alpaca reports not marginable. Both now read the same rule.
        class Assets(Broker):
            def get(self, path):
                if path.startswith('/v2/assets/'):
                    return {'shortable': True, 'easy_to_borrow': True, 'marginable': False}
                return super().get(path)
        journal, api = {'sleeves': {}}, Assets(100.0)
        out = self._repost(journal, api, 0, side='short')
        self.assertEqual((out['opened'], out['skipped']), ([], {'nvda-1': 'not marginable at Alpaca'}))

    def test_kill_rule_uses_fill_based_net_pnl_and_stays_on_after_a_bounce(self):
        analyst.save('ideas', analyst.validate('ideas', {'items': [{**IDEA, 'stop_pct': 25}]}))
        journal, now, api = {'sleeves': {}}, datetime(2026, 9, 25, 14, 0, tzinfo=timezone.utc), Broker(100.0)
        journal['ai_ideas'] = {'ideas': {}, 'closed': [{'id': 'legacy', 'pnl': -1000.0}]}  # priced from snapshots, before fills
        self.assertFalse(live.refresh_ai_sleeve(api, journal, 10_000, now)['killed'])
        self.assertTrue(journal['ai_ideas']['closed'][0]['status'].startswith('snapshot-priced'))
        api.trade(journal, now, price=112.0)  # a poor fill: the snapshot still says 100
        out = live.refresh_ai_sleeve(api, journal, 10_000, now + timedelta(minutes=5))
        idea = journal['ai_ideas']['ideas']['nvda-1']
        self.assertEqual(out['unrealized'], live.ai_idea_pnl(idea, 100.0, (now + timedelta(minutes=5)).isoformat())['pnl'])
        self.assertLess(out['unrealized'], (100.0 - 112.0) * idea['shares'])  # the loss from the fill, with costs on top
        journal['ai_ideas']['closed'].append({'id': 'old', 'status': 'closed', 'pnl': -100.0, 'gross_pnl': -98.0})  # -20% of 500
        self.assertTrue(live.refresh_ai_sleeve(api, journal, 10_000, now + timedelta(minutes=10))['killed'])
        journal['ai_ideas']['closed'].append({'id': 'win', 'status': 'closed', 'pnl': 200.0, 'gross_pnl': 202.0})  # a bounce
        self.assertTrue(live.refresh_ai_sleeve(api, journal, 10_000, now + timedelta(minutes=15))['killed'])

    def test_kill_rule_values_an_idea_with_no_price_at_its_last_mark_not_its_entry(self):
        # #3481: an idea the snapshot left out was valued at its entry fill (flat), so a sleeve losing on it missed its
        # kill. Budget 5,000 (5% of 100k), kill at -750; NVDA 20 shares bought at 100.
        journal, api, idea, start = self._open_nvda()
        book = journal['ai_ideas']
        book['closed'].append({'id': 'old', 'status': 'closed', 'pnl': -650.0, 'gross_pnl': -648.0})
        api.p, api.t = 97.0, (start + timedelta(minutes=9)).isoformat()  # -60 on NVDA: -710 and costs, short of the kill
        out = live.refresh_ai_sleeve(api, journal, 100_000, start + timedelta(minutes=9))
        self.assertFalse(out['killed'])
        self.assertNotIn('stale_marks', out)
        book['closed'].append({'id': 'old2', 'status': 'closed', 'pnl': -50.0, 'gross_pnl': -49.0})
        api.snapshots = lambda symbols: {}  # the read leaves NVDA out: valued at 97, not at the 100 entry
        at = start + timedelta(minutes=14)
        out = live.refresh_ai_sleeve(api, journal, 100_000, at)
        self.assertTrue(out['killed'])  # on develop: valued flat at entry, -704 short of the -750 kill
        self.assertEqual(out['unrealized'], round(live.ai_idea_pnl(idea, 97.0, at.isoformat())['pnl'], 2))
        self.assertEqual(out['stale_marks'], {'NVDA': {'mark': 97.0, 'mark_at': (start + timedelta(minutes=9)).isoformat(),
                                                       'basis': 'last mark'}})
        self.assertEqual((idea['mark'], idea['mark_at']), (97.0, (start + timedelta(minutes=9)).isoformat()))  # kept, not refreshed

    def test_kill_rule_values_a_missing_price_at_the_stop_pass_price_not_an_older_mark(self):
        # #3487 risk review: the stop pass saw 90 but left the mark at 103, so the next run with no price valued the
        # stopped idea at 103 and the kill (develop: valued at entry, killed) fired later. The mark is the newest price seen.
        journal, api, idea, start = self._open_nvda()
        journal['ai_ideas']['closed'].append({'id': 'old', 'status': 'closed', 'pnl': -748.0, 'gross_pnl': -746.0})
        api.p = 103.0
        self.assertFalse(live.refresh_ai_sleeve(api, journal, 100_000, start + timedelta(minutes=9))['killed'])
        api.p = 90.0
        stop_at = start + timedelta(hours=1)
        api.t = stop_at.isoformat()  # the mark is kept at the print's own time
        self.assertEqual(live.ai_stop_exits(api, journal, stop_at)['exits_now'], ['NVDA'])
        api.snapshots = lambda symbols: {}
        out = live.refresh_ai_sleeve(api, journal, 100_000, stop_at + timedelta(minutes=5))
        self.assertTrue(out['killed'])
        self.assertEqual(out['stale_marks']['NVDA'], {'mark': 90.0, 'mark_at': stop_at.isoformat(), 'basis': 'last mark'})

    def test_kill_rule_never_invents_a_loss_for_an_idea_never_marked(self):
        # #3481: with no mark stored and no price, the entry fill is the last price known: no loss is made up.
        journal, api, idea, start = self._open_nvda()
        idea.pop('mark'), idea.pop('mark_at')
        api.snapshots = lambda symbols: {}
        at = start + timedelta(minutes=9)
        out = live.refresh_ai_sleeve(api, journal, 100_000, at)
        self.assertEqual(out['unrealized'], round(live.ai_idea_pnl(idea, idea['entry_price'], at.isoformat())['pnl'], 2))
        self.assertFalse(out['killed'])
        self.assertEqual(out['stale_marks']['NVDA']['basis'], 'entry fill')

    def test_ai_stop_exits_marks_a_stop_through_idea_exiting(self):
        journal, api, idea, start = self._open_nvda()
        api.p = 94.0  # -6% through the 5% stop
        out = live.ai_stop_exits(api, journal, start + timedelta(hours=1))
        self.assertEqual(out, {'exits_now': ['NVDA'], 'checked': 1})
        self.assertEqual((idea['status'], idea['exit_reason'], idea['exit_trigger_price'], idea['exit_trigger_move_pct']),
                         ('exiting', 'stop', 94.0, -6.0))
        self.assertEqual(journal['sleeves']['ai-ideas']['shares'], {})  # off the target: the reconciler sells it

    def test_ai_stop_exits_leaves_an_idea_inside_its_stop_open(self):
        journal, api, idea, start = self._open_nvda()
        api.p = 96.0  # -4%: inside the 5% stop; a target or horizon waits for refresh_ai_sleeve
        out = live.ai_stop_exits(api, journal, start + timedelta(hours=1))
        self.assertEqual(out, {'exits_now': [], 'checked': 1})
        self.assertEqual((idea['status'], journal['sleeves']['ai-ideas']['shares']), ('open', {'NVDA': 20}))

    def test_ai_stop_exits_names_an_idea_with_no_price_and_decides_no_stop_on_its_old_mark(self):
        # #3482: no last trade skipped the stop check and the result said nothing (develop: {'exits_now': [], 'checked': 1}).
        # The stop is still not decided on the old mark, even one through the stop: the result names it, unchecked.
        journal, api, idea, start = self._open_nvda()
        api.snapshots = lambda symbols: {}
        idea['mark'] = 94.0  # the last mark is through the 5% stop; this pass saw no trade, so no stop is decided on it
        with self.assertLogs('lab.trading.live', 'WARNING') as logs:
            out = live.ai_stop_exits(api, journal, start + timedelta(hours=1))
        self.assertEqual(out, {'exits_now': [], 'checked': 0, 'unpriced': {
            'NVDA': {'mark': 94.0, 'mark_at': idea['mark_at'], 'basis': 'last mark'}}})
        self.assertIn('NVDA', logs.output[0])
        self.assertEqual((idea['status'], journal['sleeves']['ai-ideas']['shares']), ('open', {'NVDA': 20}))

    def test_a_held_ideas_mark_older_than_one_session_is_named_by_both_passes(self):
        # #3487 risk follow-up: a mark that missed a whole session is reported (marks_behind), never acted on.
        journal, api, idea, start = self._open_nvda()
        idea['mark_at'] = (start + timedelta(minutes=4)).isoformat()  # marked by a print on Friday 2026-09-25
        api.snapshots = lambda symbols: {}
        monday = datetime(2026, 9, 28, 14, 5, tzinfo=timezone.utc)  # last completed session: Friday, the mark's day
        self.assertNotIn('marks_behind', live.ai_stop_exits(api, journal, monday))
        self.assertNotIn('marks_behind', live.refresh_ai_sleeve(api, journal, 100_000, monday))
        tuesday = monday + timedelta(days=1)  # Monday's session closed with no price for NVDA
        want = {'NVDA': {'mark': idea['mark'], 'mark_at': idea['mark_at'], 'basis': 'last mark'}}
        self.assertEqual(live.ai_stop_exits(api, journal, tuesday)['marks_behind'], want)
        out = live.refresh_ai_sleeve(api, journal, 100_000, tuesday)
        self.assertEqual(out['marks_behind'], want)
        self.assertEqual(idea['status'], 'open')

    FRIDAY_CLOSE = '2026-09-25T19:59:59.123456789Z'  # Friday's last print
    MONDAY = datetime(2026, 9, 28, 14, 5, tzinfo=timezone.utc)  # 10:05 New York: Monday's session has opened

    def test_a_stale_stock_print_inside_the_stop_fires_nothing_and_is_reported_but_a_friday_close_is_current_on_saturday(self):
        # #3540: a print from before the newest opened session is not a current price. Inside the stop it decides nothing
        # and is reported; #3545: one through the stop fires it (the tests below).
        journal, api, idea, start = self._open_nvda()
        mark = (idea['mark'], idea['mark_at'])
        api.p, api.t = 96.0, self.FRIDAY_CLOSE  # 4% under the entry: inside the 5% stop
        with self.assertLogs('lab.trading.live', 'WARNING'):
            out = live.ai_stop_exits(api, journal, self.MONDAY)
        self.assertEqual(out, {'exits_now': [], 'checked': 0, 'unpriced': {'NVDA': {
            'mark': mark[0], 'mark_at': mark[1], 'basis': 'last mark', 'stale_print': {'p': 96.0, 't': api.t}}}})
        self.assertEqual((idea['status'], idea['mark'], idea['mark_at']), ('open', *mark))  # the old print is not a mark
        out = live.refresh_ai_sleeve(api, journal, 100_000, self.MONDAY)
        self.assertEqual((idea['status'], out['exits_now'], 'stale_stops' in out), ('open', [], False))
        self.assertEqual(out['stale_marks']['NVDA']['stale_print'], {'p': 96.0, 't': api.t})
        api.p = 90.0
        saturday = datetime(2026, 9, 26, 15, 0, tzinfo=timezone.utc)  # no session since Friday's: its close is current
        self.assertEqual(live.ai_stop_exits(api, journal, saturday), {'exits_now': ['NVDA'], 'checked': 1})
        self.assertEqual((idea['mark'], idea['mark_at']), (90.0, '2026-09-25T19:59:59.123456+00:00'))  # the print's time

    def test_a_stale_print_through_a_longs_stop_fires_the_stop_pass(self):
        # #3545: Friday's after-hours print through the stop waited on Monday for the day's first IEX print (develop:
        # {'exits_now': [], 'checked': 0, 'unpriced': ...}). An exit only reduces risk, so it fires at the bell.
        for p in (90.0, 95.0):  # through the 5% stop, and exactly at it
            journal, api, idea, start = self._open_nvda()
            mark = (idea['mark'], idea['mark_at'])
            api.p, api.t = p, self.FRIDAY_CLOSE
            out = live.ai_stop_exits(api, journal, self.MONDAY)
            self.assertEqual(out, {'exits_now': ['NVDA'], 'checked': 1, 'stale_stops': {'NVDA': {'p': p, 't': api.t}}})
            self.assertEqual((idea['status'], idea['exit_reason'], idea['exit_trigger_price'], idea['exit_stale_print']),
                             ('exiting', 'stop', p, {'p': p, 't': api.t}))
            self.assertEqual((idea['mark'], idea['mark_at']), mark)  # still no mark, size or kill value from it
            self.assertEqual(journal['sleeves']['ai-ideas']['shares'], {})  # off the target: the reconciler sells it

    def test_a_stale_print_through_a_longs_stop_fires_the_refresh_pass(self):
        # #3545: the open session's refresh fires it too when the bell pass did not run (develop: the idea stayed open).
        journal, api, idea, start = self._open_nvda()
        api.p, api.t = 90.0, self.FRIDAY_CLOSE
        out = live.refresh_ai_sleeve(api, journal, 100_000, self.MONDAY)
        self.assertEqual((out['exits_now'], out['stale_stops']), (['NVDA'], {'NVDA': {'p': 90.0, 't': api.t}}))
        self.assertEqual((idea['status'], idea['exit_reason'], idea['exit_trigger_move_pct']), ('exiting', 'stop', -10.0))
        self.assertEqual(journal['sleeves']['ai-ideas']['shares'], {})

    def _open_short_nvda(self):
        class Shortable(Broker):
            def get(self, path):
                if path.startswith('/v2/assets/'):
                    return {'shortable': True, 'easy_to_borrow': True, 'marginable': True}
                return super().get(path)
        journal, api = {'sleeves': {}}, Shortable(100.0)
        self._repost(journal, api, 0, side='short')
        start = datetime(2026, 9, 25, 14, 1, tzinfo=timezone.utc)
        api.trade(journal, start)
        live.refresh_ai_sleeve(api, journal, 100_000, start + timedelta(minutes=4))
        idea = journal['ai_ideas']['ideas']['nvda-1']
        self.assertEqual((idea['status'], idea['side'], journal['sleeves']['ai-ideas']['shares']), ('open', 'short', {'NVDA': -20}))
        return journal, api, idea

    def test_a_stale_print_through_a_shorts_stop_fires_it_and_one_inside_does_not(self):
        # #3545, the mirror: a short's stop is a print at or above entry x 1.05.
        journal, api, idea = self._open_short_nvda()
        api.p, api.t = 104.0, self.FRIDAY_CLOSE  # 4% against the short: inside the stop
        with self.assertLogs('lab.trading.live', 'WARNING'):
            out = live.ai_stop_exits(api, journal, self.MONDAY)
        self.assertEqual((out['exits_now'], out['unpriced']['NVDA']['stale_print']), ([], {'p': 104.0, 't': api.t}))
        self.assertEqual(idea['status'], 'open')
        api.p = 106.0  # 6% against the short: through the stop
        out = live.ai_stop_exits(api, journal, self.MONDAY)
        self.assertEqual(out, {'exits_now': ['NVDA'], 'checked': 1, 'stale_stops': {'NVDA': {'p': 106.0, 't': api.t}}})
        self.assertEqual((idea['status'], idea['exit_trigger_move_pct']), ('exiting', -6.0))
        journal, api, idea = self._open_short_nvda()
        api.p, api.t = 106.0, self.FRIDAY_CLOSE
        self.assertEqual(live.refresh_ai_sleeve(api, journal, 100_000, self.MONDAY)['stale_stops'], {'NVDA': {'p': 106.0, 't': api.t}})
        self.assertEqual(idea['status'], 'exiting')

    def test_spare_room_values_a_stale_held_name_at_its_last_mark_not_its_entry(self):
        # #3545: with no current print, NVDA (20 shares bought at 100, last marked at 170) took 2,000 of the 5,000 budget
        # at its entry fill, so AAPL got min(3,000, the 2,000 per-idea cap) = 20 shares (develop). At its last mark it
        # takes 3,400, leaving AAPL 1,600: 16 shares.
        journal, api, idea, start = self._open_nvda()
        idea.update(mark=170.0, mark_at='2026-09-25T19:59:00+00:00')
        fresh = Broker(100.0).snapshots
        api.snapshots = lambda symbols: {**fresh(symbols), 'NVDA': {
            **fresh(['NVDA'])['NVDA'], 'latestTrade': {'p': 150.0, 't': self.FRIDAY_CLOSE}}}
        self.analyst_now = self.MONDAY
        with patch.object(analyst, '_now', return_value=self.MONDAY.isoformat()):
            analyst.save('ideas', analyst.validate('ideas', {'items': [IDEA, {**IDEA, 'id': 'aapl-1', 'symbol': 'AAPL'}]}))
        out = live.refresh_ai_sleeve(api, journal, 100_000, self.MONDAY + timedelta(minutes=1))
        self.assertEqual((out['opened'], idea['status']), (['aapl-1'], 'open'))
        self.assertEqual(out['stale_marks']['NVDA']['mark'], 170.0)
        self.assertEqual(journal['ai_ideas']['ideas']['aapl-1']['shares'], 16)

    def test_a_stale_high_print_does_not_hide_a_loss_from_the_kill_rule(self):
        # #3540: the kill rule valued an idea at whatever latestTrade.p said. A stale print above the last current mark
        # (develop: valued at 120, +400, not killed) now leaves the idea at its last mark (#3481): 97, killed.
        journal, api, idea, start = self._open_nvda()
        book = journal['ai_ideas']
        book['closed'].append({'id': 'old', 'status': 'closed', 'pnl': -650.0, 'gross_pnl': -648.0})
        api.p, api.t = 97.0, (start + timedelta(minutes=9)).isoformat()
        self.assertFalse(live.refresh_ai_sleeve(api, journal, 100_000, start + timedelta(minutes=9))['killed'])
        book['closed'].append({'id': 'old2', 'status': 'closed', 'pnl': -50.0, 'gross_pnl': -49.0})
        api.p, api.t = 120.0, '2026-09-24T19:00:00Z'  # an old high print (Thursday's) served on Monday
        monday = datetime(2026, 9, 28, 14, 5, tzinfo=timezone.utc)
        out = live.refresh_ai_sleeve(api, journal, 100_000, monday)
        self.assertTrue(out['killed'])
        self.assertEqual(out['unrealized'], round(live.ai_idea_pnl(idea, 97.0, monday.isoformat())['pnl'], 2))
        self.assertEqual(out['stale_marks']['NVDA']['stale_print'], {'p': 120.0, 't': '2026-09-24T19:00:00Z'})
        self.assertEqual(idea['status'], 'open')  # no exit is decided on the stale print either

    def test_a_failing_marks_behind_never_costs_a_pass_the_stop_it_fired(self):
        # #3524 review: marks_behind ran inside the result, after a stop fired and before its order went out; a raise
        # there (develop) lost the pass's exits_now, so the reconcile pass gave the exit no fresh tries.
        journal, api, idea, start = self._open_nvda()
        api.p = 94.0
        with patch('lab.trading.live_ai.marks_behind', side_effect=ValueError('bad mark time')), \
                self.assertLogs('lab.trading.live', 'ERROR'):
            out = live.ai_stop_exits(api, journal, start + timedelta(hours=1))
            self.assertEqual(out, {'exits_now': ['NVDA'], 'checked': 1, 'marks_behind_error': 'ValueError: bad mark time'})
            self.assertEqual(journal['sleeves']['ai-ideas']['shares'], {})
            out = live.refresh_ai_sleeve(api, journal, 100_000, start + timedelta(hours=1, minutes=5))
        self.assertEqual(out['marks_behind_error'], 'ValueError: bad mark time')

    def test_snapshot_priced_open_ideas_are_confirmed_from_fills(self):
        journal = {'sleeves': {}, 'ai_ideas': {'closed': [], 'ideas': {'nvda-1': {
            **IDEA, 'key': 'nvda-1', 'doc_at': 'x', 'entry_price': 200.0, 'entered_at': '2026-09-25T14:00:00+00:00', 'shares': 10}}}}
        api = Broker(200.0)
        api.order('NVDA', 'buy', 10, datetime(2026, 9, 25, 14, 0, 2, tzinfo=timezone.utc), price=201.5)
        out = live.refresh_ai_sleeve(api, journal, 100_000, datetime(2026, 9, 25, 14, 5, tzinfo=timezone.utc))
        idea = journal['ai_ideas']['ideas']['nvda-1']
        self.assertEqual((out['confirmed'], idea['entry_price'], idea['quote_price']), (['nvda-1'], 201.5, 200.0))

    def test_short_idea_pays_borrow_and_etfs_pay_the_etf_cost(self):
        idea = {'symbol': 'SPY', 'side': 'short', 'shares': 10, 'entry_price': 500.0, 'entered_at': '2026-09-01T14:00:00+00:00'}
        got = live.ai_idea_pnl(idea, 490.0, '2026-09-11T14:00:00+00:00')
        borrow = 500.0 * 10 * 0.01 * 10 / 365  # the stressed 1%/yr ETF borrow for 10 days
        self.assertAlmostEqual(got['costs'], round((500.0 + 490.0) * 10 * live.AI_COST_BPS['etf'] / 1e4 + borrow, 2))
        self.assertEqual(got['gross_pnl'], 100.0)

    def test_ideas_need_a_bear_case_and_a_risk_check_and_vetoes_never_trade(self):
        with self.assertRaises(ValueError):
            analyst.validate('ideas', {'items': [{**IDEA, 'bear_case': IDEA['thesis']}]})  # the thesis is not a bear case
        with self.assertRaises(ValueError):
            analyst.validate('ideas', {'items': [{**IDEA, 'risk_check': {}}]})
        doc = analyst.validate('ideas', {'items': [IDEA, {**IDEA, 'id': 'aapl-1', 'symbol': 'AAPL',
                                                           'risk_check': {'verdict': 'veto', 'reason': 'earnings inside the horizon'}}]})
        self.assertEqual([i['id'] for i in doc['items']], ['nvda-1'])
        self.assertEqual([i['id'] for i in doc['vetoed']], ['aapl-1'])

    def test_benchmark_is_taken_at_the_fill_minute(self):
        class Bars(Broker):
            """SPY's 1-minute bars (IEX); the snapshot's latest trade (self.p) is a different, later price."""

            def __init__(self, p, bars):
                super().__init__(p)
                self.bars, self.urls = bars, []

            def _call(self, url):
                self.urls.append(url)
                q = parse_qs(urlparse(url).query)
                assert '/v2/stocks/SPY/bars' in url and q['timeframe'] == ['1Min'], url
                return {'bars': [{'t': t, 'vw': vw, 'c': vw + 1} for t, vw in self.bars.items() if t == q['start'][0]]}

        analyst.save('ideas', analyst.validate('ideas', {'items': [IDEA]}))
        now = datetime(2026, 9, 25, 14, 0, tzinfo=timezone.utc)
        api, journal = Bars(200.0, {'2026-09-25T14:00:00Z': 500.0, '2026-09-25T14:16:00Z': 505.0}), {'sleeves': {}}
        live.refresh_ai_sleeve(api, journal, 100_000, now)
        want = journal['sleeves']['ai-ideas']['shares']['NVDA']
        api.order('NVDA', 'buy', want, now + timedelta(seconds=5), price=201.0)  # filled at 14:00:05
        live.refresh_ai_sleeve(api, journal, 100_000, now + timedelta(minutes=10))
        idea = journal['ai_ideas']['ideas']['nvda-1']
        self.assertEqual((idea['bench_entry'], idea['bench_basis']), (500.0, {'entry': 'fill-minute bar'}))  # not the 200 snapshot
        api.p = 190.0
        live.refresh_ai_sleeve(api, journal, 100_000, now + timedelta(minutes=15))
        api.order('NVDA', 'sell', want, now + timedelta(minutes=16, seconds=30), price=189.0)
        live.refresh_ai_sleeve(api, journal, 100_000, now + timedelta(minutes=20))
        c = journal['ai_ideas']['closed'][-1]
        self.assertEqual((c['bench_exit'], c['bench_basis'], c['bench_return_pct']), (505.0, {'entry': 'fill-minute bar', 'exit': 'fill-minute bar'}, 1.0))
        self.assertAlmostEqual(c['alpha_pct'], c['return_pct'] - 1.0)

        # No bar for the fill minute (feed gap): SPY's latest trade, flagged.
        self.assertEqual(live.bench_at(api, '2026-09-25T14:07:10Z', 498.0), (498.0, 'latest trade'))
        self.assertEqual(live.bench_at(Broker(1.0), '2026-09-25T14:00:05Z', 498.0), (498.0, 'latest trade'))  # no bars API
        self.assertEqual(live.bench_at(api, None, None), (None, None))

        # Issue #3: a fill in the opening or closing auction's minute (New York) is tagged, so its alpha is reported apart.
        auction = Bars(1.0, {'2026-09-25T13:30:00Z': 501.0, '2026-09-25T20:00:00Z': 502.0, '2026-09-25T13:31:00Z': 503.0})
        self.assertEqual(live.bench_at(auction, '2026-09-25T13:30:02Z', 498.0), (501.0, 'auction: open bar'))
        self.assertEqual(live.bench_at(auction, '2026-09-25T20:00:01Z', 498.0), (502.0, 'auction: close bar'))
        self.assertEqual(live.bench_at(auction, '2026-09-25T13:31:40Z', 498.0), (503.0, 'fill-minute bar'))
        self.assertEqual(live.bench_at(auction, '2026-09-25T20:01:00Z', 498.0), (498.0, 'latest trade'))  # no bar after the close

        # QA #77 item 5: on an early-close day (Alpaca's calendar says 13:00) the 13:00 bar is the closing cross.
        class HalfDay:
            def __init__(self):
                self.calendar = []

            def _call(self, url):
                return {'bars': [{'t': parse_qs(urlparse(url).query)['start'][0], 'vw': 600.0}]}

            def get(self, path):
                self.calendar.append(path)
                return [{'date': '2026-11-27', 'open': '09:30', 'close': '13:00'}]
        half = HalfDay()
        self.assertEqual(live.bench_at(half, '2026-11-27T18:00:03Z', 1.0), (600.0, 'auction: close bar'))  # 13:00 EST
        self.assertEqual(live.bench_at(half, '2026-11-27T14:30:00Z', 1.0), (600.0, 'auction: open bar'))
        self.assertEqual(live.bench_at(half, '2026-11-27T17:59:00Z', 1.0), (600.0, 'fill-minute bar'))
        self.assertEqual(half.calendar[0], '/v2/calendar?start=2026-11-27&end=2026-11-27')
        self.assertEqual(live.bench_at(half, '2026-11-30T18:00:00Z', 1.0), (600.0, 'fill-minute bar'))  # no row for the day: 16:00

    def test_closed_ideas_carry_alpha_over_the_benchmark(self):
        idea = {'side': 'long', 'shares': 10, 'entry_price': 100.0, 'symbol': 'NVDA', 'entered_at': '2026-09-25T14:00:00+00:00', 'bench_entry': 500.0}
        out = live.ai_idea_pnl(idea, 110.0, '2026-09-26T14:00:00+00:00', 505.0)
        self.assertAlmostEqual(out['bench_return_pct'], 1.0)
        self.assertAlmostEqual(out['alpha_pct'], out['return_pct'] - 1.0)
        short = live.ai_idea_pnl({**idea, 'side': 'short'}, 90.0, '2026-09-26T14:00:00+00:00', 505.0)
        self.assertAlmostEqual(short['alpha_pct'], short['return_pct'] + 1.0)  # a short is measured against short SPY

    def test_position_review_explains_and_flags(self):
        journal = {'sleeves': {'etf-sma-trend': {'shares': {'SPY': 17}}}, 'runs': []}
        on = live.review_position({'symbol': 'SPY', 'qty': 17, 'owners': ['etf-sma-trend'], 'asset_class': 'us_equity'}, journal)
        self.assertEqual(on['review'], 'on target')
        self.assertIn('etf-sma-trend:', on['thesis'][0])
        short = live.review_position({'symbol': 'SPY', 'qty': 5, 'owners': ['etf-sma-trend'], 'asset_class': 'us_equity'}, journal)
        self.assertIn('held 5 vs target 17', short['review'])
        orphan = live.review_position({'symbol': 'XYZ', 'qty': 3, 'owners': ['unassigned'], 'asset_class': 'us_equity'}, journal)
        self.assertTrue(orphan['review'].startswith('orphan'))


class QAExitReviewsAndAlphaBasis(unittest.TestCase):
    """QA for #3/#33 (PR #77): the analyst's recorded posts still pass the new exit check, auction tags follow New York
    time in winter too, and the ignored-exit count only counts ideas that were open when the review was posted."""

    # A reviews post the routine recorded on the data branch (docs/desk/, 2026-10-29 14:50) and the id, venue and symbol
    # of every Alpaca AI idea posted up to then; the routine's output never lands on develop (ops/tests/test_repo_budget.py).
    DESK = Path(__file__).resolve().parents[1] / 'fixtures' / 'desk'

    def test_recorded_analyst_review_posts_pass_the_exit_check_against_their_ai_book(self):
        # Replay every recorded reviews post through validate(), against a book holding every AI idea posted up to
        # then (all open: the strictest case). The documented AI exit form (sleeve + idea_id) must pass as well.
        posts = sorted(self.DESK.glob('*-reviews.json'))
        self.assertTrue(posts, f'no recorded reviews post in {self.DESK}')
        for post in posts:
            ideas = {}
            for doc in sorted(self.DESK.glob('*-ideas.json')):
                if doc.name[:15] <= post.name[:15]:
                    for i in json.loads(doc.read_text()).get('items') or []:
                        if i.get('venue') == 'alpaca':
                            ideas[i['id']] = {'id': i['id'], 'key': i['id'], 'symbol': i['symbol'], 'status': 'open'}
            book, body = {'ideas': ideas, 'closed': []}, json.loads(post.read_text())
            with self.subTest(post=post.name):
                self.assertEqual(len(analyst.validate('reviews', body, ai_book=book)['items']), min(len(body['items']), 80))
                tagged = [dict(r, verdict='exit') if r.get('idea_id') else r for r in body['items']]
                analyst.validate('reviews', {**body, 'items': tagged}, ai_book=book)  # an AI exit in the documented form

    def test_auction_minutes_are_new_york_time_in_winter_and_with_nanosecond_fills(self):
        class Bars:
            def _call(self, url):
                start = parse_qs(urlparse(url).query)['start'][0]
                return {'bars': [{'t': start, 'vw': 500.0, 'c': 501.0}]}
        api = Bars()
        self.assertEqual(live.bench_at(api, '2026-12-01T14:30:00.123456789Z', 1.0), (500.0, 'auction: open bar'))  # 09:30 EST
        self.assertEqual(live.bench_at(api, '2026-12-01T21:00:04Z', 1.0), (500.0, 'auction: close bar'))  # 16:00 EST
        self.assertEqual(live.bench_at(api, '2026-12-01T13:30:00Z', 1.0), (500.0, 'fill-minute bar'))  # 08:30 EST, not the open
        self.assertEqual(live.bench_at(api, '2026-12-01T20:59:59Z', 1.0), (500.0, 'fill-minute bar'))  # 15:59 EST
        # An unknown or missing leg basis counts as the latest-trade fallback, never as a fill-minute bar.
        self.assertEqual(live.alpha_basis({'bench_basis': {'entry': 'fill-minute bar', 'exit': 'fills'}}), 'latest trade')
        self.assertEqual(live.alpha_basis({'bench_basis': 'fill-minute bar'}), 'latest trade')

    def test_ignored_exits_count_only_ideas_open_before_the_post(self):
        ideas = {'nvda-1': {'id': 'nvda-1', 'symbol': 'NVDA', 'status': 'open', 'entered_at': '2026-09-25T14:00:05+00:00'},
                 'amd-1': {'id': 'amd-1', 'symbol': 'AMD', 'status': 'pending'}}
        exit_ = lambda sym, **kw: {'venue': 'alpaca', 'symbol': sym, 'verdict': 'exit', 'why': 'x', **kw}
        post = lambda at, *items: {'at': at, 'items': list(items)}
        before = post('2026-09-25T14:00:00+00:00', exit_('NVDA'))
        self.assertEqual(live.ignored_exit_reviews(before, ideas), [])  # posted before the entry: it could not aim at it
        after = post('2026-09-25T16:00:00+00:00', exit_('nvda'), exit_('AMD'), exit_('NVDA', sleeve='AI-Ideas', idea_id='nvda-1'),
                     exit_('NVDA', sleeve='etf-sma-trend'), exit_('NVDA', venue='Alpaca', idea_id='amd-1'))
        rows = live.ignored_exit_reviews(after, ideas)
        self.assertEqual([(r['symbol'], r['why']) for r in rows],
                         [('nvda', 'no sleeve/idea_id'), ('NVDA', 'idea_id amd-1 is not the open idea')])
        book = {'ideas': ideas}
        self.assertEqual(live._count_ignored_exits(book, after, ideas)['n'], 2)
        self.assertEqual(live._count_ignored_exits(book, after, ideas)['n'], 2)  # the same post once
        self.assertEqual(live._count_ignored_exits(book, {}, ideas)['n'], 2)  # no post: the tally stands
        self.assertEqual(live._count_ignored_exits({'ideas': {}}, {}, {}), {'n': 0})


RECEIPT = {'evidence_ids': ['forecast:v1::analyst'], 'window': {'from': '2026-09-21', 'to': '2026-09-25'},
           'sample': {'n': 4, 'basis': 'settled analyst forecasts, event-grouped'},
           'lesson': 'Analyst Kalshi calls beat the market Brier on 4 events; too few to change anything',
           'next': {'kind': 'no_change', 'detail': 'keep the same band width; re-read at 10 events'}}


class ReviewReceipt(unittest.TestCase):
    """The analyst review receipt (learning audit on #122, comment 5850049469): a brief or ideas post names the recorded
    evidence it read, the window and sample, one lesson and what it does next; the inbox refuses a malformed one and
    one citing a veto or retro that is not recorded; a missing one is a warning until RECEIPT_REQUIRED_FROM, then a
    refusal; stored documents from before the receipt stay readable."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.state = Path(self.tmp.name) / 'live'
        self.state.mkdir()
        p = patch.object(analyst, 'STATE', Path(self.tmp.name) / 'analyst')
        p.start()
        self.addCleanup(p.stop)
        clock = analyst_clock(self, datetime(2026, 9, 28, 7, 40, tzinfo=timezone.utc))  # the first weekday run
        clock.start()
        self.addCleanup(clock.stop)

    def record(self):
        """One recorded analyst veto and one retro in the live state dir; returns their receipt ids."""
        from lab.analyst import retros, vetoes
        at = '2026-09-24T14:00:00+00:00'
        vid = vetoes.veto_id(at, 'aapl-1')
        vetoes._append(self.state / vetoes.FILE, [{'schema': 1, 'type': 'recording_started', 'at': '2026-09-20T00:00:00+00:00'},
                                                   {'schema': 1, 'type': 'veto', 'veto_id': vid, 'decided_at': at, 'idea_id': 'aapl-1',
                                                    'symbol': 'AAPL', 'side': 'long', 'reason_code': 'analyst_veto'}])
        rid = retros.retro_id('analyst_veto', '2026-W39')
        (self.state / retros.FILE).write_text(json.dumps({'schema': retros.SCHEMA, 'retro_id': rid, 'subject': 'analyst_veto',
                                                          'period': '2026-W39', 'verdict': 'insufficient', 'sample': {'n': 1},
                                                          'proposal': 'none', 'created_at': '2026-09-28T00:10:00+00:00'}) + '\n')
        return f'veto:{vid}', f'retro:{rid}'

    def test_a_valid_receipt_is_stored_with_the_post(self):
        veto, retro = self.record()
        receipt = {**RECEIPT, 'evidence_ids': [veto, retro, 'forecast:v1::analyst', 'decision:dt-2026-09-25-open-1']}
        exists = analyst.evidence_exists(self.state)
        brief = analyst.validate('brief', {'headline': 'h', 'sentiment': 'Mixed', 'points': [], 'receipt': receipt}, exists=exists)
        ideas = analyst.validate('ideas', {'items': [IDEA], 'receipt': {**receipt, 'lesson': '  one lesson  '}}, exists=exists)
        self.assertEqual(brief['receipt'], receipt)
        self.assertEqual((ideas['receipt']['lesson'], ideas['items'][0]['symbol']), ('one lesson', 'NVDA'))
        self.assertEqual((analyst.require_receipt('brief', brief), analyst.require_receipt('ideas', ideas)), ([], []))
        self.assertNotIn('receipt_missing', brief)
        unavailable = {**RECEIPT, 'evidence_ids': [], 'sample': {'n': 0, 'basis': 'none'},
                       'next': {'kind': 'unavailable', 'detail': 'no veto, retro or version record since the last receipt'}}
        self.assertEqual(analyst.validate('ideas', {'items': [], 'receipt': unavailable})['receipt']['next']['kind'], 'unavailable')

    def test_malformed_receipts_are_refused_with_what_is_wrong(self):
        long_id = 'forecast:' + 'v' * 130
        for change, msg in (({'lesson': None}, 'lesson must be a non-empty string'),
                            ({'lesson': 'x' * 401}, 'keep it under 400'),
                            ({'extra': 1}, "unknown \\['extra'\\]"),
                            ({'evidence_ids': 'veto:vt-20260924-0123456789'}, 'must be a list'),
                            ({'evidence_ids': ['vt-20260924-0123456789']}, 'must be "<kind>:<id>"'),
                            ({'evidence_ids': ['trade:SPY']}, "unknown kind 'trade'"),
                            ({'evidence_ids': ['veto:vt-1']}, 'not a valid veto id'),
                            ({'evidence_ids': ['veto:summary']}, 'cite the record, not the view'),
                            ({'evidence_ids': ['retro:latest']}, 'cite the record, not the view'),
                            ({'evidence_ids': [long_id]}, 'at most 128'),
                            ({'evidence_ids': ['forecast:v1', 'forecast:v1']}, 'unique'),
                            ({'evidence_ids': [f'forecast:v{i}' for i in range(31)]}, 'at most 30'),
                            ({'evidence_ids': []}, 'set next.kind to "unavailable"'),
                            ({'window': {'from': '2026-09-26', 'to': '2026-09-25'}}, 'from is after'),
                            ({'window': {'from': '2026-09-21T00:00:00', 'to': '2026-09-25'}}, 'ISO date YYYY-MM-DD'),
                            ({'window': {'from': '2026-02-30', 'to': '2026-09-25'}}, 'not a calendar date'),
                            ({'window': {'from': '2026-09-21', 'to': '2026-10-02'}}, 'in the future'),
                            ({'window': {'from': '2026-09-21'}}, 'window must be'),
                            ({'sample': {'n': True, 'basis': 'x'}}, 'whole number'),
                            ({'sample': {'n': -1, 'basis': 'x'}}, 'whole number'),
                            ({'sample': {'n': 2}}, 'sample must be'),
                            ({'next': {'kind': 'maybe', 'detail': 'x'}}, 'next must be'),
                            ({'next': {'kind': 'test'}}, 'next.detail must be'),
                            ({'lesson': 'x' * 5000}, 'over 4000 bytes')):
            with self.subTest(change=str(change)[:60]), self.assertRaisesRegex(ValueError, msg):
                analyst.validate('ideas', {'items': [IDEA], 'receipt': {**RECEIPT, **change}})
        for missing in analyst.RECEIPT_KEYS:
            with self.assertRaisesRegex(ValueError, f"missing \\['{missing}'\\]"):
                analyst.validate('brief', {'headline': 'h', 'sentiment': 'Mixed', 'points': [],
                                           'receipt': {k: v for k, v in RECEIPT.items() if k != missing}})
        with self.assertRaisesRegex(ValueError, 'receipt must be an object'):
            analyst.validate('brief', {'headline': 'h', 'sentiment': 'Mixed', 'points': [], 'receipt': 'read everything'})

    def test_unrecorded_veto_and_retro_ids_are_refused_and_an_unreadable_record_is_not_held_against_the_post(self):
        veto, retro = self.record()
        exists = analyst.evidence_exists(self.state)
        for cited in ('veto:vt-20260924-0123456789', 'retro:rt-analyst_veto-2026-W30'):
            with self.subTest(cited=cited), self.assertRaisesRegex(ValueError, f'{cited} is not recorded \\(unknown_id\\)'):
                analyst.validate('ideas', {'items': [], 'receipt': {**RECEIPT, 'evidence_ids': [veto, cited]}}, exists=exists)
        empty = Path(self.tmp.name) / 'empty'
        empty.mkdir()
        with self.assertRaisesRegex(ValueError, 'is not recorded'):  # no record yet: nothing can be cited
            analyst.validate('ideas', {'items': [], 'receipt': {**RECEIPT, 'evidence_ids': [veto]}}, exists=analyst.evidence_exists(empty))
        from lab.desk import evidence
        failed = ({'started': None, 'vetoes': {}, 'scores': {}}, evidence.source('failed', None, 'source_failed'))
        with patch.object(evidence, 'veto_state', return_value=failed):
            doc = analyst.validate('ideas', {'items': [], 'receipt': {**RECEIPT, 'evidence_ids': ['veto:vt-20260924-0123456789']}},
                                   exists=analyst.evidence_exists(self.state))
        self.assertEqual(doc['receipt']['evidence_ids'], ['veto:vt-20260924-0123456789'])  # syntax only when the bot cannot read

    def test_a_missing_receipt_is_a_warning_until_the_cutoff_then_a_refusal(self):
        brief = {'headline': 'h', 'sentiment': 'Mixed', 'points': []}
        before = datetime.fromisoformat(analyst.RECEIPT_REQUIRED_FROM) - timedelta(seconds=1)
        for kind, body in (('brief', brief), ('ideas', {'items': [IDEA]}), ('ideas', {'items': [IDEA], 'receipt': None})):
            doc = analyst.validate(kind, body)
            self.assertEqual(analyst.require_receipt(kind, doc, before), ['receipt_missing'])
            self.assertIs(doc['receipt_missing'], True)
            self.assertIn('no review receipt', analyst.describe(kind, doc))
            with self.assertRaisesRegex(ValueError, re.escape(f'receipt missing: required on {kind} posts since {analyst.RECEIPT_REQUIRED_FROM}')):
                analyst.require_receipt(kind, analyst.validate(kind, body), datetime.fromisoformat(analyst.RECEIPT_REQUIRED_FROM))
        reviews = analyst.validate('reviews', {'items': [{'venue': 'alpaca', 'symbol': 'SPY', 'verdict': 'keep', 'why': 'trend'}]})
        self.assertEqual(analyst.require_receipt('reviews', reviews, datetime(2027, 1, 1, tzinfo=timezone.utc)), [])  # reviews take none

    def test_learning_serves_the_records_to_cite_and_the_last_receipt(self):
        veto, retro = self.record()
        old = {'at': '2026-09-25T07:40:00+00:00', 'summary': '', 'items': [], 'vetoed': []}
        analyst.save('ideas', old)  # stored before the receipt existed: read as it is
        self.assertEqual(analyst.load('ideas'), old)
        out = analyst.learning(self.state)
        self.assertEqual([r['id'] for r in out['vetoes']['recent']], [veto])
        self.assertEqual((out['vetoes']['status'], out['vetoes']['recent'][0]['score_status'], out['vetoes']['analyst']['n']), ('ok', 'pending', 0))
        self.assertEqual([(r['id'], r['verdict'], r['sample_n']) for r in out['retros']['recent']], [(retro, 'insufficient', 1)])
        self.assertIsNone(out['last_receipt'])
        brief = analyst.validate('brief', {'headline': 'h', 'sentiment': 'Mixed', 'points': [], 'receipt': RECEIPT})
        analyst.save('brief', brief)
        self.assertEqual(analyst.learning(self.state)['last_receipt'], {'kind': 'brief', 'at': brief['at'], 'receipt': RECEIPT})
        missing = analyst.learning(Path(self.tmp.name) / 'nothing')
        self.assertEqual((missing['vetoes']['status'], missing['vetoes']['recent'], missing['retros']['status']), ('missing', [], 'missing'))


class LearningClockProvenance(unittest.TestCase):
    def test_recent_vetoes_distinguish_current_carried_and_legacy_without_mutating_rows(self):
        from copy import deepcopy
        from lab.analyst import vetoes
        from lab.desk import evidence
        records, scores = {}, {}
        for label in ('current', 'carried', 'legacy'):
            records[label] = {'veto_id': label, 'symbol': 'AAPL', 'side': 'long', 'reason_code': 'analyst_veto',
                              'decided_at': '2026-09-23T10:00:00-04:00', 'recorded_at': '2026-09-23T10:00:00-04:00',
                              'reference': {'price': 100.0, 'as_of': '2026-09-23T10:00:00-04:00'}, 'horizon_sessions': 5}
            scores[label] = {'veto_id': label, 'status': 'scored', 'scored_at': '2026-09-30T00:00:00Z',
                             'return_pct': -1.0, 'would_have_lost': True,
                             'exit': {'date': '2026-09-29', 'price': 99.0, 'sessions': 5, 'reason': 'horizon'}}
        scores['current']['scorer_version'] = vetoes.NYSE_SCORER_VERSION
        scores['legacy']['scorer_version'] = 'unknown-clock'
        state = {'started': '2026-09-20T00:00:00Z', 'vetoes': records, 'scores': scores}
        original = deepcopy(state)
        with patch.object(evidence, 'veto_state', return_value=(state, evidence.source('ok'))), \
                patch.object(evidence, 'retro_state', return_value=([], evidence.source('missing'))), \
                patch.object(analyst, 'last_receipt', return_value=None), \
                patch.object(vetoes, 'calendar_of', return_value='nyse'):
            out = analyst.learning(Path('/synthetic-only-not-read'))
        rows = {r['id'].split(':', 1)[1]: r for r in out['vetoes']['recent']}
        for label, row in rows.items():
            self.assertEqual(row['score_provenance']['status'], label)
            self.assertEqual(row['score_legacy'], label == 'legacy')
            self.assertEqual(row['carried_from'], vetoes.NYSE_CARRIED_FROM if label == 'carried' else None)
            self.assertEqual(row['return_pct'], -1.0)  # raw outcomes remain visible with their provenance.
        self.assertEqual(out['vetoes']['analyst']['n'], 2)
        self.assertEqual(out['vetoes']['analyst']['legacy']['n'], 1)
        self.assertEqual(out['vetoes']['analyst']['carried']['n'], 1)
        self.assertEqual(state, original)



class PassWarnings(unittest.TestCase):
    def test_an_ideas_post_with_no_idea_at_all_is_warned_never_refused(self):
        self.assertEqual(analyst.pass_warnings('ideas', {'items': []}), ['no_candidates'])
        self.assertEqual(analyst.pass_warnings('ideas', {'items': [], 'intraday_vetoed': [{'id': 'x'}]}), [])
        # a post of vetoed multi-day ideas only, as validate stores it (vetoed apart from items): the passes are recorded
        vetoed = analyst.validate('ideas', {'items': [dict(IDEA, risk_check={'verdict': 'veto', 'reason': 'no cause on file'})]})
        self.assertEqual((vetoed['items'], len(vetoed['vetoed'])), ([], 1))
        self.assertEqual(analyst.pass_warnings('ideas', vetoed), [])
        self.assertEqual(analyst.pass_warnings('ideas', {'items': [dict(IDEA)]}), [])
        self.assertEqual(analyst.pass_warnings('brief', {}), [])


if __name__ == '__main__':
    unittest.main()
