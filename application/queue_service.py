"""Read and submit durable analysis jobs without executing them in the web process."""
from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Callable

from domain.exceptions import ConfigurationError
from domain.models import AnalysisJob, CoinQuery, SavedReport, StageStatus
from infrastructure.job_store import SqliteJobStore
from application.ports import ReportRepositoryPort

STAGES = (
    ("market", "Market Data"), ("news", "News & Sentiment"),
    ("prediction", "5d / 10d / 1m Forecast"), ("buy_sell", "Buy & Sell Timing"),
    ("report", "Final Report"),
)


class QueueAnalysisService:
    def __init__(self, store: SqliteJobStore, reports: ReportRepositoryPort,
                 readiness_check: Callable[[], list[str]]) -> None:
        self._store = store
        self._reports = reports
        self._readiness_check = readiness_check

    def get_latest_report(self) -> SavedReport:
        return self._reports.read_latest()

    def list_jobs(self) -> list[AnalysisJob]:
        return list(reversed(self._store.load()))

    def get_job(self, job_id: str) -> AnalysisJob:
        return self._store.get(job_id)

    def start_analysis(self, raw_coin: str | None) -> AnalysisJob:
        missing = self._readiness_check()
        if missing:
            raise ConfigurationError("Analysis prerequisites unavailable: " + ", ".join(missing))
        coin = CoinQuery.parse(raw_coin or "bitcoin").value
        job = AnalysisJob(
            job_id=uuid.uuid4().hex, coin=coin, status="queued",
            started_at=datetime.now(timezone.utc).isoformat(),
            stages=tuple(StageStatus(key=key, label=label, status="pending") for key, label in STAGES),
        )
        self._store.enqueue(job)
        return job

    def close(self) -> None:
        self._store.close()

    def worker_online(self) -> bool:
        return self._store.worker_online()
