from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch
from zoneinfo import ZoneInfo

from exchange_calendars import get_calendar
import numpy as np
import pandas as pd
from streamlit.testing.v1 import AppTest

from research.filings import DEMO_GROUPS, load_demo


APP = Path(__file__).resolve().parents[1] / 'app.py'


def metric(app, label):
    return next(item.value for item in app.metric if item.label == label)


def number_in_metric(app, label):
    return float(metric(app, label).replace(',', ''))


def sample_history():
    closes = np.exp(np.random.default_rng(42).normal(.0004, .015, 800).cumsum()) * 100
    sessions = get_calendar('XNYS', start='2022-01-01', end='2026-12-07').sessions
    return pd.Series(closes, index=sessions[-len(closes):])


class EquityJourneyTests(unittest.TestCase):
    def start(self):
        app = AppTest.from_file(str(APP), default_timeout=30).run()
        self.assertFalse(app.exception)
        return app

    def test_company_to_valuation_balance_and_project_without_network(self):
        with patch('socket.create_connection', side_effect=AssertionError('Демо запрашивает сеть')):
            app = self.start()
            self.assertTrue({'Прогноз доходности', 'Мнения аналитиков'}.issubset({tab.label for tab in app.tabs}))
            for group, tickers in DEMO_GROUPS.items():
                app.selectbox(key='fin_demo_group').select(group).run()
                for ticker in tickers:
                    with self.subTest(ticker=ticker):
                        app.selectbox(key=f'fin_demo_company_{group}').select(ticker).run()
                        self.assertFalse(app.exception)
                        self.assertNotEqual(metric(app, 'Оценка, $ млрд'), '—')
                        self.assertTrue(any(heading.value == 'Инвестиционный тезис' for heading in app.subheader))
                        self.assertNotEqual(metric(app, 'Отчётный долг, $ млрд'), '—')
                        self.assertNotEqual(metric(app, 'NPV, млрд USD'), '—')

            app.selectbox(key='fin_demo_group').select('ПО и облака').run()
            app.selectbox(key='fin_demo_company_ПО и облака').select('MSFT').run()
            threshold = number_in_metric(app, 'Порог капитализации, $ млрд')
            app.slider(key='fin_safety_margin_True_MSFT').set_value(40).run()
            self.assertAlmostEqual(number_in_metric(app, 'Порог капитализации, $ млрд'), threshold * .8, places=1)

            app.selectbox(key='fin_demo_company_ПО и облака').select('ORCL').run()
            method = next(item for item in app.radio if item.label == 'Метод оценки')
            method.set_value('От стоимости бизнеса (FCFF)').run()
            value = number_in_metric(app, 'Оценка, $ млрд')
            debt = app.number_input(key='fin_fcff_debt_ORCL')
            debt.set_value(debt.value + 10).run()
            self.assertAlmostEqual(number_in_metric(app, 'Оценка, $ млрд'), value - 10, places=1)
            before = number_in_metric(app, 'NPV, млрд USD')
            next(item for item in app.slider if item.label == 'Целевая загрузка').set_value(90).run()
            self.assertGreater(number_in_metric(app, 'NPV, млрд USD'), before)
            self.assertFalse(app.exception)

    def test_market_and_analyst_sources_can_fail_and_recover(self):
        work = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.dict('os.environ', {'FINSIGHT_ANALYST_DB': str(work / 'analysts.sqlite3')}))
        app = self.start()
        unavailable = Mock()
        unavailable.get_recommendations.side_effect = TimeoutError
        unavailable.get_upgrades_downgrades.side_effect = TimeoutError
        unavailable.get_analyst_price_targets.side_effect = TimeoutError
        broker = Mock()
        broker.get_recommendations.return_value = pd.DataFrame([
            {'period': '0m', 'strongBuy': 1, 'buy': 2, 'hold': 3, 'sell': 4, 'strongSell': 5}
        ])
        broker.get_upgrades_downgrades.return_value = pd.DataFrame(
            {'Firm': ['Broker for test'], 'ToGrade': ['Hold'], 'Action': ['init']}, index=['2025-01-03']
        )
        broker.get_analyst_price_targets.return_value = {'low': 90, 'median': 100, 'high': 110}
        broker.fast_info = {'currency': 'USD'}

        with patch('yfinance.Ticker', side_effect=[unavailable, broker]):
            app.button(key='fin_analysts_MSFT').click().run()
            self.assertTrue(any('распределение рекомендаций недоступно' in item.value.lower() for item in app.info))
            app.button(key='fin_analysts_MSFT').click().run()
            self.assertEqual(metric(app, 'Медианная цель'), '100.00')
            actions = next(table.value for table in app.dataframe if 'Фирма' in table.value.columns)
            self.assertEqual(actions.iloc[0]['Дата'], '2025-01-03')
            self.assertEqual(actions.iloc[0]['Фирма'], 'Broker for test')

        with patch('ui.forecast_views.fetch_forecast_prices', side_effect=[TimeoutError, sample_history()]):
            app.button(key='fin_forecast_download_MSFT').click().run()
            self.assertTrue(any('не вернул историю' in item.value for item in app.warning))
            app.button(key='fin_forecast_download_MSFT').click().run()
            self.assertRegex(metric(app, 'Покрытие на тесте'), r'^\d+ из 9$')
            app.select_slider(key='fin_forecast_horizon_MSFT').set_value(5).run()
            self.assertRegex(metric(app, 'Покрытие на тесте'), r'^\d+ из 39$')
        self.assertFalse(app.exception)

    def test_forecast_rejects_csv_until_session_is_available_and_recovers(self):
        app = self.start()
        app.radio(key='fin_forecast_source_MSFT').set_value('Загрузить CSV').run()
        uploader = app.file_uploader(key='fin_forecast_csv_MSFT')
        uploader.set_value(('quotes.csv', b'date,close\n2026-12-01,abc\n', 'text/csv')).run()
        self.assertTrue(any('Ошибка CSV' in item.value for item in app.error))
        csv = sample_history().rename('close').to_csv(index_label='date', date_format='%Y-%m-%d').encode()
        before_cutoff = datetime(2026, 12, 7, 16, 14, tzinfo=ZoneInfo('America/New_York'))
        with patch('ui.forecast_views.datetime') as clock:
            clock.now.return_value = before_cutoff
            uploader = app.file_uploader(key='fin_forecast_csv_MSFT')
            uploader.set_value(('quotes.csv', csv, 'text/csv')).run()
            self.assertFalse(app.exception)
            self.assertTrue(any('последней завершённой сессии NYSE' in item.value for item in app.error))
            self.assertFalse(any(item.label == 'Покрытие на тесте' for item in app.metric))

            clock.now.return_value = before_cutoff + timedelta(minutes=1)
            app.run()
        self.assertFalse(app.exception)
        self.assertFalse(app.error)
        self.assertRegex(metric(app, 'Покрытие на тесте'), r'^\d+ из 9$')

    def test_stale_yahoo_capitalization_requires_manual_comparison(self):
        report = load_demo()['MSFT']
        eight_days_ago = datetime.now(timezone.utc) - timedelta(days=8)
        payload = {'market_cap': 500e9, 'currency': 'USD', 'price_time': eight_days_ago.timestamp()}
        with (
                patch.dict('os.environ', {'EDGAR_IDENTITY': 'FinSight Test test@example.com'}),
                patch('ui.research.load_live', return_value=report),
                patch('ui.research.get_profile', return_value=payload),
        ):
            app = self.start()
            next(item for item in app.radio if item.label == 'Режим данных').set_value('Отчётность SEC').run()
            next(item for item in app.text_input if item.label == 'Тикер США').input('MSFT')
            next(item for item in app.button if item.label == 'Загрузить отчётность').click().run()
            app.checkbox(key='fin_dcf_confirm_MSFT').set_value(True).run()
            self.assertTrue(any('Ручной ввод' in item.value for item in app.warning))
            self.assertEqual(metric(app, 'Скидка к базовой оценке'), '—')
            app.radio(key='fin_cap_source_MSFT').set_value('Ручной ввод').run()
            app.number_input(key='fin_cap_False_MSFT').set_value(500.0).run()
            self.assertNotEqual(metric(app, 'Скидка к базовой оценке'), '—')
            self.assertFalse(app.exception)
