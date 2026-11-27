"""lab/marketdata/liquidations.py and lab/marketdata/ws.py (#3365): the keyless liquidation-feed recorder of
perp-liquidation-reversion. Side mapping, parsing a recorded fixture of real public pushes, heartbeat hour coverage
(an hour with a disconnect is not covered), reconnect, day files, and the scheduler job ``liq_record``. No network:
fake connections and a local socket pair."""
from __future__ import annotations

import gzip
import json
import os
import socket
import tempfile
import threading
import time
import tomllib
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from lab.marketdata import liquidations as liq
from lab.marketdata import ws
from lab.paths import EXPERIMENTS

FIXTURE = Path(__file__).parent / 'fixtures' / 'liquidations' / 'live_2026-11-23.json'
H = liq.HOUR_MS
T0 = int(datetime(2026, 12, 7, tzinfo=timezone.utc).timestamp() * 1000)  # an hour boundary


def beats(session, start, end, every_s=30, down=None):
    """A session's heartbeat lines: ``up`` at ``start``, a beat every ``every_s`` to ``end``, ``down`` at ``down``."""
    out = [{'t': start, 'event': 'up', 'session': session}]
    t = start + every_s * 1000
    while t <= end:
        out.append({'t': t, 'event': 'beat', 'session': session})
        t += every_s * 1000
    if down is not None:
        out.append({'t': down, 'event': 'down', 'session': session, 'reason': 'WsError: drop'})
    return out


class SideMapping(unittest.TestCase):
    def test_bybit_buy_is_a_long_liquidated_a_forced_sell(self):
        self.assertEqual(liq.liquidated_side('Buy'), 'long')
        self.assertEqual(liq.forced_flow('Buy'), 'sell')

    def test_bybit_sell_is_a_short_liquidated_a_forced_buy(self):
        self.assertEqual(liq.liquidated_side('Sell'), 'short')
        self.assertEqual(liq.forced_flow('Sell'), 'buy')

    def test_an_unknown_side_is_refused_never_guessed(self):
        for bad in ('buy', 'long', '', None):
            with self.assertRaises(ValueError):
                liq.liquidated_side(bad)

    def test_the_recorded_known_move_agrees_with_okx(self):
        """In the fixture's window BTC rose and OKX named the liquidated positions ``posSide: short`` (forced buys);
        Bybit sent the same window's BTC liquidations as ``S = Sell``, which the mapping reads as shorts."""
        fx = json.loads(FIXTURE.read_text())
        okx_sides = {d['posSide'] for m in fx['okx'] for p in [liq.parse_okx(m['text'])] if p.kind == 'data'
                     for item in json.loads(p.line)['data'] if item['instId'] == 'BTC-USDT-SWAP' for d in item['details']}
        bybit = [r for m in fx['bybit'] for p in [liq.parse_bybit(m['text'])] if p.kind == 'data'
                 for r in json.loads(p.line)['data'] if r['s'] == 'BTCUSDT']
        self.assertEqual(okx_sides, {'short'})
        self.assertTrue(bybit)
        self.assertEqual({liq.liquidated_side(r['S']) for r in bybit}, {'short'})
        prices = [float(r['p']) for r in bybit]
        self.assertGreater(prices[-1], prices[0])  # the move: up, so shorts were the ones forced out


class Parsing(unittest.TestCase):
    def setUp(self):
        self.fx = json.loads(FIXTURE.read_text())

    def test_bybit_acks_pongs_and_pushes(self):
        kinds = [liq.parse_bybit(m['text']).kind for m in self.fx['bybit']]
        self.assertEqual(kinds.count('ack'), 2)
        self.assertIn('pong', kinds)
        data = [liq.parse_bybit(m['text']) for m in self.fx['bybit'] if liq.parse_bybit(m['text']).kind == 'data']
        self.assertTrue(data)
        for p in data:
            m = json.loads(p.line)
            self.assertIn(m['topic'], liq.BYBIT_TOPICS)
            self.assertEqual(p.rows, len(m['data']))
            for r in m['data']:
                self.assertEqual(set(r), {'T', 's', 'S', 'v', 'p'})
                self.assertIsInstance(r['T'], int)
                self.assertIsInstance(r['v'], str)  # sizes and prices kept as the venue sent them
                self.assertIsInstance(r['p'], str)
                self.assertIn(r['S'], ('Buy', 'Sell'))

    def test_bybit_refusal_and_foreign_topics(self):
        self.assertEqual(liq.parse_bybit('{"success":false,"ret_msg":"error:handler not found","op":"subscribe"}').kind,
                         'error')
        self.assertEqual(liq.parse_bybit('{"topic":"allLiquidation.PEPEUSDT","data":[]}').kind, 'other')
        with self.assertRaises(ValueError):
            liq.parse_bybit('not json')

    def test_okx_keeps_only_the_eleven_coins(self):
        parsed = [liq.parse_okx(m['text']) for m in self.fx['okx']]
        kinds = [p.kind for p in parsed]
        self.assertEqual(kinds.count('ack'), 1)
        self.assertIn('pong', kinds)
        self.assertIn('other', kinds)  # the port notice and other instruments' pushes
        data = [p for p in parsed if p.kind == 'data']
        self.assertTrue(data)
        for p in data:
            items = json.loads(p.line)['data']
            self.assertTrue(all(i['instId'] in liq.OKX_INSTRUMENTS for i in items))
            self.assertEqual(p.rows, sum(len(i['details']) for i in items))
        foreign = [m for m in self.fx['okx'] if 'details' in m['text'] and liq.parse_okx(m['text']).kind == 'other']
        self.assertTrue(foreign)

    def test_okx_error_event(self):
        p = liq.parse_okx('{"event":"error","code":"60012","msg":"Invalid request"}')
        self.assertEqual((p.kind, p.detail), ('error', '60012: Invalid request'))

    def test_bybit_subscribes_in_requests_of_at_most_ten_topics(self):
        reqs = [json.loads(r) for r in liq.VENUES['bybit'].subscribe]
        self.assertTrue(all(len(r['args']) <= 10 for r in reqs))
        self.assertEqual([a for r in reqs for a in r['args']], [f'allLiquidation.{c}USDT' for c in liq.COINS])

    @unittest.skipUnless((EXPERIMENTS / 'perp-liquidation-reversion.toml').exists(), 'the toml lands with #3364')
    def test_coins_are_the_toml_universe(self):
        spec = tomllib.loads((EXPERIMENTS / 'perp-liquidation-reversion.toml').read_text())
        self.assertEqual(list(liq.COINS), spec['universe'])


class Coverage(unittest.TestCase):
    def test_a_continuous_session_covers_its_whole_hours(self):
        spans = liq.intervals(beats(T0 - 60_000, T0 - 60_000, T0 + 3 * H + 30_000))
        self.assertEqual(liq.covered_hours(spans, T0, T0 + 3 * H), [T0, T0 + H, T0 + 2 * H])

    def test_an_hour_with_a_disconnect_is_not_covered(self):
        lines = beats(1, T0 - 60_000, T0 + H + 600_000, down=T0 + H + 610_000) \
            + beats(T0 + H + 615_000, T0 + H + 615_000, T0 + 3 * H + 30_000)
        covered = liq.covered_hours(liq.intervals(lines), T0, T0 + 3 * H)
        self.assertEqual(covered, [T0, T0 + 2 * H])  # the hour with the 5-second reconnect is lost

    def test_a_restart_without_a_down_line_breaks_the_hour(self):
        lines = beats(1, T0 - 60_000, T0 + 1_800_000) + beats(T0 + 1_810_000, T0 + 1_810_000, T0 + 2 * H + 30_000)
        self.assertEqual(liq.covered_hours(liq.intervals(lines), T0, T0 + 2 * H), [T0 + H])

    def test_a_silent_gap_breaks_the_hour_even_in_one_session(self):
        lines = [r for r in beats(1, T0 - 60_000, T0 + 2 * H + 30_000)
                 if not T0 + 600_000 < r['t'] < T0 + 600_000 + (liq.BEAT_GAP_S + 30) * 1000]
        self.assertEqual(liq.covered_hours(liq.intervals(lines), T0, T0 + 2 * H), [T0 + H])

    def test_a_session_that_comes_up_mid_hour_misses_that_hour(self):
        lines = beats(T0 + 5_000, T0 + 5_000, T0 + 2 * H + 30_000)
        self.assertEqual(liq.covered_hours(liq.intervals(lines), T0, T0 + 2 * H), [T0 + H])

    def test_an_hour_is_judged_only_once_complete(self):
        lines = beats(1, T0 - 60_000, T0 + H + 1_000_000)
        self.assertEqual(liq.covered_hours(liq.intervals(lines), T0, T0 + H + 1_000_000), [T0])

    def test_coverage_reads_day_files_plain_and_gzipped(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / 'bybit' / 'beats'
            folder.mkdir(parents=True)
            lines = beats(T0 - 2 * H, T0 - 2 * H, T0 + 2 * H + 30_000)  # across midnight UTC
            before = [r for r in lines if r['t'] < T0]
            after = [r for r in lines if r['t'] >= T0]
            with gzip.open(folder / f'{liq.day_of(T0 - H)}.ndjson.gz', 'wt') as f:
                f.write(''.join(json.dumps(r) + '\n' for r in before))
            (folder / f'{liq.day_of(T0)}.ndjson').write_text(''.join(json.dumps(r) + '\n' for r in after) + 'garbage\n')
            out = liq.coverage(Path(tmp), 'bybit', T0 - H, T0 + 2 * H)
        self.assertEqual((out['hours'], out['covered'], out['share'], out['uncovered']), (3, 3, 1.0, []))


class FakeConn:
    """A scripted connection: each ``recv`` returns the next item (an exception is raised); then None."""

    def __init__(self, script, stop=None):
        self.script, self.stop, self.sent, self.closed = list(script), stop, [], False
        self.last_rx = time.monotonic()

    def send_text(self, text):
        self.sent.append(text)

    def recv(self, timeout):
        if not self.script:
            if self.stop is not None:
                self.stop.set()
            time.sleep(0.005)
            return None
        item = self.script.pop(0)
        if isinstance(item, BaseException):
            raise item
        self.last_rx = time.monotonic()
        return item

    def close(self):
        self.closed = True


ACK = '{"success":true,"ret_msg":"","op":"subscribe"}'
PUSH = '{"topic":"allLiquidation.BTCUSDT","type":"snapshot","ts":1,"data":[{"T":1,"s":"BTCUSDT","S":"Buy","v":"0.1","p":"60000"}]}'


class Recording(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.addCleanup(self.tmp.cleanup)

    def lines(self, *parts):
        return [json.loads(x) for p in sorted((self.root / 'bybit').joinpath(*parts).glob('*.ndjson'))
                for x in p.read_text().splitlines()]

    def test_reconnects_after_a_drop_and_writes_its_reason(self):
        stop = threading.Event()
        conns = [FakeConn([ACK, ACK, PUSH, ws.WsError('WsError: the server closed the socket')]),
                 FakeConn([ACK, ACK, PUSH], stop=stop)]
        made = []

        def connect(url):
            self.assertEqual(url, liq.BYBIT_URL)
            made.append(conns[len(made)])
            return made[-1]

        rec = liq.Recorder(liq.VENUES['bybit'], self.root, stop, connect=connect, backoff=(0.01, 0.02))
        rec.run()
        self.assertEqual(len(made), 2)
        self.assertTrue(all(c.closed for c in made))
        self.assertEqual(made[0].sent, list(liq.VENUES['bybit'].subscribe))
        data = self.lines()
        self.assertEqual(len(data), 2)
        self.assertEqual(data[0]['m']['data'][0]['S'], 'Buy')  # the raw push, fields as sent
        self.assertIsInstance(data[0]['rx'], int)
        events = [(b['event'], b.get('reason')) for b in self.lines('beats')]
        self.assertEqual(events, [('up', None), ('down', 'WsError: the server closed the socket'), ('up', None),
                                  ('down', 'stopped')])
        self.assertEqual(rec.sessions, 2)
        self.assertEqual(self.lines('beats')[-1]['messages'], 2)

    def test_a_failed_connect_is_a_down_line_and_the_wait_doubles(self):
        stop, waits = threading.Event(), []

        def connect(url):
            if len(waits) >= 3:
                stop.set()
            raise ws.WsError('WsError: connect to stream.bybit.com failed: OSError: unreachable')

        rec = liq.Recorder(liq.VENUES['bybit'], self.root, stop, connect=connect, backoff=(0.01, 0.03))
        with patch.object(stop, 'wait', side_effect=lambda s: waits.append(s)):
            rec.run()
        self.assertEqual(waits, [0.02, 0.03, 0.03, 0.03])
        downs = self.lines('beats')
        self.assertEqual({b['event'] for b in downs}, {'down'})
        self.assertTrue(all('unreachable' in b['reason'] for b in downs))
        self.assertTrue(all(b['session'] is None for b in downs))

    def test_a_refused_subscription_ends_the_session(self):
        stop = threading.Event()
        conn = FakeConn(['{"success":false,"ret_msg":"error:invalid topic","op":"subscribe"}'])
        rec = liq.Recorder(liq.VENUES['bybit'], self.root, stop, connect=lambda url: conn, backoff=(0.01, 0.01))
        with patch.object(stop, 'wait', side_effect=lambda s: stop.set()):
            rec.run()
        (down,) = self.lines('beats')
        self.assertIn('subscription refused: error:invalid topic', down['reason'])

    def test_a_silent_connection_is_ended_and_pings_are_sent(self):
        stop = threading.Event()

        class Silent(FakeConn):
            def recv(self, timeout):
                if self.script:
                    return super().recv(timeout)
                self.last_rx -= 50  # time passes with no frame
                return None

        conn = Silent([ACK, ACK])
        rec = liq.Recorder(liq.VENUES['bybit'], self.root, stop, connect=lambda url: conn, backoff=(0.01, 0.01))
        with patch.object(stop, 'wait', side_effect=lambda s: stop.set()):
            rec.run()
        self.assertEqual([b['event'] for b in self.lines('beats')], ['up', 'down'])
        self.assertIn(f'no frame for {liq.LIVE_S} s', self.lines('beats')[-1]['reason'])

    def test_a_bad_message_is_counted_and_dropped(self):
        stop = threading.Event()
        conn = FakeConn([ACK, ACK, '{not json', PUSH], stop=stop)
        rec = liq.Recorder(liq.VENUES['bybit'], self.root, stop, connect=lambda url: conn)
        rec.run()
        self.assertEqual((rec.bad, len(self.lines())), (1, 1))

    def test_the_day_turn_gzips_yesterday(self):
        now = [T0 / 1000 - 10]
        stop = threading.Event()
        rec = liq.Recorder(liq.VENUES['bybit'], self.root, stop, clock=lambda: now[0])
        rec.store(liq.parse_bybit(PUSH))
        rec.beat('beat', 1)
        now[0] = T0 / 1000 + 10
        rec.store(liq.parse_bybit(PUSH))
        folder = self.root / 'bybit'
        y, d = liq.day_of(T0 - 1), liq.day_of(T0)
        self.assertEqual(sorted(p.name for p in folder.iterdir() if p.is_file()), [f'{y}.ndjson.gz', f'{d}.ndjson'])
        self.assertTrue((folder / 'beats' / f'{y}.ndjson.gz').exists())
        with gzip.open(folder / f'{y}.ndjson.gz', 'rt') as f:
            self.assertEqual(len(f.read().splitlines()), 1)
        self.assertEqual(rec.messages, 1)  # today's count starts again

    def test_a_restart_continues_today_s_count(self):
        rec = liq.Recorder(liq.VENUES['bybit'], self.root)
        rec.store(liq.parse_bybit(PUSH))
        rec.store(liq.parse_bybit(PUSH))
        again = liq.Recorder(liq.VENUES['bybit'], self.root)
        again.store(liq.parse_bybit(PUSH))
        self.assertEqual(again.messages, 3)


class Status(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.addCleanup(self.tmp.cleanup)

    def write(self, venue, lines):
        folder = self.root / venue / 'beats'
        folder.mkdir(parents=True, exist_ok=True)
        for r in lines:
            with (folder / f"{liq.day_of(r['t'])}.ndjson").open('a') as f:
                f.write(json.dumps({**r, 'messages': 7, 'last_message': r['t'] - 1000}) + '\n')

    def test_connected_with_counts_and_24h_coverage(self):
        now = T0 + 25 * H + 40_000
        for v in liq.VENUES:
            self.write(v, beats(T0 - 1000, T0 - 1000, now - 5_000))
        out = liq.status(self.root, now)
        self.assertEqual(out['down'], [])
        b = out['venues']['bybit']
        self.assertEqual((b['state'], b['hours_covered_24h'], b['messages_today'], b['reason']), ('connected', 24, 7, None))
        self.assertEqual(b['session_since'], liq.iso(T0 - 1000))
        self.assertEqual(out['as_of'], liq.iso(now))

    def test_down_names_the_reason(self):
        now = T0 + 2 * H
        self.write('bybit', beats(1, T0, T0 + H, down=T0 + H + 1000))
        self.write('okx', beats(1, T0, now - 1000))
        out = liq.status(self.root, now)
        self.assertEqual(out['down'], ['bybit'])
        self.assertEqual(out['venues']['bybit']['reason'], 'WsError: drop')
        self.assertEqual(out['venues']['bybit']['last_down_reason'], 'WsError: drop')

    def test_silence_is_down_and_a_fresh_start_is_connecting(self):
        now = T0 + 2 * H
        self.write('bybit', beats(1, T0, T0 + H))
        self.assertEqual(liq.status(self.root, now)['venues']['bybit']['state'], 'down')
        self.assertIn('no heartbeat for', liq.status(self.root, now)['venues']['bybit']['reason'])
        started = {'bybit': now - 30_000, 'okx': now - 30_000}
        self.assertEqual(liq.status(self.root, now, started)['venues']['bybit']['state'], 'connecting')  # old process's
        self.assertEqual(liq.status(self.root, now + 200_000, started)['down'], ['bybit', 'okx'])
        self.assertEqual(liq.status(self.root, now)['venues']['okx']['reason'], 'no heartbeat yet')


class WebSocketClient(unittest.TestCase):
    def pair(self):
        a, b = socket.socketpair()
        self.addCleanup(a.close)
        self.addCleanup(b.close)
        return a, b

    def test_handshake_checks_the_accept_and_keeps_early_bytes(self):
        client, server = self.pair()
        key = 'dGhlIHNhbXBsZSBub25jZQ=='
        server.sendall(('HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n'
                        f'Sec-WebSocket-Accept: {ws.accept_for(key)}\r\n\r\n').encode() + ws.frame(ws.OP_TEXT, b'hi', b''))
        rest = ws.handshake(client, 'example.test', '/v5/public/linear', key)
        self.assertEqual(ws.accept_for(key), 's3pPLMBiTxaQ9kYGzzhZRbK+xOo=')  # RFC 6455's own example
        request = server.recv(4096).decode()
        self.assertIn('GET /v5/public/linear HTTP/1.1', request)
        self.assertNotIn('Authorization', request)
        conn = ws.Conn(client)
        conn.buf += rest
        self.assertEqual(conn.recv(1), 'hi')

    def test_a_wrong_accept_or_status_is_refused(self):
        for reply in (b'HTTP/1.1 403 Forbidden\r\n\r\n', b'HTTP/1.1 101 OK\r\nSec-WebSocket-Accept: nope\r\n\r\n'):
            client, server = self.pair()
            server.sendall(reply)
            with self.assertRaises(ws.WsError):
                ws.handshake(client, 'example.test', '/', 'dGhlIHNhbXBsZSBub25jZQ==')

    def test_frames_ping_pong_fragments_and_close(self):
        client, server = self.pair()
        conn = ws.Conn(client)
        big = b'x' * 70_000  # a 64-bit length
        server.sendall(ws.frame(ws.OP_PING, b'p1', b'') + bytes([0x01, 3]) + b'abc' + bytes([0x80, 3]) + b'def'
                       + ws.frame(ws.OP_TEXT, big, b''))
        self.assertEqual(conn.recv(1), 'abcdef')
        self.assertEqual(conn.recv(1), big.decode())
        pong = server.recv(64)
        self.assertEqual(pong[0], 0x80 | ws.OP_PONG)
        self.assertTrue(pong[1] & 0x80)  # client frames are masked
        self.assertEqual(bytes(b ^ pong[2 + i % 4] for i, b in enumerate(pong[6:8])), b'p1')
        self.assertIsNone(conn.recv(0.05))  # nothing more: a timeout, not an error
        server.sendall(ws.frame(ws.OP_CLOSE, (1001).to_bytes(2, 'big') + b'going away', b''))
        with self.assertRaisesRegex(ws.WsError, 'code 1001: going away'):
            conn.recv(1)

    def test_a_partial_frame_waits_for_its_rest(self):
        client, server = self.pair()
        conn = ws.Conn(client)
        whole = ws.frame(ws.OP_TEXT, b'{"a":1}', b'')
        server.sendall(whole[:3])
        self.assertIsNone(conn.recv(0.05))
        server.sendall(whole[3:])
        self.assertEqual(conn.recv(1), '{"a":1}')

    def test_memory_is_bounded_and_protocol_errors_end_the_connection(self):
        client, server = self.pair()
        conn = ws.Conn(client, max_message=100)
        server.sendall(ws.frame(ws.OP_TEXT, b'y' * 101, b''))
        with self.assertRaisesRegex(ws.WsError, 'over the 100-byte limit'):
            conn.recv(1)
        with self.assertRaisesRegex(ws.WsError, 'masked'):
            ws.parse_frame(bytearray(ws.frame(ws.OP_TEXT, b'z')))
        client2, server2 = self.pair()
        server2.close()
        with self.assertRaisesRegex(ws.WsError, 'closed the socket'):
            ws.Conn(client2).recv(1)

    def test_only_wss_urls(self):
        with self.assertRaises(ws.WsError):
            ws.connect('ws://stream.bybit.com/v5/public/linear')


class SchedulerJob(unittest.TestCase):
    """terminal/scheduler.py ``liq_record``: off switches, status-only mode, a down venue as a visible failure."""

    @classmethod
    def setUpClass(cls):
        os.environ.setdefault('DESK_ENV', 'dev')
        import sys
        sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'terminal'))
        import scheduler
        cls.scheduler = scheduler

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        patcher = patch.object(self.scheduler, 'DATA', Path(self.tmp.name))
        patcher.start()
        self.addCleanup(patcher.stop)

    def beats_now(self, venue, down=False):
        now = int(time.time() * 1000)
        folder = Path(self.tmp.name) / 'liquidations' / venue / 'beats'
        folder.mkdir(parents=True, exist_ok=True)
        lines = beats(now - 600_000, now - 600_000, now - 1000, down=now - 500 if down else None)
        (folder / f'{liq.day_of(now)}.ndjson').write_text(''.join(json.dumps(r) + '\n' for r in lines))

    def test_off_switches_start_nothing(self):
        for env in ({'LIQ_RECORD': '0'}, {'STAGING': '1'}):
            with patch.dict(os.environ, env), patch.object(liq, 'ensure_running', side_effect=AssertionError):
                self.assertEqual(self.scheduler.liq_record_job(), {'off': 'LIQ_RECORD=0 or staging'})

    def test_status_mode_reads_the_files_and_starts_no_thread(self):
        for v in liq.VENUES:
            self.beats_now(v)
        with patch.dict(os.environ, {'LIQ_RECORD': 'status'}), patch.object(liq, 'ensure_running', side_effect=AssertionError):
            out = self.scheduler.liq_record_job()
        self.assertEqual({v['state'] for v in out['venues'].values()}, {'connected'})

    def test_a_down_venue_fails_the_job_with_its_reason_and_serves_the_status(self):
        self.beats_now('bybit', down=True)
        self.beats_now('okx')
        with patch.dict(os.environ, {'LIQ_RECORD': '1'}), \
                patch.object(liq, 'ensure_running', return_value={'started': [], 'since': {'bybit': 0, 'okx': 0}}):
            with self.assertRaises(self.scheduler.RecorderDown) as caught:
                self.scheduler.liq_record_job()
        self.assertIn('bybit not connected', str(caught.exception))
        self.assertIn('WsError: drop', str(caught.exception))
        self.assertEqual(caught.exception.value['down'], ['bybit'])

    def test_wired_as_a_one_minute_job(self):
        self.assertEqual(self.scheduler.CADENCE['liq_record'], 60)
        self.assertIs(self.scheduler.JOB_FNS['liq_record'], self.scheduler.liq_record_job)


class Runner(unittest.TestCase):
    def test_ensure_running_restarts_a_dead_thread_only(self):
        made = []

        class Rec:
            def __init__(self, venue, root):
                self.venue, self.started, self.stop = venue, len(made), threading.Event()
                made.append(self)

            def run(self):
                if self.venue.name == 'okx' and self.started < 2:
                    return  # ends at once: the next pass starts it again
                self.stop.wait(5)

        with tempfile.TemporaryDirectory() as tmp, patch.object(liq, 'Recorder', Rec), \
                patch.dict(liq._RUNNING, clear=True):
            self.addCleanup(liq.stop_all, 1)
            first = liq.ensure_running(Path(tmp))
            liq._RUNNING['okx'][1].join(1)
            second = liq.ensure_running(Path(tmp))
            liq.stop_all(1)
        self.assertEqual(first['started'], ['bybit', 'okx'])
        self.assertEqual(second['started'], ['okx'])
        self.assertEqual(len(made), 3)


class OneWriter(unittest.TestCase):
    """#3374: the recorder runs in its own container (desk-liq); the trader process must never be a second writer."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / 'liquidations'
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(liq.stop_all, 1)

    def test_the_lock_admits_one_holder_and_frees_on_close(self):
        first = liq.claim(self.root)
        self.assertIsNotNone(first)
        self.assertIsNone(liq.claim(self.root))
        first.close()
        again = liq.claim(self.root)
        self.assertIsNotNone(again)
        again.close()

    def test_the_trader_starts_no_thread_while_the_container_holds_the_lock(self):
        held = liq.claim(self.root)
        self.addCleanup(held.close)
        with patch.object(liq, 'Recorder', side_effect=AssertionError), patch.dict(liq._RUNNING, clear=True):
            out = liq.ensure_running(self.root)
            self.assertEqual(out, {'started': [], 'since': None, 'elsewhere': True})
            self.assertEqual(liq._RUNNING, {})

    def test_the_standalone_runner_waits_for_the_lock_and_records_nothing_meanwhile(self):
        held = liq.claim(self.root)
        self.addCleanup(held.close)
        stop = threading.Event()
        threading.Timer(0.2, stop.set).start()
        with patch.object(liq, 'Recorder', side_effect=AssertionError):
            self.assertEqual(liq.run_forever(self.root, stop, wait_s=0.05), 0)

    def test_the_standalone_runner_records_until_stopped_then_frees_the_lock(self):
        stop = threading.Event()
        ran = []

        class Rec:
            def __init__(self, venue, root, stop_event):
                self.venue, self.stop = venue, stop_event

            def run(self):
                ran.append(self.venue.name)
                self.stop.wait(5)

        threading.Timer(0.2, stop.set).start()
        with patch.object(liq, 'Recorder', Rec):
            self.assertEqual(liq.run_forever(self.root, stop), 0)
        self.assertEqual(sorted(ran), sorted(liq.VENUES))
        free = liq.claim(self.root)
        self.assertIsNotNone(free)
        free.close()

    def test_the_recorder_loads_no_order_account_or_key_code(self):
        import subprocess
        import sys
        code = ('import sys, lab.marketdata.liquidations; '
                'print(" ".join(sorted(m for m in sys.modules if m.startswith(("lab", "terminal", "ccxt")))))')
        done = subprocess.run([sys.executable, '-c', code], capture_output=True, text=True, timeout=60,
                              cwd=Path(__file__).resolve().parents[1])
        self.assertEqual(done.returncode, 0, done.stderr)
        loaded = set(done.stdout.split())
        self.assertIn('lab.marketdata.liquidations', loaded)
        # lab.marketdata's package loads lab.venues' types and lab.trading.safety's guards, never a venue adapter, an
        # order path or a key reader (and its container gets no key: ops/tests/test_prod_vm_start.py).
        orders = {m for m in loaded if m.startswith(('lab.venues.', 'lab.predmarkets', 'lab.explore', 'terminal', 'ccxt'))
                  or m in ('lab.trading.live', 'lab.trading.live_ai', 'lab.trading.perps', 'lab.trading.alpaca')}
        self.assertEqual(orders, set())


if __name__ == '__main__':
    unittest.main()
