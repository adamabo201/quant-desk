"""Order states of the ccxt venues (#530), offline.

* A done order that filled only part of its amount is not a fill: it is ``canceled`` (``expired``) with the true
  ``filled_qty`` and ``avg_price``, as the Alpaca and Kalshi adapters report it. Bybit spot's PartiallyFilledCanceled
  is parsed by the pinned ccxt (4.5.84) into ``closed``; on a quote-sized market buy ccxt also infers the amount from
  the fill, so the raw status decides there.
* Binance -1006 / -1001 (ccxt ``OperationFailed``) reconcile by client id after one submit, like Bybit's 5004.
* An error body followed by text ccxt appends is still read.

The Bybit order bodies go through ccxt's own ``parse_order`` and the error bodies through ccxt's own ``handle_errors``;
no request is built and no exchange is called.
"""
import json
import time
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import ccxt

from lab.trading import perps
from lab.venues import OrderRequest, OrderStateUnknown
from lab.venues.ccxt_venue import CcxtVenue, _order

CID = 'labOrderStates530'
SPOT = 'BTC/USDT'
# Bybit V5 spot order (GET /v5/order/history): 0.003 of 0.01 BTC filled at 60001.2, then the rest was cancelled
PARTIAL_CANCELLED = {
    'orderId': '1830000000000000001', 'orderLinkId': CID, 'symbol': 'BTCUSDT', 'side': 'Buy', 'orderType': 'Limit',
    'price': '60000', 'qty': '0.01', 'cumExecQty': '0.003', 'cumExecValue': '180.0036', 'avgPrice': '60001.2',
    'leavesQty': '0', 'orderStatus': 'PartiallyFilledCanceled', 'timeInForce': 'GTC', 'category': 'spot',
    'createdTime': '1759600000000', 'updatedTime': '1759600005000', 'cumExecFee': '0.000003'}
FILLED = {**PARTIAL_CANCELLED, 'orderStatus': 'Filled', 'cumExecQty': '0.01', 'cumExecValue': '600.012'}
CANCELLED_EMPTY = {**PARTIAL_CANCELLED, 'orderStatus': 'Cancelled', 'cumExecQty': '0', 'cumExecValue': '0', 'avgPrice': '0'}
WORKING_PARTIAL = {**PARTIAL_CANCELLED, 'orderStatus': 'PartiallyFilled', 'leavesQty': '0.007'}
# Bybit V5 spot market buys (IOC). With marketUnit quoteCoin, or none on a Buy, ``qty`` is USDT and the pinned ccxt
# infers the BTC amount as cumExecQty + leavesQty. This one spent 180.0036 of 600 USDT on 0.003 BTC; the rest was
# cancelled (PartiallyFilledCanceled, leavesQty 0), so ccxt's amount equals the filled 0.003 (RISK review of #560).
MARKET_BUY = {**PARTIAL_CANCELLED, 'orderType': 'Market', 'timeInForce': 'IOC', 'price': '0', 'qty': '600'}
QUOTE_PARTIAL = {**MARKET_BUY, 'marketUnit': 'quoteCoin'}
NO_UNIT_PARTIAL = dict(MARKET_BUY)  # marketUnit absent on a Buy: quote-sized
BASE_PARTIAL = {**MARKET_BUY, 'marketUnit': 'baseCoin', 'qty': '0.01'}  # control: ccxt keeps the 0.01 BTC amount
QUOTE_CANCELLED_PART = {**QUOTE_PARTIAL, 'orderStatus': 'Cancelled'}  # ccxt canceled with an inferred amount
FULL = {'orderStatus': 'Filled', 'cumExecQty': '0.01', 'cumExecValue': '600.012'}
QUOTE_FILLED, NO_UNIT_FILLED, BASE_FILLED = ({**raw, **FULL} for raw in (QUOTE_PARTIAL, NO_UNIT_PARTIAL, BASE_PARTIAL))
BYBIT_SPOT_MARKET = {'id': 'BTCUSDT', 'symbol': SPOT, 'base': 'BTC', 'quote': 'USDT', 'baseId': 'BTC', 'quoteId': 'USDT',
                     'type': 'spot', 'spot': True, 'swap': False, 'future': False, 'option': False, 'contract': False,
                     'linear': None, 'inverse': None, 'active': True, 'precision': {'amount': 0.000001, 'price': 0.01},
                     'limits': {}, 'info': {}}
BINANCE_UNKNOWN = {-1006: 'An unexpected response was received from the message bus. Execution status unknown.',
                   -1001: 'Internal error; unable to process your request. Please try again.'}
BINANCE_ORDER_URL = 'https://testnet.binance.vision/api/v3/order'


def ccxt_order(status, filled, amount=0.01, average=60001.2, **extra):
    """A ccxt unified order, as ccxt hands it to the adapter."""
    return {'id': 'o-530', 'clientOrderId': CID, 'symbol': SPOT, 'side': 'buy', 'type': 'limit', 'price': 60000.0,
            'status': status, 'amount': amount, 'filled': filled, 'average': average if filled else None, **extra}


def bybit_parsed(raw):
    """``raw`` through the pinned ccxt's Bybit order parser."""
    ex = ccxt.bybit()
    ex.set_markets([BYBIT_SPOT_MARKET])
    return ex.parse_order(dict(raw), ex.market(SPOT))


def handled(exchange, url, body, http=200):
    """The exception the pinned ccxt raises for this reply body (``handle_errors`` only: no request is built)."""
    try:
        exchange.handle_errors(http, 'reason', url, 'POST', {}, body, json.loads(body), {}, None)
    except ccxt.BaseError as error:
        return error
    raise AssertionError('expected a ccxt exception')


def binance_error(code, message, http=200):
    return handled(ccxt.binance(), BINANCE_ORDER_URL, json.dumps({'code': code, 'msg': message}), http)


def venue(name='bybit', error=None, response=None, open_orders=(), closed_orders=()):
    host = {'bybit': 'https://api-demo.bybit.com', 'binance': 'https://testnet.binance.vision'}[name]
    exchange = SimpleNamespace(
        urls={'api': host}, headers={}, markets={}, has={'fetchCanceledAndClosedOrders': True},
        amount_to_precision=Mock(side_effect=lambda symbol, qty: str(qty)),
        create_order=Mock(side_effect=error, return_value=response),
        fetch_open_orders=Mock(return_value=list(open_orders)),
        fetch_canceled_and_closed_orders=Mock(return_value=list(closed_orders)))
    v = CcxtVenue(name, kind='spot', exchange=exchange)
    v._loaded = True
    return v, exchange


def request():
    return OrderRequest(SPOT, 'buy', client_id=CID, qty=0.01)


class DoneOrderStatus(unittest.TestCase):
    """``_order`` on ccxt unified orders: the status follows ``filled`` against ``amount`` together with ccxt's status."""

    def check(self, o, status, filled, avg):
        order = _order(o)
        self.assertEqual((order.status, order.qty, order.filled_qty, order.avg_price), (status, 0.01, filled, avg))

    def test_partial_then_cancel_is_canceled_with_the_true_fill(self):
        self.check(ccxt_order('closed', 0.003), 'canceled', 0.003, 60001.2)    # Bybit spot PartiallyFilledCanceled
        self.check(ccxt_order('canceled', 0.003), 'canceled', 0.003, 60001.2)  # Bybit linear, OKX, Binance CANCELED

    def test_partial_then_expire_is_expired_with_the_true_fill(self):
        self.check(ccxt_order('expired', 0.003), 'expired', 0.003, 60001.2)    # Binance IOC EXPIRED

    def test_a_full_fill_is_filled(self):
        self.check(ccxt_order('closed', 0.01), 'filled', 0.01, 60001.2)
        o = _order(ccxt_order('closed', 0.1 + 0.2, amount=0.3))  # float noise either side of the amount
        self.assertEqual(o.status, 'filled')
        o = _order(ccxt_order('closed', 0.3, amount=0.1 + 0.2))
        self.assertEqual(o.status, 'filled')

    def test_cancelled_or_expired_is_never_promoted_to_filled(self):
        # ccxt may infer the amount from the fill (a quote-sized Bybit market buy), so filled == amount proves nothing
        self.check(ccxt_order('canceled', 0.01), 'canceled', 0.01, 60001.2)
        self.check(ccxt_order('expired', 0.01), 'expired', 0.01, 60001.2)

    def test_the_raw_partial_cancel_status_wins_over_the_amounts(self):
        for raw in ('PartiallyFilledCanceled', 'PARTIALLY_FILLED_CANCELLED'):
            with self.subTest(raw=raw):
                o = _order(ccxt_order('closed', 0.003, amount=0.003, info={'orderStatus': raw}))
                self.assertEqual((o.status, o.filled_qty, o.avg_price), ('canceled', 0.003, 60001.2))
        for raw in ('Filled', 'FILLED', None):  # a raw full fill, or none: the amount comparison decides
            with self.subTest(raw=raw):
                o = _order(ccxt_order('closed', 0.01, info={'orderStatus': raw}))
                self.assertEqual(o.status, 'filled')

    def test_a_fill_one_step_short_is_not_filled(self):
        o = _order(ccxt_order('closed', 0.009999, amount=0.01))
        self.assertEqual((o.status, o.filled_qty), ('canceled', 0.009999))

    def test_zero_fill_then_cancel_is_canceled_with_nothing_filled(self):
        self.check(ccxt_order('canceled', 0.0), 'canceled', 0.0, None)
        self.check(ccxt_order('closed', 0.0), 'canceled', 0.0, None)
        self.check(ccxt_order('expired', 0.0), 'expired', 0.0, None)

    def test_a_refusal_is_rejected_only_when_nothing_filled(self):
        self.check(ccxt_order('rejected', 0.0), 'rejected', 0.0, None)
        self.check(ccxt_order('rejected', 0.003), 'canceled', 0.003, 60001.2)

    def test_working_orders_are_unchanged(self):
        self.check(ccxt_order('open', 0.0), 'open', 0.0, None)
        self.check(ccxt_order('open', 0.003), 'partially_filled', 0.003, 60001.2)
        self.check(ccxt_order(None, 0.0), 'open', 0.0, None)  # a bare create_order reply (id only)

    def test_without_an_amount_ccxts_closed_is_trusted(self):
        o = _order(ccxt_order('closed', 0.003, amount=None))
        self.assertEqual((o.status, o.qty, o.filled_qty), ('filled', None, 0.003))
        self.assertEqual(_order(ccxt_order('closed', 0.0, amount=None)).status, 'canceled')


class BybitPartialCancelThroughCcxt(unittest.TestCase):
    """Bybit V5 bodies through the pinned ccxt parser, then the adapter: lookup and recovery after a lost reply."""

    def test_ccxt_calls_a_partly_filled_cancelled_bybit_order_closed(self):
        o = bybit_parsed(PARTIAL_CANCELLED)
        self.assertEqual((o['status'], o['amount'], o['filled'], o['remaining']), ('closed', 0.01, 0.003, 0.0))

    def test_lookup_reports_partial_then_cancel_as_canceled(self):
        v, ex = venue(closed_orders=[bybit_parsed(PARTIAL_CANCELLED)])
        o = v.order_by_client_id(CID, SPOT)
        self.assertEqual((o.id, o.status, o.qty, o.filled_qty, o.avg_price, o.recovered),
                         ('1830000000000000001', 'canceled', 0.01, 0.003, 60001.2, True))

    def test_lookup_full_fill_working_partial_and_empty_cancel(self):
        for raw, expect in ((FILLED, ('filled', 0.01, 60001.2)), (CANCELLED_EMPTY, ('canceled', 0.0, None))):
            with self.subTest(status=raw['orderStatus']):
                v, ex = venue(closed_orders=[bybit_parsed(raw)])
                o = v.order_by_client_id(CID, SPOT)
                self.assertEqual((o.status, o.filled_qty, o.avg_price), expect)
        v, ex = venue(open_orders=[bybit_parsed(WORKING_PARTIAL)])
        self.assertEqual([(o.status, o.filled_qty) for o in v.open_orders(SPOT)], [('partially_filled', 0.003)])

    def test_partial_then_cancel_found_after_a_timeout_is_not_a_fill(self):
        for error in (ccxt.RequestTimeout('bybit POST https://api-demo.bybit.com/v5/order/create read timeout'),
                      handled(ccxt.bybit(), 'https://api-demo.bybit.com/v5/order/create',
                              json.dumps({'retCode': 5004, 'retMsg': 'Server Timeout'}))):
            with self.subTest(error=type(error).__name__):
                v, ex = venue(error=error, closed_orders=[bybit_parsed(PARTIAL_CANCELLED)])
                o = v.place(request())
                self.assertEqual((o.status, o.qty, o.filled_qty, o.avg_price, o.recovered), ('canceled', 0.01, 0.003, 60001.2, True))
                ex.create_order.assert_called_once()

    def test_a_reply_that_is_already_partly_filled_and_cancelled_is_not_a_fill(self):
        v, ex = venue(response=bybit_parsed(PARTIAL_CANCELLED))
        o = v.place(request())
        self.assertEqual((o.status, o.filled_qty, o.recovered), ('canceled', 0.003, False))


class QuoteSizedMarketBuy(unittest.TestCase):
    """A Bybit spot market buy sized in USDT: ccxt infers its BTC amount from the fill, so only Bybit's raw status says
    a partial was cancelled. It must stay ``canceled`` directly, by lookup and after a timeout; real full fills stay
    ``filled``."""
    PARTIALS = {'quoteCoin': QUOTE_PARTIAL, 'no marketUnit': NO_UNIT_PARTIAL, 'baseCoin (control)': BASE_PARTIAL,
                'raw Cancelled': QUOTE_CANCELLED_PART}
    FILLS = {'quoteCoin': QUOTE_FILLED, 'no marketUnit': NO_UNIT_FILLED, 'baseCoin': BASE_FILLED}

    def test_ccxt_infers_the_amount_from_the_fill(self):
        for unit in ('quoteCoin', 'no marketUnit'):
            with self.subTest(unit=unit):
                o = bybit_parsed(self.PARTIALS[unit])
                self.assertEqual((o['status'], o['amount'], o['filled'], o['remaining'], o['cost']),
                                 ('closed', 0.003, 0.003, 0.0, 180.0036))

    def test_direct_parse_of_a_partial_then_cancel_is_canceled(self):
        for unit, raw in self.PARTIALS.items():
            with self.subTest(unit=unit):
                o = _order(bybit_parsed(raw))
                self.assertEqual((o.status, o.filled_qty, o.avg_price), ('canceled', 0.003, 60001.2))

    def test_lookup_of_a_partial_then_cancel_is_canceled(self):
        for unit, raw in self.PARTIALS.items():
            with self.subTest(unit=unit):
                v, ex = venue(closed_orders=[bybit_parsed(raw)])
                o = v.order_by_client_id(CID, SPOT)
                self.assertEqual((o.status, o.filled_qty, o.avg_price, o.recovered), ('canceled', 0.003, 60001.2, True))

    def recover(self, raw, error):
        v, ex = venue(error=error, closed_orders=[bybit_parsed(raw)])
        o = v.place(request())
        ex.create_order.assert_called_once()
        ex.fetch_canceled_and_closed_orders.assert_called_once_with(SPOT, None, 50)
        return o

    def errors(self):
        return (ccxt.RequestTimeout('bybit POST https://api-demo.bybit.com/v5/order/create read timeout'),
                handled(ccxt.bybit(), 'https://api-demo.bybit.com/v5/order/create',
                        json.dumps({'retCode': 5004, 'retMsg': 'Server Timeout'})))

    def test_timeout_recovery_of_a_partial_then_cancel_is_canceled(self):
        for unit, raw in self.PARTIALS.items():
            for error in self.errors():
                with self.subTest(unit=unit, error=type(error).__name__):
                    o = self.recover(raw, error)
                    self.assertEqual((o.status, o.filled_qty, o.avg_price, o.recovered), ('canceled', 0.003, 60001.2, True))

    def test_genuine_full_fills_stay_filled(self):
        for unit, raw in self.FILLS.items():
            with self.subTest(unit=unit, path='parse'):
                o = _order(bybit_parsed(raw))
                self.assertEqual((o.status, o.qty, o.filled_qty, o.avg_price), ('filled', 0.01, 0.01, 60001.2))
            with self.subTest(unit=unit, path='lookup'):
                v, ex = venue(closed_orders=[bybit_parsed(raw)])
                self.assertEqual(v.order_by_client_id(CID, SPOT).status, 'filled')
            for error in self.errors():
                with self.subTest(unit=unit, path='recovery', error=type(error).__name__):
                    o = self.recover(raw, error)
                    self.assertEqual((o.status, o.filled_qty, o.recovered), ('filled', 0.01, True))


class PerpsCallerOfTheStatus(unittest.TestCase):
    """``lab.trading.perps._resolve_unknown`` cancels an adopted order only while it still works (open / partially_filled):
    a partly filled order that is done is adopted, not cancelled again, and its coin is no longer blocked."""

    class Client:
        id = 'bybit'

        def __init__(self, order):
            self.order, self.cancelled = order, []

        def lookup(self, client_id, symbol):
            return self.order

        def cancel(self, order):
            self.cancelled.append(order.id)

    def resolve(self, o):
        client = self.Client(_order(o))
        with patch.dict(perps._UNKNOWN, {('bybit', CID): {'symbol': SPOT, 'product': 'BTC-USD', 'at': time.time()}}, clear=True):
            sent = {}
            blocked = perps._resolve_unknown(client, True, sent)
            left = dict(perps._UNKNOWN)
        return client.cancelled, blocked, left, sent

    def test_a_done_partial_is_adopted_without_a_cancel(self):
        for o in (ccxt_order('closed', 0.003), ccxt_order('canceled', 0.003), ccxt_order('expired', 0.003),
                  ccxt_order('closed', 0.003, amount=0.003, info={'orderStatus': 'PartiallyFilledCanceled'})):
            with self.subTest(status=o['status'], info=o.get('info')):
                self.assertEqual(self.resolve(o), ([], {}, {}, {}))

    def test_a_working_partial_is_still_cancelled(self):
        cancelled, blocked, left, sent = self.resolve(ccxt_order('open', 0.003))
        self.assertEqual((cancelled, blocked, left, sent), (['o-530'], {}, {}, {'o-530': ('BTC-USD', CID)}))


class BinanceUnknownExecution(unittest.TestCase):
    """-1006 and -1001 may follow an order that executed: one submit, then the client-id lookup; never a refusal."""

    def test_ccxt_raises_operation_failed_for_both_codes(self):
        for code, message in BINANCE_UNKNOWN.items():
            for http in (200, 500, 503):
                with self.subTest(code=code, http=http):
                    self.assertIs(type(binance_error(code, message, http)), ccxt.OperationFailed)

    def test_an_order_found_by_client_id_is_adopted(self):
        found = {'open': ccxt_order('open', 0.0), 'filled': ccxt_order('closed', 0.01),
                 'canceled': ccxt_order('canceled', 0.003)}
        for code, message in BINANCE_UNKNOWN.items():
            for value in (code, str(code)):
                for http in (200, 503):
                    for status, o in found.items():
                        with self.subTest(code=value, http=http, found=status):
                            error = binance_error(value, message, http)
                            where = 'open_orders' if status == 'open' else 'closed_orders'
                            v, ex = venue('binance', error=error, **{where: [o]})
                            result = v.place(request())
                            self.assertEqual((result.id, result.client_id, result.status, result.recovered),
                                             ('o-530', CID, status, True))
                            ex.create_order.assert_called_once_with(SPOT, 'market', 'buy', 0.01, None, {'clientOrderId': CID})

    def test_no_order_found_is_unknown_after_exactly_one_submit(self):
        for code, message in BINANCE_UNKNOWN.items():
            for value in (code, str(code)):
                with self.subTest(code=value):
                    error = binance_error(value, message)
                    v, ex = venue('binance', error=error)
                    with self.assertRaises(OrderStateUnknown) as caught:
                        v.place(request())
                    self.assertEqual(caught.exception.client_id, CID)
                    self.assertIs(caught.exception.cause, error)
                    ex.create_order.assert_called_once_with(SPOT, 'market', 'buy', 0.01, None, {'clientOrderId': CID})
                    ex.fetch_open_orders.assert_called_once_with(SPOT, None, 50)
                    ex.fetch_canceled_and_closed_orders.assert_called_once_with(SPOT, None, 50)

    def test_a_failed_lookup_is_unknown_after_exactly_one_submit(self):
        for code, message in BINANCE_UNKNOWN.items():
            with self.subTest(code=code):
                error = binance_error(code, message)
                v, ex = venue('binance', error=error)
                ex.fetch_open_orders.side_effect = ccxt.RequestTimeout('lookup timeout')
                with self.assertRaises(OrderStateUnknown) as caught:
                    v.place(request())
                self.assertIs(caught.exception.cause, error)
                ex.create_order.assert_called_once()

    def assert_refused(self, error, name='binance'):
        v, ex = venue(name, error=error)
        with self.assertRaises(type(error)) as caught:
            v.place(request())
        self.assertIs(caught.exception, error)
        ex.create_order.assert_called_once()
        ex.fetch_open_orders.assert_not_called()
        ex.fetch_canceled_and_closed_orders.assert_not_called()

    def test_refusals_stay_refusals(self):
        for code, message in ((-2010, 'Account has insufficient balance for requested action.'),
                              (-1013, 'Filter failure: LOT_SIZE'), (-1000, 'An unknown error occured while processing the request.'),
                              (-1010, 'ERROR_MSG_RECEIVED.'), (-1102, "Mandatory parameter 'quantity' was not sent.")):
            with self.subTest(code=code):
                self.assert_refused(binance_error(code, message, 400))
        for text in ('binance {"code":-1006.0}', 'binance {"msg":"-1006"}', 'binance {"code":-1000,"msg":"Execution status unknown"}',
                     'binance {"code":"","msg":"-1001"}', 'binance {"code":true}', 'binance {"data":{"code":-1006}}',
                     'binance [{"code":-1006}]', 'binance {"code":', 'binance Execution status unknown -1006',
                     'binanceusdm {"code":-1006}', 'bybit {"code":-1006}'):
            with self.subTest(text=text):
                self.assert_refused(ccxt.OperationFailed(text))
        for error_type in (ccxt.InvalidOrder, ccxt.InsufficientFunds, ccxt.BadRequest, ccxt.AuthenticationError):
            with self.subTest(error_type=error_type.__name__):
                self.assert_refused(error_type('binance {"code":-1006,"msg":"Execution status unknown."}'))

    def test_binance_codes_do_not_change_bybit_classification(self):
        self.assert_refused(ccxt.OperationFailed('bybit {"retCode":-1006}'), name='bybit')
        self.assert_refused(ccxt.ExchangeError('bybit {"retCode":-1006}'), name='bybit')


class ReplyWithTrailingText(unittest.TestCase):
    """ccxt may append its own text after the reply body; the leading JSON is still read (and only it)."""

    def unknown(self, error, name='bybit'):
        v, ex = venue(name, error=error)
        with self.assertRaises(OrderStateUnknown) as caught:
            v.place(request())
        self.assertIs(caught.exception.cause, error)
        ex.create_order.assert_called_once()
        ex.fetch_open_orders.assert_called_once_with(SPOT, None, 50)

    def test_bybit_body_with_ccxts_whitelist_hint_is_read(self):
        error = handled(ccxt.bybit(), 'https://api-demo.bybit.com/v5/order/create',
                        json.dumps({'retCode': 5004, 'retMsg': 'Server Timeout; Withdraw address chain or destination tag are not equal'}))
        self.assertIs(type(error), ccxt.ExchangeError)
        self.assertTrue(str(error).endswith('; You might also need to ensure the address is whitelisted'))
        self.unknown(error)

    def test_binance_body_with_trailing_text_is_read(self):
        self.unknown(ccxt.OperationFailed('binance {"code":-1006,"msg":"Execution status unknown."} (retry later)'), 'binance')

    def test_leading_json_whitespace_is_still_accepted(self):
        self.unknown(ccxt.ExchangeError('bybit \n {"retCode":5004}'))

    def test_trailing_text_does_not_turn_a_refusal_into_unknown(self):
        v, ex = venue(error=ccxt.ExchangeError('bybit {"retCode":170031} {"retCode":5004}'))
        with self.assertRaises(ccxt.ExchangeError):
            v.place(request())
        ex.fetch_open_orders.assert_not_called()


if __name__ == '__main__':
    unittest.main()
