"""Quarterly segment disclosures from original SEC inline XBRL filings."""
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, timedelta
import json
from pathlib import Path
import re
from typing import TYPE_CHECKING

from lxml import html as lxml_html
import streamlit as st

from research.segments import PRODUCT_AXIS, SEGMENT_AXIS, _label, _local

if TYPE_CHECKING:
    from research.filings import CompanyReport


DATA_FILE = Path(__file__).with_name('quarter_segments_demo.json')
REVENUE_CONCEPTS = ('RevenueFromContractWithCustomerExcludingAssessedTax', 'Revenues', 'SalesRevenueNet')
OPERATING_INCOME = 'OperatingIncomeLoss'
INELIGIBLE_MEMBERS = {'OperatingSegmentsMember', 'CorporateNonSegmentMember', 'CorporateAndReconcilingItemsMember',
                      'MaterialReconcilingItemsMember', 'EliminationMember', 'IntersegmentEliminationMember'}
QUARTER_DAYS = range(70, 111)
NINE_MONTH_DAYS = range(240, 311)
YEAR_DAYS = range(335, 396)


@dataclass(frozen=True)
class SegmentActual:
    key: str
    name: str
    revenue: float
    operating_income: float | None = None


@dataclass(frozen=True)
class QuarterSegmentSnapshot:
    end: date
    filed: date
    accessions: tuple[str, ...]
    segments: tuple[SegmentActual, ...]
    products: tuple[SegmentActual, ...] = ()
    start: date | None = None


def _context_data(node, end: date) -> tuple[date, str, str] | None:
    start = node.findtext('.//xbrli:startdate')
    end_value = node.findtext('.//xbrli:enddate')
    if start is None or end_value is None or end_value.strip() != end.isoformat():
        return None
    if node.find('.//xbrldi:typedmember') is not None:
        return None
    try:
        start = date.fromisoformat(start.strip())
    except ValueError:
        return None
    duration = (end - start).days
    if not any(duration in span for span in (QUARTER_DAYS, NINE_MONTH_DAYS, YEAR_DAYS)):
        return None
    members = [(member.get('dimension', ''), member.text_content().strip())
               for member in node.iter('xbrldi:explicitmember')]
    for axis, key in members:
        axis_label = _local(axis)
        if axis_label not in (SEGMENT_AXIS, PRODUCT_AXIS) or not key or _local(key) in INELIGIBLE_MEMBERS:
            continue
        others = [(_local(other_axis), _local(other_key)) for other_axis, other_key in members
                  if (other_axis, other_key) != (axis, key)]
        if not others or (axis_label == SEGMENT_AXIS and others == [('ConsolidationItemsAxis', 'OperatingSegmentsMember')]):
            return start, axis_label, key
    return None


def _number(node) -> float | None:
    raw = re.sub(r'[\s,]+', '', node.text_content())
    exponent = node.get('scale', '0')
    if not re.fullmatch(r'-?\d{1,2}', exponent) or not -12 <= int(exponent) <= 12:
        return None
    if _local(node.get('format', '')) in {'fixed-zero', 'numdash', 'zerodash'} and raw in {'', '-', '–', '—'}:
        return 0.0
    if not re.fullmatch(r'\d+(?:\.\d+)?', raw):
        return None
    sign = -1 if node.get('sign') == '-' else 1
    return sign * float(raw) * 10 ** int(exponent)


def _segment_rows(cluster: dict[str, dict[str, set[float]]]) -> tuple[SegmentActual, ...]:
    rows = []
    for member, concepts in cluster.items():
        # A conflicting standardized tag is an ambiguous measurement, even when another tag exists.
        values = next((concepts[concept] for concept in REVENUE_CONCEPTS if concepts.get(concept)), ())
        if len(values) != 1:
            continue
        revenue = next(iter(values))
        if revenue < 0:
            continue
        operating_income = concepts.get(OPERATING_INCOME, ())
        rows.append(SegmentActual(member, _label(_local(member)), revenue,
                                  next(iter(operating_income)) if len(operating_income) == 1 else None))
    return tuple(sorted(rows, key=lambda row: (-row.revenue, row.key)))


def read_segment_periods(html: str | bytes, end: date, filed: date,
                         accession: str) -> tuple[QuarterSegmentSnapshot, ...]:
    """Keep exact filing-end contexts and distinguish quarter, year-to-date and annual facts."""
    if not html or filed < end:
        return ()
    # Use bytes because several SEC filings retain an XML encoding declaration.
    contents = html.encode('utf-8') if isinstance(html, str) else html
    root = lxml_html.fromstring(contents, parser=lxml_html.HTMLParser(encoding='UTF-8'))
    usd_units = {unit.get('id') for unit in root.iter('xbrli:unit') if unit.get('id')
                 and unit.find('xbrli:divide') is None
                 and _local((unit.findtext('xbrli:measure') or '').strip()) == 'USD'}
    contexts = {node.get('id'): result for node in root.iter('xbrli:context') if node.get('id')
                and (result := _context_data(node, end)) is not None}
    facts = defaultdict(lambda: defaultdict(lambda: defaultdict(set)))
    for node in root.iter('ix:nonfraction'):
        concept = node.get('name', '')
        local_concept = _local(concept)
        if (not concept.startswith('us-gaap:') or local_concept not in (*REVENUE_CONCEPTS, OPERATING_INCOME)
                or node.get('unitref') not in usd_units):
            continue
        context = contexts.get(node.get('contextref'))
        if context is not None and (amount := _number(node)) is not None:
            start, axis, segment = context
            facts[start, axis][segment][local_concept].add(amount)

    points = []
    for start in sorted({item[0] for item in facts}, reverse=True):
        segments = _segment_rows(facts.get((start, SEGMENT_AXIS), {}))
        products = _segment_rows(facts.get((start, PRODUCT_AXIS), {}))
        if segments or products:
            points.append(QuarterSegmentSnapshot(end, filed, (accession,), segments, products, start))
    return tuple(points)


def _difference(full_year: tuple[SegmentActual, ...], interim: tuple[SegmentActual, ...]) -> tuple[SegmentActual, ...]:
    prior = {row.key: row for row in interim}
    if not full_year or {item.key for item in full_year} != prior.keys():
        return ()
    rows = []
    for total in full_year:
        previous = prior[total.key]
        if total.revenue < previous.revenue:
            return ()
        income = (total.operating_income - previous.operating_income
                  if total.operating_income is not None and previous.operating_income is not None else None)
        rows.append(SegmentActual(total.key, total.name, total.revenue - previous.revenue, income))
    return tuple(sorted(rows, key=lambda row: (-row.revenue, row.key)))


def derive_q4(annual: QuarterSegmentSnapshot, nine_month: QuarterSegmentSnapshot) -> QuarterSegmentSnapshot | None:
    """Use a same-fiscal-year difference and require the complete matched key set for each axis."""
    if (annual.start is None or annual.start != nine_month.start
            or (annual.end - annual.start).days not in YEAR_DAYS
            or (nine_month.end - annual.start).days not in NINE_MONTH_DAYS
            or (annual.end - nine_month.end).days - 1 not in QUARTER_DAYS
            or nine_month.filed > annual.filed):
        return None
    segments = _difference(annual.segments, nine_month.segments)
    products = _difference(annual.products, nine_month.products)
    if not segments and not products:
        return None
    accessions = tuple(dict.fromkeys((*annual.accessions, *nine_month.accessions)))
    return QuarterSegmentSnapshot(annual.end, annual.filed, accessions, segments, products, nine_month.end + timedelta(days=1))


def _pick_period(points: Iterable[QuarterSegmentSnapshot], durations: range) -> QuarterSegmentSnapshot | None:
    candidates = [point for point in points if point.start is not None and (point.end - point.start).days in durations]
    return candidates[0] if len(candidates) == 1 else None


def assemble_quarter_segments(filings: dict[date, tuple[str, tuple[QuarterSegmentSnapshot, ...]]]) -> tuple[QuarterSegmentSnapshot, ...]:
    """Assemble complete quarter records from a map of originals keyed by period end."""
    direct = {end: point for end, (_, periods) in filings.items() if (point := _pick_period(periods, QUARTER_DAYS))}
    for end, (form, periods) in filings.items():
        if form != '10-K' or (end in direct and direct[end].segments and direct[end].products):
            continue
        annual = _pick_period(periods, YEAR_DAYS)
        if annual is None:
            continue
        prior = [candidate for previous_end, (previous_form, previous_periods) in filings.items()
                 if previous_form == '10-Q' and (end - previous_end).days - 1 in QUARTER_DAYS
                 and (candidate := _pick_period(previous_periods, NINE_MONTH_DAYS)) is not None
                 and candidate.start == annual.start]
        if len(prior) != 1 or (derived := derive_q4(annual, prior[0])) is None:
            continue
        reported = direct.get(end)
        if reported is None:
            direct[end] = derived
        elif reported.start == derived.start and ((not reported.segments and derived.segments)
                                                   or (not reported.products and derived.products)):
            direct[end] = QuarterSegmentSnapshot(end, max(reported.filed, derived.filed), derived.accessions,
                                                 reported.segments or derived.segments, reported.products or derived.products,
                                                 reported.start)
    return tuple(direct[end] for end in sorted(direct, reverse=True))


@st.cache_data(show_spinner=False)
def load_demo_quarter_segments(ticker: str, limit: int = 12) -> tuple[QuarterSegmentSnapshot, ...]:
    raw = json.loads(DATA_FILE.read_text(encoding='utf-8')).get(ticker, [])
    return tuple(QuarterSegmentSnapshot(date.fromisoformat(row['end']), date.fromisoformat(row['filed']),
                                        tuple(row['accessions']), tuple(SegmentActual(**item) for item in row['segments']),
                                        tuple(SegmentActual(**item) for item in row['products']), date.fromisoformat(row['start']))
                 for row in raw[:limit])


@st.cache_data(ttl=3600, show_spinner=False)
def _fetch_quarter_segments(ticker: str, plan: tuple[tuple[date, date, str, str], ...]) -> tuple[QuarterSegmentSnapshot, ...]:
    from edgar import Company

    if not plan:
        return ()
    filings = Company(ticker).get_filings(form=['10-K', '10-Q'], accession_number=[row[2] for row in plan], amendments=False)
    by_accession = {filing.accession_no: filing for filing in filings}
    parsed = {}
    for end, filed, accession, form in plan:
        filing = by_accession.get(accession)
        if filing is None:
            continue
        try:
            periods = read_segment_periods(filing.html(), end, filed, accession)
        except (ValueError, OSError):
            continue
        if periods:
            parsed[end] = form, periods
    return assemble_quarter_segments(parsed)


def fetch_quarter_segments(report: 'CompanyReport') -> tuple[QuarterSegmentSnapshot, ...]:
    """Load segments from the same accessions as the existing quarterly report."""
    plan = tuple((item.end, item.filed, item.accession, '10-K' if item.fiscal_quarter == 4 else '10-Q')
                 for item in report.quarters if item.filed <= report.as_of)
    return _fetch_quarter_segments(report.ticker, plan)
