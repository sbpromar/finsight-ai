"""Contract checks for the local analyst archive and publication adapters."""
from datetime import date, datetime, timedelta, timezone
from importlib.util import find_spec
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from streamlit.testing.v1 import AppTest

from research.investment import AnalystSnapshot, PriceTargets, RatingChange, RatingPeriod


class AnalystHistoryTests(unittest.TestCase):
    def history_module(self):
        self.assertIsNotNone(find_spec('research.analyst_history'), 'Аналитические снимки должны иметь локальный архив')
        from research import analyst_history
        return analyst_history

    def test_archive_uses_observation_time_and_never_overwrites_a_snapshot(self):
        module = self.history_module()
        first = datetime(2026, 8, 21, 21, tzinfo=timezone.utc)
        second = datetime(2026, 8, 24, 21, tzinfo=timezone.utc)
        earlier = module.ConsensusObservation('ORCL', 'Feed A', first, 'price_target', 'USD', 200, 'median')
        later = module.ConsensusObservation('ORCL', 'Feed A', second, 'price_target', 'USD', 220, 'median')
        conflict = module.ConsensusObservation('ORCL', 'Feed A', first, 'price_target', 'USD', 999, 'median')
        future = module.ConsensusObservation('ORCL', 'Feed A', datetime(2026, 9, 1, tzinfo=timezone.utc),
                                              'price_target', 'USD', 250, 'median')
        with tempfile.TemporaryDirectory() as work:
            path = Path(work) / 'archive.sqlite3'
            self.assertEqual(module.save_observations(path, (earlier, later)), 2)
            self.assertEqual(module.save_observations(path, (earlier, later)), 0)
            with self.assertRaises(ValueError):
                module.save_observations(path, (future, conflict))
            cutoff = datetime(2026, 8, 24, 20, tzinfo=timezone.utc)
            self.assertEqual(module.history_as_of(path, 'ORCL', cutoff), (earlier,))
            cutoff = datetime(2026, 9, 10, tzinfo=timezone.utc)
            self.assertEqual(module.history_as_of(path, 'ORCL', cutoff), (later, earlier))
            self.assertEqual(module.history_as_of(path, 'NVDA', cutoff), ())

    def test_csv_requires_provenance_and_comparable_fiscal_period(self):
        module = self.history_module()
        first = 'ORCL,Proprietary data,2026-08-21T17:00:00-04:00,eps,USD,-0.5,mean,2027-05-31,quarter,22\n'
        header = 'ticker,source,observed_at,metric,currency,central,statistic,fiscal_period,period_type,analyst_count\n'
        row, = module.parse_history_csv((header + first).encode(), 'ORCL')
        self.assertEqual(row.observed_at, datetime(2026, 8, 21, 21, tzinfo=timezone.utc))
        self.assertEqual(row.fiscal_period, date(2027, 5, 31))
        self.assertEqual(row.period_type, 'quarter')
        self.assertEqual(row.central, -0.5)
        self.assertEqual(row.analyst_count, 22)
        for malformed in (first.replace('-04:00', ''), first.replace('2027-05-31', ''), first.replace('quarter', ''),
                          first.replace('ORCL', 'MSFT'), first.replace('-0.5', 'Infinity'),
                          first.replace('17:00:00', '17:00')):
            with self.assertRaises(ValueError):
                module.parse_history_csv((header + first + malformed).encode(), 'ORCL')

    def test_fmp_preserves_publication_provenance_and_handles_errors_without_key(self):
        module = self.history_module()
        response = Mock()
        response.status_code = 200
        response.json.return_value = [
            {'symbol': 'ORCL', 'publishedDate': '2026-08-24 15:10:02', 'analystCompany': 'Test Broker',
             'newsURL': 'https://example.com/analyst', 'priceTarget': 220, 'newsTitle': 'Revised target'},
            {'symbol': 'ORCL', 'publishedDate': '2026-08-25T01:00:00.000Z', 'analystCompany': 'Midnight UTC',
             'priceTarget': 221},
            {'symbol': 'MSFT', 'publishedDate': '2026-08-24', 'analystCompany': 'Not Oracle', 'priceTarget': 45},
            {'symbol': 'ORCL', 'publishedDate': '2026-08', 'analystCompany': 'No day', 'priceTarget': 90},
        ]
        fetch = Mock(return_value=response)
        events = module.fetch_fmp_events('ORCL', 'dummy-key-fixture', fetch=fetch)
        self.assertEqual(len(events), 2)
        row = next(item for item in events if item.firm == 'Test Broker')
        self.assertEqual(row.date, date(2026, 8, 24))
        self.assertEqual(row.firm, 'Test Broker')
        self.assertEqual(row.url, 'https://example.com/analyst')
        self.assertEqual(row.target, 220)
        self.assertEqual(module.events_after_filing(events, date(2026, 8, 24), date(2026, 8, 25)), ())
        fetch.side_effect = TimeoutError('secret dummy-key-fixture')
        with self.assertRaises(ValueError) as error:
            module.fetch_fmp_events('ORCL', 'dummy-key-fixture', fetch=fetch)
        self.assertNotIn('dummy-key-fixture', str(error.exception))

    def test_comparison_uses_like_for_like_rows_from_opposite_sides_of_filing(self):
        module = self.history_module()
        filing = date(2026, 8, 24)

        def estimate(ticker, day, value, statistic='mean', period_type='quarter'):
            instant = datetime(2026, 8, day, 21, tzinfo=timezone.utc)
            return module.ConsensusObservation(ticker, 'Feed A', instant, 'eps', 'USD', value, statistic,
                                               date(2027, 5, 31), period_type=period_type)

        latest = estimate('ORCL', 25, 4)
        history = (estimate('ORCL', 21, 3), estimate('ORCL', 24, 999), latest,
                   estimate('ORCL', 23, 8, 'median'), estimate('MSFT', 23, 200),
                   estimate('ORCL', 22, 400, period_type='year'))
        self.assertEqual(module.comparable_changes(history, filing), [(latest, 1)])

    def test_yahoo_count_and_publication_time_are_distinct(self):
        module = self.history_module()
        received = datetime(2026, 8, 21, 21, tzinfo=timezone.utc)
        source = AnalystSnapshot(received, (RatingPeriod('0m', (1, 2, 3, 4, 5)),), (),
                                  PriceTargets('USD', 80, 90, 110, 75))
        observation = module.yahoo_observation('ORCL', source)
        self.assertEqual(observation.observed_at, received)
        self.assertEqual(observation.central, 90)
        self.assertEqual(observation.rating_count, 15)
        self.assertIsNone(observation.analyst_count)
        self.assertIsNone(observation.published_at)

    def test_comparison_can_find_prefiling_snapshot_outside_the_display_limit(self):
        module = self.history_module()
        start = datetime(2026, 8, 23, 21, tzinfo=timezone.utc)
        filing = date(2026, 8, 24)
        lead = module.ConsensusObservation('ORCL', 'Feed A', start, 'price_target', 'USD', 200, 'median')
        # 01:00 UTC is still August 24 in New York and cannot anchor either side.
        same_day = module.ConsensusObservation('ORCL', 'Feed A', datetime(2026, 8, 25, 1, tzinfo=timezone.utc),
                                              'price_target', 'USD', 999, 'median')
        after = tuple(module.ConsensusObservation('ORCL', 'Feed A',
                                                  datetime(2026, 8, 25, 21, tzinfo=timezone.utc) + timedelta(seconds=i),
                                                  'price_target', 'USD', 220 + i, 'median') for i in range(250))
        with tempfile.TemporaryDirectory() as work:
            path = Path(work) / 'archive.sqlite3'
            module.save_observations(path, (lead, same_day, *after))
            self.assertNotIn(lead, module.history_as_of(path, 'ORCL', after[-1].observed_at))
            compare = getattr(module, 'archived_comparable_changes', None)
            self.assertIsNotNone(compare, 'Сравнение должно читать историю за пределами отображаемых строк')
            self.assertEqual(compare(path, 'ORCL', after[-1].observed_at, filing), [(after[-1], 269)])

    def test_analysis_ui_import_is_idempotent_and_respects_the_selected_day(self):
        data = (b'ticker,source,observed_at,metric,currency,central,statistic\n'
                b'ORCL,Feed A,2026-08-21T21:00:00Z,price_target,USD,200,median\n'
                b'ORCL,Feed A,2026-08-24T21:00:00Z,price_target,USD,220,median\n')
        with tempfile.TemporaryDirectory() as work, patch.dict(
                'os.environ', {'FINSIGHT_ANALYST_DB': str(Path(work) / 'archive.sqlite3')}):
            app = AppTest.from_string(
                'from research.filings import load_demo\nfrom ui.investment_views import render_experts\n'
                'render_experts(load_demo()["ORCL"])', default_timeout=30).run()
            app.file_uploader(key='fin_consensus_csv_ORCL').set_value(('consensus.csv', data, 'text/csv')).run()
            app.button(key='fin_consensus_import_ORCL').click().run()
            self.assertTrue(any('2' in item.value for item in app.success))
            app.button(key='fin_consensus_import_ORCL').click().run()
            self.assertTrue(any('0' in item.value for item in app.success))
            app.date_input(key='fin_analyst_as_of_ORCL').set_value(date(2026, 8, 21)).run()
            self.assertFalse(app.exception)
            table = next(item.value for item in app.dataframe if 'Получено / доступно, UTC' in item.value.columns)
            self.assertEqual(table['Центральная оценка'].tolist(), [200.0])

    def test_analysis_ui_hides_present_day_yahoo_snapshot_when_revisiting_a_past_date(self):
        retrieved = AnalystSnapshot(datetime.now(timezone.utc), (RatingPeriod('0m', (1, 2, 3, 4, 5)),),
                                    (RatingChange(date(2026, 8, 20), 'Test Firm', None, 'Hold', 'main'),),
                                    PriceTargets('USD', 80, 90, 110, 75))
        with tempfile.TemporaryDirectory() as work, patch.dict(
                'os.environ', {'FINSIGHT_ANALYST_DB': str(Path(work) / 'archive.sqlite3')}), patch(
                'ui.investment_views.analyst_snapshot', return_value=retrieved), patch('yfinance.Ticker'):
            app = AppTest.from_string(
                'from research.filings import load_demo\nfrom ui.investment_views import render_experts\n'
                'render_experts(load_demo()["ORCL"])', default_timeout=30).run()
            app.button(key='fin_analysts_ORCL').click().run()
            self.assertTrue(any(item.label == 'Медианная цель' for item in app.metric))
            app.date_input(key='fin_analyst_as_of_ORCL').set_value(date(2026, 8, 21)).run()
            self.assertFalse(app.exception)
            self.assertFalse(any(item.label == 'Медианная цель' for item in app.metric))
            self.assertFalse(any('Фирма' in item.value.columns for item in app.dataframe))


if __name__ == '__main__':
    unittest.main()
