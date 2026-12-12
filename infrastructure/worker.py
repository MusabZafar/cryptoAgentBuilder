"""Leased SQLite worker. A crashed worker's lease is reclaimed by another worker."""
from __future__ import annotations

import json
import logging
import threading
import time
import uuid
from datetime import datetime, timezone

from domain.models import StageStatus
from infrastructure.job_store import SqliteJobStore
from infrastructure.report_repository import FileReportRepository

logger = logging.getLogger(__name__)


class LeaseLostError(RuntimeError):
    pass


class AnalysisWorker:
    def __init__(self, store: SqliteJobStore, runner, reports: FileReportRepository,
                 lease_seconds: float = 60.0) -> None:
        self.store = store
        self.runner = runner
        self.reports = reports
        self.lease_seconds = lease_seconds
        self.worker_id = uuid.uuid4().hex

    def run_once(self) -> bool:
        claimed = self.store.claim(self.lease_seconds)
        self.store.touch_worker(self.worker_id)
        if claimed is None:
            return False
        job, token = claimed
        stop = threading.Event()

        def renew() -> None:
            while not stop.wait(self.lease_seconds / 3):
                self.store.touch_worker(self.worker_id)
                if not self.store.heartbeat(job.job_id, token, self.lease_seconds):
                    return

        heartbeat = threading.Thread(target=renew, name=f"lease-{job.job_id}", daemon=True)
        heartbeat.start()
        current = job
        try:
            def on_stage_complete(index: int, output: str) -> None:
                nonlocal current
                outputs = dict(current.outputs)
                if index == -1:
                    outputs["_market_snapshot"] = output
                    current = current.model_copy(update={"outputs": outputs})
                elif 0 <= index < len(current.stages):
                    stages = list(current.stages)
                    stage = stages[index]
                    stages[index] = StageStatus(key=stage.key, label=stage.label, status="done")
                    if index + 1 < len(stages):
                        next_stage = stages[index + 1]
                        stages[index + 1] = StageStatus(key=next_stage.key, label=next_stage.label, status="running")
                    outputs[stage.key] = output
                    if stage.key == "prediction":
                        outputs["_prediction_issued_at"] = datetime.now(timezone.utc).isoformat()
                    current = current.model_copy(update={"stages": tuple(stages), "outputs": outputs})
                else:
                    return
                if not self.store.save_claimed(current, token):
                    raise LeaseLostError(job.job_id)

            report = self.reports.read_run(job.job_id)
            if report is None:
                report = self.runner.run(job.coin, on_stage_complete=on_stage_complete)
                outputs = dict(current.outputs)
                outputs.setdefault("report", report)
                current = current.model_copy(update={"outputs": outputs})
                if not self.store.heartbeat(job.job_id, token, self.lease_seconds):
                    raise LeaseLostError(job.job_id)
                self.reports.write_run(job.job_id, job.coin, report, outputs)
            else:
                outputs = {**current.outputs, "report": report}
                evidence = self.reports.read_run_snapshot(job.job_id)
                if evidence:
                    outputs["_market_snapshot"] = evidence
                current = current.model_copy(update={"outputs": outputs})
            evidence = current.outputs.get("_market_snapshot")
            coin_id = json.loads(evidence)["snapshot"]["coin"]["id"] if evidence else job.coin.lower()
            if not self.store.heartbeat(job.job_id, token, self.lease_seconds):
                raise LeaseLostError(job.job_id)
            self.reports.write_latest(report, coin_id=coin_id, job_id=job.job_id)
            finished = datetime.now(timezone.utc)
            completed = current.model_copy(update={
                "status": "completed", "finished_at": finished.isoformat(),
                "elapsed_s": max(0.0, (finished - datetime.fromisoformat(job.started_at)).total_seconds()),
                "stages": tuple(StageStatus(key=s.key, label=s.label, status="done") for s in current.stages),
            })
            if not self.store.save_claimed(completed, token):
                raise LeaseLostError(job.job_id)
            logger.info("Completed analysis job=%s", job.job_id)
        except LeaseLostError:
            logger.warning("Lost lease for analysis job=%s", job.job_id)
        except Exception as exc:
            logger.exception("Failed analysis job=%s", job.job_id)
            finished = datetime.now(timezone.utc)
            failed = current.model_copy(update={
                "status": "failed", "error": str(exc), "finished_at": finished.isoformat(),
                "elapsed_s": max(0.0, (finished - datetime.fromisoformat(job.started_at)).total_seconds()),
                "stages": tuple(StageStatus(key=s.key, label=s.label,
                                            status="failed" if s.status == "running" else s.status)
                                for s in current.stages),
            })
            self.store.save_claimed(failed, token)
        finally:
            stop.set()
            heartbeat.join(timeout=1)
        return True

    def run_forever(self, poll_seconds: float = 2.0) -> None:
        while True:
            if not self.run_once():
                time.sleep(poll_seconds)
