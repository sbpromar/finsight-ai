"""Convert chronological SEC disclosures into comparable quarterly DCF inputs."""
from dataclasses import replace
from datetime import date
from math import isfinite
from statistics import mean
from typing import TYPE_CHECKING

from research.quarterly import QuarterlyBase, QuarterSeason, QuarterSegmentMix, SegmentWeight

if TYPE_CHECKING:
    from collections.abc import Sequence

    from research.quarter_history import QuarterActual
    from research.quarter_segments import QuarterSegmentSnapshot

QUARTER_COUNT = 4
MIN_SEASONAL_QUARTERS = 8
REQUIRED_FIELDS = ('revenue', 'operating_income', 'cfo', 'capex')
MAX_UNALLOCATED_SHARE = .05
MAX_ROUNDING_SHARE = .002


def available_actuals(history: 'Sequence[QuarterActual]', period_end: date,
                      as_of: date) -> 'tuple[QuarterActual, ...]':
    """Use at most one observation per period, as originally known by the cutoff."""
    available = {}
    for row in sorted(history, key=lambda item: (item.end, item.filed), reverse=True):
        if row.end <= period_end and row.end <= row.filed <= as_of:
            available.setdefault(row.end, row)
    return tuple(available.values())


def _contiguous_actuals(history: 'Sequence[QuarterActual]', period_end: date,
                        as_of: date) -> 'list[QuarterActual]':
    consecutive = []
    for row in available_actuals(history, period_end, as_of):
        if consecutive:
            newer = consecutive[-1]
            if (newer.fiscal_quarter - row.fiscal_quarter) % QUARTER_COUNT != 1:
                break
            if not 70 <= (newer.end - row.end).days <= 115:
                break
        elif row.end != period_end:
            break
        if row.fiscal_quarter not in range(1, QUARTER_COUNT + 1):
            break
        consecutive.append(row)
    return consecutive


def with_actual_seasonality(base: QuarterlyBase, history: 'Sequence[QuarterActual]', period_end: date, *,
                            as_of: date, firm: bool = False) -> QuarterlyBase | None:
    """Use 2–3 consecutive four-quarter cycles and center their effects on the normalized base."""
    complete = []
    for row in _contiguous_actuals(history, period_end, as_of)[:12]:
        figures = row.values
        if not all(name in figures and isfinite(figures[name]) for name in REQUIRED_FIELDS):
            break
        if figures['revenue'] <= 0 or figures['capex'] < 0:
            break
        complete.append(row)
    if len(complete) < MIN_SEASONAL_QUARTERS:
        return None

    seasonal_observations = {quarter: [] for quarter in range(1, QUARTER_COUNT + 1)}
    for offset in range(0, len(complete) - QUARTER_COUNT + 1, QUARTER_COUNT):
        cycle = complete[offset:offset + QUARTER_COUNT]
        cycle_revenue = sum(row.values['revenue'] for row in cycle)
        cycle_ebit = sum(row.values['operating_income'] for row in cycle)
        cycle_cash = sum(row.values['cfo'] for row in cycle)
        cycle_capex = sum(row.values['capex'] for row in cycle)
        for row in cycle:
            values = row.values
            revenue = values['revenue']
            margin = values['operating_income'] / revenue - cycle_ebit / cycle_revenue
            conversion = (values['cfo'] / revenue - cycle_cash / cycle_revenue - margin) if not firm else 0.
            capex_factor = (values['capex'] / revenue) / (cycle_capex / cycle_revenue) if cycle_capex > 0 else 1.
            seasonal_observations[row.fiscal_quarter].append((revenue / cycle_revenue, margin, conversion, capex_factor))

    profiles = [QuarterSeason(quarter, *(mean(values) for values in zip(*observations, strict=True)))
                for quarter, observations in seasonal_observations.items()]
    margin_center = sum(row.revenue_share * row.operating_margin_offset for row in profiles)
    conversion_center = sum(row.revenue_share * row.cash_conversion_offset for row in profiles)
    capex_center = sum(row.revenue_share * row.capex_share_factor for row in profiles)
    centered = tuple(replace(row, operating_margin_offset=row.operating_margin_offset - margin_center,
                             cash_conversion_offset=row.cash_conversion_offset - conversion_center,
                             capex_share_factor=row.capex_share_factor / capex_center) for row in profiles)
    return replace(base, base_fiscal_quarter=complete[0].fiscal_quarter, seasonality=centered, segment_mix=())


def with_segment_mix(base: QuarterlyBase, history: 'Sequence[QuarterActual]',
                     snapshots: 'Sequence[QuarterSegmentSnapshot]', period_end: date, *,
                     as_of: date) -> QuarterlyBase | None:
    """Reconcile the latest four consistent segment splits with consolidated sales."""
    if not base.seasonality:
        return None
    recent = _contiguous_actuals(history, period_end, as_of)[:QUARTER_COUNT]
    if len(recent) != QUARTER_COUNT:
        return None
    available = {}
    for row in sorted(snapshots, key=lambda item: item.filed, reverse=True):
        if row.end <= period_end and row.end <= row.filed <= as_of:
            available.setdefault(row.end, row)

    mixes = []
    reference_keys = None
    for quarter in recent:
        reported = available.get(quarter.end)
        consolidated = quarter.values.get('revenue', 0.)
        if (not reported or quarter.accession not in reported.accessions
                or not isfinite(consolidated) or consolidated <= 0):
            return None
        components = reported.segments
        keys = {item.key for item in components}
        if (len(components) < 2 or len(components) != len(keys) or '' in keys
                or any(not isfinite(item.revenue) or item.revenue <= 0 for item in components)):
            return None
        if reference_keys is not None and keys != reference_keys:
            return None
        reference_keys = keys
        segment_total = sum(item.revenue for item in components)
        residual_ratio = 1 - segment_total / consolidated
        if not -MAX_ROUNDING_SHARE <= residual_ratio <= MAX_UNALLOCATED_SHARE:
            return None
        denominator = max(consolidated, segment_total)
        shares = [SegmentWeight(item.key, item.name, item.revenue / denominator)
                  for item in sorted(components, key=lambda item: item.key)]
        if residual_ratio > 0:
            shares.append(SegmentWeight('', 'Прочая выручка до консолидации', residual_ratio))
        mixes.append(QuarterSegmentMix(quarter.fiscal_quarter, tuple(shares)))
    return replace(base, segment_mix=tuple(mixes))
