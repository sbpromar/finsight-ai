"""Historical incremental ROIC and its application to terminal FCFF."""
from collections.abc import Callable

import streamlit as st

from research.filings import CompanyReport
from research.roic import MIN_WINDOWS, ROICHistory, incremental_roic
from ui.capital_views import money, percent

MANUAL = "Ручной ввод"
LOW = "Нижняя граница SEC"
CENTRAL = "Медиана SEC"
HIGH = "Верхняя граница SEC"


def _range(history: ROICHistory) -> dict[str, float]:
    if history.low is None or history.median is None or history.high is None:
        return {}
    return {LOW: history.low, CENTRAL: history.median, HIGH: history.high}


def _show_history(report: CompanyReport, history: ROICHistory, tax: float) -> None:
    with st.expander("Исторический ROIC на новые вложения по 10‑K SEC"):
        if history.basis:
            st.caption(f"Приближение вложенного капитала: {history.basis.label}.")
        latest = next((window.end for window in history.windows if window.rate is not None), None)
        if latest and latest != report.roic_history[0]:
            st.caption(f"Последнее сопоставимое окно заканчивается {latest.end:%d.%m.%Y}. "
                       "Более свежие окна отображены с причинами исключения.")
        if history.windows:
            st.dataframe([{
                "Начало окна": window.start.end.isoformat(),
                "Конец окна": window.end.end.isoformat(),
                "Публикация 10‑K начала": window.start.filed.isoformat(),
                "Публикация 10‑K конца": window.end.filed.isoformat(),
                "Δ NOPAT, $ млрд": money(window.delta_nopat),
                "Δ капитала, $ млрд": money(window.delta_capital),
                "Предельный ROIC": percent(window.rate),
                "Состояние": window.reason or "Сопоставимое окно",
                "10‑K начала": report.filing_url(window.start),
                "10‑K конца": report.filing_url(window.end),
            } for window in history.windows], hide_index=True, width="stretch", column_config={
                "10‑K начала": st.column_config.LinkColumn(display_text="Открыть"),
                "10‑K конца": st.column_config.LinkColumn(display_text="Открыть"),
            })
        st.caption(
            f"Δ NOPAT ÷ Δ вложенного капитала за 2 и 3 финансовых года. "
            f"Для каждого года NOPAT считается по ставке {percent(tax)} без налоговой выгоды на операционный убыток. "
            f"Сопоставимых окон — {history.observations}. Границы — фактический минимум и максимум. "
            "Окна перекрываются. Диапазон описывает исторический разброс."
        )
        st.caption(
            "Гудвилл остаётся в балансовом капитале. Расходы по операционной аренде остаются в EBIT. "
            "Покупки бизнеса, выкупы акций, изменения маржи и запаздывание вклада CapEx в прибыль "
            "могут сдвинуть результат. Это оценка по компании в целом. Доходность отдельных проектов "
            "и условия устойчивого роста нужно обосновывать отдельно."
        )


def select_terminal_roic(report: CompanyReport, tax: float, growth: float) -> tuple[float, ROICHistory]:
    history = incremental_roic(report.roic_history, tax)
    points = _range(history)
    if points:
        st.caption(f"Исторический диапазон SEC — **{percent(history.low)} – {percent(history.high)}**, "
                   f"медиана **{percent(history.median)}**. Это ориентир для долгосрочного допущения.")

        def label(choice: str) -> str:
            if choice == MANUAL:
                return choice
            rate = points[choice]
            status = " · неприменимо при заданном росте" if not 0 <= growth < rate else ""
            return f"{choice} · {percent(rate)}{status}"

        choice = st.selectbox("Допущение по терминальному ROIC", [MANUAL, *points], format_func=label,
                              key=f"fin_terminal_roic_choice_{report.ticker}")
    else:
        st.info(f"Исторический диапазон ROIC недоступен. Требуется минимум {MIN_WINDOWS} "
                "сопоставимых многолетних окон SEC. Доступен ручной сценарий.")
        choice = MANUAL
    manual = st.number_input("ROIC на новый капитал, %", min_value=.1, max_value=100.0, value=12.0, step=.5,
                             key=f"fin_terminal_return_{report.ticker}_True", disabled=choice != MANUAL) / 100
    if choice == MANUAL:
        rate = manual
        if points and not history.low <= rate <= history.high:
            st.caption("Ручное допущение вне исторического диапазона SEC.")
    else:
        rate = points[choice]
        st.caption(f"В терминальном сценарии используется ROIC **{percent(rate)}**.")
    _show_history(report, history, tax)
    return rate, history


def render_roic_sensitivity(history: ROICHistory, growth: float, value: Callable[[float], float],
                            equity_adjustment: float) -> None:
    points = _range(history)
    if not points:
        return
    rows = []
    for label, rate in points.items():
        valid = 0 <= growth < rate
        enterprise = value(rate) if valid else None
        rows.append({
            "Профиль": label,
            "ROIC": percent(rate),
            "Доля реинвестиций": percent(growth / rate) if valid else "Неприменимо",
            "Стоимость бизнеса, $ млрд": money(enterprise),
            "Обыкновенный капитал, $ млрд": money(enterprise + equity_adjustment
                                                    if enterprise is not None else None),
        })
    st.markdown("**Чувствительность оценки к терминальному ROIC**")
    st.caption("Во всех строках одинаковы ставка, долгосрочный рост, прибыль пятого года и явные потоки.")
    st.dataframe(rows, hide_index=True, width="stretch")
