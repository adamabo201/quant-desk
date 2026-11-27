"""Earnings-drift data probe: point-in-time membership, Wikipedia tables, CIK checks and 8-K 2.02 events.
Synthetic data only; nothing here reaches the network."""
import unittest

import pandas as pd

from lab.research.studies import earnings_drift_data as ed

MEMBERS = 'date,tickers\n2015-01-02,"AAA,BBB,CCC"\n2016-03-01,"AAA,BBB,DDD"\n2017-06-01,"AAA,DDD,EEE"\n'
CHANGES = '''{| class="wikitable sortable" id="changes"
|-
! Date !! Added !! !! Removed !! !! Reason
|-
|| June 1, 2017
|| EEE
|| [[Eee Inc|Eee]]
|| BBB
|| [[Bbb Corp]]
|| [[Zed]] acquired Bbb.
|| <ref>x</ref>
|-
|| March 1, 2016
|| DDD
|| [[Ddd]]
|| CCC
|| [[Ccc Holdings]]
|| Market capitalization changes.
|}'''
CURRENT = '''{| class="wikitable sortable" id="constituents"
|-
! Symbol !! Security !! Sector !! Sub !! HQ !! Added !! CIK !! Founded
|-
|| {{NyseSymbol|AAA}}
|| [[Aaa Industries]]
|| Industrials
|| x
|| y
|| 1990-01-01
|| 0000000123
|| 1900
|}'''


class Membership(unittest.TestCase):
    def setUp(self):
        self.rows = ed.parse_members(MEMBERS)

    def test_spans_keep_names_that_left(self):
        sp = ed.spans(self.rows, since='2015-12-01')
        self.assertEqual(sp['CCC'], [[pd.Timestamp('2015-01-02'), pd.Timestamp('2016-03-01')]])
        self.assertEqual(sp['BBB'], [[pd.Timestamp('2015-01-02'), pd.Timestamp('2017-06-01')]])
        self.assertEqual(sp['EEE'], [[pd.Timestamp('2017-06-01'), None]])
        self.assertNotIn('CCC', ed.spans(self.rows, since='2016-06-01'))  # it left before the cut

    def test_mask_uses_the_last_change_on_or_before_the_day(self):
        days = pd.DatetimeIndex(['2016-02-29', '2016-03-01', '2017-05-31', '2017-06-01'])
        m = ed.member_mask(self.rows, days, ['BBB', 'CCC', 'DDD', 'EEE'])
        self.assertEqual(m['CCC'].tolist(), [True, False, False, False])
        self.assertEqual(m['DDD'].tolist(), [False, True, True, True])
        self.assertEqual(m['BBB'].tolist(), [True, True, True, False])


class Names(unittest.TestCase):
    def test_wiki_tables(self):
        ch = ed.parse_wiki_changes(CHANGES)
        self.assertEqual([(c['removed'], c['removed_name']) for c in ch], [('BBB', 'Bbb Corp'), ('CCC', 'Ccc Holdings')])
        self.assertIn('acquired', ch[0]['reason'])
        self.assertEqual(ed.parse_wiki_current(CURRENT), {'AAA': {'name': 'Aaa Industries', 'cik': 123}})

    def test_names_normalise_and_compare_on_the_first_word(self):
        self.assertEqual(ed.norm_name('Celgene'), ed.norm_name('CELGENE CORP /DE/'))
        self.assertTrue(ed._same_name('Bbb Corp', ['BBB INDUSTRIES INC']))
        self.assertFalse(ed._same_name('Bbb Corp', ['CCC INC', None]))

    def test_cik_needs_a_quarterly_filing_while_a_member(self):
        sub = pd.DataFrame({'form': ['10-Q', '8-K'], 'filed': pd.to_datetime(['2016-05-01', '2019-01-01']),
                            'accepted': ['', ''], 'items': ['', '']})
        ss = [[pd.Timestamp('2016-01-01'), pd.Timestamp('2016-06-01')]]
        self.assertEqual(ed._filed_in(sub, ss, pd.Timestamp('2020-01-01')), 1)
        self.assertEqual(ed._filed_in(sub, [[pd.Timestamp('2018-01-01'), pd.Timestamp('2018-06-01')]],
                                      pd.Timestamp('2020-01-01')), 0)

    def test_earnings_events_keep_the_first_202_per_20_days_in_new_york_time(self):
        sub = pd.DataFrame({'form': ['8-K', '8-K', '8-K', '8-K/A', '8-K'],
                            'filed': pd.to_datetime(['2016-01-20', '2016-01-25', '2016-02-01', '2016-03-01', '2016-04-20']),
                            'accepted': ['2016-01-20T21:05:00.000Z', '2016-01-25T08:00:00.000Z', '2016-02-01T09:00:00.000Z',
                                         '2016-03-01T09:00:00.000Z', '2016-04-20T11:00:00.000Z'],
                            'items': ['2.02,9.01', '2.02', '8.01', '2.02', '5.02,2.02']})
        ev = ed.earnings_events(sub)
        self.assertEqual(ev['accepted'].tolist(), [pd.Timestamp('2016-01-20 16:05'), pd.Timestamp('2016-04-20 07:00')])



if __name__ == '__main__':
    unittest.main()
