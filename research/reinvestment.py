"""Finite project cash flows and break-even utilization under a transparent linear ramp."""
from dataclasses import dataclass
from math import isfinite

from scipy.optimize import brentq


@dataclass(frozen=True)
class ProjectInputs:
    investment: float
    full_revenue: float
    contribution_margin: float
    fixed_cash_cost: float
    maintenance: float
    ramp_years: int
    operating_years: int
    discount_rate: float


@dataclass(frozen=True)
class ProjectResult:
    cash_flows: tuple[float, ...]
    npv: float
    irr: float | None
    payback: float | None
    break_even_utilization: float | None


def _flows(inputs: ProjectInputs, utilization: float) -> tuple[float, ...]:
    return (
        -inputs.investment,
        *(
            inputs.full_revenue * utilization * min(year / inputs.ramp_years, 1)
            * inputs.contribution_margin - inputs.fixed_cash_cost - inputs.maintenance
            for year in range(1, inputs.operating_years + 1)
        ),
    )


def project_npv(flows: tuple[float, ...], rate: float) -> float:
    return sum(value / (1 + rate) ** index for index, value in enumerate(flows))


def project_returns(inputs: ProjectInputs, utilization: float) -> ProjectResult:
    if (not all(map(isfinite, (inputs.investment, inputs.full_revenue, inputs.contribution_margin,
                              inputs.fixed_cash_cost, inputs.maintenance, inputs.discount_rate, utilization)))
            or inputs.investment <= 0 or inputs.full_revenue <= 0
            or min(inputs.fixed_cash_cost, inputs.maintenance, inputs.discount_rate) < 0
            or not 1 <= inputs.ramp_years <= inputs.operating_years <= 40
            or not 0 <= inputs.contribution_margin <= 1 or not 0 <= utilization <= 1):
        raise ValueError("Проверьте параметры проекта и диапазон загрузки.")
    flows = _flows(inputs, utilization)
    npv = project_npv(flows, inputs.discount_rate)
    zero = project_npv(_flows(inputs, 0), inputs.discount_rate)
    full = project_npv(_flows(inputs, 1), inputs.discount_rate)
    break_even = -zero / (full - zero) if full > zero else None
    # A monotone ramp gives at most one sign change. Only solve within supported rates.
    lower, upper = -.95, 10.0
    irr = (brentq(lambda rate: project_npv(flows, rate), lower, upper)
           if project_npv(flows, lower) > 0 > project_npv(flows, upper) else None)
    cumulative = flows[0]
    payback = None
    for year, amount in enumerate(flows[1:], 1):
        if cumulative < 0 <= cumulative + amount:
            payback = year - 1 + (-cumulative / amount)
            break
        cumulative += amount
    return ProjectResult(flows, npv, irr, payback, break_even)
