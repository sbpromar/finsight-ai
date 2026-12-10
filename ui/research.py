"""A research workspace grounded in annual SEC filings and explicit assumptions."""
from datetime import datetime, timedelta
from math import ceil, isfinite
import os
from urllib.parse import quote
from zoneinfo import ZoneInfo

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

from research.drivers import cash_flow_inputs, decompose_fcf, stress_cash_flow
from research.filings import CompanyReport, DEMO_GROUPS, DEMO_TICKERS, TICKER_PATTERN, load_demo, load_live
from research.risk import annual_performance, compare_history, price_series, read_prices_csv
from research.sources import fetch_management_excerpt, load_source_notes
from ui.capital_views import render_balance, render_segments
from ui.data import get_profile
from ui.forecast_views import render_forecast
from ui.investment_views import render_experts
from ui.prices import get_price_stats
from ui.valuation_views import render_valuation

BILLION = 1_000_000_000
COLUMNS = {
    "revenue": "Выручка",
    "operating_income": "Операционная прибыль",
    "net_income": "Чистая прибыль",
    "cfo": "Операционный денежный поток",
    "capex": "Денежный CapEx",
    "sbc": "Вознаграждение акциями (SBC)",
}
DEMO_FCF_MULTIPLE = 25


def _money(amount: float | None) -> str:
    return "—" if amount is None else f"{amount / BILLION:,.1f}".replace(",", " ").replace(".", ",")


def _ratio(numerator: float | None, denominator: float | None) -> float | None:
    return numerator / denominator if numerator is not None and denominator is not None and denominator > 0 else None


def _percent(value: float | None) -> str:
    return "—" if value is None else f"{value:.1%}"


def _revenue_growth(report: CompanyReport) -> float | None:
    if len(report.years) < 2:
        return None
    current, previous = report.years[:2]
    if not 335 <= (current.end - previous.end).days <= 395:
        return None
    ratio = _ratio(current.values.get("revenue"), previous.values.get("revenue"))
    return None if ratio is None else ratio - 1


def _fundamentals(company: CompanyReport, peers: list[CompanyReport]) -> None:
    cols = st.columns(4)
    latest = company.years[0]
    revenue = latest.values.get("revenue")
    growth = _revenue_growth(company)
    cols[0].metric("Выручка, $ млрд", _money(revenue),
                   _percent(growth) + " г/г" if growth is not None else None, border=True)
    cols[1].metric("FCF, $ млрд", _money(latest.fcf), help="Свободный денежный поток", border=True)
    cols[2].metric("Маржа FCF", _percent(_ratio(latest.fcf, revenue)), border=True)
    cols[3].metric("Опер. маржа", _percent(_ratio(latest.values.get("operating_income"), revenue)), border=True)

    st.subheader("Отчётность в динамике")
    st.caption("Млрд USD. FCF = операционный денежный поток − денежный CapEx. Пропуски означают, что показатель не найден в выбранном 10‑K.")
    history = []
    for year in company.years:
        history.append({
            "Финансовый год до": year.end.isoformat(),
            **{label: year.values[key] / BILLION if key in year.values else None
               for key, label in COLUMNS.items()},
            "FCF": year.fcf / BILLION if year.fcf is not None else None,
            "Подано в SEC": year.filed.isoformat(),
            "Первоисточник": company.filing_url(year),
        })
    history_frame = pd.DataFrame(history)
    st.dataframe(
        history_frame, hide_index=True, width="stretch",
        column_config={"Первоисточник": st.column_config.LinkColumn(display_text="Открыть 10‑K")},
    )

    st.subheader("Сравнение компаний")
    comparisons = []
    for report in [company, *peers]:
        year = report.years[0]
        company_revenue = year.values.get("revenue")
        comparisons.append({
            "Компания": report.ticker,
            "Финансовый год до": year.end.isoformat(),
            "Рост выручки": _percent(_revenue_growth(report)),
            "Опер. маржа": _percent(_ratio(year.values.get("operating_income"), company_revenue)),
            "Маржа FCF": _percent(_ratio(year.fcf, company_revenue)),
            "CapEx / операционный поток": _percent(_ratio(year.values.get("capex"), year.values.get("cfo"))),
            "10‑K": report.filing_url(year),
        })
    st.dataframe(
        comparisons, hide_index=True, width="stretch",
        column_config={"10‑K": st.column_config.LinkColumn(display_text="Открыть отчёт")},
    )
    st.caption("У компаний могут различаться бизнес-модели и даты закрытия года. Сравнение показывает экономику бизнеса в USD.")

    st.download_button("Скачать отчётность (CSV)", history_frame.to_csv(index=False).encode("utf-8-sig"),
                       file_name=f"{company.ticker}_SEC.csv", mime="text/csv")


def _cash_flow(report: CompanyReport, demo: bool, sources: dict) -> None:
    st.subheader("Почему изменился свободный денежный поток")
    if len(report.years) < 2:
        st.info("Нужны два сопоставимых финансовых года.")
        return
    latest, previous = report.years[:2]
    bridge = decompose_fcf(previous, latest)
    if bridge is None:
        st.info("Для разложения нужны выручка, операционная прибыль, денежный поток и CapEx за два сопоставимых года.")
        return
    st.caption(f"Год к году · {previous.end:%d.%m.%Y} → {latest.end:%d.%m.%Y} · "
               f"[10‑K с годовой отчётностью]({report.filing_url(latest)})")
    labels = ["Предыдущий FCF", *(driver.label for driver in bridge.drivers), "Отчётный FCF"]
    values = [bridge.previous_fcf, *(driver.amount for driver in bridge.drivers), bridge.current_fcf]
    figure = go.Figure(go.Waterfall(
        orientation="v", x=labels, y=[value / BILLION for value in values],
        measure=["absolute", "relative", "relative", "relative", "relative", "total"],
        text=[_money(value) for value in values], textposition="outside",
        increasing={"marker": {"color": "#2BA483"}},
        decreasing={"marker": {"color": "#DD676B"}},
        totals={"marker": {"color": "#E8B44A"}},
    ))
    figure.update_layout(height=335, margin=dict(l=12, r=20, t=24, b=35), yaxis_title="млрд USD")
    st.plotly_chart(figure, width="stretch")
    downward = bridge.change < 0
    dominant = (min if downward else max)(bridge.drivers, key=lambda driver: driver.amount)
    if abs(bridge.change) >= 1:
        st.markdown(f"FCF изменился на **{_money(bridge.change)} млрд USD**. "
                    f"Самый большой {'отрицательный' if downward else 'положительный'} вклад — "
                    f"**{dominant.label}**.")
    st.dataframe(
        [{"Фактор": driver.label, "Вклад, млрд USD": round(driver.amount / BILLION, 3),
          "Как читать": driver.explanation} for driver in bridge.drivers],
        hide_index=True, width="stretch",
    )
    st.caption("Вклады рассчитаны симметрично по средним выручке и марже двух периодов. "
               "Они в точности складываются в изменение FCF до округления. Причины проверяются по раскрытиям компании.")

    note = sources.get("note", {})
    if note.get("accession") == latest.accession:
        st.markdown(f"**Что объясняет руководство.** {note['description']} [Раздел отчёта 10‑K]({note['url']})")
    elif not demo:
        evidence_key = f"fin_fcf_note_{report.ticker}_{latest.accession}"
        if st.button("Найти пояснение в отчёте SEC", key=f"{evidence_key}_button"):
            with st.spinner("Ищем пояснение в разделе MD&A…"):
                priority = sorted(bridge.drivers, key=lambda driver: driver.amount, reverse=not downward)
                try:
                    result = fetch_management_excerpt(report.ticker, latest.accession,
                                                      tuple(driver.key for driver in priority))
                except Exception:
                    result = None
                st.session_state[evidence_key] = result
        excerpt = st.session_state.get(evidence_key)
        if excerpt:
            topic, fragment = excerpt
            topic_label = next(driver.label for driver in bridge.drivers if driver.key == topic)
            st.markdown(f"**Тема фрагмента — {topic_label}.**")
            st.caption("Автоматически найденный фрагмент на английском. Прочитайте абзац целиком в 10‑K.")
            st.write(fragment)
        elif evidence_key in st.session_state:
            st.info("Подходящий фрагмент не найден. Откройте Item 7 (MD&A) в отчёте выше.")

    base = cash_flow_inputs(latest)
    st.subheader("Стресс‑тест денежного потока")
    fields = st.columns(3)
    sales = fields[0].slider("Изменение выручки", -40, 40, -10, format="%d%%") / 100
    margin = fields[1].slider("Изменение опер. маржи", -20, 20, -3, format="%d п.п.") / 100
    capex_floor = max(-20, ceil(-base.capex_intensity * 100))
    capex = fields[2].slider("Изменение CapEx / выручки", capex_floor, 20, 0,
                             format="%d п.п.", key=f"fin_stress_capex_{report.ticker}") / 100
    stress = stress_cash_flow(base, sales, margin, capex)
    result = st.columns(3)
    result[0].metric("Выручка, $ млрд", _money(stress.revenue), border=True)
    result[1].metric("FCF, $ млрд", _money(stress.fcf), _money(stress.fcf - bridge.current_fcf) + " млрд к отчёту",
                     border=True)
    result[2].metric("Маржа при нулевом FCF", _percent(stress.break_even_margin), border=True)
    st.caption(f"Операционная маржа в сценарии — {_percent(stress.operating_margin)}. "
               f"Доля CapEx — {_percent(stress.capex_intensity)}. Связь между операционной прибылью и денежным "
               "потоком в процентах выручки удерживается на отчётном уровне.")


def _capitalization(report: CompanyReport, demo: bool) -> float:
    if not demo and st.radio("Источник капитализации", ["Yahoo Finance", "Ручной ввод"],
                             horizontal=True, key=f"fin_cap_source_{report.ticker}") == "Yahoo Finance":
        symbol = report.ticker.replace(".", "-")
        with st.spinner("Получаем капитализацию…"):
            profile = get_profile(symbol)
        amount = profile.get("market_cap")
        if profile.get("currency") != "USD" or amount is None or not isfinite(amount) or amount <= 0:
            st.info("Капитализация в USD временно недоступна. Выберите «Ручной ввод», чтобы рассчитать обратную DCF.")
            return 0
        as_of = profile.get("price_time")
        fetched = profile.get("fetched_at")
        new_york = ZoneInfo("America/New_York")
        timing = []
        if fetched:
            timing.append("получено " + datetime.fromtimestamp(fetched, new_york).strftime("%d.%m.%Y %H:%M ET"))
        if as_of:
            quote_date = datetime.fromtimestamp(as_of, new_york)
            timing.append("время котировки " + quote_date.strftime("%d.%m.%Y %H:%M ET"))
            if datetime.now(new_york) - quote_date > timedelta(days=7):
                st.warning(
                    f"Последняя котировка Yahoo Finance от {quote_date:%d.%m.%Y %H:%M} ET старше недели. "
                    "Для сравнения с оценкой выберите «Ручной ввод» и укажите актуальную капитализацию."
                )
                return 0
        suffix = " · " + " · ".join(timing) if timing else ""
        st.markdown(f"Капитализация **{_money(amount)} млрд USD** · "
                    f"[Yahoo Finance](https://finance.yahoo.com/quote/{quote(symbol)}/){suffix}")
        return amount
    default = max(0.0, (report.years[0].fcf or 0) * DEMO_FCF_MULTIPLE / BILLION) if demo else 0.0
    return BILLION * st.number_input(
        "Капитализация для сравнения, млрд USD", min_value=0.0, max_value=100_000.0, step=50.0,
        value=round(default, 1), key=f"fin_cap_{demo}_{report.ticker}",
        help="В демо начальная сумма равна 25 годовым свободным денежным потокам.",
    )


def _annual_risk(disclosure: dict) -> None:
    asset = annual_performance(disclosure["base_year"], disclosure["asset"])
    reference = annual_performance(disclosure["base_year"], disclosure["benchmark"])
    labels = [disclosure["asset_name"], disclosure["benchmark_name"]]
    st.caption(f"Годовые значения полной доходности с учётом дивидендов. "
               f"[DEF 14A от {disclosure['filed']}]({disclosure['url']})")
    st.dataframe(
        [{"Ряд": label, "Среднегодовая доходность": _percent(row.cagr),
          "Худший год": _percent(row.worst_year),
          "Просадка по годовым точкам": _percent(row.observed_drawdown)}
         for label, row in zip(labels, (asset, reference))],
        hide_index=True, width="stretch",
    )
    figure = go.Figure()
    for label, result, color in zip(labels, (asset, reference), ("#E8B44A", "#7DA7E8")):
        figure.add_scatter(x=result.indexed.index.tolist(), y=result.indexed.tolist(), mode="lines+markers",
                           name=label, line={"color": color, "width": 2})
    figure.update_layout(
        xaxis={"title": "Финансовый год в раскрытии", "dtick": 1},
        yaxis_title="100 в начале периода", height=330,
        legend={"orientation": "h", "y": -0.25}, margin={"l": 12, "r": 15, "t": 20, "b": 35},
    )
    st.plotly_chart(figure, width="stretch")
    st.caption("Точки соответствуют закрытию финансового года. Внутригодовые просадки могли быть глубже. "
               "Для дневной волатильности и беты выберите Yahoo Finance или загрузите CSV.")


def _risk(report: CompanyReport, demo: bool, sources: dict) -> None:
    from research.forecast import NEW_YORK, last_completed_session
    from research.market_history import ALPACA, ALPACA_DOCS, YAHOO, MarketDataError, alpaca_feed
    from research.risk import MIN_CLOSES
    from ui.forecast_views import request_market_history, show_market_history

    ticker = report.ticker
    st.subheader("Риск относительно бенчмарка")
    disclosure = sources.get("returns")
    feed = alpaca_feed()
    options = [YAHOO, *([ALPACA] if feed else []), "Загрузить CSV"]
    if disclosure:
        options.insert(0 if demo else 1, "Годовые данные SEC")
    source = st.radio("Источник данных", options,
                      horizontal=True, key=f"fin_risk_source_{demo}")
    if source == "Годовые данные SEC":
        _annual_risk(disclosure)
        return
    months = st.select_slider("Период", options=[3, 6, 12], value=12, format_func=lambda n: f"{n} мес.")
    asset_label, benchmark_label = ticker, "SPY"
    if source == "Загрузить CSV":
        st.caption("Обязательные столбцы — date (YYYY‑MM‑DD), asset, benchmark. Используйте дневные скорректированные закрытия в одной валюте.")
        upload = st.file_uploader("Ряды акции и бенчмарка", type="csv", key=f"fin_csv_{demo}_{ticker}")
        if upload is None:
            return
        try:
            prices = read_prices_csv(upload.getvalue())
        except ValueError as exc:
            st.error(f"Ошибка CSV. {exc}")
            return
        asset_label, benchmark_label = "Акция из CSV", "Бенчмарк из CSV"
    else:
        market_key = f"fin_market_request_{ticker}"
        if feed:
            st.caption(f"При сбое основного источника используется доступный резерв. "
                       f"Лента Alpaca — {feed.upper()}. [Описание Alpaca]({ALPACA_DOCS}).")
        compare = bool(feed and st.checkbox("Сверить доходности Yahoo Finance и Alpaca",
                                            key=f"fin_risk_compare_{demo}_{ticker}"))
        cutoff = last_completed_session(datetime.now(NEW_YORK))

        def yahoo_pair():
            symbol = ticker.replace(".", "-")
            if get_profile(symbol).get("currency") != "USD":
                raise MarketDataError("Не удалось подтвердить, что котировки акции в USD.")
            asset, benchmark = get_price_stats(symbol), get_price_stats("SPY")
            if not asset or not benchmark:
                raise MarketDataError("Отсутствуют котировки акции или SPY.")
            return price_series(asset), price_series(benchmark)

        if st.button("Загрузить котировки и SPY", key=f"fin_quote_btn_{ticker}"):
            with st.spinner("Загружаем дневные закрытия акции и SPY…"):
                result = request_market_history(
                    (ticker, "SPY"), source, yahoo_pair, cutoff, 1, MIN_CLOSES,
                    compare=compare, lookback_months=months,
                )
                st.session_state[market_key] = source, result, compare
        stored = st.session_state.get(market_key)
        if stored is None or stored[0] != source:
            return
        _, result, compared = stored
        show_market_history(result, (ticker, "SPY"), cutoff, compared, months)
        if result.history is None:
            st.warning("Котировки временно недоступны. Можно загрузить свои ряды через CSV.")
            return
        st.caption("Закрытия скорректированы на сплиты и дивиденды. SPY используется как ориентир рынка США.")
        prices = result.history.prices

    try:
        result = compare_history(*prices, months=months)
    except ValueError as exc:
        st.info(str(exc))
        if feed and source != "Загрузить CSV":
            st.info("Загрузите котировки и SPY для выбранного периода, чтобы повторно проверить резервный источник.")
        return
    start, end = result.indexed.index[[0, -1]]
    st.caption(f"Общие даты {start:%d.%m.%Y} – {end:%d.%m.%Y} · {len(result.indexed)} закрытий")
    stats = pd.DataFrame({
        "Ряд": [asset_label, benchmark_label],
        "Доходность": [_percent(result.total_return), _percent(result.benchmark_return)],
        "Макс. просадка": [_percent(result.max_drawdown), _percent(result.benchmark_drawdown)],
        "Годовая волатильность": [_percent(result.volatility), _percent(result.benchmark_volatility)],
        "Бета к бенчмарку": [f"{result.beta:.2f}" if result.beta is not None else "—", "—"],
    })
    st.dataframe(stats, hide_index=True, width="stretch")
    labels = [asset_label, benchmark_label]
    indexed = result.indexed.set_axis(labels, axis=1)
    st.line_chart(indexed, y_label="100 в начале периода", color=["#E8B44A", "#7DA7E8"])
    with st.expander("Динамика просадки"):
        st.line_chart(result.drawdown.set_axis(labels, axis=1) * 100, y_label="Просадка, %", color=["#E8B44A", "#7DA7E8"])
        st.caption("Просадка считается от предыдущего максимума. Волатильность переводится в годовую через 252 торговых дня. "
                   "Бета измеряет чувствительность к бенчмарку.")


def render_research() -> None:
    st.markdown("<style>.block-container {padding-top: 3.5rem}</style>", unsafe_allow_html=True)
    st.title("FinSight AI")
    st.caption("Инвестиционный разбор · отчётность, оценка, мнения аналитиков и прогноз доходности")
    mode = st.radio("Режим данных", ["Учебное демо", "Отчётность SEC"], horizontal=True)
    demo = mode == "Учебное демо"
    if demo:
        reports = load_demo()
        columns = st.columns([1.2, 1, 1.4])
        group = columns[0].selectbox("Группа", list(DEMO_GROUPS), key="fin_demo_group")
        ticker = columns[1].selectbox("Компания", DEMO_GROUPS[group], key=f"fin_demo_company_{group}")
        comparison = columns[2].multiselect(
            "Сравнить с", [name for name in DEMO_TICKERS if name != ticker],
            default=[name for name in DEMO_GROUPS[group] if name != ticker],
            max_selections=2, key=f"fin_demo_peers_{ticker}",
        )
        report, peers = reports[ticker], [reports[name] for name in comparison]
        st.info(f"Исторический срез SEC на {report.as_of:%d.%m.%Y}. "
                "Капитализация для DCF в демо задаётся как допущение.")
    else:
        if not os.getenv("EDGAR_IDENTITY"):
            st.info("Для доступа SEC задайте EDGAR_IDENTITY в .env на сервере и перезапустите приложение. "
                    "Учебное демо доступно без подключения.")
            return
        with st.form("fin_sec_lookup"):
            columns = st.columns([1, 2])
            ticker = columns[0].text_input("Тикер США", placeholder="MSFT")
            raw_peers = columns[1].text_input("До двух тикеров для сравнения через запятую", placeholder="GOOGL, META")
            submitted = st.form_submit_button("Загрузить отчётность", type="primary")
        if submitted:
            ticker = ticker.strip().upper()
            names = list(dict.fromkeys([ticker, *(p.strip().upper() for p in raw_peers.split(",") if p.strip())]))
            if len(names) > 3 or not all(TICKER_PATTERN.fullmatch(name) for name in names):
                st.error("Укажите один тикер и до двух корректных тикеров для сравнения.")
                return
            results, failures = [], []
            with st.spinner("Ищем годовые данные в SEC EDGAR…"):
                as_of = datetime.now(ZoneInfo("America/New_York")).date()
                for name in names:
                    try:
                        results.append(load_live(name, as_of))
                    except Exception:
                        failures.append(name)
            st.session_state["fin_sec_results"] = results, failures, ticker
            st.session_state.pop(f"fin_market_request_{ticker}", None)
        if "fin_sec_results" not in st.session_state:
            return
        results, failures, ticker = st.session_state["fin_sec_results"]
        if failures:
            st.warning("Годовые данные 10‑K недоступны для " + ", ".join(failures) + ".")
        if not results or results[0].ticker != ticker:
            return
        report, *peers = results

    year = report.years[0]
    st.header(f"{report.name} · {report.ticker}")
    st.markdown(f"Финансовый год до **{year.end:%d.%m.%Y}** · подано **{year.filed:%d.%m.%Y}** · "
                f"[Открыть 10‑K в SEC]({report.filing_url(year)})")
    sources = load_source_notes().get(report.ticker, {})
    if sources.get("cik") != report.cik:
        sources = {}
    financials, cash_flow, balance, scenario, segments, analysts, forecast, risk = st.tabs(
        ["Отчётность", "Драйверы FCF", "Баланс", "Сценарии оценки", "Сегменты и окупаемость",
         "Мнения аналитиков", "Прогноз доходности", "Риск и доходность"]
    )
    with financials:
        _fundamentals(report, peers)
    with cash_flow:
        _cash_flow(report, demo, sources)
    with balance:
        render_balance(report)
    with scenario:
        st.subheader("Какой рост оправдывает цену?")
        render_valuation(report, demo, _capitalization(report, demo))
    with segments:
        render_segments(report, demo)
    with analysts:
        render_experts(report)
    with forecast:
        render_forecast(report)
    with risk:
        _risk(report, demo, sources)
