"""Bybit V5 REST API client and execution telemetry layer.

Provides standalone Bybit V5 REST API connectivity, robust rate-limiting and retry logic,
HMAC-SHA256 authentication, instrument specifications parsing, order preparation,
and demo fill recording into ``fill_quality.sqlite``.

Venue conventions:
* Environment: 'demo' (api-demo.bybit.com) or 'live' (api.bybit.com, read-only).
* Category: 'spot' (demo crypto sleeves: crypto-trend, crypto-trend-basket).
* Symbols: BTCUSDT, ETHUSDT, SOLUSDT (Bybit V5 symbol format, without slashes).
"""
from __future__ import annotations

import decimal
import hashlib
import hmac
import json
import logging
import os
import socket
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable, Dict, List, Optional, Tuple, Union

log = logging.getLogger(__name__)

DEMO_REST_URL = 'https://api-demo.bybit.com'
LIVE_REST_URL = 'https://api.bybit.com'
DEFAULT_RECV_WINDOW_MS = 5000
DEFAULT_TIMEOUT_S = 10.0
DEFAULT_MAX_RETRIES = 3
DEFAULT_BACKOFF_BASE_S = 0.5
DEFAULT_BACKOFF_FACTOR = 2.0

# Bybit V5 Error Codes
ERR_RATE_LIMIT = 10006
ERR_API_KEY_INVALID = 10003
ERR_SIGNATURE_INVALID = 10004
ERR_PERMISSION_DENIED = 10005
ERR_PARAM_ERROR = 10001
ERR_REQUEST_EXPIRED = 33004


class BybitError(Exception):
    """Base exception for Bybit API interactions."""

    def __init__(self, message: str, ret_code: Optional[int] = None, ret_msg: Optional[str] = None,
                 http_status: Optional[int] = None, response_body: Optional[str] = None):
        super().__init__(message)
        self.ret_code = ret_code
        self.ret_msg = ret_msg
        self.http_status = http_status
        self.response_body = response_body


class BybitAuthError(BybitError):
    """Authentication or signature validation error."""
    pass


class BybitRateLimitError(BybitError):
    """HTTP 429 or Bybit error 10006 (Too many visits / rate limit exceeded)."""
    pass


class BybitNetworkError(BybitError):
    """Network connection, timeout, or DNS resolution error."""
    pass


class BybitRequestError(BybitError):
    """Malformed request or invalid parameter error."""
    pass


def generate_signature(api_secret: str, api_key: str, timestamp_ms: Union[int, str],
                       recv_window_ms: Union[int, str] = DEFAULT_RECV_WINDOW_MS,
                       payload: str = '') -> str:
    """Generate Bybit V5 HMAC-SHA256 hex signature.

    Formula:
        GET:  timestamp + api_key + recv_window + query_string
        POST: timestamp + api_key + recv_window + json_body
    """
    sign_str = f'{timestamp_ms}{api_key}{recv_window_ms}{payload}'
    return hmac.new(api_secret.encode('utf-8'), sign_str.encode('utf-8'), hashlib.sha256).hexdigest()


def normalize_symbol(symbol: str) -> str:
    """Normalize symbol to Bybit format (e.g. 'BTC/USDT' or 'BTC/USD' or 'ETH/USDT:USDT' -> 'BTCUSDT')."""
    s = symbol.split(':')[0].upper().replace('/', '')
    if s.endswith('USD') and not s.endswith('USDT') and not s.endswith('USDC'):
        s = s[:-3] + 'USDT'
    return s


class BybitClient:
    """Bybit V5 REST API client with automatic rate limit backoff and error recovery."""

    def __init__(self, api_key: Optional[str] = None, api_secret: Optional[str] = None,
                 demo: bool = True, base_url: Optional[str] = None,
                 recv_window_ms: int = DEFAULT_RECV_WINDOW_MS,
                 timeout_s: float = DEFAULT_TIMEOUT_S,
                 max_retries: int = DEFAULT_MAX_RETRIES,
                 backoff_base_s: float = DEFAULT_BACKOFF_BASE_S,
                 backoff_factor: float = DEFAULT_BACKOFF_FACTOR,
                 sleep_fn: Callable[[float], None] = time.sleep):
        self.api_key: str = (api_key or os.environ.get('BYBIT_DEMO_KEY') or '')
        self.api_secret: str = (api_secret or os.environ.get('BYBIT_DEMO_SECRET') or '')
        self.demo = demo
        self.base_url = base_url or (DEMO_REST_URL if demo else LIVE_REST_URL)
        self.recv_window_ms = recv_window_ms
        self.timeout_s = timeout_s
        self.max_retries = max_retries
        self.backoff_base_s = backoff_base_s
        self.backoff_factor = backoff_factor
        self.sleep_fn = sleep_fn

    @property
    def configured(self) -> bool:
        """True if credentials are set."""
        return bool(self.api_key and self.api_secret)

    def _build_headers(self, timestamp_ms: int, payload: str = '') -> Dict[str, str]:
        """Build Bybit V5 authentication headers."""
        headers = {
            'Content-Type': 'application/json',
            'X-BAPI-SIGN-TYPE': '2',
        }
        if self.configured:
            sig = generate_signature(self.api_secret, self.api_key, timestamp_ms, self.recv_window_ms, payload)
            headers.update({
                'X-BAPI-API-KEY': self.api_key,
                'X-BAPI-TIMESTAMP': str(timestamp_ms),
                'X-BAPI-SIGN': sig,
                'X-BAPI-RECV-WINDOW': str(self.recv_window_ms),
            })
        return headers

    def _request(self, method: str, endpoint: str, params: Optional[Dict[str, Any]] = None,
                 body: Optional[Dict[str, Any]] = None, auth: bool = False) -> Dict[str, Any]:
        """Execute HTTP request with exponential backoff for rate limits (429/10006) and network errors."""
        url = self.base_url + endpoint
        query_str = ''
        if params:
            # Sort query parameters deterministically
            query_str = urllib.parse.urlencode(sorted([(k, str(v)) for k, v in params.items()]))
            url = f'{url}?{query_str}'

        body_str = json.dumps(body, separators=(',', ':')) if body is not None else ''

        for attempt in range(1, self.max_retries + 1):
            now_ms = int(time.time() * 1000)
            sign_payload = query_str if method == 'GET' else body_str
            headers = self._build_headers(now_ms, sign_payload) if auth else {'Content-Type': 'application/json'}

            req = urllib.request.Request(
                url=url,
                data=body_str.encode('utf-8') if body is not None and method != 'GET' else None,
                headers=headers,
                method=method
            )

            try:
                with urllib.request.urlopen(req, timeout=self.timeout_s) as resp:
                    resp_data = resp.read().decode('utf-8')
                    try:
                        parsed = json.loads(resp_data)
                    except json.JSONDecodeError as err:
                        raise BybitError(f'Failed to parse Bybit JSON response: {err}', response_body=resp_data) from err

                    ret_code = parsed.get('retCode', 0)
                    ret_msg = parsed.get('retMsg', '')

                    if ret_code == ERR_RATE_LIMIT:
                        if attempt < self.max_retries:
                            backoff = self.backoff_base_s * (self.backoff_factor ** (attempt - 1))
                            log.warning('Bybit rate limit (10006) on %s %s, retrying in %.2fs (attempt %d/%d)',
                                        method, endpoint, backoff, attempt, self.max_retries)
                            self.sleep_fn(backoff)
                            continue
                        raise BybitRateLimitError(f'Bybit rate limit exceeded (retCode 10006): {ret_msg}',
                                                  ret_code=ret_code, ret_msg=ret_msg, response_body=resp_data)

                    if ret_code in (ERR_API_KEY_INVALID, ERR_SIGNATURE_INVALID, ERR_PERMISSION_DENIED, ERR_REQUEST_EXPIRED):
                        raise BybitAuthError(f'Bybit auth failure ({ret_code}): {ret_msg}',
                                             ret_code=ret_code, ret_msg=ret_msg, response_body=resp_data)

                    if ret_code != 0:
                        raise BybitRequestError(f'Bybit request failed ({ret_code}): {ret_msg}',
                                                ret_code=ret_code, ret_msg=ret_msg, response_body=resp_data)

                    return parsed

            except urllib.error.HTTPError as http_err:
                status = http_err.code
                resp_body = ''
                try:
                    resp_body = http_err.read().decode('utf-8', errors='replace')
                except Exception:
                    pass

                # Check for HTTP 429
                if status == 429:
                    if attempt < self.max_retries:
                        backoff = self.backoff_base_s * (self.backoff_factor ** (attempt - 1))
                        log.warning('HTTP 429 rate limit on %s %s, retrying in %.2fs (attempt %d/%d)',
                                    method, endpoint, backoff, attempt, self.max_retries)
                        self.sleep_fn(backoff)
                        continue
                    raise BybitRateLimitError(f'HTTP 429 Too Many Requests from Bybit: {resp_body}',
                                              http_status=status, response_body=resp_body) from http_err

                # Check for 401/403
                if status in (401, 403):
                    raise BybitAuthError(f'HTTP {status} Authentication error from Bybit: {resp_body}',
                                         http_status=status, response_body=resp_body) from http_err

                # Check for transient 5xx errors
                if status >= 500:
                    if attempt < self.max_retries:
                        backoff = self.backoff_base_s * (self.backoff_factor ** (attempt - 1))
                        log.warning('HTTP %d server error on %s %s, retrying in %.2fs (attempt %d/%d)',
                                    status, method, endpoint, backoff, attempt, self.max_retries)
                        self.sleep_fn(backoff)
                        continue
                    raise BybitNetworkError(f'HTTP {status} server error from Bybit: {resp_body}',
                                            http_status=status, response_body=resp_body) from http_err

                raise BybitError(f'HTTP {status} error from Bybit: {resp_body}',
                                 http_status=status, response_body=resp_body) from http_err

            except (socket.timeout, TimeoutError, urllib.error.URLError) as net_err:
                if attempt < self.max_retries:
                    backoff = self.backoff_base_s * (self.backoff_factor ** (attempt - 1))
                    log.warning('Network error (%s) on %s %s, retrying in %.2fs (attempt %d/%d)',
                                type(net_err).__name__, method, endpoint, backoff, attempt, self.max_retries)
                    self.sleep_fn(backoff)
                    continue
                raise BybitNetworkError(f'Network failure reaching Bybit ({type(net_err).__name__}): {net_err}') from net_err

        raise BybitError(f'Failed to execute {method} {endpoint} after {self.max_retries} attempts')

    # ------------------------------------------------------------------ public / read endpoints

    def get_server_time(self) -> Dict[str, Any]:
        """Fetch Bybit server time from /v5/market/time.

        Returns:
            dict containing 'server_time_ms' (int) and raw result.
        """
        resp = self._request('GET', '/v5/market/time', auth=False)
        result = resp.get('result', {})
        # Bybit returns timeSecond, timeNano, and top-level time
        server_ms = int(resp.get('time') or 0)
        if not server_ms and 'timeNano' in result:
            server_ms = int(int(result['timeNano']) / 1_000_000)
        elif not server_ms and 'timeSecond' in result:
            server_ms = int(int(result['timeSecond']) * 1000)

        return {
            'server_time_ms': server_ms,
            'retCode': resp.get('retCode', 0),
            'retMsg': resp.get('retMsg', 'OK'),
            'raw': result,
        }

    def check_time_sync(self, tolerance_ms: int = 5000) -> Dict[str, Any]:
        """Compare Bybit server time against local system clock.

        Returns:
            dict with server_time_ms, local_time_ms, offset_ms, synced (bool).
        """
        local_before = int(time.time() * 1000)
        time_info = self.get_server_time()
        local_after = int(time.time() * 1000)
        local_mid = (local_before + local_after) // 2
        server_ms = time_info['server_time_ms']

        offset_ms = server_ms - local_mid
        is_synced = abs(offset_ms) <= tolerance_ms

        return {
            'server_time_ms': server_ms,
            'local_time_ms': local_mid,
            'offset_ms': offset_ms,
            'synced': is_synced,
            'tolerance_ms': tolerance_ms,
            'round_trip_ms': local_after - local_before,
        }

    def get_wallet_balance(self, account_type: str = 'UNIFIED',
                           coins: Optional[List[str]] = None) -> Dict[str, Any]:
        """Fetch demo wallet balance from /v5/account/wallet-balance."""
        params: Dict[str, Any] = {'accountType': account_type}
        if coins:
            params['coin'] = ','.join(coins)
        return self._request('GET', '/v5/account/wallet-balance', params=params, auth=True)

    def get_open_orders(self, category: str = 'spot', symbol: Optional[str] = None,
                        limit: int = 50) -> Dict[str, Any]:
        """Fetch active open orders from /v5/order/realtime."""
        params: Dict[str, Any] = {'category': category, 'limit': limit}
        if symbol:
            params['symbol'] = normalize_symbol(symbol)
        return self._request('GET', '/v5/order/realtime', params=params, auth=True)

    def get_instruments_info(self, category: str = 'spot', symbol: Optional[str] = None,
                             limit: int = 500) -> Dict[str, Any]:
        """Fetch instrument specifications from /v5/market/instruments-info."""
        params: Dict[str, Any] = {'category': category, 'limit': limit}
        if symbol:
            params['symbol'] = normalize_symbol(symbol)
        return self._request('GET', '/v5/market/instruments-info', params=params, auth=False)

    # ------------------------------------------------------------------ order preparation & validation

    def prepare_order(self, symbol: str, side: str, order_type: str, qty: float,
                      price: Optional[float] = None, category: str = 'spot',
                      client_order_id: Optional[str] = None,
                      instrument_info: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """Validate and prepare a Bybit V5 spot order according to venue specifications.

        Validates:
        * Side: 'Buy' or 'Sell'
        * OrderType: 'Market' or 'Limit'
        * Lot size filters: minOrderQty, maxOrderQty, qtyStep / basePrecision
        * Price filters: tickSize (for Limit orders)
        * Client order ID format (must not exceed 36 chars, alphanumeric/dashes)

        Returns:
            dict containing 'valid' (bool), 'payload' (dict), 'checks' (list), 'errors' (list).
        """
        errors = []
        checks = []

        norm_sym = normalize_symbol(symbol)
        side_fmt = side.capitalize()
        if side_fmt not in ('Buy', 'Sell'):
            errors.append(f"Invalid side '{side}'; must be 'Buy' or 'Sell'")
        else:
            checks.append(f"Side format valid: {side_fmt}")

        type_fmt = order_type.capitalize()
        if type_fmt not in ('Market', 'Limit'):
            errors.append(f"Invalid order_type '{order_type}'; must be 'Market' or 'Limit'")
        else:
            checks.append(f"Order type valid: {type_fmt}")

        # Format client order ID
        cid = client_order_id or f"lab-{int(time.time())}-{norm_sym[:6]}"
        if len(cid) > 36:
            errors.append(f"Client order ID '{cid}' exceeds Bybit 36-char limit ({len(cid)} chars)")
        else:
            checks.append(f"Client order ID length valid: {cid}")

        quantized_qty = qty
        quantized_price = price

        if instrument_info:
            lot_filter = instrument_info.get('lotSizeFilter', {})
            price_filter = instrument_info.get('priceFilter', {})

            min_qty = float(lot_filter.get('minOrderQty', 0.0) or 0.0)
            max_qty = float(lot_filter.get('maxOrderQty', float('inf')) or float('inf'))
            qty_step = float(lot_filter.get('qtyStep', 0.0) or 0.0)
            base_precision = int(lot_filter.get('basePrecision', 4) or 4)

            # Precision & Step alignment
            if qty_step > 0:
                steps = round(qty / qty_step)
                quantized_qty = round(steps * qty_step, base_precision)
            else:
                quantized_qty = round(qty, base_precision)

            if quantized_qty < min_qty:
                errors.append(f"Quantity {quantized_qty} is below minOrderQty {min_qty} for {norm_sym}")
            elif quantized_qty > max_qty:
                errors.append(f"Quantity {quantized_qty} exceeds maxOrderQty {max_qty} for {norm_sym}")
            else:
                checks.append(f"Quantity {quantized_qty} within bounds [{min_qty}, {max_qty}] with step {qty_step}")

            # Check min order amount (notional)
            min_amt = float(lot_filter.get('minOrderAmt', 0.0) or 0.0)
            if min_amt > 0 and price:
                notional = quantized_qty * price
                if notional < min_amt:
                    errors.append(f"Estimated notional ${notional:.2f} is below minOrderAmt ${min_amt:.2f}")
                else:
                    checks.append(f"Notional ${notional:.2f} satisfies minOrderAmt ${min_amt:.2f}")

            # Price check for Limit orders
            if type_fmt == 'Limit':
                if price is None or price <= 0:
                    errors.append("Price must be specified and positive for Limit orders")
                else:
                    tick_size = float(price_filter.get('tickSize', 0.0) or 0.0)
                    if tick_size > 0:
                        ticks = round(price / tick_size)
                        # Determine precision from tick_size
                        exp = decimal.Decimal(str(tick_size)).as_tuple().exponent
                        dec_places = abs(exp) if isinstance(exp, int) else 0
                        quantized_price = round(ticks * tick_size, dec_places)
                        checks.append(f"Price quantized to tick size {tick_size}: {quantized_price}")
                    else:
                        quantized_price = price
        else:
            checks.append("No instrument filter provided; basic validation performed")

        payload = {
            'category': category,
            'symbol': norm_sym,
            'side': side_fmt,
            'orderType': type_fmt,
            'qty': str(quantized_qty),
            'orderLinkId': cid,
            'timeInForce': 'GTC',
        }
        if type_fmt == 'Limit' and quantized_price is not None:
            payload['price'] = str(quantized_price)

        return {
            'valid': len(errors) == 0,
            'payload': payload,
            'checks': checks,
            'errors': errors,
        }

    # ------------------------------------------------------------------ telemetry & fill recording

    def observe_demo_fill(self, symbol: str, side: str, price: float, qty: float,
                          fill_id: Optional[str] = None, fee: Optional[float] = None,
                          ts: Optional[str] = None, meta: Optional[Any] = None, **kw) -> bool:
        """Hand demo fill event to lab.marketdata.fills.observe_fill for quality tracking in fill_quality.sqlite."""
        try:
            from lab.marketdata import fills
            iso_ts = ts or time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())
            return fills.observe_fill(
                venue='bybit',
                env='demo',
                symbol=normalize_symbol(symbol),
                side=side.lower(),
                price=float(price),
                qty=float(qty),
                ts=iso_ts,
                fill_id=fill_id,
                fee=fee,
                meta=meta,
                **kw
            )
        except Exception as e:
            log.warning('Failed to observe demo fill for %s: %s', symbol, e)
            return False
