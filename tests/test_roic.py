"""Incremental returns sourced from annual SEC accounts."""
from datetime import date
from pathlib import Path
import unittest

from streamlit.testing.v1 import AppTest

from research.filings import DEMO_TICKERS, Fact, FiscalPeriod, load_demo, select_roic_history
from research.roic import incremental_roic


def _annual(year, ebit, equity, **extra):
    return FiscalPeriod(date(year, 12, 31), date(year + 1, 2, 15), f"0000000000-{year % 100:02d}-000001",
                        {"operating_income": ebit, "equity": equity, "cash": 10, "total_debt": 10, **extra})


class ROICTests(unittest.TestCase):
    def test_demo_carries_historical_filing_points_for_each_company(self):
        for ticker, report in load_demo().items():
            with self.subTest(ticker=ticker):
                history = report.roic_history
                self.assertGreaterEqual(len(history), 6)
                self.assertLessEqual(len(history), 8)
                self.assertTrue(all(period.filed <= report.as_of for period in history))
                self.assertIsNotNone(incremental_roic(history, .25).median)
        self.assertEqual(set(load_demo()), set(DEMO_TICKERS))

    def test_declining_capital_exposes_which_test_failed(self):
        years = (_annual(2020, 20, 100), _annual(2021, 30, 95), _annual(2022, 40, 90))
        result = incremental_roic(years, .25)
        self.assertIsNone(result.median)
        self.assertEqual(result.windows[0].delta_capital, -10)
        self.assertEqual(result.windows[0].reason, "Капитал не вырос")

    def test_computes_signed_returns_without_tax_benefit_for_losses(self):
        years = (_annual(2020, 100, 100), _annual(2021, 120, 110),
                 _annual(2022, 80, 120), _annual(2023, 150, 150),
                 _annual(2024, -10, 200))
        result = incremental_roic(years, .25)
        # 2020–2022, 2021–2023, 2022–2024 and the two three-year windows.
        expected = [-15 / 20, 22.5 / 40, -70 / 80, 37.5 / 50, -100 / 90]
        self.assertEqual(result.observations, 5)
        self.assertAlmostEqual(result.low, min(expected))
        self.assertAlmostEqual(result.median, -.75)
        self.assertAlmostEqual(result.high, max(expected))
        self.assertIn("денежные средства", result.basis.label)

    def test_consistent_scope_ignores_changed_nci_and_missing_cash(self):
        years = (_annual(2020, 100, 100, equity_with_minority=110), _annual(2021, 120, 120),
                 _annual(2022, 140, 140), _annual(2023, 160, 160, cash=-1))
        result = incremental_roic(years, .25)
        self.assertEqual(result.observations, 0)
        self.assertIsNone(result.median)

    def test_original_filing_uses_current_year_and_never_uses_future_or_quarterly_balance(self):
        earlier = _annual(2024, 100, 30)
        current = _annual(2025, 107, 35)
        facts = [
            Fact("OperatingIncomeLoss", 100, date(2024, 1, 1), earlier.end, earlier.filed, earlier.accession),
            Fact("OperatingIncomeLoss", 999, date(2024, 1, 1), earlier.end, current.filed, current.accession),
            Fact("OperatingIncomeLoss", 107, date(2025, 1, 1), current.end, current.filed, current.accession),
            Fact("StockholdersEquity", 35, None, current.end, current.filed, current.accession),
            Fact("CashAndCashEquivalentsAtCarryingValue", 19, None, current.end, current.filed, current.accession, "10-Q"),
            Fact("CashAndCashEquivalentsAtCarryingValue", 50, None, current.end, date(2026, 3, 1), current.accession),
        ]
        self.assertEqual(select_roic_history(facts, date(2025, 12, 31))[0].values, {"operating_income": 100})
        report = select_roic_history(facts, date(2026, 3, 1))
        self.assertEqual(report[0].values, {"operating_income": 107, "equity": 35})
        self.assertEqual(report[1].values, {"operating_income": 100})

    def test_commercial_paper_investments_are_not_roic_debt(self):
        oracle = load_demo()["ORCL"]
        end, filed, accession = date(2021, 5, 31), date(2021, 6, 21), "0001564590-21-033616"
        facts = [
            Fact("OperatingIncomeLoss", 15_213_000_000, date(2020, 6, 1), end, filed, accession),
            Fact("CommercialPaperAtCarryingValue", 11_712_000_000, None, end, filed, accession),
        ]
        # Oracle's 2021 10-K, Note 3, classifies the $11.712B line as investments held.
        with self.subTest(source="live extraction"):
            self.assertNotIn("short_borrowings", select_roic_history(facts, filed)[0].values)
        with self.subTest(source="frozen extract"):
            self.assertNotIn("short_borrowings", next(row.values for row in oracle.roic_history if row.end == end))
        with self.subTest(source="liability tag"):
            facts.append(Fact("CommercialPaper", 500_000_000, None, end, filed, accession))
            self.assertEqual(select_roic_history(facts, filed)[0].values["short_borrowings"], 500_000_000)

    def test_finance_leases_are_counted_once_and_ambiguous_debt_is_excluded(self):
        # Alphabet FY2022 Note 6: the generic debt line contains finance leases, and
        # Company Facts does not give the standalone current debt line for that filing.
        alphabet = load_demo()["GOOGL"]
        history = incremental_roic(alphabet.roic_history, .25)
        ambiguous = next(window for window in history.windows
                         if window.start.end.year == 2022 and window.end.end.year == 2025)
        self.assertIsNone(ambiguous.delta_capital)
        # FY2024 Note 6 reports the same noncurrent value under debt and debt
        # with leases, although the lease note discloses a noncurrent liability.
        conflicting = next(window for window in history.windows
                           if window.start.end.year == 2021 and window.end.end.year == 2024)
        self.assertIsNone(conflicting.delta_capital)

        earlier = _annual(2020, 100, 100, total_debt=20, total_debt_with_leases=16,
                          current_debt=1, finance_leases_current=1, finance_leases=4)
        later = _annual(2022, 120, 110, total_debt=30, total_debt_with_leases=21,
                        current_debt=2, finance_leases_current=2, finance_leases=7)
        history = incremental_roic((earlier, _annual(2021, 110, 105), later), .25)
        self.assertEqual(history.windows[0].delta_capital, 17)
        self.assertAlmostEqual(history.windows[0].rate, 15 / 17)
        self.assertIn("с финансовой арендой", history.basis.label)

        # A combined current line cannot resolve a contradiction in the
        # corresponding noncurrent line.
        conflicting_later = _annual(2022, 120, 110, total_debt_with_leases=21,
                                    current_debt_with_leases=4, noncurrent_debt=21,
                                    finance_leases_noncurrent=5)
        history = incremental_roic((earlier, _annual(2021, 110, 105), conflicting_later), .25)
        self.assertIsNone(history.windows[0].delta_capital)

    def test_company_specific_returns_flow_to_annual_reverse_and_quarterly_fcff(self):
        app = AppTest.from_file(str(Path(__file__).resolve().parents[1] / "app.py"), default_timeout=30).run()
        next(item for item in app.radio if item.label == "Метод оценки").set_value("От стоимости бизнеса (FCFF)").run()
        next(item for item in app.checkbox
             if item.label == "Связать долгосрочный рост с реинвестициями").set_value(True).run()
        next(item for item in app.checkbox if item.label == "Рассчитать квартальный сценарий").set_value(True).run()

        def value(label):
            raw = next(item.value for item in app.metric if item.label.startswith(label))
            return float(raw.replace(",", ""))

        annual_before = value("Оценка, $ млрд")
        quarterly_before = value("Квартальная оценка, $ млрд")
        reverse_before = value("Поток года 5 при заданной капитализации")
        app.selectbox(key="fin_terminal_roic_choice_MSFT").set_value("Медиана SEC").run()
        self.assertFalse(app.exception)
        self.assertGreater(value("Оценка, $ млрд"), annual_before)
        self.assertGreater(value("Квартальная оценка, $ млрд"), quarterly_before)
        self.assertAlmostEqual(value("Оценка, $ млрд") - annual_before,
                               value("Квартальная оценка, $ млрд") - quarterly_before, delta=.02)
        self.assertLess(value("Поток года 5 при заданной капитализации"), reverse_before)

    def test_target_negative_median_is_excluded_and_manual_assumption_persists(self):
        app = AppTest.from_file(str(Path(__file__).resolve().parents[1] / "app.py"), default_timeout=30).run()
        app.selectbox(key="fin_demo_group").set_value("Розничная торговля").run()
        app.selectbox(key="fin_demo_company_Розничная торговля").set_value("TGT").run()
        next(item for item in app.radio if item.label == "Метод оценки").set_value("От стоимости бизнеса (FCFF)").run()
        next(item for item in app.checkbox
             if item.label == "Связать долгосрочный рост с реинвестициями").set_value(True).run()
        app.number_input(key="fin_terminal_return_TGT_True").set_value(14).run()
        app.selectbox(key="fin_terminal_roic_choice_TGT").set_value("Медиана SEC").run()
        self.assertFalse(app.exception)
        self.assertTrue(any("Терминальный ROIC -30.1%" in warning.value for warning in app.warning))
        self.assertFalse(any(item.label == "Оценка, $ млрд" for item in app.metric))
        app.selectbox(key="fin_terminal_roic_choice_TGT").set_value("Ручной ввод").run()
        self.assertEqual(app.number_input(key="fin_terminal_return_TGT_True").value, 14)
        self.assertTrue(any(item.label == "Оценка, $ млрд" for item in app.metric))
