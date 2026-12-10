"""As-reported, standalone quarters from consolidated SEC facts."""
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, timedelta
import json
from pathlib import Path

from research.filings import CONCEPTS, Fact, _editions

QUARTER_FIELDS = {name: CONCEPTS[name] for name in ("revenue", "operating_income", "cfo", "capex")}
QUARTER_CONCEPTS = {concept for group in QUARTER_FIELDS.values() for concept in group}
DEMO_FILE = Path(__file__).with_name("quarter_history_demo.json")
ONE_DAY = timedelta(days=1)
YTD_LENGTHS = {1: (70, 120), 2: (145, 211), 3: (225, 304), 4: (335, 395)}


@dataclass(frozen=True)
class QuarterActual:
    end: date
    filed: date
    accession: str
    fiscal_quarter: int
    values: dict[str, float]
    source_accessions: tuple[str, ...] = ()
    start: date | None = None
    fiscal_year_start: date | None = None

    @property
    def fcf(self) -> float | None:
        if {"cfo", "capex"} <= self.values.keys():
            return self.values["cfo"] - self.values["capex"]
        return None

    @property
    def form(self) -> str:
        return "10-K" if self.fiscal_quarter == 4 else "10-Q"


@dataclass(frozen=True)
class _OriginalFiling:
    end: date
    filed: date
    accession: str
    form: str
    periods: dict[date, dict[str, float | None]]
    disclosed_quarter: int | None


def _duration_quarter(start: date, end: date) -> int | None:
    length = (end - start).days
    return next((quarter for quarter, (low, high) in YTD_LENGTHS.items() if low <= length <= high), None)


def _filings(facts: list[Fact], as_of: date) -> list[_OriginalFiling]:
    selected = [fact for fact in facts if fact.concept in QUARTER_CONCEPTS]
    labels = defaultdict(set)
    for fact in selected:
        if fact.filed <= as_of and fact.fiscal_period in {"Q1", "Q2", "Q3"}:
            labels[fact.accession].add(int(fact.fiscal_period[-1]))
    originals = {}
    for form in ("10-Q", "10-K"):
        by_filing = defaultdict(lambda: defaultdict(dict))
        for (end, filed, start, accession), values in _editions(selected, form, as_of).items():
            if 0 <= (filed - end).days <= 180:
                by_filing[filed, accession][end][start] = values
        for (filed, accession), by_end in sorted(by_filing.items()):
            end = max(by_end)
            if form == "10-K" and not any(_duration_quarter(start, end) == 4 for start in by_end[end]):
                continue
            if form == "10-Q" and not any(_duration_quarter(start, end) in (1, 2, 3) for start in by_end[end]):
                continue
            label = next(iter(labels[accession])) if len(labels[accession]) == 1 else None
            originals.setdefault((end, form), _OriginalFiling(end, filed, accession, form, by_end[end], label))
    return sorted(originals.values(), key=lambda filing: (filing.end, filing.filed, filing.accession))


def _fiscal_basis(filing: _OriginalFiling, known_start: date | None) -> tuple[int, date | None] | None:
    candidates = {
        start: quarter for start in filing.periods
        if (quarter := _duration_quarter(start, filing.end)) in ((4,) if filing.form == "10-K" else (1, 2, 3))
    }
    if filing.form == "10-Q" and known_start is not None:
        quarter = _duration_quarter(known_start, filing.end)
        if quarter in (1, 2, 3) and filing.disclosed_quarter in (None, quarter):
            return quarter, known_start
    if filing.disclosed_quarter and filing.form == "10-Q":
        for start, quarter in candidates.items():
            if quarter == filing.disclosed_quarter:
                return quarter, start
        # A quarter-only filing can disclose its number while the fiscal year start is unavailable.
        return filing.disclosed_quarter, None
    if candidates:
        start = min(candidates)
        return candidates[start], start
    return None


def _standalone_start(filing: _OriginalFiling, fiscal_start: date | None,
                      previous: _OriginalFiling | None, quarter: int) -> date | None:
    if quarter == 1:
        return fiscal_start
    if previous is not None:
        start = previous.end + ONE_DAY
        return start if 62 <= (filing.end - start).days <= 129 else None
    candidates = [start for start in filing.periods
                  if start != fiscal_start and 62 <= (filing.end - start).days <= 129]
    return candidates[0] if len(candidates) == 1 else None


def _values(filing: _OriginalFiling, start: date | None, fiscal_start: date | None,
            previous: _OriginalFiling | None) -> tuple[dict[str, float], bool]:
    direct = filing.periods.get(start, {})
    current_ytd = filing.periods.get(fiscal_start, {})
    earlier_ytd = previous.periods.get(fiscal_start, {}) if previous is not None else {}
    values = {}
    used_previous = False
    for name, concepts in QUARTER_FIELDS.items():
        found = next((value for concept in concepts if (value := direct.get(concept)) is not None
                      and (name != "capex" or value >= 0)), None)
        if found is not None:
            values[name] = found
            continue
        for concept in concepts:
            current, earlier = current_ytd.get(concept), earlier_ytd.get(concept)
            if current is None or earlier is None:
                continue
            difference = current - earlier
            if name == "capex" and difference < 0:
                continue
            values[name] = difference
            used_previous = True
            break
    return values, used_previous


def select_quarter_history(facts: list[Fact], as_of: date, limit: int = 12) -> tuple[QuarterActual, ...]:
    """Use each period's original filing. Borrow only compatible earlier YTD values available then."""
    if limit <= 0:
        return ()
    by_fiscal_quarter = {}
    history = {}
    last_annual = None
    for filing in _filings(facts, as_of):
        known_start = last_annual.end + ONE_DAY if last_annual and last_annual.filed <= filing.filed else None
        basis = _fiscal_basis(filing, known_start)
        if basis is None:
            continue
        quarter, fiscal_start = basis
        previous = by_fiscal_quarter.get((fiscal_start, quarter - 1)) if fiscal_start else None
        if previous is not None and not 62 <= (filing.end - previous.end).days <= 130:
            previous = None
        if previous is not None and previous.filed > filing.filed:
            previous = None
        start = _standalone_start(filing, fiscal_start, previous, quarter)
        values, used_previous = _values(filing, start, fiscal_start, previous)
        sources = (filing.accession, previous.accession) if used_previous else (filing.accession,)
        actual = QuarterActual(filing.end, filing.filed, filing.accession, quarter, values, sources, start, fiscal_start)
        # A current 10-K is authoritative for a fiscal Q4 when the same end also appears in a 10-Q.
        if quarter == 4 or filing.end not in history:
            history[filing.end] = actual
        if fiscal_start:
            by_fiscal_quarter[fiscal_start, quarter] = filing
        if quarter == 4:
            last_annual = filing
    return tuple(sorted(history.values(), key=lambda item: item.end, reverse=True)[:limit])


def load_demo_quarter_history(as_of: date) -> dict[str, tuple[QuarterActual, ...]]:
    if not DEMO_FILE.exists():
        return {}
    payload = json.loads(DEMO_FILE.read_text(encoding="utf-8"))
    if payload["as_of"] != as_of.isoformat():
        return {}
    return {
        ticker: tuple(QuarterActual(
            date.fromisoformat(row["end"]), date.fromisoformat(row["filed"]), row["accession"],
            row["fiscal_quarter"], row["values"], tuple(row["source_accessions"]),
            date.fromisoformat(row["start"]) if row["start"] else None,
            date.fromisoformat(row["fiscal_year_start"]) if row["fiscal_year_start"] else None,
        ) for row in rows)
        for ticker, rows in payload["companies"].items()
    }
