"""Chronological validation of short-horizon adjusted returns."""
from dataclasses import dataclass
from datetime import datetime
from io import BytesIO
from math import ceil
from zoneinfo import ZoneInfo

import exchange_calendars as xcals
import numpy as np
import pandas as pd
from sklearn.ensemble import HistGradientBoostingRegressor
from sklearn.linear_model import Ridge
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler
from threadpoolctl import threadpool_limits

from research.risk import MAX_CSV_BYTES

MIN_FORECAST_CLOSES = 720
HORIZONS = (5, 20)
INTERVAL_LEVEL = .80
REQUIRED_GAIN = .05
NEW_YORK = ZoneInfo("America/New_York")


@dataclass(frozen=True)
class ForecastMetric:
    model: str
    validation_mae: float
    test_mae: float
    calibration_radius: float
    coverage: float


@dataclass(frozen=True)
class ForecastReport:
    horizon: int
    selected_model: str
    display_model: str
    point: float
    lower: float
    upper: float
    observations: int
    test_start: pd.Timestamp
    test_end: pd.Timestamp
    forecast_date: pd.Timestamp
    history_count: int
    metrics: tuple[ForecastMetric, ...]
    test_results: pd.DataFrame


def _market_calendar(start: pd.Timestamp, end: pd.Timestamp):
    padding = pd.Timedelta(days=14)
    return xcals.get_calendar("XNYS", start=start - padding, end=end + padding)


def last_completed_session(now: datetime) -> pd.Timestamp:
    local_day = pd.Timestamp(now.astimezone(NEW_YORK).date())
    calendar = _market_calendar(local_day, local_day)
    session = calendar.date_to_session(local_day, direction="previous")
    if pd.Timestamp(now) < calendar.session_close(session) + pd.Timedelta(minutes=15):
        session = calendar.previous_session(session)
    return session.tz_localize(None)


def _daily_closes(close: pd.Series) -> pd.Series:
    if not isinstance(close.index, pd.DatetimeIndex):
        raise ValueError("Для каждого закрытия нужна дата.")
    dates = close.index.tz_localize(None).normalize()
    if dates.hasnans or dates.duplicated().any():
        raise ValueError("Каждую дату укажите однократно, без пустых дат.")
    if np.any(dates.dayofweek >= 5):
        raise ValueError("Используйте закрытия торговых сессий без выходных.")
    values = close.to_numpy(dtype=float)
    if not np.isfinite(values).all() or (values <= 0).any():
        raise ValueError("Цены должны быть положительными конечными числами без пропусков.")
    return pd.Series(values, index=dates, name="Close").sort_index()


def read_forecast_csv(content: bytes) -> pd.Series:
    if len(content) > MAX_CSV_BYTES:
        raise ValueError("Размер CSV должен быть меньше 500 КБ.")
    rows = pd.read_csv(BytesIO(content), usecols=lambda col: col in {"date", "close", "asset"},
                       dtype={"date": "string"})
    column = "close" if "close" in rows else "asset"
    if rows.empty or {"date", column} - set(rows.columns):
        raise ValueError("Ожидаются столбцы date и close (или asset) с дневными закрытиями.")
    if not rows["date"].str.fullmatch(r"\d{4}-\d{2}-\d{2}", na=False).all():
        raise ValueError("Укажите даты в формате YYYY-MM-DD.")
    dates = pd.to_datetime(rows["date"], format="%Y-%m-%d", errors="coerce")
    prices = pd.to_numeric(rows[column], errors="coerce")
    return _daily_closes(pd.Series(prices.to_numpy(dtype=float), index=pd.DatetimeIndex(dates)))


def _features(log_close: pd.Series) -> pd.DataFrame:
    daily = log_close.diff()
    return pd.DataFrame({
        **{f"return_{span}": log_close.diff(span) for span in (1, 5, 20, 60)},
        **{f"volatility_{span}": daily.rolling(span).std() for span in (10, 20, 60)},
        "distance_from_average": log_close - log_close.rolling(20).mean(),
        "drawdown": log_close - log_close.rolling(60).max(),
    })


def _predict(model: str, features: np.ndarray, target: np.ndarray,
             training: np.ndarray, origins: np.ndarray) -> np.ndarray:
    if model == "baseline":
        return np.zeros(len(origins))
    if model == "ridge":
        predictor = make_pipeline(StandardScaler(), Ridge(alpha=30))
    else:
        predictor = HistGradientBoostingRegressor(loss="absolute_error", max_iter=65, max_leaf_nodes=7,
                                                  min_samples_leaf=30, l2_regularization=1,
                                                  early_stopping=False, random_state=0)
    predictor.fit(features[training], target[training])
    return predictor.predict(features[origins])


def _return_mae(actual: np.ndarray, predicted: np.ndarray) -> float:
    return float(np.mean(np.abs(np.expm1(actual) - np.expm1(predicted))))


def _radius(actual: np.ndarray, predicted: np.ndarray) -> float:
    errors = abs(actual - predicted)
    rank = min(len(errors), ceil((len(errors) + 1) * INTERVAL_LEVEL))
    return float(np.partition(errors, rank - 1)[rank - 1])


def _beats_baseline(error: float, baseline: float) -> bool:
    return baseline > 0 and error <= baseline * (1 - REQUIRED_GAIN)


def evaluate_forecast(close: pd.Series, horizon: int) -> ForecastReport:
    if horizon not in HORIZONS:
        raise ValueError("Выберите горизонт 5 или 20 торговых сессий.")
    prices = _daily_closes(close)
    if len(prices) < MIN_FORECAST_CLOSES:
        raise ValueError(f"Для проверки нужно минимум {MIN_FORECAST_CLOSES} дневных закрытий.")
    first, last = prices.index[[0, -1]]
    calendar = _market_calendar(first, last)
    expected = calendar.sessions_in_range(first, last).tz_localize(None)
    missing = expected.difference(prices.index)
    if len(missing):
        raise ValueError(f"В дневном ряду отсутствуют {len(missing)} торговых сессий XNYS. "
                         f"Первый пропуск — {missing[0]:%d.%m.%Y}. Проверьте полноту данных.")
    extra = prices.index.difference(expected)
    if len(extra):
        raise ValueError(f"В календаре XNYS не было торгов {extra[0]:%d.%m.%Y}. Проверьте даты ряда.")
    log_closes = np.log(prices)
    data = _features(log_closes).to_numpy()
    target = (log_closes.shift(-horizon) - log_closes).to_numpy()
    with np.errstate(over="ignore"):
        if not np.isfinite(np.expm1(target[:-horizon])).all():
            raise ValueError("Проверьте масштаб исторических цен и корректировки сплитов.")

    length = len(prices)
    validation_start, calibration_start, test_start = (length * k // 20 for k in (9, 12, 15))
    positions = np.arange(length)
    complete_features = np.isfinite(data).all(axis=1)

    def settled_before(origin: int) -> np.ndarray:
        return positions[complete_features & (positions + horizon < origin)]

    validation = np.arange(validation_start, calibration_start - horizon, horizon)
    calibration = np.arange(calibration_start, test_start - horizon)
    test = np.arange(test_start, length - horizon, horizon)
    stages = ((validation_start, validation), (calibration_start, calibration), (test_start, test))
    models = ("baseline", "ridge", "boosting")
    metrics = []
    test_predictions = {}
    with threadpool_limits(limits=1):
        for model in models:
            predicted_validation, predicted_calibration, predicted_test = (
                _predict(model, data, target, settled_before(start), origins) for start, origins in stages
            )
            if not all(np.isfinite(values).all() for values in (predicted_validation, predicted_calibration,
                                                                 predicted_test)):
                raise ValueError("Модель получила неопределённые значения. Проверьте историю цен.")
            radius = _radius(target[calibration], predicted_calibration)
            metrics.append(ForecastMetric(
                model, _return_mae(target[validation], predicted_validation),
                _return_mae(target[test], predicted_test), radius,
                float(np.mean(abs(target[test] - predicted_test) <= radius)),
            ))
            test_predictions[model] = predicted_test
        baseline = metrics[0]
        challenger = min(metrics[1:], key=lambda metric: metric.validation_mae)
        selected = challenger if _beats_baseline(challenger.validation_mae, baseline.validation_mae) else baseline
        confirmed = selected if _beats_baseline(selected.test_mae, baseline.test_mae) else baseline
        final_log = float(_predict(confirmed.model, data, target, settled_before(length), positions[-1:])[0])

    test_log = test_predictions[selected.model]
    test_radius = selected.calibration_radius
    test_results = pd.DataFrame({
        "Фактическая доходность": np.expm1(target[test]),
        "Оценка": np.expm1(test_log),
        "Нижняя граница": np.expm1(test_log - test_radius),
        "Верхняя граница": np.expm1(test_log + test_radius),
    }, index=prices.index[test + horizon].rename("Закрытие горизонта"))
    radius = confirmed.calibration_radius
    return ForecastReport(horizon, selected.model, confirmed.model, float(np.expm1(final_log)),
                          float(np.expm1(final_log - radius)), float(np.expm1(final_log + radius)),
                          len(test), prices.index[test[0]], prices.index[test[-1] + horizon], prices.index[-1],
                          length, tuple(metrics), test_results)
