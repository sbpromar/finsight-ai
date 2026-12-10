"""Build the frozen DCF test dataset from local SEC Company Facts in ticker-named JSON files."""
import argparse
from dataclasses import asdict
from datetime import date
import json
from pathlib import Path

from research.dcf_backtest import BACKTEST_FILE, build_company_backtest, extract_backtest_facts, score_backtest
from research.filings import DEMO_TICKERS


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("company_facts", type=Path)
    parser.add_argument("--as-of", required=True, type=date.fromisoformat)
    parser.add_argument("--output", default=BACKTEST_FILE, type=Path)
    args = parser.parse_args()
    companies = {}
    for ticker in sorted(DEMO_TICKERS):
        source = json.loads((args.company_facts / f"{ticker}.json").read_text(encoding="utf-8"))
        company = build_company_backtest(ticker, int(source["cik"]), extract_backtest_facts(source), args.as_of)
        companies[ticker] = asdict(company)
        score = score_backtest(company.rows)
        print(ticker, len(company.rows), score, company.excluded)
    snapshot = {"as_of": args.as_of, "companies": companies}
    args.output.write_text(json.dumps(snapshot, ensure_ascii=False, indent=2, default=date.isoformat) + "\n",
                           encoding="utf-8")


if __name__ == "__main__":
    main()
