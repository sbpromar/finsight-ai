"""Market risk for one equity and one benchmark over the same observed dates."""
from dataclasses import dataclass
from io import BytesIO
from math import isfinite

import numpy as np
import pandas as pd

TRADING_DAYS = 252
MIN_CLOSES = 40
MAX_CSV_BYTES = 500_000


@dataclass(frozen=True)
class RiskComparison:
    indexed: pd.DataFrame
    drawdown: pd.DataFrame
    total_return: float
    benchmark_return: float
    max_drawdown: float
    benchmark_drawdown: float
    volatility: float
    benchmark_volatility: float
    beta: float | None


@dataclass(frozen=True)
class AnnualPerformance:
    indexed: pd.Series
    cagr: float
    worst_year: float
    observed_drawdown: float


def annual_performance(base_year: int, observations: list[float]) -> AnnualPerformance:
    if len(observations) < 2 or not all(isfinite(value) and value > 0 for value in observations):
        raise ValueError("Раскрытие должно содержать положительную начальную и годовые стоимости.")
    indexed = pd.Series(observations, index=range(base_year, base_year + len(observations)), dtype=float)
    indexed = indexed / indexed.iloc[0] * 100
    drawdown = indexed / indexed.cummax() - 1
    return AnnualPerformance(
        indexed,
        float((indexed.iloc[-1] / indexed.iloc[0]) ** (1 / (len(indexed) - 1)) - 1),
        float(indexed.pct_change(fill_method=None).min()),
        float(drawdown.min()),
    )


def price_series(stats: dict) -> pd.Series:
    return pd.Series(stats.get("close", []), index=pd.to_datetime(stats.get("dates", [])), dtype=float)


def compare_history(asset: pd.Series, benchmark: pd.Series, months: int) -> RiskComparison:
    from empyrical import annual_volatility, beta, max_drawdown

    prices = pd.concat([asset.rename("Акция"), benchmark.rename("Ориентир")], axis=1).sort_index()
    common = prices.dropna()
    if common.empty:
        raise ValueError("У рядов нет общих дат.")
    end = common.index[-1]
    start = end - pd.DateOffset(months=months)
    prices = prices.loc[start:end]
    common = common.loc[start:end]
    if len(common) < MIN_CLOSES or len(common) / len(prices) < .95:
        raise ValueError("Нужно минимум 40 общих закрытий и не более 5% несовпадающих дат в выбранном периоде.")
    if not np.isfinite(common.to_numpy()).all() or (common <= 0).any().any():
        raise ValueError("Цены должны быть положительными конечными числами.")

    returns = common.pct_change(fill_method=None).iloc[1:]
    indexed = common / common.iloc[0] * 100
    total = indexed.iloc[-1] / 100 - 1
    drawdown = indexed / indexed.cummax() - 1
    beta_value = float(beta(returns["Акция"], returns["Ориентир"]))
    return RiskComparison(
        indexed, drawdown, float(total["Акция"]), float(total["Ориентир"]),
        float(max_drawdown(returns["Акция"])), float(max_drawdown(returns["Ориентир"])),
        float(annual_volatility(returns["Акция"], annualization=TRADING_DAYS)),
        float(annual_volatility(returns["Ориентир"], annualization=TRADING_DAYS)),
        beta_value if isfinite(beta_value) else None,
    )


def read_prices_csv(content: bytes) -> tuple[pd.Series, pd.Series]:
    if len(content) > MAX_CSV_BYTES:
        raise ValueError("Размер CSV должен быть меньше 500 КБ.")
    rows = pd.read_csv(BytesIO(content), usecols=["date", "asset", "benchmark"],
                       dtype={"date": "string", "asset": float, "benchmark": float})
    if not rows["date"].str.fullmatch(r"\d{4}-\d{2}-\d{2}", na=False).all():
        raise ValueError("Укажите даты в формате YYYY-MM-DD.")
    dates = pd.to_datetime(rows.pop("date"), format="%Y-%m-%d")
    if dates.duplicated().any() or rows.isna().any().any():
        raise ValueError("CSV должен содержать одно наблюдение на дату, без пропусков.")
    rows.index = dates
    return rows["asset"], rows["benchmark"]


