"""Run a durable analysis worker separately from the web server."""
from __future__ import annotations

import logging
import argparse

from application.market_service import MarketService
from infrastructure.coingecko_client import CoinGeckoClient
from infrastructure.crew.crew_runner import CrewAIAnalysisRunner
from infrastructure.job_store import SqliteJobStore
from infrastructure.report_repository import FileReportRepository
from infrastructure.settings import load_settings
from infrastructure.worker import AnalysisWorker


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--once", action="store_true", help="Claim at most one queued job and exit")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO)
    settings = load_settings()
    missing = settings.missing_analysis_keys() + settings.missing_analysis_runtime()
    if missing:
        raise SystemExit("Worker prerequisites unavailable: " + ", ".join(missing))
    store = SqliteJobStore(settings.job_db)
    reports = FileReportRepository(settings.report_file)
    runner = CrewAIAnalysisRunner(settings, MarketService(CoinGeckoClient(settings.coingecko_api_key)), reports)
    try:
        worker = AnalysisWorker(store, runner, reports)
        if args.once:
            worker.run_once()
        else:
            worker.run_forever()
    finally:
        store.close()


if __name__ == "__main__":
    main()
