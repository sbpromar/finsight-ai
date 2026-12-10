from datetime import date
import unittest
from unittest.mock import Mock

import pandas as pd
from streamlit.testing.v1 import AppTest

from research.analyst_history import events_after_filing
from research.investment import analyst_snapshot, assess_margin_of_safety


class InvestmentTests(unittest.TestCase):
    def test_reverse_dcf_identifies_manual_capitalization(self):
        app = AppTest.from_string("""
import streamlit as st
from ui.valuation_views import render_valuation
from research.filings import load_demo
st.radio("Источник капитализации", ["Ручной ввод", "Yahoo Finance"],
         key="fin_cap_source_MSFT")
render_valuation(load_demo()["MSFT"], False, 1_000_000_000_000)
""", default_timeout=30).run()
        app.checkbox(key="fin_dcf_confirm_MSFT").check().run()
        self.assertIn("Рост при заданной капитализации", [metric.label for metric in app.metric])
        self.assertTrue(any("введённая вами капитализация" in caption.value for caption in app.caption))
        app.radio(key="fin_cap_source_MSFT").set_value("Yahoo Finance").run()
        self.assertIn("Рост в цене", [metric.label for metric in app.metric])

    def test_entered_margin_changes_max_cap_and_assessment(self):
        above = assess_margin_of_safety(150, 100, 110, .30)
        below = assess_margin_of_safety(150, 100, 110, .20)
        self.assertAlmostEqual(above.maximum_capitalization, 105)
        self.assertAlmostEqual(above.observed_margin, 1 - 110 / 150)
        self.assertEqual(above.status, "below_required_margin")
        self.assertAlmostEqual(below.maximum_capitalization, 120)
        self.assertEqual(below.status, "within_threshold")
        self.assertTrue(below.above_conservative)
        self.assertFalse(assess_margin_of_safety(150, 100, 90, .20).above_conservative)

    def test_unknown_price_and_negative_estimate_stay_unclassified(self):
        unknown = assess_margin_of_safety(150, 100, 0, .20)
        self.assertAlmostEqual(unknown.maximum_capitalization, 120)
        self.assertIsNone(unknown.observed_margin)
        self.assertEqual(unknown.status, "no_price")
        negative = assess_margin_of_safety(-20, -40, 100, .20)
        self.assertIsNone(negative.maximum_capitalization)
        self.assertIsNone(negative.observed_margin)
        self.assertEqual(negative.status, "no_positive_value")

    def test_broker_actions_survive_failed_aggregate_and_use_provider_date(self):
        ticker = Mock()
        ticker.get_recommendations.side_effect = TimeoutError
        ticker.get_upgrades_downgrades.return_value = pd.DataFrame(
            {"Firm": ["Firm B", "Firm A", "Firm C", "Firm D"], "ToGrade": ["Buy", "Sell", "Hold", "Buy"],
             "FromGrade": ["Hold", "Buy", "Buy", "Hold"], "Action": ["up", "down", "down", "up"]},
            index=pd.Index(["2025-03-01", "2025-03-03", "unknown", 20250101], name="GradeDate"),
        )
        ticker.get_analyst_price_targets.return_value = {"current": 90, "low": 80, "median": 110, "high": 140}
        ticker.fast_info = {"currency": "USD"}
        snapshot = analyst_snapshot(ticker)
        self.assertEqual(snapshot.periods, ())
        self.assertEqual([x.firm for x in snapshot.changes], ["Firm A", "Firm B"])
        self.assertEqual(snapshot.changes[0].date.isoformat(), "2025-03-03")
        self.assertEqual(snapshot.targets.median, 110)
        self.assertEqual(snapshot.targets.currency, "USD")

    def test_broker_action_dates_respect_the_new_york_filing_day(self):
        ticker = Mock()
        ticker.get_upgrades_downgrades.return_value = pd.DataFrame(
            {"Firm": ["Epoch", "UTC", "Literal", "Date", "Partial"], "ToGrade": ["Buy"] * 5},
            index=pd.Index([
                pd.Timestamp("2026-12-08 01:00:00"),
                "2026-12-08T05:30:00Z",
                "2026-12-08",
                date(2026, 12, 8),
                "2026-12",
            ], dtype=object, name="GradeDate"),
        )
        snapshot = analyst_snapshot(ticker)
        filing_day = date(2026, 12, 7)
        next_day = date(2026, 12, 8)
        self.assertEqual({row.firm: row.date for row in snapshot.changes}, {
            "Epoch": filing_day,
            "UTC": next_day,
            "Literal": next_day,
            "Date": next_day,
        })
        self.assertEqual({row.firm for row in events_after_filing(snapshot.changes, filing_day, next_day)},
                         {"UTC", "Literal", "Date"})

    def test_unknown_currency_does_not_replace_or_invalidate_ratings(self):
        ticker = Mock()
        ticker.get_recommendations.return_value = pd.DataFrame([
            {"period": "0m", "strongBuy": 2, "buy": 5, "hold": 1, "sell": 0, "strongSell": 0},
            {"period": "-1m", "strongBuy": None, "buy": 5, "hold": 1, "sell": 0, "strongSell": 0},
        ])
        ticker.get_upgrades_downgrades.return_value = pd.DataFrame()
        ticker.get_analyst_price_targets.return_value = {"current": 90, "median": 110}
        ticker.fast_info = {}
        snapshot = analyst_snapshot(ticker)
        self.assertEqual(snapshot.periods[0].counts, (2, 5, 1, 0, 0))
        self.assertEqual(len(snapshot.periods), 1)
        self.assertIsNone(snapshot.targets)
