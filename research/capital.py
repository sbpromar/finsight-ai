"""Normalizing reported cash flow and organizing capital structure facts."""
from dataclasses import dataclass

from research.filings import FiscalPeriod


@dataclass(frozen=True)
class CapitalStructure:
    cash: float | None
    cash_and_short_investments: float | None
    gross_debt: float | None
    net_debt: float | None
    finance_leases: float | None
    operating_leases: float | None
    uncommenced_leases: float | None
    preferred: float | None
    minority: float | None
    shares: float | None
    coverage: str


def _combined(values: dict, total: str, current: str, noncurrent: str) -> float | None:
    if total in values:
        return values[total]
    if current in values and noncurrent in values:
        return values[current] + values[noncurrent]
    return None


def capital_structure(period: FiscalPeriod | None) -> CapitalStructure:
    values = period.values if period else {}
    cash = values.get("cash")
    liquid = values.get("cash_and_investments")
    if liquid is None and cash is not None and "short_investments" in values:
        liquid = cash + values["short_investments"]

    current = values.get("current_debt_all", values.get("current_debt"))
    noncurrent = values.get("noncurrent_debt")
    short = values.get("short_borrowings", 0) if "current_debt_all" not in values else 0
    debt = None
    coverage = "В доступных строках нет достаточной разбивки финансового долга."
    if "total_debt_all" in values:
        debt = values["total_debt_all"]
        coverage = "Суммарная раскрытая строка кратко- и долгосрочного финансового долга."
    elif current is not None and noncurrent is not None:
        debt = current + noncurrent + short
        coverage = "Краткосрочная и долгосрочная части. Самостоятельная строка займов добавляется при наличии."
    elif "total_debt" in values:
        debt = values["total_debt"] + values.get("short_borrowings", 0)
        coverage = "Указанный долгосрочный долг и отдельно раскрытые краткосрочные займы."
    elif "total_debt_with_leases" in values:
        debt = values["total_debt_with_leases"] + values.get("short_borrowings", 0)
        coverage = "Отчётная строка долгосрочного долга уже включает финансовую аренду."
    elif {"current_debt_with_leases", "noncurrent_debt_with_leases"} <= values.keys():
        debt = values["current_debt_with_leases"] + values["noncurrent_debt_with_leases"] + short
        coverage = "Отчётные строки долга уже включают финансовую аренду."
    finance = _combined(values, "finance_leases", "finance_leases_current", "finance_leases_noncurrent")
    operating = _combined(values, "operating_leases", "operating_leases_current", "operating_leases_noncurrent")
    # Keep lease balances separate: generic debt lines can themselves include lease obligations.
    liquid_for_debt = liquid if liquid is not None else cash
    net = debt - liquid_for_debt if debt is not None and liquid_for_debt is not None else None
    return CapitalStructure(cash, liquid, debt, net, finance, operating, values.get("lease_commitments"),
                            values.get("preferred"), values.get("minority"), values.get("shares"), coverage)


def normalized_fcf(period: FiscalPeriod, recurring_cfo_adjustment: float,
                   normalized_capex: float) -> float:
    return period.values["cfo"] + recurring_cfo_adjustment - normalized_capex


def disclosed_net_debt_issuance(period: FiscalPeriod) -> float | None:
    if {"debt_issued", "debt_repaid"} <= period.values.keys():
        return period.values["debt_issued"] - period.values["debt_repaid"]
    return None
