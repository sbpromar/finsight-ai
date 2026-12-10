"""Exact cash-flow decomposition and a deterministic operating stress model."""
from dataclasses import dataclass
from math import isfinite

from research.filings import FiscalPeriod


@dataclass(frozen=True)
class CashFlowInputs:
    revenue: float
    operating_margin: float
    cash_conversion: float
    capex_intensity: float

    @property
    def yield_on_sales(self) -> float:
        return self.operating_margin + self.cash_conversion - self.capex_intensity


@dataclass(frozen=True)
class Driver:
    key: str
    label: str
    amount: float
    explanation: str


@dataclass(frozen=True)
class CashFlowBridge:
    previous_fcf: float
    current_fcf: float
    drivers: tuple[Driver, ...]

    @property
    def change(self) -> float:
        return self.current_fcf - self.previous_fcf


@dataclass(frozen=True)
class StressResult:
    revenue: float
    operating_margin: float
    capex_intensity: float
    fcf: float
    break_even_margin: float


def cash_flow_inputs(period: FiscalPeriod) -> CashFlowInputs | None:
    revenue, operating, cfo, capex = (
        period.values.get(field) for field in ("revenue", "operating_income", "cfo", "capex")
    )
    if any(value is None or not isfinite(value) for value in (revenue, operating, cfo, capex)):
        return None
    if revenue <= 0 or capex < 0:
        return None
    return CashFlowInputs(revenue, operating / revenue, (cfo - operating) / revenue, capex / revenue)


def decompose_fcf(previous: FiscalPeriod, current: FiscalPeriod) -> CashFlowBridge | None:
    """Symmetric decomposition of the change in revenue times FCF margin."""
    base, recent = cash_flow_inputs(previous), cash_flow_inputs(current)
    if base is None or recent is None or not 335 <= (current.end - previous.end).days <= 395:
        return None

    average_sales = (base.revenue + recent.revenue) / 2
    average_yield = (base.yield_on_sales + recent.yield_on_sales) / 2
    return CashFlowBridge(
        previous.fcf,
        current.fcf,
        (
            Driver("sales", "Масштаб выручки", (recent.revenue - base.revenue) * average_yield,
                   "Изменение продаж при средней марже FCF двух периодов."),
            Driver("margin", "Операционная маржа", average_sales * (recent.operating_margin - base.operating_margin),
                   "Изменение операционной прибыли на доллар выручки."),
            Driver("conversion", "От прибыли к денежному потоку", average_sales * (recent.cash_conversion - base.cash_conversion),
                   "Изменение разницы между операционным денежным потоком и операционной прибылью. "
                   "Сюда входят оборотный капитал, налоги, проценты и неденежные статьи."),
            Driver("capex", "CapEx / выручка", -average_sales * (recent.capex_intensity - base.capex_intensity),
                   "Изменение капитальных затрат на доллар выручки."),
        ),
    )


def stress_cash_flow(base: CashFlowInputs, sales_change: float, margin_shift: float,
                     capex_shift: float) -> StressResult:
    if not all(map(isfinite, (sales_change, margin_shift, capex_shift))) or sales_change <= -1:
        raise ValueError("Шоки должны быть конечными, выручка должна остаться положительной.")
    revenue = base.revenue * (1 + sales_change)
    margin = base.operating_margin + margin_shift
    capex = base.capex_intensity + capex_shift
    if capex < 0:
        raise ValueError("После изменения CapEx не может быть отрицательным.")
    break_even = capex - base.cash_conversion
    return StressResult(revenue, margin, capex, revenue * (margin - break_even), break_even)
