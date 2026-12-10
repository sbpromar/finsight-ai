"""Estimate incremental operating returns from comparable SEC annual balances."""
from dataclasses import dataclass
from math import isfinite
from statistics import median

from research.capital import capital_structure
from research.filings import FiscalPeriod

MIN_WINDOWS = 3
MIN_CAPITAL_INCREASE = .05
_CASH = 0
_CASH_WITH_DEBT_SECURITIES = 1
_CASH_WITH_INVESTMENTS = 2
_NONCURRENT_DEBT = 0
_REPORTED_DEBT = 1
_DEBT_WITH_FINANCE_LEASES = 2


@dataclass(frozen=True)
class CapitalBasis:
    includes_minority: bool
    debt_scope: int
    cash_scope: int

    @property
    def label(self) -> str:
        equity = "капитал с долями меньшинства" if self.includes_minority else "капитал материнской компании"
        debt = (
            "только долгосрочная часть долга",
            "отчётный финансовый долг без отдельного добавления аренды",
            "финансовый долг с финансовой арендой",
        )[self.debt_scope]
        cash = (
            "денежные средства",
            "денежные средства и раскрытые краткосрочные долговые бумаги",
            "денежные средства и краткосрочные вложения",
        )[self.cash_scope]
        return f"{equity} + {debt} − {cash}"


@dataclass(frozen=True)
class ROICWindow:
    start: FiscalPeriod
    end: FiscalPeriod
    delta_nopat: float | None
    delta_capital: float | None
    rate: float | None
    reason: str | None = None
    basis: CapitalBasis | None = None


@dataclass(frozen=True)
class ROICHistory:
    windows: tuple[ROICWindow, ...]
    basis: CapitalBasis | None = None
    low: float | None = None
    median: float | None = None
    high: float | None = None

    @property
    def observations(self) -> int:
        return sum(window.rate is not None for window in self.windows)


def _capital_approximations(period: FiscalPeriod) -> dict[CapitalBasis, float]:
    values = period.values
    equity = values.get("equity_with_minority")
    if equity is None:
        equity = values.get("equity")
        if equity is None:
            return {}
        includes_minority = "minority" in values
        if includes_minority:
            equity += values["minority"]
    else:
        includes_minority = True

    debt_options = {}
    lease_current = values.get("current_debt_with_leases")
    # These tags both describe noncurrent balances. The current component is separate.
    lease_noncurrent = values.get("noncurrent_debt_with_leases", values.get("total_debt_with_leases"))
    plain_period = FiscalPeriod(period.end, period.filed, period.accession, {
        name: value for name, value in values.items() if not name.endswith("_with_leases")
    })
    structure = capital_structure(plain_period)
    current_debt = values.get("current_debt")
    noncurrent_debt = values.get("noncurrent_debt")
    current_finance_lease = values.get("finance_leases_current")
    short_borrowings = values.get("short_borrowings", 0)

    # A generic LongTermDebt can be gross principal and can already include leases.
    # Require either the carrying components or no conflicting lease disclosure.
    split_debt = noncurrent_debt is not None and ("current_debt_all" in values or current_debt is not None)
    lease_disclosed = (lease_current is not None or lease_noncurrent is not None
                       or structure.finance_leases is not None
                       or current_finance_lease is not None or "finance_leases_noncurrent" in values)
    if structure.gross_debt is not None and ("total_debt_all" in values or split_debt or not lease_disclosed):
        debt_options[_REPORTED_DEBT] = structure.gross_debt

    # A combined value identical to debt without leases cannot establish scope
    # when the filing also reports a positive noncurrent finance lease.
    same_noncurrent_debt = lease_noncurrent == noncurrent_debt and values.get("finance_leases_noncurrent", 0) > 0
    if lease_noncurrent is not None and not same_noncurrent_debt:
        if lease_current is not None:
            debt_options[_DEBT_WITH_FINANCE_LEASES] = lease_current + lease_noncurrent + short_borrowings
        elif current_debt is not None and current_finance_lease is not None:
            debt_options[_DEBT_WITH_FINANCE_LEASES] = (
                current_debt + current_finance_lease + lease_noncurrent + short_borrowings
            )
    elif (lease_noncurrent is None and current_debt is not None and noncurrent_debt is not None
          and structure.finance_leases is not None):
        # The split long-term debt tags exclude finance leases by definition.
        debt_options[_DEBT_WITH_FINANCE_LEASES] = (
            current_debt + noncurrent_debt + short_borrowings + structure.finance_leases
        )

    if noncurrent_debt is not None:
        debt_options[_NONCURRENT_DEBT] = noncurrent_debt

    cash_options = {}
    cash = values.get("cash")
    liquid = structure.cash_and_short_investments
    if cash is None and liquid is not None and "short_investments" in values:
        cash = liquid - values["short_investments"]
    if cash is not None and cash >= 0:
        cash_options[_CASH] = cash
        if "short_debt_investments" in values:
            cash_options[_CASH_WITH_DEBT_SECURITIES] = cash + values["short_debt_investments"]
    if liquid is not None and (cash is None or liquid >= cash):
        cash_options[_CASH_WITH_INVESTMENTS] = liquid
    return {
        CapitalBasis(includes_minority, debt_scope, cash_scope): equity + debt - liquid_assets
        for debt_scope, debt in debt_options.items()
        for cash_scope, liquid_assets in cash_options.items()
    }


def _windows(periods: tuple[FiscalPeriod, ...], tax_rate: float,
             capitals: tuple[dict[CapitalBasis, float], ...], basis: CapitalBasis | None) -> tuple[ROICWindow, ...]:
    windows = []
    for left, start in enumerate(periods):
        for years in (2, 3):
            right = left + years
            if right >= len(periods):
                continue
            end = periods[right]
            change = None
            if "operating_income" in start.values and "operating_income" in end.values:
                initial_ebit, final_ebit = start.values["operating_income"], end.values["operating_income"]
                change = final_ebit - initial_ebit - (max(final_ebit, 0) - max(initial_ebit, 0)) * tax_rate
            opening, closing = capitals[left].get(basis), capitals[right].get(basis)
            delta = closing - opening if opening is not None and closing is not None else None
            reason = None
            if any(not 350 <= (periods[index + 1].end - periods[index].end).days <= 380
                   for index in range(left, right)):
                reason = "Разрыв в ряду финансовых лет"
            elif change is None:
                reason = "Нет годовой операционной прибыли"
            elif delta is None:
                reason = "Нет сопоставимых данных о вложенном капитале"
            elif opening <= 0:
                reason = "Неположительный капитал на начало окна"
            elif delta <= 0:
                reason = "Капитал не вырос"
            elif delta < opening * MIN_CAPITAL_INCREASE:
                reason = "Прирост капитала меньше 5% начального уровня"
            windows.append(ROICWindow(start, end, change, delta, change / delta if reason is None else None,
                                      reason, basis))
    return tuple(sorted(windows, key=lambda window: (window.end.end, window.start.end), reverse=True))


def incremental_roic(periods: tuple[FiscalPeriod, ...], tax_rate: float) -> ROICHistory:
    """Compare two- and three-year changes on one capital basis, using a constant tax rate."""
    if not isfinite(tax_rate) or not 0 <= tax_rate < 1:
        raise ValueError("Ставка налога должна быть от 0% до 100%, не включая 100%.")
    recent = tuple(sorted(periods, key=lambda period: period.end)[-8:])
    capitals = tuple(_capital_approximations(period) for period in recent)
    bases = {basis for options in capitals for basis in options}
    candidates = []
    for basis in bases:
        windows = _windows(recent, tax_rate, capitals, basis)
        usable = [window for window in windows if window.rate is not None]
        comparable = [window for window in windows if window.delta_capital is not None]
        if comparable:
            latest = (usable or comparable)[0].end.end
            priority = (len(usable) >= MIN_WINDOWS, basis.debt_scope > _NONCURRENT_DEBT,
                        bool(usable), basis.cash_scope, latest, basis.includes_minority, basis.debt_scope, len(usable))
            candidates.append((priority, basis, windows, usable))

    if not candidates:
        return ROICHistory(_windows(recent, tax_rate, capitals, None))
    _, basis, windows, usable = max(candidates, key=lambda candidate: candidate[0])
    if len(usable) < MIN_WINDOWS:
        return ROICHistory(windows, basis)
    rates = [window.rate for window in usable]
    return ROICHistory(windows, basis, min(rates), median(rates), max(rates))
