import unittest
from datetime import date

from research.filings import Fact, load_demo
from research.quarter_history import select_quarter_history

REVENUE = 'RevenueFromContractWithCustomerExcludingAssessedTax'
OPERATING = 'OperatingIncomeLoss'
CFO = 'NetCashProvidedByUsedInOperatingActivities'
CAPEX = 'PaymentsToAcquirePropertyPlantAndEquipment'


def disclosure(number, start, end, filed, values, form='10-Q'):
    return [Fact(concept, value, date.fromisoformat(start), date.fromisoformat(end), date.fromisoformat(filed),
                 f'0000000001-25-{number:06}', form) for concept, value in values.items()]


class QuarterHistoryTests(unittest.TestCase):
    def test_derives_current_quarters_from_filings_already_available(self):
        q1 = disclosure(1, '2025-01-01', '2025-03-31', '2025-05-01',
                        {REVENUE: 100, OPERATING: 18, CFO: -12, CAPEX: 6})
        q2 = disclosure(2, '2025-01-01', '2025-06-30', '2025-08-01',
                        {REVENUE: 213, OPERATING: 39, CFO: 15, CAPEX: 15})
        q2_direct = disclosure(2, '2025-04-01', '2025-06-30', '2025-08-01', {REVENUE: 113, OPERATING: 21})
        q3 = disclosure(3, '2025-01-01', '2025-09-30', '2025-11-01',
                        {REVENUE: 340, OPERATING: 61, CFO: 33, CAPEX: 24})
        q4 = disclosure(4, '2025-01-01', '2025-12-31', '2026-02-01',
                        {REVENUE: 480, OPERATING: 82, CFO: 72, CAPEX: 37}, '10-K')
        # A comparative restatement alongside the next year's real Q1. It must not rewrite history.
        next_year = disclosure(5, '2026-01-01', '2026-03-31', '2026-05-01', {REVENUE: 160, CFO: 24})
        revised = disclosure(5, '2025-01-01', '2025-03-31', '2026-05-01', {REVENUE: 450, CFO: 888})
        facts = q1 + q2 + q2_direct + q3 + q4 + revised + next_year
        history = select_quarter_history(facts, date(2026, 6, 1))
        self.assertEqual([q.fiscal_quarter for q in history], [1, 4, 3, 2, 1])
        self.assertEqual([q.values['revenue'] for q in history], [160, 140, 127, 113, 100])
        self.assertEqual([q.fcf for q in history], [None, 26, 9, 18, -18])
        self.assertEqual(history[1].source_accessions, ('0000000001-25-000004', '0000000001-25-000003'))
        self.assertEqual(history[1].start, date(2025, 10, 1))
        self.assertEqual(history[1].form, '10-K')
        self.assertEqual(select_quarter_history(facts, date(2025, 7, 1))[0].fiscal_quarter, 1)

    def test_skips_unsafe_ytd_difference_and_preserves_a_long_fourth_quarter(self):
        q3 = disclosure(1, '2024-09-02', '2025-05-11', '2025-06-01',
                        {REVENUE: 350, CFO: 40, 'PaymentsToAcquireProductiveAssets': 10})
        fyear = disclosure(2, '2024-09-02', '2025-09-07', '2025-10-02',
                           {REVENUE: 520, CFO: 80, CAPEX: 25}, '10-K')
        quarter = select_quarter_history(q3 + fyear, date(2025, 12, 1), limit=1)[0]
        self.assertEqual(quarter.fiscal_quarter, 4)
        self.assertEqual(quarter.start, date(2025, 5, 12))
        self.assertEqual(quarter.values, {'revenue': 170, 'cfo': 40})
        self.assertIsNone(quarter.fcf)

    def test_never_uses_a_later_filed_prior_quarter_to_backfill_cfo(self):
        late_q1 = disclosure(1, '2025-01-01', '2025-03-31', '2025-08-03', {REVENUE: 100, CFO: 50})
        q2 = disclosure(2, '2025-01-01', '2025-06-30', '2025-08-01', {REVENUE: 213, CFO: 75})
        direct = disclosure(2, '2025-04-01', '2025-06-30', '2025-08-01', {REVENUE: 113})
        quarter = select_quarter_history(late_q1 + q2 + direct, date(2025, 9, 1))[0]
        self.assertEqual(quarter.fiscal_quarter, 2)
        self.assertEqual(quarter.values, {'revenue': 113})
        self.assertEqual(quarter.source_accessions, ('0000000001-25-000002',))

    def test_demo_carries_public_quarter_values_and_twelve_timelines(self):
        demo = load_demo()
        for ticker, report in demo.items():
            with self.subTest(ticker=ticker):
                self.assertEqual(len(report.quarters), 12)
                self.assertGreaterEqual(sum(q.fcf is not None for q in report.quarters), 8)
                self.assertTrue(all(q.end <= q.filed <= report.as_of for q in report.quarters))
                for newer, older in zip(report.quarters, report.quarters[1:]):
                    self.assertEqual(newer.fiscal_quarter, 1 + older.fiscal_quarter % 4)
                    self.assertGreater(newer.end, older.end)
        # Oracle's first quarter FY2027, consolidated 10-Q ending 31 August 2026.
        latest = demo['ORCL'].quarters[0]
        self.assertEqual(latest.fiscal_quarter, 1)
        self.assertEqual((latest.end, latest.accession), (date(2026, 8, 31), '0001193125-26-389274'))
