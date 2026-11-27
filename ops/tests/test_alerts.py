"""Tests for ops/jobs/alerts.py (run: python -m unittest discover -s ops/tests -p 'test_*.py').

The payloads in ops/tests/fixtures/alerts/ have the shape of a production read on 2026-09-26 at 12:14 UTC, just after
a deploy (uptime 0.03 h), trimmed to the fields the script reads (no balances; the build id and the job timings are
synthetic); desk.json's
``accounts.kalshi_demo.entry_gate`` (open) was added by hand for #465, as the recording predates it. Each condition is driven by
editing a copy, and the issue lifecycle runs against an in-memory GitHub: open, repeat, rate limit, clear, reopen,
mute, unknown and dry run."""
import copy
import importlib.util
import io
import json
import os
import socket
import sys
import unittest
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'jobs'))
import alerts as a  # noqa: E402

FIXTURES = Path(__file__).parent / 'fixtures' / 'alerts'
NOW = datetime(2026, 9, 26, 12, 14, 10, tzinfo=timezone.utc)
SECRET = 'sk-live-SECRET-0123456789'


def load(name):
    return json.loads((FIXTURES / f'{name}.json').read_text())


def ok(body):
    return {'status': 200, 'body': body, 'error': None}


def snapshot(**edits):
    """The recorded read, as read_production returns it; ``edits`` replace whole reads."""
    snap = {'now': a.iso(NOW), 'healthz': ok(load('healthz')), 'system': ok(load('system')), 'desk': ok(load('desk')),
            'activity': ok(load('activity')['items'])}
    snap.update(edits)
    return snap


def ago(**kw):
    return a.iso(NOW - timedelta(**kw))


def uptime(system, hours):
    system['resources']['uptime_hours'] = hours
    return system


class FakeGitHub:
    def __init__(self, issues=(), fail_on=None):
        self.issues = [copy.deepcopy(i) for i in issues]
        self.calls, self.comments, self.fail_on = [], [], fail_on

    def alert_issues(self):
        return copy.deepcopy(self.issues)

    def ensure_label(self, name, color, description):
        self.calls.append(('label', name))

    def _find(self, number):
        return next(i for i in self.issues if i['number'] == number)

    def create(self, title, body, labels):
        if self.fail_on and self.fail_on in labels[-1]:
            raise RuntimeError(f'boom {SECRET}')
        issue = {'number': 100 + len(self.issues), 'title': title, 'body': body, 'state': 'open',
                 'labels': [{'name': n} for n in labels]}
        self.issues.append(issue)
        self.calls.append(('create', issue['number']))
        return copy.deepcopy(issue)

    def update(self, number, **fields):
        self._find(number).update(fields)
        self.calls.append(('update', number, tuple(sorted(k for k in fields if k != 'body'))))

    def comment(self, number, body):
        self.comments.append((number, body))
        self.calls.append(('comment', number))


def issue_for(cls, state, open_=True, number=7):
    return {'number': number, 'title': f'[alert] {a.CLASSES[cls]}', 'state': 'open' if open_ else 'closed',
            'labels': [{'name': 'alert'}, {'name': f'alert:{cls}'}], 'body': a.render(cls, state, NOW)}


def run(results, gh, now=NOW, dry_run=False):
    lines = []
    done, failed = a.reconcile(results, gh.alert_issues(), gh, now, dry_run=dry_run, log=lines.append)
    return done, failed, lines


SEEDED = 'inception holdings allocated pro rata from account positions, not filled'  # lab/desk/alphas.py fill_estimates
SCHEDULED = 'fees estimated (schedule 25 bp) on 1 valuation: the account reported none'
BROKER = 'fill NAV broker-confirmed (broker fills with their reported fees)'


def fill_nav(rows, status='ok', basis='broker-confirmed', reason=None):
    """An ``alphas[].forward_fill`` shaped as lab/desk/alphas.py ``fill_forward`` serves it, from (date, model NAV, fill NAV
    or None) rows: fill points as returns (null on an unavailable day), ``model_nav`` as levels, and the #160 ``meta``
    with its ``basis`` (``modelled`` with a ``basis_reason``). No rows is what it serves once the valuation ledger is
    gone (``missing``); ``failed`` is an unreadable ledger."""
    at = lambda d: f'{d}T20:05:00+00:00'  # noqa: E731
    series = [[at(d), None if f is None else round(f - 1, 6)] for d, _, f in rows]
    meta = {'as_of': series[-1][0] if series else None, 'source': 'valuations.jsonl (lab/fill_nav.py)', 'env': 'paper',
            'basis': basis, 'status': status if rows or status == 'failed' else 'missing'}
    if reason:
        meta['basis_reason'] = reason
    return {'basis': 'fill', 'series': series, 'model_nav': [[at(d), m] for d, m, _ in rows], 'meta': meta}


def only(cls, result):
    """Results where every other class is unknown, so a test sees one class's actions."""
    out = {c: a.UNKNOWN for c in a.CLASSES}
    out[cls] = result
    return out


class Conditions(unittest.TestCase):
    def test_recorded_production_read_is_all_clear(self):
        results = a.evaluate(snapshot(), NOW)
        for cls, r in results.items():
            if cls == 'activity-errors':
                self.assertEqual(r.events, [], 'the one recorded error (00:05) is outside the 150-min window')
            elif cls == 'crypto-venue':
                self.assertEqual(r.status, 'unknown', 'recorded before /healthz served venue_mismatch: never clear')
            else:
                self.assertEqual(r.status, 'clear', f'{cls}: {r.items}')

    def test_jobs_missing_right_after_a_restart_do_not_alert(self):
        system = load('system')
        self.assertIn('missing', [s['status'] for s in system['sources']])  # recorded 2 minutes after a deploy
        self.assertEqual(a.eval_jobs(system, NOW).status, 'clear')
        items = a.eval_jobs(uptime(system, 4.0), NOW).items
        self.assertIn('job:Next-session preview', items, 'a 60-min job missing 4 h after the restart is late')
        self.assertIn('has not run since the restart', items['job:Next-session preview']['text'])

    def test_fred_fallback_row_fires_and_ok_row_does_not(self):
        system = load('system')
        row = {'name': 'FRED BAA10Y', 'job': None, 'updatedAt': '2026-11-06', 'cadence': 'live fetch, 6 h cache',
               'status': 'ok', 'staleAt': None, 'ageDays': 5, 'servedFrom': 'cache',
               'fetchedAt': '2026-11-10T17:02:55Z', 'error': None}  # production's row, 2026-11-11 16:19 UTC
        system['sources'].append(row)
        self.assertEqual(a.eval_jobs(system, NOW).status, 'clear')
        row.update(status='fallback', servedFrom='stale_cache',
                   error='live fetch failed; serving the cache fetched 2026-11-10T17:02:55Z')
        r = a.eval_jobs(system, NOW)
        self.assertEqual(r.status, 'firing')
        self.assertEqual(r.items['job:FRED BAA10Y']['text'],
                         'FRED BAA10Y: live fetch failed, serving stale_cache (last observation 2026-11-06)')

    def test_disk_usage_alert_fires_at_or_above_threshold(self):
        system = load('system')
        system['resources']['disk'] = {'total_mb': 10000.0, 'used_mb': 8400.0, 'free_mb': 1600.0, 'used_pct': 84.0}
        self.assertEqual(a.eval_jobs(system, NOW).status, 'clear')
        system['resources']['disk'] = {'total_mb': 10000.0, 'used_mb': 8650.0, 'free_mb': 1350.0, 'used_pct': 86.5}
        r = a.eval_jobs(system, NOW)
        self.assertEqual(r.status, 'firing')
        self.assertIn('disk:volume', r.items)
        self.assertIn('Volume disk 86.5% used (1,350 MB free) (limit 85%)', r.items['disk:volume']['text'])

    def test_healthz_down_not_ok_and_stale_heartbeat(self):
        r = a.eval_healthz({'status': None, 'body': None, 'error': 'TimeoutError'}, NOW)
        self.assertEqual((r.status, list(r.items)), ('firing', ['down']))
        self.assertIn('TimeoutError', r.items['down']['text'])
        body = load('healthz') | {'ok': False, 'heartbeat': ago(minutes=40)}
        r = a.eval_healthz(ok(body), NOW)
        self.assertEqual(sorted(r.items), ['heartbeat', 'not-ok'])
        self.assertEqual(a.eval_healthz(ok(load('healthz')), NOW).status, 'clear')

    def test_api_unreadable_makes_the_other_classes_unknown(self):
        bad = {'status': 401, 'body': None, 'error': 'HTTP 401'}
        results = a.evaluate(snapshot(system=bad, desk=bad, activity=bad), NOW)
        self.assertEqual(results['api'].status, 'firing')
        self.assertIn('/api/desk unreadable (HTTP 401)', [i['text'] for i in results['api'].items.values()])
        for cls in ('jobs', 'activity-errors', 'kill-rule', 'nav-divergence', 'fill-record', 'venue-read'):
            self.assertEqual(results[cls].status, 'unknown', cls)
        self.assertEqual(results['healthz'].status, 'clear')  # public, still read

    def test_venue_read_needs_both_reads(self):
        bad = {'status': 502, 'body': None, 'error': 'HTTP 502'}
        self.assertEqual(a.evaluate(snapshot(desk=bad), NOW)['venue-read'].status, 'unknown')

    def test_job_error_names_the_class_never_the_message(self):
        system = load('system')
        hedge = next(s for s in system['sources'] if s['name'].startswith('Crypto delta hedge'))
        hedge.update(status='error', error=f'HTTPError: GET /margin/positions -> 500 {{"token": "{SECRET}", "equity": 91234.5}}')
        stale = next(s for s in system['sources'] if s['name'] == 'Trade ledger sync')
        stale.update(status='stale', updatedAt=ago(minutes=40))
        r = a.eval_jobs(system, NOW)
        text = json.dumps(r.items)
        self.assertEqual(r.status, 'firing')
        self.assertIn('failing (HTTPError HTTP 500)', r.items[f"job:{hedge['name']}"]['text'])
        self.assertIn('stale, last run 11:34 UTC (cadence every 5 min)', r.items['job:Trade ledger sync']['text'])
        self.assertNotIn(SECRET, text)
        self.assertNotIn('91234', text)

    def test_activity_errors_fold_by_class_with_repeats(self):
        events = load('activity')['items'] + [
            {'id': 'e1', 'at': ago(minutes=50), 'kind': 'error', 'message': 'hedge failed: HTTPError: GET /x -> 500 body'},
            {'id': 'e2', 'at': ago(minutes=20), 'kind': 'error',
             'message': 'hedge failed: HTTPError: GET /x -> 500 body (repeated 29× since last reported)'},
            {'id': 'e3', 'at': ago(minutes=5), 'kind': 'error',
             'message': f'Kalshi demo: transfer $399.91 from shard 0 to 2 failed: kalshi demo POST /p -> 400: {SECRET} '
                        '(repeated 2× since last reported)'},
            {'id': 'old', 'at': ago(hours=3), 'kind': 'error', 'message': 'hedge failed: HTTPError: 500'},
        ]
        r = a.eval_activity(events, NOW)
        folds = {}
        for e in r.events:
            folds[e['fold']] = folds.get(e['fold'], 0) + e['n']
        self.assertEqual(folds, {'hedge: HTTPError HTTP 500': 31, 'Kalshi demo: transfer # from shard # to #: kalshi HTTP 400': 3})
        self.assertNotIn(SECRET, json.dumps(r.events))
        self.assertNotIn('399', json.dumps(r.events))

    def test_kill_rule_near_and_latched(self):
        desk = load('desk')
        by_id = {x['id']: x for x in desk['alphas']}
        by_id['crypto-trend']['risk']['drawdown'] = -0.21       # 84% of -25%
        by_id['crypto-trend-basket']['risk']['drawdown'] = -0.19  # 76%: below the 80% bar
        by_id['ai-ideas']['state'] = 'FAILING'
        r = a.eval_kill(desk)
        self.assertEqual(sorted(r.items), ['kill:ai-ideas', 'near:crypto-trend'])
        self.assertEqual(r.items['near:crypto-trend']['text'], 'Crypto trend: drawdown -21.0% is 84% of its -25% kill rule')
        self.assertIn('latched', r.items['kill:ai-ideas']['text'])
        self.assertEqual(a.eval_kill(load('desk')).status, 'clear')

    def test_a_traded_sleeve_whose_kill_cannot_be_read_is_carried_never_clear(self):  # #2342
        """The kill parts no longer make the position class unknown, so the kill-rule class must not clear on an
        unreadable kill: a traded sleeve whose kill rule could not be read (``kill_basis`` 'unavailable'), or that holds
        positions under a kill rule with no drawdown served, is ``carry`` (an open issue keeps its item). A sleeve with
        no rule (``kill_basis`` 'none'), a research row and a scanner stay excluded."""
        desk = load('desk')
        by_id = {x['id']: x for x in desk['alphas']}
        by_id['crypto-trend']['risk'] = {'drawdown': -0.21, 'kill': None, 'kill_basis': 'unavailable'}  # rule list unread
        by_id['ai-ideas']['positions_n'] = 2  # holds ideas, kill -15%, drawdown null: its measure unread
        by_id['etf-sma-trend']['risk'] = {'drawdown': -0.3, 'kill': None, 'kill_basis': 'none'}  # no rule: not near
        by_id['ibs-reversion']['risk'] = {'drawdown': None, 'kill': None, 'kill_basis': 'unavailable'}  # research row
        by_id['crypto_fair']['risk'] = {'drawdown': None, 'kill': None, 'kill_basis': 'unavailable'}  # scanner
        r = a.eval_kill(desk)
        self.assertEqual((r.status, r.items, r.carry), ('unknown', {}, ('near:crypto-trend', 'near:ai-ideas')))
        by_id['crypto-trend-basket']['risk']['drawdown'] = -0.21  # one sleeve fires: firing, the rest still carried
        r = a.eval_kill(desk)
        self.assertEqual((r.status, sorted(r.items), r.carry),
                         ('firing', ['near:crypto-trend-basket'], ('near:crypto-trend', 'near:ai-ideas')))
        issue = {'state': 'open', 'number': 7, 'body': a.render('kill-rule', {
            'items': {'near:crypto-trend': {'since': NOW.isoformat(), 'text': 'Crypto trend: drawdown -21.0% is 84% of '
                                                                             'its -25% kill rule'}}}, NOW)}
        actions, state = a.plan_class('kill-rule', a.Result('unknown', carry=('near:crypto-trend',)), issue, NOW)
        self.assertNotIn('close', [x for x, _ in actions], 'an unread kill never closes its item')
        self.assertIn('near:crypto-trend', state['items'])

    def test_the_position_class_names_the_unfired_stop_not_the_kill(self):  # #2338: since #2214 grades
        """Since #2214 the position issue opens only for a minute stop still through 15 minutes after its first
        sighting; a sleeve near its kill is the kill-rule class, so the title and hint no longer name it."""
        for text in (a.CLASSES['position'], a.HINTS['position']):
            self.assertNotIn('kill_near', text)
            self.assertNotIn('or a sleeve near its kill', text)
            self.assertIn('15 minutes', text)
        self.assertIn('not fired', a.CLASSES['position'])
        self.assertIn('`STOP_UNFIRED`', a.HINTS['position'])
        self.assertIn('`kill-rule` issue at 80% (`KILL_SHARE`)', a.HINTS['position'])
        unfired = {'key': 'pos:stop_through:unfired:ETHUSD:crypto-trend', 'type': 'stop_through', 'basis': None,
                   'since': '2026-10-08T17:13:00+00:00',
                   'text': "ETH/USD: mark 2,468.00 at or through crypto-trend's minute-checked stop 2,490.64 since 16:58 "
                           'UTC, and the stop has not fired in 15 min'}
        r = a.eval_position([unfired])
        self.assertEqual(r.status, 'firing')
        self.assertEqual(r.items[unfired['key']], {'text': f"stop_through: {unfired['text']}",
                                                   'since': '2026-10-08T17:13:00+00:00'})

    def test_nav_divergence_fires_on_killable_sleeves_on_a_common_base(self):  # #468
        desk = load('desk')
        by_id = {x['id']: x for x in desk['alphas']}
        # Seeded mid-life: the model NAV was 1.10 when the fill epoch began at 1.0, a raw gap of 10 pp on day one that is
        # not a divergence. Since then: model +5.0%, fill +1.0%. The unavailable day and the latest one (no fill NAV) are
        # skipped, never read as zero.
        by_id['crypto-trend']['forward_fill'] = fill_nav([('2026-09-26', 1.10, 1.0), ('2026-09-27', 1.12, None),
                                                               ('2026-09-28', 1.155, 1.01), ('2026-09-29', 1.30, None)])
        by_id['crypto-trend-basket']['forward_fill'] = fill_nav([('2026-09-26', 1.0, 1.0), ('2026-09-28', 0.95, 0.99)])
        by_id['etf-tsmom-ls']['risk']['kill'] = -0.25  # a capped sleeve's kill: 2.9 pp apart, under the bar
        by_id['etf-tsmom-ls']['forward_fill'] = fill_nav([('2026-09-26', 1.0, 1.0), ('2026-09-28', 1.039, 1.01)])
        by_id['etf-sma-trend']['forward_fill'] = fill_nav([('2026-09-26', 1.0, 1.0), ('2026-09-28', 1.2, 1.0)])  # no kill
        latched = by_id['etf-sma-trend-volmanaged']
        latched.update(state='FAILING', forward_fill=fill_nav([('2026-09-26', 1.0, 1.0), ('2026-09-28', 1.2, 1.0)]))
        latched['risk']['kill'] = -0.25
        r = a.eval_nav_divergence(desk)
        self.assertEqual((sorted(r.items), r.carry), (['diverge:crypto-trend', 'diverge:crypto-trend-basket'], ()))
        self.assertEqual(r.items['diverge:crypto-trend']['text'],
                         'Crypto trend: model NAV +5.0% vs fill NAV +1.0% since 2026-09-26 (+4.0 pp, as of 2026-09-28); '
                         'its -25% kill reads the model NAV; ' + BROKER)
        self.assertIn('model NAV -5.0% vs fill NAV -1.0% since 2026-09-26 (-4.0 pp', r.items['diverge:crypto-trend-basket']['text'])
        by_id['etf-tsmom-ls']['forward_fill'] = fill_nav([('2026-09-26', 1.0, 1.0), ('2026-09-28', 1.041, 1.01)])
        self.assertIn('diverge:etf-tsmom-ls', a.eval_nav_divergence(desk).items, '3.1 pp: over the bar')
        self.assertEqual(a.evaluate(snapshot(desk=ok(desk)), NOW)['nav-divergence'].status, 'firing')

    def test_nav_divergence_never_clears_a_sleeve_it_cannot_compare(self):  # #592 RISK
        desk = load('desk')
        by_id = {x['id']: x for x in desk['alphas']}
        by_id['ai-ideas']['forward'] = {'basis': 'fills'}  # as served: the AI sleeve's kill reads its own fill-priced record
        r = a.eval_nav_divergence(desk)
        self.assertEqual((r.status, r.carry), ('clear', ()), 'no sleeve whose kill reads the model NAV: nothing to compare')
        self.assertEqual((a.eval_nav_divergence(None).status, a.eval_nav_divergence(None).carry), ('unknown', ()))
        # Excluded on purpose whatever their history: no kill rule, killed (kill-rule reports it), the AI sleeve.
        by_id['etf-sma-trend']['forward_fill'] = fill_nav([])
        by_id['crypto-trend-basket'].update(state='FAILING', forward_fill=fill_nav([]))
        self.assertEqual(a.eval_nav_divergence(desk).status, 'clear')
        # Eligible but not comparable: unknown, never clear, and carried by key so an open issue keeps its item.
        by_id['crypto-trend']['forward'] = {'basis': 'model'}  # as served for an Alpaca sleeve: its kill reads the model NAV
        for why, fill in (('the valuation ledger gone: no records', fill_nav([])),
                          ('one valuation with both NAVs', fill_nav([('2026-09-26', 1.0, None), ('2026-09-28', 1.2, 1.0)])),
                          ('records unreadable', fill_nav([], status='failed')),
                          ('no fill NAV served', None)):
            with self.subTest(why):
                by_id['crypto-trend']['forward_fill'] = fill
                r = a.eval_nav_divergence(desk)
                self.assertEqual((r.status, r.items, r.carry), ('unknown', {}, ('diverge:crypto-trend',)))
                self.assertEqual(a.evaluate(snapshot(desk=ok(desk)), NOW)['nav-divergence'].status, 'unknown')
        # A sleeve that fires is reported, with the one it cannot compare carried beside it.
        apart = fill_nav([('2026-09-26', 1.0, 1.0), ('2026-09-28', 1.2, 1.0)])
        by_id['crypto-trend-basket'].update(state='INCUBATE', forward_fill=apart)
        r = a.eval_nav_divergence(desk)
        self.assertEqual((r.status, sorted(r.items), r.carry),
                         ('firing', ['diverge:crypto-trend-basket'], ('diverge:crypto-trend',)))

    def test_nav_divergence_items_name_the_fill_navs_basis(self):  # #592 RISK
        desk = load('desk')
        by_id = {x['id']: x for x in desk['alphas']}
        rows = [('2026-09-26', 1.0, 1.0), ('2026-09-28', 1.05, 1.0)]
        modelled = 'fill NAV modelled, not broker-confirmed: '
        for meta, basis in ((dict(basis='modelled', reason=SEEDED), modelled + SEEDED),
                            (dict(basis='modelled', reason=f'{SEEDED}; {SCHEDULED}'), f'{modelled}{SEEDED}; {SCHEDULED}'),
                            (dict(basis='modelled'), modelled + 'no reason served'),
                            (dict(basis='broker-confirmed'), BROKER),
                            (dict(basis=None), 'fill NAV basis not stated, not broker-confirmed')):
            with self.subTest(basis):
                by_id['crypto-trend']['forward_fill'] = fill_nav(rows, **meta)
                text = a.eval_nav_divergence(desk).items['diverge:crypto-trend']['text']
                self.assertTrue(text.endswith('its -25% kill reads the model NAV; ' + basis), text)
        hint = a.HINTS['nav-divergence']
        self.assertNotIn('what the broker filled', hint)
        self.assertIn('broker-confirmed only when its basis says so', hint)

    def test_the_workflow_reads_with_the_get_only_alerts_token_when_it_is_set(self):  # #106
        self.assertEqual(a.read_token({'DESK_ALERTS_TOKEN': 'r', 'DESK_ANALYST_TOKEN': 'w'}), 'r')
        self.assertEqual(a.read_token({'DESK_ANALYST_TOKEN': 'w'}), 'w')  # until the owner sets the new secret
        self.assertIsNone(a.read_token({}))

    def test_crypto_session_missed(self):
        h = load('healthz')
        h['crypto_session'].update(missed=True, executed_today=False, last='2026-09-25')
        r = a.eval_crypto_session(ok(h))
        self.assertEqual(r.status, 'firing')
        self.assertIn('crypto session for 2026-09-26 not executed by 01:10 UTC (last executed: 2026-09-25)',
                      next(iter(r.items.values()))['text'])
        self.assertEqual(a.eval_crypto_session(ok(load('healthz') | {'crypto_session': None})).status, 'unknown')
        h['crypto_session']['last_failure'] = {'at': '2026-09-26T01:00:00+00:00', 'class': 'BaselineError', 'kind': 'other'}
        self.assertTrue(next(iter(a.eval_crypto_session(ok(h)).items.values()))['text'].endswith(
            '(last executed: 2026-09-25; last failure: BaselineError)'))  # #3039: the cause, by class
        h['crypto_session']['last_failure'] = {'class': 'x y; <a>'}
        self.assertTrue(next(iter(a.eval_crypto_session(ok(h)).items.values()))['text'].endswith('2026-09-25)'))
        self.assertNotIn('every minute', a.HINTS['crypto-session'])

    def test_fill_record_not_increasing_after_fills(self):
        system = uptime(load('system'), 2.0)
        system['marketdata']['fill_record'].update(recorded=4, last_recorded_at=ago(minutes=90), errors=3,
                                                   last_error=f'TimeoutError: read {SECRET}')
        ledger = {'id': 'l1', 'at': ago(minutes=30), 'kind': 'ledger', 'message': 'Recorded 6 new fills',
                  'data': {'alpaca': 6, 'kalshi': 0}}
        r = a.eval_fill_record(system, [ledger], NOW)
        self.assertEqual(r.status, 'firing')
        self.assertIn('6 fills synced since the restart', r.items['stalled']['text'])
        self.assertIn('errors 3', r.items['stalled']['text'])
        self.assertIn('last error TimeoutError', r.items['stalled']['text'])
        self.assertNotIn(SECRET, r.items['stalled']['text'])
        # recorded after the fills: clear
        system['marketdata']['fill_record']['last_recorded_at'] = ago(minutes=29)
        self.assertEqual(a.eval_fill_record(system, [ledger], NOW).status, 'clear')
        # fills still inside the grace period, or from before the restart: not judged
        system['marketdata']['fill_record']['last_recorded_at'] = None
        self.assertEqual(a.eval_fill_record(system, [ledger | {'at': ago(minutes=5)}], NOW).status, 'clear')
        self.assertEqual(a.eval_fill_record(system, [ledger | {'at': ago(hours=3)}], NOW).status, 'clear')
        self.assertEqual(a.eval_fill_record(system, [ledger], NOW).status, 'firing')
        # the recorded read: its ledger event (4 fills, 12:01) is before this process started, so no judgement
        self.assertEqual(a.eval_fill_record(load('system'), load('activity')['items'], NOW).status, 'clear')

    def test_venue_read_failing_for_more_than_an_hour(self):
        system, desk = uptime(load('system'), 5.0), load('desk')
        rows = {r['venue']: r for r in system['marketdata']['health']}
        rows['okx'].update(error=f'ExchangeError: {SECRET}', last_quote_at=ago(minutes=70))
        rows['kraken'].update(last_quote_at=ago(minutes=30))  # stale, but for less than an hour
        desk['accounts']['okx_demo'] = {'env': 'demo', 'keys': True, 'error': 'HTTPError 503', 'failed_at': ago(minutes=1),
                                        'last_ok_at': ago(hours=2)}
        next(v for v in desk['venues'] if v['id'] == 'bybit')['connected'] = False
        r = a.eval_venue_read(system, desk, NOW)
        self.assertEqual(sorted(r.items), ['account:bybit', 'account:okx', 'feed:okx'])
        self.assertEqual(r.items['feed:okx']['text'], 'okx mainnet market data failing since 11:04 UTC (ExchangeError)')
        self.assertEqual(r.items['account:okx']['text'], 'OKX account read failing since 10:14 UTC (HTTPError HTTP 503)')
        self.assertIn('Bybit account read failing since 07:14 UTC (not connected)', r.items['account:bybit']['text'])
        self.assertNotIn(SECRET, json.dumps(r.items))
        # the same failures 50 minutes in: not yet
        desk['accounts']['okx_demo']['last_ok_at'] = ago(minutes=50)
        rows['okx']['last_quote_at'] = ago(minutes=50)
        self.assertEqual(sorted(a.eval_venue_read(uptime(system, 0.5), desk, NOW).items), [])

    def test_error_class(self):
        self.assertEqual(a.error_class('HTTPError: 500 Server Error for url https://x/y?key=abc'), 'HTTPError HTTP 500')
        self.assertEqual(a.error_class('ReadTimeout: HTTPSConnectionPool(...)'), 'ReadTimeout')
        self.assertEqual(a.error_class(None), 'error')


BET = 'KXPAYROLLS-26OCT-T100000'


def kalshi_desk(gate, at=None, **acct):
    """The recorded desk read with the Kalshi demo account's ``entry_gate`` (lab/predmarkets/kalshi_trader.py ``account_view``)."""
    desk = load('desk')
    desk['accounts']['kalshi_demo'] = {'at': at or ago(minutes=1), 'env': 'demo', 'entry_gate': gate, **acct}
    return desk


def blocked(hours, cause='unaccounted_bets', bets=None, reason=None):
    return {'blocked': True, 'cause': cause, 'since': ago(hours=hours), 'reason': reason,
            'bets': [{'ticker': BET, 'close_time': '2026-10-30T14:00:00Z'}] if bets is None else bets}


class KalshiEntries(unittest.TestCase):
    """#465: an unaccounted bet keeps Kalshi demo entries closed until its market closes, weeks maybe; past 2 h of
    closed entries an issue opens and names the bet."""

    def test_an_unaccounted_bet_past_two_hours_opens_an_issue_naming_it(self):
        results = a.evaluate(snapshot(desk=ok(kalshi_desk(blocked(hours=3)))), NOW)
        r = results['kalshi-entries']
        self.assertEqual((r.status, list(r.items)), ('firing', [f'bet:{BET}']))
        self.assertEqual(r.items[f'bet:{BET}']['text'],
                         f"Kalshi demo entries blocked since 09:14 UTC: the positions read does not account for the bot's "
                         f"bet on {BET} (market closes 2026-10-30 14:00 UTC)")
        self.assertEqual(r.items[f'bet:{BET}']['since'], ago(hours=3))
        gh = FakeGitHub()
        done, failed, _ = run(only('kalshi-entries', r), gh)
        self.assertEqual((done, failed), ([('kalshi-entries', 'create')], []))
        issue = gh.issues[0]
        self.assertEqual(issue['title'], '[alert] Kalshi demo entries blocked for more than 2 h')
        self.assertEqual([l['name'] for l in issue['labels']], ['alert', 'alert:kalshi-entries'])
        self.assertIn(BET, issue['body'])
        self.assertIn('kalshi-entries', a.IN_SERVICE)  # the service's hourly job writes it

    def test_closed_for_less_than_two_hours_or_open_is_clear(self):
        for gate in (blocked(hours=1.9), {'blocked': False, 'cause': None, 'bets': [], 'reason': None, 'since': None}):
            self.assertEqual(a.eval_kalshi_entries(kalshi_desk(gate), NOW).status, 'clear', gate)

    def test_judged_at_the_reads_own_time_not_now(self):
        # the account job's last read is 1 h after the gate closed: a stopped job never lengthens the block (jobs says)
        stale = kalshi_desk(blocked(hours=5), at=ago(hours=4))
        self.assertEqual(a.eval_kalshi_entries(stale, NOW).status, 'clear')
        self.assertEqual(a.eval_kalshi_entries(kalshi_desk(blocked(hours=5), at=ago(hours=2, minutes=59)), NOW).status, 'firing')

    def test_reads_that_disagree_have_their_own_item_and_never_print_the_served_text(self):
        r = a.eval_kalshi_entries(kalshi_desk(blocked(hours=3, cause='reads', bets=[], reason=f'boom {SECRET}')), NOW)
        self.assertEqual(list(r.items), ['reads'])
        self.assertIn("reads disagree (stale snapshots)", r.items['reads']['text'])
        self.assertNotIn(SECRET, json.dumps(r.items))

    def test_a_ticker_that_is_not_one_is_counted_not_printed(self):
        bets = [{'ticker': BET, 'close_time': None}, {'ticker': f'<b>{SECRET}</b>', 'close_time': None}]
        r = a.eval_kalshi_entries(kalshi_desk(blocked(hours=3, bets=bets)), NOW)
        self.assertEqual(sorted(r.items), ['bet:' + BET, 'bets'])
        self.assertIn('market closes at an unknown time', r.items['bet:' + BET]['text'])
        self.assertIn('1 of the bot', r.items['bets']['text'])
        self.assertNotIn(SECRET, json.dumps(r.items))

    def test_unknown_never_clear(self):
        failed = load('desk')
        failed['accounts']['kalshi_demo'] = {'error': 'KalshiError: 401', 'failed_at': ago(minutes=5)}
        before = load('desk')
        before['accounts']['kalshi_demo'] = {'at': ago(minutes=1), 'env': 'demo'}  # a service from before #465
        for desk in (failed, before, kalshi_desk({'blocked': True, 'since': None}), kalshi_desk('blocked'), None, []):
            self.assertEqual(a.eval_kalshi_entries(desk, NOW).status, 'unknown', desk)
        bad = {'status': 502, 'body': None, 'error': 'HTTP 502'}
        self.assertEqual(a.evaluate(snapshot(desk=bad), NOW)['kalshi-entries'].status, 'unknown')


class Redirects(unittest.TestCase):
    """A redirect is refused, so the Bearer token never reaches the redirect's target (two local servers)."""

    def serve(self, handler):
        from http.server import HTTPServer
        import threading
        server = HTTPServer(('127.0.0.1', 0), handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return f'http://127.0.0.1:{server.server_port}'

    def test_redirect_is_refused_and_the_token_not_forwarded(self):
        from http.server import BaseHTTPRequestHandler
        seen = []

        class Target(BaseHTTPRequestHandler):
            def do_GET(self):
                seen.append(self.headers.get('Authorization'))
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b'{}')

            def log_message(self, *_):
                pass

        target = self.serve(Target)

        class Redirect(Target):
            def do_GET(self):
                self.send_response(302)
                self.send_header('Location', target + '/steal')
                self.end_headers()

        origin = self.serve(Redirect)
        r = a.fetch(origin + '/api/system', SECRET, timeout=5, retry_wait=0)
        self.assertEqual((r['status'], r['body'], r['error']), (302, None, 'redirect refused (HTTP 302)'))
        self.assertEqual(seen, [], 'the redirect target was never asked, so it never saw the token')
        self.assertEqual(a.fetch(target + '/api/system', SECRET, timeout=5, retry_wait=0)['error'], None)
        self.assertEqual(seen, ['Bearer ' + SECRET], 'the direct read does carry it')


class Cadence(unittest.TestCase):
    def test_thresholds_fit_the_hourly_schedule(self):
        wf = (Path(__file__).resolve().parents[2] / '.github' / 'workflows' / 'alerts.yml').read_text()
        self.assertIn('- cron: "7 * * * *"', wf)
        hour = timedelta(hours=1)
        self.assertGreater(a.ACTIVITY_WINDOW, hour, 'a run must see back past the previous hourly run')
        self.assertGreater(a.ACTIVITY_CLEAR, a.ACTIVITY_WINDOW, 'a closed activity issue must not re-count its events')
        self.assertGreater(a.CLEAR_AFTER, hour, 'close on the second clean run, not the first')
        self.assertLess(a.CLEAR_AFTER, 2 * hour)
        # The service's job runs hourly (terminal/scheduler.py CADENCE): it hands over after one missed run, and
        # alerts-stale opens only after two, so one failure (good runs about 120 min apart) never opens it (QA #514 M1).
        self.assertGreater(a.IN_SERVICE_FRESH, hour)
        self.assertGreater(a.ALERTS_STALE, 2 * hour + timedelta(minutes=15))
        self.assertLess(a.ALERTS_STALE, 3 * hour)


class Lifecycle(unittest.TestCase):
    JOB = a.Result('firing', {'job:hedge': {'text': 'hedge: failing (HTTPError HTTP 500), last run 12:13 UTC'}})

    def test_open_creates_one_labelled_issue(self):
        gh = FakeGitHub()
        done, failed, lines = run(only('jobs', self.JOB), gh)
        self.assertEqual((done, failed), ([('jobs', 'create')], []))
        issue = gh.issues[0]
        self.assertEqual(issue['title'], '[alert] Jobs failing or stale')
        self.assertEqual([l['name'] for l in issue['labels']], ['alert', 'alert:jobs'])
        self.assertIn(('label', 'alert'), gh.calls)
        self.assertIn('- hedge: failing (HTTPError HTTP 500), last run 12:13 UTC (since 12:14 UTC)', issue['body'])
        state = a.state_of(issue)
        self.assertEqual((state['opened'], state['last_notified']), (a.iso(NOW), a.iso(NOW)))
        self.assertEqual(gh.comments, [])

    def test_repeat_inside_six_hours_only_refreshes_the_body(self):
        gh = FakeGitHub()
        run(only('jobs', self.JOB), gh)
        for minutes in (60, 120, 300):
            done, _, _ = run(only('jobs', self.JOB), gh, now=NOW + timedelta(minutes=minutes))
            self.assertEqual(done, [('jobs', 'update')])
        self.assertEqual(gh.comments, [])
        self.assertEqual(a.state_of(gh.issues[0])['items']['job:hedge']['since'], a.iso(NOW), 'the start is kept')

    def test_repeat_after_six_hours_comments_once(self):
        gh = FakeGitHub()
        run(only('jobs', self.JOB), gh)
        later = NOW + timedelta(hours=6, minutes=5)
        done, _, _ = run(only('jobs', self.JOB), gh, now=later)
        self.assertEqual(done, [('jobs', 'comment'), ('jobs', 'update')])
        self.assertTrue(gh.comments[0][1].startswith('Still firing at 18:19 UTC: hedge: failing'))
        done, _, _ = run(only('jobs', self.JOB), gh, now=later + timedelta(hours=1))
        self.assertEqual(done, [('jobs', 'update')], 'rate limit restarts from the comment')
        self.assertEqual(len(gh.comments), 1)

    def close_after_clear(self, gh):
        """Clear hourly runs until the issue closes: at +6 h, the rate limit after the opening notification."""
        for hours in range(1, 7):
            run(only('jobs', a.Result('clear')), gh, now=NOW + timedelta(hours=hours))

    def test_clear_waits_then_closes_with_a_comment(self):
        gh = FakeGitHub()
        run(only('jobs', self.JOB), gh)
        clear = only('jobs', a.Result('clear'))
        done, _, _ = run(clear, gh, now=NOW + timedelta(hours=1))
        self.assertEqual(done, [('jobs', 'update')], 'the first clean hourly run: not yet (CLEAR_AFTER 90 min)')
        self.assertIn('clear since 13:14 UTC, closes at 18:14 UTC if it stays clear', gh.issues[0]['body'])
        for hours in (2, 3, 4, 5):  # clear long enough, but inside 6 h of the opening notification: open and quiet
            done, _, _ = run(clear, gh, now=NOW + timedelta(hours=hours))
            self.assertEqual(done, [('jobs', 'update')])
        self.assertEqual((gh.issues[0]['state'], gh.comments), ('open', []))
        done, _, _ = run(clear, gh, now=NOW + timedelta(hours=6))
        self.assertEqual(done, [('jobs', 'comment'), ('jobs', 'close')])
        self.assertEqual(gh.issues[0]['state'], 'closed')
        self.assertEqual(gh.comments[-1][1], 'Cleared: not seen since 12:14 UTC; condition cleared at 13:14 UTC. Closing.')
        self.assertIn('resolved', a.state_of(gh.issues[0]))
        done, _, _ = run(clear, gh, now=NOW + timedelta(hours=7))
        self.assertEqual(done, [], 'nothing to do once closed')

    def test_a_steady_issue_closes_once_clear_for_90_minutes(self):
        state = {'class': 'jobs', 'items': {}, 'opened': ago(hours=20), 'last_seen': ago(minutes=100), 'last_notified': ago(hours=8)}
        gh = FakeGitHub([issue_for('jobs', state)])
        done, _, _ = run(only('jobs', a.Result('clear')), gh)
        self.assertEqual(done, [('jobs', 'comment'), ('jobs', 'close')], 'past both the clear time and the rate limit')
        self.assertEqual(a.state_of(gh.issues[0])['fixed_at'], a.iso(NOW), 'closed on its first clear run: that run')

    def test_the_first_clear_run_stores_fixed_at_and_the_close_keeps_it(self):  # #2268: ops/dora.py's time to restore
        gh = FakeGitHub()
        run(only('jobs', self.JOB), gh)
        self.assertNotIn('fixed_at', a.state_of(gh.issues[0]), 'firing: not fixed')
        clear = only('jobs', a.Result('clear'))
        run(clear, gh, now=NOW + timedelta(hours=1))
        self.assertEqual(a.state_of(gh.issues[0])['fixed_at'], a.iso(NOW + timedelta(hours=1)))
        run(clear, gh, now=NOW + timedelta(hours=2))
        self.assertEqual(a.state_of(gh.issues[0])['fixed_at'], a.iso(NOW + timedelta(hours=1)), 'the first clear run')
        self.close_after_clear(gh)
        state = a.state_of(gh.issues[0])
        self.assertEqual((gh.issues[0]['state'], state['fixed_at']), ('closed', a.iso(NOW + timedelta(hours=1))))
        self.assertNotIn('clear_since', state)
        self.assertIn('condition cleared at 13:14 UTC', gh.comments[-1][1])

    def test_a_re_fire_before_the_close_drops_fixed_at(self):
        gh = FakeGitHub()
        run(only('jobs', self.JOB), gh)
        clear = only('jobs', a.Result('clear'))
        run(clear, gh, now=NOW + timedelta(hours=1))
        run(only('jobs', self.JOB), gh, now=NOW + timedelta(hours=2))
        state = a.state_of(gh.issues[0])
        self.assertNotIn('fixed_at', state)
        self.assertNotIn('clear_since', state)
        for hours in range(3, 9):
            run(clear, gh, now=NOW + timedelta(hours=hours))
        self.assertEqual(gh.issues[0]['state'], 'closed')
        self.assertEqual(a.state_of(gh.issues[0])['fixed_at'], a.iso(NOW + timedelta(hours=3)), 'the clear after the re-fire')
        self.assertIn('condition cleared at 15:14 UTC', gh.comments[-1][1])

    def test_an_issue_clear_before_fixed_at_existed_takes_its_clear_since(self):
        state = {'class': 'jobs', 'items': {}, 'opened': ago(hours=20), 'last_seen': ago(minutes=100),
                 'last_notified': ago(hours=8), 'clear_since': ago(minutes=40)}
        gh = FakeGitHub([issue_for('jobs', state)])
        run(only('jobs', a.Result('clear')), gh)
        self.assertEqual(a.state_of(gh.issues[0])['fixed_at'], ago(minutes=40))
        self.assertIn('condition cleared at 11:34 UTC', gh.comments[-1][1])

    def test_a_flapping_condition_notifies_at_most_once_per_six_hours(self):  # QA's test on #105 (failed at 1390c2d)
        gh = FakeGitHub()
        for h in range(24):                                   # fires 1 run in 3, all day
            res = only('jobs', self.JOB if h % 3 == 0 else a.Result('clear'))
            run(res, gh, now=NOW + timedelta(hours=h))
        self.assertLessEqual(len(gh.comments), 4, gh.comments)
        closes = [c for c in gh.calls if c[0] == 'update' and 'state' in c[2]]
        self.assertLessEqual(len(closes), 8, closes)          # close + reopen state changes, one pair per 6 h at most

    def test_other_flapping_patterns_stay_within_the_budget(self):
        """48 hourly runs: at most one close/reopen pair (after which the class is marked flapping and stays open),
        then one comment per 6 h."""
        patterns = {'fire 1, clear 2, fire 1': lambda h: h % 4 in (0, 3), 'alternate': lambda h: h % 2 == 0,
                    'fire 1, clear 4': lambda h: h % 5 == 0, 'fire 2, clear 3': lambda h: h % 5 < 2,
                    'fire 1 in 3': lambda h: h % 3 == 0}
        for name, fires in patterns.items():
            gh = FakeGitHub()
            for h in range(48):
                run(only('jobs', self.JOB if fires(h) else a.Result('clear')), gh, now=NOW + timedelta(hours=h))
            states = [c for c in gh.calls if c[0] == 'update' and 'state' in c[2]]
            self.assertLessEqual(len(states), 2, f'{name}: {states}')
            self.assertLessEqual(len(gh.comments), 2 + 48 // 6, f'{name}: {len(gh.comments)} comments in 48 h')
            self.assertEqual(len(gh.issues), 1, name)

    def test_a_reopened_issue_needs_six_clear_hours_to_close_again(self):
        gh = FakeGitHub()
        run(only('jobs', self.JOB), gh)
        self.close_after_clear(gh)
        for hours in range(7, 13):  # reopened at +7 h (flapping), then fires until +12 h
            run(only('jobs', self.JOB), gh, now=NOW + timedelta(hours=hours))
        self.assertTrue(a.state_of(gh.issues[0])['flapping'])
        # the rate limit after the reopen passes at +13 h and 90 min clear at +13 h 30, but a flapping issue needs
        # 6 h clear: open and quiet until +18 h
        for hours in range(13, 18):
            done, _, _ = run(only('jobs', a.Result('clear')), gh, now=NOW + timedelta(hours=hours))
            self.assertEqual(done, [('jobs', 'update')], hours)
        done, _, _ = run(only('jobs', a.Result('clear')), gh, now=NOW + timedelta(hours=18))
        self.assertEqual(done, [('jobs', 'comment'), ('jobs', 'close')])

    def test_firing_again_soon_after_our_close_reopens_the_same_issue(self):
        gh = FakeGitHub()
        run(only('jobs', self.JOB), gh)
        self.close_after_clear(gh)
        done, _, _ = run(only('jobs', self.JOB), gh, now=NOW + timedelta(hours=7))
        self.assertEqual(done, [('jobs', 'reopen'), ('jobs', 'comment')])
        self.assertEqual((len(gh.issues), gh.issues[0]['state']), (1, 'open'))
        self.assertNotIn('resolved', a.state_of(gh.issues[0]))
        self.assertTrue(gh.comments[-1][1].startswith('Firing again at 19:14 UTC'))

    def test_firing_long_after_our_close_opens_a_new_issue(self):
        gh = FakeGitHub()
        run(only('jobs', self.JOB), gh)
        self.close_after_clear(gh)
        done, _, _ = run(only('jobs', self.JOB), gh, now=NOW + timedelta(hours=13))
        self.assertEqual(done, [('jobs', 'create')])
        self.assertEqual([i['state'] for i in gh.issues], ['closed', 'open'])

    def test_closed_by_a_person_is_muted_for_six_hours(self):
        state = {'class': 'jobs', 'items': {}, 'opened': ago(hours=2), 'last_seen': ago(minutes=30), 'last_notified': ago(hours=2)}
        gh = FakeGitHub([issue_for('jobs', state, open_=False)])
        done, _, _ = run(only('jobs', self.JOB), gh)
        self.assertEqual(done, [('jobs', 'muted')])
        self.assertEqual(gh.calls, [])
        done, _, _ = run(only('jobs', self.JOB), gh, now=NOW + timedelta(hours=4, minutes=1))
        self.assertEqual(done, [('jobs', 'create')])

    def test_unknown_changes_nothing_even_with_an_open_issue(self):
        state = {'class': 'jobs', 'items': {}, 'opened': ago(hours=9), 'last_seen': ago(hours=9), 'last_notified': ago(hours=9)}
        gh = FakeGitHub([issue_for('jobs', state)])
        done, _, _ = run(only('jobs', a.UNKNOWN), gh)
        self.assertEqual((done, gh.calls), ([], []))

    def test_dry_run_writes_nothing(self):
        gh = FakeGitHub()
        done, _, lines = run(a.evaluate(snapshot(healthz={'status': 502, 'body': None, 'error': 'HTTP 502'}), NOW), gh, dry_run=True)
        self.assertEqual(done, [('healthz', 'create')])
        self.assertEqual(gh.calls, [])
        self.assertEqual(lines, ['[dry-run] healthz: create: /healthz unreachable or failing (HTTP 502)'])

    def test_a_github_failure_on_one_class_does_not_stop_the_others(self):
        gh = FakeGitHub(fail_on='alert:healthz')
        results = {c: a.UNKNOWN for c in a.CLASSES}
        results['healthz'] = a.Result('firing', {'down': {'text': '/healthz unreachable or failing (HTTP 502)'}})
        results['jobs'] = self.JOB
        done, failed, lines = run(results, gh)
        self.assertEqual(failed, ['healthz'])
        self.assertIn(('jobs', 'create'), done)
        self.assertEqual(lines[-2], '::error::healthz: GitHub call failed (RuntimeError)')
        self.assertNotIn(SECRET, '\n'.join(lines))

    def test_each_class_keeps_to_its_own_issue(self):
        gh = FakeGitHub()
        results = a.evaluate(snapshot(healthz={'status': None, 'body': None, 'error': 'URLError'}), NOW)
        results['jobs'] = self.JOB
        run(results, gh)
        run(results, gh, now=NOW + timedelta(hours=1))
        self.assertEqual(sorted(a.class_of(i) for i in gh.issues), ['healthz', 'jobs'])


class LatchedKills(unittest.TestCase):
    """#860: a latched kill is a steady state, not a new sighting. The class notifies once when the set of latched
    kills changes (a kill newly latched, or revived) and is otherwise quiet: no "Still firing" repeat while that set is
    unchanged. A ``near:`` item keeps the 6 h repeat (a drawdown moving toward its kill is news). The body keeps
    listing every latched kill. The watchdog's kill-rule items follow the same rule."""
    LATCHED = {'kill:news-drift': {'text': 'News drift: kill rule latched, stopped until revived by hand'}}
    SECOND = {'kill:kalshi-weather': {'text': 'Kalshi weather: kill rule latched, stopped until revived by hand'}}
    NEAR = {'near:crypto-trend': {'text': 'Crypto trend: drawdown -21.0% is 84% of its -25% kill rule'}}

    def at(self, gh, hours, items):
        done, _, _ = run(only('kill-rule', a.FIRING(items)), gh, now=NOW + timedelta(hours=hours))
        return done

    def test_one_latched_kill_is_acknowledged_once_and_then_only_the_body_is_refreshed(self):
        gh = FakeGitHub()
        self.assertEqual(self.at(gh, 0, self.LATCHED), [('kill-rule', 'create')])
        for hours in (6, 12, 18):  # three runs 6 h apart, nothing changed: silent (#535 had 18 "Still firing" comments)
            self.assertEqual(self.at(gh, hours, self.LATCHED), [('kill-rule', 'update')], f'+{hours} h')
        self.assertEqual(gh.comments, [])
        issue = gh.issues[0]
        self.assertIn('- News drift: kill rule latched, stopped until revived by hand (since 2026-09-26 12:14 UTC)\n',
                      issue['body'], 'the body still lists the latched kill with its sleeve and the revive-by-hand note')
        self.assertEqual(a.state_of(issue)['acknowledged'], ['kill:news-drift'], 'kept in the marker: a restart does not re-notify')

    def test_a_second_kill_latching_comments_once_naming_it(self):
        gh = FakeGitHub()
        self.at(gh, 0, self.LATCHED)
        self.assertEqual(self.at(gh, 1, {**self.LATCHED, **self.SECOND}), [('kill-rule', 'comment'), ('kill-rule', 'update')],
                         'a newly latched kill notifies at once, inside the rate limit')
        self.assertEqual(gh.comments[-1][1], 'Latched kills changed at 13:14 UTC: newly latched: Kalshi weather: kill rule '
                                             'latched, stopped until revived by hand')
        self.assertEqual(self.at(gh, 7, {**self.LATCHED, **self.SECOND}), [('kill-rule', 'update')], 'then quiet again')
        self.assertEqual(self.at(gh, 13, {**self.LATCHED, **self.SECOND}), [('kill-rule', 'update')])
        self.assertEqual(len(gh.comments), 1)
        self.assertIn('- Kalshi weather: kill rule latched', gh.issues[0]['body'])
        self.assertIn('- News drift: kill rule latched', gh.issues[0]['body'])

    def test_a_revived_kill_comments_once_naming_it(self):
        gh = FakeGitHub()
        self.at(gh, 0, {**self.LATCHED, **self.SECOND})
        self.assertEqual(self.at(gh, 7, {**self.LATCHED, **self.SECOND}), [('kill-rule', 'update')])
        self.assertEqual(self.at(gh, 8, self.LATCHED), [('kill-rule', 'comment'), ('kill-rule', 'update')])
        self.assertEqual(gh.comments[-1][1], 'Latched kills changed at 20:14 UTC: revived: Kalshi weather')
        self.assertEqual(self.at(gh, 15, self.LATCHED), [('kill-rule', 'update')])
        self.assertEqual(len(gh.comments), 1)
        self.assertNotIn('Kalshi weather', gh.issues[0]['body'])
        self.assertEqual(a.state_of(gh.issues[0])['acknowledged'], ['kill:news-drift'])

    def test_an_issue_open_before_this_rule_has_already_announced_its_latched_kills(self):
        state = {'class': 'kill-rule', 'opened': ago(hours=30), 'last_seen': ago(hours=1), 'last_notified': ago(hours=7),
                 'items': {'kill:news-drift': {**self.LATCHED['kill:news-drift'], 'since': ago(hours=30)}}}  # no acknowledged
        gh = FakeGitHub([issue_for('kill-rule', state)])
        self.assertEqual(self.at(gh, 0, self.LATCHED), [('kill-rule', 'update')], 'the deploy adds no comment to #535')
        self.assertEqual(a.state_of(gh.issues[0])['acknowledged'], ['kill:news-drift'])
        self.assertEqual(self.at(gh, 1, {**self.LATCHED, **self.SECOND}), [('kill-rule', 'comment'), ('kill-rule', 'update')])

    def test_the_last_kill_revived_clears_the_class_as_before(self):
        gh = FakeGitHub()
        self.at(gh, 0, self.LATCHED)
        for hours in range(1, 7):
            done, _, _ = run(only('kill-rule', a.Result('clear')), gh, now=NOW + timedelta(hours=hours))
        self.assertEqual(done, [('kill-rule', 'comment'), ('kill-rule', 'close')])
        self.assertTrue(gh.comments[-1][1].startswith('Cleared: not seen since 12:14 UTC'))
        self.assertEqual(len(gh.comments), 1)

    def test_a_near_item_keeps_the_six_hour_repeat_beside_a_latched_kill(self):
        gh = FakeGitHub()
        self.at(gh, 0, {**self.LATCHED, **self.NEAR})
        self.assertEqual(self.at(gh, 3, {**self.LATCHED, **self.NEAR}), [('kill-rule', 'update')], 'inside the rate limit')
        self.assertEqual(self.at(gh, 7, {**self.LATCHED, **self.NEAR}), [('kill-rule', 'comment'), ('kill-rule', 'update')])
        self.assertEqual(gh.comments[-1][1], 'Still firing at 19:14 UTC: Crypto trend: drawdown -21.0% is 84% of its -25% '
                                             'kill rule (1 latched kill unchanged, listed in the body)')
        self.assertEqual(self.at(gh, 8, {**self.LATCHED, **self.NEAR}), [('kill-rule', 'update')])
        self.assertEqual(self.at(gh, 14, {**self.LATCHED, **self.NEAR}), [('kill-rule', 'comment'), ('kill-rule', 'update')])
        self.assertEqual(len(gh.comments), 2)
        self.assertEqual(self.at(gh, 15, self.LATCHED), [('kill-rule', 'update')], 'the near item clearing is not a change of the latched set')

    def test_the_watchdog_acknowledges_a_latched_kill_once_too(self):  # #568
        gh = FakeGitHub()

        def at(hours, **classes):
            results = {c: a.UNKNOWN for c in a.IN_SERVICE}
            results.update({c: a.FIRING(items) for c, items in classes.items()})
            return a.reconcile({'watchdog': a.watchdog_result(results)}, gh.alert_issues(), gh,
                               NOW + timedelta(hours=hours), log=[].append, owned=a.OWNED['workflow'])[0]
        self.assertEqual(at(0, **{'kill-rule': self.LATCHED}), [('watchdog', 'create')])
        for hours in (6, 12, 18):
            self.assertEqual(at(hours, **{'kill-rule': self.LATCHED}), [('watchdog', 'update')], f'+{hours} h')
        self.assertEqual(gh.comments, [])
        self.assertEqual(at(19, **{'kill-rule': {**self.LATCHED, **self.SECOND}}), [('watchdog', 'comment'), ('watchdog', 'update')])
        self.assertEqual(gh.comments[-1][1], 'Latched kills changed at 07:14 UTC: newly latched: kill-rule: Kalshi weather: '
                                             'kill rule latched, stopped until revived by hand')
        self.assertEqual(at(20, api={}), [('watchdog', 'update')], 'kill-rule not judged: carried, not a change')
        self.assertEqual(at(21, **{'kill-rule': self.LATCHED}), [('watchdog', 'comment'), ('watchdog', 'update')])
        self.assertEqual(gh.comments[-1][1], 'Latched kills changed at 09:14 UTC: revived: Kalshi weather')
        jobs = {'job:ledger': {'text': 'Trade ledger sync: failing'}}
        self.assertEqual(at(22, jobs=jobs, **{'kill-rule': self.LATCHED}), [('watchdog', 'comment'), ('watchdog', 'update')])
        self.assertEqual(gh.comments[-1][1], 'Firing at 10:14 UTC: jobs: Trade ledger sync: failing', 'a new class, not the kill')
        self.assertEqual(at(29, jobs=jobs, **{'kill-rule': self.LATCHED}), [('watchdog', 'comment'), ('watchdog', 'update')])
        self.assertEqual(gh.comments[-1][1], 'Firing at 17:14 UTC: jobs: Trade ledger sync: failing', 'jobs repeats; the kill does not')
        self.assertIn('- kill-rule: News drift: kill rule latched, stopped until revived by hand', gh.issues[0]['body'])


class ActivityLifecycle(unittest.TestCase):
    def events(self, *specs):
        return [{'id': i, 'at': at, 'kind': 'error', 'message': msg} for i, at, msg in specs]

    def result(self, now, *specs):
        return only('activity-errors', a.eval_activity(self.events(*specs), now))

    def test_open_count_repeat_and_clear(self):
        gh = FakeGitHub()
        e1 = ('e1', ago(minutes=40), 'hedge failed: HTTPError: 500')
        e2 = ('e2', ago(minutes=10), 'hedge failed: HTTPError: 500 (repeated 20× since last reported)')
        done, _, _ = run(self.result(NOW, e1, e2), gh)
        self.assertEqual(done, [('activity-errors', 'create')])
        body = gh.issues[0]['body']
        self.assertIn('- hedge: HTTPError HTTP 500: 22× (first 11:34 UTC, last 12:04 UTC)', body)

        # the next run sees the same two events: nothing new, the issue stays open and is not re-counted
        t1 = NOW + timedelta(hours=1)
        done, _, _ = run(self.result(t1, e1, e2), gh, now=t1)
        self.assertEqual(done, [('activity-errors', 'update')])
        self.assertIn('22×', gh.issues[0]['body'])

        # a new event inside the rate limit: counted in the body, no comment
        e3 = ('e3', a.iso(t1 + timedelta(minutes=20)), 'scanners failed: ReadTimeout: x (repeated 2× since last reported)')
        t2 = t1 + timedelta(hours=1)
        done, _, _ = run(self.result(t2, e1, e2, e3), gh, now=t2)
        self.assertEqual(done, [('activity-errors', 'update')])
        self.assertIn('- scanners: ReadTimeout: 3×', gh.issues[0]['body'])
        self.assertEqual(gh.comments, [])

        # the last event is at NOW + 1 h 20, so ACTIVITY_CLEAR (3 h) passes at NOW + 4 h 20; the rate limit after the
        # opening notification passes at NOW + 6 h. Open and quiet until then, closed at NOW + 6 h.
        for n in (1, 2, 3):
            t = t2 + timedelta(hours=n)
            done, _, _ = run(self.result(t, e1, e2, e3), gh, now=t)
            self.assertEqual(done, [('activity-errors', 'update')])
        t3 = t2 + timedelta(hours=4)
        done, _, _ = run(self.result(t3), gh, now=t3)
        self.assertEqual(done, [('activity-errors', 'comment'), ('activity-errors', 'close')])

    def test_a_late_hourly_run_still_sees_the_events_since_the_last_one(self):
        gh = FakeGitHub()
        late = ('late', ago(minutes=140), 'hedge failed: HTTPError: 500 (repeated 2× since last reported)')  # previous run dropped
        done, _, _ = run(self.result(NOW, late), gh)
        self.assertEqual(done, [('activity-errors', 'create')])

    def test_events_counted_by_a_closed_issue_are_not_new(self):
        gh = FakeGitHub()
        e1 = ('e1', ago(minutes=40), 'hedge failed: HTTPError: 500 (repeated 2× since last reported)')
        run(self.result(NOW, e1), gh)
        gh.issues[0]['state'] = 'closed'  # closed by a person, 7 h later nothing new arrives
        t = NOW + timedelta(minutes=20)
        done, _, _ = run(self.result(t, e1), gh, now=t)
        self.assertEqual(done, [])


class NavDivergenceLifecycle(unittest.TestCase):
    """#592 RISK: a sleeve whose NAVs can no longer be compared is unknown, never clear, so the issue it fired stays
    open, with its item marked not checked this run, until a valid comparison is within the bar."""
    A, B = 'crypto-trend', 'crypto-trend-basket'
    APART = [('2026-09-26', 1.0, 1.0), ('2026-09-28', 1.05, 1.0)]  # +5.0 pp: fires
    WITHIN = [('2026-09-26', 1.0, 1.0), ('2026-09-28', 1.01, 1.0), ('2026-09-29', 1.012, 1.001)]  # +1.1 pp
    GONE = []  # what lab/desk/alphas.py serves once the valuation ledger is gone: no records
    ONE = [('2026-09-29', 1.0, 1.0)]  # a single valuation with both NAVs (a new epoch's first): no comparison
    A_ITEM = ('Crypto trend: model NAV +5.0% vs fill NAV +0.0% since 2026-09-26 (+5.0 pp, as of 2026-09-28); its -25% '
              'kill reads the model NAV; ' + BROKER)
    CREATE, UPDATE = [('nav-divergence', 'create')], [('nav-divergence', 'update')]
    CLOSE = [('nav-divergence', 'comment'), ('nav-divergence', 'close')]

    def evaluate(self, a_rows, b_rows=None):
        desk = load('desk')
        by_id = {x['id']: x for x in desk['alphas']}
        by_id[self.A]['forward_fill'] = fill_nav(a_rows)
        by_id[self.B]['forward_fill'] = fill_nav(self.WITHIN if b_rows is None else b_rows)
        return a.eval_nav_divergence(desk)

    def step(self, gh, hours, a_rows, b_rows=None):
        return run(only('nav-divergence', self.evaluate(a_rows, b_rows)), gh, now=NOW + timedelta(hours=hours))[0]

    def test_unknown_opens_nothing(self):
        self.assertEqual(self.step(FakeGitHub(), 0, self.GONE), [])

    def test_a_firing_sleeve_whose_history_goes_missing_or_short_keeps_the_issue_open(self):
        for why, rows in (('missing', self.GONE), ('insufficient', self.ONE)):
            with self.subTest(why):
                gh = FakeGitHub()
                self.assertEqual(self.step(gh, 0, self.APART), self.CREATE)
                for hours in range(1, 13):  # twice past the 6 h a clear issue would need to close
                    self.assertEqual(self.step(gh, hours, rows), self.UPDATE, hours)
                issue, state = gh.issues[0], a.state_of(gh.issues[0])
                self.assertEqual((issue['state'], gh.comments), ('open', []), 'never cleared, never announced again')
                self.assertIn(f'- {self.A_ITEM} (not checked this run)\n', issue['body'])
                self.assertEqual((state['last_seen'], state['carried']), (a.iso(NOW), ['diverge:crypto-trend']),
                                 'a run that only carries the item is not a sighting')
                self.assertNotIn('clear since', issue['body'])

    def test_mixed_a_unknown_while_b_fires_then_b_clears_stays_open_for_a(self):
        gh = FakeGitHub()
        self.assertEqual(self.step(gh, 0, self.APART), self.CREATE)
        self.assertEqual(self.step(gh, 1, self.GONE, self.APART), self.UPDATE)  # A unknown, B fires
        state = a.state_of(gh.issues[0])
        self.assertEqual(sorted(state['items']), ['diverge:crypto-trend', 'diverge:crypto-trend-basket'], 'A is kept')
        self.assertEqual(state['carried'], ['diverge:crypto-trend'])
        self.assertIn(f'- {self.A_ITEM} (not checked this run)\n', gh.issues[0]['body'])
        self.assertIn('- Crypto basket trend: model NAV +5.0% vs fill NAV +0.0%', gh.issues[0]['body'])
        for hours in range(2, 14):  # B within the bar again; A still cannot be compared
            self.assertEqual(self.step(gh, hours, self.GONE), self.UPDATE, hours)
        state = a.state_of(gh.issues[0])
        self.assertEqual((gh.issues[0]['state'], sorted(state['items'])), ('open', ['diverge:crypto-trend']),
                         'B has cleared; A is unresolved and holds the issue open')
        self.assertEqual(gh.comments, [])
        self.assertEqual(self.step(gh, 14, self.WITHIN), self.CLOSE, 'A compared again, within the bar: it closes')
        self.assertEqual(gh.comments[-1][1], 'Cleared: not seen since 2026-09-26 13:14 UTC; condition cleared at '
                                             '02:14 UTC. Closing.')

    def test_a_genuine_clear_with_valid_comparisons_closes(self):
        for why, b_rows in (('every sleeve compared', None), ('a sleeve the issue never listed is unknown', self.GONE)):
            with self.subTest(why):
                gh = FakeGitHub()
                self.assertEqual(self.step(gh, 0, self.APART), self.CREATE)
                for hours in range(1, 6):
                    self.assertEqual(self.step(gh, hours, self.WITHIN, b_rows), self.UPDATE, hours)
                self.assertIn('clear since 13:14 UTC', gh.issues[0]['body'])
                self.assertNotIn('(not checked this run)', gh.issues[0]['body'])
                self.assertEqual(self.step(gh, 6, self.WITHIN, b_rows), self.CLOSE)
                self.assertEqual(gh.comments[-1][1],
                                 'Cleared: not seen since 12:14 UTC; condition cleared at 13:14 UTC. Closing.')

    def test_the_watchdog_keeps_a_sleeve_it_could_not_compare(self):
        gh = FakeGitHub()

        def at(hours, a_rows, b_rows=None):
            results = {c: a.UNKNOWN for c in a.IN_SERVICE} | {'nav-divergence': self.evaluate(a_rows, b_rows)}
            return a.reconcile({'watchdog': a.watchdog_result(results)}, gh.alert_issues(), gh, NOW + timedelta(hours=hours),
                               log=[].append, owned=a.OWNED['workflow'])[0]
        self.assertEqual(at(0, self.APART), [('watchdog', 'create')])
        self.assertEqual(at(1, self.GONE, self.APART), [('watchdog', 'update')])  # A unknown, B fires
        body = gh.issues[0]['body']
        self.assertIn(f'- nav-divergence: {self.A_ITEM} (not checked this run)\n', body)
        self.assertIn('- nav-divergence: Crypto basket trend: model NAV +5.0% vs fill NAV +0.0%', body)
        self.assertNotIn('Crypto basket trend: model NAV +5.0% vs fill NAV +0.0% since 2026-09-26 (+5.0 pp, as of 2026-09-28); '
                         'its -25% kill reads the model NAV; ' + BROKER + ' (not checked', body)
        for hours in range(2, 14):
            self.assertEqual(at(hours, self.GONE), [('watchdog', 'update')], hours)
        self.assertEqual((gh.issues[0]['state'], gh.comments), ('open', []), 'kept, never announced again from it')
        self.assertEqual(sorted(a.state_of(gh.issues[0])['items']), ['nav-divergence: diverge:crypto-trend'])
        self.assertEqual(at(14, self.WITHIN), [('watchdog', 'comment'), ('watchdog', 'close')])


class Watchdog(unittest.TestCase):
    """#454: the service runs the check hourly over IN_SERVICE; the workflow (--watchdog) keeps WATCHDOG and takes the
    rest back only while the service's job does not cover it (in_service)."""

    def healthz(self, last=None, **edits):
        return ok(load('healthz') | {'alerts_last_run': last} | edits)

    def system(self, status='fresh', error=None, hours=None):
        system = load('system') if hours is None else uptime(load('system'), hours)  # recorded: 2 min after a deploy
        system['sources'].append({'name': 'Production alerts (ops/jobs/alerts.py, GitHub issues)', 'job': 'alerts',
                                  'status': status, 'error': error, 'updatedAt': ago(minutes=20), 'cadence': 'every 60 min'})
        return system

    def mode(self, healthz, system):
        covered, result, why = a.in_service(healthz, system, NOW)
        return covered, result.status, why, result.items

    def test_the_classes_split_into_one_writer_each(self):
        self.assertEqual(set(a.IN_SERVICE) | set(a.WORKFLOW), set(a.CLASSES))
        self.assertFalse(set(a.IN_SERVICE) & set(a.WORKFLOW), 'one writer per issue (#514 RISK)')
        self.assertEqual(a.OWNED, {'service': a.IN_SERVICE, 'workflow': a.WORKFLOW})
        self.assertEqual(a.WORKFLOW, ('healthz', 'alerts-stale', 'watchdog'))
        self.assertEqual(a.FULL, ('healthz', 'api', 'jobs', 'activity-errors', 'kill-rule', 'nav-divergence', 'crypto-session',
                                  'fill-record', 'venue-read', 'kalshi-entries', 'crypto-venue'),
                         "the full check before #454, plus #468's nav-divergence, #465's kalshi-entries and #2179's "
                         "crypto-venue")

    def test_handover_rule(self):
        stale_401 = 'HTTPError HTTP 401: the alerts check failed'
        cases = [  # (healthz, system) -> (covered, alerts-stale status, why)
            ((self.healthz(ago(minutes=50)), self.system()), (True, 'clear', 'last good run 11:24 UTC')),
            ((self.healthz(None), self.system('missing', hours=0.2)),
             (True, 'clear', 'restarted at 12:02 UTC, first run pending')),  # a deploy: no handover, no race
            # handed over past 90 min, but alerts-stale fires only past 150 min (QA #514 M1)
            ((self.healthz(ago(minutes=91)), self.system()), (False, 'clear', 'late')),
            ((self.healthz(None), self.system('fresh', hours=2.0)), (False, 'clear', 'late')),
            ((self.healthz(ago(minutes=151)), self.system()), (False, 'firing', 'stale')),
            ((self.healthz(None), self.system('fresh', hours=2.6)), (False, 'firing', 'stale')),
            ((self.healthz(ago(minutes=30)), self.system('error', stale_401)), (False, 'clear', 'failing (HTTPError HTTP 401)')),
            ((self.healthz(ago(hours=2)), self.system('error', stale_401)),
             (False, 'clear', 'late, failing (HTTPError HTTP 401)')),
            ((self.healthz(ago(hours=3)), self.system('error', stale_401)),
             (False, 'firing', 'stale, failing (HTTPError HTTP 401)')),
            ((self.healthz(None), self.system('disabled', 'disabled: ALERTS_GITHUB_TOKEN not set')),
             (False, 'clear', 'disabled: ALERTS_GITHUB_TOKEN not set')),
            ((ok(load('healthz')), self.system()),  # a release without the job
             (False, 'unknown', '/healthz does not report the alerts job (unreachable, or an older release)')),
            (({'status': None, 'body': None, 'error': 'URLError'}, self.system()), (False, 'unknown', None)),
            ((self.healthz(ago(minutes=30)), None), (True, 'clear', 'last good run 11:44 UTC')),  # /api/system unreadable
            ((self.healthz(None), None), (False, 'unknown', 'no run reported')),
            ((self.healthz(ago(hours=3)), None), (False, 'firing', 'stale')),
        ]
        for (h, system), (covered, status, why) in cases:
            got = self.mode(h, system)
            self.assertEqual(got[:2], (covered, status), (h['body'] and h['body'].get('alerts_last_run'), got))
            if why:
                self.assertEqual(got[2], why)
        _, _, _, items = self.mode(self.healthz(ago(hours=3)), self.system('error', stale_401))
        self.assertEqual(items['stale']['text'],
                         "the service's alerts job has had no good run since 09:14 UTC; failing (HTTPError HTTP 401)")
        _, _, _, items = self.mode(self.healthz(None), self.system('fresh', hours=3.0))
        self.assertEqual(items['stale']['text'], "the service's alerts job has had no good run since the restart at 09:14 UTC")

    def reads(self, healthz, system):
        """``run``'s reads (no network): /healthz, /api/system and the rest, recorded in ``self.urls``."""
        self.urls = []
        pages = {'/healthz': healthz, '/api/system': ok(system), '/api/desk': ok(load('desk')),
                 '/api/list': ok({'items': load('activity')['items'], 'more': False})}

        def fetch(url, token=None, timeout=a.TIMEOUT, retry_wait=a.RETRY_WAIT):
            path = url.split('://', 1)[1].split('/', 1)[1].split('?')[0]
            self.urls.append('/' + path)
            return pages['/' + path]
        return patch.object(a, 'fetch', side_effect=fetch)

    def run_watchdog(self, healthz, system, gh, dry_run=False):
        lines = []
        with self.reads(healthz, system), patch.object(a, 'GitHub', return_value=gh):
            out = a.run('https://desk.example', a.REPO, 'analyst-token', 'gh-token', dry_run=dry_run, watchdog=True,
                        log=lines.append, now=NOW)
        return out, lines

    def open_issue(self, cls, number):
        state = {'class': cls, 'items': {'x': {'text': 'x', 'since': ago(hours=9)}}, 'opened': ago(hours=9),
                 'last_seen': ago(hours=8), 'last_notified': ago(hours=8)}
        return issue_for(cls, state, number=number)

    def test_while_the_job_covers_them_the_workflow_leaves_the_service_classes_alone(self):
        system = self.system()
        next(s for s in system['sources'] if s['name'] == 'Trade ledger sync').update(status='error', error='HTTPError: 500')
        gh = FakeGitHub([self.open_issue('jobs', 7), self.open_issue('alerts-stale', 8)])
        out, lines = self.run_watchdog(self.healthz(ago(minutes=40), ok=False), system, gh)
        self.assertEqual(self.urls, ['/healthz', '/api/system'], 'no /api/desk or activity read in watchdog mode')
        self.assertEqual(lines[0], 'in-service alerts job: last good run 11:34 UTC: the service owns its classes; the workflow '
                                   'checks only healthz, alerts-stale')
        self.assertEqual(out['done'], [('healthz', 'create'), ('alerts-stale', 'comment'), ('alerts-stale', 'close')])
        self.assertEqual(out['code'], 0)
        self.assertEqual(gh._find(7)['state'], 'open', "the failing job and its open issue are the service's to reconcile")
        self.assertNotIn(('update', 7, ()), gh.calls)
        self.assertEqual([l.split(':')[0].strip() for l in lines[2:5]], ['healthz', 'alerts-stale', 'watchdog'],
                         'only its classes reported')
        self.assertEqual(lines[4], '  watchdog: clear')

    def test_a_stale_job_hands_the_full_check_to_the_workflow_which_reports_it_in_its_own_issue(self):
        """#514 RISK: the workflow's full check of the service's classes goes to its own ``watchdog`` issue, never to
        theirs: an open ``jobs`` issue (the service's last observation) is left exactly as it is."""
        system = self.system('error', 'GitHubError: GitHub calls failed for jobs')
        next(s for s in system['sources'] if s['name'] == 'Trade ledger sync').update(status='error', error='HTTPError: 500')
        gh = FakeGitHub([self.open_issue('jobs', 7)])
        before = copy.deepcopy(gh._find(7))
        out, lines = self.run_watchdog(self.healthz(ago(hours=3)), system, gh)
        self.assertEqual(self.urls[:2], ['/healthz', '/api/system'])
        self.assertEqual(set(self.urls[2:]), {'/api/desk', '/api/list'})
        self.assertEqual(lines[0], "in-service alerts job: stale, failing (GitHubError): full check, reported in the workflow's watchdog issue")
        self.assertEqual(sorted(out['done']), [('alerts-stale', 'create'), ('watchdog', 'create')])
        self.assertEqual((gh._find(7), [c for c in gh.calls if c[1] == 7]), (before, []), "the service's issue: untouched")
        watchdog = next(i for i in gh.issues if a.class_of(i) == 'watchdog')
        self.assertEqual(watchdog['title'], "[alert] The watchdog's full check, while the service's alerts job does not cover it")
        self.assertIn('- jobs: Trade ledger sync: failing (HTTPError HTTP 500)', watchdog['body'])
        self.assertNotIn('Production alerts', watchdog['body'], 'the alerts job is judged by alerts-stale, not by jobs')
        stale = next(i for i in gh.issues if a.class_of(i) == 'alerts-stale')
        self.assertEqual(stale['title'], "[alert] The service's alerts job is stale or failing")
        self.assertIn("the service's alerts job has had no good run since 09:14 UTC; failing (GitHubError)", stale['body'])

    def test_a_disabled_job_is_the_full_check_as_before_with_no_alerts_stale_issue(self):
        gh = FakeGitHub()
        out, lines = self.run_watchdog(self.healthz(None), self.system('disabled', 'disabled: ALERTS_GITHUB_TOKEN not set'), gh)
        self.assertEqual(lines[0], "in-service alerts job: disabled: ALERTS_GITHUB_TOKEN not set: full check, reported in the workflow's watchdog issue")
        self.assertEqual(len(self.urls), 4)
        self.assertEqual((out['done'], gh.issues), ([], []), 'the recorded read is all clear; alerts-stale stays clear')

    def test_the_cli_without_watchdog_always_runs_the_full_check_into_its_own_issues(self):
        gh = FakeGitHub([self.open_issue('alerts-stale', 8), self.open_issue('kill-rule', 9)])
        lines = []
        with self.reads(self.healthz(None), self.system('disabled')), patch.object(a, 'GitHub', return_value=gh):
            out = a.run('https://desk.example/', a.REPO, 'analyst-token', 'gh-token', log=lines.append, now=NOW)
        self.assertEqual(self.urls, ['/healthz', '/api/system', '/api/desk', '/api/list'])
        self.assertEqual(lines[0], 'alerts 2026-09-26T12:14:10+00:00 against https://desk.example/')
        self.assertEqual(lines[1:3], ['  healthz: clear', '  watchdog: clear'])
        self.assertEqual((out['done'], gh.calls), ([], []), "alerts-stale is not judged, and kill-rule is the service's")
        self.assertEqual(lines[-1], 'no issue changes')

    def test_the_service_run_leaves_the_watchdog_classes_alone(self):
        gh = FakeGitHub([self.open_issue('alerts-stale', 8)])
        down = {'status': None, 'body': None, 'error': 'URLError'}
        with self.reads(down, self.system()), patch.object(a, 'GitHub', return_value=gh):
            out = a.run('http://127.0.0.1:8080', a.REPO, 'analyst-token', 'gh-token', writer='service', log=[].append, now=NOW)
        self.assertEqual((out['done'], gh.calls), ([], []), 'healthz fires, but it is the workflow\'s class')

    def test_failures_are_named_by_class_never_by_message(self):
        leak = ValueError(f"Invalid header value b'Bearer {SECRET}\\n'")
        self.assertEqual(a.failure(leak), 'ValueError')
        self.assertEqual(a.failure(urllib.error.HTTPError('https://x', 401, f'Bad credentials {SECRET}', {}, None)),
                         'HTTPError HTTP 401')
        gh = FakeGitHub()
        gh.create = lambda *_: (_ for _ in ()).throw(leak)
        _, failed, lines = run(only('jobs', Lifecycle.JOB), gh)
        self.assertEqual((failed, lines[-1]), (['jobs'], '::error::jobs: GitHub call failed (ValueError)'))
        self.assertNotIn(SECRET, '\n'.join(lines))

    def test_the_image_ships_the_script_and_the_workflow_runs_the_watchdog(self):
        root = Path(__file__).resolve().parents[2]
        self.assertIn('\nCOPY ops/jobs/ ./ops/jobs/\n', (root / 'Dockerfile').read_text())
        ignore = (root / '.dockerignore').read_text().split('\n')
        self.assertLess(ignore.index('**'), ignore.index('!ops/jobs/**'), 're-included after the catch-all')
        from ops import release_notes
        self.assertTrue(release_notes.watched('ops/jobs/alerts.py', release_notes.load_patterns(
            str(root / '.github' / 'workflows' / 'deploy.yml'))), 'a change to it redeploys production')
        workflow = (root / '.github' / 'workflows' / 'alerts.yml').read_text()
        self.assertIn('run: python3 ops/jobs/alerts.py --watchdog $DRY_RUN', workflow)
        # One writer per issue needs each writer's runs to be serial (#514 RISK): the workflow's runs queue in one
        # concurrency group, and production runs one desk container on one VM (ADR 0031).
        self.assertIn('\nconcurrency:\n  group: alerts\n  cancel-in-progress: false\n', workflow)

    def test_one_failed_run_hands_over_at_once_but_opens_alerts_stale_only_past_150_min(self):
        """QA #514 M1: a good run at +0 and one failed run at +60 (the row says error; the last good run stays +0, the
        next is due about +120). Every watchdog read takes the full check back, but only the one past 150 min opens
        alerts-stale (the reads at +91 and +120 opened it at 3ae88e5)."""
        gh = FakeGitHub()
        failed = self.system('error', 'GitHubError: GitHub calls failed for jobs')
        for minutes, opened in ((91, []), (120, []), (151, [('alerts-stale', 'create')])):
            out, lines = self.run_watchdog(self.healthz(ago(minutes=minutes)), copy.deepcopy(failed), gh)
            self.assertTrue(lines[0].endswith(": full check, reported in the workflow's watchdog issue"), lines[0])
            self.assertEqual([d for d in out['done'] if d[0] == 'alerts-stale'], opened, f'+{minutes} min')
        self.assertIn("no good run since 09:43 UTC; failing (GitHubError)", gh.issues[0]['body'])

    def test_the_alerts_jobs_own_failures_are_not_activity_errors(self):
        """QA #514 M2: run_job logs 'alerts failed: ...' only for a failure within the scheduler's wait; alerts-stale
        judges the job either way, so activity-errors leaves those lines out, as jobs leaves out its row."""
        messages = ['alerts failed: HTTPError HTTP 502: the alerts check failed',
                    'alerts failed: StillRunning: the alerts check started 2026-09-26T11:00:00+00:00 has not finished; '
                    'no second one starts (repeated 2× since last reported)',
                    'hedge failed: HTTPError: 500 (repeated 2× since last reported)']
        events = [{'id': f'e{i}', 'at': ago(minutes=5), 'kind': 'error', 'message': m} for i, m in enumerate(messages)]
        self.assertEqual([e['fold'] for e in a.eval_activity(events, NOW).events], ['hedge: HTTPError HTTP 500'])

    def test_mention_for_skips_the_tokens_own_account_and_anything_not_a_login(self):
        cases = [(('example-user', 'desk-alerts-machine'), 'example-user'), (('example-user', 'Example-User'), None),
                 (('example-user', None), 'example-user'), (('a' * 39, None), 'a' * 39), (('a' * 40, None), None),
                 (('-user', None), None), (('user-', None), None), (('a--b', None), None), (('example user', None), None),
                 (('@example-user', None), None), (('example-user\n', None), None), (('', None), None), ((None, None), None)]
        for args, want in cases:
            self.assertEqual(a.mention_for(*args), want, args)

    def test_new_and_reopened_issues_mention_the_login_and_repeats_do_not(self):
        """QA #514 SEC-1: the service's issues @-mention ALERTS_NOTIFY in the body (a new issue notifies it and
        subscribes it) and in a reopen's comment (a body edit may notify nobody); a repeat's comment does not."""
        gh = FakeGitHub()
        firing = only('jobs', Lifecycle.JOB)
        a.reconcile(firing, gh.alert_issues(), gh, NOW, log=[].append, mention='example-user')
        self.assertIn('\ncc @example-user\n', gh.issues[0]['body'])
        a.reconcile(firing, gh.alert_issues(), gh, NOW + timedelta(hours=7), log=[].append, mention='example-user')
        self.assertTrue(gh.comments[-1][1].startswith('Still firing'))
        self.assertNotIn('@', gh.comments[-1][1])
        closed = {'class': 'jobs', 'items': {'job:hedge': {'text': 'hedge', 'since': ago(hours=9)}}, 'opened': ago(hours=9),
                  'last_seen': ago(hours=3), 'last_notified': ago(hours=1), 'resolved': ago(hours=1)}
        gh = FakeGitHub([issue_for('jobs', closed, open_=False)])
        done, _ = a.reconcile(firing, gh.alert_issues(), gh, NOW, log=[].append, mention='example-user')
        self.assertEqual(done, [('jobs', 'reopen'), ('jobs', 'comment')])
        self.assertTrue(gh.comments[-1][1].endswith(' cc @example-user'), gh.comments[-1][1])
        self.assertIn('\ncc @example-user\n', gh.issues[0]['body'])
        gh = FakeGitHub()
        a.reconcile(firing, gh.alert_issues(), gh, NOW, log=[].append)
        self.assertNotIn('cc @', gh.issues[0]['body'], 'the workflow (no mention) writes the body as before')



class NoticeOrder(unittest.TestCase):
    """#514 QA r3 (info, pre-existing): a repeat's comment is posted before the body records it, so a stop between the
    two repeats the notice at the next run instead of dropping it for up to 6 h."""

    def test_a_stop_between_comment_and_update_repeats_the_notice_rather_than_losing_it(self):
        for cls, results in (('jobs', only('jobs', Lifecycle.JOB)),
                             ('watchdog', {'watchdog': a.watchdog_result({**{c: a.UNKNOWN for c in a.IN_SERVICE},
                                                                          'jobs': Lifecycle.JOB})})):
            with self.subTest(cls):
                gh = FakeGitHub()
                a.reconcile(results, gh.alert_issues(), gh, NOW, log=[].append)
                writes, real_comment, real_update = [], gh.comment, gh.update

                def stop_at_second(call):
                    def wrapped(*args, **kw):
                        writes.append(call.__name__)
                        if len(writes) == 2:
                            raise KeyboardInterrupt('the process stops here')
                        return call(*args, **kw)
                    return wrapped
                gh.comment, gh.update = stop_at_second(real_comment), stop_at_second(real_update)
                with self.assertRaises(KeyboardInterrupt):
                    a.reconcile(results, gh.alert_issues(), gh, NOW + timedelta(hours=7), log=[].append)
                gh.comment, gh.update = real_comment, real_update
                a.reconcile(results, gh.alert_issues(), gh, NOW + timedelta(hours=8), log=[].append)
                self.assertTrue(gh.comments, 'the 6 h notice was posted, by the stopped run or the next')


class Frozen(datetime):
    """``datetime`` whose ``now`` is NOW, so runs through ``main`` (which takes no ``now``) are deterministic."""

    @classmethod
    def now(cls, tz=None):
        return NOW


class EntryPoint(unittest.TestCase):
    """#514 RISK168/RISK170: only the alerts workflow's own --watchdog run writes. Every local invocation (any flags,
    or an environment that merely looks like Actions) makes zero issue writes; there is no local write flag, since a
    read-then-write check cannot join the workflow's serial queue. Driven through ``main`` against a recording
    in-memory GitHub API; production reads are the recorded fixtures with the service's job stale for 3 h."""

    WORKFLOW_ENV = {'GITHUB_ACTIONS': 'true', 'GITHUB_RUN_ID': '11954',
                    'GITHUB_WORKFLOW_REF': f'{a.REPO}/.github/workflows/alerts.yml@refs/heads/main'}
    LOCAL_ENVS = {  # name -> environment: none of these is a run of this repository's alerts workflow
        'a shell': {},
        'GITHUB_ACTIONS only': {'GITHUB_ACTIONS': 'true'},
        'ci.yml on Actions': {**WORKFLOW_ENV, 'GITHUB_WORKFLOW_REF': f'{a.REPO}/.github/workflows/ci.yml@refs/heads/develop'},
        "another repo's alerts.yml": {**WORKFLOW_ENV, 'GITHUB_WORKFLOW_REF': 'someone/else/.github/workflows/alerts.yml@refs/heads/main'},
        'no run id': {k: v for k, v in WORKFLOW_ENV.items() if k != 'GITHUB_RUN_ID'},
    }
    LOCAL_ARGS = ([], ['--watchdog'], ['--dry-run'], ['--watchdog', '--dry-run'])

    def setUp(self):
        system = load('system')
        system['sources'].append({'name': 'Production alerts (ops/jobs/alerts.py, GitHub issues)', 'job': 'alerts',
                                  'status': 'error', 'error': 'HTTPError HTTP 502: the alerts check failed',
                                  'updatedAt': ago(hours=3), 'cadence': 'every 60 min'})
        self.pages = {'/healthz': ok(load('healthz') | {'alerts_last_run': ago(hours=3)}), '/api/system': ok(system),
                      '/api/desk': ok(load('desk')), '/api/list': ok({'items': load('activity')['items'], 'more': False})}
        old = {'class': 'watchdog', 'opened': ago(hours=9), 'last_seen': ago(hours=9), 'last_notified': ago(hours=9),
               'notified': {'jobs': ago(hours=9)}, 'items': {'jobs: job:x': {'text': 'jobs: x failing', 'since': ago(hours=9)}}}
        self.issues = [issue_for('watchdog', old, number=700)]  # clear now, closable: a write the workflow will make
        for p in (patch.object(a, 'datetime', Frozen),
                  patch.object(a, 'fetch', side_effect=lambda url, *_, **__: self.pages['/' + url.split('/', 3)[3].split('?')[0]]),
                  patch.object(socket.socket, 'connect', side_effect=AssertionError('no sockets'))):
            p.start()
            self.addCleanup(p.stop)

    def main(self, api, argv, env, caller):
        """``main(argv)`` in ``env`` (on top of the tokens), its GitHub requests tagged ``caller``."""
        previous, api.caller = api.caller, caller
        clean = {k: v for k, v in os.environ.items() if not k.startswith('GITHUB_') and k not in ('GH_TOKEN', 'ALERTS_NOTIFY')}
        try:
            with patch.dict(os.environ, clean | {'GITHUB_TOKEN': 'gh-token', 'DESK_ANALYST_TOKEN': 'analyst-token'} | env,
                            clear=True), redirect_stdout(io.StringIO()):
                return a.main(argv)
        finally:
            api.caller = previous

    def run_main(self, api, argv, env, caller='workflow'):
        with patch('urllib.request.OpenerDirector.open', autospec=True, side_effect=api.open):
            return self.main(api, argv, env, caller)

    def test_no_local_invocation_writes_an_issue(self):
        for name, env in self.LOCAL_ENVS.items():
            for argv in self.LOCAL_ARGS:
                with self.subTest(env=name, argv=argv):
                    api = IssuesAPI(self.issues)
                    self.assertEqual(self.run_main(api, argv, env, 'local'), 0)
                    self.assertEqual(api.writes, [], 'zero issue writes')
        api = IssuesAPI(self.issues)
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):  # the removed local write flag
            self.run_main(api, ['--watchdog', '--write'], {}, 'local')
        self.assertEqual(api.requests, [])

    def test_the_alerts_workflows_watchdog_run_is_the_one_that_writes(self):
        api = IssuesAPI(self.issues)
        self.assertEqual(self.run_main(api, ['--watchdog'], self.WORKFLOW_ENV), 0)
        self.assertIn(('workflow', 'POST', f'{a.REPO}/issues'), api.writes, 'alerts-stale opens')
        self.assertIn(('workflow', 'PATCH', f'{a.REPO}/issues/700'), api.writes, 'the clear watchdog issue closes')
        for argv in ([], ['--dry-run'], ['--watchdog', '--dry-run']):  # in the workflow too: plain or dry runs write nothing
            with self.subTest(argv=argv):
                api = IssuesAPI(self.issues)
                self.run_main(api, argv, self.WORKFLOW_ENV)
                self.assertEqual(api.writes, [])

    def test_local_runs_during_a_suspended_workflow_run_change_nothing(self):
        """The concurrency control: the workflow is suspended at its first write while every local mode runs in full,
        then resumes. The locals write nothing, and the end state equals the workflow's alone."""
        control = IssuesAPI(self.issues)
        self.run_main(control, ['--watchdog'], self.WORKFLOW_ENV)

        def locals_meanwhile():
            for env in self.LOCAL_ENVS.values():
                for argv in self.LOCAL_ARGS:
                    self.main(api, argv, env, 'local')
        api = IssuesAPI(self.issues, pause=locals_meanwhile)
        self.run_main(api, ['--watchdog'], self.WORKFLOW_ENV)
        self.assertIsNone(api.pause, 'the workflow was suspended and the local runs ran meanwhile')
        self.assertTrue(api.writes)
        self.assertEqual({caller for caller, *_ in api.writes}, {'workflow'}, 'the workflow is the only writer')
        self.assertEqual((api.issues, api.comments), (control.issues, control.comments))

class Writer:
    """One caller's GitHub client on a shared in-memory store (a FakeGitHub), recording its own calls. ``pause`` runs
    once, at this caller's first write, before it takes effect: the caller has read the issues and planned, and is
    suspended there while the other caller writes."""

    def __init__(self, store, pause=None):
        self.store, self.pause, self.calls = store, pause, []

    def _write(self, call):
        self.calls.append(call)
        if self.pause:
            pause, self.pause = self.pause, None
            pause()

    def alert_issues(self):
        return self.store.alert_issues()

    def ensure_label(self, name, color, description):
        self._write(('label', name))

    def create(self, title, body, labels):
        self._write(('create', labels[-1]))
        return self.store.create(title, body, labels)

    def update(self, number, **fields):
        self._write(('update', number, fields.get('state')))
        self.store.update(number, **fields)

    def comment(self, number, body):
        self._write(('comment', number, body))
        self.store.comment(number, body)


class OneWriterPerIssue(unittest.TestCase):
    """#514 RISK (RISK158): a clear observation must never overwrite a newer firing observation or announce a false
    recovery. At 87640ae the fallback workflow read a stale service's classes as clear, planned to close an old open
    issue, and closed it after the recovering service had written a newer firing state to it. Now the workflow never
    writes the service's per-class issues. Deterministic (no threads): the workflow is suspended at its first GitHub
    write, the service writes meanwhile, then the workflow resumes. GitHub in memory, sockets forbidden."""

    OLD, WORKFLOW_AT, SERVICE_AT = NOW - timedelta(hours=9), NOW, NOW + timedelta(seconds=2)
    NUMBER = 900

    def setUp(self):
        for p in (patch.object(socket.socket, 'connect', side_effect=AssertionError('no sockets')),
                  patch.object(socket.socket, 'connect_ex', side_effect=AssertionError('no sockets'))):
            p.start()
            self.addCleanup(p.stop)

    def pages(self, cls=None):
        """The production read: the recorded one (all clear), or with ``cls`` firing as the recovering service sees it.
        /healthz and the job row say the service's alerts job last succeeded at OLD and is failing: the workflow
        runs the full check."""
        system, desk = load('system'), load('desk')
        system['sources'].append({'name': 'Production alerts (ops/jobs/alerts.py, GitHub issues)', 'job': 'alerts',
                                  'status': 'error', 'error': 'HTTPError HTTP 502: the alerts check failed',
                                  'updatedAt': a.iso(self.OLD), 'cadence': 'every 60 min'})
        if cls == 'jobs':
            system['sources'].append({'name': 'Trade ledger sync', 'job': 'ledger', 'status': 'error',
                                      'error': 'HTTPError: 500 NEW', 'updatedAt': a.iso(NOW), 'cadence': 'every 5 min'})
        elif cls == 'kill-rule':
            desk['alphas'] = [{'id': 'etf-sma-trend', 'name': 'ETF SMA trend NEW', 'state': 'FAILING'}]
        elif cls == 'venue-read':
            desk['accounts'] = {**desk['accounts'], 'alpaca_strategy': {'error': 'HTTPError: 503', 'last_ok_at': ago(hours=2)}}
        return {'/healthz': ok(load('healthz') | {'alerts_last_run': a.iso(self.OLD)}), '/api/system': ok(system),
                '/api/desk': ok(desk), '/api/list': ok({'items': load('activity')['items'], 'more': False})}

    NEW_TEXT = {'jobs': 'Trade ledger sync: failing (HTTPError HTTP 500)', 'kill-rule': 'ETF SMA trend NEW: kill rule latched',
                'venue-read': 'Alpaca account read failing since'}

    def old_issue(self, cls):
        state = {'class': cls, 'opened': a.iso(self.OLD), 'last_seen': a.iso(self.OLD), 'last_notified': a.iso(self.OLD),
                 'items': {'old': {'text': 'old synthetic failure', 'since': a.iso(self.OLD)}}}
        return issue_for(cls, state, number=self.NUMBER)

    def workflow(self, gh):
        with patch.object(a, 'fetch', side_effect=lambda url, *_, **__: self.view['/' + url.split('/', 3)[3].split('?')[0]]), \
                patch.object(a, 'GitHub', return_value=gh):
            return a.run('https://desk.example', a.REPO, 'analyst-token', 'gh-token', watchdog=True, log=[].append,
                         now=self.WORKFLOW_AT)

    def service(self, cls, store):
        view, self.view = self.view, self.pages(cls)
        try:
            with patch.object(a, 'fetch', side_effect=lambda url, *_, **__: self.view['/' + url.split('/', 3)[3].split('?')[0]]), \
                    patch.object(a, 'GitHub', return_value=Writer(store)):
                out = a.run('http://127.0.0.1:8080', a.REPO, 'analyst-token', 'gh-token', writer='service', log=[].append,
                            now=self.SERVICE_AT)
        finally:
            self.view = view
        self.assertEqual((out['code'], [d for d in out['done'] if d[0] == cls]), (0, [(cls, 'comment'), (cls, 'update')]))

    def assertNewerFiringKept(self, cls, store, workflow):
        issue = store._find(self.NUMBER)
        state = a.state_of(issue)
        self.assertEqual(issue['state'], 'open', f'{cls}: the incident stays open')
        self.assertEqual(state['last_seen'], a.iso(self.SERVICE_AT), f'{cls}: the newer firing state is kept')
        self.assertIn(self.NEW_TEXT[cls], issue['body'])
        self.assertFalse([b for n, b in store.comments if n == self.NUMBER and 'Cleared' in b], 'no false recovery')
        self.assertEqual([c for c in workflow.calls if self.NUMBER in c], [], "the workflow never wrote the service's issue")
        self.assertTrue({c[1] for c in workflow.calls if c[0] == 'create'} <= {'alert:alerts-stale', 'alert:watchdog'})

    def test_a_suspended_workflow_never_closes_what_the_recovering_service_reports_firing(self):
        for cls in ('jobs', 'kill-rule', 'venue-read'):
            with self.subTest(cls):
                store, self.view = FakeGitHub([self.old_issue(cls)]), self.pages()
                workflow = Writer(store, pause=lambda: self.service(cls, store))
                out = self.workflow(workflow)
                self.assertIsNone(workflow.pause, 'the workflow was suspended mid-run and the service wrote meanwhile')
                self.assertEqual(sorted(out['done']), [('alerts-stale', 'create')], 'its full check of the stale view is clear')
                self.assertNewerFiringKept(cls, store, workflow)

    def test_sequential_controls_keep_the_newer_firing_state_either_way(self):
        for cls in ('jobs', 'kill-rule', 'venue-read'):
            for order in ('workflow first', 'service first'):
                with self.subTest(cls=cls, order=order):
                    store, self.view = FakeGitHub([self.old_issue(cls)]), self.pages()
                    workflow = Writer(store)
                    if order == 'service first':
                        self.service(cls, store)
                    self.workflow(workflow)
                    if order == 'workflow first':
                        self.service(cls, store)
                    self.assertNewerFiringKept(cls, store, workflow)

    def test_reconcile_never_plans_from_or_writes_another_callers_issue(self):
        closable = self.old_issue('jobs')
        gh = FakeGitHub([closable])
        done, failed = a.reconcile(only('jobs', a.Result('clear')), gh.alert_issues(), gh, NOW, log=[].append,
                                   owned=a.OWNED['workflow'])
        self.assertEqual((done, failed, gh.calls), ([], [], []), "the service's issue, whatever the results say")
        done, _ = a.reconcile(only('jobs', a.Result('clear')), gh.alert_issues(), gh, NOW, log=[].append,
                              owned=a.OWNED['service'])
        self.assertEqual(done, [('jobs', 'comment'), ('jobs', 'close')], "its owner closes it as before")


class WatchdogIssue(unittest.TestCase):
    """The workflow's one issue for the service's classes (#514 RISK): what it carries, and how it notifies and closes."""

    def firing(self, **classes):
        results = {c: a.UNKNOWN for c in a.IN_SERVICE}
        results.update({c: a.FIRING(items) for c, items in classes.items()})
        return results

    def test_it_carries_every_firing_item_of_the_service_classes_by_class(self):
        results = self.firing(jobs={'job:ledger': {'text': 'Trade ledger sync: failing'}}, api={})
        results['activity-errors'] = a.Result('events', events=[{'id': 1, 'at': ago(minutes=5), 'fold': 'hedge: HTTPError', 'n': 2},
                                                                {'id': 2, 'at': ago(minutes=4), 'fold': 'hedge: HTTPError', 'n': 1}])
        r = a.watchdog_result(results)
        self.assertEqual(r.status, 'firing')
        self.assertEqual({k: i['text'] for k, i in r.items.items()},
                         {'jobs: job:ledger': 'jobs: Trade ledger sync: failing',
                          'activity-errors: hedge: HTTPError': 'activity-errors: hedge: HTTPError: 3× in the last 150 min'})
        self.assertEqual(r.carry, ('kill-rule', 'nav-divergence', 'crypto-session', 'fill-record', 'venue-read',
                                   'kalshi-entries', 'crypto-venue'), 'not judged: carried')
        self.assertEqual(a.watchdog_result({c: a.FIRING({}) for c in a.IN_SERVICE}).status, 'clear')

    def test_each_class_notifies_at_once_then_at_most_once_per_six_hours(self):
        gh = FakeGitHub()
        jobs = {'job:ledger': {'text': 'Trade ledger sync: failing'}}
        kill = {'kill:x': {'text': 'X: kill rule latched'}}

        def at(hours, **classes):
            return a.reconcile({'watchdog': a.watchdog_result(self.firing(**classes))}, gh.alert_issues(), gh,
                               NOW + timedelta(hours=hours), log=[].append, owned=a.OWNED['workflow'])[0]
        self.assertEqual(at(0, jobs=jobs), [('watchdog', 'create')])
        self.assertEqual(at(1, jobs=jobs), [('watchdog', 'update')], 'the same class inside 6 h: silent')
        self.assertEqual(at(2, jobs=jobs, **{'kill-rule': kill}), [('watchdog', 'comment'), ('watchdog', 'update')])
        self.assertEqual(gh.comments[-1][1], 'Firing at 14:14 UTC: kill-rule: X: kill rule latched', 'only the new class')
        self.assertEqual(at(3, jobs=jobs, **{'kill-rule': kill}), [('watchdog', 'update')])
        self.assertEqual(at(6, jobs=jobs, **{'kill-rule': kill}), [('watchdog', 'comment'), ('watchdog', 'update')])
        self.assertEqual(gh.comments[-1][1], 'Firing at 18:14 UTC: jobs: Trade ledger sync: failing', 'jobs is due again')

    def test_a_class_it_could_not_judge_keeps_its_items(self):
        gh = FakeGitHub()
        kill = {'kill:x': {'text': 'X: kill rule latched'}}
        a.reconcile({'watchdog': a.watchdog_result(self.firing(**{'kill-rule': kill}))}, gh.alert_issues(), gh, NOW,
                    log=[].append, owned=a.OWNED['workflow'])
        api_down = self.firing(api={'desk': {'text': '/api/desk unreadable (HTTP 502)'}})  # the others: unknown
        a.reconcile({'watchdog': a.watchdog_result(api_down)}, gh.alert_issues(), gh, NOW + timedelta(hours=1),
                    log=[].append, owned=a.OWNED['workflow'])
        body = gh.issues[0]['body']
        self.assertIn('- kill-rule: X: kill rule latched (since 12:14 UTC) (not checked this run; last checked 12:14 UTC)\n',
                      body, 'unknown never clears, and says it was not seen this run (RISK168)')
        self.assertIn('- api: /api/desk unreadable (HTTP 502) (since 13:14 UTC)\n', body)

    def test_a_run_that_only_carries_items_is_not_a_new_sighting(self):
        gh = FakeGitHub()
        kill = {'kill:x': {'text': 'X: kill rule latched'}}
        a.reconcile({'watchdog': a.watchdog_result(self.firing(**{'kill-rule': kill}))}, gh.alert_issues(), gh, NOW,
                    log=[].append, owned=a.OWNED['workflow'])
        unjudged = a.watchdog_result({**self.firing(), 'api': a.FIRING({})})  # nothing seen; kill-rule unknown
        done, _ = a.reconcile({'watchdog': unjudged}, gh.alert_issues(), gh, NOW + timedelta(hours=2), log=[].append,
                              owned=a.OWNED['workflow'])
        state = a.state_of(gh.issues[0])
        self.assertEqual((done, state['last_seen'], state['carried']), ([('watchdog', 'update')], a.iso(NOW), ['kill-rule']))
        self.assertIn('**' + a.CLASSES['watchdog'] + '**: firing since 12:14 UTC; last seen 12:14 UTC.', gh.issues[0]['body'])

    def test_it_closes_as_a_handback_or_as_its_own_clear_never_as_a_class_recovery(self):
        for result, text in ((a.COVERED, "The service's alerts job covers these classes again, and its own issues carry "
                                         "them from here. Closing."),
                             (a.watchdog_result({c: a.FIRING({}) for c in a.IN_SERVICE}),
                              "Cleared: the watchdog's full check has found nothing since 12:14 UTC; condition cleared "
                              "at 19:14 UTC. Closing.")):
            with self.subTest(text[:20]):
                gh = FakeGitHub()
                a.reconcile({'watchdog': a.watchdog_result(self.firing(jobs={'j': {'text': 'J'}}))}, gh.alert_issues(),
                            gh, NOW, log=[].append, owned=a.OWNED['workflow'])
                done, _ = a.reconcile({'watchdog': result}, gh.alert_issues(), gh, NOW + timedelta(hours=7), log=[].append,
                                      owned=a.OWNED['workflow'])
                self.assertEqual(done, [('watchdog', 'comment'), ('watchdog', 'close')])
                self.assertEqual(gh.comments[-1][1], text)
                head = gh.issues[0]['body'].split('\n')[0]
                self.assertTrue(head.endswith('; handed back at 19:14 UTC.' if result is a.COVERED else '; cleared at 19:14 UTC.'), head)

    def test_the_footer_states_each_issues_own_notification_and_close_rule(self):
        watchdog = a.render('watchdog', {'items': {}}, NOW)
        self.assertIn('It comments when a class first appears here and then at most once per class per 6 h (a latched '
                      'kill only when the set of latched kills changes), and closes the issue once its full check is '
                      "clear, or the service's job covers these classes again (a handback), and 6 h have passed since "
                      'its last notification._', watchdog)
        self.assertIn('_Kept by ops/jobs/alerts.py, the `alerts` workflow (its only writer).', watchdog)
        jobs = a.render('jobs', {'items': {}}, NOW)
        self.assertIn("_Kept by ops/jobs/alerts.py, the service's hourly `alerts` job (its only writer). It comments at most "
                      'once per 6 h (a latched kill only when the set of latched kills changes), and closes the issue '
                      'once the condition has cleared and 6 h have passed since its '
                      'last notification._', jobs)

    def test_a_class_it_could_not_judge_is_never_announced_again_from_its_carried_items(self):
        """#514 QA r3: with /api/desk unreadable, kill-rule is unknown and carried; 7 h after its notice it must not be
        announced again ("Firing … kill-rule latched") from an item this run did not see. Only the new api item is."""
        gh = FakeGitHub()
        kill = {'kill:x': {'text': 'X: kill rule latched'}}
        a.reconcile({'watchdog': a.watchdog_result(self.firing(**{'kill-rule': kill}))}, gh.alert_issues(), gh, NOW,
                    log=[].append, owned=a.OWNED['workflow'])
        api_down = self.firing(api={'desk': {'text': '/api/desk unreadable (HTTP 502)'}})
        done, _ = a.reconcile({'watchdog': a.watchdog_result(api_down)}, gh.alert_issues(), gh, NOW + timedelta(hours=7),
                              log=[].append, owned=a.OWNED['workflow'])
        self.assertEqual(done, [('watchdog', 'comment'), ('watchdog', 'update')])
        self.assertEqual(gh.comments[-1][1], 'Firing at 19:14 UTC: api: /api/desk unreadable (HTTP 502)')
        self.assertIn('- kill-rule: X: kill rule latched', gh.issues[0]['body'], 'still carried in the body')

    def test_a_handed_back_body_says_so_not_clear(self):
        gh = FakeGitHub()
        kill = {'kill:x': {'text': 'X: kill rule latched'}}
        a.reconcile({'watchdog': a.watchdog_result(self.firing(**{'kill-rule': kill}))}, gh.alert_issues(), gh, NOW,
                    log=[].append, owned=a.OWNED['workflow'])
        a.reconcile({'watchdog': a.COVERED}, gh.alert_issues(), gh, NOW + timedelta(hours=1), log=[].append,
                    owned=a.OWNED['workflow'])
        head = gh.issues[0]['body'].split('\n')[0]
        self.assertIn("; handed back since 13:14 UTC to the service's own issues, which carry these classes now", head)
        self.assertNotIn('clear since', head)
        clear = a.watchdog_result({c: a.FIRING({}) for c in a.IN_SERVICE})  # its own full check clear: "clear" again
        a.reconcile({'watchdog': clear}, gh.alert_issues(), gh, NOW + timedelta(hours=2), log=[].append,
                    owned=a.OWNED['workflow'])
        self.assertIn('; clear since 13:14 UTC, closes at 18:14 UTC if it stays clear', gh.issues[0]['body'].split('\n')[0])

    def test_the_workflow_mentions_alerts_notify(self):
        with patch.object(a, 'run', return_value={'code': 0}) as run, patch.dict(os.environ, {'GITHUB_TOKEN': 'gh-token'}), \
                redirect_stdout(io.StringIO()):
            os.environ.pop('ALERTS_NOTIFY', None)
            a.main(['--watchdog'])
            self.assertEqual(run.call_args.kwargs['mention'], 'example-user', 'github-actions[bot] is never the owner')
            with patch.dict(os.environ, {'ALERTS_NOTIFY': 'not a login'}):
                a.main(['--watchdog'])
            self.assertIsNone(run.call_args.kwargs['mention'])


def recorder(seen, name, routes=()):
    """A loopback HTTP handler that records (path, Authorization) under ``seen[name]`` and answers ``routes[path]``
    (status, Location) or 200 {}."""
    from http.server import BaseHTTPRequestHandler

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            seen.setdefault(name, []).append((self.path, self.headers.get('Authorization')))
            status, location = dict(routes).get(self.path, (200, None))
            self.send_response(status)
            if location:
                self.send_header('Location', location)
            self.send_header('Content-Length', '2')
            self.end_headers()
            self.wfile.write(b'{}')

        def log_message(self, *_):
            pass
    return Handler


class IssuesAPI:
    """GitHub's issues API, in memory, at ``OpenerDirector.open``: the alert list, the open-issue list, labels and
    create. ``drop_labels`` answers a create as GitHub does for an account without push access (no labels)."""

    def __init__(self, issues=(), drop_labels=False, pause=None):
        self.issues, self.drop_labels, self.requests = [copy.deepcopy(i) for i in issues], drop_labels, []
        self.caller, self.pause, self.writes, self.comments = 'workflow', pause, [], []

    def open(self, opener, req, data=None, timeout=None):
        method, url = req.get_method(), req.full_url
        if method != 'GET' and self.pause:  # suspend this caller at its first write; ``pause`` runs the other one
            pause, self.pause = self.pause, None
            pause()
        self.requests.append((method, url.split('/repos/', 1)[-1]))
        if method != 'GET':
            self.writes.append((self.caller, method, url.split('/repos/', 1)[-1]))
        if method == 'GET' and '/issues?labels=alert' in url:
            body = [i for i in self.issues if any(l['name'] == 'alert' for l in i['labels'])]
        elif method == 'GET' and '/issues?state=open' in url:
            body = [i for i in self.issues if i['state'] == 'open']
        elif method == 'POST' and url.endswith('/labels'):
            body = {}
        elif method == 'POST' and url.endswith('/issues'):
            sent = json.loads(req.data)
            body = {'number': 200 + len(self.issues), 'state': 'open', 'title': sent['title'], 'body': sent['body'],
                    'labels': [] if self.drop_labels else [{'name': n} for n in sent['labels']]}
            self.issues.append(body)
        elif method == 'PATCH' and '/issues/' in url:
            body = next(i for i in self.issues if i['number'] == int(url.rsplit('/', 1)[1]))
            body.update(json.loads(req.data))
        elif method == 'POST' and url.endswith('/comments'):
            body = {}
            self.comments.append((int(url.rsplit('/', 2)[1]), json.loads(req.data)['body']))
        else:
            raise AssertionError(f'unexpected {method} {url}')
        return io.BytesIO(json.dumps(body).encode())


class GitHubCalls(unittest.TestCase):
    """QA #514 SEC-2, SEC-3 and SEC-5: GitHub redirects stay on their own origin, the analyst token never goes through
    a proxy, and a create is capped (an unlabelled issue is invisible to the next run). Loopback servers only."""

    serve = Redirects.serve

    def test_a_github_redirect_is_followed_only_on_its_own_origin(self):
        handler = a.SameOrigin()
        req = urllib.request.Request('https://api.github.com/repos/o/r/issues?labels=alert',
                                     headers={'Authorization': 'Bearer ' + SECRET})
        moved = handler.redirect_request(req, None, 301, 'Moved', {}, 'https://API.github.com/repositories/42/issues')
        self.assertEqual((moved.full_url, moved.get_header('Authorization')),
                         ('https://API.github.com/repositories/42/issues', 'Bearer ' + SECRET), "a renamed repo's 301")
        for away in ('http://api.github.com/repositories/42/issues', 'https://evil.invalid/steal',
                     'https://api.github.com:8443/x', 'https://api.github.com.evil.invalid/x'):
            with self.subTest(away), self.assertRaises(urllib.error.HTTPError) as caught:
                handler.redirect_request(req, None, 302, 'Found', {}, away)
            self.assertEqual((caught.exception.code, caught.exception.reason), (302, 'redirect refused (another origin)'))

    def test_the_github_opener_follows_a_move_on_its_origin_and_never_sends_the_token_elsewhere(self):
        seen, routes = {}, {}
        other = self.serve(recorder(seen, 'other'))
        origin = self.serve(recorder(seen, 'origin', routes))
        routes.update({'/moved': (301, origin + '/new'), '/away': (302, other + '/steal')})
        opener = urllib.request.build_opener(a.SameOrigin, urllib.request.ProxyHandler({}))  # loopback: no proxy
        auth = {'Authorization': 'Bearer ' + SECRET}
        with opener.open(urllib.request.Request(origin + '/moved', headers=auth), timeout=5) as r:
            self.assertEqual(r.status, 200)
        self.assertEqual(seen['origin'], [('/moved', 'Bearer ' + SECRET), ('/new', 'Bearer ' + SECRET)])
        with self.assertRaises(urllib.error.HTTPError) as caught:
            opener.open(urllib.request.Request(origin + '/away', headers=auth), timeout=5)
        caught.exception.close()
        self.assertEqual(caught.exception.code, 302)
        self.assertNotIn('other', seen, 'another origin (here another port) never sees the token')
        self.assertTrue(any(isinstance(h, a.SameOrigin) for h in a.GITHUB_OPENER.handlers))
        self.assertFalse(any(type(h) is urllib.request.HTTPRedirectHandler for h in a.GITHUB_OPENER.handlers))

    def test_github_calls_go_through_the_same_origin_opener(self):
        urls = []

        def answer(req, timeout=None):
            urls.append((req.full_url, timeout))
            return io.BytesIO(b'[]')
        with patch.object(a.GITHUB_OPENER, 'open', side_effect=answer), \
                patch('urllib.request.urlopen', side_effect=AssertionError('not the same-origin opener')):
            self.assertEqual(a.GitHub(a.REPO, 'gh-token').alert_issues(), [])
        self.assertEqual(urls, [(f'https://api.github.com/repos/{a.REPO}/issues?labels=alert&state=all&sort=updated'
                                 '&direction=desc&per_page=100', a.TIMEOUT)])

    def test_the_analyst_token_never_goes_through_a_proxy(self):
        """An http_proxy variable without no_proxy would receive the service's plain-http loopback reads, token and
        all: the opener is built without proxies (read at import, so a fresh copy of the module is loaded here)."""
        seen = {}
        service, proxy = self.serve(recorder(seen, 'service')), self.serve(recorder(seen, 'proxy'))
        env = {k: v for k, v in os.environ.items() if k.lower() not in ('no_proxy', 'http_proxy', 'https_proxy', 'all_proxy')}
        with patch.dict(os.environ, env | {'http_proxy': proxy, 'HTTP_PROXY': proxy}, clear=True):
            spec = importlib.util.spec_from_file_location('alerts_fresh_sec3', Path(a.__file__))
            fresh = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(fresh)
            r = fresh.fetch_once(service + '/api/system', SECRET, timeout=5)
        self.assertEqual((r['status'], r['error']), (200, None))
        self.assertEqual((seen.get('proxy'), seen['service']), (None, [('/api/system', 'Bearer ' + SECRET)]))

    def test_a_create_whose_labels_github_drops_fails_and_is_never_repeated(self):
        """A probe at 3ae88e5 got 12 issues in 6 runs from a GitHub that dropped the labels. Now the first create
        fails the class (LabelsDropped) and every later one is refused (AlertIssueOpen): one issue, visible failures."""
        for drop, creates, errors in ((True, 1, ['LabelsDropped'] + ['AlertIssueOpen'] * 5), (False, 1, [])):
            with self.subTest(drop_labels=drop):
                api, lines = IssuesAPI(drop_labels=drop), []
                gh = a.GitHub(a.REPO, 'gh-token')
                with patch('urllib.request.OpenerDirector.open', autospec=True, side_effect=api.open):
                    failed = [a.reconcile(only('jobs', Lifecycle.JOB), gh.alert_issues(), gh, NOW + timedelta(hours=h),
                                          log=lines.append)[1] for h in range(6)]
                self.assertEqual(len(api.issues), creates)
                self.assertEqual(failed, [['jobs']] * 6 if drop else [[]] * 6)
                self.assertEqual([l for l in lines if l.startswith('::error::')],
                                 [f'::error::jobs: GitHub call failed ({e})' for e in errors])

    def test_a_create_is_refused_while_an_open_issue_has_the_same_title(self):
        person = {'number': 90, 'state': 'open', 'title': '[alert] Jobs failing or stale', 'body': 'filed by hand', 'labels': []}
        api = IssuesAPI([person])
        with patch('urllib.request.OpenerDirector.open', autospec=True, side_effect=api.open):
            with self.assertRaises(a.AlertIssueOpen):
                a.GitHub(a.REPO, 'gh-token').create('[alert] Jobs failing or stale', 'body', ['alert', 'alert:jobs'])
        self.assertNotIn(('POST', f'{a.REPO}/issues'), api.requests)


def error_events(*specs):
    """Activity error rows from (id, minutes ago, message)."""
    return [{'id': i, 'at': ago(minutes=m), 'kind': 'error', 'message': msg} for i, m, msg in specs]


def folds_of(result):
    out = {}
    for e in result.events:
        out[e['fold']] = out.get(e['fold'], 0) + e['n']
    return out


class Precision(unittest.TestCase):
    """#2236 (alert precision review on #2233, 10 real of 25): each test replays the alert a fix comes from."""

    def test_a_single_venue_blip_opens_nothing_and_a_lasting_error_still_does(self):  # #2196, #2210, #1900
        blips = error_events(('k1', 30, 'kalshi failed: HTTPError: 503'), ('k2', 10, 'kalshi failed: HTTPError: 503'),
                             ('h1', 20, 'hedge failed: HTTPError: 502'))
        r = a.eval_activity(blips, NOW)
        self.assertEqual(r.events, [], 'two Kalshi 503s within 20 min and one OKX error are blips')
        self.assertEqual(run(only('activity-errors', r), FakeGitHub())[0], [])
        lasting = error_events(('k1', 70, 'kalshi failed: HTTPError: 503'), ('k2', 10, 'kalshi failed: HTTPError: 503'))
        self.assertEqual(folds_of(a.eval_activity(lasting, NOW)), {'kalshi: HTTPError HTTP 503': 2},
                         'seen an hour apart: two hourly runs')
        three = error_events(('k1', 12, 'kalshi failed: HTTPError: 503 (repeated 2× since last reported)'))
        self.assertEqual(folds_of(a.eval_activity(three, NOW)), {'kalshi: HTTPError HTTP 503': 3}, 'n >= 3 in the window')
        done = run(only('activity-errors', a.eval_activity(three, NOW)), FakeGitHub())[0]
        self.assertEqual(done, [('activity-errors', 'create')])

    def test_an_order_withheld_by_the_ceiling_is_a_guard_working_not_an_error(self):  # #1560
        msg = ('Order withheld by the per-order ceiling: buy SPY ≈ $31,000 (decision price) over $25,000 '
               '(MAX_ORDER_NOTIONAL_USD); the rest of the session went on')
        events = error_events(*[(f'c{n}', 5 + 30 * n, msg + (f' (x{2 ** n} so far)' if n else '')) for n in range(4)])
        self.assertEqual(a.eval_activity(events, NOW).events, [])

    def test_a_fold_jobs_or_venue_read_already_reports_is_dropped(self):  # #1850, #1893, #1821
        events = error_events(('t1', 50, 'trader failed: APIError: 500 (repeated 4× since last reported)'),
                              ('p1', 40, 'preview failed: URLError: x (repeated 2× since last reported)'),
                              ('l1', 30, 'Alpaca account read failed: HTTPError: 500 (repeated 2× since last reported)'),
                              ('s1', 20, 'scanners failed: ReadTimeout: x (repeated 2× since last reported)'))
        self.assertEqual(len(folds_of(a.eval_activity(events, NOW))), 4, 'nothing covers them: all four persist')
        system = load('system')
        for s in system['sources']:
            s['job'] = {'Strategy trader (session check)': 'trader', 'Next-session preview': 'preview'}.get(s['name'])
            if s['job']:
                s.update(status='error', error='APIError: 500')
        jobs = a.eval_jobs(system, NOW)
        venues = a.FIRING({'account:alpaca': {'text': 'Alpaca account read failing since 10:00 UTC (HTTPError HTTP 500)'}})
        r = a.eval_activity(events, NOW, a.coverage(system, jobs, venues))
        self.assertEqual(folds_of(r), {'scanners: ReadTimeout': 3}, 'the trader and preview by jobs, Alpaca by venue-read')
        snap = snapshot(system=ok(system), activity=ok(events))
        self.assertEqual(folds_of(a.evaluate(snap, NOW)['activity-errors']),
                         {'Alpaca account read: HTTPError HTTP 500': 3, 'scanners: ReadTimeout': 3},
                         'evaluate wires the jobs result in (venue-read is clear in the recorded read)')

    def test_no_job_is_missing_within_30_minutes_of_a_restart(self):  # #2147: fired 4 min after the 12:13 restart
        system = load('system')
        system['sources'].append({'name': 'In-app notifications (order and system events, notify-1)', 'job': 'notifications',
                                  'status': 'missing', 'cadence': 'every 1 min', 'updatedAt': None})
        system['sources'].append({'name': 'Desk analyst routine', 'routine': 'desk-analyst', 'status': 'missing',
                                  'cadence': '07:30, 14:30 and 20:30 UTC on weekdays', 'updatedAt': None})
        key = 'job:In-app notifications (order and system events, notify-1)'
        for minutes in (4, 20, 29):
            self.assertNotIn(key, a.eval_jobs(uptime(system, minutes / 60), NOW).items, minutes)
        r = a.eval_jobs(uptime(system, 31 / 60), NOW)
        self.assertIn(key, r.items, 'past 30 min a one-minute job with no run is late')
        self.assertNotIn('job:Desk analyst routine', a.eval_jobs(uptime(system, 30.0), NOW).items,
                         'a slot-scheduled routine is never judged missing')

    def test_fill_record_counters_from_a_process_that_never_saw_a_fill_are_unknown(self):  # #2148, fixed by #2159
        system = uptime(load('system'), 2.0)  # the recorded counters: all zero, last_recorded_at None
        ledger = {'id': 'l1', 'at': ago(minutes=30), 'kind': 'ledger', 'message': 'Recorded 27 new fills',
                  'data': {'alpaca': 27, 'kalshi': 0}}
        self.assertEqual(a.eval_fill_record(system, [ledger], NOW).status, 'unknown')
        system['marketdata']['fill_record']['queued'] = 27  # handed to this recorder and never recorded: a real stall
        self.assertEqual(a.eval_fill_record(system, [ledger], NOW).status, 'firing')
        system['marketdata']['fill_record'].update(queued=0, on=False)
        self.assertIn('off', a.eval_fill_record(system, [ledger], NOW).items, 'the switch off is still named')


class NavDivergenceRepeats(unittest.TestCase):
    """#2236 (#1561: 58 comments in 14 days for one finding): noted once, then only when the gap moves 1 pp or the
    comparison turns stale."""
    N = NavDivergenceLifecycle
    MOVED = [('2026-09-26', 1.0, 1.0), ('2026-09-28', 1.062, 1.0)]  # +6.2 pp: moved 1.2 pp from +5.0
    NUDGED = [('2026-09-26', 1.0, 1.0), ('2026-09-28', 1.058, 1.0)]  # +5.8 pp: under 1 pp from +5.0

    def step(self, gh, hours, rows):
        t = NOW + timedelta(hours=hours)
        return run(only('nav-divergence', self.N.evaluate(self.N(), rows)), gh, now=t)[0]

    def test_an_unchanged_gap_comments_once_in_fourteen_days(self):
        gh = FakeGitHub()
        self.assertEqual(self.step(gh, 0, self.N.APART), self.N.CREATE)
        for hours in range(1, 14 * 24):
            self.assertEqual(self.step(gh, hours, self.N.APART if hours % 2 else self.NUDGED), self.N.UPDATE, hours)
        self.assertEqual(gh.comments, [], 'no "Still firing" repeat for the same finding')

    def test_a_gap_that_moves_1_pp_comments_once_naming_it(self):
        gh = FakeGitHub()
        self.step(gh, 0, self.N.APART)
        self.assertEqual(self.step(gh, 2, self.MOVED), self.N.UPDATE, 'inside the 6 h rate limit: body only')
        self.assertEqual(self.step(gh, 7, self.MOVED), [('nav-divergence', 'comment'), ('nav-divergence', 'update')])
        self.assertIn('Changed at 19:14 UTC: Crypto trend: model NAV +6.2%', gh.comments[0][1])
        self.assertEqual(self.step(gh, 14, self.MOVED), self.N.UPDATE, 'noted at +6.2 pp now')

    def test_an_issue_open_before_this_rule_does_not_comment_on_its_finding_again(self):
        gh = FakeGitHub()
        self.step(gh, 0, self.N.APART)
        state = a.state_of(gh.issues[0])
        state.pop('noted')
        gh.issues[0]['body'] = a.render('nav-divergence', state, NOW)
        self.assertEqual(self.step(gh, 7, self.N.APART), self.N.UPDATE)
        self.assertEqual(gh.comments, [])

    def test_a_comparison_days_old_says_so_and_notes_the_change_once(self):  # #1561: "as of 2026-11-08" on 11-11
        desk = load('desk')
        by_id = {x['id']: x for x in desk['alphas']}
        by_id[self.N.A]['forward_fill'] = fill_nav([('2026-11-05', 1.0, 1.0), ('2026-11-08', 1.037, 1.0)])
        by_id[self.N.B]['forward_fill'] = fill_nav(self.N.WITHIN)
        fresh_at, stale_at = datetime(2026, 11, 9, 12, tzinfo=timezone.utc), datetime(2026, 11, 11, 21, tzinfo=timezone.utc)
        item = a.eval_nav_divergence(desk, fresh_at).items['diverge:crypto-trend']
        self.assertIn('(+3.7 pp, as of 2026-11-08);', item['text'])
        old = a.eval_nav_divergence(desk, stale_at).items['diverge:crypto-trend']
        self.assertIn('(+3.7 pp, as of 2026-11-08, stale: 3 days old);', old['text'])
        gh = FakeGitHub()
        run(only('nav-divergence', a.eval_nav_divergence(desk, fresh_at)), gh, now=fresh_at)
        done = run(only('nav-divergence', a.eval_nav_divergence(desk, stale_at)), gh, now=stale_at)[0]
        self.assertEqual(done, [('nav-divergence', 'comment'), ('nav-divergence', 'update')])
        self.assertIn('stale: 3 days old', gh.comments[0][1])


class CryptoVenue(unittest.TestCase):
    """#2179: a crypto session whose CRYPTO_VENUE differs from the journal's venue opens one issue naming both and the
    epoch command; a session without the mismatch clears it."""
    MISMATCH = {'journal': 'alpaca', 'env': 'bybit',
                'detail': f'the fill records are still the alpaca epoch; run python -m ... {SECRET}'}

    def healthz(self, mismatch):
        h = load('healthz')
        h['crypto_session']['venue_mismatch'] = mismatch
        return ok(h)

    def test_a_mismatch_opens_one_issue_and_a_clean_session_closes_it(self):
        r = a.eval_crypto_venue(self.healthz(self.MISMATCH))
        self.assertEqual(r.status, 'firing')
        text = r.items['mismatch:alpaca:bybit']['text']
        self.assertEqual(text, 'CRYPTO_VENUE is bybit but the journal records alpaca: the fill records are still the '
                               'alpaca epoch; run `python -m lab.trading.switch_crypto_venue epoch --to bybit` after the flatten')
        self.assertIn('crypto-venue', a.IN_SERVICE)
        gh = FakeGitHub()
        self.assertEqual(run(only('crypto-venue', r), gh)[0], [('crypto-venue', 'create')])
        self.assertEqual([l['name'] for l in gh.issues[0]['labels']], ['alert', 'alert:crypto-venue'])
        self.assertNotIn(SECRET, gh.issues[0]['body'])
        clear = a.eval_crypto_venue(self.healthz(None))
        self.assertEqual(clear.status, 'clear')
        t = NOW + timedelta(hours=6)
        self.assertEqual(run(only('crypto-venue', clear), gh, now=t)[0], [('crypto-venue', 'comment'), ('crypto-venue', 'close')])

    def test_unknown_when_not_served_and_odd_venues_are_not_printed(self):
        self.assertEqual(a.eval_crypto_venue(ok(load('healthz'))).status, 'unknown', 'a release without the field')
        self.assertEqual(a.eval_crypto_venue({'status': None, 'body': None, 'error': 'HTTP 502'}).status, 'unknown')
        r = a.eval_crypto_venue(self.healthz({'journal': 'alpaca', 'env': f'<b>{SECRET}'}))
        self.assertEqual(list(r.items), ['mismatch'])
        self.assertNotIn(SECRET, r.items['mismatch']['text'])


class BootDisk(unittest.TestCase):
    """The VM's boot disk (the container's root overlay) filled once while only the volume was watched."""

    def test_boot_disk_at_or_above_threshold_is_a_jobs_item(self):
        system = load('system')
        self.assertEqual(a.eval_jobs(system, NOW, {'used_pct': 84.9, 'free_mb': 1500.0}).status, 'clear')
        r = a.eval_jobs(system, NOW, {'total_mb': 9800.0, 'used_pct': 91.2, 'free_mb': 860.0})
        self.assertEqual((r.status, list(r.items)), ('firing', ['disk:boot']))
        self.assertEqual(r.items['disk:boot']['text'], 'Boot disk 91.2% used (860 MB free) (limit 85%)')
        self.assertEqual(a.eval_jobs(system, NOW, None).status, 'clear', 'the workflow has no boot disk to read')

    def test_read_boot_never_raises(self):
        self.assertEqual(a.read_boot(lambda: (_ for _ in ()).throw(OSError(SECRET)))['error'], 'OSError')
        self.assertEqual(a.read_boot(lambda: None)['error'], 'bad shape')
        real = a.read_boot()
        self.assertIsNone(real['error'])
        self.assertTrue(0 <= real['body']['used_pct'] <= 100)

    def test_only_the_service_reads_the_boot_disk(self):
        snap = snapshot()
        full = {'status': 200, 'body': {'used_pct': 97.0, 'free_mb': 300.0}, 'error': None}
        none = {'status': 200, 'body': [], 'error': None}
        seen = {}
        with patch.object(a, 'read_production', lambda *_, **__: copy.deepcopy(snap)), \
                patch.object(a, 'read_positions', lambda *_: none), patch.object(a, 'read_boot', lambda *_: full), \
                patch.object(a, 'report', lambda results, *_: seen.update(results)):
            a.run('http://127.0.0.1:8080', a.REPO, 'analyst-token', None, dry_run=True, writer='service',
                  log=[].append, now=NOW, gcp=lambda: none)
            self.assertIn('disk:boot', seen['jobs'].items)
            seen.clear()
            a.run('https://desk.example', a.REPO, 'analyst-token', None, dry_run=True, log=[].append, now=NOW)
            self.assertNotIn('jobs: disk:boot', seen['watchdog'].items)
            self.assertNotIn('jobs', seen, 'the workflow writes only its own classes')


class FakePubSub:
    """The subscription: ``pull`` hands out messages until acknowledged; ``ack`` records what it was given and, when
    ``state`` is set, what the state file held at that moment."""

    def __init__(self, *payloads, fail=None, state=None):
        self.queue = [(f'ack-{i}', p if isinstance(p, bytes) else json.dumps(p).encode()) for i, p in enumerate(payloads)]
        self.acked, self.fail, self.state, self.saw = [], fail, state, None

    def pull(self):
        if self.fail:
            raise self.fail
        return list(self.queue)

    def ack(self, ids):
        self.saw = json.loads(Path(self.state).read_text()) if self.state else None
        self.acked += ids
        self.queue = [m for m in self.queue if m[0] not in ids]


def incident(state='open', incident_id='0.delivery-test'):
    """The recorded notification (fixtures/alerts/gcp_incident.json, also the owner's delivery test), opened or closed."""
    msg = load('gcp_incident')
    msg['incident'].update(state=state, incident_id=incident_id)
    if state == 'closed':
        msg['incident']['ended_at'] = msg['incident']['started_at'] + 1800
    return msg


class GcpIncidents(unittest.TestCase):
    """Class ``gcp`` (plan 2026-11-11-vm-memory-alert-and-cleanup.md): Cloud Monitoring incidents through Pub/Sub."""

    def setUp(self):
        import tempfile
        self.dir = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.dir.name, a.GCP_STATE)

    def tearDown(self):
        self.dir.cleanup()

    def read(self, pubsub, now=NOW):
        return a.read_gcp(pubsub, self.path, now)

    def test_an_open_incident_opens_one_issue_with_the_policy_and_time_only(self):
        r = a.eval_gcp(self.read(FakePubSub(incident()))['body'])
        self.assertEqual((r.status, list(r.items)), ('firing', ['policy:Desk VM memory at or above 90% for 15 minutes']))
        self.assertIn('gcp', a.IN_SERVICE)
        gh = FakeGitHub()
        self.assertEqual(run(only('gcp', r), gh)[0], [('gcp', 'create')])
        [issue] = gh.issues
        self.assertEqual([l['name'] for l in issue['labels']], ['alert', 'alert:gcp'])
        self.assertIn('Desk VM memory at or above 90% for 15 minutes: open since 2026-09-21T14:13:20+00:00', issue['body'])
        self.assertNotIn('SECRET', issue['body'], 'no summary, resource, url or documentation from the payload')
        self.assertNotIn('0.93', issue['body'])

    def test_the_closed_message_clears_it_under_the_usual_rule(self):
        self.read(FakePubSub(incident()))
        firing = a.eval_gcp(self.read(FakePubSub())['body'])
        self.assertEqual(firing.status, 'firing', 'no new message: the stored incident stays open')
        gh = FakeGitHub()
        run(only('gcp', firing), gh)
        clear = a.eval_gcp(self.read(FakePubSub(incident('closed')))['body'])
        self.assertEqual(clear.status, 'clear')
        self.assertEqual(run(only('gcp', clear), gh, now=NOW + timedelta(minutes=30))[0], [('gcp', 'update')],
                         'a quiet body refresh, no close before CLEAR_AFTER')
        actions = run(only('gcp', clear), gh, now=NOW + timedelta(hours=7))[0]
        self.assertEqual(actions, [('gcp', 'comment'), ('gcp', 'close')])

    def test_a_late_open_after_its_close_does_not_reopen(self):
        self.read(FakePubSub(incident('closed'), incident()))
        self.assertEqual(self.read(FakePubSub(incident()))['body'], [], 'redelivered or out of order')
        self.read(FakePubSub(), now=NOW + a.GCP_FORGET + timedelta(hours=1))
        self.assertNotIn('0.delivery-test', json.loads(Path(self.path).read_text())['closed'], 'forgotten after 8 days')

    def test_no_token_or_a_refused_pull_is_unknown_and_touches_nothing(self):
        firing = a.eval_gcp(self.read(FakePubSub(incident()))['body'])
        gh = FakeGitHub()
        run(only('gcp', firing), gh)
        os.remove(self.path)
        for fail in (urllib.error.URLError(socket.gaierror('metadata.google.internal')),
                     urllib.error.HTTPError('https://pubsub.googleapis.com/x', 403, SECRET, {}, None)):
            r = self.read(FakePubSub(fail=fail))
            self.assertIsNone(r['body'])
            self.assertNotIn(SECRET, r['error'])
            self.assertEqual(a.eval_gcp(r['body']).status, 'unknown')
            self.assertEqual(run(only('gcp', a.eval_gcp(r['body'])), gh, now=NOW + timedelta(hours=7))[0], [])
        self.assertEqual(gh.issues[0]['state'], 'open')
        self.assertFalse(os.path.exists(self.path), 'nothing stored without a pull')

    def test_without_the_subscription_variable_nothing_is_read(self):
        with patch.dict(os.environ, {a.GCP_SUBSCRIPTION: ''}), \
                patch.object(a.PubSub, 'from_metadata', side_effect=AssertionError('read')):
            self.assertEqual(a.read_gcp(path=self.path)['error'], 'ALERTS_GCP_SUBSCRIPTION not set')

    def test_messages_are_acknowledged_only_after_the_state_is_stored(self):
        bus = FakePubSub(incident(), b'not json', state=self.path)
        self.read(bus)
        self.assertEqual(bus.acked, ['ack-0', 'ack-1'], 'an unreadable message is dropped, not redelivered forever')
        self.assertIn('0.delivery-test', bus.saw['open'])
        bus = FakePubSub(incident('closed'))
        with patch.object(a.os, 'replace', side_effect=OSError('disk full')):
            self.assertEqual(self.read(bus)['error'], 'OSError')
        self.assertEqual(bus.acked, [], 'a failed write acknowledges nothing: the message comes back')

    def test_the_service_run_judges_gcp_and_the_workflow_never_does(self):
        snap = snapshot()
        none = {'status': 200, 'body': [], 'error': None}
        asked, seen = [], {}

        def gcp():
            asked.append(1)
            return self.read(FakePubSub(incident()))

        with patch.object(a, 'read_production', lambda *_, **__: copy.deepcopy(snap)), \
                patch.object(a, 'read_positions', lambda *_: none), \
                patch.object(a, 'report', lambda results, *_: seen.update(results)):
            a.run('https://desk.example', a.REPO, 'analyst-token', None, dry_run=True, log=[].append, now=NOW, gcp=gcp)
            self.assertEqual(asked, [])
            a.run('http://127.0.0.1:8080', a.REPO, 'analyst-token', None, dry_run=True, writer='service',
                  log=[].append, now=NOW, gcp=gcp)
        self.assertEqual(asked, [1])
        self.assertEqual(seen['gcp'].status, 'firing')

    def test_pull_and_ack_calls(self):
        calls = []

        def opened(req, timeout):
            calls.append((req.full_url, json.loads(req.data), req.headers.get('Authorization')))
            body = {'receivedMessages': [{'ackId': 'A1', 'message': {'data': 'eyJ4IjogMX0='}}]} \
                if req.full_url.endswith(':pull') else {}
            return io.BytesIO(json.dumps(body).encode())

        bus = a.PubSub('proj', 'tok', 'desk-alerts-prod')
        with patch.object(a.PRODUCTION, 'open', side_effect=opened):
            self.assertEqual(bus.pull(), [('A1', b'{"x": 1}')])
            bus.ack(['A1'])
            bus.ack([])
        base = 'https://pubsub.googleapis.com/v1/projects/proj/subscriptions/desk-alerts-prod'
        self.assertEqual(calls, [(base + ':pull', {'maxMessages': a.GCP_PULL_MAX, 'returnImmediately': True}, 'Bearer tok'),
                                 (base + ':acknowledge', {'ackIds': ['A1']}, 'Bearer tok')])


if __name__ == '__main__':
    unittest.main()
