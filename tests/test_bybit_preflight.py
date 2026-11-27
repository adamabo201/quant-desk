"""Unit tests for Bybit V5 client and Pre-Flight Diagnostic Probe.

All tests mock network calls ensuring zero live network requests during execution.
"""
from __future__ import annotations

import io
import json
import logging
import socket
import unittest
import urllib.error
from unittest.mock import MagicMock, patch

from lab.venues import bybit, bybit_preflight
from lab.venues.bybit import (
    BybitAuthError,
    BybitClient,
    BybitError,
    BybitNetworkError,
    BybitRateLimitError,
    BybitRequestError,
    generate_signature,
    normalize_symbol,
)
from lab.venues.bybit_preflight import BybitPreflightProbe, DiagnosticCheck, format_cli_output, main


class TestBybitSignaturesAndSymbols(unittest.TestCase):
    def test_generate_signature_deterministic(self):
        secret = "ch458097435874395"
        key = "api_key_test_123"
        ts = 1729000000000
        recv = 5000
        payload = "accountType=UNIFIED"
        sig = generate_signature(secret, key, ts, recv, payload)
        self.assertIsInstance(sig, str)
        self.assertEqual(len(sig), 64)  # SHA-256 hex string is 64 chars
        # Re-generating with identical inputs yields identical signature
        self.assertEqual(sig, generate_signature(secret, key, ts, recv, payload))

    def test_generate_signature_different_payloads(self):
        secret = "secret"
        key = "key"
        ts = 1000
        sig1 = generate_signature(secret, key, ts, 5000, "category=spot")
        sig2 = generate_signature(secret, key, ts, 5000, '{"category":"spot"}')
        self.assertNotEqual(sig1, sig2)

    def test_normalize_symbol(self):
        self.assertEqual(normalize_symbol("BTC/USDT"), "BTCUSDT")
        self.assertEqual(normalize_symbol("BTC/USD"), "BTCUSDT")
        self.assertEqual(normalize_symbol("ETH/USDT:USDT"), "ETHUSDT")
        self.assertEqual(normalize_symbol("SOLUSDT"), "SOLUSDT")
        self.assertEqual(normalize_symbol("aave/usdt"), "AAVEUSDT")


class TestBybitClient(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        logging.disable(logging.CRITICAL)

    @classmethod
    def tearDownClass(cls):
        logging.disable(logging.NOTSET)

    def setUp(self):
        self.sleeps = []
        self.client = BybitClient(
            api_key="mock_key",
            api_secret="mock_secret",
            demo=True,
            timeout_s=1.0,
            max_retries=3,
            backoff_base_s=0.01,
            sleep_fn=lambda s: self.sleeps.append(s)
        )

    def _mock_response(self, data: dict, status: int = 200):
        resp = MagicMock()
        resp.read.return_value = json.dumps(data).encode("utf-8")
        resp.code = status
        resp.__enter__.return_value = resp
        return resp

    def test_build_headers_unconfigured_and_configured(self):
        unconf = BybitClient(api_key="", api_secret="", demo=True)
        h_unconf = unconf._build_headers(1729000000000)
        self.assertNotIn("X-BAPI-API-KEY", h_unconf)
        self.assertNotIn("X-BAPI-SIGN", h_unconf)

        h_conf = self.client._build_headers(1729000000000, "category=spot")
        self.assertEqual(h_conf["X-BAPI-API-KEY"], "mock_key")
        self.assertIn("X-BAPI-SIGN", h_conf)

    @patch("urllib.request.urlopen")
    def test_post_request_with_body(self, mock_urlopen):
        mock_urlopen.return_value = self._mock_response({
            "retCode": 0,
            "retMsg": "OK",
            "result": {"orderId": "ord123"}
        })
        res = self.client._request("POST", "/v5/order/create", body={"symbol": "BTCUSDT", "qty": "0.1"}, auth=True)
        self.assertEqual(res["result"]["orderId"], "ord123")

    @patch("urllib.request.urlopen")
    def test_successful_request(self, mock_urlopen):
        mock_urlopen.return_value = self._mock_response({
            "retCode": 0,
            "retMsg": "OK",
            "result": {"test": "data"}
        })
        res = self.client._request("GET", "/v5/test")
        self.assertEqual(res["retCode"], 0)
        self.assertEqual(res["result"]["test"], "data")
        self.assertEqual(len(self.sleeps), 0)

    @patch("urllib.request.urlopen")
    def test_rate_limit_10006_retry_success(self, mock_urlopen):
        mock_urlopen.side_effect = [
            self._mock_response({"retCode": 10006, "retMsg": "Too many visits"}),
            self._mock_response({"retCode": 0, "retMsg": "OK", "result": {"recovered": True}}),
        ]
        res = self.client._request("GET", "/v5/order/realtime", auth=True)
        self.assertEqual(res["retCode"], 0)
        self.assertTrue(res["result"]["recovered"])
        self.assertEqual(len(self.sleeps), 1)
        self.assertAlmostEqual(self.sleeps[0], 0.01)

    @patch("urllib.request.urlopen")
    def test_http_429_rate_limit_retry_exhausted(self, mock_urlopen):
        http_err = urllib.error.HTTPError(
            url="https://api-demo.bybit.com/v5/test",
            code=429,
            msg="Too Many Requests",
            hdrs={},
            fp=io.BytesIO(b'{"retCode":10006,"retMsg":"Rate limit"}')
        )
        mock_urlopen.side_effect = http_err
        with self.assertRaises(BybitRateLimitError):
            self.client._request("GET", "/v5/test")
        self.assertEqual(len(self.sleeps), 2)  # retried twice, failed on 3rd

    @patch("urllib.request.urlopen")
    def test_auth_error_no_retry(self, mock_urlopen):
        mock_urlopen.return_value = self._mock_response({
            "retCode": 10004,
            "retMsg": "Error sign, please check your signature"
        })
        with self.assertRaises(BybitAuthError):
            self.client._request("GET", "/v5/account/wallet-balance", auth=True)
        self.assertEqual(len(self.sleeps), 0)  # No retry on auth errors

    @patch("urllib.request.urlopen")
    def test_http_401_auth_error(self, mock_urlopen):
        http_err = urllib.error.HTTPError(
            url="https://api-demo.bybit.com/v5/test",
            code=401,
            msg="Unauthorized",
            hdrs={},
            fp=io.BytesIO(b'{"error":"invalid_api_key"}')
        )
        mock_urlopen.side_effect = http_err
        with self.assertRaises(BybitAuthError):
            self.client._request("GET", "/v5/test", auth=True)
        self.assertEqual(len(self.sleeps), 0)

    @patch("urllib.request.urlopen")
    def test_transient_502_retry_success(self, mock_urlopen):
        http_err = urllib.error.HTTPError(
            url="https://api-demo.bybit.com/v5/test",
            code=502,
            msg="Bad Gateway",
            hdrs={},
            fp=io.BytesIO(b"gateway error")
        )
        mock_urlopen.side_effect = [
            http_err,
            self._mock_response({"retCode": 0, "retMsg": "OK", "result": {"ok": True}})
        ]
        res = self.client._request("GET", "/v5/test")
        self.assertTrue(res["result"]["ok"])
        self.assertEqual(len(self.sleeps), 1)

    @patch("urllib.request.urlopen")
    def test_network_timeout_retry_exhausted(self, mock_urlopen):
        mock_urlopen.side_effect = socket.timeout("timed out")
        with self.assertRaises(BybitNetworkError):
            self.client._request("GET", "/v5/test")
        self.assertEqual(len(self.sleeps), 2)

    @patch("urllib.request.urlopen")
    def test_malformed_json_response(self, mock_urlopen):
        resp = MagicMock()
        resp.read.return_value = b"<html>502 Bad Gateway</html>"
        resp.__enter__.return_value = resp
        mock_urlopen.return_value = resp
        with self.assertRaises(BybitError):
            self.client._request("GET", "/v5/test")

    @patch("urllib.request.urlopen")
    def test_request_error_retcode(self, mock_urlopen):
        mock_urlopen.return_value = self._mock_response({
            "retCode": 10001,
            "retMsg": "params error: symbol is required"
        })
        with self.assertRaises(BybitRequestError):
            self.client._request("GET", "/v5/market/instruments-info")

    @patch.object(BybitClient, "get_server_time")
    def test_check_time_sync(self, mock_time):
        # Local time mocked around 1729000000000 ms
        with patch("time.time", side_effect=[1729000.000, 1729000.020]):
            mock_time.return_value = {"server_time_ms": 1729000015}
            res = self.client.check_time_sync(tolerance_ms=5000)
            self.assertTrue(res["synced"])
            self.assertAlmostEqual(res["offset_ms"], 5, delta=10)

        # Skew beyond tolerance
        with patch("time.time", side_effect=[1729000.000, 1729000.020]):
            mock_time.return_value = {"server_time_ms": 1729010000}
            res = self.client.check_time_sync(tolerance_ms=5000)
            self.assertFalse(res["synced"])
            self.assertGreater(res["offset_ms"], 5000)

    @patch.object(BybitClient, "_request")
    def test_get_server_time_nanoseconds(self, mock_req):
        mock_req.return_value = {
            "retCode": 0,
            "retMsg": "OK",
            "result": {"timeNano": "1729000000000000000", "timeSecond": "1729000000"},
            "time": 1729000000000
        }
        info = self.client.get_server_time()
        self.assertEqual(info["server_time_ms"], 1729000000000)

    @patch.object(BybitClient, "_request")
    def test_get_wallet_balance(self, mock_req):
        mock_req.return_value = {
            "retCode": 0,
            "result": {"list": [{"accountType": "UNIFIED", "totalEquity": "50000.0"}]}
        }
        res = self.client.get_wallet_balance(account_type="UNIFIED", coins=["USDT", "BTC"])
        mock_req.assert_called_once_with("GET", "/v5/account/wallet-balance",
                                         params={"accountType": "UNIFIED", "coin": "USDT,BTC"}, auth=True)
        self.assertEqual(res["result"]["list"][0]["totalEquity"], "50000.0")

    @patch.object(BybitClient, "_request")
    def test_get_open_orders(self, mock_req):
        mock_req.return_value = {"retCode": 0, "result": {"list": []}}
        self.client.get_open_orders(category="spot", symbol="BTC/USDT")
        mock_req.assert_called_once_with("GET", "/v5/order/realtime",
                                         params={"category": "spot", "limit": 50, "symbol": "BTCUSDT"}, auth=True)

    @patch.object(BybitClient, "_request")
    def test_get_instruments_info(self, mock_req):
        mock_req.return_value = {"retCode": 0, "result": {"list": []}}
        self.client.get_instruments_info(category="spot", symbol="SOL/USD")
        mock_req.assert_called_once_with("GET", "/v5/market/instruments-info",
                                         params={"category": "spot", "limit": 500, "symbol": "SOLUSDT"}, auth=False)

    def test_prepare_order_market_buy_and_sell(self):
        inst_info = {
            "lotSizeFilter": {
                "basePrecision": 4,
                "minOrderQty": 0.001,
                "maxOrderQty": 50.0,
                "qtyStep": 0.0001,
                "minOrderAmt": 5.0
            },
            "priceFilter": {"tickSize": 0.01}
        }
        # Valid Market Buy
        res = self.client.prepare_order("BTCUSDT", "buy", "market", 0.054321, instrument_info=inst_info)
        self.assertTrue(res["valid"])
        self.assertEqual(res["payload"]["symbol"], "BTCUSDT")
        self.assertEqual(res["payload"]["side"], "Buy")
        self.assertEqual(res["payload"]["orderType"], "Market")
        self.assertEqual(res["payload"]["qty"], "0.0543")  # rounded to step/precision

        # Valid Market Sell
        res_sell = self.client.prepare_order("BTCUSDT", "sell", "market", 0.1, instrument_info=inst_info)
        self.assertTrue(res_sell["valid"])
        self.assertEqual(res_sell["payload"]["side"], "Sell")

    def test_prepare_order_limit_with_tick_size(self):
        inst_info = {
            "lotSizeFilter": {"basePrecision": 2, "minOrderQty": 0.01, "maxOrderQty": 100.0, "qtyStep": 0.01, "minOrderAmt": 1.0},
            "priceFilter": {"tickSize": 0.05}
        }
        res = self.client.prepare_order("SOLUSDT", "buy", "limit", 1.234, price=150.123, instrument_info=inst_info)
        self.assertTrue(res["valid"])
        self.assertEqual(res["payload"]["qty"], "1.23")
        self.assertEqual(res["payload"]["price"], "150.1")  # rounded to 0.05 tick size

    def test_prepare_order_validation_errors(self):
        inst_info = {
            "lotSizeFilter": {"basePrecision": 4, "minOrderQty": 0.01, "maxOrderQty": 1.0, "qtyStep": 0.01, "minOrderAmt": 10.0},
            "priceFilter": {"tickSize": 0.01}
        }
        # Client order ID > 36 chars
        res = self.client.prepare_order("BTCUSDT", "buy", "market", 0.1, client_order_id="a" * 37)
        self.assertFalse(res["valid"])
        self.assertTrue(any("exceeds Bybit 36-char limit" in e for e in res["errors"]))

        # Notional below minOrderAmt
        res = self.client.prepare_order("BTCUSDT", "buy", "market", 0.01, price=100.0, instrument_info=inst_info)
        # 0.01 * 100 = 1.0 < minOrderAmt 10.0
        self.assertFalse(res["valid"])
        self.assertTrue(any("minOrderAmt" in e for e in res["errors"]))

        # No instrument info provided
        res = self.client.prepare_order("BTCUSDT", "buy", "market", 0.1, instrument_info=None)
        self.assertTrue(res["valid"])
        self.assertTrue(any("basic validation" in c for c in res["checks"]))

        # Invalid side
        res = self.client.prepare_order("BTCUSDT", "hold", "market", 0.1)
        self.assertFalse(res["valid"])

        # Qty below minOrderQty
        res = self.client.prepare_order("BTCUSDT", "buy", "market", 0.001, instrument_info=inst_info)
        self.assertFalse(res["valid"])
        self.assertTrue(any("minOrderQty" in e for e in res["errors"]))

        # Qty above maxOrderQty
        res = self.client.prepare_order("BTCUSDT", "buy", "market", 5.0, instrument_info=inst_info)
        self.assertFalse(res["valid"])
        self.assertTrue(any("maxOrderQty" in e for e in res["errors"]))

        # Limit order missing price
        res = self.client.prepare_order("BTCUSDT", "buy", "limit", 0.1, price=None, instrument_info=inst_info)
        self.assertFalse(res["valid"])
        self.assertTrue(any("Price must be specified" in e for e in res["errors"]))

    @patch("lab.marketdata.fills.observe_fill")
    def test_observe_demo_fill_exception(self, mock_observe):
        mock_observe.side_effect = RuntimeError("database locked")
        ok = self.client.observe_demo_fill("BTC/USDT", "buy", 68500.0, 0.05)
        self.assertFalse(ok)

    @patch("lab.marketdata.fills.observe_fill")
    def test_observe_demo_fill(self, mock_observe):
        mock_observe.return_value = True
        ok = self.client.observe_demo_fill("BTC/USDT", "buy", 68500.0, 0.05, fill_id="f123", fee=0.15)
        self.assertTrue(ok)
        mock_observe.assert_called_once()
        kw = mock_observe.call_args[1]
        self.assertEqual(kw["venue"], "bybit")
        self.assertEqual(kw["env"], "demo")
        self.assertEqual(kw["symbol"], "BTCUSDT")
        self.assertEqual(kw["side"], "buy")
        self.assertEqual(kw["price"], 68500.0)
        self.assertEqual(kw["qty"], 0.05)


class TestBybitPreflightProbe(unittest.TestCase):
    def setUp(self):
        self.client = MagicMock(spec=BybitClient)
        self.client.configured = True
        self.probe = BybitPreflightProbe(client=self.client, tolerance_ms=5000)

    def test_probe_signature_and_time_sync_success(self):
        self.client.check_time_sync.return_value = {
            "server_time_ms": 1729000000100,
            "local_time_ms": 1729000000000,
            "offset_ms": 100,
            "synced": True,
            "tolerance_ms": 5000
        }
        check = self.probe.probe_signature_and_time_sync()
        self.assertEqual(check.status, "PASS")
        self.assertIn("+100ms", check.message)

    def test_probe_signature_and_time_sync_skew_fail(self):
        self.client.check_time_sync.return_value = {
            "server_time_ms": 1729000010000,
            "local_time_ms": 1729000000000,
            "offset_ms": 10000,
            "synced": False,
            "tolerance_ms": 5000
        }
        check = self.probe.probe_signature_and_time_sync()
        self.assertEqual(check.status, "FAIL")
        self.assertIn("desynchronized", check.message)

    def test_probe_signature_and_time_sync_network_exception(self):
        self.client.check_time_sync.side_effect = BybitNetworkError("Connection refused")
        check = self.probe.probe_signature_and_time_sync()
        self.assertEqual(check.status, "FAIL")
        self.assertIn("Connection refused", check.message)

    def test_probe_read_endpoints_success(self):
        self.client.get_wallet_balance.return_value = {
            "retCode": 0,
            "result": {"list": [{"accountType": "UNIFIED", "totalEquity": "52345.67", "coin": [
                {"coin": "USDT", "walletBalance": "50000.0", "availableToWithdraw": "50000.0", "usdValue": "50000.0"}
            ]}]}
        }
        self.client.get_open_orders.return_value = {"retCode": 0, "result": {"list": []}}
        self.client.get_instruments_info.return_value = {
            "retCode": 0,
            "result": {"list": [
                {"symbol": "BTCUSDT"},
                {"symbol": "ETHUSDT"},
                {"symbol": "SOLUSDT"}
            ]}
        }
        check = self.probe.probe_read_endpoints()
        self.assertEqual(check.status, "PASS")
        self.assertEqual(check.details["wallet_balance"]["total_equity_usd"], 52345.67)
        self.assertEqual(check.details["open_orders"]["count"], 0)

    def test_probe_read_endpoints_auth_error(self):
        self.client.get_wallet_balance.side_effect = BybitAuthError("Invalid key")
        self.client.get_open_orders.return_value = {"retCode": 0, "result": {"list": []}}
        self.client.get_instruments_info.return_value = {"retCode": 0, "result": {"list": []}}
        check = self.probe.probe_read_endpoints()
        self.assertEqual(check.status, "FAIL")
        self.assertIn("authentication failed", check.message)

    def test_probe_order_preparation(self):
        real_client = BybitClient()
        probe = BybitPreflightProbe(client=real_client)
        check = probe.probe_order_preparation()
        self.assertEqual(check.status, "PASS")
        for sym in ("BTCUSDT", "ETHUSDT", "SOLUSDT"):
            self.assertTrue(check.details[sym]["passed"])

    @patch("lab.trading.live.passing", return_value=[])
    def test_probe_dry_run_rebalance_empty(self, mock_passing):
        probe = BybitPreflightProbe(client=self.client)
        check = probe.probe_dry_run_rebalance()
        self.assertEqual(check.status, "WARN")
        self.assertIn("No passing crypto sleeves registered", check.message)

    def test_probe_dry_run_rebalance(self):
        real_client = BybitClient()
        probe = BybitPreflightProbe(client=real_client)
        check = probe.probe_dry_run_rebalance(equity=50000.0)
        self.assertEqual(check.status, "PASS")
        self.assertIn("Dry-run 00:10 UTC rebalance successful", check.message)
        self.assertEqual(check.details["equity"], 50000.0)
        self.assertEqual(len(check.details["sleeves"]), 2)

    def test_probe_fill_recording_telemetry(self):
        self.client.observe_demo_fill.return_value = True
        check = self.probe.probe_fill_recording_telemetry()
        self.assertEqual(check.status, "PASS")

    def test_run_all_overall_pass_and_fail(self):
        # All pass
        self.probe.probe_signature_and_time_sync = MagicMock(return_value=DiagnosticCheck("sig", "PASS", "ok"))
        self.probe.probe_read_endpoints = MagicMock(return_value=DiagnosticCheck("read", "PASS", "ok"))
        self.probe.probe_order_preparation = MagicMock(return_value=DiagnosticCheck("orders", "PASS", "ok"))
        self.probe.probe_dry_run_rebalance = MagicMock(return_value=DiagnosticCheck("rebal", "PASS", "ok"))
        self.probe.probe_fill_recording_telemetry = MagicMock(return_value=DiagnosticCheck("fills", "PASS", "ok"))

        report = self.probe.run_all()
        self.assertEqual(report["overall_status"], "PASS")
        self.assertTrue(report["all_passed"])
        self.assertEqual(report["summary"]["passed"], 5)

        # One fails
        self.probe.probe_read_endpoints = MagicMock(return_value=DiagnosticCheck("read", "FAIL", "auth error"))
        report2 = self.probe.run_all()
        self.assertEqual(report2["overall_status"], "FAIL")
        self.assertFalse(report2["all_passed"])
        self.assertEqual(report2["summary"]["failed"], 1)

    def test_format_cli_output(self):
        report = {
            "overall_status": "PASS",
            "venue": "bybit",
            "env": "demo",
            "configured": True,
            "timestamp": "2026-10-27T00:00:00Z",
            "checks": [
                {"name": "test_check", "status": "PASS", "latency_ms": 12.3, "message": "all good"}
            ],
            "summary": {"passed": 1, "failed": 0, "warned": 0, "skipped": 0, "total": 1}
        }
        out = format_cli_output(report)
        self.assertIn("Bybit Demo Pre-Flight Diagnostic Probe - Status: PASS", out)
        self.assertIn("test_check", out)
        self.assertIn("1/1 PASSED", out)

    @patch("sys.stdout", new_callable=io.StringIO)
    @patch("lab.venues.bybit_preflight.BybitPreflightProbe.run_all")
    def test_main_cli(self, mock_run_all, mock_stdout):
        mock_run_all.return_value = {
            "overall_status": "PASS",
            "venue": "bybit",
            "env": "demo",
            "configured": True,
            "timestamp": "2026-10-27T00:00:00Z",
            "checks": [],
            "summary": {"passed": 5, "failed": 0, "warned": 0, "skipped": 0, "total": 5}
        }
        with patch("sys.argv", ["bybit_preflight", "--dry-run-only"]):
            self.assertEqual(main(), 0)

        mock_stdout.truncate(0)
        mock_stdout.seek(0)
        with patch("sys.argv", ["bybit_preflight", "--dry-run-only", "--json"]):
            self.assertEqual(main(), 0)
            parsed = json.loads(mock_stdout.getvalue())
            self.assertEqual(parsed["overall_status"], "PASS")

        mock_run_all.return_value["overall_status"] = "FAIL"
        with patch("sys.argv", ["bybit_preflight", "--dry-run-only"]):
            self.assertEqual(main(), 1)

    def test_preflight_skip_network_and_endpoint_error_branches(self):
        # 1. skip_network branches
        self.assertEqual(self.probe.probe_signature_and_time_sync(skip_network=True).status, "PASS")
        self.assertEqual(self.probe.probe_read_endpoints(skip_network=True).status, "SKIP")
        # 2. signature mismatch
        with patch("lab.venues.bybit_preflight.generate_signature", return_value="bad-sig"):
            self.assertEqual(self.probe.probe_signature_and_time_sync(skip_network=True).status, "FAIL")
        # 3. generic exceptions and auth errors on read endpoints
        self.client.get_wallet_balance.side_effect = RuntimeError("wallet down")
        self.client.get_open_orders.side_effect = BybitAuthError("orders auth")
        self.client.get_instruments_info.side_effect = RuntimeError("inst down")
        res = self.probe.probe_read_endpoints()
        self.assertEqual(res.status, "FAIL")
        self.assertEqual(res.details["wallet_balance"]["status"], "ERROR")
        self.assertEqual(res.details["open_orders"]["status"], "AUTH_ERROR")
        self.assertEqual(res.details["instruments_info"]["status"], "ERROR")
        # 4. generic exception on open_orders + missing symbols on instruments_info -> WARN when 1 error
        self.client.get_wallet_balance.side_effect = None
        self.client.get_wallet_balance.return_value = {"retCode": 0, "result": {"list": []}}
        self.client.get_open_orders.side_effect = None
        self.client.get_open_orders.return_value = {"retCode": 0, "result": {"list": []}}
        self.client.get_instruments_info.side_effect = None
        self.client.get_instruments_info.return_value = {"retCode": 0, "result": {"list": [{"symbol": "BTCUSDT"}]}}
        warn_res = self.probe.probe_read_endpoints()
        self.assertEqual(warn_res.status, "WARN")
        self.assertIn("ETHUSDT", warn_res.details["instruments_info"]["missing_symbols"])
        self.client.get_open_orders.side_effect = RuntimeError("orders timeout")
        err_res = self.probe.probe_read_endpoints()
        self.assertEqual(err_res.details["open_orders"]["status"], "ERROR")
        # 5. order_preparation failure branch
        self.client.prepare_order.return_value = {"valid": False, "errors": ["bad"], "checks": [], "payload": {}}
        prep_fail = self.probe.probe_order_preparation()
        self.assertEqual(prep_fail.status, "FAIL")
        # 6. BybitClient timeNano / timeSecond fallbacks and prepare_order step/tick 0 branches
        real = BybitClient()
        with patch.object(real, "_request", return_value={"retCode": 0, "result": {"timeNano": "1729000000000000000"}}):
            self.assertEqual(real.get_server_time()["server_time_ms"], 1729000000000)
        with patch.object(real, "_request", return_value={"retCode": 0, "result": {"timeSecond": "1729000000"}}):
            self.assertEqual(real.get_server_time()["server_time_ms"], 1729000000000)
        zero_filter = {"lotSizeFilter": {"basePrecision": 3, "minOrderQty": 0.001, "qtyStep": 0.0},
                       "priceFilter": {"tickSize": 0.0}}
        lmt = real.prepare_order("BTCUSDT", "Buy", "Limit", 0.1234, price=65000.5, instrument_info=zero_filter)
        self.assertTrue(lmt["valid"])
        bad_type = real.prepare_order("BTCUSDT", "Buy", "Stop", 0.1)
        self.assertFalse(bad_type["valid"])


if __name__ == "__main__":
    unittest.main()
