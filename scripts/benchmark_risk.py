"""Evaluate the app's return forecast over a local panel of adjusted closes."""
import argparse
import csv
from datetime import date
import json
from pathlib import Path

from exchange_calendars import get_calendar
import pandas as pd

from research.filings import TICKER_PATTERN
from research.forecast import HORIZONS, INTERVAL_LEVEL, REQUIRED_GAIN, evaluate_forecast


def iso_date(value: str) -> date:
    try:
        parsed = date.fromisoformat(value)
        if parsed.isoformat() == value:
            return parsed
    except ValueError:
        pass
    raise ValueError(f'Ожидается дата YYYY-MM-DD. Получено {value!r}.')


def load_prices(path: Path) -> pd.DataFrame:
    with path.open(encoding='utf-8-sig', newline='') as source:
        header = next(csv.reader(source), [])
        if (len(header) < 2 or header[0] != 'date' or len(header) != len(set(header))
                or not all(TICKER_PATTERN.fullmatch(ticker) for ticker in header[1:])):
            raise ValueError('Первая колонка должна называться date. Остальные колонки должны содержать уникальные тикеры.')
        source.seek(0)
        rows = pd.read_csv(source, dtype={'date': 'string'})
    if rows.empty or rows['date'].isna().any():
        raise ValueError('Нужны строки со скорректированными закрытиями и датами.')
    dates = pd.DatetimeIndex([iso_date(value) for value in rows.pop('date')], name='date')
    if dates.has_duplicates:
        raise ValueError('В CSV есть повторяющиеся даты.')
    rows.index = dates
    return rows.sort_index()


def assess_panel(rows: pd.DataFrame, cutoffs: list[date]) -> dict:
    observations = []
    exclusions = []
    for cutoff in sorted(set(cutoffs)):
        end = pd.Timestamp(cutoff)
        start = end - pd.DateOffset(years=5)
        padding = pd.Timedelta(days=14)
        calendar = get_calendar('XNYS', start=start - padding, end=end + padding)
        opening = calendar.date_to_session(start, direction='next').tz_localize(None)
        available = calendar.date_to_session(end, direction='previous').tz_localize(None)
        sample = rows.loc[opening:available]
        for ticker, series in sample.items():
            for horizon in HORIZONS:
                case = {'ticker': ticker, 'cutoff': cutoff.isoformat(), 'horizon': horizon}
                try:
                    closes = pd.to_numeric(series.dropna(), errors='raise')
                    if closes.empty or closes.index[-1] != available:
                        raise ValueError(f'В ряду нет закрытия за {available:%Y-%m-%d}.')
                    if closes.index[0] != opening:
                        raise ValueError(f'В ряду нет закрытия за {opening:%Y-%m-%d}, первую сессию пятилетнего окна.')
                    forecast = evaluate_forecast(closes, horizon)
                except ValueError as exc:
                    exclusions.append({**case, 'reason': str(exc)})
                    continue
                metrics = {row.model: row for row in forecast.metrics}
                displayed = metrics[forecast.display_model]
                baseline = metrics['baseline']
                observations.append({
                    **case, 'origins': forecast.observations, 'test_start': forecast.test_start.date().isoformat(),
                    'test_end': forecast.test_end.date().isoformat(), 'selected_model': forecast.selected_model,
                    'displayed_model': forecast.display_model, 'displayed_mae': displayed.test_mae,
                    'baseline_mae': baseline.test_mae, 'ridge_mae': metrics['ridge'].test_mae,
                    'boosting_mae': metrics['boosting'].test_mae,
                    'displayed_hits': round(displayed.coverage * forecast.observations),
                    'baseline_hits': round(baseline.coverage * forecast.observations),
                })
    return {
        'nominal_coverage': INTERVAL_LEVEL, 'required_gain': REQUIRED_GAIN,
        'observations': observations, 'excluded': exclusions,
        'by_cutoff': [summarize(group.to_dict('records')) for _, group in grouped(observations, ['cutoff', 'horizon'])],
        'by_horizon': [summarize(group.to_dict('records')) for _, group in grouped(observations, 'horizon')],
    }


def grouped(observations: list[dict], columns: str | list[str]):
    if observations:
        yield from pd.DataFrame(observations).groupby(columns)


def summarize(group: list[dict]) -> dict:
    origins = sum(row['origins'] for row in group)
    summary = {
        'horizon': group[0]['horizon'], 'cases': len(group), 'origins': origins,
        'tickers': sorted({row['ticker'] for row in group}),
        'test_start': min(row['test_start'] for row in group), 'test_end': max(row['test_end'] for row in group),
        'shown_ml': sum(row['displayed_model'] != 'baseline' for row in group),
        'cutoffs': sorted({row['cutoff'] for row in group}),
    }
    for model in ('baseline', 'displayed'):
        summary[f'{model}_coverage'] = sum(row[f'{model}_hits'] for row in group) / origins
        summary[f'{model}_mae'] = sum(row[f'{model}_mae'] * row['origins'] for row in group) / origins
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description='Проверить прогноз доходности на локальном CSV дневных закрытий.')
    parser.add_argument('csv', type=Path, help='CSV со столбцом date и остальными столбцами по тикерам')
    parser.add_argument('--cutoff', action='append', required=True, help='Дата среза YYYY-MM-DD. Можно указать несколько раз.')
    args = parser.parse_args()
    try:
        report = assess_panel(load_prices(args.csv), [iso_date(value) for value in args.cutoff])
    except (OSError, ValueError, csv.Error) as exc:
        parser.error(str(exc))
    print(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False))
    if not report['observations']:
        parser.exit(1)


if __name__ == '__main__':
    main()
