import os
from pathlib import Path
import unittest
from unittest.mock import Mock, patch

import pandas as pd
from streamlit.testing.v1 import AppTest


class MarketHistoryTests(unittest.TestCase):
    def test_alpaca_is_offered_when_configured_without_requesting_data(self):
        env = {'APCA_API_KEY_ID': 'fixture-id', 'APCA_API_SECRET_KEY': 'fixture-secret'}
        with (patch.dict(os.environ, env),
              patch('requests.get', side_effect=AssertionError('Сеть без действия пользователя')) as get):
            app = AppTest.from_file(str(Path(__file__).resolve().parents[1] / 'app.py'), default_timeout=30).run()
            self.assertFalse(app.exception)
            self.assertIn('Alpaca', app.radio(key='fin_forecast_source_MSFT').options)
            self.assertIn('Alpaca', app.radio(key='fin_risk_source_True').options)
            get.assert_not_called()

    def test_alpaca_pages_use_adjusted_bars_and_preserve_exchange_dates(self):
        from research.market_history import fetch_alpaca_history

        expected_dates = pd.DatetimeIndex(['2026-12-07', '2026-12-08'])
        msft = [{'t': f'{day.date()}T05:00:00Z', 'c': price}
                for day, price in zip(expected_dates, [100, 103])]
        spy = [{'t': f'{day.date()}T05:00:00Z', 'c': price}
               for day, price in zip(expected_dates, [600, 603])]
        replies = [Mock(status_code=200), Mock(status_code=200)]
        replies[0].json.return_value = {'bars': {'MSFT': msft}, 'next_page_token': 'fixture-page'}
        replies[1].json.return_value = {'bars': {'SPY': spy}, 'next_page_token': None}
        with patch.dict(os.environ, {'APCA_API_KEY_ID': 'fixture-id', 'APCA_API_SECRET_KEY': 'fixture-secret',
                                     'ALPACA_STOCK_FEED': 'sip'}):
            with patch('requests.get', side_effect=replies) as get:
                closes, benchmark = fetch_alpaca_history(('MSFT', 'SPY'), expected_dates[-1], 1)
        self.assertEqual(list(closes), [100, 103])
        self.assertEqual(list(benchmark), [600, 603])
        self.assertTrue(closes.index.equals(expected_dates))
        params = get.call_args_list[0].kwargs['params']
        self.assertEqual((params['adjustment'], params['feed'], params['currency']), ('split,dividend', 'sip', 'USD'))
        self.assertEqual(get.call_args_list[1].kwargs['params']['page_token'], 'fixture-page')
        self.assertEqual(params['end'], '2026-12-08T21:00:00+00:00')
        self.assertFalse(get.call_args.kwargs['allow_redirects'])

    def test_incomplete_or_stale_history_switches_providers_for_both_series(self):
        from research.market_history import choose_market_history

        cutoff = pd.Timestamp('2026-12-08')
        dates = pd.DatetimeIndex(['2026-12-03', '2026-12-04', '2026-12-07', '2026-12-08'])
        stock = pd.Series([50, 51, 52, 53], index=dates)
        spy = pd.Series([600, 601, 602, 603], index=dates)
        for invalid in [(stock, spy.iloc[:-1]), (stock.drop(dates[1]), spy)]:
            with self.subTest(dates=invalid[0].index):
                result = choose_market_history((('Yahoo', lambda: invalid),
                                                ('Alpaca IEX', lambda: (stock * 2, spy * 2))), cutoff, 2)
                self.assertEqual(result.history.source, 'Alpaca IEX')
                self.assertEqual(result.history.through, cutoff)
                self.assertEqual(result.history.prices[0].iloc[0], 100)
                self.assertEqual(result.history.prices[1].iloc[0], 1200)

    def test_comparison_uses_overlapping_daily_returns_and_waits_for_explicit_request(self):
        from research.market_history import choose_market_history

        dates = pd.DatetimeIndex(['2026-12-03', '2026-12-04', '2026-12-07', '2026-12-08'])
        yahoo = Mock(return_value=(pd.Series([100, 100, 100, 100], index=dates),))
        alpaca = Mock(return_value=(pd.Series([50, 55, 55, 55], index=dates),))
        sources = (('Yahoo', yahoo), ('Alpaca IEX', alpaca))
        first = choose_market_history(sources, dates[-1], 2)
        alpaca.assert_not_called()
        self.assertFalse(first.differences)
        result = choose_market_history(sources, dates[-1], 2, compare=True)
        difference, = result.differences
        self.assertEqual(difference.count, 3)
        self.assertAlmostEqual(difference.max_absolute, .1)
        self.assertAlmostEqual(difference.mean_absolute, .1 / 3)
        self.assertEqual(result.history.source, 'Yahoo')

    def test_risk_falls_back_when_recent_yahoo_stock_and_spy_have_low_overlap(self):
        import exchange_calendars as xcals

        cutoff = pd.Timestamp('2026-12-08')
        calendar = xcals.get_calendar('XNYS', start='2025-12-01', end='2026-12-15')
        dates = calendar.sessions_in_range('2025-12-08', cutoff)
        asset = pd.Series(range(100, 100 + len(dates)), index=dates, dtype=float)
        benchmark = asset * 2
        payloads = {
            symbol: {'dates': series.index.tolist(), 'close': series.tolist()}
            for symbol, series in [('MSFT', asset.iloc[-40:]), ('SPY', benchmark)]
        }
        env = {'APCA_API_KEY_ID': 'fixture-id', 'APCA_API_SECRET_KEY': 'fixture-secret',
               'ALPACA_STOCK_FEED': 'iex'}
        with (patch.dict(os.environ, env),
              patch('research.forecast.last_completed_session', return_value=cutoff),
              patch('ui.research.get_profile', return_value={'currency': 'USD'}),
              patch('ui.research.get_price_stats', side_effect=payloads.__getitem__),
              patch('ui.forecast_views.fetch_alpaca_history', return_value=(asset, benchmark)) as backup):
            app = AppTest.from_file(str(Path(__file__).resolve().parents[1] / 'app.py'), default_timeout=30).run()
            app.radio(key='fin_risk_source_True').set_value('Yahoo Finance').run()
            app.button(key='fin_quote_btn_MSFT').click().run()
            self.assertFalse(app.exception)
            backup.assert_called_once()
            self.assertTrue(any('Источник закрытий — Alpaca IEX' in note.value for note in app.caption))
            self.assertTrue(any('Бета к бенчмарку' in table.value.columns for table in app.dataframe))

    def test_prefer_full_fresh_history_but_keep_a_short_eligible_choice(self):
        import exchange_calendars as xcals
        from research.market_history import choose_market_history

        cutoff = pd.Timestamp('2026-12-08')
        dates = xcals.get_calendar('XNYS', start='2021-12-01', end='2026-12-15').sessions_in_range(
            '2021-12-08', cutoff,
        )
        full = pd.Series(100.0, index=dates)
        short = full.iloc[-800:]
        fresh = ('Yahoo', lambda: (short,))
        for alternative, expected in (
                (('Alpaca IEX', lambda: (full,)), 'Alpaca IEX'),
                (('Alpaca IEX', lambda: (full.iloc[:-1],)), 'Yahoo')):
            with self.subTest(expected=expected):
                result = choose_market_history((fresh, alternative), cutoff, 720, lookback_months=60)
                self.assertEqual(result.history.source, expected)
                if expected == 'Yahoo':
                    self.assertEqual(result.history.started, short.index[0])
                    self.assertFalse(result.history.covers(60))
        result = choose_market_history((fresh,), cutoff, 720, lookback_months=60)
        self.assertEqual(result.history.started, short.index[0])
        self.assertTrue(any(f'{short.index[0]:%d.%m.%Y}' in note for note in result.notes))

    def test_forecast_recovers_legacy_yahoo_state_with_actual_short_range(self):
        import exchange_calendars as xcals

        cutoff = pd.Timestamp('2026-12-08')
        sessions = xcals.get_calendar('XNYS', start='2022-01-03', end='2026-12-15').sessions
        dates = sessions[sessions <= cutoff][-800:]
        closes = pd.Series(range(100, 100 + len(dates)), index=dates, dtype=float)
        app = AppTest.from_file(str(Path(__file__).resolve().parents[1] / 'app.py'), default_timeout=30)
        app.session_state['fin_forecast_data_MSFT'] = closes
        with (patch('ui.forecast_views.last_completed_session', return_value=cutoff),
              patch('ui.forecast_views.fetch_forecast_prices') as forecast):
            app.run()
            forecast.assert_not_called()
        self.assertFalse(app.exception)
        self.assertTrue(any('Покрытие на тесте' in metric.label for metric in app.metric))
        self.assertTrue(any(f'{dates[0]:%d.%m.%Y}' in warning.value for warning in app.warning))
