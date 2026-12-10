"""ui/ml_forecast.py
ML-прогноз по акции: ARIMA-прогноз цены на 30 дней вперёд и классификатор
направления следующего движения (логистическая регрессия на технических признаках).

Всё обучается на истории, которую уже загрузил ui/prices.py — новых запросов
к Yahoo нет. Модели честные: точность классификатора считается на отложенной
тестовой выборке (последние 20% дней) и показывается пользователю как есть.

Public API:
    render_ml_forecast(ticker, stats, section=True)
"""
import numpy as np
import pandas as pd
import plotly.graph_objects as go
import streamlit as st

FORECAST_SESSIONS = 30
MIN_HISTORY = 120


# ---------------------------------------------------------------------
# ARIMA-прогноз
# ---------------------------------------------------------------------
def _arima_forecast(closes: list):
    """ARIMA по логарифму цен на следующие 30 торговых сессий."""
    from statsmodels.tsa.arima.model import ARIMA

    y = np.log(np.asarray(closes, dtype=float))
    last_err = None
    for order in ((2, 1, 2), (1, 1, 1), (0, 1, 1)):
        try:
            model = ARIMA(y, order=order).fit()
            fc = model.get_forecast(steps=FORECAST_SESSIONS)
            mean = np.exp(fc.predicted_mean)
            ci = np.exp(fc.conf_int(alpha=0.2))
            return mean, ci[:, 0], ci[:, 1], f"ARIMA{order}"
        except Exception as e:                           # попробовать проще
            last_err = e
    raise RuntimeError(f"ARIMA не сошлась: {last_err}")


# ---------------------------------------------------------------------
# Классификатор направления
# ---------------------------------------------------------------------
def _rsi(closes: np.ndarray, period: int = 14) -> np.ndarray:
    delta = pd.Series(closes).diff()
    avg_gain = delta.clip(lower=0).rolling(period).mean()
    avg_loss = (-delta.clip(upper=0)).rolling(period).mean()
    movement = avg_gain + avg_loss
    rsi = 100 * avg_gain / movement.mask(movement == 0)
    return rsi.mask(movement == 0, 50).to_numpy()


def _direction_model(closes: list):
    """Оценивает рост на следующей сессии и сравнивает точность с базовым правилом."""
    from sklearn.linear_model import LogisticRegression
    from sklearn.preprocessing import StandardScaler

    c = np.asarray(closes, dtype=float)
    ret = np.diff(c) / c[:-1]                            # дневные доходности, len = n-1
    rsi = _rsi(c)[1:] / 100.0

    feats = []
    for i in range(13, len(ret)):
        window = ret[i - 4:i + 1]
        feats.append([
            ret[i], ret[i - 1],
            np.mean(window), np.std(window),             # моментум и волатильность 5 дней
            np.mean(ret[i - 9:i + 1]),                   # моментум 10 дней
            rsi[i],
        ])
    features = np.asarray(feats)
    X, y = features[:-1], (ret[14:] > 0).astype(int)

    split = int(len(X) * 0.8)
    X_train, y_train = X[:split], y[:split]
    scaler = StandardScaler().fit(X_train)
    clf = LogisticRegression(max_iter=1000).fit(scaler.transform(X_train), y_train)
    acc = float(clf.score(scaler.transform(X[split:]), y[split:]))
    majority = int(y_train.mean() > 0.5)
    baseline = float(np.mean(y[split:] == majority))

    # The latest close has no observed label. Refit on known outcomes for the live forecast.
    scaler = StandardScaler().fit(X)
    clf.fit(scaler.transform(X), y)
    prob_up = float(clf.predict_proba(scaler.transform(features[-1:]))[0][1])
    return prob_up, acc, baseline, len(X) - split


# ---------------------------------------------------------------------
# График
# ---------------------------------------------------------------------
def _forecast_figure(dates, closes, mean, lower, upper, ticker):
    hist_n = 120
    h_dates, h_close = dates[-hist_n:], closes[-hist_n:]

    f_dates = pd.bdate_range(
        pd.Timestamp(dates[-1]) + pd.offsets.BDay(), periods=FORECAST_SESSIONS
    ).strftime("%Y-%m-%d").tolist()

    fig = go.Figure()
    fig.add_trace(go.Scatter(x=f_dates + f_dates[::-1], y=list(upper) + list(lower)[::-1],
                             fill="toself", fillcolor="rgba(232,180,74,.15)",
                             line=dict(width=0), name="80% интервал", hoverinfo="skip"))
    fig.add_trace(go.Scatter(x=h_dates, y=h_close, mode="lines", name="История",
                             line=dict(color="#3B82F6", width=1.6)))
    fig.add_trace(go.Scatter(x=f_dates, y=list(mean), mode="lines", name="Прогноз",
                             line=dict(color="#E8B44A", width=2.2, dash="dash")))
    fig.update_layout(
        template="plotly_dark", height=340, hovermode="x unified",
        margin=dict(l=10, r=10, t=40, b=10),
        paper_bgcolor="rgba(0,0,0,0)", plot_bgcolor="rgba(0,0,0,0)",
        font=dict(family="Inter, sans-serif", color="#8B93A7"),
        title=dict(text=f"{ticker}: история и ML-прогноз на {FORECAST_SESSIONS} сессий", x=0.01,
                   font=dict(family="Space Grotesk, sans-serif", size=14, color="#E6EAF2")),
        legend=dict(orientation="h", x=1, xanchor="right", y=1.12),
    )
    fig.update_xaxes(showgrid=False)
    fig.update_yaxes(gridcolor="rgba(255,255,255,.06)", zeroline=False)
    return fig


# ---------------------------------------------------------------------
# UI
# ---------------------------------------------------------------------
def render_ml_forecast(ticker: str, stats: dict, section: bool = True) -> None:
    from ui.report import render_section
    from ui.data import currency, h

    if section:
        render_section("🤖", "ML-прогноз")

    closes = (stats or {}).get("close") or []
    dates = (stats or {}).get("dates") or []
    if len(closes) < MIN_HISTORY:
        st.caption("⚠️ Недостаточно истории цен для обучения модели.")
        return

    with st.spinner("Обучаю модели на истории цен…"):
        try:
            mean, lower, upper, model_name = _arima_forecast(closes)
        except Exception as e:
            st.caption(f"⚠️ Не удалось построить прогноз ({type(e).__name__}).")
            return
        try:
            prob_up, acc, baseline, n_test = _direction_model(closes)
        except ValueError:
            prob_up = None

    fig = _forecast_figure(dates, closes, mean, lower, upper, ticker)
    st.plotly_chart(fig, use_container_width=True, theme=None, config={"displayModeBar": False})

    cur = currency(ticker)
    fc_end, fc_low, fc_high = mean[-1], lower[-1], upper[-1]
    change = (fc_end / closes[-1] - 1) * 100

    cards = [
        ("Модель", model_name, f"Наблюдений в истории: {len(closes)}"),
        (f"Прогноз на {FORECAST_SESSIONS} сессий", f"{cur}{fc_end:,.2f}",
         f"{change:+.1f}% к последней цене закрытия"),
        ("Прогнозный интервал 80%", f"{cur}{fc_low:,.0f} – {cur}{fc_high:,.0f}",
         "Интервал модели для цены на последнем шаге"),
    ]
    if prob_up is not None:
        cards.append((
            "Вероятность роста к следующему закрытию",
            f"{prob_up:.0%}",
            f"Оценка модели. Тест: {acc:.0%}, частый класс: {baseline:.0%} ({n_test} сессий)",
        ))
    html = "".join(
        f'<div class="rm"><div class="rm-l">{h(l)}</div><div class="rm-v">{v}</div>'
        f'<div class="rm-h">{h(hint)}</div></div>'
        for l, v, hint in cards
    )
    st.markdown(f'<div class="rm-grid">{html}</div>', unsafe_allow_html=True)

    st.markdown(
        '<div class="rp-note">Модели используют историю цен. Даты будущих сессий '
        'приблизительны: учтены будние дни, биржевые праздники могут сдвинуть даты. '
        'Покрытие интервала и точность на новых данных могут отличаться.</div>',
        unsafe_allow_html=True,
    )
