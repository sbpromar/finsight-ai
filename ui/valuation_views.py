"""Equity and firm DCF with editable normalization and explicit scenario ranges."""
import pandas as pd
import streamlit as st

from research.capital import capital_structure, disclosed_net_debt_issuance, normalized_fcf
from research.filings import CompanyReport, FiscalPeriod
from research.quarterly import QuarterlyValuation
from research.valuation import (HORIZON, cost_of_capital, enterprise_to_common, funded_equity_dcf, recovery_dcf,
                                solve_valuation_input, stable_cash_flow)
from ui.capital_views import BILLION, money, percent
from ui.dcf_backtest_views import render_dcf_backtest
from ui.investment_views import render_investment_case
from ui.quarterly_views import render_quarterly_scenarios
from ui.roic_views import render_roic_sensitivity, select_terminal_roic


def _period(report: CompanyReport) -> FiscalPeriod:
    latest = report.years[0]
    if report.trailing is not None:
        selected = st.radio("База денежного потока", ["Последние 12 месяцев", "Последний 10‑K"], horizontal=True)
        if selected == "Последние 12 месяцев":
            st.markdown("12 месяцев = последний финансовый год + текущий YTD − сопоставимый YTD год назад. "
                        f"[Годовой 10‑K]({report.filing_url(latest)}) · "
                        f"[10‑Q с обоими периодами YTD]({report.filing_url(report.trailing)})")
            return report.trailing
    return latest


def _equity_inputs(report: CompanyReport, period: FiscalPeriod) -> tuple[float, float, float, float]:
    sbc = period.values.get("sbc")
    choices = ["Оставить отчётный поток", "Учесть разводнение первых 5 лет"]
    if sbc is not None:
        choices.insert(0, "Вычесть SBC из потока")
    treatment = st.radio("Как учесть вознаграждение акциями", choices, horizontal=True)
    dilution = 0.0
    with st.expander("Нормализация FCF и финансирование"):
        cols = st.columns(2)
        adjustment = BILLION * cols[0].number_input(
            "Корректировка операционного потока, млрд USD", value=0.0, step=.5,
            help="Плюс убирает разовый денежный отток. Минус исключает разовое поступление.",
        )
        capex = BILLION * cols[1].number_input(
            "Нормализованный денежный CapEx, млрд USD", min_value=0.0,
            value=round(period.values["capex"] / BILLION, 4), step=.5,
            key=f"fin_norm_capex_{report.ticker}_{period.end}",
        )
        stock_pay = sbc if treatment == "Вычесть SBC из потока" else 0
        flow = normalized_fcf(period, adjustment, capex) - stock_pay
        st.caption(f"Млрд USD · отчётный FCF {money(period.fcf)} · корректировка CFO {money(adjustment)} · "
                   f"изменение CapEx {money(period.values['capex'] - capex)} · "
                   f"влияние SBC {money(-stock_pay)} · нормализованный FCF {money(flow)}.")
        cols = st.columns(2)
        financing = BILLION * cols[0].number_input(
            "Чистое финансирование в год, млрд USD", value=0.0, step=.5,
            help="Первые пять лет. Новые займы минус погашения, включая основной долг по финансовой аренде при необходимости.",
        )
        if treatment == "Учесть разводнение первых 5 лет":
            dilution = cols[1].number_input("Рост числа акций в год, %", min_value=0.0,
                                             max_value=20.0, value=2.0, step=.5) / 100
        actual = disclosed_net_debt_issuance(period)
        st.caption(f"Отчётная разница привлечения и погашения по доступным строкам за этот период — {money(actual)} млрд USD. "
                   "Проверьте будущие проценты в корректировке операционного потока. "
                   "Модель обнуляет чистое финансирование и рост числа акций за границей пятого года.")
    if dilution:
        st.caption("Разводнение уменьшает долю сегодняшних акций в будущих потоках.")
    return flow, financing, dilution, capex


def _firm_inputs(report: CompanyReport, period: FiscalPeriod) -> tuple[float, float, float, float, float]:
    structure = capital_structure(report.balance)
    st.caption("FCFF считается от операционной прибыли до процентов. "
               "После дисконтирования стоимость бизнеса переводится в стоимость обыкновенного капитала.")
    cols = st.columns(3)
    tax = cols[0].number_input("Ставка налога, %", min_value=0.0, max_value=60.0, value=25.0, step=1.0) / 100
    depreciation = BILLION * cols[1].number_input(
        "Амортизация, млрд USD", min_value=0.0,
        value=round(max(0.0, period.values.get("depreciation", 0)) / BILLION, 4), step=.5,
        help="При отсутствии тега уточните сумму в отчёте. По умолчанию в этом случае показывается 0.",
    )
    working_capital = BILLION * cols[2].number_input(
        "Прирост оборотного капитала, млрд USD", value=0.0, step=.5,
        help="Положительная сумма уменьшает FCFF. Уточните по отчётности.",
    )
    cols = st.columns(3)
    capex = BILLION * cols[0].number_input(
        "Нормализованный CapEx, млрд USD", min_value=0.0,
        value=round(period.values["capex"] / BILLION, 4), step=.5,
        key=f"fin_fcff_capex_{report.ticker}_{period.end}",
    )
    sbc = period.values.get("sbc")
    add_back_sbc = cols[1].checkbox("Добавить SBC обратно к EBIT", value=False, disabled=sbc is None)
    if "depreciation" not in period.values:
        st.info("Амортизация для выбранного периода не подставлена из отчётности. Проверьте ввод.")
    sbc_addback = sbc if add_back_sbc and sbc is not None else 0.0
    ebit = period.values["operating_income"] + sbc_addback
    flow = ebit - max(ebit, 0) * tax + depreciation - capex - working_capital
    cols[2].caption("В отчётном EBIT вознаграждение акциями уже учтено в расходах.")

    with st.expander("Из стоимости бизнеса в стоимость обыкновенных акций", expanded=True):
        if report.balance:
            st.caption(f"Баланс на {report.balance.end:%d.%m.%Y}. Проверьте объём избыточной ликвидности и состав долга.")
        cols = st.columns(3)
        default_cash = (structure.cash_and_short_investments if structure.cash_and_short_investments is not None
                        else structure.cash)
        cash = cols[0].number_input("Избыточные деньги и вложения, млрд USD", min_value=0.0,
                                    value=round((default_cash or 0) / BILLION, 4),
                                    step=.5, key=f"fin_fcff_cash_{report.ticker}")
        debt = cols[1].number_input("Долг, млрд USD", min_value=0.0,
                                    value=round((structure.gross_debt or 0) / BILLION, 4),
                                    step=.5, key=f"fin_fcff_debt_{report.ticker}")
        claims = cols[2].number_input("Прочие требования к капиталу, млрд USD", min_value=0.0,
                                      value=round(((structure.preferred or 0) + (structure.minority or 0)) / BILLION, 4),
                                      step=.5, key=f"fin_fcff_claims_{report.ticker}")
        if structure.finance_leases and st.checkbox(
                f"Добавить финансовую аренду к долгу — {money(structure.finance_leases)} млрд USD",
                help="Включите, если обязательства по финансовой аренде ещё не входят в выбранный долг.",
                key=f"fin_fcff_lessor_{report.ticker}"):
            debt += structure.finance_leases / BILLION
        st.caption("В прочие требования можно включить привилегированный капитал, доли меньшинства и финансовую аренду, "
                   "если она ещё не учтена в долге. Операционная аренда учитывается через расходы бизнеса.")
        if structure.gross_debt is None:
            st.warning("Отчётный долг не найден. Введённую оценку нужно проверить по балансу.")
    adjustment = enterprise_to_common(0, cash * BILLION, debt * BILLION, claims * BILLION)
    return flow, adjustment, tax, capex, sbc_addback


def _rate_input(panel, rate_name: str, firm: bool, tax: float) -> float:
    with panel:
        if not st.checkbox("Рассчитать ставку из компонентов", key=f"fin_rate_components_{firm}"):
            return st.slider(rate_name, 5, 25, 10, format="%d%%") / 100
        risk_free = st.number_input("Безрисковая ставка, %", min_value=0., max_value=20., value=4.0, step=.25) / 100
        beta = st.number_input("Бета", min_value=0., max_value=5., value=1.0, step=.1)
        premium = st.number_input("Рыночная премия за риск, %", min_value=0., max_value=25., value=5.0, step=.25) / 100
        if firm:
            debt_rate = st.number_input("Стоимость долга до налогов, %", min_value=0.,
                                        max_value=30., value=6.0, step=.25) / 100
            weight = st.number_input("Доля долга в рыночной стоимости капитала, %", min_value=0.,
                                     max_value=100., value=20.0, step=1.) / 100
            rate = cost_of_capital(risk_free, beta, premium, debt_rate, weight, tax)
        else:
            rate = cost_of_capital(risk_free, beta, premium)
        st.caption(f"{rate_name} по указанным компонентам — {percent(rate)}. Начальные вводные условны.")
        return rate


def render_valuation(report: CompanyReport, demo: bool, capitalization: float) -> None:
    render_dcf_backtest(report.ticker)
    if not demo and not st.checkbox("Это нефинансовая компания", key=f"fin_dcf_confirm_{report.ticker}"):
        return
    period = _period(report)
    mode = st.radio("Метод оценки", ["Поток акционерам (FCFE)", "От стоимости бизнеса (FCFF)"], horizontal=True)
    firm = mode == "От стоимости бизнеса (FCFF)"
    if ("capex" not in period.values or (firm and period.values.get("operating_income") is None)
            or (not firm and period.fcf is None)):
        st.info("Для этого метода не хватает отчётных строк за выбранный период.")
        return
    if firm:
        cash_flow, adjustment, tax, capex, sbc_addback = _firm_inputs(report, period)
        financing = dilution = 0.0
    else:
        cash_flow, financing, dilution, capex = _equity_inputs(report, period)
        adjustment = 0.0
        tax = sbc_addback = 0.0

    st.markdown(f"База на {period.end:%d.%m.%Y} — **{money(cash_flow)} млрд USD**.")
    recovery = cash_flow <= 0
    fields = st.columns(3)
    if recovery:
        parameter = BILLION * fields[0].number_input(
            "Целевой поток в год 5, млрд USD", min_value=.001, value=5.0, step=.5,
            help="Условный сценарий восстановления. Поток меняется линейно между базой и целевым годом.",
        )
    else:
        parameter = fields[0].slider("Рост потока в первые 5 лет", -25, 60, 10, format="%d%%") / 100
    rate_name = "Средневзвешенная стоимость капитала" if firm else "Требуемая доходность акционера"
    rate = _rate_input(fields[1], rate_name, firm, tax)
    terminal = fields[2].slider("Долгосрочный рост", -2.0, 5.0, 2.5, .5, format="%.1f%%") / 100
    if rate <= max(0, terminal):
        st.warning("Ставка должна быть выше долгосрочного роста.")
        return
    if rate - terminal <= .025:
        st.warning("Малый разрыв между ставкой и долгосрочным ростом делает оценку особенно чувствительной.")

    model = recovery_dcf if recovery else funded_equity_dcf
    linked = st.checkbox("Связать долгосрочный рост с реинвестициями",
                         key=f"fin_terminal_reinvestment_{report.ticker}_{firm}")
    stable = None
    roic_history = None
    if linked:
        return_name = "ROIC на новый капитал" if firm else "ROE на новый собственный капитал"
        earnings_name = "NOPAT пятого года" if firm else "Прибыль обыкновенных акционеров пятого года"
        reported = period.values.get("operating_income" if firm else "net_income")
        if reported is not None and firm:
            reported -= max(reported, 0) * tax
        proposed = reported if reported is not None and reported > 0 else 0.0
        earnings_help = ("Сценарное допущение. Ориентир — положительный NOPAT отчётного периода." if firm else
                         "Ориентир — отчётная чистая прибыль, которая может включать доли меньшинства "
                         "или выплаты по привилегированным акциям. Введите нормализованную прибыль, "
                         "доступную обыкновенным акционерам в пятом году.")
        terminal_inputs = st.columns(2) if not firm else None
        earnings_field = terminal_inputs[0] if terminal_inputs else st
        earnings = BILLION * earnings_field.number_input(
            f"{earnings_name} до реинвестиций, млрд USD", min_value=0.0,
            value=round(proposed / BILLION, 4), step=1.0,
            key=f"fin_terminal_earnings_{report.ticker}_{firm}_{period.end}",
            help=earnings_help,
        )
        if firm:
            incremental_return, roic_history = select_terminal_roic(report, tax, terminal)
        else:
            incremental_return = terminal_inputs[1].number_input(
                f"{return_name}, %", min_value=0.1, max_value=100.0,
                value=12.0, step=.5, key=f"fin_terminal_return_{report.ticker}_{firm}",
            ) / 100
        if firm and not 0 <= terminal < incremental_return:
            st.warning(f"Терминальный ROIC {percent(incremental_return)} неприменим при росте {percent(terminal)}. "
                       "Для модели нужен неотрицательный рост ниже ROIC.")
            return
        try:
            stable = stable_cash_flow(earnings, terminal, incremental_return)
        except ValueError as exc:
            st.warning(str(exc))
            return

    def valid_scenario(discount, terminal_growth):
        return discount > max(0, terminal_growth) and (not linked or 0 <= terminal_growth < incremental_return)

    def result(p, discount, terminal_growth, scenario_roic=None):
        terminal_flow = None
        if linked:
            assumed_return = incremental_return if scenario_roic is None else scenario_roic
            terminal_flow = stable_cash_flow(earnings, terminal_growth, assumed_return).cash_flow
        return model(cash_flow, p, discount, terminal_growth, financing, dilution, terminal_flow=terminal_flow)

    rows = []
    scenario_inputs = (
        ("Сдержанный", parameter * .7 if recovery else parameter - .05, rate + .02, terminal - .005),
        ("Базовый", parameter, rate, terminal),
        ("Благоприятный", parameter * 1.3 if recovery else parameter + .05, rate - .02, terminal + .005),
    )
    value_label = "Поток года 5, млрд USD" if recovery else "Рост первых 5 лет"
    modeled = []
    conservative = None
    for label, p, discount, terminal_growth in scenario_inputs:
        value = result(p, discount, terminal_growth) if valid_scenario(discount, terminal_growth) else None
        common = value.amount + adjustment if value else None
        if label == "Сдержанный":
            conservative = common
        if common is not None:
            modeled.append(common)
        rows.append({
            "Сценарий": label, value_label: money(p) if recovery else percent(p),
            "Ставка": percent(discount), "Рост после года 5": percent(terminal_growth),
            "Обыкновенный капитал, млрд USD": money(common),
            "Терминальная доля": percent(value.terminal_weight) if value else "—",
        })
    base = result(parameter, rate, terminal)
    metrics = st.columns(3)
    metrics[0].metric("Оценка, $ млрд", money(base.amount + adjustment), border=True)
    metrics[1].metric("После 5-го года", percent(base.terminal_weight), border=True)
    low, high = (0.001 * BILLION, max(500 * BILLION, parameter * 5)) if recovery else (-.80, 1.0)
    implied = solve_valuation_input(
        capitalization, lambda p: result(p, rate, terminal).amount + adjustment, low, high,
    )
    market_reference = (not demo and capitalization > 0
                        and st.session_state.get(f"fin_cap_source_{report.ticker}") == "Yahoo Finance")
    reference = "в цене" if market_reference else "при заданной капитализации"
    implied_label = f"Поток года 5 {reference}, $ млрд" if recovery else f"Рост {reference}"
    metrics[2].metric(implied_label,
                      money(implied) if recovery else percent(implied), border=True)
    if stable is not None:
        original = model(cash_flow, parameter, rate, terminal, financing, dilution)
        st.markdown("**Рост и реинвестиции после пятого года**")
        cols = st.columns(3)
        cols[0].metric("Доля реинвестиций", percent(stable.reinvestment_rate), border=True)
        cols[1].metric("Реинвестиции года 6, $ млрд", money(stable.reinvestment), border=True)
        cols[2].metric("Свободный поток года 6, $ млрд", money(stable.cash_flow), border=True)
        st.caption(f"Прибыль года 6 до реинвестиций — {money(stable.earnings)} млрд USD. "
                   f"Доля реинвестиций равна росту, делённому на {return_name}. "
                   f"Отдача за вычетом ставки дисконтирования — {(incremental_return - rate) * 100:+.1f} п.п.")
        st.caption(f"Прежняя оценка при тех же явных потоках, ставке и росте — "
                   f"{money(original.amount + adjustment)} млрд USD. "
                   f"Эффект перехода на сценарий реинвестиций — {money(base.amount - original.amount)} млрд USD.")
        st.caption("Потоки и финансирование первых пяти лет сохранены. Для FCFE применяется допущение "
                   "об устойчивой структуре финансирования после пятого года.")
        if roic_history is not None:
            render_roic_sensitivity(roic_history, terminal,
                                    lambda roic: result(parameter, rate, terminal, roic).amount, adjustment)
    structure = capital_structure(report.balance)
    if structure.shares:
        per_share = (base.amount + adjustment) / structure.shares
        st.caption(f"Оценка на текущую отчётную акцию — USD {per_share:,.2f}. "
                   "Сверьте дату баланса и классы акций.")
    if firm:
        text = f"Стоимость операционного бизнеса — {money(base.amount)} млрд USD."
        st.caption(text + " Терминальная доля рассчитана от стоимости бизнеса.")
    if implied is None:
        st.caption("Обратная оценка потребует доступной капитализации и решения в диапазоне модели.")

    render_investment_case(report, demo, capitalization, base_value=base.amount + adjustment,
                           conservative_value=conservative, parameter=parameter, implied=implied,
                           recovery=recovery, market_reference=market_reference)

    st.markdown("**Диапазон по сценариям**")
    st.dataframe(rows, hide_index=True, width="stretch")
    st.caption(f"От **{money(min(modeled))}** до **{money(max(modeled))}** млрд USD по допустимым сценариям. "
               "Изменения роста и ставки в крайних сценариях условны. При ставке не выше терминального роста "
               "значение не показывается. Режим реинвестиций также требует неотрицательного роста ниже отдачи.")
    if min(modeled) < 0:
        st.info("Отрицательное значение показывает дефицит покрытия по выбранному сценарию денежного потока.")
    parameters = [parameter * factor for factor in (.6, .8, 1, 1.2, 1.4)] if recovery else [
        parameter + shift for shift in (-.10, -.05, 0, .05, .10)
    ]
    discounts = [rate + shift / 100 for shift in (-2, -1, 0, 1, 2)]
    sensitivity = pd.DataFrame(
        [[(result(p, discount, terminal).amount + adjustment) / BILLION
          if valid_scenario(discount, terminal) else None for p in parameters] for discount in discounts],
        index=[percent(rate) for rate in discounts],
        columns=[money(p) if recovery else percent(p) for p in parameters],
    )
    sensitivity.index.name = rate_name
    st.markdown("**Таблица чувствительности, млрд USD**")
    st.caption(f"Столбцы — {value_label.lower()}.")
    st.dataframe(sensitivity.style.format(precision=1, na_rep="—"), width="stretch")

    year_five_flow = parameter if recovery else cash_flow * (1 + parameter) ** HORIZON
    render_quarterly_scenarios(
        report, period, cash_flow=cash_flow, capex=capex, operating_tax=tax, sbc_addback=sbc_addback, firm=firm,
        capitalization=capitalization, market_reference=market_reference,
        valuation=QuarterlyValuation(
            rate, terminal, year_five_flow, financing, dilution, adjustment,
            terminal_flow=stable.cash_flow if stable is not None else None,
        ),
    )
