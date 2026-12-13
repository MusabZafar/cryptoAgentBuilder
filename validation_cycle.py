"""One UTC-day validation cycle for an external scheduler; worker runs separately."""
from __future__ import annotations

import argparse
import json
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from application.queue_service import QueueAnalysisService
from domain.quality import first_production_forecasts, load_archived_forecasts, measure_quality
from infrastructure.coingecko_client import CoinGeckoClient
from infrastructure.job_store import SqliteJobStore
from infrastructure.outcomes import collect_due_outcomes
from infrastructure.report_repository import FileReportRepository
from infrastructure.settings import CRYPTO_DIR, load_settings


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--coin", default="bitcoin")
    parser.add_argument("--enqueue", action="store_true", help="Queue one paid provider-backed run if none was issued today")
    parser.add_argument("--runs", type=Path, default=CRYPTO_DIR / "data" / "runs")
    parser.add_argument("--outcomes", type=Path, default=CRYPTO_DIR / "data" / "outcomes.csv")
    parser.add_argument("--quality", type=Path, default=CRYPTO_DIR / "data" / "forecast-quality.json")
    args = parser.parse_args()
    settings = load_settings()
    today = datetime.now(timezone.utc).date()
    added = collect_due_outcomes(args.runs, args.outcomes, today,
                                 CoinGeckoClient(api_key=settings.coingecko_api_key))
    report = measure_quality(args.runs, args.outcomes, today)
    report["outcomes_added"] = added
    args.quality.parent.mkdir(parents=True, exist_ok=True)
    staged = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=args.quality.parent,
                                         prefix=".forecast-quality-", suffix=".tmp", delete=False) as handle:
            json.dump(report, handle, indent=2)
            handle.write("\n")
            staged = handle.name
        os.replace(staged, args.quality)
    finally:
        if staged and os.path.exists(staged):
            os.remove(staged)
    result = {"as_of_utc": today.isoformat(), "outcomes_added": added,
              "scored_production_forecasts": report["release_gate"]["scored_production_forecasts"]}
    if args.enqueue:
        issued = first_production_forecasts(load_archived_forecasts(args.runs), args.runs)
        if any(row.coin == args.coin and row.origin_date == today.isoformat() for row in issued):
            result["enqueue"] = "already_issued_today"
        else:
            store = SqliteJobStore(settings.job_db)
            service = QueueAnalysisService(store, FileReportRepository(settings.report_file),
                                           lambda: settings.missing_analysis_keys()
                                           + settings.missing_analysis_runtime())
            try:
                job = service.start_analysis(args.coin)
                result["queued_job_id"] = job.job_id
            finally:
                service.close()
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
