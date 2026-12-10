"""Near-term operating scenarios inside the company's existing valuation view."""
from dataclasses import replace

import streamlit as st

from research.filings import CompanyReport, FiscalPeriod
from research.quarter_dcf_inputs import available_actuals, with_actual_seasonality, with_segment_mix
from research.quarterly import (MARGIN_SEARCH_RANGE, QuarterlyAssumptions, QuarterlyValuation, evaluate_quarterly,
                                quarterly_base, required_operating_margin)
from ui.capital_views import money, percent

NEUTRAL = 'Равномерная база'
SEASONAL = 'Фактические кварталы SEC'
SEGMENTS = 'Сегменты SEC'


def _filing_url(cik: int, accession: str) -> str:
    return f'https://www.sec.gov/Archives/edgar/data/{cik}/{accession.replace("-", "")}/{accession}-index.htm'


def _render_actuals(report: CompanyReport, actuals) -> None:
    with st.expander('Фактические финансовые кварталы SEC'):
        if not actuals:
            st.info('Для выбранной базы пока нет квартальной истории SEC.')
            return
        rows = []
        for quarter in actuals[:12]:
            values = quarter.values
            cfo, capex = values.get('cfo'), values.get('capex')
            supplementary = next((item for item in quarter.source_accessions if item != quarter.accession), None)
            rows.append({'Квартал FY': f'Q{quarter.fiscal_quarter}', 'Конец периода': quarter.end.isoformat(),
                         'Доступно с': quarter.filed.isoformat(), 'Выручка, $ млрд': money(values.get('revenue')),
                         'Опер. прибыль, $ млрд': money(values.get('operating_income')),
                         'CFO, $ млрд': money(cfo), 'CapEx, $ млрд': money(capex),
                         'Отчётный FCF, $ млрд': money(cfo - capex if cfo is not None and capex is not None else None),
                         'Форма SEC': _filing_url(report.cik, quarter.accession),
                         'Форма для вычитания YTD': _filing_url(report.cik, supplementary) if supplementary else None})
        st.dataframe(rows, hide_index=True, width='stretch', column_config={
            'Форма SEC': st.column_config.LinkColumn(display_text='Открыть'),
            'Форма для вычитания YTD': st.column_config.LinkColumn(display_text='Открыть'),
        })
        st.caption('Дата доступности соответствует первичным формам. Если поток получен разностью накопительных '
                   'значений, указаны обе формы. Пропуски показателей видны как прочерк.')


def _render_segment_actuals(report: CompanyReport, records) -> None:
    with st.expander('Квартальные раскрытия по сегментам SEC'):
        if not records:
            st.info('Сопоставимых квартальных раскрытий по сегментам пока нет.')
            return
        rows = []
        for record in records:
            for segment in record.segments:
                rows.append({'Конец квартала': record.end.isoformat(), 'Финансовый сегмент': segment.name,
                             'Выручка, $ млрд': money(segment.revenue),
                             'Опер. прибыль сегмента, $ млрд': money(segment.operating_income),
                             'Опер. маржа сегмента': percent(segment.operating_income / segment.revenue)
                             if segment.operating_income is not None and segment.revenue > 0 else '—',
                             'Отчёт SEC': _filing_url(report.cik, record.accessions[0]),
                             'Доп. форма SEC': _filing_url(report.cik, record.accessions[1])
                             if len(record.accessions) > 1 else None})
        if rows:
            st.dataframe(rows, hide_index=True, width='stretch', column_config={
                'Отчёт SEC': st.column_config.LinkColumn(display_text='Открыть'),
                'Доп. форма SEC': st.column_config.LinkColumn(display_text='Открыть'),
            })
        products = [{'Конец квартала': row.end.isoformat(), 'Продуктовая группа': item.name,
                     'Выручка, $ млрд': money(item.revenue)} for row in records for item in row.products]
        if products:
            st.caption('Продуктовые раскрытия показаны отдельно. В сумму сегментов модели они не входят.')
            st.dataframe(products, hide_index=True, width='stretch')
        st.caption('Сегментная прибыль показана как раскрытая. Консолидированную маржу DCF задаёт сценарий.')


def _segment_records(report: CompanyReport, widget_key: str, demo: bool, as_of, period_end):
    from research.quarter_segments import fetch_quarter_segments, load_demo_quarter_segments

    records = load_demo_quarter_segments(report.ticker)
    if not demo:
        state_key = f'{widget_key}_sec_segments'
        if st.button('Загрузить квартальные сегменты из SEC', key=f'{state_key}_load'):
            with st.spinner('Читаем квартальные раскрытия SEC…'):
                try:
                    st.session_state[state_key] = fetch_quarter_segments(report)
                except Exception:
                    st.warning('SEC не вернула квартальные сегменты. Попробуйте загрузить их позже.')
        records = st.session_state.get(state_key, records)
    return tuple(row for row in records if row.end <= period_end and row.filed <= as_of)


def _segment_overrides(base, widget_key: str, sales_growth: float) -> tuple[tuple[str, float], ...]:
    names = {item.key: item.name for mix in base.segment_mix for item in mix.components if item.key}
    st.caption('Укажите, на сколько процентных пунктов годовой рост сегмента отличается от общего. '
               'К остаточной выручке применяется общий темп компании.')
    return tuple((key, st.number_input(f'{name} · поправка роста, п.п.',
                                       min_value=max(-60., -90. - sales_growth * 100), max_value=100.,
                                       value=0., step=1., key=f'{widget_key}_segment_{key}') / 100)
                 for key, name in names.items())


def render_quarterly_scenarios(report: CompanyReport, period: FiscalPeriod, *, cash_flow: float,
                               capex: float, operating_tax: float, sbc_addback: float, capitalization: float,
                               market_reference: bool, valuation: QuarterlyValuation,
                               firm: bool, demo: bool = True) -> None:
    base = quarterly_base(period, cash_flow, capex, operating_tax, sbc_addback)
    if base is None:
        st.info("Для квартальных сценариев нужны выручка и операционная прибыль за выбранный период.")
        return
    kind = "FCFF" if firm else "FCFE"
    widget_key = f"fin_quarter_{report.ticker}_{kind}_{period.end}"
    if not st.checkbox("Рассчитать квартальный сценарий", key=widget_key):
        return

    st.subheader("Квартальные сценарии")
    report_link = f"[Источник SEC от {period.filed:%d.%m.%Y}]({report.filing_url(period)})"
    if period == report.trailing:
        annual = report.years[0]
        report_link += f" и [годовой 10‑K]({report.filing_url(annual)})"
    st.markdown(f"Отсчёт кварталов от **{period.end:%d.%m.%Y}**, конца выбранного периода {kind}. {report_link}")
    as_of = min(report.as_of, period.filed)
    history = getattr(report, 'quarters', ())
    actuals = available_actuals(history, period.end, as_of)
    seasonal = with_actual_seasonality(base, actuals, period.end, as_of=as_of, firm=firm)
    _render_actuals(report, actuals)
    segment_records = _segment_records(report, widget_key, demo, as_of, period.end) if actuals else ()
    if actuals:
        _render_segment_actuals(report, segment_records)
    segmented = with_segment_mix(seasonal, actuals, segment_records, period.end, as_of=as_of) if seasonal else None
    model_options = {SEASONAL: seasonal, NEUTRAL: base} if seasonal else {NEUTRAL: base}
    if segmented:
        model_options[SEGMENTS] = segmented
    basis = st.radio('Основа квартального расчёта', list(model_options), horizontal=True, key=f'{widget_key}_basis')
    active_base = model_options[basis]
    if seasonal is None:
        st.info('Для расчёта сезонности нужны минимум 8 последовательных кварталов SEC с выручкой, '
                'операционной прибылью, CFO и CapEx. Доступна равномерная база.')
    else:
        st.caption(f'Доступно кварталов SEC · {len(actuals)}. Для сезонности используются последние '
                   '2–3 полных цикла финансовых кварталов. Ставка и ориентир пятого года общие для всех баз.')
        if segmented is None:
            st.caption('Сегментный расчёт доступен при четырёх последовательных кварталах с одинаковыми '
                       'сегментами, сопоставленными с консолидированной выручкой.')
    if basis == NEUTRAL:
        st.caption('Стартовая выручка каждого квартала равна четверти годовой или TTM выручки.')
    elif basis == SEGMENTS:
        st.caption('Квартальная выручка складывается из согласованных сегментов SEC и остатка до 5%, '
                   'когда выручка сегментов немного ниже консолидированной. Допуск округления сверху 0,2%.')
    cols = st.columns(4)
    quarters = cols[0].select_slider("Кварталов вперёд", options=[2, 3, 4], value=4,
                                     key=f"{widget_key}_horizon")
    sales_growth = cols[1].number_input("Рост выручки в годовом выражении, %", min_value=-80.0, max_value=150.0,
                                        value=0.0, step=1.0, key=f"{widget_key}_sales") / 100
    base_margin = round(base.operating_margin * 100, 4)
    margin_end = cols[2].number_input("Операционная маржа к концу сценария, %",
                                     min_value=min(-100.0, base_margin), max_value=max(100.0, base_margin),
                                     value=base_margin, step=0.5, key=f"{widget_key}_margin") / 100
    base_capex = round(base.capex_share * 100, 4)
    capex_end = cols[3].number_input("CapEx / выручка к концу сценария, %",
                                    min_value=0.0, max_value=max(200.0, base_capex),
                                    value=base_capex, step=0.5, key=f"{widget_key}_capex") / 100
    custom = QuarterlyAssumptions(quarters, sales_growth, margin_end, capex_end)
    alternatives = {
        "Пользовательский": custom,
        "Сдержанный": replace(custom, annualized_revenue_growth=sales_growth - .05,
                              end_operating_margin=margin_end - .03, end_capex_share=capex_end + .02),
        "Благоприятный": replace(custom, annualized_revenue_growth=sales_growth + .05,
                                 end_operating_margin=margin_end + .03, end_capex_share=max(0.0, capex_end - .02)),
    }
    if basis == SEGMENTS:
        overrides = _segment_overrides(active_base, widget_key, sales_growth)
        alternatives = {
            label: replace(scenario, segment_growth=tuple((key, scenario.annualized_revenue_growth + offset)
                                                          for key, offset in overrides))
            for label, scenario in alternatives.items()
        }
    selection = st.radio("Активный квартальный сценарий", list(alternatives), horizontal=True,
                         key=f"{widget_key}_scenario")
    assumptions = alternatives[selection]
    result = evaluate_quarterly(active_base, assumptions, valuation)
    implied = required_operating_margin(active_base, assumptions, valuation, capitalization)

    metrics = st.columns(3)
    metrics[0].metric("Квартальная оценка, $ млрд", money(result.equity_value), border=True)
    metrics[1].metric("FCF последнего квартала, $ млрд", money(result.operating_quarters[-1].cash_flow), border=True)
    name = "Операционная маржа в цене" if market_reference else "Операционная маржа для заданной капитализации"
    metrics[2].metric(name, percent(implied), border=True)
    low, high = (f"{bound:.0%}".replace("-", "−") for bound in MARGIN_SEARCH_RANGE)
    if implied is not None:
        difference = (implied - assumptions.end_operating_margin) * 100
        fitted = evaluate_quarterly(active_base, replace(assumptions, end_operating_margin=implied), valuation)
        st.caption(f"Поиск маржи от {low} до {high}. Найденная маржа даёт {difference:+.2f} п.п. "
                   f"к активному сценарию при тех же выручке, CapEx и ставке.")
        st.caption(f"Подстановка найденной маржи до округления даёт оценку {money(fitted.equity_value)} млрд USD "
                   f"при капитализации {money(capitalization)} млрд USD.")
    elif capitalization > 0:
        st.caption(f"Заданная капитализация за пределами оценок при марже от {low} до {high}. "
                   "Проверьте допущения по выручке, CapEx и долгосрочному FCF.")
    else:
        st.caption("Укажите капитализацию выше, чтобы вычислить требуемую операционную маржу.")

    st.dataframe([
        {"Период": f"Квартал {number}", "Выручка, $ млрд": money(row.revenue),
         "Опер. маржа": percent(row.operating_margin), "Поправка конверсии": percent(row.cash_conversion),
         "CapEx, $ млрд": money(row.capex), "FCF до финансирования, $ млрд": money(row.cash_flow)}
        for number, row in enumerate(result.operating_quarters, start=1)
    ], hide_index=True, width="stretch")
    if basis != NEUTRAL:
        st.caption('Сезонные поправки к марже и CapEx получены из SEC. '
                   + ('Денежная конверсия FCFF сохраняет выбранную нормализацию.' if firm else
                      'Сезонность денежной конверсии FCFE рассчитана по CFO.')
                   + ' Для следующих лет используется поток без сезонности последнего показанного квартала.')
    else:
        st.caption('Маржа и доля CapEx плавно меняются к выбранным значениям. Денежная конверсия '
                   'фиксирована в процентах от выручки и согласована с нормализацией выше.')

    if result.operating_quarters[0].segment_revenue:
        st.markdown('**Выручка квартального сценария по сегментам**')
        st.dataframe([{'Период': f'Квартал {number}', 'Сегмент': segment, 'Выручка, $ млрд': money(amount),
                       'Доля выручки квартала': percent(amount / row.revenue)}
                      for number, row in enumerate(result.operating_quarters, start=1)
                      for segment, amount in row.segment_revenue], hide_index=True, width='stretch')

    if seasonal:
        bases_to_compare = {NEUTRAL: base, SEASONAL: seasonal}
        if segmented:
            bases_to_compare[SEGMENTS] = segmented
        neutral = evaluate_quarterly(base, assumptions, valuation)
        comparison = []
        for label, compared_base in bases_to_compare.items():
            compared = evaluate_quarterly(compared_base, assumptions, valuation)
            comparison.append({'База': label, 'Квартальная оценка, $ млрд': money(compared.equity_value),
                               'Разница к равномерной базе, $ млрд': money(compared.equity_value - neutral.equity_value)})
        st.markdown('**Влияние квартальной базы на оценку**')
        st.dataframe(comparison, hide_index=True, width='stretch')
        st.caption('Сравнение удерживает ставку, пятилетний ориентир потока и остальные вводные постоянными. '
                   'Поправки к темпам отдельных сегментов применяются в сегментном расчёте.')

    if base.sbc_addback_margin:
        st.caption(f"Вознаграждение акциями прибавляется к EBIT перед расчётом налога. "
                   f"Поправка равна {percent(base.sbc_addback_margin)} выручки. "
                   "Операционная маржа в таблице приведена до этой поправки.")

    st.dataframe([
        {"Сценарий": label, "Годовой темп выручки": percent(scenario.annualized_revenue_growth),
         "Опер. маржа на выходе": percent(scenario.end_operating_margin),
         "CapEx / выручка на выходе": percent(scenario.end_capex_share),
         "Оценка, $ млрд": money(evaluate_quarterly(active_base, scenario, valuation).equity_value)}
        for label, scenario in alternatives.items()
    ], hide_index=True, width="stretch")
    flow_label = "FCFF после налога" if firm else "FCF акционерам с нормализацией"
    if valuation.terminal_flow is None:
        terminal_basis = "Поток пятого года служит базой для терминальной стоимости."
    else:
        terminal_basis = (f"Для терминальной стоимости используется поток шестого года "
                          f"после реинвестиций — {money(valuation.terminal_flow)} млрд USD.")
    st.caption(f"База · {flow_label}. Ставка · {percent(valuation.discount_rate)}. Терминальный рост · "
               f"{percent(valuation.terminal_growth)}. Выбранные кварталы входят в общий пятилетний горизонт. "
               f"К концу четвёртого года поток плавно выходит на заданный годовой уровень {money(valuation.year_five_flow)} млрд USD. "
               f"Тот же уровень держится весь пятый год. {terminal_basis}")
    if not firm:
        st.caption("Чистое финансирование равномерно распределено по кварталам. "
                   "Разводнение применяется к доле текущих владельцев на те же даты, что и дисконтирование.")
    if cash_flow <= 0:
        st.info("Последний нормализованный FCF отрицательный или нулевой. Положительный поток пятого года "
                "определяет заданный выше сценарий восстановления.")
