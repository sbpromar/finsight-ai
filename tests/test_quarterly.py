from datetime import date
from pathlib import Path
import unittest

from streamlit.testing.v1 import AppTest

from research.filings import FiscalPeriod
from research.quarterly import (QuarterlyAssumptions, QuarterlyValuation, evaluate_quarterly,
                                quarterly_base, required_operating_margin)


class QuarterlyModelTests(unittest.TestCase):
    def setUp(self):
        self.period = FiscalPeriod(date(2025, 12, 31), date(2026, 2, 1), 'test',
                                   {'revenue': 400.0, 'operating_income': 80.0})

    def test_flat_path_timing_and_inverse_under_financing_and_dilution(self):
        base = quarterly_base(self.period, normalized_fcf=40, normalized_capex=60)
        funding = QuarterlyValuation(.10, .02, 40, annual_financing=4, annual_dilution=.02)
        discount = 1.10 * 1.02
        terminal = 40 * 1.02 / (.10 - .02) / discount ** 5
        expected = 11 * sum(discount ** (-quarter / 4) for quarter in range(1, 21)) + terminal
        for horizon in (2, 3, 4):
            with self.subTest(horizon=horizon):
                inputs = QuarterlyAssumptions(horizon, 0, .20, .15)
                result = evaluate_quarterly(base, inputs, funding)
                self.assertEqual(len(result.operating_quarters), horizon)
                self.assertEqual(len(result.cash_flows), 20)
                self.assertAlmostEqual(sum(result.cash_flows[16:]), 40)
                self.assertAlmostEqual(result.operating_quarters[-1].revenue, 100)
                self.assertAlmostEqual(result.operating_quarters[-1].capex, 15)
                self.assertAlmostEqual(result.operating_quarters[-1].cash_flow, 10)
                self.assertAlmostEqual(result.terminal_value, terminal)
                self.assertAlmostEqual(result.equity_value, expected)
                self.assertAlmostEqual(required_operating_margin(base, inputs, funding, expected), .20)
                self.assertIsNone(required_operating_margin(base, inputs, funding, 10_000))

    def test_negative_flow_tapers_to_positive_after_tax_anchor(self):
        base = quarterly_base(self.period, normalized_fcf=-20, normalized_capex=80, operating_tax=.25)
        assumptions = QuarterlyAssumptions(4, 0, .24, .20)
        result = evaluate_quarterly(base, assumptions, QuarterlyValuation(.10, .02, 20, equity_adjustment=-30))
        self.assertAlmostEqual(result.operating_quarters[0].cash_flow, -4.25)
        self.assertAlmostEqual(result.operating_quarters[-1].cash_flow, -2)
        self.assertAlmostEqual(sum(result.cash_flows[16:]), 20)
        self.assertAlmostEqual(result.terminal_value, 255 / 1.1 ** 5)
        comparable = evaluate_quarterly(base, assumptions, QuarterlyValuation(.10, .02, 20))
        self.assertAlmostEqual(comparable.equity_value - result.equity_value, 30)


    def test_sbc_addback_changes_the_tax_threshold_without_changing_reported_margin(self):
        period = FiscalPeriod(date(2025, 12, 31), date(2026, 2, 1), 'test',
                              {'revenue': 400.0, 'operating_income': -12.0})
        base = quarterly_base(period, normalized_fcf=6, normalized_capex=0, operating_tax=.25,
                              sbc_addback=20)
        assumptions = QuarterlyAssumptions(2, 0, -.06, 0)
        result = evaluate_quarterly(base, assumptions, QuarterlyValuation(.10, .02, 20))
        first, second = result.operating_quarters
        self.assertAlmostEqual(first.operating_margin, -.045)
        self.assertAlmostEqual(first.cash_flow, .375)
        self.assertAlmostEqual(second.operating_margin, -.06)
        self.assertAlmostEqual(second.cash_flow, -1.0)


class QuarterlyJourneyTests(unittest.TestCase):
    def test_quarterly_scenario_changes_valuation_without_changing_original_dcf(self):
        app = AppTest.from_file(str(Path(__file__).resolve().parents[1] / 'app.py'), default_timeout=30).run()
        original = next(row.value for row in app.metric if row.label == 'Оценка, $ млрд')
        self.assertIn('Рассчитать квартальный сценарий', [box.label for box in app.checkbox])
        next(box for box in app.checkbox if box.label == 'Рассчитать квартальный сценарий').set_value(True).run()
        before = next(row.value for row in app.metric if row.label == 'Квартальная оценка, $ млрд')
        capex = next(item for item in app.number_input if item.label == 'CapEx / выручка к концу сценария, %')
        capex.set_value(capex.value + 8).run()
        self.assertFalse(app.exception)
        after = next(row.value for row in app.metric if row.label == 'Квартальная оценка, $ млрд')
        self.assertLess(float(after.replace(',', '')), float(before.replace(',', '')))
        self.assertEqual(next(row.value for row in app.metric if row.label == 'Оценка, $ млрд'), original)

        capitalization = next(item for item in app.number_input if item.label == 'Капитализация для сравнения, млрд USD')
        capitalization.set_value(float(after.replace(',', ''))).run()
        inverse_label = 'Операционная маржа для заданной капитализации'
        inverse_before = next(row.value for row in app.metric if row.label == inverse_label)
        self.assertNotEqual(inverse_before, '—')
        table_before = next(row.value for row in app.dataframe if 'FCF до финансирования, $ млрд' in row.value.columns)
        next(radio for radio in app.radio if radio.label == 'Активный квартальный сценарий').set_value('Благоприятный').run()
        inverse_after = next(row.value for row in app.metric if row.label == inverse_label)
        self.assertNotEqual(inverse_after, '—')
        self.assertNotEqual(inverse_before, inverse_after)
        table_after = next(row.value for row in app.dataframe if 'FCF до финансирования, $ млрд' in row.value.columns)
        self.assertNotEqual(table_before.iloc[-1]['FCF до финансирования, $ млрд'],
                            table_after.iloc[-1]['FCF до финансирования, $ млрд'])
        self.assertTrue(any('Поиск маржи от −50% до 80%' in row.value for row in app.caption))
        self.assertTrue(any(f'даёт оценку {after} млрд USD при капитализации {after} млрд USD' in row.value
                            for row in app.caption))

    def test_oracle_recovery_and_firm_valuations_share_the_respective_year_five_assumption(self):
        app = AppTest.from_file(str(Path(__file__).resolve().parents[1] / 'app.py'), default_timeout=30).run()
        app.selectbox(key='fin_demo_company_ПО и облака').select('ORCL').run()
        next(box for box in app.checkbox if box.label == 'Рассчитать квартальный сценарий').set_value(True).run()
        self.assertFalse(app.exception)
        self.assertTrue(any('сценарий восстановления' in row.value for row in app.info))
        next(item for item in app.select_slider if item.label == 'Кварталов вперёд').set_value(2).run()
        cash_flows = next(row.value for row in app.dataframe if 'FCF до финансирования, $ млрд' in row.value.columns)
        self.assertEqual(list(cash_flows['Период']), ['Квартал 1', 'Квартал 2'])
        next(radio for radio in app.radio if radio.label == 'Метод оценки').set_value('От стоимости бизнеса (FCFF)').run()
        next(box for box in app.checkbox if box.label == 'Рассчитать квартальный сценарий').set_value(True).run()
        before = next(row.value for row in app.metric if row.label == 'Квартальная оценка, $ млрд')
        debt = app.number_input(key='fin_fcff_debt_ORCL')
        debt.set_value(debt.value + 10).run()
        self.assertFalse(app.exception)
        after = next(row.value for row in app.metric if row.label == 'Квартальная оценка, $ млрд')
        self.assertAlmostEqual(float(before.replace(',', '')) - float(after.replace(',', '')), 10.00)
