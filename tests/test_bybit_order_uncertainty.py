"""Offline Bybit server-error recovery using the pinned ccxt exception formatter."""
import json
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

import ccxt

from lab.venues import OrderRequest, OrderStateUnknown
from lab.venues.ccxt_venue import CcxtVenue


UNCERTAIN = {5004: 'Server Timeout', 10016: 'System error. Please try again later.',
             170032: 'Network error. Please try again later'}


def server_error(code, message, legacy=False):
    response = ({'ret_code': code, 'ret_msg': message} if legacy else
                {'retCode': code, 'retMsg': message})
    return error_for_response(response)


def error_for_response(response):
    """Exercise ccxt's real REST error mapping, without constructing any request."""
    try:
        ccxt.bybit().handle_errors(200, 'OK', 'https://api-demo.bybit.com/v5/order/create',
                                  'POST', {}, json.dumps(response), response, {}, None)
    except ccxt.BaseError as error:
        return error
    raise AssertionError('expected a ccxt exception')


class BybitOrderUncertainty(unittest.TestCase):
    def venue(self, error, name='bybit', kind='spot'):
        symbol = 'BTC/USDT' if kind == 'spot' else 'BTC/USDT:USDT'
        host = 'https://api-demo.bybit.com' if name == 'bybit' else 'https://testnet.binance.vision'
        exchange = SimpleNamespace(
            urls={'api': host}, headers={'x-simulated-trading': '1'}, markets={},
            has={'fetchCanceledAndClosedOrders': True},
            amount_to_precision=Mock(side_effect=lambda symbol, qty: str(qty)),
            create_order=Mock(side_effect=error), fetch_open_orders=Mock(return_value=[]),
            fetch_canceled_and_closed_orders=Mock(return_value=[]))
        venue = CcxtVenue(name, kind=kind, exchange=exchange)
        venue._loaded = True
        request = OrderRequest(symbol, 'buy', client_id='labBybitUncertain', qty=0.01)
        return venue, exchange, request

    def assert_one_submit(self, exchange, request):
        exchange.create_order.assert_called_once_with(request.symbol, 'market', 'buy', 0.01, None,
                                                     {'clientOrderId': request.client_id})

    def test_known_server_errors_adopt_open_or_filled_orders(self):
        for code, message in UNCERTAIN.items():
            for kind in ('spot', 'perp'):
                for status in ('open', 'closed'):
                    with self.subTest(code=code, kind=kind, status=status):
                        error = server_error(code, message)
                        self.assertIs(type(error), ccxt.ExchangeError)
                        venue, exchange, request = self.venue(error, kind=kind)
                        order = {'id': 'accepted-once', 'clientOrderId': request.client_id,
                                 'symbol': request.symbol, 'side': 'buy', 'status': status,
                                 'amount': 0.01, 'filled': 0.01 if status == 'closed' else 0}
                        lookup = (exchange.fetch_open_orders if status == 'open' else
                                  exchange.fetch_canceled_and_closed_orders)
                        lookup.return_value = [order]
                        result = venue.place(request)
                        self.assertEqual((result.id, result.client_id, result.recovered),
                                         ('accepted-once', request.client_id, True))
                        self.assertEqual(result.status, 'filled' if status == 'closed' else 'open')
                        self.assert_one_submit(exchange, request)
                        lookup.assert_called_once_with(request.symbol, None, 50)

    def test_empty_recovery_is_unknown_for_integer_string_and_legacy_codes(self):
        for code, message in UNCERTAIN.items():
            for value in (code, str(code)):
                for legacy in (False, True):
                    with self.subTest(code=value, legacy=legacy):
                        error = server_error(value, message, legacy)
                        venue, exchange, request = self.venue(error)
                        with self.assertRaises(OrderStateUnknown) as caught:
                            venue.place(request)
                        self.assertEqual(caught.exception.client_id, request.client_id)
                        self.assertIs(caught.exception.cause, error)
                        self.assert_one_submit(exchange, request)
                        exchange.fetch_open_orders.assert_called_once_with(request.symbol, None, 50)
                        exchange.fetch_canceled_and_closed_orders.assert_called_once_with(request.symbol, None, 50)

    def test_failed_recovery_is_unknown_and_never_resubmits(self):
        for code, message in UNCERTAIN.items():
            for lookup in ('fetch_open_orders', 'fetch_canceled_and_closed_orders'):
                with self.subTest(code=code, lookup=lookup):
                    error = server_error(code, message)
                    venue, exchange, request = self.venue(error)
                    getattr(exchange, lookup).side_effect = ccxt.RequestTimeout('lookup timeout')
                    with self.assertRaises(OrderStateUnknown) as caught:
                        venue.place(request)
                    self.assertIs(caught.exception.cause, error)
                    self.assert_one_submit(exchange, request)

    def test_invalid_legacy_code_falls_back_to_v5_code_like_ccxt(self):
        for code, message in UNCERTAIN.items():
            for legacy_code in ('', None, False, True, [], {}):
                with self.subTest(code=code, legacy_code=legacy_code):
                    error = error_for_response({'ret_code': legacy_code, 'retCode': code, 'retMsg': message})
                    self.assertIs(type(error), ccxt.ExchangeError)
                    venue, exchange, request = self.venue(error)
                    with self.assertRaises(OrderStateUnknown) as caught:
                        venue.place(request)
                    self.assertIs(caught.exception.cause, error)
                    self.assert_one_submit(exchange, request)
                    exchange.fetch_open_orders.assert_called_once_with(request.symbol, None, 50)

    def test_valid_legacy_deterministic_code_keeps_precedence_like_ccxt(self):
        for legacy_code in (170031, '170031', 170031.0):
            with self.subTest(legacy_code=legacy_code):
                self.assert_rejected(error_for_response({'ret_code': legacy_code, 'retCode': 5004,
                                                        'retMsg': 'The feature has been suspended'}))

    def test_specific_rejections_are_not_changed_by_generic_error_codes_or_words(self):
        for error_type in (ccxt.BadRequest, ccxt.InvalidOrder, ccxt.AuthenticationError,
                           ccxt.PermissionDenied, ccxt.InsufficientFunds):
            with self.subTest(error_type=error_type):
                error = error_type('bybit {"retCode":10016,"retMsg":"system network timeout"}')
                self.assert_rejected(error)

    def assert_rejected(self, error, name='bybit'):
        venue, exchange, request = self.venue(error, name=name)
        with self.assertRaises(type(error)) as caught:
            venue.place(request)
        self.assertIs(caught.exception, error)
        self.assert_one_submit(exchange, request)
        exchange.fetch_open_orders.assert_not_called()
        exchange.fetch_canceled_and_closed_orders.assert_not_called()

    def test_other_exchange_errors_and_unstructured_messages_remain_rejections(self):
        self.assert_rejected(server_error(170031, 'The feature has been suspended'))
        for message in ('bybit System error. Please try again later.',
                        'bybit network disabled / feature suspended',
                        'bybit {"retCode":170031,"retMsg":"network error 10016"}',
                        'bybit {"retCode":170031,"clientOrderId":"5004"}',
                        'bybit {"ret_code":170031,"retCode":5004}',
                        'bybit {"retCode":100160,"retMsg":"Server Timeout"}',
                        'bybit {"retCode":5004.0}', 'bybit {"retMsg":"10016"}',
                        'bybit {"retCode":', 'bybit []', 'bybit null',
                        'okx {"retCode":10016}', 'bybit {"result":{"retCode":10016}}'):
            with self.subTest(message=message):
                self.assert_rejected(ccxt.ExchangeError(message))

    def test_bybit_codes_do_not_change_other_venue_classification(self):
        for name in ('okx', 'binance'):
            for code, message in UNCERTAIN.items():
                with self.subTest(name=name, code=code):
                    self.assert_rejected(server_error(code, message), name=name)

    def test_typed_transport_errors_still_reconcile_on_all_venues(self):
        for name in ('bybit', 'okx', 'binance'):
            for error_type in (ccxt.RequestTimeout, ccxt.NetworkError, ccxt.ExchangeNotAvailable):
                with self.subTest(name=name, error_type=error_type):
                    error = error_type('connection lost')
                    venue, exchange, request = self.venue(error, name=name)
                    with self.assertRaises(OrderStateUnknown) as caught:
                        venue.place(request)
                    self.assertIs(caught.exception.cause, error)
                    self.assert_one_submit(exchange, request)


if __name__ == '__main__':
    unittest.main()
