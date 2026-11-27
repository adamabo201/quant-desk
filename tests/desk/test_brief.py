import json
import os
import sys
import tempfile
import threading
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import anthropic
import httpx2

from lab.desk import brief

INTEL = {'session': 'regular', 'sentiment': 'Risk-on',
         'overview': {'groups': [{'name': 'US indices', 'rows': [{'label': 'S&P 500', 'change_pct': 0.8}, {'label': 'Nasdaq 100', 'change_pct': 1.2}]},
                                 {'name': 'Rates & credit', 'rows': [{'label': 'Treasuries 20y+', 'change_pct': -1.1}]},
                                 {'name': 'Sectors', 'rows': [{'label': 'Technology', 'change_pct': 1.5}, {'label': 'Utilities', 'change_pct': -0.9}]}]},
         'standouts': [{'symbol': 'META', 'change_pct': 4.5, 'volume_pace': 2.1, 'held': False, 'headline': 'Meta beats'}],
         'news': [{'headline': 'Acme raises guidance', 'symbols': ['ACME'], 'category': 'guidance', 'importance': 3, 'url': 'https://x'},
                  {'headline': 'Minor note', 'symbols': ['X'], 'importance': 1}],
         'calendar': [{'label': 'CPI', 'at': '2026-10-14T12:30:00Z', 'central': 'Above 0.5%'}]}
ACCOUNT = {'account': {'equity': 100000, 'dayChangeUSD': 50}, 'positions': [
    {'symbol': 'SPY', 'side': 'long', 'unrealized_intraday_pl': 12.5, 'unrealized_pl': 20.0},
    {'symbol': 'TLT', 'side': 'short', 'unrealized_intraday_pl': 30.0, 'unrealized_pl': 30.0}]}
KALSHI = {'balance': {'total_usd': 918}, 'positions': [{'pnl': 1.5}], 'resting_orders': []}


class Brief(unittest.TestCase):
    def test_an_unknown_tape_without_a_mood_reads_unknown(self):
        # #2072: a stalled read leaves the tape Unknown; the brief said the read's stale label (here Risk-on) or 'Mixed'
        for label in ('risk-on', None):
            f = brief.facts({**INTEL, 'sentiment': 'Unknown'}, ACCOUNT, KALSHI, [], [])
            f['market_read'] = {'regime': {'label': label}}
            self.assertEqual(brief.compose(f)['sentiment'], 'Unknown', label)
        f['market_read'] = {'sentiment': {'stocks': {'mood': 'Cautious'}}}   # a known mood still leads
        self.assertEqual(brief.compose(f)['sentiment'], 'Cautious')
        self.assertEqual(brief.compose(brief.facts(INTEL, ACCOUNT, KALSHI, [], []))['sentiment'], 'Risk-on')
        self.assertIn('Unknown', brief.SCHEMA['properties']['sentiment']['enum'])

    def test_facts_keep_only_important_news_and_number_them(self):
        f = brief.facts(INTEL, ACCOUNT, KALSHI, [{'kind': 'trade', 'message': 'bought'}], [])
        self.assertEqual([s['n'] for s in f['headlines']], [1])
        self.assertEqual(f['our_book']['alpaca']['biggest_today'][0]['symbol'], 'TLT')  # biggest mover first
        self.assertEqual(f['cross_asset']['US indices']['S&P 500'], 0.8)

    def test_data_brief_without_a_key(self):
        with patch.dict('os.environ', {}, clear=False):
            import os
            os.environ.pop('ANTHROPIC_API_KEY', None)
            out = brief.refresh(INTEL, ACCOUNT, KALSHI, [], [], True)
        self.assertEqual(out['source'], 'data')
        self.assertIn('S&P 500 +0.8%', out['headline'])
        self.assertEqual(out['points'][-1]['refs'], [1])  # headlines are cited by number
        self.assertIn('TLT +30.00', out['our_book'])
        self.assertEqual(out['watch'][0]['what'], 'CPI')
        self.assertEqual(out['sources'][0]['headline'], 'Acme raises guidance')

    def test_the_data_brief_says_when_the_alpaca_read_failed(self):
        # Production, nightly from 02:40 to 04:52 UTC on 2026-10-20 and 2026-10-21: the account job served a failed
        # read (null figures with the error, #129) and every brief raised TypeError formatting the null P&L.
        failed = {'account': {'error': 'Alpaca account read failed: HTTP 503', 'failed_at': '2026-10-21T02:40:00+00:00'},
                  'positions': []}
        with patch.dict('os.environ', {}, clear=False):
            os.environ.pop('ANTHROPIC_API_KEY', None)
            out = brief.refresh(INTEL, failed, KALSHI, [], [], True)
        self.assertEqual(out['source'], 'data')
        self.assertTrue(out['our_book'].startswith('Alpaca: account read failed; positions unknown. Kalshi demo: 1 positions'), out['our_book'])
        # an intraday move against a lean without a percentage is left out rather than formatted
        lean = lambda asset, pct: {'asset': asset, 'symbol': asset, 'direction': 'up', 'confidence': 'high', 'bot': {},
                                   'signal_session': '2026-10-20', 'today_pct': pct, 'today_basis': 'intraday',
                                   'today_against': True, 'today_metric': {'status': 'ok'}}
        f = brief.facts(INTEL, failed, KALSHI, [], [], {'today': {'leanings': [lean('SPY', None), lean('QQQ', -0.4)]}})
        f['market_read']['leanings'][0]['intraday'] = {'against_lean': True, 'today_pct': None}
        leans = next(p['detail'] for p in brief.compose(f)['points'] if p['title'] == "Bot's trend leanings")
        self.assertTrue(leans.endswith('Intraday, not a signal: QQQ -0.4% against its up lean.'), leans)

    def test_data_brief_watch_line_for_a_release_kalshi_does_not_price(self):
        # lab.desk.intel.calendar serves official releases (PPI, FOMC minutes) that no Kalshi market prices: central is None
        intel = {**INTEL, 'calendar': INTEL['calendar'] + [{'label': 'PPI', 'at': '2026-10-15T12:30:00Z', 'central': None}]}
        with patch.dict('os.environ', {}, clear=False):
            os.environ.pop('ANTHROPIC_API_KEY', None)
            out = brief.refresh(intel, ACCOUNT, KALSHI, [], [], True)
        self.assertEqual([(w['what'], w['why']) for w in out['watch']],
                         [('CPI', "Kalshi's central estimate: Above 0.5%"), ('PPI', 'Scheduled release; no Kalshi market prices it')])

    def test_data_brief_says_why_a_standout_has_no_headline(self):
        # lab.desk.intel.standouts refuses a headline that does not explain the move: the brief says what happened instead of
        # "no company headline found" (a headline was found and refused, or the news could not be read)
        rows = [{'symbol': 'LLY', 'change_pct': 2.7, 'headline': None, 'story_status': 'no causal headline found'},
                {'symbol': 'CAT', 'change_pct': -5.8, 'headline': None, 'story_status': 'news unavailable'},
                {'symbol': 'MU', 'change_pct': 4.0, 'headline': 'Micron Shares Jump', 'story_status': 'causal headline'},
                {'symbol': 'OLD', 'change_pct': 3.0, 'headline': None}]  # a snapshot from before story_status
        with patch.dict('os.environ', {}, clear=False):
            os.environ.pop('ANTHROPIC_API_KEY', None)
            out = brief.refresh({**INTEL, 'standouts': rows}, ACCOUNT, KALSHI, [], [], True)
        self.assertEqual([(s['symbol'], s['why'].split(' ', 1)[1]) for s in out['standouts']],
                         [('LLY', '(no causal headline found)'), ('CAT', '(news unavailable)'), ('MU', 'Micron Shares Jump'),
                          ('OLD', '(no company headline found)')])
        facts = brief.facts({**INTEL, 'standouts': rows}, ACCOUNT, KALSHI, [], [])
        self.assertEqual([s.get('story_status') for s in facts['standouts']],
                         ['no causal headline found', 'news unavailable', 'causal headline', None])

    def test_data_brief_uses_the_market_read(self):
        read = {'regime': {'label': 'risk-off', 'score': -40, 'components': [
                    {'key': 'credit', 'name': 'Credit (HYG vs IEF)', 'read': 'risk-off', 'why': 'HYG lagged IEF by 2.0% over 20 days'},
                    {'key': 'oil', 'name': 'Crude oil (USO)', 'read': 'neutral', 'why': 'USO +3%'}]},
                'gauges': {'vix': {'level': 24.5, 'change': 2.1, 'pct_1y': 0.9, 'curve': 'backwardation', 'as_of': 'x'},
                           'fear_greed': {'stocks': {'value': 20, 'label': 'Extreme Fear'}, 'crypto': None}},
                'today': {'leanings': [{'asset': 'SPY', 'direction': 'down', 'confidence': 'medium', 'bot': {}},
                                       {'asset': 'GLD', 'direction': 'up', 'confidence': 'high', 'bot': {}}],
                          'bot_plan': [{'venue': 'alpaca', 'action': 'sell 3', 'symbol': 'SPY', 'why': 'w', 'when': 'Mon 09:30 ET open'},
                                       {'venue': 'kalshi_demo', 'action': 'trade signals', 'symbol': 'AI forecasts', 'why': 'w', 'when': 'x'}]}}
        with patch.dict('os.environ', {}, clear=False):
            import os
            os.environ.pop('ANTHROPIC_API_KEY', None)
            out = brief.refresh({**INTEL, 'sentiment': 'Unknown'}, ACCOUNT, KALSHI, [], [], True, market_read=read)
        self.assertTrue(out['headline'].startswith('Risk-off (-40): S&P 500 +0.8%'))
        self.assertEqual(out['sentiment'], 'Unknown')  # #2072: the read's regime never stands in for an Unknown tape
        self.assertEqual(out['points'][0]['title'], 'Regime')
        self.assertIn('VIX 24.5, curve in backwardation', out['points'][0]['detail'])
        self.assertIn('HYG lagged IEF', out['points'][0]['detail'])
        self.assertNotIn('USO', out['points'][0]['detail'])  # neutral components are not news
        self.assertEqual(out['points'][1]['detail'], 'up: GLD; down: SPY.')
        self.assertIn('Planned: sell 3 SPY (Mon 09:30 ET open).', out['our_book'])
        f = brief.facts(INTEL, ACCOUNT, KALSHI, [], [], read)
        self.assertEqual(f['market_read']['vix']['level'], 24.5)
        self.assertIsNone(brief.facts(INTEL, ACCOUNT, KALSHI, [], [])['market_read'])

    def test_the_data_brief_cites_only_counted_components_and_labels_a_stale_vix(self):
        # #503 QA (R1): a component left out of the score (stale) is not a driver, and a VIX that is not current is quoted
        # with its status and date, never as today's
        read = {'regime': {'label': 'risk-off', 'score': -40, 'components': [
                    {'key': 'credit', 'name': 'Credit (HYG vs IEF)', 'read': 'risk-off', 'why': 'HYG lagged IEF by 2.0% over 20 days',
                     'in_score': False},
                    {'key': 'breadth', 'name': 'Breadth (equal-weight RSP vs SPY)', 'read': 'risk-off', 'why': 'RSP lagged SPY by 1.1%',
                     'in_score': True}]},
                'gauges': {'vix': {'level': 24.5, 'change': 2.1, 'pct_1y': 0.9, 'curve': 'backwardation', 'as_of': '2026-09-24 close',
                                   'freshness': {'status': 'stale'}},
                           'fear_greed': {'stocks': {'value': 20, 'label': 'Extreme Fear', 'freshness': {'status': 'ok'}}}}}
        f = brief.facts(INTEL, ACCOUNT, KALSHI, [], [], read)
        self.assertEqual((f['market_read']['vix']['status'], f['market_read']['fear_greed']['stocks']['status']), ('stale', 'ok'))
        detail = brief.compose(f)['points'][0]['detail']
        self.assertIn('RSP lagged SPY', detail)
        self.assertNotIn('HYG', detail)
        self.assertIn('VIX 24.5 (stale, as of 2026-09-24 close)', detail)
        self.assertNotIn('curve in', detail)
        # end to end from the market read: IEF stopped, so credit is left out of the score and out of the brief
        from lab.desk import regime
        from tests.desk.test_regime import ACCOUNT as R_ACCOUNT, CARDS, HEDGE, INTEL as R_INTEL, NOW, PLAN, RULES, cut, inputs, market
        bars = market(up=True)
        bars['IEF'] = cut(bars['IEF'], '2026-09-10')
        with patch.object(regime, 'rules', return_value=RULES):
            r = regime.build(R_INTEL, R_ACCOUNT, PLAN, {}, HEDGE, CARDS, inputs={**inputs(), 'bars': bars}, now=NOW)
        detail = brief.compose(brief.facts(INTEL, ACCOUNT, KALSHI, [], [], r))['points'][0]['detail']
        self.assertNotIn('HYG', detail)
        self.assertIn('VIX 16.0, curve in contango', detail)  # the current VIX is quoted as before

    def test_the_brief_quotes_signals_on_completed_closes_and_labels_intraday_moves(self):
        # #7: leanings as lab.desk.regime serves them mid-session: the signal is Thursday's completed closes; SPY's -3.1% today
        # (against its up lean) and GLD's +0.2% are the unfinished session's moves
        lean = lambda asset, d, pct, against: {'asset': asset, 'symbol': asset, 'direction': d, 'confidence': 'high', 'bot': {},
                                               'signal_session': '2026-09-24', 'today_pct': pct, 'today_basis': 'intraday',
                                               'today_against': against, 'today_metric': {'status': 'ok'}}
        read = {'today': {'leanings': [lean('SPY', 'up', -3.1, True), lean('GLD', 'down', 0.2, False),
                                       {**lean('BTC', 'up', -1.0, False), 'symbol': 'BTC/USD'}]}}
        f = brief.facts(INTEL, ACCOUNT, KALSHI, [], [], read)
        spy = f['market_read']['leanings'][0]
        self.assertEqual((spy['direction'], spy['signal_session'], spy['asset_class']), ('up', '2026-09-24', 'etf'))
        self.assertEqual(f['market_read']['leanings'][2]['asset_class'], 'crypto')
        self.assertEqual(spy['intraday'], {'today_pct': -3.1, 'against_lean': True, 'note': 'unfinished session; not part of the signal'})
        detail = next(p['detail'] for p in brief.compose(f)['points'] if p['title'] == "Bot's trend leanings")
        self.assertEqual(detail, 'On completed daily closes through 2026-09-24: up: SPY, BTC; down: GLD. '
                                 'Intraday, not a signal: SPY -3.1% against its up lean.')
        # #392 review: a print outside regular hours (IEX post-market) is named apart too, never as intraday or the signal
        read['today']['leanings'][1].update(today_pct=1.2, today_basis='extended', today_against=True)
        read['today']['leanings'][2].update(today_basis='session')
        f = brief.facts(INTEL, ACCOUNT, KALSHI, [], [], read)
        gld, btc = f['market_read']['leanings'][1], f['market_read']['leanings'][2]
        self.assertEqual(gld['extended'], {'today_pct': 1.2, 'against_lean': True, 'note': 'printed outside regular hours; not part of the signal'})
        self.assertNotIn('intraday', gld)
        self.assertEqual([k for k in ('intraday', 'extended') if k in btc], [])  # a completed session's move is part of the signal
        detail = next(p['detail'] for p in brief.compose(f)['points'] if p['title'] == "Bot's trend leanings")
        self.assertTrue(detail.endswith('Intraday, not a signal: SPY -3.1% against its up lean. '
                                        'Outside regular hours, not a signal: GLD +1.2% against its down lean.'), detail)
        self.assertIn('never the bot', brief.SYSTEM)  # the model is told the same
        # #392 review round 3: a move whose today_metric is not ok (a snapshot the cache kept serving) is not the latest
        # move, whatever its basis: it leaves the facts and the brief's text
        read['today']['leanings'][0]['today_metric'] = {'status': 'stale'}
        read['today']['leanings'][1]['today_metric'] = {'status': 'stale'}
        f = brief.facts(INTEL, ACCOUNT, KALSHI, [], [], read)
        spy, gld = f['market_read']['leanings'][:2]
        self.assertEqual([k for x in (spy, gld) for k in ('intraday', 'extended') if k in x], [])
        detail = next(p['detail'] for p in brief.compose(f)['points'] if p['title'] == "Bot's trend leanings")
        self.assertEqual(detail, 'On completed daily closes through 2026-09-24: up: SPY, BTC; down: GLD.')

    def test_the_brief_names_each_asset_class_session(self):
        # #392 review: on a Monday the ETFs' signal is through Friday (NYSE) and crypto's through Sunday (UTC days); one
        # list of dates ("last session 2026-09-25, 2026-09-27") did not say which is whose
        lean = lambda asset, symbol, d, day: {'asset': asset, 'symbol': symbol, 'direction': d, 'confidence': 'medium',
                                              'bot': {}, 'signal_session': day}
        rows = [lean('SPY', 'SPY', 'up', '2026-09-25'), lean('GLD', 'GLD', 'down', '2026-09-25'),
                lean('BTC', 'BTC/USD', 'up', '2026-09-27'), lean('ETH', 'ETH/USD', 'flat', '2026-09-27')]
        detail = lambda rows: next(p['detail'] for p in brief.compose(brief.facts(INTEL, ACCOUNT, KALSHI, [], [], {'today': {'leanings': rows}}))['points']
                                   if p['title'] == "Bot's trend leanings")
        self.assertEqual(detail(rows), 'On completed daily closes (ETFs through 2026-09-25; crypto through 2026-09-27): '
                                       'up: SPY, BTC; down: GLD; no side: ETH.')
        # an ETF whose bars stopped a session early is named with its own session; the rest of its class keeps the label
        uso = lean('USO', 'USO', 'down', '2026-09-24')
        self.assertEqual(detail(rows + [uso]), 'On completed daily closes (SPY, GLD through 2026-09-25; USO through 2026-09-24; '
                                               'crypto through 2026-09-27): up: SPY, BTC; down: GLD, USO; no side: ETH.')
        # one shared session (a Saturday: Friday's NYSE close and Friday's UTC day) is one date
        self.assertEqual(detail([{**x, 'signal_session': '2026-09-25'} for x in rows]),
                         'On completed daily closes through 2026-09-25: up: SPY, BTC; down: GLD; no side: ETH.')
        # a leaning without a symbol (no class) is named with its session
        self.assertEqual(detail([rows[0], {**rows[2], 'symbol': None}]),
                         'On completed daily closes (ETFs through 2026-09-25; BTC through 2026-09-27): up: SPY, BTC.')
        self.assertIn('name each one', brief.SYSTEM)  # the model is told to do the same


class PlanClause707(unittest.TestCase):
    """#707 (review of #704, finding 3): the data brief said 'No Alpaca orders planned: the sleeves are on target.'
    whenever the plan rows had no order, also without a preview, with a sleeve waiting for its rebalance or with a
    skipped sleeve. It now states the plan by the read's own plan clause (``regime.plan_clause``, the summary's rule)."""

    def our_book(self, plan, account=None, now=None):
        from lab.desk import regime
        from tests.desk.test_regime import RULES
        from tests.desk.test_regime_answers import NOW, QUIET, basket_account
        with patch.object(regime, 'rules', return_value=RULES), patch.dict(os.environ, QUIET):
            read = regime.build({}, basket_account() if account is None else account, plan, {}, {}, {}, offline=True,
                                now=now or NOW)
        return brief.compose(brief.facts({}, {}, {}, [], [], read))['our_book'], read

    def test_without_a_preview_the_orders_are_unknown_not_none(self):
        # the critic's reproduction: stop rows in the account and no preview
        text, read = self.our_book(None)
        self.assertTrue(read['today']['bot_plan'])  # the basket's stop rows
        self.assertIn('Next-session preview unavailable.', text)
        self.assertNotIn('on target', text)
        self.assertNotIn('No Alpaca orders planned', text)
        self.assertIn('Next-session preview unavailable', read['today']['summary'])  # the two served texts agree

    def test_a_pending_exit_a_skipped_sleeve_and_a_settled_book(self):
        from tests.desk.test_regime_answers import PREVIEW, US_HOLD, VNQ_EXPLAIN, review_preview
        waiting, _ = self.our_book({**PREVIEW, 'crypto': {}}, US_HOLD)
        self.assertIn('No Alpaca orders planned; VNQ held against its trend signal until the rebalance (~Oct 30).', waiting)
        self.assertNotIn('on target', waiting)
        stale = review_preview(btc=None)
        stale['crypto'] = {}
        stale['sleeves']['etf-sma-trend'] = {'skipped': 'stale_data', 'symbols': ['VNQ']}
        skipped, _ = self.our_book(stale, US_HOLD)
        self.assertIn('No Alpaca orders planned; etf-sma-trend not planned (stale data).', skipped)
        self.assertNotIn('on target', skipped)
        settled = {**PREVIEW, 'crypto': {}, 'sleeves': {'etf-sma-trend': {**PREVIEW['sleeves']['etf-sma-trend'], 'explain': {
            'VNQ': {**VNQ_EXPLAIN, 'pending': None}}}}}
        on_target, read = self.our_book(settled, US_HOLD)
        self.assertIn('No Alpaca orders planned (the sleeves are on target).', on_target)
        self.assertEqual(brief.facts({}, {}, {}, [], [], read)['market_read']['plan_clause'],
                         'no Alpaca orders planned (the sleeves are on target)')

    def test_orders_are_named_by_session_with_each_ones_time(self):
        from tests.desk.test_regime_answers import NOW_1440, PLAN_1440, account_1440
        text, _ = self.our_book(PLAN_1440, account_1440(), NOW_1440)
        # critic round 4, rank 14: in time order, the Oct 9 00:10 UTC session before Friday's 10:00 ET open
        self.assertIn('Next orders 00:10 UTC: 8 sells, 2 buys (provisional) · Fri 10:00 ET: sell 18 VNQ (provisional).', text)
        self.assertNotIn('tomorrow 10:00 ET', text)

    def test_a_read_without_the_plan_clause_never_claims_on_target(self):
        read = {'today': {'bot_plan': [{'venue': 'alpaca', 'action': 'stops', 'symbol': '24 coins', 'why': 'w', 'when': 'x'}]}}
        text = brief.compose(brief.facts(INTEL, ACCOUNT, KALSHI, [], [], read))['our_book']
        self.assertIn('The read serves no next-session plan status, so the next orders are unknown.', text)
        self.assertNotIn('on target', text)
        self.assertIn('plan_clause', brief.SYSTEM)  # the model is told the same rule



# ------------------------------------------------------------------ #370: the paid path's bounds, with a fake client

T0 = datetime(2026, 9, 28, 14, 0, tzinfo=timezone.utc)  # a Monday, 10:00 ET: US markets open
BODY = {'headline': 'H', 'sentiment': 'Mixed', 'points': [{'title': 't', 'detail': 'd', 'refs': [1]}], 'standouts': [],
        'our_book': 'B', 'watch': []}
KEY = 'sk-ant-api03-SENTINEL-never-shown-0000'
ON = {'BRIEF_AI': 'on', 'ANTHROPIC_API_KEY': KEY, 'BRIEF_AI_DAILY_USD': '2', 'BRIEF_AI_MONTHLY_USD': '20'}
REAL_MAKE_CLIENT = brief._make_client
BAD_CACHED_BRIEFS = {
    'parser depth': '{"source":"claude","nested":' + '[' * 10_000 + '0' + ']' * 10_000 + '}',
    'malformed JSON': '{"source":"claude",', 'array': '[]', 'null': 'null', 'scalar': '42',
}


def nested_ledger():
    """A writer-produced completed receipt with usage, followed by an in-flight receipt and a budget block."""
    led = brief._empty_ledger()
    rid = brief._reserve(led, T0, 0.2, 5000)
    brief._close(led, rid, T0, 'ok', None, {'input': 10, 'output': 5, 'cache_read': 0, 'cache_write': 0}, brief.ALLOWED_MODEL)
    brief._reserve(led, T0, 0.2, 5000)
    brief._block(led, T0, 'fixture budget block')
    return led


REQUIRED_NESTED_FIELDS = (
    ('days', '2026-09-28', 'usd'), ('days', '2026-09-28', 'attempts'),
    ('receipts', 1, 'id'), ('receipts', 1, 'status'), ('receipts', 1, 'day'), ('receipts', 1, 'reserved_usd'),
    ('in_flight', 'id'), ('in_flight', 'started_at'), ('blocked', 'until'),
    *(('receipts', 0, 'usage', key) for key in ('input', 'output', 'cache_read', 'cache_write')),
)


def delete_field(doc, path):
    target = doc
    for key in path[:-1]:
        target = target[key]
    del target[path[-1]]


def answer(body=BODY, model='claude-opus-5', stop='end_turn', usage=(3000, 800, 0, 0), text=None):
    """A Messages API response as the SDK returns it (only the fields the brief reads)."""
    u = None if usage is None else SimpleNamespace(input_tokens=usage[0], output_tokens=usage[1],
                                                   cache_read_input_tokens=usage[2], cache_creation_input_tokens=usage[3])
    return SimpleNamespace(model=model, stop_reason=stop, usage=u,
                           content=[SimpleNamespace(type='text', text=json.dumps(body) if text is None else text)])


class FakeClient:
    """Stands in for anthropic.Anthropic: records each request, then answers, raises or blocks as told. No network."""

    def __init__(self, reply=None, gate: threading.Event | None = None):
        self.calls, self.reply, self.gate = [], reply or (lambda kw: answer()), gate
        self.messages = self

    def create(self, **kwargs):
        self.calls.append(kwargs)
        if self.gate is not None:
            self.gate.wait(20)
        out = self.reply(kwargs)
        if isinstance(out, BaseException):
            raise out
        return out


def timeout_error():
    return anthropic.APITimeoutError(request=httpx2.Request('POST', 'https://api.anthropic.com/v1/messages'))


class PaidBrief(unittest.TestCase):
    """Synthetic fixtures (#370): the key alone never pays; one bounded request per attempt; timeouts, failures,
    restarts, repeated triggers and a depleted allowance never make a second paid request nor hold up the caller."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.now = T0
        clean = {k: v for k, v in os.environ.items() if not k.startswith('BRIEF_') and k != 'ANTHROPIC_API_KEY'}
        for p in (patch.dict('os.environ', clean, clear=True),
                  patch.object(brief, 'STATE', Path(self.tmp.name) / 'brief.json'),
                  patch.object(brief, '_utcnow', side_effect=lambda: self.now),
                  patch.dict(brief._WORKER, thread=None, id=None),
                  patch.object(brief, '_make_client', side_effect=AssertionError('a test must inject its client'))):
            p.start()
            self.addCleanup(p.stop)
        self.gates: list[threading.Event] = []
        self.threads: list[threading.Thread] = []
        self.addCleanup(self.drain)  # runs first: release blocked fakes and let their threads finish

    def drain(self):
        for g in self.gates:
            g.set()
        for t in self.threads + [brief._WORKER['thread']]:
            if t is not None:
                t.join(10)

    def refresh(self, client, market_open=True, wait=5.0, **env):
        with patch.dict('os.environ', {**ON, **env}):
            out = brief.refresh(INTEL, ACCOUNT, KALSHI, [], [], market_open, client=client, wait=wait)
        if brief._WORKER['thread'] is not None and brief._WORKER['thread'] not in self.threads:
            self.threads.append(brief._WORKER['thread'])
        return out

    def at(self, **delta):
        self.now = T0 + timedelta(**delta)

    def ledger(self) -> dict:
        return json.loads(brief.ledger_path().read_text())

    def restart(self):
        """A new process: nothing in memory survives; the volume (brief.json, brief_ai.json) does."""
        brief._WORKER.update(thread=None, id=None)

    def worst_case(self):
        f = brief.facts(INTEL, ACCOUNT, KALSHI, [], [], None)
        return brief.worst_case_usd(brief.request_bytes(brief.user_content(f)))

    def test_the_key_alone_never_pays_and_the_data_brief_says_so(self):
        client = FakeClient()
        cases = [({'BRIEF_AI': ''}, 'off'), ({'BRIEF_AI': '1'}, 'off'), ({'BRIEF_AI': 'true'}, 'off'),
                 ({'BRIEF_AI_DAILY_USD': ''}, 'allowance_unknown'), ({'BRIEF_AI_MONTHLY_USD': 'nan'}, 'allowance_unknown'),
                 ({'BRIEF_AI_DAILY_USD': '-1'}, 'allowance_unknown'), ({'BRIEF_AI_MONTHLY_USD': 'lots'}, 'allowance_unknown'),
                 ({'BRIEF_AI_DAILY_USD': 'inf'}, 'allowance_unknown'), ({'ANTHROPIC_API_KEY': ''}, 'no_key'),
                 ({'BRIEF_MODEL': 'claude-sonnet-5'}, 'model_not_allowed'), ({'BRIEF_MODEL': 'claude-opus-5-5'}, 'model_not_allowed')]
        brief.STATE.write_text(json.dumps({**BODY, 'at': brief._iso(T0), 'source': 'claude', 'model': 'claude-opus-5'}))
        for env, state in cases:
            with self.subTest(env=env):
                out = self.refresh(client, **env)
                self.assertEqual((out['source'], out['label'], out['ai']['state'], out['ai']['enabled']),
                                 ('data', brief.DATA_LABEL, state, False))
                self.assertEqual(out['ai']['reason'], brief.REASONS[state])
                self.assertIn('S&P 500 +0.8%', out['headline'])  # the deterministic brief stays useful
        self.assertEqual(client.calls, [])
        self.assertFalse(brief.ledger_path().exists())  # nothing reserved, nothing written
        with patch.dict('os.environ', {**ON, 'BRIEF_MODEL': 'claude-opus-5'}):
            self.assertEqual((brief.config()['enabled'], brief.config()['state']), (True, 'enabled'))  # naming the one model is fine

    def test_one_bounded_request_to_the_one_model_and_its_priced_receipt(self):
        client = FakeClient()
        out = self.refresh(client)
        self.assertEqual((out['source'], out['label'], out['headline'], out['model'], out['ai']['state']),
                         ('claude', brief.AI_LABEL, 'H', 'claude-opus-5', 'written'))
        self.assertEqual(len(client.calls), 1)
        kw = client.calls[0]
        self.assertEqual((kw['model'], kw['max_tokens'], kw['output_config']['format']['type']),
                         ('claude-opus-5', brief.MAX_OUTPUT_TOKENS, 'json_schema'))
        self.assertFalse({'fallbacks', 'betas', 'extra_body', 'extra_headers'} & set(kw))  # no silent fallback
        self.assertLessEqual(len(kw['messages'][0]['content'].encode()), brief.MAX_INPUT_BYTES)
        led = self.ledger()
        r = led['receipts'][-1]
        priced = (3000 * 5.00 + 800 * 25.00) / 1e6
        self.assertEqual((r['status'], r['usage_known'], r['usage']), ('ok', True, {'input': 3000, 'output': 800, 'cache_read': 0, 'cache_write': 0}))
        self.assertAlmostEqual(r['priced_usd'], priced)
        self.assertAlmostEqual(r['charged_usd'], priced)
        self.assertAlmostEqual(r['reserved_usd'], self.worst_case())
        self.assertAlmostEqual(led['days']['2026-09-28']['usd'], priced)  # the reservation became the priced cost
        self.assertEqual((led['in_flight'], led['cooldown_until'], led['days']['2026-09-28']['attempts']), (None, None, 1))
        self.assertAlmostEqual(out['ai']['today_usd'], round(priced, 4))
        self.assertEqual(brief.load()['source'], 'claude')

    def test_the_sdk_client_has_the_timeout_and_no_retries_and_is_never_handed_the_key(self):
        with patch.object(anthropic, 'Anthropic') as make:
            REAL_MAKE_CLIENT()
        kwargs = make.call_args.kwargs
        self.assertEqual((kwargs['max_retries'], kwargs['timeout'].read, kwargs['timeout'].connect),
                         (0, brief.TIMEOUT_SECONDS, brief.CONNECT_TIMEOUT_SECONDS))
        self.assertFalse({'api_key', 'auth_token'} & set(kwargs))  # the SDK reads the key itself

    def test_repeated_triggers_and_restarts_make_one_request_per_cadence(self):
        client = FakeClient()
        self.refresh(client)
        for minutes in (0, 0, 5, 10, 15, 29):
            self.at(minutes=minutes)
            self.restart()
            out = self.refresh(client)
            self.assertEqual((out['ai']['state'], out['source']), ('waiting', 'claude'))  # the recent AI brief is served
        brief.STATE.unlink()  # a lost brief.json does not reopen the throttle: the ledger keeps the last attempt
        self.at(minutes=20)
        self.assertEqual(self.refresh(client)['ai']['state'], 'waiting')
        self.assertEqual(len(client.calls), 1)
        self.at(minutes=30)
        self.assertEqual(self.refresh(client)['ai']['state'], 'written')
        self.at(minutes=30 + 89)  # markets closed: every 90 minutes
        self.assertEqual(self.refresh(client, market_open=False)['ai']['state'], 'waiting')
        self.at(minutes=30 + 90)
        self.refresh(client, market_open=False)
        self.assertEqual(len(client.calls), 3)
        self.assertEqual(self.ledger()['days']['2026-09-28']['attempts'], 3)

    def test_a_timeout_charges_the_worst_case_and_backs_off(self):
        client = FakeClient(lambda kw: timeout_error())
        out = self.refresh(client)
        self.assertEqual((out['source'], out['label'], out['ai']['state']), ('data', brief.DATA_LABEL, 'failed'))
        led = self.ledger()
        r = led['receipts'][-1]
        self.assertEqual((r['status'], r['usage_known'], r['priced_usd']), ('failed', False, None))
        self.assertIn('APITimeoutError', r['error'])
        self.assertAlmostEqual(r['charged_usd'], self.worst_case())  # usage unknown: the worst case stays charged
        self.assertAlmostEqual(led['days']['2026-09-28']['usd'], self.worst_case())
        self.assertEqual((led['days']['2026-09-28']['unknown_usage'], led['cooldown_until']), (1, brief._iso(T0 + timedelta(minutes=60))))
        self.assertIsNone(led['blocked'])  # no response came back: a cooldown, not the month's block
        for minutes in range(5, 60, 5):  # the scheduler triggers every 5 minutes; the cooldown holds them all
            self.at(minutes=minutes)
            self.assertEqual(self.refresh(client)['ai']['state'], 'cooldown')
        self.assertEqual(len(client.calls), 1)
        self.at(minutes=60)
        self.refresh(client)
        self.assertEqual(self.ledger()['cooldown_until'], brief._iso(T0 + timedelta(minutes=180)))  # doubled
        self.at(minutes=179)
        self.refresh(client)
        self.at(minutes=180)
        self.refresh(client)
        self.assertEqual(len(client.calls), 3)
        self.assertEqual(self.ledger()['consecutive_failures'], 3)
        # a success resets the backoff
        ok = FakeClient()
        self.at(minutes=180 + 240)
        self.assertEqual(self.refresh(ok)['ai']['state'], 'written')
        self.assertEqual((self.ledger()['consecutive_failures'], self.ledger()['cooldown_until']), (0, None))

    def test_an_answer_that_is_not_served_is_still_priced_and_cools_down(self):
        cases = {'refused': answer(stop='refusal', usage=(900, 5, 0, 0)),
                 'truncated': answer(stop='max_tokens', usage=(3000, 4000, 0, 0)),
                 'invalid_json': answer(text='{"headline": '),
                 'invalid_shape': answer(body={**BODY, 'extra': 1}),
                 'no_text': SimpleNamespace(model='claude-opus-5', stop_reason='end_turn', content=[],
                                            usage=SimpleNamespace(input_tokens=10, output_tokens=0)),
                 'output_too_large': answer(text='x' * (brief.MAX_OUTPUT_BYTES + 1))}
        for kind, response in cases.items():
            with self.subTest(kind=kind):
                brief.ledger_path().unlink(missing_ok=True)
                self.restart()
                client = FakeClient(lambda kw, r=response: r)
                out = self.refresh(client)
                self.assertEqual((out['source'], out['ai']['state']), ('data', 'failed'))
                r = self.ledger()['receipts'][-1]
                self.assertEqual((r['status'], r['usage_known']), ('failed', True))
                self.assertTrue(r['error'].startswith(f'AttemptFailed: {kind}'), r['error'])
                self.assertAlmostEqual(self.ledger()['days']['2026-09-28']['usd'], r['priced_usd'])
                self.assertIsNotNone(self.ledger()['cooldown_until'])
                self.assertIsNone(brief.load())  # nothing written, nothing served

    def test_another_models_answer_is_never_served_and_stops_paid_calls_for_the_month(self):
        client = FakeClient(lambda kw: answer(model='claude-sonnet-5'))
        out = self.refresh(client)
        self.assertEqual((out['source'], out['ai']['state']), ('data', 'failed'))
        led = self.ledger()
        self.assertEqual((led['receipts'][-1]['answered_by'], led['receipts'][-1]['usage_known']), ('claude-sonnet-5', False))
        self.assertAlmostEqual(led['days']['2026-09-28']['usd'], self.worst_case())  # its price is unknown: worst case kept
        self.assertEqual(led['blocked']['until'], '2026-10-01T00:00:00+00:00')
        for delta in ({'hours': 2}, {'days': 1}, {'days': 2, 'hours': 9, 'minutes': 59}):
            self.at(**delta)
            self.assertEqual(self.refresh(client)['ai']['state'], 'blocked')
        self.assertEqual(len(client.calls), 1)
        self.now = datetime(2026, 10, 1, tzinfo=timezone.utc)
        self.refresh(FakeClient())
        self.assertEqual(self.ledger()['receipts'][-1]['status'], 'ok')

    def test_a_slow_call_never_holds_the_caller_nor_starts_a_second(self):
        gate = threading.Event()
        self.gates.append(gate)
        client = FakeClient(gate=gate)
        started = time.monotonic()
        out = self.refresh(client, wait=0.2)
        self.assertLess(time.monotonic() - started, 2.0)
        self.assertEqual((out['source'], out['ai']['state']), ('data', 'in_flight'))
        for minutes in (0, 5, 30, 45, 120):  # past its cadence and deadline: this process's call is still running
            self.at(minutes=minutes)
            self.assertEqual(self.refresh(client, wait=0.05)['ai']['state'], 'in_flight')
        self.assertEqual(len(client.calls), 1)
        gate.set()  # the answer arrives on the attempt's own thread and is recorded there
        brief._WORKER['thread'].join(10)
        self.assertEqual((self.ledger()['receipts'][-1]['status'], self.ledger()['in_flight']), ('ok', None))
        self.assertEqual((brief.load()['source'], brief.load()['at']), ('claude', brief._iso(T0)))
        self.assertEqual(len(client.calls), 1)

    def test_a_restart_mid_call_is_abandoned_with_its_worst_case_kept(self):
        gate = threading.Event()
        self.gates.append(gate)
        dead = FakeClient(gate=gate)
        self.refresh(dead, wait=0.05)
        first = self.ledger()['in_flight']['id']
        self.restart()  # the process died mid-call; its thread stands for the lost request
        fresh = FakeClient()
        self.at(minutes=1)
        self.assertEqual(self.refresh(fresh)['ai']['state'], 'in_flight')  # it may still be running elsewhere
        self.at(seconds=brief.ATTEMPT_DEADLINE_SECONDS)
        out = self.refresh(fresh)
        self.assertEqual(out['ai']['state'], 'cooldown')
        led = self.ledger()
        r = next(x for x in led['receipts'] if x['id'] == first)
        self.assertEqual((r['status'], r['usage_known'], led['in_flight']), ('abandoned', False, None))
        self.assertAlmostEqual(led['days']['2026-09-28']['usd'], self.worst_case())
        self.assertEqual(fresh.calls, [])
        self.at(seconds=brief.ATTEMPT_DEADLINE_SECONDS, minutes=60)
        self.assertEqual(self.refresh(fresh)['ai']['state'], 'written')
        self.assertEqual(len(fresh.calls), 1)
        spent = self.ledger()['days']['2026-09-28']['usd']
        gate.set()  # the lost request's late answer: not served, not refunded
        self.threads[0].join(10)
        led = self.ledger()
        self.assertEqual(next(x for x in led['receipts'] if x['id'] == first)['status'], 'abandoned')
        self.assertEqual(led['days']['2026-09-28']['usd'], spent)

    def test_a_depleted_or_unknown_allowance_makes_no_request(self):
        client = FakeClient()
        wc = self.worst_case()
        out = self.refresh(client, BRIEF_AI_DAILY_USD=str(wc * 0.99))
        self.assertEqual((out['ai']['state'], out['source']), ('exhausted_daily', 'data'))
        self.assertAlmostEqual(out['ai']['next_attempt_reserve_usd'], round(wc, 4))
        # the caps are enforced from the priced usage: the first attempt fits, the second fits, the third does not
        priced = (3000 * 5.00 + 800 * 25.00) / 1e6
        cap = str(priced + wc + priced / 2)
        self.assertEqual(self.refresh(client, BRIEF_AI_DAILY_USD=cap)['ai']['state'], 'written')
        self.at(minutes=30)
        self.assertEqual(self.refresh(client, BRIEF_AI_DAILY_USD=cap)['ai']['state'], 'written')
        self.at(minutes=60)
        self.assertEqual(self.refresh(client, BRIEF_AI_DAILY_USD=cap)['ai']['state'], 'exhausted_daily')
        self.at(days=1)  # a new UTC day, same month
        self.assertEqual(self.refresh(client, BRIEF_AI_DAILY_USD=cap, BRIEF_AI_MONTHLY_USD=str(2 * priced + wc / 2))['ai']['state'],
                         'exhausted_monthly')
        self.assertEqual(len(client.calls), 2)
        # the attempt cap, whatever the money
        led = self.ledger()
        led['days']['2026-09-29'] = {'usd': 0.0, 'attempts': brief.MAX_ATTEMPTS_PER_DAY, 'failures': 0, 'unknown_usage': 0}
        brief.ledger_path().write_text(json.dumps(led))
        self.assertEqual(self.refresh(client, BRIEF_AI_DAILY_USD='100', BRIEF_AI_MONTHLY_USD='100')['ai']['state'], 'attempt_cap')
        # last month's spend is not this month's; this month's is (no receipts: #463 F3 reconciles this month's days
        # against them, and dropping 2026-09-28 under its receipts is the corruption F3 rejects)
        led['days'] = {'2026-08-31': {'usd': 500.0, 'attempts': 3}, '2026-09-01': {'usd': 19.99, 'attempts': 1}}
        led['receipts'] = []
        brief.ledger_path().write_text(json.dumps(led))
        self.assertEqual(self.refresh(client)['ai']['state'], 'exhausted_monthly')
        self.assertEqual(len(client.calls), 2)

    def test_a_priced_cost_above_its_reservation_blocks_paid_calls_until_the_next_month(self):
        # #433 review (M12): the spend backstop. Usage priced above the worst case reserved for it is charged in full and
        # no further paid request is made this UTC month, though the caps (2 and 20 USD) would still cover one
        client = FakeClient(lambda kw: answer(usage=(200_000, 4_000, 0, 0)))
        out = self.refresh(client)
        priced = (200_000 * 5.00 + 4_000 * 25.00) / 1e6  # 1.10 USD
        self.assertGreater(priced, self.worst_case())
        led = self.ledger()
        r = led['receipts'][-1]
        self.assertEqual((out['ai']['state'], r['status'], r['usage_known']), ('written', 'ok', True))
        self.assertAlmostEqual(r['charged_usd'], priced)
        self.assertAlmostEqual(led['days']['2026-09-28']['usd'], priced)  # the priced cost, not the smaller reservation
        self.assertEqual((led['blocked'] or {}).get('until'), '2026-10-01T00:00:00+00:00')
        self.assertIn('exceeded its reservation', led['blocked']['reason'])
        self.assertEqual(out['ai']['blocked'], led['blocked'])  # the served view says so
        for delta in ({'minutes': 30}, {'hours': 5}, {'days': 1}, {'days': 2, 'hours': 9, 'minutes': 59}):
            self.at(**delta)  # past every cadence, with room under both caps
            self.restart()
            self.assertEqual(self.refresh(client)['ai']['state'], 'blocked')
        self.assertEqual(len(client.calls), 1)
        self.now = datetime(2026, 10, 1, tzinfo=timezone.utc)  # the next UTC month lifts the block
        ok = FakeClient()
        self.assertEqual(self.refresh(ok)['ai']['state'], 'written')
        self.assertEqual(len(ok.calls), 1)

    def test_missing_or_malformed_usage_is_unknown_never_zero_and_blocks_paid_calls(self):
        # #433 review (M18): a response from the one model whose usage cannot be priced is charged its worst case, never
        # a zero or partial count, and stops paid calls until the next UTC month
        full = {'input_tokens': 3000, 'output_tokens': 800, 'cache_read_input_tokens': 0, 'cache_creation_input_tokens': 0}
        usage = lambda **kw: SimpleNamespace(**{**full, **kw})
        cases = {'no usage': None,
                 'input None': SimpleNamespace(input_tokens=None, output_tokens=800),
                 'input absent': SimpleNamespace(output_tokens=800),
                 'output None': usage(output_tokens=None),
                 'input float': usage(input_tokens=3000.0), 'output text': usage(output_tokens='800'),
                 'output bool': usage(output_tokens=True), 'input bool': usage(input_tokens=False),
                 'output negative': usage(output_tokens=-1), 'cache read negative': usage(cache_read_input_tokens=-5),
                 'input absurd': usage(input_tokens=10 ** 12),
                 'cache write absurd': usage(cache_creation_input_tokens=10 ** 9)}
        for name, u in cases.items():
            with self.subTest(name):
                brief.ledger_path().unlink(missing_ok=True)
                brief.STATE.unlink(missing_ok=True)
                self.restart()
                self.now = T0
                client = FakeClient(lambda kw, u=u: SimpleNamespace(**{**vars(answer()), 'usage': u}))
                out = self.refresh(client)
                self.assertEqual((out['source'], out['ai']['state']), ('claude', 'written'))  # a valid answer is served
                led = self.ledger()
                r = led['receipts'][-1]
                self.assertEqual((r['usage_known'], r['priced_usd'], r['usage']), (False, None, None))
                self.assertAlmostEqual(r['charged_usd'], self.worst_case())
                self.assertAlmostEqual(led['days']['2026-09-28']['usd'], self.worst_case())  # never zero, never partial
                self.assertEqual(out['ai']['unknown_usage_today'], 1)
                self.assertEqual((led['blocked'] or {}).get('until'), '2026-10-01T00:00:00+00:00')
                for delta in ({'minutes': 30}, {'days': 1}):
                    self.at(**delta)
                    self.assertEqual(self.refresh(client)['ai']['state'], 'blocked')
                self.assertEqual(len(client.calls), 1)
        top = brief.MAX_REPORTED_TOKENS  # the bound itself is a count; one more is not
        self.assertEqual(brief.priced_usd(brief._usage(answer(usage=(top, 0, 0, 0))), 'claude-opus-5'), top * 5.00 / 1e6)
        self.assertIsNone(brief._usage(answer(usage=(3000, 800, top + 1, 0))))

    def test_an_unreadable_ledger_disables_paid_calls_and_is_never_reset(self):
        client = FakeClient()
        today = {'usd': 0.5, 'attempts': 1, 'failures': 0, 'unknown_usage': 0}
        doc = lambda **kw: json.dumps({**brief._empty_ledger(), 'days': {'2026-09-28': today}, **kw})
        day = lambda **kw: {'2026-09-28': {**today, **kw}}
        texts = ['{not json', '[]', json.dumps({'version': 2, 'days': {}, 'receipts': []}),
                 '{"version": 1, "days": {"2026-09-28": {"usd": NaN, "attempts": 1}}, "receipts": []}',
                 json.dumps({'version': 1, 'days': {'2026-09-28': {'usd': '1', 'attempts': 1}}, 'receipts': []}),
                 # #433 review: values the writer never produces could lower the charged spend or lift a cooldown
                 doc(days=day(usd=-1000.0)), doc(days=day(usd=float('inf'))), doc(days=day(usd=1e9)),
                 doc(days=day(usd=True)), doc(days=day(attempts=-1)), doc(days=day(attempts=True)),
                 doc(days=day(attempts=1.5)), doc(days=day(attempts=10 ** 9)), doc(days=day(failures='2')),
                 doc(days=day(unknown_usage=-1)), doc(days={'28 Sep': today}), doc(days={'2026-9-28': today}),
                 doc(consecutive_failures=-1), doc(consecutive_failures='3'), doc(consecutive_failures=True),
                 doc(cooldown_until='garbage', consecutive_failures=3), doc(last_attempt_at=12345),
                 doc(blocked={'reason': 'r', 'until': 'soon'}), doc(blocked={'reason': 'r'}), doc(blocked='yes'),
                 doc(in_flight={'id': 'r1', 'started_at': 'garbage'}), doc(in_flight={'started_at': brief._iso(T0)}),
                 doc(receipts=[{'id': 'r1', 'status': 'in_flight', 'day': '2026-09-28', 'reserved_usd': -0.2}]),
                 doc(receipts=[{'id': 'r1', 'status': 'in_flight', 'day': None, 'reserved_usd': 0.2}]),
                 doc(receipts=['r1'])]
        for text in texts:
            with self.subTest(text=text):
                brief.ledger_path().write_text(text)
                out = self.refresh(client)
                self.assertEqual((out['ai']['state'], out['source']), ('ledger_unreadable', 'data'))
                self.assertEqual(brief.ledger_path().read_text(), text)
        self.assertEqual(client.calls, [])
        # the same document with the writer's own values is read and its spend carried on, not reset
        brief.ledger_path().write_text(doc(cooldown_until=brief._iso(T0 - timedelta(hours=1)), consecutive_failures=2,
                                           last_attempt_at=brief._iso(T0 - timedelta(hours=2)),
                                           blocked={'reason': 'r', 'until': brief._iso(T0 - timedelta(days=1))}))
        self.assertEqual(self.refresh(client)['ai']['state'], 'written')
        self.assertAlmostEqual(self.ledger()['days']['2026-09-28']['usd'], 0.5 + (3000 * 5.00 + 800 * 25.00) / 1e6)
        self.assertEqual(len(client.calls), 1)

    def test_receipts_and_daily_totals_are_bounded(self):
        led = brief._empty_ledger()
        led['receipts'] = [{'id': str(i), 'status': 'ok'} for i in range(200)]
        led['days'] = {(T0 - timedelta(days=i)).strftime('%Y-%m-%d'): {'usd': 0.01, 'attempts': 1} for i in range(1, 150)}
        brief.ledger_path().write_text(json.dumps(led))
        self.refresh(FakeClient())
        led = self.ledger()
        self.assertEqual(len(led['receipts']), brief.MAX_RECEIPTS)
        self.assertEqual(led['receipts'][-1]['status'], 'ok')
        self.assertEqual(len(led['days']), brief.KEEP_DAYS + 1)  # today and the KEEP_DAYS before it
        self.assertAlmostEqual(brief.spend(led, T0)['month_usd'], 27 * 0.01 + led['days']['2026-09-28']['usd'])

    def test_the_key_never_reaches_a_receipt_or_the_brief(self):
        out = self.refresh(FakeClient(lambda kw: RuntimeError(f'401 invalid x-api-key {KEY}')))
        self.assertEqual(out['ai']['last_attempt']['error'], 'RuntimeError: 401 invalid x-api-key [redacted]')
        self.assertNotIn(KEY, brief.ledger_path().read_text())
        self.assertNotIn(KEY, json.dumps(out))
        self.assertNotIn('ANTHROPIC_API_KEY', json.dumps(brief.config()))


class LedgerValidation(unittest.TestCase):
    """#449: corrupt persisted accounting disables paid work without resetting the ledger or losing the data brief."""
    setUp, drain, refresh = PaidBrief.setUp, PaidBrief.drain, PaidBrief.refresh

    def valid(self):
        led = brief._empty_ledger()
        brief._reserve(led, T0, 0.2, 5000)
        return led

    def assert_unreadable(self, led, **env):
        text = json.dumps(led)
        brief.ledger_path().write_text(text)
        client = FakeClient()
        out = self.refresh(client, **env)
        self.assertEqual((out['ai']['state'], out['source']), ('ledger_unreadable', 'data'))
        self.assertEqual(out['label'], brief.DATA_LABEL)
        self.assertIn('S&P 500 +0.8%', out['headline'])
        self.assertEqual(client.calls, [])
        self.assertEqual(brief.ledger_path().read_text(), text)

    def test_review_overflows_fail_closed_on_each_refresh_even_with_ai_off(self):
        cases = []
        led = self.valid()
        led['in_flight'] = None
        led['last_attempt_at'] = '9999-12-31T23:59:59+00:00'
        cases.append(led)
        led = self.valid()
        led['in_flight']['started_at'] = '9999-12-31T23:59:59+00:00'
        cases.append(led)
        led = self.valid()
        led['days']['2026-09-28']['usd'] = 10 ** 400
        cases.append(led)
        for i, led in enumerate(cases):
            for mode in ('on', 'off'):
                with self.subTest(case=i, mode=mode):
                    for _ in range(2):
                        self.assert_unreadable(led, BRIEF_AI=mode)

    def test_every_persisted_field_is_checked_before_it_is_used(self):
        cases = {
            ('version',): [True, 1.0], ('days',): [[]], ('receipts',): [{}],
            ('unknown_field',): [0], ('days', '2026-09-28', 'unknown_field'): [0],
            ('consecutive_failures',): [True, -1, '2', brief.LEDGER_MAX_COUNT + 1],
            ('last_attempt_at',): [[], '0001-01-01T00:00:00+23:00', '9999-12-31T23:59:59-23:00'],
            ('cooldown_until',): [False, '9999-12-31T23:59:59+00:00'],
            ('days', '2026-09-28', 'usd'): [True, -1, float('nan'), float('inf'), 10 ** 400],
            ('days', '2026-09-28', 'attempts'): [True, 1.5, 10 ** 400],
            ('days', '2026-09-28', 'failures'): [False, '1', -1],
            ('days', '2026-09-28', 'unknown_usage'): [None, 0.5, -1],
            ('in_flight', 'id'): ['', 3, []], ('in_flight', 'pid'): [True, -1, 2 ** 64],
            ('in_flight', 'unknown_field'): [0], ('receipts', 0, 'unknown_field'): [0],
            ('in_flight', 'started_at'): [False, '9999-01-01T00:00:00Z'],
            ('receipts', 0, 'id'): ['', None, {}], ('receipts', 0, 'status'): [True, 'unknown', []],
            ('receipts', 0, 'day'): ['2026-02-30', 123],
            ('receipts', 0, 'started_at'): ['bad', '9999-12-31T23:59:59Z'],
            ('receipts', 0, 'ended_at'): [False, '9999-12-31T23:59:59Z'],
            ('receipts', 0, 'model'): [None, []], ('receipts', 0, 'answered_by'): [123, {}],
            ('receipts', 0, 'request_bytes'): [True, '5000', -1, 10 ** 400],
            ('receipts', 0, 'reserved_usd'): [None, float('nan'), 10 ** 400],
            ('receipts', 0, 'charged_usd'): [-1, True, 10 ** 400],
            ('receipts', 0, 'priced_usd'): ['0.2', -1, float('inf'), 10 ** 400],
            ('receipts', 0, 'usage_known'): [0, 'true', None],
            ('receipts', 0, 'usage'): [[], {'input': 5}, {'input': True, 'output': 0, 'cache_read': 0, 'cache_write': 0},
                                      {'input': 0, 'output': brief.MAX_REPORTED_TOKENS + 1, 'cache_read': 0, 'cache_write': 0}],
            ('receipts', 0, 'error'): [[], 1],
        }
        for path, values in cases.items():
            for value in values:
                with self.subTest(path=path, value=value):
                    led = self.valid()
                    target = led
                    for key in path[:-1]:
                        target = target[key]
                    target[path[-1]] = value
                    self.assert_unreadable(led)
        for field, values in {'reason': [[], 1], 'at': [False, '9999-01-01T00:00:00Z'],
                              'until': [None, '9999-12-31T23:59:59Z']}.items():
            for value in values:
                with self.subTest(blocked=field, value=value):
                    led = self.valid()
                    led['blocked'] = {'reason': 'budget held', 'at': brief._iso(T0), 'until': brief._iso(T0 + timedelta(days=1))}
                    led['blocked'][field] = value
                    self.assert_unreadable(led)

    def test_missing_accounting_fields_do_not_become_an_empty_budget(self):
        for field in ('version', 'days', 'receipts'):
            with self.subTest(field=field):
                led = self.valid()
                del led[field]
                self.assert_unreadable(led)

    def test_missing_required_nested_fields_keep_both_files_and_disable_paid_calls(self):
        self.now = T0 + timedelta(seconds=brief.ATTEMPT_DEADLINE_SECONDS + 1)
        cached = json.dumps({**BODY, 'at': brief._iso(T0), 'source': 'claude', 'model': brief.ALLOWED_MODEL})
        brief.STATE.write_text(cached)
        for path in REQUIRED_NESTED_FIELDS:
            with self.subTest(path=path):
                led = nested_ledger()
                delete_field(led, path)
                self.assert_unreadable(led)
                self.assertEqual(brief.STATE.read_text(), cached)

    def test_supported_nested_legacy_omissions_remain_readable_without_resetting_spend(self):
        led = nested_ledger()
        for path in (('days', '2026-09-28', 'failures'), ('days', '2026-09-28', 'unknown_usage'),
                     ('receipts', 0, 'request_bytes'), ('receipts', 0, 'usage'),
                     ('in_flight', 'pid'), ('blocked', 'at'), ('blocked', 'reason')):
            delete_field(led, path)
        text = json.dumps(led)
        brief.ledger_path().write_text(text)
        cached = json.dumps({**BODY, 'at': brief._iso(T0), 'source': 'claude', 'model': brief.ALLOWED_MODEL})
        brief.STATE.write_text(cached)
        client = FakeClient()
        out = self.refresh(client)
        self.assertEqual((out['ai']['state'], out['ai']['attempts_today']), ('blocked', 2))
        self.assertAlmostEqual(out['ai']['today_usd'], round(0.2 + (10 * 5 + 5 * 25) / 1e6, 4))
        self.assertEqual(client.calls, [])
        self.assertEqual(brief.ledger_path().read_text(), text)
        self.assertEqual(brief.STATE.read_text(), cached)

    def test_corrupt_cached_ai_timestamp_also_blocks_paid_work_without_rewriting_state(self):
        led = brief._empty_ledger()
        led['days']['2026-09-28'] = {'usd': 0.5, 'attempts': 1}
        for at in ('9999-12-31T23:59:59+00:00', '0001-01-01T00:00:00+23:00', 'bad', []):
            with self.subTest(at=at):
                cached = json.dumps({**BODY, 'at': at, 'source': 'claude', 'model': brief.ALLOWED_MODEL})
                brief.STATE.write_text(cached)
                self.assert_unreadable(led)
                self.assertEqual(brief.STATE.read_text(), cached)

    def test_present_unreadable_cache_is_not_treated_as_a_missing_cache(self):
        led = brief._empty_ledger()
        led['days']['2026-09-28'] = {'usd': 0.5, 'attempts': 1}
        for name, text in BAD_CACHED_BRIEFS.items():
            with self.subTest(name=name):
                brief.STATE.write_text(text)
                for _ in range(2):
                    self.assert_unreadable(led)
                    self.assertEqual(brief.STATE.read_text(), text)
                self.assertIsNone(brief.load())  # existing read-only callers retain the dict-or-None contract

    def test_a_cache_read_error_blocks_before_any_ledger_reservation(self):
        brief.STATE.mkdir()  # present but cannot be read as a file: IsADirectoryError
        client = FakeClient()
        out = self.refresh(client)
        self.assertEqual((out['ai']['state'], out['source']), ('ledger_unreadable', 'data'))
        self.assertEqual(client.calls, [])
        self.assertFalse(brief.ledger_path().exists())
        self.assertTrue(brief.STATE.is_dir())

    def test_a_genuinely_missing_cache_still_allows_a_budgeted_attempt(self):
        led = brief._empty_ledger()
        led['days']['2026-09-28'] = {'usd': 0.5, 'attempts': 1}
        brief.ledger_path().write_text(json.dumps(led))
        self.assertFalse(brief.STATE.exists())
        client = FakeClient()
        out = self.refresh(client)
        self.assertEqual((out['ai']['state'], out['source']), ('written', 'claude'))
        self.assertEqual(len(client.calls), 1)
        self.assertGreater(out['ai']['today_usd'], 0.5)
        self.assertEqual(brief.load()['source'], 'claude')

    def test_bad_ledger_serves_data_even_when_a_recent_ai_brief_exists(self):
        brief.STATE.write_text(json.dumps({**BODY, 'at': brief._iso(T0), 'source': 'claude', 'model': brief.ALLOWED_MODEL}))
        led = self.valid()
        led['days']['2026-09-28']['attempts'] = -1
        self.assert_unreadable(led)

    def test_legacy_optional_fields_still_preserve_the_recorded_spend(self):
        led = {'version': 1, 'days': {'2026-09-28': {'usd': 1.75, 'attempts': 3}},
               'receipts': [{'id': 'legacy-receipt', 'status': 'ok'}]}
        text = json.dumps(led)
        brief.ledger_path().write_text(text)
        client = FakeClient()
        out = self.refresh(client, BRIEF_AI_DAILY_USD='1.8')
        self.assertEqual((out['ai']['state'], out['ai']['today_usd']), ('exhausted_daily', 1.75))
        self.assertEqual(client.calls, [])
        self.assertEqual(brief.ledger_path().read_text(), text)

    def test_deeply_nested_json_is_unreadable_not_an_exception(self):
        text = '[' * 10_000 + '0' + ']' * 10_000
        # TH-F1: 2,000 levels parse on supported CPython 3.12. Prove this fixture reaches the actual error path.
        with self.assertRaises(RecursionError):
            json.loads(text)
        brief.ledger_path().write_text(text)
        cached = json.dumps({**BODY, 'at': brief._iso(T0), 'source': 'claude', 'model': brief.ALLOWED_MODEL})
        brief.STATE.write_text(cached)
        client = FakeClient()
        out = self.refresh(client)
        self.assertEqual((out['ai']['state'], out['source']), ('ledger_unreadable', 'data'))
        self.assertEqual(client.calls, [])
        self.assertEqual(brief.ledger_path().read_text(), text)
        self.assertEqual(brief.STATE.read_text(), cached)


SKEW = timedelta(seconds=brief.CLOCK_SKEW_SECONDS)
SMALL_USAGE = {'input': 10, 'output': 5, 'cache_read': 0, 'cache_write': 0}


def claude_cache(at, **body):
    return json.dumps({**BODY, **body, 'at': at if isinstance(at, str) else brief._iso(at), 'source': 'claude',
                       'model': brief.ALLOWED_MODEL})


def settled(usage=SMALL_USAGE, model=brief.ALLOWED_MODEL, status='ok'):
    """A writer-produced ledger: one attempt reserved and closed an hour before T0, nothing in flight."""
    led = brief._empty_ledger()
    then = T0 - timedelta(hours=1)
    brief._close(led, brief._reserve(led, then, 0.2, 5000), then, status, None, usage, model)
    return led


class LedgerReview463(unittest.TestCase):
    """#463: the #459 review's remaining findings. Every bad state disables paid work (no fake call), serves the data
    brief and rewrites neither file; the writer's own states stay readable."""
    setUp, drain, refresh = PaidBrief.setUp, PaidBrief.drain, PaidBrief.refresh
    valid, assert_unreadable = LedgerValidation.valid, LedgerValidation.assert_unreadable

    def assert_readable(self, led, state, calls=0, **env):
        brief.ledger_path().write_text(json.dumps(led))
        client = FakeClient()
        out = self.refresh(client, **env)
        self.assertEqual(out['ai']['state'], state)
        self.assertEqual(len(client.calls), calls)
        return out

    def test_f1_a_cached_ai_brief_from_the_future_is_unreadable_not_fresh(self):
        led = brief._empty_ledger()
        led['days']['2026-09-28'] = {'usd': 0.5, 'attempts': 1}
        for at in (T0 + timedelta(days=2), T0 + SKEW + timedelta(seconds=1), datetime(9998, 1, 1, tzinfo=timezone.utc)):
            cached = claude_cache(at)
            brief.STATE.write_text(cached)
            for mode in ('on', 'off'):
                with self.subTest(at=at, mode=mode):
                    for _ in range(2):
                        self.assert_unreadable(led, BRIEF_AI=mode)
                        self.assertEqual(brief.STATE.read_text(), cached)
        # within the skew it is the writer's own stamp from a clock slightly ahead: served, and it holds the cadence
        brief.STATE.write_text(claude_cache(T0 + SKEW))
        out = self.assert_readable(led, 'waiting')
        self.assertEqual((out['source'], out['label']), ('claude', brief.AI_LABEL))

    def test_f2_persisted_times_past_the_writers_horizon_are_unreadable(self):
        cool = timedelta(minutes=brief.MAX_COOLDOWN_MINUTES)
        nudge = timedelta(seconds=1)
        cases = [  # (fixture, field path, past the horizon..., at the horizon, the state the horizon value gives)
            (settled, ('last_attempt_at',), [T0 + SKEW + nudge, T0 + timedelta(days=1)], T0 + SKEW, 'waiting'),
            (settled, ('cooldown_until',), [T0 + cool + SKEW + nudge, T0 + timedelta(days=30)], T0 + cool + SKEW, 'cooldown'),
            (self.valid, ('in_flight', 'started_at'), [T0 + SKEW + nudge, T0 + timedelta(hours=1)], T0 + SKEW, 'in_flight'),
            (settled, ('blocked', 'until'), [datetime(2026, 10, 1, 0, 0, 1, tzinfo=timezone.utc), T0 + timedelta(days=400)],
             datetime(2026, 10, 1, tzinfo=timezone.utc), 'blocked'),
            (settled, ('blocked', 'at'), [T0 + SKEW + nudge], T0 + SKEW, 'blocked'),
        ]
        for fixture, path, bad, edge, state in cases:
            def make(value):
                led = fixture()
                if path[0] == 'blocked':
                    brief._block(led, T0, 'fixture block')
                target = led
                for key in path[:-1]:
                    target = target[key]
                target[path[-1]] = brief._iso(value)
                return led
            for value in bad:
                for mode in ('on', 'off'):
                    with self.subTest(path=path, value=value, mode=mode):
                        self.assert_unreadable(make(value), BRIEF_AI=mode)
            with self.subTest(path=path, edge=edge):
                self.assert_readable(make(edge), state)

    def test_f3_this_months_daily_totals_must_cover_their_receipts(self):
        charged = settled()['days']['2026-09-28']['usd']

        def day(**kw):
            led = settled()
            led['days']['2026-09-28'].update(kw)
            return led
        dropped = settled()
        del dropped['days']['2026-09-28']
        for name, led in {'day deleted': dropped, 'usd zeroed': day(usd=0.0), 'usd under its receipt': day(usd=charged / 2),
                          'attempts zeroed': day(attempts=0)}.items():
            for mode in ('on', 'off'):
                with self.subTest(name, mode=mode):
                    self.assert_unreadable(led, BRIEF_AI=mode)
        # a day may hold more than its receipts (they are trimmed sooner), and last month's receipts are not reconciled
        more = day(usd=charged + 1.0, attempts=6)
        out = self.assert_readable(more, 'written', calls=1, BRIEF_AI_DAILY_USD='3')
        self.assertGreater(out['ai']['today_usd'], charged + 1.0)
        brief.STATE.unlink()  # that attempt's brief would hold the cadence
        old = settled()
        old['receipts'][0]['day'] = '2026-08-31'
        self.assert_readable(old, 'written', calls=1)

    def test_f3_an_in_flight_receipt_is_the_one_the_mark_names(self):
        orphan = self.valid()
        orphan['in_flight'] = None
        other = self.valid()
        other['in_flight']['id'] = 'another-attempt'
        twice = self.valid()
        twice['receipts'].append({**twice['receipts'][0], 'id': 'a-second-attempt'})
        twice['days']['2026-09-28'].update(usd=0.4, attempts=2)  # the totals cover both: only the mark rule fails
        for name, led in {'no mark': orphan, 'another id': other, 'two in flight': twice}.items():
            with self.subTest(name):
                self.assert_unreadable(led)
        self.assert_readable(self.valid(), 'in_flight')  # the writer's own reservation

    def test_sb2_a_block_its_receipts_imply_cannot_be_dropped(self):
        triggers = {'another model': dict(model='claude-sonnet-5', status='failed'),
                    'unknown usage': dict(usage=None),
                    'priced above its reservation': dict(usage={**SMALL_USAGE, 'input': 200_000, 'output': 4_000})}
        for name, kw in triggers.items():
            self.assertEqual(settled(**kw)['blocked']['until'], '2026-10-01T00:00:00+00:00')  # the writer blocks
            dropped = settled(**kw)
            del dropped['blocked']
            nulled = settled(**kw)
            nulled['blocked'] = None
            short = settled(**kw)
            short['blocked']['until'] = '2026-09-29T00:00:00+00:00'
            for case, led in {'key deleted': dropped, 'null': nulled, 'ends early': short}.items():
                with self.subTest(name, case=case):
                    self.assert_unreadable(led)
            with self.subTest(name, case='the writer'):
                self.assert_readable(settled(**kw), 'blocked')
        self.now = datetime(2026, 10, 1, tzinfo=timezone.utc)  # the block's month is over: lifting it is the writer's
        lifted = settled(**triggers['another model'])
        lifted['blocked'] = None
        self.assert_readable(lifted, 'written', calls=1)

    def test_sb1_a_missing_ledger_with_a_cached_ai_brief_keeps_paid_calls_off(self):
        # Decision (#463 SB-1): fail closed. brief.json is written only by an attempt, after its reservation reached the
        # ledger, so a Claude brief without a ledger is lost accounting (a deleted file, a partial restore), not a new
        # budget. Restore brief_ai.json, or remove brief.json on purpose to start one.
        for at in (T0 - timedelta(hours=2), T0 - timedelta(days=40)):
            cached = claude_cache(at)
            brief.STATE.write_text(cached)
            client = FakeClient()
            for _ in range(2):
                with self.subTest(at=at):
                    out = self.refresh(client)
                    self.assertEqual((out['ai']['state'], out['source'], out['label']), ('ledger_missing', 'data', brief.DATA_LABEL))
                    self.assertEqual(out['ai']['reason'], brief.REASONS['ledger_missing'])
                    self.assertNotIn('today_usd', out['ai'])  # the spend is unknown, never shown as zero
                    self.assertEqual(client.calls, [])
                    self.assertFalse(brief.ledger_path().exists())
                    self.assertEqual(brief.STATE.read_text(), cached)
        self.assertEqual(self.refresh(FakeClient(), BRIEF_AI='off')['ai']['state'], 'off')  # no paid path: says so
        brief.STATE.unlink()  # the deliberate reset: no cache and no ledger is a new budget
        client = FakeClient()
        self.assertEqual(self.refresh(client)['ai']['state'], 'written')
        self.assertEqual(len(client.calls), 1)

    def test_fc_f4_a_cached_ai_brief_not_in_the_schemas_shape_is_not_served(self):
        led = brief._empty_ledger()
        led['last_attempt_at'] = brief._iso(T0)
        no_headline = {k: v for k, v in BODY.items() if k != 'headline'}
        for name, cached in {'no headline': json.dumps({**no_headline, 'at': brief._iso(T0), 'source': 'claude',
                                                        'model': brief.ALLOWED_MODEL}),
                             'points not a list': claude_cache(T0, points='p'),
                             'a ref that is not a number': claude_cache(T0, points=[{'title': 't', 'detail': 'd', 'refs': ['1']}]),
                             'sentiment': claude_cache(T0, sentiment='Ecstatic')}.items():
            with self.subTest(name):
                brief.STATE.write_text(cached)
                out = self.assert_readable(led, 'waiting')  # the throttle still counts it; nothing is reset
                self.assertEqual((out['source'], out['label']), ('data', brief.DATA_LABEL))
                self.assertIn('S&P 500 +0.8%', out['headline'])
                self.assertEqual(brief.STATE.read_text(), cached)
        brief.STATE.write_text(claude_cache(T0))
        self.assertEqual(self.assert_readable(led, 'waiting')['source'], 'claude')  # the writer's shape is served

    def test_compat1_an_unreadable_cache_still_shows_a_valid_ledgers_spend(self):
        led = brief._empty_ledger()
        led['days']['2026-09-28'] = {'usd': 0.5, 'attempts': 1}
        brief.STATE.write_text('{"source":"claude",')
        self.assert_unreadable(led)
        out = self.refresh(FakeClient())
        self.assertEqual((out['ai']['today_usd'], out['ai']['attempts_today'], out['ai']['month_usd']), (0.5, 1, 0.5))
        led['days']['2026-09-28']['attempts'] = -1  # an invalid ledger shows nothing, and a missing one no zeros
        self.assert_unreadable(led)
        self.assertNotIn('today_usd', self.refresh(FakeClient())['ai'])
        brief.ledger_path().unlink()
        out = self.refresh(FakeClient())
        self.assertEqual(out['ai']['state'], 'ledger_unreadable')
        self.assertNotIn('today_usd', out['ai'])
        self.assertFalse(brief.ledger_path().exists())

    def test_th_f3_the_lower_year_bounds_are_unreadable(self):
        year_one = '0001-06-01T00:00:00+00:00'  # parses in UTC, unlike the +23:00 cases, so only the bound rejects it
        for path in (('last_attempt_at',), ('cooldown_until',)):
            with self.subTest(path=path):
                led = settled()
                led[path[0]] = year_one
                self.assert_unreadable(led)
        led = settled()
        led['days']['0001-12-31'] = {'usd': 0.0, 'attempts': 0}
        self.assert_unreadable(led)

    def test_th_f4_the_cache_is_read_again_after_the_attempt(self):
        def corrupt_then_time_out(kw):
            brief.STATE.write_text('{"source":"claude",')  # brief.json goes bad while the attempt runs
            return timeout_error()
        client = FakeClient(corrupt_then_time_out)
        out = self.refresh(client)
        self.assertEqual((out['ai']['state'], out['source'], out['label']), ('ledger_unreadable', 'data', brief.DATA_LABEL))
        self.assertEqual(len(client.calls), 1)
        self.assertEqual(self.refresh(client)['ai']['state'], 'ledger_unreadable')
        self.assertEqual(len(client.calls), 1)


class BriefJob(unittest.TestCase):
    """terminal/scheduler.py's brief job: bounded by BRIEF_WAIT whatever the API does, so the jobs after it run on time."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        clean = {k: v for k, v in os.environ.items() if not k.startswith('BRIEF_') and k != 'ANTHROPIC_API_KEY'}
        env = patch.dict('os.environ', {**clean, **ON, 'LAB_LIVE_DIR': clean.get('LAB_LIVE_DIR', self.tmp.name),
                                        'LAB_CACHE': clean.get('LAB_CACHE', self.tmp.name)}, clear=True)
        env.start()
        self.addCleanup(env.stop)
        sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'terminal'))
        self.addCleanup(sys.path.remove, sys.path[0])
        import scheduler
        from lab.analyst import documents as analyst
        from lab.scanners import engine as scanners
        from lab.desk import intel
        from lab.core import activity
        self.scheduler = scheduler
        self.gate = threading.Event()
        self.client = FakeClient(gate=self.gate)
        for p in (patch.object(brief, 'STATE', Path(self.tmp.name) / 'brief.json'),
                  patch.dict(brief._WORKER, thread=None, id=None),
                  patch.object(brief, '_make_client', return_value=self.client),
                  patch.object(scheduler, 'VIEWS', SimpleNamespace(kalshi_live=lambda: KALSHI)),
                  patch.object(analyst, 'load', return_value=None), patch.object(activity, 'recent', return_value=[]),
                  patch.object(activity, 'LOG', Path(self.tmp.name) / 'activity.jsonl'),
                  patch.object(scanners, 'forecast_view', return_value=[]), patch.object(intel, 'session', return_value='regular'),
                  patch.dict(scheduler.JOBS['intel'], value=INTEL), patch.dict(scheduler.JOBS['account'], value=ACCOUNT),
                  patch.dict(scheduler.JOBS['market_read'], value=None),
                  patch.dict(scheduler.JOBS['brief'], value=None, at=None, error=None, seconds=None, runs=0)):
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(self.release)

    def release(self):
        self.gate.set()
        if brief._WORKER['thread'] is not None:
            brief._WORKER['thread'].join(10)

    def test_a_hung_api_call_never_delays_the_next_job(self):
        s = self.scheduler
        self.assertLessEqual(s.BRIEF_WAIT, 5.0)
        ran = []
        for _ in range(3):  # three cycles of the loop's brief-then-next-job, the API call hung throughout
            started = time.monotonic()
            s.run_job('brief', s.brief_job)
            ran.append(time.monotonic() - started)
        self.assertLess(max(ran), s.BRIEF_WAIT + 1.5, ran)
        self.assertLess(sum(ran[1:]), 1.0, ran)  # later cycles do not wait at all: the attempt is already in flight
        job = s.JOBS['brief']
        self.assertEqual((job['error'], job['value']['source'], job['value']['ai']['state']), (None, 'data', 'in_flight'))
        self.assertEqual(len(self.client.calls), 1)

    def test_the_analyst_brief_keeps_precedence_and_makes_no_request(self):
        from lab.analyst import documents as analyst
        with patch.object(analyst, 'load', return_value={'source': 'analyst', 'headline': 'A'}):
            self.assertEqual(self.scheduler.brief_job()['headline'], 'A')
        self.assertEqual(self.client.calls, [])

    def test_all_four_review_corruptions_degrade_without_a_scheduler_job_error(self):
        for case in ('last_attempt', 'in_flight', 'usd', 'cached_brief'):
            with self.subTest(case=case):
                led = brief._empty_ledger()
                brief._reserve(led, T0, 0.2, 5000)
                brief.STATE.unlink(missing_ok=True)
                if case == 'last_attempt':
                    led['in_flight'] = None
                    led['last_attempt_at'] = '9999-12-31T23:59:59Z'
                elif case == 'in_flight':
                    led['in_flight']['started_at'] = '9999-12-31T23:59:59Z'
                elif case == 'usd':
                    led['days']['2026-09-28']['usd'] = 10 ** 400
                else:
                    brief.STATE.write_text(json.dumps({**BODY, 'at': '9999-12-31T23:59:59Z',
                                                       'source': 'claude', 'model': brief.ALLOWED_MODEL}))
                text = json.dumps(led)
                brief.ledger_path().write_text(text)
                for _ in range(2):
                    self.scheduler.run_job('brief', self.scheduler.brief_job)
                    job = self.scheduler.JOBS['brief']
                    self.assertIsNone(job['error'])
                    self.assertEqual((job['error'], job['value']['source'], job['value']['ai']['state']),
                                     (None, 'data', 'ledger_unreadable'))
                    self.assertEqual(brief.ledger_path().read_text(), text)
        self.assertEqual(len(self.client.calls), 0)

    def test_bad_cached_json_never_starts_paid_work_or_fails_the_scheduler_job(self):
        self.gate.set()  # a wrongly allowed fake attempt completes promptly so its writes cannot escape the assertions
        for name, cached in BAD_CACHED_BRIEFS.items():
            with self.subTest(name=name):
                led = brief._empty_ledger()
                led['days']['2026-09-28'] = {'usd': 0.5, 'attempts': 1}
                text = json.dumps(led)
                brief.ledger_path().write_text(text)
                brief.STATE.write_text(cached)
                for _ in range(2):
                    self.scheduler.run_job('brief', self.scheduler.brief_job)
                    job = self.scheduler.JOBS['brief']
                    self.assertEqual((job['error'], job['value']['source'], job['value']['ai']['state']),
                                     (None, 'data', 'ledger_unreadable'))
                    self.assertEqual(brief.ledger_path().read_text(), text)
                    self.assertEqual(brief.STATE.read_text(), cached)
        self.assertEqual(self.client.calls, [])

    def test_463_states_never_fail_the_scheduler_or_rewrite_state(self):
        self.gate.set()
        orphan = brief._empty_ledger()
        brief._reserve(orphan, T0, 0.2, 5000)
        orphan['in_flight'] = None
        far = settled()
        far['cooldown_until'] = brief._iso(T0 + timedelta(days=30))
        unblocked = settled(usage=None)
        del unblocked['blocked']
        cases = {'F1 future cache': (settled(), claude_cache(T0 + timedelta(days=2)), 'ledger_unreadable'),
                 'F2 far cooldown': (far, None, 'ledger_unreadable'),
                 'F3 orphan in-flight receipt': (orphan, None, 'ledger_unreadable'),
                 'SB-2 dropped block': (unblocked, None, 'ledger_unreadable'),
                 'SB-1 missing ledger': (None, claude_cache(T0 - timedelta(hours=2)), 'ledger_missing')}
        with patch.object(brief, '_utcnow', return_value=T0):
            for name, (led, cached, state) in cases.items():
                with self.subTest(name):
                    brief.ledger_path().unlink(missing_ok=True)
                    brief.STATE.unlink(missing_ok=True)
                    text = None if led is None else json.dumps(led)
                    if text is not None:
                        brief.ledger_path().write_text(text)
                    if cached is not None:
                        brief.STATE.write_text(cached)
                    for _ in range(2):
                        self.scheduler.run_job('brief', self.scheduler.brief_job)
                        job = self.scheduler.JOBS['brief']
                        self.assertIsNone(job['error'])
                        self.assertEqual((job['value']['source'], job['value']['ai']['state']), ('data', state))
                        self.assertEqual(self.client.calls, [])
                        self.assertEqual(brief.ledger_path().read_text() if text is not None else brief.ledger_path().exists(),
                                         text if text is not None else False)
                        self.assertEqual(brief.STATE.read_text() if cached is not None else brief.STATE.exists(),
                                         cached if cached is not None else False)

    def test_missing_required_nested_fields_never_fail_the_scheduler_or_rewrite_state(self):
        self.gate.set()
        now = T0 + timedelta(seconds=brief.ATTEMPT_DEADLINE_SECONDS + 1)
        cached = json.dumps({**BODY, 'at': brief._iso(T0), 'source': 'claude', 'model': brief.ALLOWED_MODEL})
        with patch.object(brief, '_utcnow', return_value=now):
            for path in REQUIRED_NESTED_FIELDS:
                with self.subTest(path=path):
                    led = nested_ledger()
                    delete_field(led, path)
                    text = json.dumps(led)
                    brief.ledger_path().write_text(text)
                    brief.STATE.write_text(cached)
                    for _ in range(2):
                        self.scheduler.run_job('brief', self.scheduler.brief_job)
                        job = self.scheduler.JOBS['brief']
                        self.assertIsNone(job['error'])
                        self.assertEqual((job['value']['source'], job['value']['ai']['state']), ('data', 'ledger_unreadable'))
                        self.assertEqual(self.client.calls, [])
                        self.assertEqual(brief.ledger_path().read_text(), text)
                        self.assertEqual(brief.STATE.read_text(), cached)


if __name__ == '__main__':
    unittest.main()
