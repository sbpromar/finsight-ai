"""Investment case and analyst snapshots."""
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import date, datetime, timezone
from math import isfinite
import re
from zoneinfo import ZoneInfo

import pandas as pd

RATING_COLUMNS = ("strongBuy", "buy", "hold", "sell", "strongSell")
NEW_YORK = ZoneInfo("America/New_York")


@dataclass(frozen=True)
class MarginAssessment:
    maximum_capitalization: float | None
    observed_margin: float | None
    status: str
    above_conservative: bool | None = None


def assess_margin_of_safety(base_value: float, conservative_value: float | None,
                            capitalization: float, required_margin: float) -> MarginAssessment:
    if not 0 <= required_margin < 1:
        raise ValueError("Запас прочности должен быть от 0 до 100%.")
    if not isfinite(base_value) or base_value <= 0:
        return MarginAssessment(None, None, "no_positive_value")

    maximum = base_value * (1 - required_margin)
    if not isfinite(capitalization) or capitalization <= 0:
        return MarginAssessment(maximum, None, "no_price")

    observed = 1 - capitalization / base_value
    if capitalization > base_value:
        status = "above_base_value"
    elif capitalization > maximum:
        status = "below_required_margin"
    else:
        status = "within_threshold"
    above_conservative = (capitalization > conservative_value
                          if conservative_value is not None and isfinite(conservative_value) else None)
    return MarginAssessment(maximum, observed, status, above_conservative)


@dataclass(frozen=True)
class RatingPeriod:
    period: str
    counts: tuple[int, ...]


@dataclass(frozen=True)
class RatingChange:
    date: date
    firm: str
    previous: str | None
    current: str | None
    action: str | None


@dataclass(frozen=True)
class PriceTargets:
    currency: str
    low: float | None
    median: float | None
    high: float | None
    current: float | None


@dataclass(frozen=True)
class AnalystSnapshot:
    fetched_at: datetime
    periods: tuple[RatingPeriod, ...]
    changes: tuple[RatingChange, ...]
    targets: PriceTargets | None


def _get_component(read: Callable):
    # Yahoo serves the three components separately. A failure only affects one section.
    try:
        return read()
    except Exception:
        return None


def _text(value) -> str | None:
    return value.strip() if isinstance(value, str) and value.strip() else None


def _finite_number(value) -> float | None:
    try:
        parsed = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return parsed if isfinite(parsed) else None


def _counts(rows: pd.DataFrame | None) -> tuple[RatingPeriod, ...]:
    if not isinstance(rows, pd.DataFrame):
        return ()
    periods = []
    for row in rows.to_dict("records"):
        period = _text(row.get("period"))
        values = tuple(_finite_number(row.get(column)) for column in RATING_COLUMNS)
        if period and re.fullmatch(r"(?:0|-\d+)m", period) and all(
            value is not None and value >= 0 and value.is_integer() for value in values
        ):
            periods.append(RatingPeriod(period, tuple(int(value) for value in values)))
    return tuple(sorted(periods, key=lambda row: int(row.period[:-1]), reverse=True))


def _rating_date(value: object) -> date | None:
    if isinstance(value, str):
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}(?:[T ].+)?", value):
            return None
        try:
            value = date.fromisoformat(value) if len(value) == 10 else datetime.fromisoformat(value)
        except ValueError:
            return None
    if isinstance(value, datetime):
        if pd.isna(value):
            return None
        # yfinance converts epoch seconds to timezone-naive UTC datetimes.
        if value.utcoffset() is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.astimezone(NEW_YORK).date()
    return value if isinstance(value, date) else None


def _changes(rows: pd.DataFrame | None) -> tuple[RatingChange, ...]:
    if not isinstance(rows, pd.DataFrame) or "Firm" not in rows:
        return ()
    changes = []
    for raw_date, row in zip(rows.index, rows.to_dict("records")):
        day = _rating_date(raw_date)
        firm = _text(row.get("Firm"))
        previous, current, action = (_text(row.get(key)) for key in ("FromGrade", "ToGrade", "Action"))
        if day is not None and firm and (current or action):
            changes.append(RatingChange(day, firm, previous, current, action))
    return tuple(dict.fromkeys(sorted(changes, key=lambda row: row.date, reverse=True)))


def _price_targets(values: Mapping | None, currency: str | None) -> PriceTargets | None:
    if not isinstance(values, Mapping) or not currency or not re.fullmatch(r"[A-Z]{3}", currency):
        return None
    low, median, high, current = (_finite_number(values.get(key)) for key in ("low", "median", "high", "current"))
    low, median, high, current = tuple(number if number is not None and number > 0 else None
                                       for number in (low, median, high, current))
    published = [number for number in (low, median, high) if number is not None]
    if not published or published != sorted(published):
        return None
    return PriceTargets(currency, low, median, high, current)


def analyst_snapshot(ticker) -> AnalystSnapshot:
    """Normalize Yahoo observations, retaining the supplied dates and no synthetic consensus."""
    periods = _counts(_get_component(ticker.get_recommendations))
    changes = _changes(_get_component(ticker.get_upgrades_downgrades))
    values = _get_component(ticker.get_analyst_price_targets)
    currency = _text(_get_component(lambda: ticker.fast_info["currency"])) if values else None
    targets = _price_targets(values, currency)
    return AnalystSnapshot(datetime.now(timezone.utc), periods, changes, targets)
