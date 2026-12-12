"""Application service managing background multi-agent crew runs and reports."""
from __future__ import annotations

import logging
import threading
import time
import uuid
import json
from collections import OrderedDict
from datetime import datetime, timezone
from typing import Callable
from typing import Protocol

from application.ports import CrewRunnerPort, ReportRepositoryPort
from domain.exceptions import (
    AnalysisAlreadyRunningError,
    ConfigurationError,
    JobNotFoundError,
)
from domain.models import AnalysisJob, CoinQuery, SavedReport, StageStatus

logger = logging.getLogger(__name__)

STAGE_DEFINITIONS: tuple[tuple[str, str], ...] = (
    ("market", "Market Data"),
    ("news", "News & Sentiment"),
    ("prediction", "5d / 10d / 1m Forecast"),
    ("buy_sell", "Buy & Sell Timing"),
    ("report", "Final Report"),
)


def _utc_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class JobStore(Protocol):
    def save(self, job: AnalysisJob) -> None: ...
    def load(self) -> list[AnalysisJob]: ...


class AnalysisService:
    def __init__(
        self,
        crew_runner: CrewRunnerPort,
        report_repo: ReportRepositoryPort,
        readiness_check: Callable[[], list[str]],
        max_jobs: int = 50,
        job_store: JobStore | None = None,
    ) -> None:
        self._runner = crew_runner
        self._reports = report_repo
        self._readiness_check = readiness_check
        self._max_jobs = max(1, max_jobs)
        self._store = job_store
        self._lock = threading.Lock()
        self._jobs: OrderedDict[str, dict] = OrderedDict()
        if self._store:
            for job in self._store.load():
                data = job.model_dump()
                data["stages"] = [StageStatus.model_validate(s) for s in data["stages"]]
                data["start_mono"] = time.monotonic() - job.elapsed_s
                if job.status == "running":
                    data["status"] = "failed"
                    data["error"] = "Interrupted by server restart; submit a new analysis."
                    data["finished_at"] = _utc_iso()
                    data["stages"] = [StageStatus(key=s.key, label=s.label, status="failed" if s.status == "running" else s.status) for s in data["stages"]]
                    self._store.save(self._to_model(data))
                self._jobs[job.job_id] = data
            self._evict_if_needed()

    def get_latest_report(self) -> SavedReport:
        return self._reports.read_latest()

    def close(self) -> None:
        if self._store and hasattr(self._store, "close"):
            self._store.close()

    def list_jobs(self) -> list[AnalysisJob]:
        with self._lock:
            return [self._to_model(j) for j in reversed(self._jobs.values())]

    def get_job(self, job_id: str) -> AnalysisJob:
        with self._lock:
            record = self._jobs.get(job_id)
            if not record:
                raise JobNotFoundError(f"Analysis job '{job_id}' not found.")
            return self._to_model(record)

    def start_analysis(self, raw_coin: str | None) -> AnalysisJob:
        missing = self._readiness_check()
        if missing:
            raise ConfigurationError(f"Analysis prerequisites unavailable: {', '.join(missing)}")

        coin = CoinQuery.parse(raw_coin or "bitcoin").value

        with self._lock:
            for existing in self._jobs.values():
                if existing["status"] == "running":
                    raise AnalysisAlreadyRunningError(
                        f"Analysis for '{existing['coin']}' is already running.",
                        active_job_id=existing["job_id"],
                    )

            job_id = uuid.uuid4().hex
            record = {
                "job_id": job_id,
                "coin": coin,
                "status": "running",
                "started_at": _utc_iso(),
                "finished_at": None,
                "elapsed_s": 0.0,
                "start_mono": time.monotonic(),
                "error": None,
                "stages": [
                    StageStatus(
                        key=key,
                        label=label,
                        status="running" if idx == 0 else "pending",
                    )
                    for idx, (key, label) in enumerate(STAGE_DEFINITIONS)
                ],
                "outputs": {},
            }
            self._jobs[job_id] = record
            self._persist(record)
            self._evict_if_needed()
            snapshot = self._to_model(record)

        worker = threading.Thread(
            target=self._execute_job,
            args=(job_id, coin),
            name=f"crew-job-{job_id}",
            daemon=True,
        )
        try:
            worker.start()
        except Exception:
            with self._lock:
                record["status"] = "failed"
                record["error"] = "Worker could not start."
                record["finished_at"] = _utc_iso()
                self._persist(record)
            raise
        return snapshot

    def _persist(self, record: dict) -> None:
        if self._store:
            self._store.save(self._to_model(record))

    def _evict_if_needed(self) -> None:
        while len(self._jobs) > self._max_jobs:
            evict_key = next(
                (k for k, v in self._jobs.items() if v["status"] != "running"),
                None,
            )
            if evict_key is None:
                break
            del self._jobs[evict_key]

    def _execute_job(self, job_id: str, coin: str) -> None:
        def on_stage_complete(stage_index: int, raw_output: str) -> None:
            with self._lock:
                record = self._jobs.get(job_id)
                if not record:
                    return
                if stage_index == -1:
                    record["outputs"]["_market_snapshot"] = raw_output
                    self._persist(record)
                    return
                if stage_index < 0 or stage_index >= len(STAGE_DEFINITIONS):
                    return
                key = STAGE_DEFINITIONS[stage_index][0]
                record["outputs"][key] = raw_output
                record["stages"][stage_index] = StageStatus(
                    key=key,
                    label=STAGE_DEFINITIONS[stage_index][1],
                    status="done",
                )
                if stage_index + 1 < len(STAGE_DEFINITIONS):
                    next_key, next_label = STAGE_DEFINITIONS[stage_index + 1]
                    record["stages"][stage_index + 1] = StageStatus(
                        key=next_key,
                        label=next_label,
                        status="running",
                    )
                self._persist(record)

        try:
            final_raw = self._runner.run(coin, on_stage_complete=on_stage_complete)
            with self._lock:
                record = self._jobs.get(job_id)
                if record:
                    if "report" not in record["outputs"] and final_raw:
                        record["outputs"]["report"] = final_raw
                    if hasattr(self._reports, "write_run"):
                        self._reports.write_run(job_id, coin, final_raw, record["outputs"])
                    evidence = record["outputs"].get("_market_snapshot")
                    coin_id = json.loads(evidence)["snapshot"]["coin"]["id"] if evidence else coin.lower()
                    self._reports.write_latest(final_raw, coin_id=coin_id, job_id=job_id)
                    record["stages"] = [
                        StageStatus(key=s.key, label=s.label, status="done")
                        for s in record["stages"]
                    ]
                    record["status"] = "completed"
                    record["finished_at"] = _utc_iso()
                    record["elapsed_s"] = round(time.monotonic() - record["start_mono"], 1)
                    self._persist(record)
            logger.info("Completed crew analysis job=%s coin=%s", job_id, coin)
        except Exception as exc:
            logger.exception("Failed crew analysis job=%s coin=%s", job_id, coin)
            with self._lock:
                record = self._jobs.get(job_id)
                if record:
                    updated_stages: list[StageStatus] = []
                    marked_failed = False
                    for s in record["stages"]:
                        if s.status == "running" and not marked_failed:
                            updated_stages.append(
                                StageStatus(key=s.key, label=s.label, status="failed")
                            )
                            marked_failed = True
                        else:
                            updated_stages.append(s)
                    record["stages"] = updated_stages
                    record["status"] = "failed"
                    record["error"] = str(exc)
                    record["finished_at"] = _utc_iso()
                    record["elapsed_s"] = round(time.monotonic() - record["start_mono"], 1)
                    self._persist(record)

    @staticmethod
    def _to_model(record: dict) -> AnalysisJob:
        elapsed = record["elapsed_s"]
        if record["status"] == "running":
            elapsed = round(time.monotonic() - record["start_mono"], 1)
        return AnalysisJob(
            job_id=record["job_id"],
            coin=record["coin"],
            status=record["status"],
            started_at=record["started_at"],
            finished_at=record["finished_at"],
            elapsed_s=elapsed,
            error=record["error"],
            stages=tuple(record["stages"]),
            outputs=dict(record["outputs"]),
        )
