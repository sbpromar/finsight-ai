from dataclasses import dataclass
from datetime import date
from pathlib import Path
import unittest
from unittest.mock import patch

from streamlit.testing.v1 import AppTest

from research.filings import FiscalPeriod
from research.quarterly import QuarterlyAssumptions, QuarterlyValuation, evaluate_quarterly, quarterly_base


@dataclass(frozen=True)
class _Quarter:
    end: date
    filed: date
    accession: str
    fiscal_quarter: int
    values: dict
    source_accessions: tuple = ()


def history():
    return tuple(
        _Quarter(date(year, month, day), date(year + (quarter == 4), month % 12 + 1, 25),
                 f'0000000000-{year % 100:02d}-{quarter:06d}', quarter,
                 {'revenue': revenue, 'operating_income': .2 * revenue, 'cfo': .3 * revenue,
                  'capex': .1 * revenue})
        for year in (2025, 2024)
        for quarter, month, day, revenue in reversed(((1, 3, 31, 60), (2, 6, 30, 80),
                                                        (3, 9, 30, 100), (4, 12, 31, 160)))
    )


class ActualQuarterJourneyTests(unittest.TestCase):
    def test_selects_sec_quarters_and_compares_against_neutral_dcf(self):
        app = AppTest.from_file(str(Path(__file__).resolve().parents[1] / 'app.py'), default_timeout=30).run()
        report_key = 'fin_demo_company_ПО и облака'
        self.assertIn('MSFT', app.selectbox(key=report_key).options)
        next(box for box in app.checkbox if box.label == 'Рассчитать квартальный сценарий').set_value(True).run()
        self.assertIn('Основа квартального расчёта', [item.label for item in app.radio])

    def test_historical_quarters_change_near_cash_but_preserve_year_five_and_fiscal_run_rate(self):
        from research.quarter_dcf_inputs import with_actual_seasonality

        period = FiscalPeriod(date(2025, 12, 31), date(2026, 1, 25), 'test',
                              {'revenue': 400., 'operating_income': 80.})
        base = quarterly_base(period, 80., 40.)
        seasonal = with_actual_seasonality(base, history(), period.end, as_of=period.filed)
        self.assertIsNotNone(seasonal)
        assumptions = QuarterlyAssumptions(4, 0, .2, .1)
        valuation = QuarterlyValuation(.1, .02, 80.)
        old = evaluate_quarterly(base, assumptions, valuation)
        new = evaluate_quarterly(seasonal, assumptions, valuation)
        self.assertEqual([round(q.revenue) for q in new.operating_quarters], [60, 80, 100, 160])
        self.assertEqual([round(q.cash_flow) for q in new.operating_quarters], [12, 16, 20, 32])
        self.assertEqual(sum(new.cash_flows[16:]), 80.)
        self.assertEqual(round(new.cash_flows[4], 8), 20.)
        self.assertEqual(new.terminal_value, old.terminal_value)
        self.assertLess(new.equity_value, old.equity_value)
        self.assertIsNone(with_actual_seasonality(base, history(), period.end, as_of=date(2026, 1, 24)))
