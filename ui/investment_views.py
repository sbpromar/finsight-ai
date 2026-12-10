"""Investment case driven by the current valuation and separately sourced opinions."""
from datetime import date, datetime, time, timedelta, timezone
import os
from pathlib import Path
import sqlite3
from urllib.parse import quote
from zoneinfo import ZoneInfo

import streamlit as st

from research.analyst_history import (CSV_OPTIONAL, CSV_REQUIRED, FMP_LIMIT, HISTORY_LIMIT, analyst_history_path,
                                      archived_comparable_changes, events_after_filing, fetch_fmp_events, history_as_of,
                                      parse_history_csv, save_observations, yahoo_observation)
from research.capital import capital_structure
from research.drivers import cash_flow_inputs, decompose_fcf
from research.filings import CompanyReport
from research.investment import AnalystSnapshot, analyst_snapshot, assess_margin_of_safety
from ui.capital_views import money, percent

VALUATION_SOURCE = "https://pages.stern.nyu.edu/~adamodar/New_Home_Page/lectures/val.html"
EXPECTATIONS_SOURCE = "https://cup.columbia.edu/book/expectations-investing/9780231554848/"
GROWTH_SOURCE = "https://www.morganstanley.com/im/publication/insights/articles/article_themathofvalueandgrowth.pdf"
FMP_PRICE_TARGET_SOURCE = (
    "https://site.financialmodelingprep.com/education/financial-analysis/"
    "building-singlestock-estimate--price-target-heatmaps-without-heavy-code"
)
NEW_YORK = ZoneInfo("America/New_York")
METRIC_LABELS = {"price_target": "Ценовая цель", "eps": "Прибыль на акцию", "revenue": "Выручка"}
STATISTIC_LABELS = {"mean": "Среднее", "median": "Медиана"}
PERIOD_LABELS = {"quarter": "Квартал", "year": "Год"}

STATUS_LABELS = {
    "no_positive_value": "До положительной оценки капиталу нужен иной денежный сценарий",
    "no_price": "Порог рассчитан. Для сравнения нужна капитализация",
    "above_base_value": "Капитализация выше базовой оценки",
    "below_required_margin": "Скидка меньше заданного запаса прочности",
    "within_threshold": "Капитализация укладывается в заданный порог",
}
RESEARCH_QUESTIONS = {
    "sales": "Проверьте, какие сегменты обеспечили рост и как их доля влияет на маржу.",
    "margin": "Проверьте, какая часть изменения маржи связана с ценами, продуктовым составом и разовыми расходами.",
    "conversion": "Сверьте движение запасов, дебиторской задолженности, авансов и прочих статей оборотного капитала.",
    "capex": "Отделите поддерживающий CapEx от вложений в рост. Проверьте сроки ввода, загрузку и маржу новых мощностей.",
}
ACTION_LABELS = {
    "up": "Повышена",
    "down": "Понижена",
    "main": "Подтверждена",
    "init": "Начато покрытие",
    "reit": "Подтверждена",
}


def _next_filing_checks(report: CompanyReport) -> None:
    latest = report.years[0]
    if len(report.years) >= 2:
        previous = report.years[1]
        bridge = decompose_fcf(previous, latest)
        if bridge and bridge.change:
            driver = (min if bridge.change < 0 else max)(bridge.drivers, key=lambda row: row.amount)
            if driver.amount:
                st.markdown(f"**Отчётность.** FCF за год изменился на {money(bridge.change)} млрд USD. "
                            f"Вклад фактора «{driver.label}» составил {money(driver.amount)} млрд USD. "
                            f"{RESEARCH_QUESTIONS[driver.key]} [Открыть 10‑K]({report.filing_url(latest)})")
    structure = capital_structure(report.balance)
    if structure.uncommenced_leases and report.balance is not None:
        st.markdown(f"**Финансирование.** На {report.balance.end:%d.%m.%Y} компания раскрыла "
                    f"{money(structure.uncommenced_leases)} млрд USD обязательств по аренде, срок которой ещё не начался. "
                    "Сверьте график ввода мощностей с графиком платежей и поступлений от клиентов. "
                    f"[Открыть раскрытие SEC]({report.filing_url(report.balance)})")
    elif structure.net_debt and structure.net_debt > 0 and report.balance is not None:
        st.markdown(f"**Финансирование.** Чистый долг на {report.balance.end:%d.%m.%Y} составил "
                    f"{money(structure.net_debt)} млрд USD. Проверьте покрытие ближайших погашений и расходы "
                    f"на рефинансирование. [Открыть баланс SEC]({report.filing_url(report.balance)})")


def render_investment_case(report: CompanyReport, demo: bool, capitalization: float, *,
                           base_value: float, conservative_value: float | None,
                           parameter: float, implied: float | None, recovery: bool,
                           market_reference: bool = False) -> None:
    st.subheader("Инвестиционный тезис")
    required = st.slider("Запас прочности к базовой оценке", 0, 60, 25,
                         format="%d%%", key=f"fin_safety_margin_{demo}_{report.ticker}",
                         help="Допустимая капитализация равна базовой оценке за вычетом выбранной скидки.") / 100
    assessment = assess_margin_of_safety(base_value, conservative_value, capitalization, required)
    cols = st.columns(2)
    cols[0].metric("Порог капитализации, $ млрд", money(assessment.maximum_capitalization), border=True)
    cols[1].metric("Скидка к базовой оценке", percent(assessment.observed_margin), border=True)
    st.markdown(f"**{STATUS_LABELS[assessment.status]}.**")
    if demo:
        st.caption("Для сравнения используется условная капитализация из демо.")
    elif capitalization > 0 and not market_reference:
        st.caption("Для сравнения используется введённая вами капитализация.")
    if assessment.above_conservative:
        st.caption("Сдержанный сценарий оценивает капитал ниже суммы, взятой для сравнения.")
    if implied is not None:
        expectation = "поток пятого года" if recovery else "рост потока в первые пять лет"
        direction = ("выше" if implied > parameter else "ниже") if abs(implied - parameter) > (
            max(abs(parameter), 1.0) * 1e-6
        ) else "примерно на уровне"
        condition = "Условие в цене" if market_reference else "Условие при заданной капитализации"
        st.markdown(f"**{condition}.** В обратной DCF {expectation} {direction} базового допущения. "
                    "Проверьте в следующих отчётах, поддерживают ли его денежная маржа и вложения.")
    else:
        st.markdown("**Условие пересмотра.** Проверьте, поддерживают ли последние показатели бизнеса "
                    "заданный рост или восстановление денежного потока.")
    _next_filing_checks(report)


def _render_analyst_snapshot(snapshot: AnalystSnapshot) -> None:
    obtained = snapshot.fetched_at.astimezone(NEW_YORK)
    st.caption(f"Снимок получен {obtained:%d.%m.%Y %H:%M} ET. Периоды рейтингов сохранены в терминах поставщика.")
    if snapshot.periods:
        st.markdown("**Распределение рекомендаций**")
        st.dataframe([
            {"Период": "Текущий" if row.period == "0m" else f"{row.period[1:-1]} мес. назад",
             "Активно покупать": row.counts[0], "Покупать": row.counts[1], "Держать": row.counts[2],
             "Продавать": row.counts[3], "Активно продавать": row.counts[4]}
            for row in snapshot.periods
        ], hide_index=True, width="stretch")
    else:
        st.info("Распределение рекомендаций недоступно.")

    if snapshot.targets:
        targets = snapshot.targets
        st.markdown(f"**Ценовые цели Yahoo Finance, {targets.currency}**")
        cols = st.columns(3)
        for col, label, value in zip(cols, ("Нижняя цель", "Медианная цель", "Верхняя цель"),
                                     (targets.low, targets.median, targets.high)):
            col.metric(label, f"{value:,.2f}" if value is not None else "—", border=True)
        if targets.current is not None:
            st.caption(f"Справочная цена из того же снимка — {targets.current:,.2f} {targets.currency}. "
                       "Дата публикации целей в этом агрегате не указана.")
        else:
            st.caption("Дата публикации целей в этом агрегате не указана.")
    else:
        st.info("Ценовые цели недоступны или валюта котировки не подтверждена.")

    if snapshot.changes:
        st.markdown("**Последние действия аналитических фирм**")
        st.dataframe([
            {"Дата": item.date.isoformat(), "Фирма": item.firm, "Прежний рейтинг": item.previous or "—",
             "Новый рейтинг": item.current or "—", "Действие": ACTION_LABELS.get(item.action, item.action or "—")}
            for item in snapshot.changes[:10]
        ], hide_index=True, width="stretch")
        st.caption("Оценки приведены в терминологии фирм. Даты относятся к отдельным обновлениям рейтингов.")
    else:
        st.info("Датированные обновления рейтингов недоступны.")


def _render_filing_revisions(report: CompanyReport, snapshot: AnalystSnapshot | None, through: date) -> date | None:
    st.subheader("Что изменилось после отчёта")
    filings = {period.accession: period
               for period in (report.balance, report.trailing, *report.years)
               if period is not None and period.filed <= through}
    ordered = sorted(filings.values(), key=lambda period: (period.filed, period.end), reverse=True)
    if not ordered:
        st.info("На выбранную дату в приложении нет более раннего отчёта SEC.")
        return None
    annual = {period.accession for period in report.years}
    event = st.selectbox("Отчёт SEC для сравнения", ordered,
                         format_func=lambda period: f"{'10-K' if period.accession in annual else '10-Q'} "
                         f"от {period.filed:%d.%m.%Y} · период по {period.end:%d.%m.%Y}",
                         key=f"fin_filing_revisions_{report.ticker}")
    st.caption("Показываем события со следующего дня после подачи. По событиям в день подачи одной даты "
               "недостаточно, чтобы определить порядок.")
    st.markdown(f"[Открыть выбранный отчёт SEC]({report.filing_url(event)})")
    ratings = events_after_filing(snapshot.changes, event.filed, through) if snapshot else ()
    if ratings:
        st.markdown("**Изменения рейтингов Yahoo Finance**")
        st.dataframe([
            {"Дата": item.date.isoformat(), "Фирма": item.firm, "Прежний рейтинг": item.previous or "—",
             "Новый рейтинг": item.current or "—", "Действие": ACTION_LABELS.get(item.action, item.action or "—")}
            for item in ratings[:25]
        ], hide_index=True, width="stretch")
        if len(ratings) > 25:
            st.caption("Показано 25 последних изменений.")
    elif snapshot is None:
        st.caption("Загрузите мнения аналитиков выше, чтобы увидеть доступные изменения рейтингов.")
    else:
        st.info("В загруженных данных Yahoo Finance нет действий после выбранного отчёта.")

    fmp_key = os.getenv("FMP_API_KEY", "").strip()
    request_key = f"fin_fmp_publications_{report.ticker}"
    if not fmp_key:
        st.caption("Для датированных публикаций FMP задайте FMP_API_KEY в локальном .env.")
        return event.filed
    if st.button("Загрузить публикации о ценовых целях", key=request_key):
        with st.spinner("Загружаем публикации Financial Modeling Prep…"):
            try:
                st.session_state[f"{request_key}_items"] = fetch_fmp_events(report.ticker, fmp_key)
            except ValueError as exc:
                st.warning(str(exc))
    fetched = st.session_state.get(f"{request_key}_items")
    if fetched is None:
        return event.filed
    publications = events_after_filing(fetched, event.filed, through)
    if publications:
        st.markdown("**Публикации о ценовых целях · Financial Modeling Prep**")
        st.dataframe([
            {"Опубликовано": item.date.isoformat(), "Фирма": item.firm, "Цель по сообщению": item.target,
             "Заголовок": item.headline or "—", "Публикация": item.url}
            for item in publications
        ], hide_index=True, width="stretch",
            column_config={"Публикация": st.column_config.LinkColumn(display_text="Открыть")})
    else:
        st.info("В полученной выдаче FMP публикаций после выбранного отчёта нет.")
    st.markdown(f"Текущая выдача FMP, до {FMP_LIMIT} последних публикаций. Фильтр использует дату публикации. "
                f"Время с часовым поясом приведено к Нью-Йорку. Валюту и формулировку можно сверить в оригинале. "
                f"[О датах и данных FMP]({FMP_PRICE_TARGET_SOURCE})")
    return event.filed


def _render_consensus_archive(report: CompanyReport, path: Path, cutoff: datetime, filed: date | None) -> None:
    with st.expander("Архив консенсуса и исторический импорт", expanded=True):
        st.caption("Локальная история начинается с сохранённых получений и загруженных наблюдений. "
                   "Снимки Yahoo отражают время получения. Дата публикации агрегированных целей у Yahoo недоступна.")
        upload = st.file_uploader("Импорт истории консенсуса CSV", type="csv",
                                  key=f"fin_consensus_csv_{report.ticker}")
        if st.button("Сохранить историю из CSV", key=f"fin_consensus_import_{report.ticker}", disabled=upload is None):
            try:
                imported = save_observations(path, parse_history_csv(upload.getvalue(), report.ticker))
                st.success(f"Новых наблюдений сохранено: {imported}.")
            except ValueError as exc:
                st.error(str(exc))
            except (OSError, sqlite3.Error):
                st.error("Локальный архив временно недоступен. История из файла не сохранена.")
        st.caption("UTF-8, запятая, до 500 КБ. Импортируйте историю с указанным поставщиком и известным временем, "
                   "когда наблюдение было доступно. История нескольких компаний загружается по одной компании.")
        st.code(",".join(CSV_REQUIRED), language="text")
        st.caption(f"Дополнительно можно указать {', '.join(CSV_OPTIONAL)}. "
                   "Для observed_at и published_at используйте ISO 8601 с секундами и часовым поясом. "
                   "metric принимает price_target, eps или revenue. statistic принимает mean или median. "
                   "Для eps и revenue нужны fiscal_period в формате YYYY-MM-DD и period_type со значением quarter или year. "
                   "Значения указывайте в единицах валюты.")
        try:
            observations = history_as_of(path, report.ticker, cutoff)
        except (OSError, sqlite3.Error):
            st.warning("Локальный архив временно недоступен.")
            return
        if not observations:
            st.info("На выбранную дату в локальном архиве нет наблюдений.")
            return
        across_filing = filed is not None and st.checkbox("Сравнить до и после выбранного отчёта",
                                                          key=f"fin_consensus_across_filing_{report.ticker}")
        try:
            changes = archived_comparable_changes(path, report.ticker, cutoff, filed if across_filing else None)
        except (OSError, sqlite3.Error):
            st.warning("Сравнение снимков временно недоступно.")
            changes = None
        if changes:
            comparison = "Изменение после выбранного отчёта" if across_filing else "Изменение к предыдущему снимку"
            st.markdown(f"**{comparison}**")
            st.dataframe([
                {"Источник": item.source, "Показатель": METRIC_LABELS[item.metric],
                 "Финансовый период": item.fiscal_period, "Вид периода": PERIOD_LABELS.get(item.period_type),
                 "Статистика": STATISTIC_LABELS[item.statistic],
                 "Валюта": item.currency, "Центральная оценка": item.central, "Изменение": change}
                for item, change in changes
            ], hide_index=True, width="stretch")
        elif changes is not None and across_filing:
            st.caption("Для сравнения нужны сопоставимые снимки до и после отчёта. День подачи пропускается.")
        elif changes is not None:
            st.caption("Для сравнения пока нужно ещё одно наблюдение того же источника, показателя, периода и валюты.")
        st.dataframe([
            {"Получено / доступно, UTC": item.observed_at.strftime("%Y-%m-%d %H:%M:%S"),
             "Источник": item.source, "Показатель": METRIC_LABELS[item.metric], "Валюта": item.currency,
             "Финансовый период": item.fiscal_period, "Вид периода": PERIOD_LABELS.get(item.period_type),
             "Статистика": STATISTIC_LABELS[item.statistic],
             "Нижняя оценка": item.low, "Центральная оценка": item.central, "Верхняя оценка": item.high,
             "Число оценок": item.analyst_count, "Рекомендации Yahoo": item.rating_count,
             "Опубликовано, UTC": item.published_at.strftime("%Y-%m-%d %H:%M:%S") if item.published_at else None}
            for item in observations
        ], hide_index=True, width="stretch")
        st.caption(f"Показано до {HISTORY_LIMIT} наблюдений. Число рекомендаций Yahoo относится к рейтингам, "
                   "а число оценок ценовой цели в снимке Yahoo не раскрыто.")


def render_experts(report: CompanyReport) -> None:
    st.subheader("Что думают аналитики")
    ticker = report.ticker.replace(".", "-")
    st.markdown(f"[Карточка {report.ticker} в Yahoo Finance](https://finance.yahoo.com/quote/{quote(ticker)}/analysis/)")
    key = f"fin_analysts_{report.ticker}"
    path = analyst_history_path()
    today = datetime.now(NEW_YORK).date()
    through = st.date_input("Показывать историю по дату", today, min_value=date(1900, 1, 1), max_value=today,
                            key=f"fin_analyst_as_of_{report.ticker}") or today
    if st.button("Загрузить мнения аналитиков", key=key):
        import yfinance as yf
        with st.spinner("Загружаем рейтинги и ценовые цели…"):
            snapshot = analyst_snapshot(yf.Ticker(ticker))
            st.session_state[f"{key}_snapshot"] = snapshot
            if observation := yahoo_observation(report.ticker, snapshot):
                try:
                    save_observations(path, (observation,))
                except (OSError, sqlite3.Error, ValueError):
                    st.warning("Рейтинги загружены. Записать снимок в локальный архив не удалось.")
    day_end = datetime.combine(through + timedelta(days=1), time.min, NEW_YORK) - timedelta(microseconds=1)
    cutoff = min(day_end, datetime.now(NEW_YORK)).astimezone(timezone.utc)
    snapshot = st.session_state.get(f"{key}_snapshot")
    if snapshot and snapshot.fetched_at > cutoff:
        st.caption("Текущий снимок Yahoo Finance получен после выбранной даты. Архив ниже содержит "
                   "наблюдения, доступные к выбранной дате.")
        snapshot = None
    if snapshot:
        _render_analyst_snapshot(snapshot)

    filed = _render_filing_revisions(report, snapshot, through)
    _render_consensus_archive(report, path, cutoff, filed)

    st.subheader("Как проверить инвестиционный тезис")
    st.markdown(f"**Асват Дамодаран · NYU Stern.** Сопоставьте ставку с получателем потока. "
                f"Для {report.ticker} сравните результаты FCFF и FCFE и проверьте, "
                f"какую часть каждой оценки формирует период после пятого года. [Методика оценки]({VALUATION_SOURCE})")
    st.markdown(f"**Майкл Мобуссин и Альфред Раппапорт.** Начните с рыночной цены и выясните, "
                f"какой результат она предполагает. Для {report.ticker} сравните обратную DCF с динамикой "
                f"выручки, маржи и CapEx сегментов. [Expectations Investing]({EXPECTATIONS_SOURCE})")
    st.markdown(f"**Майкл Мобуссин и Дэн Каллахан · Counterpoint Global.** Рост создаёт стоимость, "
                f"когда отдача на вложения превышает их стоимость. Сопоставьте доходность сценария нового проекта "
                f"со ставкой дисконтирования. [Исследование о росте и стоимости]({GROWTH_SOURCE})")
    latest = report.years[0]
    if operating := cash_flow_inputs(latest):
        st.markdown(f"**Проверка для {report.ticker}.** За финансовый год до {latest.end:%d.%m.%Y} "
                    f"операционная маржа составила **{percent(operating.operating_margin)}**, "
                    f"денежный CapEx достиг **{percent(operating.capex_intensity)}** выручки. "
                    "Для оценки вложений выделите расходы на рост и проверьте, достаточна ли отдача "
                    "на новый капитал при выбранной ставке. "
                    f"[Открыть отчёт в SEC]({report.filing_url(latest)})")
