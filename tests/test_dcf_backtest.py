"""Verify vintage separation and the frozen year-six DCF comparison."""
from dataclasses import replace
from datetime import date
from pathlib import Path
import unittest

from streamlit.testing.v1 import AppTest

from research.dcf_backtest import (
    CAPEX_TAGS, CFO_TAG, EBIT_TAG, FIXED_ROIC, INTEREST_TAGS, MISSING_CAPEX,
    build_company_backtest, load_backtest, original_filings, score_backtest,
)
from research.filings import DEMO_TICKERS, Fact

AS_OF = date(2019, 3, 1)
ORIGIN_END = date(2012, 12, 31)
TARGET_END = date(2018, 12, 31)


def _annual_facts(year: int) -> list[Fact]:
    index = year - 2008
    start, end, filed = date(year, 1, 1), date(year, 12, 31), date(year + 1, 2, 15)
    accession = f"0000000000-{year % 100:02d}-000001"
    flows = {EBIT_TAG: 20 + 4 * index, CFO_TAG: 40 + 2 * index, CAPEX_TAGS[0]: 12, INTEREST_TAGS[0]: 4}
    balance = {"StockholdersEquity": 100 + 20 * index, "CashAndCashEquivalentsAtCarryingValue": 10,
               "LongTermDebt": 10}
    return ([Fact(tag, value, start, end, filed, accession) for tag, value in flows.items()]
            + [Fact(tag, value, None, end, filed, accession) for tag, value in balance.items()])


def _history() -> list[Fact]:
    return [fact for year in range(2008, 2019) for fact in _annual_facts(year)]


def _case(facts):
    result = build_company_backtest("TEST", 1, facts, AS_OF)
    return next(row for row in result.rows if row.origin.end == ORIGIN_END)


class DCFBacktestTests(unittest.TestCase):
    def test_later_comparative_and_target_are_independent_of_forecasts(self):
        facts = _history()
        baseline = _case(facts)
        comparative = [replace(fact, value=9_000, filed=date(2015, 2, 15),
                               accession="0000000000-14-000001")
                       for fact in _annual_facts(2012)]
        adjusted = [replace(fact, value=200) if fact.end == TARGET_END and fact.concept == CFO_TAG else fact
                    for fact in facts]
        later = _case(adjusted + comparative)
        self.assertEqual(later.origin, baseline.origin)
        self.assertEqual(later.roic_windows, baseline.roic_windows)
        for rate in (FIXED_ROIC, baseline.historical_roic):
            self.assertEqual(later.terminal_flow(rate), baseline.terminal_flow(rate))
            self.assertEqual(later.enterprise_value(rate), baseline.enterprise_value(rate))
        self.assertNotEqual(score_backtest((later,)), score_backtest((baseline,)))
        self.assertAlmostEqual(later.fcff(later.actual), 191)
        self.assertAlmostEqual(baseline.fcff(baseline.actual), 51)
        self.assertAlmostEqual(baseline.historical_roic, .15)
        self.assertAlmostEqual(baseline.terminal_flow(FIXED_ROIC),
                               36 * .75 * 1.05 ** 5 * 1.025 * (1 - .025 / .12))

    def test_original_selector_keeps_missing_field_and_rejects_late_source(self):
        facts = _history()
        source = next(fact for fact in facts if fact.end == ORIGIN_END and fact.concept == CFO_TAG)
        replacement = replace(source, value=999, filed=date(2014, 2, 15), accession="0000000000-13-000001")
        earlier = original_filings([fact for fact in facts if fact != source] + [replacement], date(2014, 2, 15))
        original = next(row for row in earlier if row.end == ORIGIN_END)
        self.assertEqual(original.accession, source.accession)
        self.assertNotIn(CFO_TAG, original.values)
        self.assertFalse(any(row.end == TARGET_END for row in earlier))

    def test_outcome_does_not_choose_base_capex_definition(self):
        facts = _history()
        selected = next(fact for fact in facts if fact.end == ORIGIN_END and fact.concept == CAPEX_TAGS[0])
        possible_alternative = replace(selected, concept=CAPEX_TAGS[1], value=10)
        altered = [replace(fact, concept=CAPEX_TAGS[1]) if fact.end == TARGET_END and fact.concept == CAPEX_TAGS[0]
                   else fact for fact in facts] + [possible_alternative]
        result = build_company_backtest("TEST", 1, altered, AS_OF)
        self.assertEqual(result.excluded.get(MISSING_CAPEX), 1)
        self.assertFalse(any(row.origin.end == ORIGIN_END for row in result.rows))

    def test_negative_or_zero_outcomes_are_scored_without_dividing_by_a_signed_total(self):
        baseline = _case(_history())
        negative = replace(baseline, actual=replace(baseline.actual, values={CFO_TAG: 4, CAPEX_TAGS[0]: 12,
                                                                            INTEREST_TAGS[0]: 0}))
        actual = negative.fcff(negative.actual)
        score = score_backtest((negative,))
        self.assertEqual(actual, -8)
        self.assertAlmostEqual(score.fixed_wape, abs(negative.terminal_flow(FIXED_ROIC) + 8) / 8)
        zero = replace(negative, actual=replace(negative.actual, values={**negative.actual.values, CFO_TAG: 12}))
        self.assertIsNone(score_backtest((zero,)).historical_wape)
        self.assertIsNone(score_backtest(()))

    def test_frozen_sample_uses_original_real_filings_and_covers_all_candidates(self):
        snapshot = load_backtest()
        self.assertEqual(set(snapshot.companies), set(DEMO_TICKERS))
        self.assertEqual(len(snapshot.rows), 13)
        self.assertEqual(sum(bool(company.rows) for company in snapshot.companies.values()), 5)
        for company in snapshot.companies.values():
            self.assertEqual(company.annual_filings,
                             len(company.rows) + sum(company.excluded.values()) + company.subsequent_filings_missing)
        for row in snapshot.rows:
            self.assertLess(row.origin.filed, row.actual.filed)
            self.assertLessEqual(row.actual.filed, snapshot.as_of)
            self.assertEqual(row.actual.end.year - row.origin.end.year, 6)
            self.assertTrue(all(window.start_filed <= row.origin.filed and window.end_filed <= row.origin.filed
                                for window in row.roic_windows))
        microsoft = snapshot.companies["MSFT"].rows[0]
        self.assertEqual(microsoft.origin.accession, "0001564590-18-019062")
        self.assertEqual(microsoft.actual.accession, "0000950170-24-087843")
        self.assertAlmostEqual(microsoft.fcff(microsoft.actual), 76_272_250_000)
        scores = score_backtest(snapshot.rows)
        self.assertEqual((scores.fixed_wins, scores.historical_wins, scores.ties), (2, 11, 0))

    def test_research_ui_shows_backtest_and_missing_pairs(self):
        app = AppTest.from_file(str(Path(__file__).resolve().parents[1] / "app.py"), default_timeout=45).run()
        self.assertFalse(app.exception)
        self.assertIn("Историческая проверка DCF по 10-K", [item.label for item in app.expander])
        selected = next(item for item in app.selectbox if item.label == "Компания для проверки")
        self.assertEqual(selected.value, "MSFT")
        self.assertTrue(any("13 пар по 5 из 12 компаний" in item.value for item in app.markdown))
        app.selectbox(key=selected.key).set_value("NVDA").run()
        self.assertFalse(app.exception)
        self.assertTrue(any("Для NVDA нет сопоставимой пары" in item.value for item in app.info))
