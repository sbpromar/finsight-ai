"""Show the paired FCFF backtest and the original filings for each observation."""
from statistics import mean

import streamlit as st

from research.dcf_backtest import CFO_TAG, FIXED_ROIC, BacktestRow, BacktestScore, BacktestSnapshot, load_backtest, score_backtest
from ui.capital_views import money, percent

ALL_COMPANIES = "Все компании"


def _company_metrics(snapshot: BacktestSnapshot, score: BacktestScore) -> None:
    scores = {
        ticker: score_backtest(company.rows) for ticker, company in snapshot.companies.items()
    }
    available = [company for company in scores.values() if company is not None]
    st.markdown(
        f"**{score.observations} пар по {len(available)} из {len(scores)} компаний** · "
        f"срез SEC от {snapshot.as_of:%d.%m.%Y}."
    )
    st.dataframe([
        {"Метрика": "Средняя абсолютная ошибка, $ млрд", "ROIC 12%": money(score.fixed_mae),
         "Медиана SEC": money(score.historical_mae)},
        {"Метрика": "WAPE по всем парам", "ROIC 12%": percent(score.fixed_wape),
         "Медиана SEC": percent(score.historical_wape)},
        {"Метрика": "Пар с меньшей ошибкой", "ROIC 12%": str(score.fixed_wins),
         "Медиана SEC": str(score.historical_wins)},
    ], hide_index=True, width="stretch")
    comparable = [company for company in available if company.fixed_wape is not None]
    if comparable:
        st.caption(
            f"Средняя WAPE с равным весом компаний · "
            f"ROIC 12% — {percent(mean(company.fixed_wape for company in comparable))} · "
            f"медиана SEC — {percent(mean(company.historical_wape for company in comparable))}. "
            f"Пар с одинаковой ошибкой — {score.ties}."
        )
    st.dataframe([
        {"Компания": ticker, "Сопоставимых пар": company.observations if company else 0,
         "MAE при ROIC 12%, $ млрд": money(company.fixed_mae if company else None),
         "MAE при медиане SEC, $ млрд": money(company.historical_mae if company else None),
         "WAPE при ROIC 12%": percent(company.fixed_wape if company else None),
         "WAPE при медиане SEC": percent(company.historical_wape if company else None)}
        for ticker, company in scores.items()
    ], hide_index=True, width="stretch")


def _observations(rows: tuple[BacktestRow, ...], key: str) -> None:
    st.dataframe([{
        "Компания": row.ticker,
        "Конец базового года": row.origin.end.isoformat(),
        "Дата оценки": row.origin.filed.isoformat(),
        "Конец шестого года": row.actual.end.isoformat(),
        "Дата публикации факта": row.actual.filed.isoformat(),
        "Исторический ROIC": percent(row.historical_roic),
        "FCFF при ROIC 12%, $ млрд": money(row.terminal_flow(FIXED_ROIC)),
        "FCFF при медиане SEC, $ млрд": money(row.terminal_flow(row.historical_roic)),
        "FCFF по отчёту, $ млрд": money(row.fcff(row.actual)),
        "Базовый 10-K": row.filing_url(row.origin.accession),
        "Итоговый 10-K": row.filing_url(row.actual.accession),
    } for row in rows], hide_index=True, width="stretch", column_config={
        "Базовый 10-K": st.column_config.LinkColumn(display_text="Открыть"),
        "Итоговый 10-K": st.column_config.LinkColumn(display_text="Открыть"),
    })
    options = {f"{row.ticker} · {row.origin.filed:%d.%m.%Y}": row for row in rows}
    option = st.selectbox("Источники исторического ROIC", options, key=key)
    row = options[option]
    st.caption(f"Строки SEC для расчётного FCFF · {row.capex_tag} · {row.interest_tag}.")
    st.dataframe([{
        "Форма": label,
        "Операционный денежный поток, $ млрд": money(filing.values[CFO_TAG]),
        "Денежный CapEx, $ млрд": money(filing.values[row.capex_tag]),
        "Процентный расход, $ млрд": money(filing.values[row.interest_tag]),
        "Расчётный FCFF, $ млрд": money(row.fcff(filing)),
    } for label, filing in (("Исходная 10-K", row.origin), ("10-K за шестой год", row.actual))],
                 hide_index=True, width="stretch")
    st.dataframe([{
        "Начало окна ROIC": window.start_year_end.isoformat(),
        "Конец окна ROIC": window.end_year_end.isoformat(),
        "Подано в начале": window.start_filed.isoformat(),
        "Подано в конце": window.end_filed.isoformat(),
        "ROIC": percent(window.rate),
        "10-K начала": row.filing_url(window.start_accession),
        "10-K конца": row.filing_url(window.end_accession),
    } for window in row.roic_windows], hide_index=True, width="stretch", column_config={
        "10-K начала": st.column_config.LinkColumn(display_text="Открыть"),
        "10-K конца": st.column_config.LinkColumn(display_text="Открыть"),
    })


def render_dcf_backtest(ticker: str) -> None:
    with st.expander("Историческая проверка DCF по 10-K"):
        try:
            snapshot = load_backtest()
        except (OSError, ValueError, KeyError, TypeError):
            st.info("Срез для исторической проверки недоступен.")
            return
        score = score_backtest(snapshot.rows)
        if score is None:
            st.info("В срезе нет сопоставимых пар для исторической проверки.")
            return
        st.caption(
            "Сравниваем прогноз FCFF шестого финансового года с расчётным FCFF из его первого 10-K. "
            "Оба прогноза сделаны на конец дня подачи базового 10-K. Рост первых пяти лет — 5%, "
            "долгосрочный рост — 2,5%, WACC — 10%, сценарный налог — 25%."
        )
        _company_metrics(snapshot, score)
        st.caption(
            "WAPE — сумма абсолютных ошибок, делённая на сумму абсолютных фактических потоков. "
            "Крупные потоки сильнее влияют на общую WAPE. Горизонты по одной компании перекрываются."
        )
        options = [ALL_COMPANIES, *snapshot.companies]
        default = options.index(ticker) if ticker in snapshot.companies else 0
        company = st.selectbox("Компания для проверки", options, index=default, key=f"dcf_backtest_{ticker}")
        if ticker not in snapshot.companies:
            st.caption(f"{ticker} отсутствует в замороженной выборке из 12 компаний.")
        rows = snapshot.rows if company == ALL_COMPANIES else snapshot.companies[company].rows
        if rows:
            _observations(rows, f"dcf_backtest_observation_{ticker}_{company}")
        else:
            st.info(f"Для {company} нет сопоставимой пары с опубликованным результатом шестого года.")
        companies = snapshot.companies.values() if company == ALL_COMPANIES else (snapshot.companies[company],)
        pending = sum(item.subsequent_filings_missing for item in companies)
        st.caption(f"Форм в конце ряда без шести последующих 10-K в срезе — {pending}.")
        excluded = [
            {"Компания": item.ticker, "Причина": reason, "Периодов": count}
            for item in companies for reason, count in item.excluded.items()
        ]
        if excluded:
            st.markdown("**Почему часть периодов не вошла в сравнение**")
            st.dataframe(excluded, hide_index=True, width="stretch")
        st.caption(
            "Расчётный FCFF по отчёту — операционный денежный поток за вычетом денежных капзатрат "
            "с добавлением процентного расхода после налога. Начисленные проценты могут отличаться от уплаченных. "
            "Результат характеризует ошибку прогноза одного денежного потока."
        )
