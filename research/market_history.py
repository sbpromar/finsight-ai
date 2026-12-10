"""Choose complete provider histories and compare like-for-like US daily returns."""
from collections.abc import Callable, Sequence
from dataclasses import dataclass
import os

import exchange_calendars as xcals
import numpy as np
import pandas as pd
import requests

from research.filings import TICKER_PATTERN
from research.forecast import NEW_YORK
from research.risk import compare_history

ALPACA_BARS = "https://data.alpaca.markets/v2/stocks/bars"
ALPACA_DOCS = "https://docs.alpaca.markets/us/reference/stockbars"
YAHOO = "Yahoo Finance"
ALPACA = "Alpaca"


class MarketDataError(ValueError):
    """Provider details written for the UI, with no request credentials."""


@dataclass(frozen=True)
class MarketHistory:
    source: str
    prices: tuple[pd.Series, ...]

    @property
    def through(self) -> pd.Timestamp:
        return min(series.index[-1] for series in self.prices)

    @property
    def started(self) -> pd.Timestamp:
        return max(series.index[0] for series in self.prices)

    def covers(self, months: int | None) -> bool:
        return months is None or self.started <= (
            self.through - pd.DateOffset(months=months) + pd.Timedelta(days=7)
        )


@dataclass(frozen=True)
class ReturnDifference:
    count: int
    first: pd.Timestamp
    last: pd.Timestamp
    mean_absolute: float
    max_absolute: float


@dataclass(frozen=True)
class HistorySelection:
    history: MarketHistory | None
    notes: tuple[str, ...]
    differences: tuple[ReturnDifference | None, ...] = ()


def alpaca_feed() -> str | None:
    if not all(os.getenv(name, "").strip() for name in ("APCA_API_KEY_ID", "APCA_API_SECRET_KEY")):
        return None
    return (os.getenv("ALPACA_STOCK_FEED", "").strip() or "iex").lower()


def _calendar(start: pd.Timestamp, end: pd.Timestamp):
    pad = pd.Timedelta(days=14)
    return xcals.get_calendar("XNYS", start=start - pad, end=end + pad)


def fetch_alpaca_history(tickers: tuple[str, ...], cutoff: pd.Timestamp,
                         years: int) -> tuple[pd.Series, ...]:
    feed = alpaca_feed()
    if feed is None:
        raise MarketDataError("Настройте доступ Alpaca или загрузите CSV.")
    if feed not in {"iex", "sip"}:
        raise MarketDataError("Для Alpaca выберите ленту IEX или SIP.")
    if not tickers or not all(TICKER_PATTERN.fullmatch(ticker) for ticker in tickers):
        raise MarketDataError("Для Alpaca нужен тикер акции США в формате поставщика.")
    symbols = tuple(ticker.replace("-", ".") for ticker in tickers)
    start = cutoff - pd.DateOffset(years=years)
    close = _calendar(cutoff, cutoff).session_close(cutoff)
    params = {
        "symbols": ",".join(dict.fromkeys(symbols)), "timeframe": "1Day",
        "start": start.tz_localize(NEW_YORK).isoformat(), "end": close.isoformat(),
        "adjustment": "split,dividend", "currency": "USD", "feed": feed, "limit": 10000,
    }
    headers = {
        "APCA-API-KEY-ID": os.environ["APCA_API_KEY_ID"].strip(),
        "APCA-API-SECRET-KEY": os.environ["APCA_API_SECRET_KEY"].strip(),
    }
    records = {symbol: [] for symbol in symbols}
    seen_tokens = set()
    try:
        for _ in range(20):
            response = requests.get(ALPACA_BARS, params=params.copy(), headers=headers, timeout=10,
                                    allow_redirects=False)
            if response.status_code in {401, 403}:
                raise MarketDataError("Доступ к ленте Alpaca не подтверждён.")
            if response.status_code != 200:
                raise MarketDataError("Alpaca не вернула котировки.")
            payload = response.json()
            bars = payload.get("bars") or {}
            for symbol in records:
                records[symbol].extend((bar["t"], float(bar["c"])) for bar in bars.get(symbol, []))
            token = payload.get("next_page_token")
            if not token:
                break
            if not isinstance(token, str) or token in seen_tokens:
                raise MarketDataError("Alpaca вернула незавершённую историю.")
            seen_tokens.add(token)
            params["page_token"] = token
        else:
            raise MarketDataError("Alpaca вернула незавершённую историю.")
        histories = {}
        for symbol, rows in records.items():
            if not rows:
                raise MarketDataError(f"Alpaca не вернула котировки {symbol}.")
            stamps, values = zip(*rows)
            dates = pd.to_datetime(stamps, format="ISO8601", utc=True).tz_convert(NEW_YORK)
            dates = dates.tz_localize(None).normalize()
            histories[symbol] = pd.Series(values, index=dates, dtype=float)
        return tuple(histories[symbol] for symbol in symbols)
    except MarketDataError:
        raise
    except (requests.RequestException, AttributeError, KeyError, TypeError, ValueError, OverflowError):
        raise MarketDataError("Alpaca не вернула пригодную дневную историю.") from None


def _validate(series: pd.Series, cutoff: pd.Timestamp, minimum: int, complete: bool) -> pd.Series:
    if not isinstance(series, pd.Series) or not isinstance(series.index, pd.DatetimeIndex):
        raise MarketDataError("Нет дат дневных закрытий.")
    dates = series.index.tz_localize(None).normalize()
    if dates.hasnans or dates.duplicated().any():
        raise MarketDataError("Получены пропущенные или повторяющиеся даты закрытия.")
    result = pd.Series(series.to_numpy(dtype=float), index=dates, dtype=float).sort_index().loc[:cutoff]
    if len(result) < minimum:
        raise MarketDataError(f"Для расчёта нужно не менее {minimum} дневных закрытий.")
    if not np.isfinite(result.to_numpy()).all() or (result <= 0).any():
        raise MarketDataError("Получены недопустимые цены закрытия.")
    if complete:
        start, end = result.index[[0, -1]]
        sessions = _calendar(start, end).sessions_in_range(start, end).tz_localize(None)
        if not result.index.equals(sessions):
            raise MarketDataError("Даты ряда не совпали с календарём сессий NYSE.")
    return result


def _return_difference(first: pd.Series, second: pd.Series) -> ReturnDifference | None:
    dates = _calendar(min(first.index[0], second.index[0]), max(first.index[-1], second.index[-1])).sessions
    common = pd.concat([first, second], axis=1).reindex(dates).pct_change(fill_method=None).dropna()
    if common.empty:
        return None
    difference = abs(common.iloc[:, 0] - common.iloc[:, 1])
    return ReturnDifference(len(difference), difference.index[0], difference.index[-1],
                            float(difference.mean()), float(difference.max()))


def choose_market_history(sources: Sequence[tuple[str, Callable[[], tuple[pd.Series, ...]]]],
                          cutoff: pd.Timestamp, minimum: int, *, complete: bool = True,
                          compare: bool = False, lookback_months: int | None = None) -> HistorySelection:
    histories = []
    notes = []
    for source, fetch in sources:
        try:
            prices = tuple(_validate(series, cutoff, minimum, complete) for series in fetch())
            if not prices:
                raise MarketDataError("Нет котировок.")
            if len(prices) == 2:
                if lookback_months is not None:
                    try:
                        compare_history(*prices, months=lookback_months)
                    except ValueError as exc:
                        raise MarketDataError(str(exc)) from None
                elif len(pd.concat(prices, axis=1).dropna()) < minimum:
                    raise MarketDataError("Недостаточно общих закрытий для акции и SPY.")
        except MarketDataError as exc:
            notes.append(f"{source}. {exc}")
            continue
        except Exception:
            notes.append(f"{source} не вернул историю.")
            continue
        history = MarketHistory(source, prices)
        histories.append(history)
        if history.through < cutoff:
            notes.append(f"{source}. Последнее общее закрытие {history.through:%d.%m.%Y}.")
        if not history.covers(lookback_months):
            notes.append(f"{source}. Доступный ряд начинается {history.started:%d.%m.%Y}.")
        if history.through == cutoff and history.covers(lookback_months) and not compare:
            break
    def preference(history: MarketHistory):
        complete_window = history.covers(lookback_months)
        return history.through, complete_window, 0 if complete_window else -history.started.toordinal()

    chosen = max(histories, key=preference, default=None)
    differences = ()
    if compare and len(histories) == 2:
        differences = tuple(_return_difference(first, second)
                            for first, second in zip(histories[0].prices, histories[1].prices, strict=True))
    return HistorySelection(chosen, tuple(notes), differences)
