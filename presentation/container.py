"""Dependency injection container wiring domain, application, and infrastructure."""
from __future__ import annotations

import sys
from dataclasses import dataclass
from pathlib import Path

CRYPTO_DIR = Path(__file__).resolve().parent.parent
if str(CRYPTO_DIR) not in sys.path:
    sys.path.insert(0, str(CRYPTO_DIR))

from application.queue_service import QueueAnalysisService  # noqa: E402
from application.market_service import MarketService  # noqa: E402
from infrastructure.coingecko_client import CoinGeckoClient  # noqa: E402
from infrastructure.crew.crew_runner import CrewAIAnalysisRunner  # noqa: E402
from infrastructure.report_repository import FileReportRepository  # noqa: E402
from infrastructure.job_store import SqliteJobStore  # noqa: E402
from infrastructure.settings import Settings, load_settings  # noqa: E402


@dataclass(frozen=True)
class AppContainer:
    settings: Settings
    market_service: MarketService
    analysis_service: QueueAnalysisService
    crew_runner: CrewAIAnalysisRunner


def build_container(settings: Settings | None = None) -> AppContainer:
    cfg = settings or load_settings()
    cg_client = CoinGeckoClient(api_key=cfg.coingecko_api_key)
    report_repo = FileReportRepository(cfg.report_file)
    market_service = MarketService(market_port=cg_client)
    crew_runner = CrewAIAnalysisRunner(
        settings=cfg,
        market_service=market_service,
        report_repo=report_repo,
    )
    analysis_service = QueueAnalysisService(
        store=SqliteJobStore(cfg.job_db),
        reports=report_repo,
        readiness_check=lambda: cfg.missing_analysis_keys() + cfg.missing_analysis_runtime(),
    )
    return AppContainer(
        settings=cfg,
        market_service=market_service,
        analysis_service=analysis_service,
        crew_runner=crew_runner,
    )
