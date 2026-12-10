"""Immutable point-in-time analyst observations and dated FMP publications."""
from collections.abc import Iterable
from contextlib import closing
import csv
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from io import StringIO
from math import isfinite
import os
from pathlib import Path
import re
import sqlite3
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

import requests

from research.filings import TICKER_PATTERN
from research.investment import AnalystSnapshot

METRICS = {'price_target', 'eps', 'revenue'}
STATISTICS = {'mean', 'median'}
PERIOD_TYPES = {'quarter', 'year'}
HISTORY_LIMIT = 250
CSV_REQUIRED = ('ticker', 'source', 'observed_at', 'metric', 'currency', 'central', 'statistic')
CSV_OPTIONAL = ('fiscal_period', 'period_type', 'low', 'high', 'analyst_count', 'published_at')
FMP_URL = 'https://financialmodelingprep.com/stable/price-target-news'
FMP_LIMIT = 50
NEW_YORK = ZoneInfo('America/New_York')

_SCHEMA = '''
CREATE TABLE IF NOT EXISTS analyst_observations (
    ticker TEXT NOT NULL, source TEXT NOT NULL, observed_at TEXT NOT NULL, metric TEXT NOT NULL,
    currency TEXT NOT NULL, central REAL, statistic TEXT NOT NULL, fiscal_period TEXT NOT NULL,
    low REAL, high REAL, analyst_count INTEGER, published_at TEXT, rating_count INTEGER, period_type TEXT NOT NULL,
    PRIMARY KEY (ticker, observed_at, source, metric, currency, statistic, fiscal_period, period_type)
) WITHOUT ROWID
'''


@dataclass(frozen=True)
class ConsensusObservation:
    ticker: str
    source: str
    observed_at: datetime
    metric: str
    currency: str
    central: float | None
    statistic: str
    fiscal_period: date | None = None
    low: float | None = None
    high: float | None = None
    analyst_count: int | None = None
    published_at: datetime | None = None
    rating_count: int | None = None
    period_type: str | None = None


@dataclass(frozen=True)
class PriceTargetPublication:
    date: date
    firm: str
    target: float
    headline: str | None
    url: str | None


def analyst_history_path() -> Path:
    override = os.getenv('FINSIGHT_ANALYST_DB')
    return Path(override).expanduser() if override else Path(__file__).resolve().parents[1] / 'data' / 'analyst_history.sqlite3'


def _utc(value: datetime) -> str:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError('Укажите часовой пояс наблюдения.')
    return value.astimezone(timezone.utc).isoformat(timespec='microseconds')


def _instant(value: str) -> datetime:
    if re.fullmatch(r'\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?(?:Z|[+-]\d{2}:\d{2})', value) is None:
        raise ValueError('Укажите время ISO 8601 с секундами и часовым поясом.')
    result = datetime.fromisoformat(value)
    _utc(result)
    return result.astimezone(timezone.utc)


def _day(value: str) -> date:
    if re.fullmatch(r'\d{4}-\d{2}-\d{2}', value) is None:
        raise ValueError('Укажите полную дату YYYY-MM-DD.')
    return date.fromisoformat(value)


def _pack(row: ConsensusObservation) -> tuple:
    if not TICKER_PATTERN.fullmatch(row.ticker) or not re.fullmatch(r'[A-Z]{3}', row.currency):
        raise ValueError('Неверный тикер или валюта.')
    if not row.source or len(row.source) > 100 or not row.source.isprintable():
        raise ValueError('Укажите источник данных.')
    if row.metric not in METRICS or row.statistic not in STATISTICS:
        raise ValueError('Неизвестный показатель или статистика.')
    if row.metric in {'eps', 'revenue'} and (row.fiscal_period is None or row.period_type not in PERIOD_TYPES):
        raise ValueError('Для EPS и выручки нужны дата окончания финансового периода и его вид.')
    if row.period_type is not None and (row.period_type not in PERIOD_TYPES or row.fiscal_period is None):
        raise ValueError('Укажите для вида финансового периода соответствующую дату.')
    numbers = [number for number in (row.low, row.central, row.high) if number is not None]
    if not numbers or not all(isfinite(number) for number in numbers) or numbers != sorted(numbers):
        raise ValueError('Проверьте значения и порядок нижней, центральной и верхней оценки.')
    if (row.metric == 'price_target' and min(numbers) <= 0) or (row.metric == 'revenue' and min(numbers) < 0):
        raise ValueError('Ценовые цели должны быть положительными, выручка — неотрицательной.')
    if any(n is not None and not 0 <= n < 1_000_000 for n in (row.analyst_count, row.rating_count)):
        raise ValueError('Проверьте числа аналитиков и рекомендаций.')
    observed = _utc(row.observed_at)
    published = _utc(row.published_at) if row.published_at else None
    if published is not None and published > observed:
        raise ValueError('Время публикации позже времени наблюдения.')
    return (row.ticker, row.source, observed, row.metric, row.currency, row.central, row.statistic,
            row.fiscal_period.isoformat() if row.fiscal_period else '', row.low, row.high, row.analyst_count,
            published, row.rating_count, row.period_type or '')


def _unpack(row: tuple) -> ConsensusObservation:
    ticker, source, observed, metric, currency, central, statistic, period, low, high, count, published, ratings, kind = row
    return ConsensusObservation(ticker, source, datetime.fromisoformat(observed), metric, currency, central,
                                statistic, date.fromisoformat(period) if period else None, low, high, count,
                                datetime.fromisoformat(published) if published else None, ratings, kind or None)


def save_observations(path: Path, observations: Iterable[ConsensusObservation]) -> int:
    """Append a complete batch, rejecting conflicting records atomically."""
    rows = [_pack(item) for item in observations]
    if not rows:
        return 0
    path.parent.mkdir(parents=True, exist_ok=True)
    added = 0
    with closing(sqlite3.connect(path)) as db, db:
        db.execute(_SCHEMA)
        for row in rows:
            inserted = db.execute('INSERT INTO analyst_observations VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?) '
                                  'ON CONFLICT DO NOTHING', row)
            if inserted.rowcount:
                added += 1
                continue
            existing = db.execute('SELECT * FROM analyst_observations WHERE ticker=? AND source=? '
                                  'AND observed_at=? AND metric=? AND currency=? AND statistic=? AND fiscal_period=? '
                                  'AND period_type=?', (*row[:5], row[6], row[7], row[-1])).fetchone()
            if existing != row:
                raise ValueError('Для этого источника и времени уже есть наблюдение с другими значениями. '
                                 'Весь импорт отменён.')
    return added


def _read_archive(path: Path, query: str, params: dict) -> list:
    if not path.is_file():
        return []
    with closing(sqlite3.connect(path)) as db:
        # A concurrent first write may have created the file before the table was committed.
        exists = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='analyst_observations'").fetchone()
        if exists is None:
            return []
        return db.execute(query, params).fetchall()


def history_as_of(path: Path, ticker: str, cutoff: datetime) -> tuple[ConsensusObservation, ...]:
    rows = _read_archive(path, 'SELECT * FROM analyst_observations WHERE ticker=:ticker AND observed_at<=:cutoff '
                         'ORDER BY observed_at DESC, source, metric, currency, statistic, fiscal_period, period_type '
                         'LIMIT :limit', {'ticker': ticker, 'cutoff': _utc(cutoff), 'limit': HISTORY_LIMIT})
    return tuple(map(_unpack, rows))


def archived_comparable_changes(path: Path, ticker: str, cutoff: datetime, filed: date | None = None
                               ) -> list[tuple[ConsensusObservation, float]]:
    """Keep the latest two observations per series or one on each side of the filing."""
    comparison_keys = 'source, metric, currency, statistic, fiscal_period, period_type'
    filters = 'ticker=:ticker AND observed_at<=:cutoff AND central IS NOT NULL'
    params = {'ticker': ticker, 'cutoff': _utc(cutoff), 'max_per_group': 2}
    if filed is not None:
        day_start = datetime.combine(filed, time.min, NEW_YORK)
        next_day = datetime.combine(filed + timedelta(days=1), time.min, NEW_YORK)
        params.update(filing_start=_utc(day_start), filing_end=_utc(next_day), max_per_group=1)
        filters += ' AND (observed_at<:filing_start OR observed_at>=:filing_end)'
        comparison_keys += ', CASE WHEN observed_at<:filing_start THEN 0 ELSE 1 END'
    query = f'''
        SELECT * FROM (
            SELECT *, ROW_NUMBER() OVER (PARTITION BY {comparison_keys} ORDER BY observed_at DESC) AS position
            FROM analyst_observations WHERE {filters}
        ) WHERE position<=:max_per_group
    '''
    rows = _read_archive(path, query, params)
    return comparable_changes((_unpack(row[:-1]) for row in rows), filed)


def comparable_changes(observations: Iterable[ConsensusObservation], filed: date | None = None
                       ) -> list[tuple[ConsensusObservation, float]]:
    """Compare central estimates with a prior like-for-like observation."""
    latest = {}
    changes = {}
    for row in sorted(observations, key=lambda item: item.observed_at, reverse=True):
        key = row.ticker, row.source, row.metric, row.currency, row.statistic, row.fiscal_period, row.period_type
        if row.central is None or key in changes:
            continue
        if filed is not None:
            local_date = row.observed_at.astimezone(NEW_YORK).date()
            if local_date == filed or (local_date < filed and key not in latest):
                continue
            if local_date > filed:
                latest.setdefault(key, row)
                continue
        if key in latest:
            current = latest[key]
            changes[key] = current, current.central - row.central
        else:
            latest[key] = row
    return list(changes.values())


def yahoo_observation(ticker: str, snapshot: AnalystSnapshot) -> ConsensusObservation | None:
    targets = snapshot.targets
    if targets is None:
        return None
    # The number of current recommendations is observable. The number of
    # forecasts actually included in the target range is not supplied by Yahoo.
    ratings = next((sum(period.counts) for period in snapshot.periods if period.period == '0m'), None)
    return ConsensusObservation(ticker, 'Yahoo Finance', snapshot.fetched_at, 'price_target', targets.currency,
                                targets.median, 'median', low=targets.low, high=targets.high, rating_count=ratings)


def parse_history_csv(content: bytes, ticker: str) -> tuple[ConsensusObservation, ...]:
    if len(content) > 500_000:
        raise ValueError('Размер CSV ограничен 500 КБ.')
    try:
        reader = csv.DictReader(StringIO(content.decode('utf-8-sig')), strict=True)
        fields = reader.fieldnames or []
        if len(set(fields)) != len(fields) or not set(CSV_REQUIRED) <= set(fields) <= set(CSV_REQUIRED + CSV_OPTIONAL):
            raise ValueError('Проверьте обязательные заголовки CSV в описании формата.')
        result = []
        current_time = datetime.now(timezone.utc)
        for line, row in enumerate(reader, 2):
            if None in row or None in row.values():
                raise ValueError(f'В строке {line} число значений не соответствует заголовку.')
            values = {key: value.strip() for key, value in row.items()}
            if values['ticker'] != ticker:
                raise ValueError(f'Строка {line} должна относиться к выбранной компании.')
            try:
                observed = _instant(values['observed_at'])
                if observed > current_time:
                    raise ValueError('Наблюдение датировано будущим временем.')
                period = values.get('fiscal_period')
                published = values.get('published_at')
                central, low, high = map(values.get, ('central', 'low', 'high'))
                count = values.get('analyst_count')
                observation = ConsensusObservation(
                    ticker, values['source'], observed, values['metric'], values['currency'],
                    float(central) if central else None, values['statistic'], _day(period) if period else None,
                    float(low) if low else None, float(high) if high else None, int(count) if count else None,
                    _instant(published) if published else None, period_type=values.get('period_type') or None,
                )
                _pack(observation)
            except (ValueError, OverflowError):
                raise ValueError(f'Проверьте дату и часовой пояс, показатель, период и значения в строке {line}.') from None
            result.append(observation)
    except (UnicodeError, csv.Error):
        raise ValueError('Ожидается CSV в кодировке UTF-8 со столбцами через запятую.') from None
    if not result:
        raise ValueError('В файле нет наблюдений.')
    return tuple(result)


def _publication_date(text: object) -> date:
    if not isinstance(text, str):
        raise ValueError('FMP publication date missing')
    if len(text) == 10:
        return _day(text)
    if len(text) < 16 or text[10] not in 'T ':
        raise ValueError('FMP publication date unfinished')
    timestamp = datetime.fromisoformat(text)
    return timestamp.astimezone(NEW_YORK).date() if timestamp.utcoffset() is not None else timestamp.date()


def _safe_url(value: object) -> str | None:
    if not isinstance(value, str) or not value.isprintable():
        return None
    try:
        parsed = urlsplit(value)
        if parsed.scheme in {'http', 'https'} and parsed.hostname and not (parsed.username or parsed.password):
            return value
    except ValueError:
        pass
    return None


def fetch_fmp_events(ticker: str, key: str, *, fetch=requests.get) -> tuple[PriceTargetPublication, ...]:
    """Fetch one documented FMP page. Dates describe publications, not snapshot times."""
    if not TICKER_PATTERN.fullmatch(ticker) or not key.strip():
        raise ValueError('Для загрузки публикаций нужен корректный тикер и настроенный FMP_API_KEY.')
    symbol = ticker.replace('.', '-')
    try:
        response = fetch(FMP_URL, params={'symbol': symbol, 'page': 0, 'limit': FMP_LIMIT, 'apikey': key},
                         timeout=(4, 8), allow_redirects=False)
        if response.status_code != 200:
            raise ValueError('provider response')
        records = response.json()
        if not isinstance(records, list):
            raise ValueError('provider format')
    except (requests.RequestException, OSError, ValueError):
        raise ValueError('FMP не вернул публикации. Проверьте конфигурацию и доступ к Price Target News.') from None
    result = set()
    for item in records[:FMP_LIMIT]:
        if not isinstance(item, dict) or item.get('symbol') != symbol:
            continue
        firm = item.get('analystCompany')
        if not isinstance(firm, str) or not firm.strip():
            continue
        try:
            published = _publication_date(item.get('publishedDate'))
            raw_target = item.get('priceTarget')
            if isinstance(raw_target, bool):
                continue
            target = float(raw_target)
            if not isfinite(target) or target <= 0:
                continue
        except (ValueError, TypeError, OverflowError):
            continue
        title = item.get('newsTitle')
        result.add(PriceTargetPublication(published, firm.strip(), target,
                                          title.strip() if isinstance(title, str) and title.strip() else None,
                                          _safe_url(item.get('newsURL') or item.get('newsUrl'))))
    return tuple(sorted(result, key=lambda item: (item.date, item.firm, item.target, item.url or '', item.headline or ''),
                        reverse=True))


def events_after_filing(events: Iterable, filed: date, through: date) -> tuple:
    """A date-only report cannot be ordered against events on its filing date."""
    return tuple(event for event in events if filed < event.date <= through)
