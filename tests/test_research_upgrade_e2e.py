from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from exchange_calendars import get_calendar
import numpy as np
import pandas as pd
from streamlit.testing.v1 import AppTest

from scripts.benchmark_risk import assess_panel, load_prices


APP = Path(__file__).resolve().parents[1] / 'app.py'


class ResearchUpgradeJourneyTests(unittest.TestCase):
    def test_oracle_report_context_from_archived_consensus_to_quarterly_dcf(self):
        work = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.dict('os.environ', {'FINSIGHT_ANALYST_DB': str(work / 'analysts.sqlite3')}))
        network = self.enterContext(patch('requests.sessions.Session.request', side_effect=AssertionError('Сетевой запрос')))
        app = AppTest.from_file(str(APP), default_timeout=30).run()
        app.selectbox(key='fin_demo_company_ПО и облака').select('ORCL').run()
        filed = app.selectbox(key='fin_filing_revisions_ORCL').value.filed
        before, after = filed - timedelta(days=1), filed + timedelta(days=1)
        csv = ('ticker,source,observed_at,metric,currency,central,statistic,fiscal_period,period_type\n'
               f'ORCL,Test provider,{before}T20:00:00Z,eps,USD,3,mean,2027-05-31,year\n'
               f'ORCL,Test provider,{after}T20:00:00Z,eps,USD,4,mean,2027-05-31,year\n').encode()
        app.file_uploader(key='fin_consensus_csv_ORCL').set_value(('consensus.csv', csv, 'text/csv')).run()
        app.button(key='fin_consensus_import_ORCL').click().run()
        app.date_input(key='fin_analyst_as_of_ORCL').set_value(after).run()
        app.checkbox(key='fin_consensus_across_filing_ORCL').set_value(True).run()
        changes = next(row.value for row in app.dataframe if 'Изменение' in row.value.columns)
        self.assertEqual(changes['Изменение'].tolist(), [1.0])

        next(box for box in app.checkbox if box.label == 'Рассчитать квартальный сценарий').set_value(True).run()
        next(slider for slider in app.select_slider if slider.label == 'Кварталов вперёд').set_value(2).run()
        quarters = next(row.value for row in app.dataframe if 'FCF до финансирования, $ млрд' in row.value.columns)
        self.assertEqual(quarters['Период'].tolist(), ['Квартал 1', 'Квартал 2'])
        self.assertTrue(any(row.label == 'Квартальная оценка, $ млрд' and row.value != '—' for row in app.metric))
        self.assertFalse(app.exception)
        network.assert_not_called()

    def test_benchmark_uses_complete_five_year_windows_and_reports_missing_boundaries(self):
        work = Path(self.enterContext(TemporaryDirectory()))
        sessions = get_calendar('XNYS', start='2021-12-06', end='2026-12-07').sessions
        cutoff = pd.Timestamp('2026-12-05')
        prices = 100 * np.exp(np.random.default_rng(42).normal(.0004, .015, len(sessions)).cumsum())
        input_path = work / 'closes.csv'
        frame = pd.DataFrame({'MSFT': prices, 'ORCL': prices, 'AMD': prices}, index=sessions)
        frame.loc['2026-12-04', 'ORCL'] = np.nan
        frame.loc['2021-12-06', 'AMD'] = np.nan
        frame.to_csv(input_path, index_label='date', date_format='%Y-%m-%d')
        report = assess_panel(load_prices(input_path), [cutoff.date()])
        self.assertEqual([row['ticker'] for row in report['observations']], ['MSFT', 'MSFT'])
        self.assertTrue(all(row['test_end'] <= '2026-12-04' for row in report['observations']))
        self.assertEqual([row['origins'] for row in report['by_horizon']], [62, 15])
        self.assertEqual({row['ticker']: row['reason'] for row in report['excluded']}, {
            'ORCL': 'В ряду нет закрытия за 2026-12-04.',
            'AMD': 'В ряду нет закрытия за 2021-12-06, первую сессию пятилетнего окна.',
        })


if __name__ == '__main__':
    unittest.main()
