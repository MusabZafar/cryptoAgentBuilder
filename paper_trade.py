"""Offline paper order planning and fill receipt journal; never transmits orders."""
from __future__ import annotations

import argparse
import json
from datetime import datetime, timezone
from pathlib import Path

from domain.paper_trading import PaperPortfolio, PaperQuote, plan_paper_order
from domain.quality import first_production_forecasts, load_archived_forecasts
from domain.signal_simulation import select_nonoverlapping_five_day
from infrastructure.paper_ledger import ImportedPaperFill, PaperLedger
from infrastructure.settings import CRYPTO_DIR


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ledger", type=Path, default=CRYPTO_DIR / "data" / "paper.sqlite3")
    sub = parser.add_subparsers(dest="action", required=True)
    plan = sub.add_parser("plan")
    plan.add_argument("--job-id", required=True)
    plan.add_argument("--quote", type=Path, required=True, help="Current venue bid/ask JSON")
    plan.add_argument("--portfolio", type=Path, required=True, help="Current paper portfolio JSON")
    plan.add_argument("--runs", type=Path, default=CRYPTO_DIR / "data" / "runs")
    fill = sub.add_parser("import-fill")
    fill.add_argument("--receipt", type=Path, required=True, help="External paper fill receipt JSON")
    sub.add_parser("status")
    args = parser.parse_args()
    ledger = PaperLedger(args.ledger)
    try:
        if args.action == "plan":
            records = first_production_forecasts(load_archived_forecasts(args.runs), args.runs)
            eligible = {row.job_id: row for row in select_nonoverlapping_five_day(records)}
            forecast = eligible.get(args.job_id)
            if forecast is None:
                raise ValueError("Job is not the selected nonoverlapping production 5-day forecast")
            quote = PaperQuote.model_validate_json(args.quote.read_text(encoding="utf-8"))
            portfolio = PaperPortfolio.model_validate_json(args.portfolio.read_text(encoding="utf-8"))
            intent = plan_paper_order(forecast, quote, portfolio, datetime.now(timezone.utc))
            if intent:
                ledger.record_intent(intent)
            print(json.dumps({"order_intent": intent.model_dump(mode="json") if intent else None,
                              "transmitted": False}, indent=2))
        elif args.action == "import-fill":
            receipt = json.loads(args.receipt.read_text(encoding="utf-8"))
            fill_event = ImportedPaperFill.model_validate(receipt)
            digest = ledger.import_fill(fill_event, receipt)
            print(json.dumps({"receipt_sha256": digest, "exchange_verified": False}))
        else:
            print(json.dumps(ledger.report(), indent=2))
    finally:
        ledger.close()


if __name__ == "__main__":
    main()
