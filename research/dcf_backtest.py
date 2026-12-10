"""Reproduce the first terminal cash flow using original SEC filing vintages."""
from dataclasses import dataclass
from datetime import date, timedelta
from functools import lru_cache
import json
from math import isclose
from pathlib import Path
from statistics import mean, median

from research.filings import CONCEPTS, Fact, _editions, extract_company_facts, select_roic_history
from research.roic import incremental_roic
from research.valuation import HORIZON, funded_equity_dcf, stable_cash_flow

BACKTEST_FILE = Path(__file__).with_name("dcf_backtest_demo.json")
TAX = .25
FIXED_ROIC = .12
EXPLICIT_GROWTH = .05
TERMINAL_GROWTH = .025
WACC = .10
TARGET_YEAR = HORIZON + 1
CFO_TAG = CONCEPTS["cfo"][0]
EBIT_TAG = CONCEPTS["operating_income"][0]
CAPEX_TAGS = CONCEPTS["capex"]
INTEREST_TAGS = ("InterestExpenseDebt", "InterestExpenseNonoperating", "InterestExpense", "InterestAndDebtExpense")
_ANNUAL_MARKERS = {EBIT_TAG, CFO_TAG, *CONCEPTS["revenue"], *CONCEPTS["net_income"]}

FISCAL_GAP = "Разрыв или смена календаря финансовых лет"
MISSING_BASE = "Нет исходной годовой операционной прибыли или CFO"
MISSING_ACTUAL = "Нет годового CFO в целевой 10-K"
MISSING_CAPEX = "Нет сопоставимого денежного CapEx в двух формах"
MISSING_INTEREST = "Нет сопоставимого процентного расхода по долгу в двух формах"
NONPOSITIVE_BASE = "Неположительный исходный NOPAT или FCFF"
NO_ROIC = "Недостаточно исторических окон для медианы ROIC"
INVALID_ROIC = "Историческая медиана ROIC не выше долгосрочного роста"


@dataclass(frozen=True)
class Filing:
    start: date
    end: date
    filed: date
    accession: str
    values: dict[str, float]


@dataclass(frozen=True)
class ROICEvidence:
    start_year_end: date
    end_year_end: date
    start_filed: date
    end_filed: date
    start_accession: str
    end_accession: str
    delta_nopat: float
    delta_capital: float
    rate: float


@dataclass(frozen=True)
class BacktestRow:
    ticker: str
    cik: int
    origin: Filing
    actual: Filing
    capex_tag: str
    interest_tag: str
    roic_windows: tuple[ROICEvidence, ...]

    @property
    def historical_roic(self) -> float:
        return median(window.rate for window in self.roic_windows)

    def fcff(self, filing: Filing) -> float:
        values = filing.values
        return values[CFO_TAG] - values[self.capex_tag] + values[self.interest_tag] * (1 - TAX)

    def terminal_flow(self, roic: float) -> float:
        year_five_nopat = self.origin.values[EBIT_TAG] * (1 - TAX) * (1 + EXPLICIT_GROWTH) ** HORIZON
        return stable_cash_flow(year_five_nopat, TERMINAL_GROWTH, roic).cash_flow

    def enterprise_value(self, roic: float) -> float:
        return funded_equity_dcf(self.fcff(self.origin), EXPLICIT_GROWTH, WACC, TERMINAL_GROWTH,
                                 terminal_flow=self.terminal_flow(roic)).amount

    def filing_url(self, accession: str) -> str:
        compact = accession.replace("-", "")
        return f"https://www.sec.gov/Archives/edgar/data/{self.cik}/{compact}/{accession}-index.htm"


@dataclass(frozen=True)
class CompanyBacktest:
    ticker: str
    annual_filings: int
    subsequent_filings_missing: int
    excluded: dict[str, int]
    rows: tuple[BacktestRow, ...]


@dataclass(frozen=True)
class BacktestSnapshot:
    as_of: date
    companies: dict[str, CompanyBacktest]

    @property
    def rows(self) -> tuple[BacktestRow, ...]:
        return tuple(row for company in self.companies.values() for row in company.rows)


@dataclass(frozen=True)
class BacktestScore:
    observations: int
    fixed_mae: float
    historical_mae: float
    fixed_wape: float | None
    historical_wape: float | None
    fixed_wins: int
    historical_wins: int
    ties: int


def extract_backtest_facts(payload: dict) -> list[Fact]:
    """Reuse the annual extraction and include only the accrual interest concepts needed here."""
    facts = extract_company_facts(payload)
    concepts = payload["facts"].get("us-gaap", {})
    for concept in INTEREST_TAGS:
        for row in concepts.get(concept, {}).get("units", {}).get("USD", []):
            if row.get("form") == "10-K" and all(row.get(field) for field in ("start", "end", "filed", "accn")):
                facts.append(Fact(
                    concept, float(row["val"]), date.fromisoformat(row["start"]),
                    date.fromisoformat(row["end"]), date.fromisoformat(row["filed"]), row["accn"],
                ))
    return facts


def original_filings(facts: list[Fact], as_of: date) -> tuple[Filing, ...]:
    """Use the first report of each filing's own annual period, without backfilling its fields."""
    by_filing = {}
    for (end, filed, start, accession), values in _editions(facts, "10-K", as_of).items():
        if 335 <= (end - start).days <= 395 and 0 <= (filed - end).days <= 180:
            by_filing.setdefault((filed, accession), {}).setdefault(end, {})[start] = values

    originals = {}
    for (filed, accession), by_end in sorted(by_filing.items()):
        end = max(by_end)
        periods = by_end[end]
        if end in originals or not any(_ANNUAL_MARKERS & values.keys() for values in periods.values()):
            continue
        start = min(periods)
        # An alternative annual start is a different period, even when the end and accession agree.
        values = {tag: value for tag, value in periods[start].items() if value is not None} if len(periods) == 1 else {}
        originals[end] = Filing(start, end, filed, accession, values)
    return tuple(originals[end] for end in sorted(originals))


def _known_tag(origin: Filing, tags: tuple[str, ...]) -> str | None:
    return next((tag for tag in tags if origin.values.get(tag, -1) >= 0), None)


def _paired_inputs(origin: Filing, actual: Filing) -> tuple[str | None, str | None, str | None]:
    capex_tag = _known_tag(origin, CAPEX_TAGS)
    interest_tag = _known_tag(origin, INTEREST_TAGS)
    if not {CFO_TAG, EBIT_TAG} <= origin.values.keys():
        return capex_tag, interest_tag, MISSING_BASE
    if CFO_TAG not in actual.values:
        return capex_tag, interest_tag, MISSING_ACTUAL
    if capex_tag is None or actual.values.get(capex_tag, -1) < 0:
        return capex_tag, interest_tag, MISSING_CAPEX
    if interest_tag is None or actual.values.get(interest_tag, -1) < 0:
        return capex_tag, interest_tag, MISSING_INTEREST
    forecast_base = origin.values[CFO_TAG] - origin.values[capex_tag] + origin.values[interest_tag] * (1 - TAX)
    reason = NONPOSITIVE_BASE if forecast_base <= 0 or origin.values[EBIT_TAG] <= 0 else None
    return capex_tag, interest_tag, reason


def _roic_inputs(facts: list[Fact], origin: Filing) -> tuple[tuple[ROICEvidence, ...], str | None]:
    known = select_roic_history(facts, origin.filed)
    known = tuple(period for period in known if period.end <= origin.end)
    history = incremental_roic(known, TAX)
    if history.median is None:
        return (), NO_ROIC
    if history.median <= TERMINAL_GROWTH:
        return (), INVALID_ROIC
    windows = tuple(ROICEvidence(window.start.end, window.end.end, window.start.filed, window.end.filed,
                                 window.start.accession, window.end.accession, window.delta_nopat,
                                 window.delta_capital, window.rate)
                    for window in history.windows if window.rate is not None)
    return windows, None


def build_company_backtest(ticker: str, cik: int, facts: list[Fact], as_of: date) -> CompanyBacktest:
    filings = original_filings(facts, as_of)
    excluded = {}
    rows = []
    for index, (origin, actual) in enumerate(zip(filings, filings[TARGET_YEAR:])):
        periods = filings[index:index + TARGET_YEAR + 1]
        if any(later.start != earlier.end + timedelta(days=1) or not 350 <= (later.end - earlier.end).days <= 380
               for earlier, later in zip(periods, periods[1:])) or actual.filed <= origin.filed:
            reason = FISCAL_GAP
        else:
            capex_tag, interest_tag, reason = _paired_inputs(origin, actual)
            if reason is None:
                windows, reason = _roic_inputs(facts, origin)
                if reason is None:
                    source = Filing(origin.start, origin.end, origin.filed, origin.accession,
                                    {tag: origin.values[tag] for tag in (EBIT_TAG, CFO_TAG, capex_tag, interest_tag)})
                    target = Filing(actual.start, actual.end, actual.filed, actual.accession,
                                    {tag: actual.values[tag] for tag in (CFO_TAG, capex_tag, interest_tag)})
                    rows.append(BacktestRow(ticker, cik, source, target, capex_tag, interest_tag, windows))
        if reason is not None:
            excluded[reason] = excluded.get(reason, 0) + 1
    return CompanyBacktest(ticker, len(filings), min(len(filings), TARGET_YEAR), excluded, tuple(rows))


def score_backtest(rows: tuple[BacktestRow, ...]) -> BacktestScore | None:
    if not rows:
        return None
    errors = []
    actual_magnitudes = []
    for row in rows:
        actual = row.fcff(row.actual)
        errors.append((abs(row.terminal_flow(FIXED_ROIC) - actual),
                       abs(row.terminal_flow(row.historical_roic) - actual)))
        actual_magnitudes.append(abs(actual))
    fixed, historical = zip(*errors)
    denominator = sum(actual_magnitudes)
    fixed_wape = sum(fixed) / denominator if denominator else None
    historical_wape = sum(historical) / denominator if denominator else None
    fixed_wins = sum(a < b and not isclose(a, b, rel_tol=0, abs_tol=.01) for a, b in errors)
    historical_wins = sum(a > b and not isclose(a, b, rel_tol=0, abs_tol=.01) for a, b in errors)
    return BacktestScore(len(rows), mean(fixed), mean(historical), fixed_wape, historical_wape,
                         fixed_wins, historical_wins, len(rows) - fixed_wins - historical_wins)


def _filing_from_row(row: dict) -> Filing:
    return Filing(*(date.fromisoformat(row[key]) for key in ("start", "end", "filed")),
                  row["accession"], row["values"])


def _evidence_from_row(row: dict) -> ROICEvidence:
    dates = ("start_year_end", "end_year_end", "start_filed", "end_filed")
    rest = ("start_accession", "end_accession", "delta_nopat", "delta_capital", "rate")
    return ROICEvidence(*(date.fromisoformat(row[key]) for key in dates), *(row[key] for key in rest))


@lru_cache(maxsize=1)
def load_backtest() -> BacktestSnapshot:
    payload = json.loads(BACKTEST_FILE.read_text(encoding="utf-8"))
    companies = {}
    for ticker, company in payload["companies"].items():
        rows = tuple(BacktestRow(
            ticker, item["cik"], _filing_from_row(item["origin"]), _filing_from_row(item["actual"]),
            item["capex_tag"], item["interest_tag"], tuple(map(_evidence_from_row, item["roic_windows"])),
        ) for item in company["rows"])
        companies[ticker] = CompanyBacktest(ticker, company["annual_filings"],
                                           company["subsequent_filings_missing"], company["excluded"], rows)
    return BacktestSnapshot(date.fromisoformat(payload["as_of"]), companies)
