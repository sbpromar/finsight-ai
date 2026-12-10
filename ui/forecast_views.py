"""One stock's short-horizon market outlook and its chronological backtest."""
from collections.abc import Callable
from datetime import datetime
from urllib.parse import quote

import pandas as pd
import plotly.graph_objects as go
import streamlit as st
import yfinance as yf

from research.filings import CompanyReport
from research.forecast import (HORIZONS, INTERVAL_LEVEL, MIN_FORECAST_CLOSES, NEW_YORK, REQUIRED_GAIN,
                               ForecastReport, evaluate_forecast, last_completed_session, read_forecast_csv)
from research.market_history import (ALPACA, ALPACA_DOCS, YAHOO, HistorySelection, alpaca_feed,
                                     choose_market_history, fetch_alpaca_history)

MODEL_NAMES = {
    "baseline": "Нулевая доходность",
    "ridge": "Линейная модель Ridge",
    "boosting": "Градиентный бустинг",
}


def fetch_forecast_prices(ticker: str) -> pd.Series:
    return _fetch_yahoo(ticker, last_completed_session(datetime.now(NEW_YORK)))


@st.cache_data(ttl=900, max_entries=24, show_spinner=False)
def _fetch_yahoo(ticker: str, cutoff: pd.Timestamp) -> pd.Series:
    symbol = ticker.replace(".", "-")
    start = (cutoff - pd.DateOffset(years=5)).date().isoformat()
    end = (cutoff + pd.Timedelta(days=1)).date().isoformat()
    instrument = yf.Ticker(symbol)
    data = instrument.history(start=start, end=end, interval="1d", auto_adjust=True, timeout=10)
    if data.empty or "Close" not in data:
        raise ValueError("Котировки временно недоступны.")
    metadata = instrument.get_history_metadata()
    if isinstance(metadata, dict) and metadata.get("currency") not in {None, "USD"}:
        raise ValueError("Котировки Yahoo Finance должны быть в USD.")
    dates = data.index.tz_localize(None).normalize()
    closed = dates <= cutoff
    return pd.Series(data.loc[closed, "Close"].to_numpy(dtype=float), index=dates[closed], name="Close")


def request_market_history(tickers: tuple[str, ...], source: str, yahoo: Callable[[], tuple[pd.Series, ...]],
                           cutoff: pd.Timestamp, years: int, minimum: int, *,
                           compare: bool, lookback_months: int) -> HistorySelection:
    sources = [(YAHOO, yahoo)]
    if feed := alpaca_feed():
        sources.append((f"{ALPACA} {feed.upper()}", lambda: fetch_alpaca_history(tickers, cutoff, years)))
    if source == ALPACA:
        sources.reverse()
    return choose_market_history(sources, cutoff, minimum, compare=compare, lookback_months=lookback_months)


def show_market_history(result: HistorySelection, tickers: tuple[str, ...], cutoff: pd.Timestamp,
                        comparison_requested: bool, lookback_months: int) -> None:
    if result.notes:
        st.caption(" ".join(result.notes))
    if result.history:
        history = result.history
        st.caption(f"Источник закрытий — {history.source} · "
                   f"данные по {history.through:%d.%m.%Y} включительно.")
        if history.through < cutoff:
            st.warning(f"Последнее доступное закрытие старше ожидаемого "
                       f"({cutoff:%d.%m.%Y}). Расчёт использует более ранние данные.")
        if not history.covers(lookback_months):
            st.warning(f"Доступный период короче {lookback_months} мес. "
                       f"Используется история с {history.started:%d.%m.%Y} по {history.through:%d.%m.%Y}.")
    if not comparison_requested:
        return
    for symbol, difference in zip(tickers, result.differences):
        if difference:
            st.caption(
                f"Сверка {symbol} · {difference.count} совпадающих дневных доходностей "
                f"({difference.first:%d.%m.%Y} — {difference.last:%d.%m.%Y}). "
                f"Средняя разница {difference.mean_absolute * 100:.2f} п.п., "
                f"максимальная {difference.max_absolute * 100:.2f} п.п."
            )
    if not any(result.differences):
        st.info("Для сверки нужны пригодные закрытия обоих поставщиков за одни и те же сессии.")


@st.cache_data(max_entries=24, show_spinner=False)
def _cached_forecast(prices: pd.Series, horizon: int) -> ForecastReport:
    return evaluate_forecast(prices, horizon)


def _forecast_chart(report: ForecastReport) -> go.Figure:
    frame = report.test_results * 100
    dates = frame.index
    figure = go.Figure()
    figure.add_scatter(x=dates, y=frame["Верхняя граница"], mode="lines", line={"width": 0},
                       name="Верхняя граница", hoverinfo="skip", showlegend=False)
    figure.add_scatter(x=dates, y=frame["Нижняя граница"], mode="lines", line={"width": 0}, fill="tonexty",
                       fillcolor="rgba(125, 167, 232, .18)", name="Интервал 80%", hoverinfo="skip")
    figure.add_scatter(x=dates, y=frame["Оценка"], mode="lines", line={"color": "#7DA7E8", "dash": "dot"},
                       name="Оценка", hovertemplate="%{y:.1f}%<extra>%{fullData.name}</extra>")
    figure.add_scatter(x=dates, y=frame["Фактическая доходность"], mode="lines+markers",
                       line={"color": "#E8B44A"}, name="Факт", hovertemplate="%{y:.1f}%<extra>Факт</extra>")
    figure.update_layout(height=335, margin={"l": 12, "r": 20, "t": 20, "b": 20},
                         xaxis_title="Закрытие горизонта", yaxis_title="Доходность, %",
                         legend={"orientation": "h", "y": -0.25})
    return figure


def _show_result(report: ForecastReport) -> None:
    metrics = {row.model: row for row in report.metrics}
    active = metrics[report.display_model]
    selected = metrics[report.selected_model]
    level = f"{INTERVAL_LEVEL:.0%}"
    cols = st.columns(3)
    cols[0].metric("Ориентир доходности", f"{report.point:+.1%}", border=True)
    cols[1].metric(f"Эмпирический интервал {level}", f"{report.lower:+.1%} … {report.upper:+.1%}", border=True)
    covered = round(active.coverage * report.observations)
    cols[2].metric("Покрытие на тесте", f"{covered} из {report.observations}", border=True,
                   help="Доля попаданий в интервал ориентира, используемого выше.")
    if report.display_model == "baseline":
        st.info("Ориентир опирается на нулевую доходность. На этой истории модели не подтвердили требуемое преимущество.")
    else:
        improvement = 1 - active.test_mae / metrics["baseline"].test_mae
        st.success(f"Показанная модель — {MODEL_NAMES[active.model]}. На контрольном отрезке её ошибка "
                   f"на {improvement:.1%} ниже ошибки нулевого ориентира.")
    st.caption(f"Последнее закрытие {report.forecast_date:%d.%m.%Y} · {report.history_count} закрытий. "
               f"Контрольный отрезок {report.test_start:%d.%m.%Y} – {report.test_end:%d.%m.%Y} · "
               f"{report.observations} непересекающихся горизонтов.")
    st.markdown("**Проверка модели, выбранной до теста**")
    st.caption(f"{MODEL_NAMES[selected.model]} · покрытие {selected.coverage:.0%} · "
               f"средняя абсолютная ошибка {100 * selected.test_mae:.2f} п.п.")
    st.plotly_chart(_forecast_chart(report), width="stretch")
    st.dataframe([{
        "Модель": MODEL_NAMES[row.model],
        "Ошибка на отборе, п.п.": f"{100 * row.validation_mae:.2f}",
        "Ошибка на тесте, п.п.": f"{100 * row.test_mae:.2f}",
        "Покрытие на тесте": f"{row.coverage:.0%}",
    } for row in report.metrics], width="stretch", hide_index=True)
    st.caption(f"Отбор до контрольного отрезка · {MODEL_NAMES[report.selected_model]}. "
               "Ошибка — средняя абсолютная ошибка доходности. "
               f"Для показа ML порог улучшения {REQUIRED_GAIN:.0%} проверяется на обоих отрезках.")
    with st.expander("Методика теста и интервала"):
        st.markdown("История делится по времени на обучение, отбор модели, расчёт интервала и контрольный отрезок. "
                    "В обучение входят только горизонты, закрывшиеся до начала следующего отрезка. "
                    "Модели используют доходность, волатильность и просадку по прошлым скорректированным закрытиям. "
                    "Точечный прогноз обновляется по всей доступной истории. "
                    f"Ширина эмпирического интервала оценивается по перекрывающимся горизонтам до теста, ориентир {level}. "
                    "Покрытие может меняться при смене рыночного режима. Тест измеряет ошибку прогноза доходности.")
        st.markdown("[Проверка прогноза во времени](https://otexts.com/fpp3/tscv.html) · "
                    "[Модель бустинга в scikit-learn](https://scikit-learn.org/stable/modules/generated/"
                    "sklearn.ensemble.HistGradientBoostingRegressor.html)")


def render_forecast(report: CompanyReport) -> None:
    ticker = report.ticker
    st.subheader("Прогноз доходности")
    st.caption(f"{ticker} · По дневным закрытиям, скорректированным на дивиденды и сплиты. "
               "Краткосрочный горизонт дополняет фундаментальную оценку.")
    feed = alpaca_feed()
    options = [YAHOO, *([ALPACA] if feed else []), "Загрузить CSV"]
    source = st.radio("Источник ряда", options, horizontal=True,
                      key=f"fin_forecast_source_{ticker}")
    horizon = st.select_slider("Горизонт, торговых сессий", options=HORIZONS, value=20,
                               key=f"fin_forecast_horizon_{ticker}")
    if source != "Загрузить CSV":
        cache_key = f"fin_forecast_data_{ticker}" if source == YAHOO else f"fin_forecast_data_{ticker}_{source}"
        st.caption("Сессия включается через 15 минут после планового закрытия по календарю NYSE. "
                   f"[История котировок {ticker} у Yahoo Finance]"
                   f"(https://finance.yahoo.com/quote/{quote(ticker.replace('.', '-'))}/history/).")
        if feed:
            st.caption(f"При сбое основного источника используется доступный резерв. "
                       f"Лента Alpaca — {feed.upper()}. [Описание Alpaca]({ALPACA_DOCS}).")
        compare = bool(feed and st.checkbox("Сверить доходности Yahoo Finance и Alpaca",
                                            key=f"fin_forecast_compare_{ticker}"))
        cutoff = last_completed_session(datetime.now(NEW_YORK))
        if st.button("Загрузить 5 лет котировок", key=f"fin_forecast_download_{ticker}"):
            with st.spinner("Получаем дневную историю…"):
                result = request_market_history(
                    (ticker,), source, lambda: (fetch_forecast_prices(ticker),), cutoff, 5,
                    MIN_FORECAST_CLOSES, compare=compare, lookback_months=60,
                )
                st.session_state[cache_key] = result, compare
        stored = st.session_state.get(cache_key)
        if stored is None:
            st.info(f"Для модели требуется минимум {MIN_FORECAST_CLOSES} закрытий.")
            return
        if isinstance(stored, pd.Series):
            result = choose_market_history(
                [(YAHOO, lambda: (stored,))], cutoff, MIN_FORECAST_CLOSES, lookback_months=60,
            )
            st.session_state[cache_key] = result, False
            compared = False
        else:
            result, compared = stored
        show_market_history(result, (ticker,), cutoff, compared, 60)
        if result.history is None:
            st.warning(f"{source} не вернул историю. Повторите запрос или загрузите CSV.")
            return
        prices = result.history.prices[0]
    else:
        st.caption("Загрузите дневной ряд выбранной акции в CSV со столбцами date и close (или asset). "
                   "Укажите даты YYYY-MM-DD. Нужны все сессии по календарю NYSE за выбранный период.")
        upload = st.file_uploader("Скорректированные закрытия", type="csv", key=f"fin_forecast_csv_{ticker}")
        if upload is None:
            return
        try:
            prices = read_forecast_csv(upload.getvalue())
        except ValueError as exc:
            st.error(f"Ошибка CSV. {exc}")
            return
        cutoff = last_completed_session(datetime.now(NEW_YORK))
        last_date = prices.index.max()
        if last_date > cutoff:
            st.error(f"Ошибка CSV. Дата {last_date:%d.%m.%Y} позже последней завершённой сессии NYSE "
                     f"({cutoff:%d.%m.%Y}). Загрузите ряд с закрытиями по эту дату включительно.")
            return
    try:
        with st.spinner("Проверяем модели на прошлых периодах…"):
            result = _cached_forecast(prices, horizon)
    except ValueError as exc:
        st.info(str(exc))
        return
    _show_result(result)
