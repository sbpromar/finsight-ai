from datetime import datetime
import unittest
from unittest.mock import patch
from zoneinfo import ZoneInfo

import exchange_calendars as xcals
import numpy as np
import pandas as pd

from research.forecast import evaluate_forecast, last_completed_session, read_forecast_csv


def history(size=800):
    rng = np.random.default_rng(42)
    log_closes = np.log(100) + rng.normal(0.0004, 0.015, size).cumsum()
    calendar = xcals.get_calendar("XNYS", start="2021-01-01", end="2025-01-10")
    dates = calendar.sessions[calendar.sessions >= pd.Timestamp("2021-01-04")][:size]
    return pd.Series(np.exp(log_closes), index=dates)


class ForecastTests(unittest.TestCase):
    def test_baseline_and_final_metrics_use_actual_nonoverlapping_returns(self):
        closes = history()
        report = evaluate_forecast(closes, 20)
        last_quarter = len(closes) * 3 // 4
        starts = np.arange(last_quarter, len(closes) - 20, 20)
        returns = closes.iloc[starts + 20].to_numpy() / closes.iloc[starts].to_numpy() - 1
        baseline = next(row for row in report.metrics if row.model == 'baseline')
        self.assertAlmostEqual(baseline.test_mae, float(np.abs(returns).mean()))
        self.assertEqual(report.observations, len(starts))
        self.assertEqual(report.test_start, closes.index[starts[0]])
        self.assertEqual(report.test_end, closes.index[starts[-1] + 20])
        self.assertLessEqual(report.lower, report.point)
        self.assertLessEqual(report.point, report.upper)
        self.assertEqual(report.horizon, 20)

    def test_holdout_changes_do_not_change_pretest_selection_or_calibration(self):
        closes = history()
        original = evaluate_forecast(closes, 5)
        changed = closes.copy()
        changed.iloc[len(changed) * 3 // 4:] *= np.linspace(1.0, 3.0, len(changed) // 4)
        altered = evaluate_forecast(changed, 5)
        self.assertEqual(original.selected_model, altered.selected_model)
        for before, after in zip(original.metrics, altered.metrics):
            self.assertEqual(before.validation_mae, after.validation_mae)
            self.assertEqual(before.calibration_radius, after.calibration_radius)
        self.assertNotEqual(original.metrics[0].test_mae, altered.metrics[0].test_mae)

    def test_selected_model_remains_visible_after_holdout_fallback(self):
        closes = history()
        test_start = len(closes) * 3 // 4
        log_returns = np.r_[np.full(test_start, .005), np.full(len(closes) - test_start, -.005)]
        closes[:] = 100 * np.exp(np.cumsum(log_returns))
        forecast = evaluate_forecast(closes, 5)
        self.assertIn(forecast.selected_model, {"ridge", "boosting"})
        self.assertEqual(forecast.display_model, "baseline")
        self.assertEqual(forecast.point, 0)
        self.assertGreater(float(forecast.test_results["Оценка"].iloc[0]), 0)

    def test_invalid_or_short_quotes_are_rejected(self):
        with self.assertRaisesRegex(ValueError, '720'):
            evaluate_forecast(history(100), 5)
        series = history()
        series.iloc[80] = np.nan
        with self.assertRaisesRegex(ValueError, 'положительн'):
            evaluate_forecast(series, 5)

    def test_weekly_prices_do_not_pass_as_daily(self):
        closes = history()
        closes.index = pd.date_range('2009-01-02', periods=len(closes), freq='W-FRI')
        with self.assertRaisesRegex(ValueError, 'дневн'):
            evaluate_forecast(closes, 5)

    def test_single_missing_session_and_unexpected_holiday_are_rejected(self):
        closes = history()
        with self.assertRaisesRegex(ValueError, '12.09.2022'):
            evaluate_forecast(closes.drop(pd.Timestamp('2022-09-12')), 20)
        closes.loc['2022-07-04'] = 123
        with self.assertRaisesRegex(ValueError, '04.07.2022'):
            evaluate_forecast(closes, 5)

    def test_uploaded_closes_are_sorted_and_daily(self):
        parsed = read_forecast_csv(b'date,asset\n2026-03-03,101\n2026-03-02,100\n')
        self.assertEqual(list(parsed), [100, 101])
        self.assertEqual(parsed.index[0], pd.Timestamp('2026-03-02'))
        with self.assertRaisesRegex(ValueError, 'однократно'):
            read_forecast_csv(b'date,close\n2026-03-02,100\n2026-03-02,101\n')
        with self.assertRaisesRegex(ValueError, 'YYYY-MM-DD'):
            read_forecast_csv(b'date,close\n03/02/2026,100\n')

    def test_yahoo_omits_todays_closing_price_until_1615_eastern(self):
        from ui.forecast_views import _fetch_yahoo, fetch_forecast_prices

        eastern = ZoneInfo('America/New_York')
        dates = pd.DatetimeIndex(['2026-12-07', '2026-12-08'], tz=eastern)
        quotes = pd.DataFrame({'Close': [100.0, 110.0]}, index=dates)
        _fetch_yahoo.clear()
        with patch('ui.forecast_views.yf.Ticker') as ticker:
            ticker.return_value.history.return_value = quotes
            with patch('ui.forecast_views.datetime') as clock:
                clock.now.return_value = datetime(2026, 12, 8, 15, 44, tzinfo=eastern)
                self.assertEqual(fetch_forecast_prices('ORCL').tolist(), [100.0])
                self.assertEqual(ticker.return_value.history.call_args.kwargs["end"], "2026-12-08")
                clock.now.return_value = datetime(2026, 12, 8, 16, 16, tzinfo=eastern)
                self.assertEqual(fetch_forecast_prices('ORCL').tolist(), [100.0, 110.0])
                self.assertEqual(ticker.return_value.history.call_args.kwargs["end"], "2026-12-09")
        _fetch_yahoo.clear()

    def test_holiday_and_early_close_follow_nyse_calendar(self):
        eastern = ZoneInfo('America/New_York')
        self.assertEqual(last_completed_session(datetime(2026, 11, 26, 17, tzinfo=eastern)),
                         pd.Timestamp('2026-11-25'))
        self.assertEqual(last_completed_session(datetime(2026, 11, 27, 13, 14, tzinfo=eastern)),
                         pd.Timestamp('2026-11-25'))
        self.assertEqual(last_completed_session(datetime(2026, 11, 27, 13, 15, tzinfo=eastern)),
                         pd.Timestamp('2026-11-27'))


if __name__ == '__main__':
    unittest.main()
