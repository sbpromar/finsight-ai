"""Operating scenarios and equity value using a single quarterly cash-flow timeline."""
from dataclasses import dataclass, replace
from math import isfinite

from research.filings import FiscalPeriod
from research.valuation import HORIZON, solve_valuation_input

QUARTERS_PER_YEAR = 4
TOTAL_QUARTERS = HORIZON * QUARTERS_PER_YEAR
MARGIN_SEARCH_RANGE = (-.50, .80)


@dataclass(frozen=True)
class QuarterSeason:
    fiscal_quarter: int
    revenue_share: float
    operating_margin_offset: float = 0.0
    cash_conversion_offset: float = 0.0
    capex_share_factor: float = 1.0


@dataclass(frozen=True)
class SegmentWeight:
    key: str
    name: str
    revenue_share: float


@dataclass(frozen=True)
class QuarterSegmentMix:
    fiscal_quarter: int
    components: tuple[SegmentWeight, ...]


@dataclass(frozen=True)
class QuarterlyBase:
    annual_revenue: float
    operating_margin: float
    cash_conversion: float
    capex_share: float
    operating_tax: float = 0.0
    sbc_addback_margin: float = 0.0
    base_fiscal_quarter: int = 4
    seasonality: tuple[QuarterSeason, ...] = ()
    segment_mix: tuple[QuarterSegmentMix, ...] = ()


@dataclass(frozen=True)
class QuarterlyAssumptions:
    quarters: int
    annualized_revenue_growth: float
    end_operating_margin: float
    end_capex_share: float
    segment_growth: tuple[tuple[str, float], ...] = ()


@dataclass(frozen=True)
class QuarterlyValuation:
    discount_rate: float
    terminal_growth: float
    year_five_flow: float
    annual_financing: float = 0.0
    annual_dilution: float = 0.0
    equity_adjustment: float = 0.0
    terminal_flow: float | None = None


@dataclass(frozen=True)
class OperatingQuarter:
    revenue: float
    operating_margin: float
    cash_conversion: float
    capex: float
    cash_flow: float
    segment_revenue: tuple[tuple[str, float], ...] = ()


@dataclass(frozen=True)
class QuarterlyResult:
    operating_quarters: tuple[OperatingQuarter, ...]
    cash_flows: tuple[float, ...]
    equity_value: float
    terminal_value: float


def _operating_after_tax(margin: float, tax: float) -> float:
    return margin - max(margin, 0) * tax


def quarterly_base(period: FiscalPeriod, normalized_fcf: float, normalized_capex: float,
                   operating_tax: float = 0.0, sbc_addback: float = 0.0) -> QuarterlyBase | None:
    revenue, operating = period.values.get('revenue'), period.values.get('operating_income')
    if (revenue is None or operating is None or revenue <= 0 or normalized_capex < 0
            or not all(map(isfinite, (revenue, operating, normalized_fcf, normalized_capex, operating_tax, sbc_addback)))
            or not 0 <= operating_tax < 1):
        return None
    margin = operating / revenue
    addback_margin = sbc_addback / revenue
    after_tax_margin = _operating_after_tax(margin + addback_margin, operating_tax)
    conversion = (normalized_fcf + normalized_capex) / revenue - after_tax_margin
    return QuarterlyBase(revenue, margin, conversion, normalized_capex / revenue, operating_tax, addback_margin)


def _project_revenue(base: QuarterlyBase, season: QuarterSeason, mix: QuarterSegmentMix | None,
                     growth: float, segment_growth: dict[str, float], years_ahead: float
                     ) -> tuple[float, tuple[tuple[str, float], ...]]:
    current = base.annual_revenue * season.revenue_share
    if mix is None:
        return current * (1 + growth) ** years_ahead, ()
    amounts = tuple((item.name, current * item.revenue_share *
                     (1 + segment_growth.get(item.key, growth)) ** years_ahead) for item in mix.components)
    return sum(amount for _, amount in amounts), amounts


def _cash_flow(base: QuarterlyBase, revenue: float, operating_margin: float, cash_conversion: float,
               capex: float) -> float:
    after_tax_margin = _operating_after_tax(operating_margin + base.sbc_addback_margin, base.operating_tax)
    return revenue * (after_tax_margin + cash_conversion) - capex


def evaluate_quarterly(base: QuarterlyBase, assumptions: QuarterlyAssumptions,
                       valuation: QuarterlyValuation) -> QuarterlyResult:
    if (assumptions.quarters not in (2, 3, 4) or assumptions.annualized_revenue_growth <= -1
            or assumptions.end_capex_share < 0 or base.capex_share < 0 or base.annual_revenue <= 0
            or not 0 <= base.operating_tax < 1):
        raise ValueError('Проверьте горизонт, рост выручки, налог и долю CapEx.')
    if (valuation.year_five_flow <= 0 or valuation.discount_rate <= max(0, valuation.terminal_growth)
            or valuation.terminal_growth <= -1 or valuation.annual_dilution <= -1
            or not all(map(isfinite, (base.annual_revenue, base.operating_margin, base.cash_conversion,
                                      base.capex_share, base.sbc_addback_margin, assumptions.annualized_revenue_growth,
                                      assumptions.end_operating_margin, assumptions.end_capex_share,
                                      valuation.discount_rate, valuation.terminal_growth,
                                      valuation.year_five_flow, valuation.annual_financing,
                                      valuation.annual_dilution, valuation.equity_adjustment)))):
        raise ValueError('Проверьте долгосрочный поток, ставку дисконтирования и параметры сценария.')

    growth = assumptions.annualized_revenue_growth
    segment_growth = dict(assumptions.segment_growth)
    if any(not isfinite(rate) or rate <= -1 for rate in segment_growth.values()):
        raise ValueError('Годовой темп роста каждого сегмента должен быть выше −100%.')
    seasons = {period.fiscal_quarter: period for period in base.seasonality}
    mixes = {period.fiscal_quarter: period for period in base.segment_mix}
    operating_quarters = []
    for number in range(1, assumptions.quarters + 1):
        progress = number / assumptions.quarters
        quarter = (base.base_fiscal_quarter + number - 1) % QUARTERS_PER_YEAR + 1
        season = seasons.get(quarter, QuarterSeason(quarter, 1 / QUARTERS_PER_YEAR))
        revenue, segments = _project_revenue(base, season, mixes.get(quarter), growth, segment_growth,
                                              number / QUARTERS_PER_YEAR)
        margin = base.operating_margin + progress * (assumptions.end_operating_margin - base.operating_margin)
        margin += season.operating_margin_offset
        conversion = base.cash_conversion + season.cash_conversion_offset
        capex_share = base.capex_share + progress * (assumptions.end_capex_share - base.capex_share)
        capex = revenue * capex_share * season.capex_share_factor
        cash_flow = _cash_flow(base, revenue, margin, conversion, capex)
        operating_quarters.append(OperatingQuarter(revenue, margin, conversion, capex, cash_flow, segments))

    # The first modeled quarters replace the corresponding slots on the five-year timeline.
    # The bridge ends after year four, leaving all four quarters of year five at the anchor run rate.
    flows = [row.cash_flow for row in operating_quarters]
    exit_flow = flows[-1]
    if seasons:
        # Carry the underlying run rate into the bridge, not the seasonality of the last displayed quarter.
        exit_revenue = sum(_project_revenue(base, season, mixes.get(quarter), growth, segment_growth,
                                            assumptions.quarters / QUARTERS_PER_YEAR)[0]
                           for quarter, season in seasons.items()) / QUARTERS_PER_YEAR
        exit_flow = _cash_flow(base, exit_revenue, assumptions.end_operating_margin, base.cash_conversion,
                               exit_revenue * assumptions.end_capex_share)
    anchor = valuation.year_five_flow / QUARTERS_PER_YEAR
    bridge_quarters = TOTAL_QUARTERS - QUARTERS_PER_YEAR - assumptions.quarters
    for step in range(1, TOTAL_QUARTERS - assumptions.quarters + 1):
        fraction = min(1.0, step / bridge_quarters)
        flows.append(exit_flow + fraction * (anchor - exit_flow))
    discount = (1 + valuation.discount_rate) * (1 + valuation.annual_dilution)
    financing = valuation.annual_financing / QUARTERS_PER_YEAR
    explicit = sum((flow + financing) / discount ** (number / QUARTERS_PER_YEAR)
                   for number, flow in enumerate(flows, start=1))
    terminal_flow = valuation.terminal_flow
    if terminal_flow is None:
        terminal_flow = valuation.year_five_flow * (1 + valuation.terminal_growth)
    if not isfinite(terminal_flow) or terminal_flow <= 0:
        raise ValueError("Терминальный денежный поток должен быть положительным.")
    terminal = terminal_flow / (valuation.discount_rate - valuation.terminal_growth) / discount ** HORIZON
    return QuarterlyResult(tuple(operating_quarters), tuple(flows),
                           explicit + terminal + valuation.equity_adjustment, terminal)


def required_operating_margin(base: QuarterlyBase, assumptions: QuarterlyAssumptions,
                              valuation: QuarterlyValuation, capitalization: float,
                              low: float = MARGIN_SEARCH_RANGE[0], high: float = MARGIN_SEARCH_RANGE[1]) -> float | None:
    return solve_valuation_input(
        capitalization,
        lambda margin: evaluate_quarterly(base, replace(assumptions, end_operating_margin=margin), valuation).equity_value,
        low, high,
    )
