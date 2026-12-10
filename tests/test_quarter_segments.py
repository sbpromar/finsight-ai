from datetime import date
import unittest

from research.quarter_segments import (
    QuarterSegmentSnapshot,
    SegmentActual,
    derive_q4,
    read_segment_periods,
)


class QuarterSegmentsTest(unittest.TestCase):
    def test_exact_filing_period_separates_product_and_reportable_axes(self):
        def segment(context, member, axis='us-gaap:StatementBusinessSegmentsAxis', end='2026-03-31', other=''):
            return f'''
            <xbrli:context id="{context}"><xbrli:period><xbrli:startDate>2026-01-01</xbrli:startDate>
            <xbrli:endDate>{end}</xbrli:endDate></xbrli:period><xbrldi:explicitMember dimension="{axis}">
            {member}</xbrldi:explicitMember>{other}</xbrli:context>'''

        def fact(context, value, concept='RevenueFromContractWithCustomerExcludingAssessedTax', attributes=''):
            return f'''
            <ix:nonFraction name="us-gaap:{concept}" contextRef="{context}" unitRef="usD"
            scale="6" {attributes}>{value}</ix:nonFraction>'''

        raw = '''<html><body><xbrli:unit id="usD"><xbrli:measure>iso4217:USD</xbrli:measure></xbrli:unit>'''
        raw += segment('hardware', 'issuer:HardwareMember') + fact('hardware', '1,200')
        raw += fact('hardware', '5', 'OperatingIncomeLoss', 'sign="-"')
        raw += segment('product', 'issuer:CloudMember', 'srt:ProductOrServiceAxis') + fact('product', '800')
        raw += segment('total', 'us-gaap:OperatingSegmentsMember') + fact('total', '1,200')
        raw += segment('duplicate', 'issuer:DuplicateMember') + fact('duplicate', '220') + fact('duplicate', '221')
        raw += segment('compare', 'issuer:WrongDateMember', end='2026-03-30') + fact('compare', '12000')
        raw += segment('detail', 'issuer:HiddenMember', other='''<xbrldi:explicitMember dimension="srt:GeographicalAxis">
        issuer:UnitedStatesMember</xbrldi:explicitMember>''') + fact('detail', '1000')
        raw += '</body></html>'
        snapshots = read_segment_periods(raw, date(2026, 3, 31), date(2026, 4, 25), '0000000001-26-000001')
        self.assertEqual(len(snapshots), 1)
        point = snapshots[0]
        self.assertEqual(point.start, date(2026, 1, 1))
        self.assertEqual(point.segments, (SegmentActual('issuer:HardwareMember', 'Hardware', 1_200_000_000, -5_000_000),))
        self.assertEqual(point.products, (SegmentActual('issuer:CloudMember', 'Cloud', 800_000_000),))
        self.assertEqual(point.filed, date(2026, 4, 25))

    def test_q4_subtraction_keeps_both_sources_and_rejects_reorganized_segments(self):
        annual = QuarterSegmentSnapshot(date(2025, 12, 31), date(2026, 2, 1), ('annual',),
                                        (SegmentActual('A', 'Retail', 100, 8),
                                         SegmentActual('B', 'Cloud', 280, 20)), start=date(2025, 1, 1))
        nine_month = QuarterSegmentSnapshot(date(2025, 9, 30), date(2025, 11, 1), ('quarter',),
                                            (SegmentActual('A', 'Retail', 60, 10),
                                             SegmentActual('B', 'Cloud', 206, None)), start=date(2025, 1, 1))
        q4 = derive_q4(annual, nine_month)
        self.assertIsNotNone(q4)
        self.assertEqual(q4.start, date(2025, 10, 1))
        self.assertEqual(q4.filed, date(2026, 2, 1))
        self.assertEqual(q4.accessions, ('annual', 'quarter'))
        self.assertEqual(q4.segments, (SegmentActual('B', 'Cloud', 74), SegmentActual('A', 'Retail', 40, -2)))
        incompatible = QuarterSegmentSnapshot(nine_month.end, nine_month.filed, nine_month.accessions,
                                               (nine_month.segments[0], SegmentActual('C', 'Cloud', 206)),
                                               start=nine_month.start)
        self.assertIsNone(derive_q4(annual, incompatible))
