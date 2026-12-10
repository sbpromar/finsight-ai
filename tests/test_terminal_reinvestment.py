from pathlib import Path
import unittest

from streamlit.testing.v1 import AppTest

from research.quarterly import QuarterlyAssumptions, QuarterlyBase, QuarterlyValuation, evaluate_quarterly
from research.valuation import funded_equity_dcf, recovery_dcf, solve_valuation_input, stable_cash_flow


class TerminalReinvestmentTests(unittest.TestCase):
    def test_growth_requires_reinvesting_out_of_year_six_earnings(self):
        stable = stable_cash_flow(100, .03, .15)
        self.assertAlmostEqual(stable.earnings, 103)
        self.assertAlmostEqual(stable.reinvestment_rate, .20)
        self.assertAlmostEqual(stable.reinvestment, 20.60)
        self.assertAlmostEqual(stable.cash_flow, 82.40)
        self.assertEqual(stable_cash_flow(100, 0, .15).cash_flow, 100)

        for growth, incremental_return in [(.03, .03), (.03, 0), (-.01, .15), (float("nan"), .15)]:
            with self.subTest(growth=growth, incremental_return=incremental_return):
                with self.assertRaises(ValueError):
                    stable_cash_flow(100, growth, incremental_return)

    def test_only_the_discounted_terminal_cash_flow_changes(self):
        discount_factor = (1.1 * 1.02) ** 5
        for model, base_cash_flow, parameter, old_year_five in [
            (recovery_dcf, -20, 50, 50),
            (funded_equity_dcf, 50, 0, 50),
        ]:
            with self.subTest(model=model.__name__):
                old = model(base_cash_flow, parameter, .10, .03, 4, .02)
                new = model(base_cash_flow, parameter, .10, .03, 4, .02, terminal_flow=82.4)
                self.assertAlmostEqual(new.amount - old.amount, (82.4 - old_year_five * 1.03) / (.07 * discount_factor))
                self.assertAlmostEqual(new.amount * new.terminal_weight, 82.4 / (.07 * discount_factor))

    def test_reverse_solution_keeps_stable_year_assumptions(self):
        def evaluate(year_five_flow):
            return recovery_dcf(-20, year_five_flow, .10, .03, terminal_flow=82.4).amount

        self.assertAlmostEqual(solve_valuation_input(evaluate(50), evaluate, 1, 100), 50)

    def test_quarterly_terminal_change_preserves_twenty_forecast_cash_flows(self):
        base = QuarterlyBase(500, .20, 0, .08)
        assumptions = QuarterlyAssumptions(4, .05, .20, .08)
        legacy = evaluate_quarterly(base, assumptions, QuarterlyValuation(.10, .03, 50))
        linked = evaluate_quarterly(base, assumptions, QuarterlyValuation(.10, .03, 50, terminal_flow=82.4))

        self.assertEqual(linked.cash_flows, legacy.cash_flows)
        self.assertEqual(len(linked.cash_flows), 20)
        self.assertAlmostEqual(linked.terminal_value, 82.4 / (.07 * 1.1 ** 5))
        self.assertAlmostEqual(linked.equity_value - legacy.equity_value, linked.terminal_value - legacy.terminal_value)

    def test_ui_links_annual_and_quarterly_results(self):
        app = AppTest.from_file(str(Path(__file__).resolve().parents[1] / "app.py"), default_timeout=30).run()
        next(box for box in app.checkbox if box.label == "Рассчитать квартальный сценарий").set_value(True).run()
        before = next(metric.value for metric in app.metric if metric.label == "Оценка, $ млрд")
        next(box for box in app.checkbox if box.label == "Связать долгосрочный рост с реинвестициями").set_value(True).run()
        self.assertFalse(app.exception)
        after = next(metric.value for metric in app.metric if metric.label == "Оценка, $ млрд")
        self.assertNotEqual(before, after)
        self.assertTrue(any(metric.label == "Свободный поток года 6, $ млрд" for metric in app.metric))
        self.assertTrue(any(metric.label == "Квартальная оценка, $ млрд" for metric in app.metric))
