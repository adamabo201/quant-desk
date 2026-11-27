"""Unit tests for Polymarket macro directional tilt overlay (lab.predmarkets.polymarket_tilt).

Mock fixtures only, zero network access.
"""
from __future__ import annotations

import json
import unittest
from datetime import datetime, timezone

from lab.predmarkets import polymarket_tilt
from lab.desk import session_summary

NOW = datetime(2026, 10, 23, 14, 0, tzinfo=timezone.utc)


def mock_market(title: str, bid: float | None, ask: float | None, last: float | None = None, closed: bool = False):
    return {
        'groupItemTitle': title,
        'bestBid': bid,
        'bestAsk': ask,
        'closed': closed,
        'outcomePrices': json.dumps([str(last if last is not None else 0.0), '1.0']),
    }


# Mock FOMC dovish event: 75% cut (25 bps decrease), 20% hold, 5% hike
MOCK_FOMC_DOVISH = {
    'slug': 'fed-decision-in-november-2026',
    'title': 'Fed Decision in November 2026?',
    'endDate': '2026-11-05T19:00:00Z',
    'markets': [
        mock_market('50+ bps decrease', 0.04, 0.06),  # mid 0.05
        mock_market('25 bps decrease', 0.69, 0.71),   # mid 0.70
        mock_market('No change', 0.19, 0.21),         # mid 0.20
        mock_market('25 bps increase', 0.04, 0.06),   # mid 0.05
    ],
}

# Mock FOMC hawkish event: 70% hike, 25% hold, 5% cut
MOCK_FOMC_HAWKISH = {
    'slug': 'fed-decision-in-december-2026',
    'title': 'Fed Decision in December 2026?',
    'endDate': '2026-12-16T19:00:00Z',
    'markets': [
        mock_market('25 bps decrease', 0.04, 0.06),   # mid 0.05
        mock_market('No change', 0.24, 0.26),         # mid 0.25
        mock_market('25 bps increase', 0.69, 0.71),   # mid 0.70
    ],
}

# Mock Recession event: low recession odds (12%)
MOCK_RECESSION_LOW = {
    'slug': 'us-recession-by-end-of-2026',
    'title': 'US recession by end of 2026?',
    'endDate': '2026-12-31T23:59:00Z',
    'markets': [
        mock_market('Yes', 0.11, 0.13),  # mid 0.12
    ],
}

# Mock Recession event: elevated recession odds (45%)
MOCK_RECESSION_HIGH = {
    'slug': 'us-recession-by-end-of-2026',
    'title': 'US recession by end of 2026?',
    'endDate': '2026-12-31T23:59:00Z',
    'markets': [
        mock_market('Yes', 0.44, 0.46),  # mid 0.45
    ],
}

# Mock CPI event: cooling inflation median ~0.15%
MOCK_CPI_COOLING = {
    'slug': 'october-inflation-us-monthly',
    'title': 'October Inflation US - Monthly',
    'endDate': '2026-11-12T13:30:00Z',
    'markets': [
        mock_market('≤0.1%', 0.38, 0.42),  # mid 0.40
        mock_market('0.2%', 0.38, 0.42),   # mid 0.40
        mock_market('≥0.3%', 0.18, 0.22),  # mid 0.20
    ],
}

# Mock CPI event: hot inflation median ~0.42%
MOCK_CPI_HOT = {
    'slug': 'october-inflation-us-monthly',
    'title': 'October Inflation US - Monthly',
    'endDate': '2026-11-12T13:30:00Z',
    'markets': [
        mock_market('≤0.2%', 0.09, 0.11),  # mid 0.10
        mock_market('0.3%', 0.19, 0.21),   # mid 0.20
        mock_market('0.4%', 0.49, 0.51),   # mid 0.50
        mock_market('≥0.5%', 0.19, 0.21),  # mid 0.20
    ],
}


class TestFedParsing(unittest.TestCase):
    def test_parse_fed_rate_move(self):
        self.assertEqual(polymarket_tilt.parse_fed_rate_move('50+ bps decrease'), ('cut', -50.0))
        self.assertEqual(polymarket_tilt.parse_fed_rate_move('25 bps decrease'), ('cut', -25.0))
        self.assertEqual(polymarket_tilt.parse_fed_rate_move('No change'), ('hold', 0.0))
        self.assertEqual(polymarket_tilt.parse_fed_rate_move('25 bps increase'), ('hike', 25.0))
        self.assertEqual(polymarket_tilt.parse_fed_rate_move('50+ bps increase'), ('hike', 50.0))

    def test_extract_fed_dovish(self):
        res = polymarket_tilt.extract_fed_expectations([MOCK_FOMC_DOVISH], NOW)
        self.assertIsNotNone(res)
        self.assertEqual(res['tilt'], 'dovish')
        self.assertAlmostEqual(res['cut_prob'], 0.75, places=2)
        self.assertAlmostEqual(res['hold_prob'], 0.20, places=2)
        self.assertAlmostEqual(res['hike_prob'], 0.05, places=2)
        # Expected change should be negative (rate cuts priced)
        self.assertTrue(res['expected_rate_change_bp'] < -15.0)

    def test_extract_fed_hawkish(self):
        res = polymarket_tilt.extract_fed_expectations([MOCK_FOMC_HAWKISH], NOW)
        self.assertIsNotNone(res)
        self.assertEqual(res['tilt'], 'hawkish')
        self.assertAlmostEqual(res['hike_prob'], 0.70, places=2)
        self.assertTrue(res['expected_rate_change_bp'] > 10.0)


class TestRecessionAndCPI(unittest.TestCase):
    def test_extract_recession_risk(self):
        low = polymarket_tilt.extract_recession_risk([MOCK_RECESSION_LOW], NOW)
        self.assertIsNotNone(low)
        self.assertEqual(low['prob'], 0.12)
        self.assertEqual(low['risk_level'], 'low')

        high = polymarket_tilt.extract_recession_risk([MOCK_RECESSION_HIGH], NOW)
        self.assertIsNotNone(high)
        self.assertEqual(high['prob'], 0.45)
        self.assertEqual(high['risk_level'], 'high')

    def test_extract_cpi_expectations(self):
        cooling = polymarket_tilt.extract_cpi_expectations([MOCK_CPI_COOLING], NOW)
        self.assertIsNotNone(cooling)
        self.assertTrue(cooling['median_cpi_mom'] <= 0.20)
        self.assertEqual(cooling['trajectory'], 'cooling')

        hot = polymarket_tilt.extract_cpi_expectations([MOCK_CPI_HOT], NOW)
        self.assertIsNotNone(hot)
        self.assertTrue(hot['median_cpi_mom'] >= 0.35)
        self.assertEqual(hot['trajectory'], 'hot')


class TestMacroTiltSynthesis(unittest.TestCase):
    def test_expansionary_macro_tilt(self):
        # Dovish Fed + Low Recession + Cooling CPI -> Expansionary
        fed = polymarket_tilt.extract_fed_expectations([MOCK_FOMC_DOVISH], NOW)
        rec = polymarket_tilt.extract_recession_risk([MOCK_RECESSION_LOW], NOW)
        cpi = polymarket_tilt.extract_cpi_expectations([MOCK_CPI_COOLING], NOW)

        tilt, score, regime = polymarket_tilt.compute_macro_tilt(fed, rec, cpi)
        self.assertEqual(tilt, 'expansionary')
        self.assertTrue(score >= 0.25)
        self.assertIn('Expansionary', regime)

    def test_restrictive_macro_tilt(self):
        # Hawkish Fed + High Recession -> Restrictive
        fed = polymarket_tilt.extract_fed_expectations([MOCK_FOMC_HAWKISH], NOW)
        rec = polymarket_tilt.extract_recession_risk([MOCK_RECESSION_HIGH], NOW)
        cpi = polymarket_tilt.extract_cpi_expectations([MOCK_CPI_HOT], NOW)

        tilt, score, regime = polymarket_tilt.compute_macro_tilt(fed, rec, cpi)
        self.assertEqual(tilt, 'restrictive')
        self.assertTrue(score <= -0.25)
        self.assertIn('Stagflationary', regime)


class TestOverlayEndToEnd(unittest.TestCase):
    def test_macro_tilt_overlay_with_mock_getter(self):
        def mock_get(url: str):
            if 'series_slug=fomc' in url:
                return [MOCK_FOMC_DOVISH]
            if 'series_slug=us-recession-by' in url:
                return [MOCK_RECESSION_LOW]
            if 'series_slug=us-monthly-inflation' in url:
                return [MOCK_CPI_COOLING]
            return []

        overlay = polymarket_tilt.macro_tilt_overlay(now=NOW, get=mock_get)

        self.assertEqual(overlay['macro_tilt'], 'expansionary')
        self.assertTrue(overlay['macro_tilt_score'] > 0.0)
        self.assertIn('Expansionary', overlay['regime_label'])
        self.assertIsNotNone(overlay['components']['fed'])
        self.assertIsNotNone(overlay['components']['recession'])
        self.assertIsNotNone(overlay['components']['inflation'])
        self.assertIn('Polymarket Macro Tilt: EXPANSIONARY', overlay['summary_line'])
        self.assertIn('Polymarket Macro Tilt: EXPANSIONARY', overlay['desk_brief_bullet'])

    def test_session_summary_macro_tilt_attachment(self):
        overlay = {
            'as_of': '2026-10-23T14:00:00Z',
            'macro_tilt': 'expansionary',
            'macro_tilt_score': 0.65,
            'regime_label': 'Expansionary / Risk-On',
        }
        summary = {'facts': {'status': 'ok'}, 'rates': {}}
        enriched = session_summary.with_macro_tilt(summary, overlay=overlay)
        self.assertIn('macro_tilt', enriched)
        self.assertEqual(enriched['macro_tilt']['macro_tilt'], 'expansionary')
        self.assertEqual(enriched['macro_tilt']['macro_tilt_score'], 0.65)


if __name__ == '__main__':
    unittest.main()
