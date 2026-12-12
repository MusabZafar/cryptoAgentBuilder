"""Durability tests across independent SQLite connections and worker claims."""
import json
import tempfile
import time
import unittest
from pathlib import Path
from starlette.testclient import TestClient

from application.queue_service import QueueAnalysisService
from domain.exceptions import AnalysisAlreadyRunningError
from infrastructure.job_store import SqliteJobStore
from infrastructure.report_repository import FileReportRepository
from infrastructure.worker import AnalysisWorker
from infrastructure.settings import Settings, CRYPTO_DIR
from application.market_service import MarketService
from presentation.api import create_app
from presentation.container import AppContainer


class StubMarket:
    pass


PREDICTION = (
    "5-Day: Increase $100-$105, confidence Low, invalidation below $95.\n"
    "10-Day: Increase $100-$110, confidence Medium, invalidation below $94.\n"
    "1-Month: Decrease $80-$100, confidence Low, invalidation above $110.\n"
    "Not financial advice."
)


class FakeRunner:
    def run(self, coin, on_stage_complete):
        evidence = {"observed_at": "2026-01-01T00:00:00Z", "snapshot": {
            "coin": {"id": "bitcoin", "price": 100},
            "chart": [{"date": "2025-12-31", "price": 100}],
        }}
        on_stage_complete(-1, json.dumps(evidence))
        for index, output in enumerate(("market", "news", PREDICTION, "trade", "# Report")):
            on_stage_complete(index, output)
        return "# Report"


class DurableQueueTests(unittest.TestCase):
    def test_api_queues_and_separate_worker_completes(self):
        with tempfile.TemporaryDirectory() as temp:
            db = Path(temp) / "jobs.sqlite3"
            reports = FileReportRepository(Path(temp) / "latest.md")
            api_store = SqliteJobStore(db)
            worker_store = SqliteJobStore(db)
            service = QueueAnalysisService(api_store, reports, lambda: [])
            settings = Settings(agentrouter_api_key="test", agentrouter_base_url="https://example.test",
                                agentrouter_model="test-model", serper_api_key="test",
                                static_dir=CRYPTO_DIR / "static")
            container = AppContainer(settings=settings, market_service=MarketService(StubMarket()),
                                     analysis_service=service, crew_runner=FakeRunner())
            try:
                with TestClient(create_app(container)) as client:
                    response = client.post("/api/analyze", json={"coin": "bitcoin"})
                    self.assertEqual(response.status_code, 202)
                    job_id = response.json()["job_id"]
                    self.assertEqual(client.get(f"/api/jobs/{job_id}").json()["status"], "queued")
                    self.assertFalse(client.get("/api/health").json()["worker_online"])
                    self.assertTrue(AnalysisWorker(worker_store, FakeRunner(), reports).run_once())
                    completed = client.get(f"/api/jobs/{job_id}").json()
                    self.assertEqual(completed["status"], "completed")
                    self.assertGreater(completed["elapsed_s"], 0)
                    self.assertTrue(client.get("/api/health").json()["worker_online"])
                    self.assertEqual(client.get("/api/latest-report").json()["job_id"], job_id)
            finally:
                worker_store.close()
                service.close()

    def test_worker_recovers_committed_archive_without_repeating_agent_calls(self):
        class MustNotRun:
            def run(self, coin, on_stage_complete):
                raise AssertionError("Agent run must not repeat after archive commit")

        with tempfile.TemporaryDirectory() as temp:
            store = SqliteJobStore(Path(temp) / "jobs.sqlite3")
            reports = FileReportRepository(Path(temp) / "latest.md")
            service = QueueAnalysisService(store, reports, lambda: [])
            job = service.start_analysis("bitcoin")
            store.claim(lease_seconds=0.01)
            evidence = {"observed_at": "2026-01-01T00:00:00Z", "snapshot": {
                "coin": {"id": "bitcoin", "price": 100},
                "chart": [{"date": "2025-12-31", "price": 100}],
            }}
            reports.write_run(job.job_id, "bitcoin", "# Report", {
                "prediction": PREDICTION, "_market_snapshot": json.dumps(evidence),
            })
            time.sleep(0.03)
            self.assertTrue(AnalysisWorker(store, MustNotRun(), reports, lease_seconds=1).run_once())
            self.assertEqual(service.get_job(job.job_id).status, "completed")
            self.assertEqual(reports.read_latest().coin_id, "bitcoin")
            service.close()

    def test_submit_execute_archive_and_reopen(self):
        with tempfile.TemporaryDirectory() as temp:
            db = Path(temp) / "jobs.sqlite3"
            reports = FileReportRepository(Path(temp) / "latest.md")
            api_store = SqliteJobStore(db)
            worker_store = SqliteJobStore(db)
            service = QueueAnalysisService(api_store, reports, lambda: [])
            job = service.start_analysis("bitcoin")
            self.assertEqual(job.status, "queued")
            with self.assertRaises(AnalysisAlreadyRunningError):
                service.start_analysis("ethereum")
            worker = AnalysisWorker(worker_store, FakeRunner(), reports, lease_seconds=1)
            self.assertTrue(worker.run_once())
            self.assertEqual(service.get_job(job.job_id).status, "completed")
            self.assertTrue((Path(temp) / "data" / "runs" / job.job_id / "forecasts.json").exists())
            self.assertEqual(reports.read_latest().coin_id, "bitcoin")
            service.close()
            worker_store.close()
            reopened = SqliteJobStore(db)
            self.assertEqual(reopened.get(job.job_id).status, "completed")
            reopened.close()

    def test_expired_claim_is_recovered_and_fenced(self):
        with tempfile.TemporaryDirectory() as temp:
            store = SqliteJobStore(Path(temp) / "jobs.sqlite3")
            service = QueueAnalysisService(store, FileReportRepository(Path(temp) / "latest.md"), lambda: [])
            job = service.start_analysis("bitcoin")
            first, old_token = store.claim(lease_seconds=0.01)
            time.sleep(0.03)
            self.assertFalse(store.heartbeat(job.job_id, old_token, 1))
            self.assertFalse(store.save_claimed(first, old_token))
            second, new_token = store.claim(lease_seconds=1)
            self.assertEqual(first.job_id, second.job_id)
            self.assertEqual(second.attempts, 2)
            self.assertFalse(store.save_claimed(first, old_token))
            self.assertTrue(store.heartbeat(job.job_id, new_token, 1))
            service.close()
