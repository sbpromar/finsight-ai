"""Capital structure and segment economics views."""
from dataclasses import replace
from math import isfinite

import pandas as pd
import streamlit as st

from research.capital import capital_structure, disclosed_net_debt_issuance
from research.filings import CompanyReport, MATURITY_TAGS
from research.reinvestment import ProjectInputs, project_returns
from research.segments import fetch_segments, load_demo_segments

BILLION = 1_000_000_000


def money(amount: float | None) -> str:
    return "—" if amount is None or not isfinite(amount) else f"{amount / BILLION:,.2f}"


def percent(value: float | None) -> str:
    return "—" if value is None or not isfinite(value) else f"{value:.1%}"


def render_balance(report: CompanyReport) -> None:
    st.subheader("Долг, ликвидность и аренда")
    position = report.balance
    structure = capital_structure(position)
    if position is None:
        st.info("Подходящие строки баланса сейчас недоступны.")
    else:
        st.markdown(f"Баланс на **{position.end:%d.%m.%Y}** · "
                    f"[Форма в SEC]({report.filing_url(position)})")
        cols = st.columns(3)
        cols[0].metric("Денежные средства, $ млрд", money(structure.cash), border=True)
        cols[1].metric("Отчётный долг, $ млрд", money(structure.gross_debt), border=True)
        cols[2].metric("Чистый долг, $ млрд", money(structure.net_debt), border=True)
        st.caption(f"{structure.coverage} Из долга вычтены "
                   f"{'денежные средства и краткосрочные вложения' if structure.cash_and_short_investments is not None else 'доступные денежные средства'}.")
        fields = {
            "Деньги и краткосрочные вложения": structure.cash_and_short_investments,
            "Обязательства по финансовой аренде": structure.finance_leases,
            "Обязательства по операционной аренде": structure.operating_leases,
            "Обязательства по ещё не начавшейся операционной аренде": structure.uncommenced_leases,
            "Привилегированный капитал по балансу": structure.preferred,
            "Неконтролирующие доли по балансу": structure.minority,
        }
        st.dataframe(
            [{"Статья": label, "Млрд USD": money(amount)} for label, amount in fields.items()],
            hide_index=True, width="stretch",
        )
        st.caption("Пустые поля означают отсутствие пригодной строки. Аренда показана отдельно: "
                   "финансовая аренда может входить в отчётный долг, а ещё не начавшиеся договоры могут быть недисконтированными.")

    st.subheader("Погашение основного долга")
    schedule = report.maturities
    if schedule:
        st.dataframe(
            [{"Срок от годового баланса": label, "Основной долг, млрд USD": money(schedule.values.get(label))}
             for label in MATURITY_TAGS], hide_index=True, width="stretch",
        )
        st.markdown(f"График на **{schedule.end:%d.%m.%Y}** по примечанию к годовому 10‑K. "
                    f"[Открыть источник]({report.filing_url(schedule)})")
        if position and position.end != schedule.end:
            st.caption("Дата годового графика может отличаться от даты последнего баланса. "
                       "Новые займы и погашения после этой даты в графике не отражены.")
    else:
        st.info("График погашений в доступных стандартизированных строках не найден. Проверьте примечание о долге в 10‑K.")

    st.subheader("Финансирование и число акций")
    rows = []
    for year in report.years:
        diluted_shares = year.values.get("diluted_shares")
        rows.append({
            "Финансовый год до": year.end.isoformat(),
            "Привлечено долга, млрд USD": money(year.values.get("debt_issued")),
            "Погашено долгов, млрд USD": money(year.values.get("debt_repaid")),
            "Разница по раскрытым строкам, млрд USD": money(disclosed_net_debt_issuance(year)),
            "Средневзвешенные разводнённые акции, млн": (
                f"{diluted_shares / 1e6:,.1f}" if diluted_shares is not None else "—"
            ),
        })
    st.dataframe(rows, hide_index=True, width="stretch")
    if structure.shares:
        st.caption(f"Фактические акции в обращении по балансу — {structure.shares / 1e6:,.1f} млн. "
                   "Средневзвешенное разводнённое число для EPS отражает также выплаты акциями и выкуп.")
    st.caption("Разница денежных строк долга может пропускать отдельные инструменты. "
               "По динамике средневзвешенного числа акций полезно проверять сплиты, выкупы и конвертацию.")


def render_segments(report: CompanyReport, demo: bool) -> None:
    annual = report.years[0]
    prior = report.years[1].end if len(report.years) > 1 else None
    data = load_demo_segments().get(report.ticker, {})
    if data.get("accession") != annual.accession:
        data = {}
    st.subheader("Экономика сегментов")
    st.markdown(f"Раскрытие за год до **{annual.end:%d.%m.%Y}** · "
                f"[Примечания к 10‑K]({report.filing_url(annual)})")
    if not data and not demo:
        cache_key = f"fin_segments_{report.ticker}_{annual.accession}"
        if st.button("Извлечь сегменты из 10‑K", key=f"{cache_key}_load"):
            with st.spinner("Читаем сегментную разметку примечаний SEC…"):
                try:
                    st.session_state[cache_key] = fetch_segments(report.ticker, annual.accession, annual.end, prior)
                except Exception:
                    st.session_state[cache_key] = {}
        data = st.session_state.get(cache_key, {})

    for label, items in (("Отчётные сегменты", data.get("segments", [])),
                         ("Выручка по продуктам и услугам", data.get("products", []))):
        if not items:
            continue
        st.markdown(f"**{label}**")
        st.dataframe(
            [{"Направление": item["name"], "Выручка, млрд USD": money(item["revenue"]),
              "Рост год к году": percent(item["revenue"] / item["prior_revenue"] - 1)
              if item.get("prior_revenue") else "—",
              "Опер. результат, млрд USD": money(item.get("operating_income")),
              "Маржа по раскрытию": percent(item["operating_income"] / item["revenue"])
              if item.get("operating_income") is not None else "—"} for item in items],
            hide_index=True, width="stretch",
        )
    if not data.get("segments") and not data.get("products"):
        st.info("Сегментных строк с сопоставимой разметкой пока нет. Откройте примечания, чтобы проверить раскрытие.")
    else:
        st.caption("Названия сделаны из XBRL-разметки отчёта. Продуктовые категории могут пересекаться. "
                   "Сегментная прибыль может исключать расходы центра и отличаться от консолидированной.")

    st.subheader("Что должно окупить новые вложения?")
    st.caption("Модель проекта с линейным выходом на заданную загрузку и ограниченным сроком работы. "
               "Начальные значения условные. Отчётность сегмента выше даёт контекст для оценки масштаба.")
    cols = st.columns(3)
    investment = cols[0].number_input("Начальные вложения, млрд USD", min_value=.001, value=10.0, step=.5)
    revenue = cols[1].number_input("Выручка при полной загрузке, млрд USD", min_value=.001, value=6.0, step=.5)
    utilization = cols[2].slider("Целевая загрузка", 0, 100, 75, format="%d%%") / 100
    cols = st.columns(3)
    margin = cols[0].slider("Денежная маржа после переменных затрат", 0, 100, 40, format="%d%%") / 100
    fixed = cols[1].number_input("Постоянные расходы, млрд USD в год", min_value=0.0, value=.35, step=.05)
    maintenance = cols[2].number_input("Поддерживающий CapEx, млрд USD в год", min_value=0.0, value=.25, step=.05)
    cols = st.columns(3)
    life = cols[0].slider("Срок проекта, лет", 1, 25, 12)
    ramp = cols[1].slider("Выход на целевую загрузку, лет", 1, 10, 3)
    rate = cols[2].slider("Ставка для проекта", 1, 30, 10, format="%d%%") / 100
    if ramp > life:
        st.warning("Выход на целевую загрузку должен укладываться в срок проекта.")
        return
    inputs = ProjectInputs(investment, revenue, margin, fixed, maintenance, ramp, life, rate)
    result = project_returns(inputs, utilization)
    breakeven = result.break_even_utilization
    cols = st.columns(4)
    cols[0].metric("NPV, млрд USD", f"{result.npv:,.2f}", border=True)
    cols[1].metric("IRR", percent(result.irr), border=True)
    cols[2].metric("Простая окупаемость", f"{result.payback:.1f} лет" if result.payback is not None else "—", border=True)
    cols[3].metric("Загрузка при NPV = 0", percent(breakeven), border=True)
    if breakeven is None or breakeven > 1:
        st.info("При этих допущениях проект не достигает NPV = 0 даже при полной загрузке.")

    flow_series = pd.Series(result.cash_flows, index=pd.Index(range(life + 1), name="Год"), name="FCF проекта")
    st.bar_chart(flow_series, y_label="млрд USD", color="#E8B44A")
    sensitivity = []
    for shift in (-.15, 0, .15):
        scenario_utilization = min(1.0, max(0.0, utilization + shift))
        for margin_shift in (-.10, 0, .10):
            altered = replace(inputs, contribution_margin=min(1.0, max(0.0, margin + margin_shift)))
            sensitivity.append({
                "Загрузка": percent(scenario_utilization),
                "Денежная маржа": percent(altered.contribution_margin),
                "NPV, млрд USD": round(project_returns(altered, scenario_utilization).npv, 3),
            })
    st.markdown("**Чувствительность NPV к загрузке и марже**")
    st.dataframe(sensitivity, hide_index=True, width="stretch")
    st.caption("Потоки в сценарии заданы после налогов и до финансирования, расходы указаны отдельно. "
               "Остаточная стоимость после окончания проекта равна нулю. "
               "Расчёт окупаемости использует простые, недисконтированные потоки.")
