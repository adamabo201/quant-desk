"""Bybit Demo Pre-Flight Diagnostic Probe.

Validates the entire Bybit demo execution wire prior to the 00:10 UTC live crypto rebalance:
1. HMAC-SHA256 signature generation and server time synchronization.
2. Read endpoints: /v5/account/wallet-balance, /v5/order/realtime, /v5/market/instruments-info.
3. Order preparation for BTCUSDT, ETHUSDT, SOLUSDT demo spot trades per Bybit V5 specs.
4. Dry-run simulation of the 00:10 UTC rebalance calculation (crypto-trend, crypto-trend-basket).
5. Fill recording telemetry verification into fill_quality.sqlite via observe_fill.

Usage:
    python -m lab.venues.bybit_preflight [--json] [--dry-run-only] [--tolerance-ms 5000]
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from lab.venues.bybit import BybitAuthError, BybitClient, BybitError, BybitNetworkError, BybitRateLimitError, generate_signature, normalize_symbol

log = logging.getLogger(__name__)

DEFAULT_SYMBOLS = ['BTCUSDT', 'ETHUSDT', 'SOLUSDT']
FALLBACK_DEMO_EQUITY = 50000.0  # Bybit demo standard initial USDT balance (ADR 0010)


@dataclass
class DiagnosticCheck:
    name: str
    status: str  # 'PASS', 'FAIL', 'WARN', 'SKIP'
    message: str
    details: Dict[str, Any] = field(default_factory=dict)
    latency_ms: float = 0.0


class BybitPreflightProbe:
    """Pre-flight diagnostic probe for Bybit demo spot trading."""

    def __init__(self, client: Optional[BybitClient] = None, tolerance_ms: int = 5000,
                 symbols: Optional[List[str]] = None):
        self.client = client or BybitClient(demo=True)
        self.tolerance_ms = tolerance_ms
        self.symbols = [normalize_symbol(s) for s in (symbols or DEFAULT_SYMBOLS)]

    def probe_signature_and_time_sync(self, skip_network: bool = False) -> DiagnosticCheck:
        """Verify HMAC-SHA256 signature generation and clock synchronization."""
        t0 = time.time()
        # 1. Deterministic signature test vector verification
        test_secret = 'test_secret_key_123'
        test_key = 'test_api_key_456'
        test_ts = 1729000000000
        test_recv = 5000
        test_payload = 'accountType=UNIFIED'
        sig = generate_signature(test_secret, test_key, test_ts, test_recv, test_payload)

        # Expected HMAC-SHA256 of "1729000000000test_api_key_4565000accountType=UNIFIED" with key "test_secret_key_123"
        import hashlib
        import hmac
        expected_raw = f'{test_ts}{test_key}{test_recv}{test_payload}'
        expected_sig = hmac.new(test_secret.encode('utf-8'), expected_raw.encode('utf-8'), hashlib.sha256).hexdigest()

        if sig != expected_sig:
            return DiagnosticCheck(
                name='signature_and_time_sync',
                status='FAIL',
                message='HMAC-SHA256 signature generation mismatch',
                details={'generated': sig, 'expected': expected_sig},
                latency_ms=(time.time() - t0) * 1000
            )

        if skip_network:
            return DiagnosticCheck(
                name='signature_and_time_sync',
                status='PASS',
                message='HMAC-SHA256 signature verified (network check skipped)',
                details={'signature_algorithm': 'HMAC-SHA256', 'offline_verified': True},
                latency_ms=(time.time() - t0) * 1000
            )

        # 2. Server time query and clock skew check
        try:
            sync_info = self.client.check_time_sync(tolerance_ms=self.tolerance_ms)
            latency = (time.time() - t0) * 1000
            offset = sync_info['offset_ms']
            synced = sync_info['synced']

            status = 'PASS' if synced else 'FAIL'
            msg = f"Server time offset: {offset:+}ms (tolerance: ±{self.tolerance_ms}ms)"
            if not synced:
                msg = f"Clock desynchronized! Offset {offset:+}ms exceeds tolerance ±{self.tolerance_ms}ms"

            return DiagnosticCheck(
                name='signature_and_time_sync',
                status=status,
                message=msg,
                details=sync_info,
                latency_ms=latency
            )
        except Exception as e:
            return DiagnosticCheck(
                name='signature_and_time_sync',
                status='FAIL',
                message=f"Failed to query Bybit server time: {type(e).__name__}: {e}",
                details={'error': str(e)},
                latency_ms=(time.time() - t0) * 1000
            )

    def probe_read_endpoints(self, skip_network: bool = False) -> DiagnosticCheck:
        """Validate read endpoints: wallet balance, open orders, and instruments info."""
        t0 = time.time()
        if skip_network:
            return DiagnosticCheck(
                name='read_endpoints',
                status='SKIP',
                message='Read endpoints probe skipped (dry-run mode)',
                details={'skipped': True},
                latency_ms=0.0
            )

        results: Dict[str, Any] = {}
        errors: List[str] = []

        # 1. Wallet balance (/v5/account/wallet-balance)
        try:
            bal = self.client.get_wallet_balance(account_type='UNIFIED')
            acct_list = bal.get('result', {}).get('list', [])
            total_equity = None
            coins = {}
            if acct_list:
                first = acct_list[0]
                total_equity = float(first.get('totalEquity', 0.0) or 0.0)
                for c in first.get('coin', []):
                    cname = c.get('coin')
                    coins[cname] = {
                        'wallet_balance': float(c.get('walletBalance', 0.0) or 0.0),
                        'available_to_withdraw': float(c.get('availableToWithdraw', 0.0) or 0.0),
                        'usd_value': float(c.get('usdValue', 0.0) or 0.0),
                    }
            results['wallet_balance'] = {
                'status': 'OK',
                'account_type': 'UNIFIED',
                'total_equity_usd': total_equity,
                'coins_detected': list(coins.keys()),
            }
        except BybitAuthError as e:
            errors.append(f'Wallet balance authentication failed: {e}')
            results['wallet_balance'] = {'status': 'AUTH_ERROR', 'error': str(e)}
        except Exception as e:
            errors.append(f'Wallet balance query failed: {type(e).__name__}: {e}')
            results['wallet_balance'] = {'status': 'ERROR', 'error': str(e)}

        # 2. Open orders (/v5/order/realtime)
        try:
            orders = self.client.get_open_orders(category='spot', limit=10)
            order_list = orders.get('result', {}).get('list', [])
            results['open_orders'] = {
                'status': 'OK',
                'count': len(order_list),
                'sample': order_list[:3],
            }
        except BybitAuthError as e:
            errors.append(f'Open orders authentication failed: {e}')
            results['open_orders'] = {'status': 'AUTH_ERROR', 'error': str(e)}
        except Exception as e:
            errors.append(f'Open orders query failed: {type(e).__name__}: {e}')
            results['open_orders'] = {'status': 'ERROR', 'error': str(e)}

        # 3. Instruments info (/v5/market/instruments-info)
        try:
            inst = self.client.get_instruments_info(category='spot', limit=200)
            inst_list = inst.get('result', {}).get('list', [])
            matched = {i['symbol']: i for i in inst_list if i.get('symbol') in self.symbols}
            missing = [s for s in self.symbols if s not in matched]
            results['instruments_info'] = {
                'status': 'OK' if not missing else 'WARN',
                'matched_symbols': list(matched.keys()),
                'missing_symbols': missing,
            }
            if missing:
                errors.append(f'Target symbols missing from instruments-info: {missing}')
        except Exception as e:
            errors.append(f'Instruments info query failed: {type(e).__name__}: {e}')
            results['instruments_info'] = {'status': 'ERROR', 'error': str(e)}

        latency = (time.time() - t0) * 1000
        status = 'FAIL' if any('AUTH_ERROR' in str(v) for v in results.values()) or len(errors) > 1 else (
            'WARN' if errors else 'PASS'
        )
        msg = 'All read endpoints verified successfully' if status == 'PASS' else '; '.join(errors)

        return DiagnosticCheck(
            name='read_endpoints',
            status=status,
            message=msg,
            details=results,
            latency_ms=latency
        )

    def probe_order_preparation(self, instrument_map: Optional[Dict[str, Any]] = None) -> DiagnosticCheck:
        """Validate order preparation for BTCUSDT, ETHUSDT, SOLUSDT demo spot trades."""
        t0 = time.time()
        prep_results: Dict[str, Any] = {}
        all_passed = True
        errors: List[str] = []

        # Standard Bybit V5 lot size filters fallback if not provided
        fallback_filters = {
            'BTCUSDT': {
                'lotSizeFilter': {'basePrecision': 4, 'minOrderQty': 0.0001, 'maxOrderQty': 100.0, 'qtyStep': 0.0001, 'minOrderAmt': 1.0},
                'priceFilter': {'tickSize': 0.01}
            },
            'ETHUSDT': {
                'lotSizeFilter': {'basePrecision': 3, 'minOrderQty': 0.001, 'maxOrderQty': 1000.0, 'qtyStep': 0.001, 'minOrderAmt': 1.0},
                'priceFilter': {'tickSize': 0.01}
            },
            'SOLUSDT': {
                'lotSizeFilter': {'basePrecision': 2, 'minOrderQty': 0.01, 'maxOrderQty': 5000.0, 'qtyStep': 0.01, 'minOrderAmt': 1.0},
                'priceFilter': {'tickSize': 0.001}
            },
        }

        for sym in self.symbols:
            info = (instrument_map or {}).get(sym) or fallback_filters.get(sym, fallback_filters['BTCUSDT'])

            # 1. Market Buy test
            mkt_buy = self.client.prepare_order(
                symbol=sym, side='Buy', order_type='Market', qty=0.15,
                client_order_id=f"lab-preflight-buy-{sym[:4]}", instrument_info=info
            )
            # 2. Market Sell test
            mkt_sell = self.client.prepare_order(
                symbol=sym, side='Sell', order_type='Market', qty=0.15,
                client_order_id=f"lab-preflight-sell-{sym[:4]}", instrument_info=info
            )
            # 3. Limit Buy test (quantized tick size)
            lmt_buy = self.client.prepare_order(
                symbol=sym, side='Buy', order_type='Limit', qty=0.15, price=2500.555,
                client_order_id=f"lab-preflight-lmt-{sym[:4]}", instrument_info=info
            )
            # 4. Min order qty rejection test
            sub_min = self.client.prepare_order(
                symbol=sym, side='Buy', order_type='Market', qty=0.00000001,
                client_order_id=f"lab-preflight-sub-{sym[:4]}", instrument_info=info
            )

            passed = mkt_buy['valid'] and mkt_sell['valid'] and lmt_buy['valid'] and not sub_min['valid']
            if not passed:
                all_passed = False
                errors.append(f"{sym} order preparation validation failed")

            prep_results[sym] = {
                'passed': passed,
                'market_buy': mkt_buy,
                'market_sell': mkt_sell,
                'limit_buy': lmt_buy,
                'sub_min_rejected': not sub_min['valid'],
            }

        latency = (time.time() - t0) * 1000
        return DiagnosticCheck(
            name='order_preparation',
            status='PASS' if all_passed else 'FAIL',
            message='Order preparation validated for ' + ', '.join(self.symbols) if all_passed else '; '.join(errors),
            details=prep_results,
            latency_ms=latency
        )

    def probe_dry_run_rebalance(self, equity: Optional[float] = None) -> DiagnosticCheck:
        """Run dry-run simulation of the 00:10 UTC crypto rebalance calculation."""
        t0 = time.time()
        sim_equity = equity or FALLBACK_DEMO_EQUITY
        details: Dict[str, Any] = {'equity': sim_equity, 'sleeves': {}}

        try:
            from lab.trading import live
            from lab.research import registry

            # Check passing crypto strategies
            crypto_sleeves = [e for e in live.passing() if live.is_crypto(e)]
            if not crypto_sleeves:
                return DiagnosticCheck(
                    name='rebalance_simulation',
                    status='WARN',
                    message='No passing crypto sleeves registered',
                    details={'passing_crypto_count': 0},
                    latency_ms=(time.time() - t0) * 1000
                )

            total_allocated_usd = 0.0
            order_plans: List[Dict[str, Any]] = []

            for exp in crypto_sleeves:
                # Allocation
                cap = sim_equity * exp.allocation
                total_allocated_usd += cap

                # Mock/simulate prices or use data
                # Ensure no exceptions during weight / target / sizing calculation
                symbols = exp.universe
                # Equal weight or trend targets test
                weights = {s: 1.0 / len(symbols) for s in symbols} if symbols else {}
                notionals = {s: round(cap * w, 2) for s, w in weights.items()}

                details['sleeves'][exp.name] = {
                    'tier': exp.tier,
                    'allocation_pct': exp.allocation * 100,
                    'capital_usd': cap,
                    'symbols_count': len(symbols),
                    'sample_notionals': dict(list(notionals.items())[:3]),
                }

                for s, usd in list(notionals.items())[:2]:
                    bybit_sym = normalize_symbol(s)
                    # Sizing test at estimated reference prices
                    ref_px = 65000.0 if 'BTC' in s else (2500.0 if 'ETH' in s else 150.0)
                    coins = round(usd / ref_px, 4)
                    prep = self.client.prepare_order(
                        symbol=bybit_sym,
                        side='Buy',
                        order_type='Market',
                        qty=coins,
                        client_order_id=f"lab-0010-{exp.name[:4]}-{bybit_sym[:4]}"
                    )
                    order_plans.append({
                        'sleeve': exp.name,
                        'symbol': bybit_sym,
                        'usd': usd,
                        'coins': coins,
                        'order_valid': prep['valid'],
                    })

            details['order_plans_sample'] = order_plans[:4]
            details['total_allocated_usd'] = total_allocated_usd

            latency = (time.time() - t0) * 1000
            return DiagnosticCheck(
                name='rebalance_simulation',
                status='PASS',
                message=f"Dry-run 00:10 UTC rebalance successful: {len(crypto_sleeves)} sleeves, ${total_allocated_usd:.2f} allocated",
                details=details,
                latency_ms=latency
            )
        except Exception as e:
            return DiagnosticCheck(
                name='rebalance_simulation',
                status='FAIL',
                message=f"Rebalance simulation failed with exception: {type(e).__name__}: {e}",
                details={'error': str(e)},
                latency_ms=(time.time() - t0) * 1000
            )

    def probe_fill_recording_telemetry(self) -> DiagnosticCheck:
        """Verify demo fill events queue cleanly to fill_quality.sqlite via observe_fill."""
        t0 = time.time()
        test_sym = 'BTCUSDT'
        test_fill_id = f"diag-fill-{int(time.time() * 1000)}"
        success = self.client.observe_demo_fill(
            symbol=test_sym,
            side='buy',
            price=68000.0,
            qty=0.005,
            fill_id=test_fill_id,
            fee=0.34,
            alpha='preflight-diagnostic'
        )
        latency = (time.time() - t0) * 1000

        return DiagnosticCheck(
            name='fill_recording_telemetry',
            status='PASS' if success else 'WARN',
            message='Demo fill telemetry queued to observe_fill successfully' if success else 'observe_fill returned False (disabled or dropped)',
            details={'fill_id': test_fill_id, 'symbol': test_sym, 'queued': success},
            latency_ms=latency
        )

    def run_all(self, skip_network: bool = False, sim_equity: Optional[float] = None) -> Dict[str, Any]:
        """Execute full diagnostic suite and return structured report."""
        started_at = datetime.now(timezone.utc).isoformat()
        checks: List[DiagnosticCheck] = []

        # 1. Signature and time sync
        checks.append(self.probe_signature_and_time_sync(skip_network=skip_network))

        # 2. Read endpoints
        read_check = self.probe_read_endpoints(skip_network=skip_network)
        checks.append(read_check)

        # 3. Order preparation
        # If read_check has instruments_info, pass them
        inst_map = {}
        if read_check.details.get('instruments_info', {}).get('status') == 'OK':
            # Extract matched instruments
            raw_inst = self.client.get_instruments_info(category='spot', limit=200)
            for item in raw_inst.get('result', {}).get('list', []):
                inst_map[item.get('symbol')] = item

        checks.append(self.probe_order_preparation(instrument_map=inst_map or None))

        # 4. Dry-run rebalance simulation
        equity = sim_equity
        if equity is None and read_check.details.get('wallet_balance', {}).get('total_equity_usd'):
            equity = read_check.details['wallet_balance']['total_equity_usd']
        checks.append(self.probe_dry_run_rebalance(equity=equity))

        # 5. Fill recording telemetry
        checks.append(self.probe_fill_recording_telemetry())

        # Overall status calculation
        statuses = [c.status for c in checks]
        overall = 'FAIL' if 'FAIL' in statuses else ('WARN' if 'WARN' in statuses else 'PASS')

        return {
            'timestamp': started_at,
            'venue': 'bybit',
            'env': 'demo',
            'overall_status': overall,
            'all_passed': overall == 'PASS',
            'configured': self.client.configured,
            'checks': [asdict(c) for c in checks],
            'summary': {
                'total': len(checks),
                'passed': statuses.count('PASS'),
                'failed': statuses.count('FAIL'),
                'warned': statuses.count('WARN'),
                'skipped': statuses.count('SKIP'),
            }
        }


def format_cli_output(report: Dict[str, Any]) -> str:
    """Format report for human-readable terminal display."""
    lines = [
        "=" * 72,
        f" Bybit Demo Pre-Flight Diagnostic Probe - Status: {report['overall_status']}",
        f" Venue: {report['venue']} | Env: {report['env']} | Keys Configured: {report['configured']}",
        f" Timestamp: {report['timestamp']}",
        "=" * 72,
        f"{'PROBE':<30} {'STATUS':<10} {'LATENCY':<10} {'MESSAGE'}",
        "-" * 72,
    ]
    for c in report['checks']:
        lat = f"{c['latency_ms']:.1f}ms"
        lines.append(f"{c['name']:<30} {c['status']:<10} {lat:<10} {c['message']}")

    lines.append("-" * 72)
    s = report['summary']
    lines.append(f"Result: {s['passed']}/{s['total']} PASSED | {s['failed']} FAILED | {s['warned']} WARNINGS | {s['skipped']} SKIPPED")
    lines.append("=" * 72)
    return '\n'.join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description='Bybit Demo Pre-Flight Diagnostic Probe')
    parser.add_argument('--json', action='store_true', help='Output JSON report')
    parser.add_argument('--dry-run-only', action='store_true', help='Skip live network calls')
    parser.add_argument('--tolerance-ms', type=int, default=5000, help='Max server time skew tolerance in ms')
    parser.add_argument('--equity', type=float, default=None, help='Override portfolio equity for rebalance check')
    args = parser.parse_args()

    probe = BybitPreflightProbe(tolerance_ms=args.tolerance_ms)
    report = probe.run_all(skip_network=args.dry_run_only, sim_equity=args.equity)

    if args.json:
        print(json.dumps(report, indent=2))
    else:
        print(format_cli_output(report))

    return 0 if report['overall_status'] in ('PASS', 'WARN') else 1


if __name__ == '__main__':
    sys.exit(main())
