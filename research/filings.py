"""Annual USD statements with provenance, from SEC Company Facts or a frozen extract."""
from dataclasses import dataclass
from datetime import date, timedelta
import json
from math import isfinite
import os
from pathlib import Path
import re
from typing import TYPE_CHECKING

import streamlit as st

if TYPE_CHECKING:
    from research.quarter_history import QuarterActual

DEMO_GROUPS = {
    "ПО и облака": ("MSFT", "ORCL", "CRM"),
    "Цифровые платформы": ("GOOGL", "META", "AMZN"),
    "Полупроводники": ("NVDA", "AMD", "AVGO"),
    "Розничная торговля": ("COST", "WMT", "TGT"),
}
DEMO_TICKERS = tuple(ticker for group in DEMO_GROUPS.values() for ticker in group)
DEMO_FILE = Path(__file__).with_name("annual_demo.json")
ROIC_DEMO_FILE = Path(__file__).with_name("roic_demo.json")
CONCEPTS = {
    "revenue": ("Revenues", "RevenueFromContractWithCustomerExcludingAssessedTax", "SalesRevenueNet"),
    "operating_income": ("OperatingIncomeLoss",),
    "net_income": ("NetIncomeLoss", "ProfitLoss"),
    "cfo": ("NetCashProvidedByUsedInOperatingActivities",),
    "capex": ("PaymentsToAcquirePropertyPlantAndEquipment", "PaymentsToAcquireProductiveAssets"),
    "sbc": ("ShareBasedCompensation",),
    "depreciation": ("DepreciationDepletionAndAmortization", "DepreciationDepletionAndAmortizationPropertyPlantAndEquipment",
                     "DepreciationAmortizationAndAccretionNet"),
    "debt_issued": ("ProceedsFromDebtNetOfIssuanceCosts", "ProceedsFromIssuanceOfLongTermDebt"),
    "debt_repaid": ("RepaymentsOfDebt", "RepaymentsOfLongTermDebt"),
    "diluted_shares": ("WeightedAverageNumberOfDilutedSharesOutstanding",),
}
BALANCE_CONCEPTS = {
    "cash": ("CashAndCashEquivalentsAtCarryingValue",),
    "cash_and_investments": ("CashCashEquivalentsAndShortTermInvestments",),
    "short_investments": ("ShortTermInvestments", "MarketableSecuritiesCurrent",
                          "AvailableForSaleSecuritiesDebtSecuritiesCurrent", "DebtSecuritiesCurrent"),
    "total_debt_all": ("DebtLongtermAndShorttermCombinedAmount",),
    "total_debt_with_leases": ("LongTermDebtAndFinanceLeaseObligations", "LongTermDebtAndCapitalLeaseObligations"),
    "total_debt": ("LongTermDebt",),
    "current_debt_all": ("DebtCurrent",),
    "current_debt": ("LongTermDebtCurrent", "NotesPayableCurrent"),
    "noncurrent_debt": ("LongTermDebtNoncurrent", "LongTermNotesAndLoans", "LongTermNotesPayable"),
    "current_debt_with_leases": ("LongTermDebtAndFinanceLeaseObligationsCurrent", "LongTermDebtAndCapitalLeaseObligationsCurrent"),
    "noncurrent_debt_with_leases": ("LongTermDebtAndFinanceLeaseObligationsNoncurrent",
                                    "LongTermDebtAndCapitalLeaseObligationsNoncurrent"),
    "short_borrowings": ("ShortTermBorrowings", "CommercialPaperAtCarryingValue", "CommercialPaper"),
    "finance_leases": ("FinanceLeaseLiability",),
    "finance_leases_current": ("FinanceLeaseLiabilityCurrent",),
    "finance_leases_noncurrent": ("FinanceLeaseLiabilityNoncurrent",),
    "operating_leases": ("OperatingLeaseLiability",),
    "operating_leases_current": ("OperatingLeaseLiabilityCurrent",),
    "operating_leases_noncurrent": ("OperatingLeaseLiabilityNoncurrent",),
    "lease_commitments": ("LesseeOperatingLeaseLeaseNotYetCommencedLeaseCommitments",),
    "preferred": ("PreferredStockValue", "PreferredStockCarryingValue"),
    "minority": ("MinorityInterest",),
    "shares": ("CommonStockSharesOutstanding",),
}
MATURITY_TAGS = {
    "12 месяцев": "LongTermDebtMaturitiesRepaymentsOfPrincipalInNextTwelveMonths",
    "Год 2": "LongTermDebtMaturitiesRepaymentsOfPrincipalInYearTwo",
    "Год 3": "LongTermDebtMaturitiesRepaymentsOfPrincipalInYearThree",
    "Год 4": "LongTermDebtMaturitiesRepaymentsOfPrincipalInYearFour",
    "Год 5": "LongTermDebtMaturitiesRepaymentsOfPrincipalInYearFive",
    "После 5 лет": "LongTermDebtMaturitiesRepaymentsOfPrincipalAfterYearFive",
}
ROIC_BALANCE_CONCEPTS = {
    **{field: BALANCE_CONCEPTS[field] for field in (
        "cash", "cash_and_investments", "total_debt_all", "total_debt_with_leases",
        "total_debt", "current_debt_all", "current_debt", "noncurrent_debt", "current_debt_with_leases",
        "noncurrent_debt_with_leases", "finance_leases", "finance_leases_current",
        "finance_leases_noncurrent", "minority",
    )},
    # CommercialPaperAtCarryingValue can tag investments held (Oracle FY2021 10-K, Note 3).
    "short_borrowings": ("ShortTermBorrowings", "CommercialPaper"),
    "short_investments": ("ShortTermInvestments", "MarketableSecuritiesCurrent"),
    "short_debt_investments": ("AvailableForSaleSecuritiesDebtSecuritiesCurrent", "DebtSecuritiesCurrent"),
    "equity_with_minority": ("StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest",),
    "equity": ("StockholdersEquity",),
}
SHARE_CONCEPTS = set(CONCEPTS["diluted_shares"]) | set(BALANCE_CONCEPTS["shares"])
CONCEPT_NAMES = ({concept for group in (*CONCEPTS.values(), *BALANCE_CONCEPTS.values(),
                                        *ROIC_BALANCE_CONCEPTS.values()) for concept in group}
                 | set(MATURITY_TAGS.values()))
TICKER_PATTERN = re.compile(r"[A-Z][A-Z0-9]{0,9}(?:[-.][A-Z0-9]{1,2})?")


@dataclass(frozen=True)
class Fact:
    concept: str
    value: float
    start: date | None
    end: date
    filed: date
    accession: str
    form: str = "10-K"
    fiscal_period: str | None = None


@dataclass(frozen=True)
class FiscalPeriod:
    end: date
    filed: date
    accession: str
    values: dict[str, float]

    @property
    def fcf(self) -> float | None:
        cfo, capex = self.values.get("cfo"), self.values.get("capex")
        return None if cfo is None or capex is None else cfo - capex


@dataclass(frozen=True)
class CompanyReport:
    ticker: str
    name: str
    cik: int
    as_of: date
    years: tuple[FiscalPeriod, ...]
    trailing: FiscalPeriod | None = None
    balance: FiscalPeriod | None = None
    maturities: FiscalPeriod | None = None
    quarters: tuple["QuarterActual", ...] = ()
    roic_history: tuple[FiscalPeriod, ...] = ()

    def filing_url(self, year: "FiscalPeriod | QuarterActual") -> str:
        compact = year.accession.replace("-", "")
        return f"https://www.sec.gov/Archives/edgar/data/{self.cik}/{compact}/{year.accession}-index.htm"


def _editions(facts: list[Fact], form: str, as_of: date) -> dict:
    editions: dict[tuple[date, date, date, str], dict[str, float | None]] = {}
    for fact in facts:
        if not (fact.form == form and fact.start is not None and fact.start <= fact.end <= fact.filed <= as_of
                and isfinite(fact.value)
                and re.fullmatch(r"\d{10}-\d{2}-\d{6}", fact.accession)):
            continue
        key = fact.end, fact.filed, fact.start, fact.accession
        values = editions.setdefault(key, {})
        if fact.concept not in values:
            values[fact.concept] = fact.value
        elif values[fact.concept] != fact.value:
            values[fact.concept] = None
    return editions


def _matched_values(values: dict, concepts_by_field: dict = CONCEPTS) -> dict[str, float]:
    matched = {}
    for label, concepts in concepts_by_field.items():
        value = next((values[c] for c in concepts if values.get(c) is not None), None)
        if value is not None and (label not in {"capex", "sbc"} or value >= 0):
            matched[label] = value
    return matched


def select_years(facts: list[Fact], as_of: date) -> tuple[FiscalPeriod, ...]:
    """Use one filing accession per fiscal year to keep all figures on the same basis."""
    years = []
    used = set()
    editions = _editions(facts, "10-K", as_of)
    for (end, filed, start, accession), values in sorted(editions.items(), reverse=True):
        if end in used or not 335 <= (end - start).days <= 395:
            continue
        matched = _matched_values(values)
        if "revenue" not in matched and "cfo" not in matched:
            continue
        years.append(FiscalPeriod(end, filed, accession, matched))
        used.add(end)
        if len(years) == 4:
            break
    return tuple(years)


def select_roic_history(facts: list[Fact], as_of: date) -> tuple[FiscalPeriod, ...]:
    """Match annual earnings and same-date balances from each original 10-K."""
    by_filing = {}
    for (end, filed, start, accession), values in _editions(facts, "10-K", as_of).items():
        if not (335 <= (end - start).days <= 395 and 0 <= (filed - end).days <= 180):
            continue
        if not {"OperatingIncomeLoss", *CONCEPTS["revenue"], *CONCEPTS["cfo"]} & values.keys():
            continue
        by_filing.setdefault((filed, accession), {})[end, start] = values

    history = {}
    for (filed, accession), periods in sorted(by_filing.items()):
        end = max(end for end, _ in periods)
        operating = {
            values["OperatingIncomeLoss"] for (period_end, _), values in periods.items()
            if period_end == end and "OperatingIncomeLoss" in values
        }
        values = {}
        if len(operating) == 1 and None not in operating:
            values["operating_income"] = operating.pop()
        history.setdefault(end, FiscalPeriod(end, filed, accession, values))

    recent = sorted(history.values(), key=lambda period: period.end, reverse=True)[:8]
    balances = {(period.end, period.filed, period.accession): {} for period in recent}
    for fact in facts:
        key = fact.end, fact.filed, fact.accession
        if (key not in balances or fact.form != "10-K" or fact.start is not None
                or not isfinite(fact.value)):
            continue
        if fact.value < 0 and fact.concept not in (
                "StockholdersEquity", "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest",
                "MinorityInterest"):
            continue
        values = balances[key]
        if fact.concept not in values:
            values[fact.concept] = fact.value
        elif values[fact.concept] != fact.value:
            values[fact.concept] = None

    return tuple(FiscalPeriod(
        period.end, period.filed, period.accession,
        {**period.values, **_matched_values(balances[period.end, period.filed, period.accession],
                                           ROIC_BALANCE_CONCEPTS)},
    ) for period in recent)


def select_trailing(facts: list[Fact], years: tuple[FiscalPeriod, ...], as_of: date) -> FiscalPeriod | None:
    if len(years) < 2:
        return None
    latest, prior = years[:2]
    if not 350 <= (latest.end - prior.end).days <= 380:
        return None
    current_start, prior_start = latest.end + timedelta(days=1), prior.end + timedelta(days=1)
    editions = _editions(facts, "10-Q", as_of)
    prior_by_accession = {}
    for end, filed, start, accession in editions:
        if start == prior_start:
            prior_by_accession.setdefault((filed, accession), []).append(end)
    current = [(key, values) for key, values in editions.items()
               if key[2] == current_start and 70 <= (key[0] - current_start).days <= 295]
    for (end, filed, _, accession), values in sorted(current, reverse=True):
        for prior_end in prior_by_accession.get((filed, accession), ()):
            if abs((end - current_start).days - (prior_end - prior_start).days) > 7:
                continue
            current_ytd = _matched_values(values)
            prior_ytd = _matched_values(editions[prior_end, filed, prior_start, accession])
            trailing = {key: annual + current_ytd[key] - prior_ytd[key]
                        for key, annual in latest.values.items()
                        if key != "diluted_shares" and key in current_ytd and key in prior_ytd}
            if {"cfo", "capex"} <= trailing.keys() and trailing["capex"] >= 0:
                if trailing.get("sbc", 0) < 0:
                    trailing.pop("sbc")
                return FiscalPeriod(end, filed, accession, trailing)
    return None


def select_instant_facts(facts: list[Fact], as_of: date,
                         annual: FiscalPeriod) -> tuple[FiscalPeriod | None, FiscalPeriod | None]:
    editions: dict[tuple[date, date, str], dict[str, float | None]] = {}
    for fact in facts:
        if (fact.start is not None or not fact.end <= fact.filed <= as_of
                or not isfinite(fact.value) or fact.value < 0
                or not re.fullmatch(r"\d{10}-\d{2}-\d{6}", fact.accession)):
            continue
        values = editions.setdefault((fact.end, fact.filed, fact.accession), {})
        if fact.concept not in values:
            values[fact.concept] = fact.value
        elif values[fact.concept] != fact.value:
            values[fact.concept] = None

    balance = None
    for (end, filed, accession), values in sorted(editions.items(), reverse=True):
        matched = _matched_values(values, BALANCE_CONCEPTS)
        if end >= annual.end and {"cash", "cash_and_investments"} & matched.keys():
            balance = FiscalPeriod(end, filed, accession, matched)
            break
    annual_row = editions.get((annual.end, annual.filed, annual.accession), {})
    schedule = _matched_values(annual_row, {name: (tag,) for name, tag in MATURITY_TAGS.items()})
    maturities = FiscalPeriod(annual.end, annual.filed, annual.accession, schedule) if schedule else None
    return balance, maturities


def extract_company_facts(payload: dict) -> list[Fact]:
    """Parse only the consolidated US GAAP facts needed for the offline extract."""
    result = []
    concepts = payload["facts"].get("us-gaap", {})
    for concept in CONCEPT_NAMES:
        unit = "shares" if concept in SHARE_CONCEPTS else "USD"
        for row in concepts.get(concept, {}).get("units", {}).get(unit, []):
            if row.get("form") in {"10-K", "10-Q"} and all(
                    row.get(field) for field in ("end", "filed", "accn")):
                result.append(Fact(
                    concept, float(row["val"]), date.fromisoformat(row["start"]) if row.get("start") else None,
                    date.fromisoformat(row["end"]), date.fromisoformat(row["filed"]), row["accn"], row["form"],
                    row.get("fp"),
                ))
    return result


@st.cache_data(show_spinner=False)
def load_demo() -> dict[str, CompanyReport]:
    from research.quarter_history import load_demo_quarter_history

    payload = json.loads(DEMO_FILE.read_text(encoding="utf-8"))
    as_of = date.fromisoformat(payload["as_of"])
    quarters = load_demo_quarter_history(as_of)
    roic_payload = json.loads(ROIC_DEMO_FILE.read_text(encoding="utf-8"))
    roic_rows = roic_payload["companies"] if roic_payload["as_of"] == as_of.isoformat() else {}
    return {
        ticker: CompanyReport(
            ticker, item["name"], item["cik"], as_of,
            tuple(FiscalPeriod(date.fromisoformat(row["end"]), date.fromisoformat(row["filed"]),
                             row["accession"], row["values"]) for row in item["years"]),
            _demo_period(item.get("trailing")), _demo_period(item.get("balance")),
            _demo_period(item.get("maturities")), quarters.get(ticker, ()),
            tuple(_demo_period(row) for row in roic_rows.get(ticker, ())),
        )
        for ticker, item in payload["companies"].items()
    }


def _demo_period(row: dict | None) -> FiscalPeriod | None:
    if row is None:
        return None
    return FiscalPeriod(date.fromisoformat(row["end"]), date.fromisoformat(row["filed"]),
                        row["accession"], row["values"])


@st.cache_data(ttl=3600, show_spinner=False)
def load_live(ticker: str, as_of: date) -> CompanyReport:
    """EdgarTools resolves a ticker and retrieves SEC facts with its fair-access client."""
    os.environ.setdefault("EDGAR_LOCAL_DATA_DIR", str(DEMO_FILE.parent.parent / "data" / "edgar"))
    os.environ.setdefault("EDGAR_HTTP_TIMEOUT", "8")
    from edgar import Company

    from research.quarter_history import select_quarter_history
    if not TICKER_PATTERN.fullmatch(ticker):
        raise ValueError("Некорректный тикер.")
    company = Company(ticker)
    facts = company.get_facts()
    if facts is None:
        raise ValueError("SEC не вернула стандартизированные данные.")
    relevant = []
    for fact in facts.query().by_form_type(["10-K", "10-Q"]).execute():
        prefix, _, concept = fact.concept.partition(":")
        unit = "shares" if concept in SHARE_CONCEPTS else "USD"
        if (prefix == "us-gaap" and concept in CONCEPT_NAMES and fact.unit == unit
                and fact.period_end and fact.filing_date and fact.accession
                and fact.numeric_value is not None):
            relevant.append(Fact(
                concept, float(fact.numeric_value), fact.period_start, fact.period_end,
                fact.filing_date, fact.accession, fact.form_type, getattr(fact, "fiscal_period", None),
            ))
    years = select_years(relevant, as_of)
    if not years:
        raise ValueError("Годовые данные 10-K в USD отсутствуют.")
    balance, maturities = select_instant_facts(relevant, as_of, years[0])
    # Supplement only the same verified filings. Older disclosures never roll forward.
    if ticker in {"ORCL", "NVDA"}:
        checked = load_demo().get(ticker)
        if (checked and checked.cik == int(company.cik) and balance and checked.balance
                and checked.balance.accession == balance.accession
                and checked.balance.end == balance.end and "lease_commitments" in checked.balance.values):
            balance = FiscalPeriod(balance.end, balance.filed, balance.accession, {
                "lease_commitments": checked.balance.values["lease_commitments"], **balance.values,
            })
        if (maturities is None and checked and checked.cik == int(company.cik) and checked.maturities
                and checked.maturities.accession == years[0].accession and checked.maturities.end == years[0].end):
            maturities = checked.maturities
    return CompanyReport(ticker, company.name, int(company.cik), as_of, years,
                         select_trailing(relevant, years, as_of), balance, maturities,
                         select_quarter_history(relevant, as_of), select_roic_history(relevant, as_of))
