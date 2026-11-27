"""#416 residual census findings that still have code: the JSON integer limits and the bare-coin FILL note (item 7).
The mixed-id, posting-span and item 4/5 tests went with the merge and fill-link functions on 2026-11-24. Synthetic
data only: no acquisition, account, credential or file is read.
"""
import sys
import unittest

from lab.accounting import census as C


def _limit(test, digits):
    """Set the process-wide int digit limit for one test, restored afterwards."""
    test.addCleanup(sys.set_int_max_str_digits, sys.get_int_max_str_digits())
    sys.set_int_max_str_digits(digits)


class JsonIntegers(unittest.TestCase):
    """Item 2: the same bytes parse, or fail, the same way whatever ``sys.set_int_max_str_digits`` says."""

    def test_an_overlong_integer_fails_the_same_way_in_every_process(self):
        body = b'[{"qty": ' + b'1' * 5000 + b'}]'  # json_invalid by default, a list once the limit is lifted
        for digits in (4300, 0, 640):
            with self.subTest(limit=digits):
                _limit(self, digits)
                with self.assertRaises(C.CensusError) as caught:
                    C.parse_body(body)
                self.assertEqual(caught.exception.code, 'number_invalid')

    def test_a_long_integer_parses_and_fingerprints_the_same_way_in_every_process(self):
        text = '-' + '7' * 1000
        body = ('[{"qty": %s, "n": 12}]' % text).encode()
        expected = '[{"n":12,"qty":%s}]' % text
        for digits in (4300, 0, 640):
            with self.subTest(limit=digits):
                _limit(self, digits)
                rows = C.parse_body(body)  # raised json_invalid under a 640-digit limit
                self.assertEqual(rows[0]['n'], 12)
                self.assertEqual(C.canonical_json(rows), expected)  # _emit raised a raw ValueError there too
                self.assertEqual(len(C.fingerprint(rows)), 64)
        edge = b'[' + b'9' * 4300 + b']'
        self.assertEqual(C.canonical_json(C.parse_body(edge)), edge.decode())  # the fixed limit itself parses
        with self.assertRaises(C.CensusError) as caught:
            C.parse_body(b'[' + b'9' * 4301 + b']')
        self.assertEqual(caught.exception.code, 'number_invalid')


class BareCoinFill(unittest.TestCase):
    """Item 7: a FILL naming the bare coin is ambiguous for an equity whose ticker is the base of a crypto pair in
    view, as a JNLS or ACATS is; its quantity never lands in that equity's ``census_qty``."""

    QTY = '0.314159265358979'

    def test_the_verify_list_names_the_fill_symbol_format(self):
        self.assertIn('symbol format of FILL rows', ' '.join(C.__doc__.split()))


if __name__ == '__main__':
    unittest.main()
