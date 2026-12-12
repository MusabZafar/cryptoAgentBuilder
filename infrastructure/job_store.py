"""SQLite journal for analysis jobs. Each transition commits before it is exposed."""
from __future__ import annotations

import sqlite3
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

from domain.models import AnalysisJob, StageStatus
from domain.exceptions import AnalysisAlreadyRunningError, JobNotFoundError


class SqliteJobStore:
    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._db = sqlite3.connect(path, check_same_thread=False)
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute("CREATE TABLE IF NOT EXISTS jobs (job_id TEXT PRIMARY KEY, status TEXT NOT NULL, data TEXT NOT NULL)")
        columns = {row[1] for row in self._db.execute("PRAGMA table_info(jobs)")}
        if "lease_until" not in columns:
            self._db.execute("ALTER TABLE jobs ADD COLUMN lease_until REAL")
        if "claim_token" not in columns:
            self._db.execute("ALTER TABLE jobs ADD COLUMN claim_token TEXT")
        self._db.execute("UPDATE jobs SET lease_until=0 WHERE status='running' AND lease_until IS NULL")
        self._db.execute("CREATE TABLE IF NOT EXISTS workers (worker_id TEXT PRIMARY KEY, last_seen REAL NOT NULL)")
        self._db.commit()

    def save(self, job: AnalysisJob) -> None:
        with self._lock:
            self._db.execute(
                "INSERT INTO jobs(job_id,status,data) VALUES(?,?,?) ON CONFLICT(job_id) DO UPDATE SET status=excluded.status,data=excluded.data",
                (job.job_id, job.status, job.model_dump_json()),
            )
            self._db.commit()

    def load(self) -> list[AnalysisJob]:
        with self._lock:
            rows = self._db.execute("SELECT data FROM jobs ORDER BY rowid").fetchall()
        return [AnalysisJob.model_validate_json(row[0]) for row in rows]

    def get(self, job_id: str) -> AnalysisJob:
        with self._lock:
            row = self._db.execute("SELECT data FROM jobs WHERE job_id=?", (job_id,)).fetchone()
        if row is None:
            raise JobNotFoundError(f"Analysis job '{job_id}' not found.")
        return AnalysisJob.model_validate_json(row[0])

    def enqueue(self, job: AnalysisJob) -> None:
        with self._lock:
            self._db.execute("BEGIN IMMEDIATE")
            try:
                active = self._db.execute("SELECT data FROM jobs WHERE status IN ('queued','running') LIMIT 1").fetchone()
                if active:
                    existing = AnalysisJob.model_validate_json(active[0])
                    raise AnalysisAlreadyRunningError(
                        f"Analysis for '{existing.coin}' is already queued or running.", existing.job_id
                    )
                self._db.execute("INSERT INTO jobs(job_id,status,data) VALUES(?,?,?)",
                                 (job.job_id, job.status, job.model_dump_json()))
                self._db.commit()
            except BaseException:
                self._db.rollback()
                raise

    def claim(self, lease_seconds: float = 60.0, max_attempts: int = 3) -> tuple[AnalysisJob, str] | None:
        now = time.time()
        with self._lock:
            self._db.execute("BEGIN IMMEDIATE")
            try:
                row = self._db.execute(
                    "SELECT job_id,data FROM jobs WHERE status='queued' OR (status='running' AND lease_until<?) ORDER BY rowid LIMIT 1",
                    (now,),
                ).fetchone()
                if row is None:
                    self._db.commit()
                    return None
                job = AnalysisJob.model_validate_json(row[1])
                if job.attempts >= max_attempts:
                    failed = job.model_copy(update={"status": "failed", "error": "Worker lease expired too many times.",
                                                    "finished_at": datetime.now(timezone.utc).isoformat()})
                    self._db.execute("UPDATE jobs SET status='failed',data=?,claim_token=NULL,lease_until=NULL WHERE job_id=?",
                                     (failed.model_dump_json(), job.job_id))
                    self._db.commit()
                    return None
                stages = tuple(StageStatus(key=s.key, label=s.label, status="running" if i == 0 else "pending")
                               for i, s in enumerate(job.stages))
                claimed = job.model_copy(update={"status": "running", "attempts": job.attempts + 1,
                                                 "stages": stages, "outputs": {}, "error": None})
                token = uuid.uuid4().hex
                self._db.execute("UPDATE jobs SET status='running',data=?,claim_token=?,lease_until=? WHERE job_id=?",
                                 (claimed.model_dump_json(), token, now + lease_seconds, job.job_id))
                self._db.commit()
                return claimed, token
            except BaseException:
                self._db.rollback()
                raise

    def heartbeat(self, job_id: str, token: str, lease_seconds: float = 60.0) -> bool:
        with self._lock:
            now = time.time()
            result = self._db.execute("UPDATE jobs SET lease_until=? WHERE job_id=? AND claim_token=? AND status='running' AND lease_until>?",
                                      (now + lease_seconds, job_id, token, now))
            self._db.commit()
            return result.rowcount == 1

    def save_claimed(self, job: AnalysisJob, token: str) -> bool:
        with self._lock:
            result = self._db.execute("UPDATE jobs SET status=?,data=?,claim_token=CASE WHEN ?='running' THEN claim_token ELSE NULL END,lease_until=CASE WHEN ?='running' THEN lease_until ELSE NULL END WHERE job_id=? AND claim_token=? AND status='running' AND lease_until>?",
                                      (job.status, job.model_dump_json(), job.status, job.status, job.job_id, token, time.time()))
            self._db.commit()
            return result.rowcount == 1

    def touch_worker(self, worker_id: str) -> None:
        with self._lock:
            self._db.execute("INSERT INTO workers(worker_id,last_seen) VALUES(?,?) ON CONFLICT(worker_id) DO UPDATE SET last_seen=excluded.last_seen",
                             (worker_id, time.time()))
            self._db.commit()

    def worker_online(self, max_age_seconds: float = 30.0) -> bool:
        with self._lock:
            row = self._db.execute("SELECT 1 FROM workers WHERE last_seen>? LIMIT 1",
                                   (time.time() - max_age_seconds,)).fetchone()
        return row is not None

    def close(self) -> None:
        with self._lock:
            self._db.close()
