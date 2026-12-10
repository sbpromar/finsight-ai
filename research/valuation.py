"""Five-year equity DCF under an explicit zero net borrowing assumption."""
from dataclasses import dataclass
from math import isfinite

HORIZON = 5


@dataclass(frozen=True)
class EquityValue:
    amount: float
    terminal_weight: float


@dataclass(frozen=True)
class StableCashFlow:
    earnings: float
    reinvestment_rate: float
    reinvestment: float
    cash_flow: float


def stable_cash_flow(year_five_earnings: float, growth: float, incremental_return: float) -> StableCashFlow:
    """First stable-year cash flow after the investment needed to sustain growth."""
    if (not all(map(isfinite, (year_five_earnings, growth, incremental_return)))
            or year_five_earnings <= 0 or growth < 0 or incremental_return <= 0
            or growth >= incremental_return):
        raise ValueError("Нужны положительная прибыль и отдача на капитал выше неотрицательного роста.")
    earnings = year_five_earnings * (1 + growth)
    reinvestment_rate = growth / incremental_return
    reinvestment = earnings * reinvestment_rate
    cash_flow = earnings - reinvestment
    if not isfinite(cash_flow) or cash_flow <= 0:
        raise ValueError("Терминальный денежный поток должен быть положительным и конечным.")
    return StableCashFlow(earnings, reinvestment_rate, reinvestment, cash_flow)


def equity_dcf(cash_flow: float, growth: float, discount_rate: float,
               terminal_growth: float) -> EquityValue:
    if (not all(map(isfinite, (cash_flow, growth, discount_rate, terminal_growth)))
            or cash_flow <= 0 or growth <= -1 or terminal_growth <= -1
            or discount_rate <= max(0, terminal_growth)):
        raise ValueError("DCF требует положительный FCF и ставку выше терминального роста.")
    present_value = sum(
        cash_flow * ((1 + growth) / (1 + discount_rate)) ** year
        for year in range(1, HORIZON + 1)
    )
    terminal = (cash_flow * ((1 + growth) / (1 + discount_rate)) ** HORIZON
                * (1 + terminal_growth) / (discount_rate - terminal_growth))
    return EquityValue(present_value + terminal, terminal / (present_value + terminal))


def solve_valuation_input(capitalization: float, evaluate, low: float, high: float) -> float | None:
    if not isfinite(capitalization) or capitalization <= 0:
        return None
    if not evaluate(low) <= capitalization <= evaluate(high):
        return None
    for _ in range(45):
        middle = (low + high) / 2
        if evaluate(middle) < capitalization:
            low = middle
        else:
            high = middle
    return (low + high) / 2


def implied_growth(cash_flow: float, capitalization: float, discount_rate: float,
                   terminal_growth: float) -> float | None:
    return solve_valuation_input(
        capitalization, lambda growth: equity_dcf(cash_flow, growth, discount_rate, terminal_growth).amount,
        -.80, 1.0,
    )


def _attributable_value(flows: tuple[float, ...], discount_rate: float,
                        terminal_growth: float, net_financing: float, dilution: float,
                        terminal_flow: float | None = None) -> EquityValue:
    if (not all(map(isfinite, (*flows, discount_rate, terminal_growth, net_financing, dilution)))
            or flows[-1] <= 0 or terminal_growth <= -1 or discount_rate <= max(0, terminal_growth)
            or dilution <= -1):
        raise ValueError("Нужны положительный поток к году 5 и ставка выше терминального роста.")
    discount = (1 + discount_rate) * (1 + dilution)
    explicit = sum((flow + net_financing) / discount ** year for year, flow in enumerate(flows, 1))
    first_stable_flow = flows[-1] * (1 + terminal_growth) if terminal_flow is None else terminal_flow
    if not isfinite(first_stable_flow) or first_stable_flow <= 0:
        raise ValueError("Терминальный денежный поток должен быть положительным.")
    terminal = first_stable_flow / ((discount_rate - terminal_growth) * discount ** len(flows))
    value = explicit + terminal
    return EquityValue(value, terminal / value if value > 0 else float("nan"))


def funded_equity_dcf(cash_flow: float, growth: float, discount_rate: float,
                      terminal_growth: float, net_financing: float = 0,
                      dilution: float = 0, *, terminal_flow: float | None = None) -> EquityValue:
    """Value attributable to today's shares, with financing and dilution in years 1–5."""
    if not isfinite(growth) or growth <= -1 or cash_flow <= 0:
        raise ValueError("Для равномерного роста нужен положительный базовый поток.")
    flows = tuple(cash_flow * (1 + growth) ** year for year in range(1, HORIZON + 1))
    return _attributable_value(flows, discount_rate, terminal_growth, net_financing, dilution, terminal_flow)


def recovery_dcf(cash_flow: float, year_five: float, discount_rate: float, terminal_growth: float,
                 net_financing: float = 0, dilution: float = 0, *, terminal_flow: float | None = None) -> EquityValue:
    flows = tuple(cash_flow + (year_five - cash_flow) * year / HORIZON for year in range(1, HORIZON + 1))
    return _attributable_value(flows, discount_rate, terminal_growth, net_financing, dilution, terminal_flow)


def enterprise_to_common(enterprise_value: float, cash: float, debt: float,
                         extra_claims: float = 0) -> float:
    """Bridge from operating enterprise value to common equity without debt double counting."""
    return enterprise_value + cash - debt - extra_claims


def cost_of_capital(risk_free: float, beta: float, market_premium: float, debt_rate: float = 0,
                    debt_weight: float = 0, tax: float = 0) -> float:
    """CAPM for equity, blended with after-tax financing cost for enterprise DCF."""
    equity_rate = risk_free + beta * market_premium
    return equity_rate * (1 - debt_weight) + debt_rate * (1 - tax) * debt_weight
