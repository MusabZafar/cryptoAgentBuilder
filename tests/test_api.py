"""API integration tests using Starlette TestClient with fake ports."""
from __future__ import annotations

import sys
import time
import unittest
import tempfile
from pathlib import Path

from starlette.testclient import TestClient

CRYPTO_DIR = Path(__file__).resolve().parent.parent
if str(CRYPTO_DIR) not in sys.path:
    sys.path.insert(0, str(CRYPTO_DIR))

from application.analysis_service import AnalysisService  # noqa: E402
from application.market_service import MarketService  # noqa: E402
from domain.exceptions import CoinNotFoundError, RateLimitError  # noqa: E402
from domain.models import CoinOverview, CoinSearchItem, SavedReport, TopCoin, TrendingCoin  # noqa: E402
from infrastructure.settings import CRYPTO_DIR as SETTINGS_CRYPTO_DIR  # noqa: E402
from infrastructure.settings import Settings  # noqa: E402
from presentation.api import create_app  # noqa: E402
from presentation.container import AppContainer  # noqa: E402
from presentation.container import build_container  # noqa: E402
from infrastructure.report_repository import FileReportRepository  # noqa: E402


class ApiFakeMarketPort:
    def search_coins(self, query: str, limit: int = 10) -> list[CoinSearchItem]:
        if query == "ratelimit":
            raise RateLimitError("Rate limit hit")
        return [CoinSearchItem(id="bitcoin", name="Bitcoin", symbol="BTC", rank=1)]

    def get_trending(self, limit: int = 10) -> list[TrendingCoin]:
        return [TrendingCoin(id="bitcoin", name="Bitcoin", symbol="BTC", rank=1, price=50000.0, change_24h=2.5)]

    def get_top_coins(self, limit: int = 10) -> list[TopCoin]:
        return [TopCoin(id="bitcoin", name="Bitcoin", symbol="BTC", rank=1, price=50000.0, market_cap=1e12)]

    def get_coin_detail(self, coin_id: str) -> CoinOverview:
        if coin_id == "missingcoin":
            raise CoinNotFoundError("Not found")
        return CoinOverview(id="bitcoin", name="Bitcoin", symbol="BTC", rank=1, price=50000.0)

    def get_market_chart(self, coin_id: str, days: int) -> tuple[list[list[float]], list[list[float]]]:
        base = 1700006400_000
        prices = [[base + i * 86400_000, 48000.0 + i * 25.0] for i in range(days)]
        vols = [[base + i * 86400_000, 2e10] for i in range(days)]
        return prices, vols


class ApiFakeReportRepo:
    def read_latest(self) -> SavedReport:
        return SavedReport(exists=True, markdown="# Report\nOK", updated_at="2026-12-08T00:00:00Z")

    def write_latest(self, markdown: str, coin_id: str | None = None, job_id: str | None = None) -> SavedReport:
        return SavedReport(exists=True, markdown=markdown, updated_at="2026-12-08T00:00:00Z")


class ApiFakeCrewRunner:
    def run(self, coin: str, on_stage_complete=None) -> str:
        if on_stage_complete:
            for idx in range(5):
                on_stage_complete(idx, f"out-{idx}")
        return f"report-{coin}"


class ApiTests(unittest.TestCase):
    def setUp(self) -> None:
        settings = Settings(
            agentrouter_api_key="test-key",
            agentrouter_base_url="https://agentrouter.org",
            agentrouter_model="gpt-6.2-sol",
            serper_api_key="test-serper",
            static_dir=SETTINGS_CRYPTO_DIR / "static",
        )
        market_service = MarketService(ApiFakeMarketPort())
        crew_runner = ApiFakeCrewRunner()
        analysis_service = AnalysisService(
            crew_runner=crew_runner,
            report_repo=ApiFakeReportRepo(),
            readiness_check=settings.missing_analysis_keys,
        )
        container = AppContainer(
            settings=settings,
            market_service=market_service,
            analysis_service=analysis_service,
            crew_runner=crew_runner,
        )
        self.container = container
        self.client = TestClient(create_app(container))

    def test_static_and_health_routes(self) -> None:
        self.assertEqual(self.client.get("/").status_code, 200)
        self.assertEqual(self.client.get("/static/styles.css").status_code, 200)
        self.assertEqual(self.client.get("/static/app.js").status_code, 200)
        health = self.client.get("/api/health")
        self.assertEqual(health.status_code, 200)
        self.assertEqual(health.json()["agents"], 5)

    def test_api_token_blocks_unauthorized_requests(self) -> None:
        from dataclasses import replace
        secured = replace(self.container, settings=replace(self.container.settings, api_token="secret"))
        client = TestClient(create_app(secured))
        self.assertEqual(client.get("/api/health").status_code, 401)
        self.assertEqual(client.get("/api/health", headers={"Authorization": "Bearer secret"}).status_code, 200)

    def test_real_container_rejects_missing_agent_runtime_before_accepting_job(self) -> None:
        from dataclasses import replace
        with tempfile.TemporaryDirectory() as temp:
            settings = replace(self.container.settings, job_db=Path(temp) / "jobs.sqlite3", report_file=Path(temp) / "report.md")
            with TestClient(create_app(build_container(settings))) as client:
                health = client.get("/api/health").json()
                if not settings.missing_analysis_runtime():
                    self.skipTest("CrewAI runtime is installed")
                self.assertFalse(health["analysis_ready"])
                response = client.post("/api/analyze", json={"coin": "bitcoin"})
                self.assertEqual(response.status_code, 400)
                self.assertIn("crewai", response.json()["error"])

    def test_latest_report_exposes_coin_and_job_identity(self) -> None:
        from dataclasses import replace
        with tempfile.TemporaryDirectory() as temp:
            report_file = Path(temp) / "latest.md"
            FileReportRepository(report_file).write_latest("# Ethereum", coin_id="ethereum", job_id="job-1")
            settings = replace(self.container.settings, job_db=Path(temp) / "jobs.sqlite3", report_file=report_file)
            with TestClient(create_app(build_container(settings))) as client:
                report = client.get("/api/latest-report").json()
                self.assertEqual(report["coin_id"], "ethereum")
                self.assertEqual(report["job_id"], "job-1")

    def test_market_routes_and_error_mapping(self) -> None:
        snap = self.client.get("/api/snapshot?coin=bitcoin")
        self.assertEqual(snap.status_code, 200)
        body = snap.json()
        self.assertIn("regime", body["technicals"])
        self.assertIn("volatility_cones", body["technicals"])
        self.assertIn("risk_reward_r1_vs_s1", body["trade_zones"])

        self.assertEqual(self.client.get("/api/snapshot?coin=../etc").status_code, 400)
        self.assertEqual(self.client.get("/api/search?q=ratelimit").status_code, 429)
        self.assertEqual(self.client.get("/api/top?limit=5").status_code, 200)
        self.assertEqual(self.client.get("/api/trending").status_code, 200)

    def test_analyze_and_job_status_flow(self) -> None:
        res = self.client.post("/api/analyze", json={"coin": "bitcoin"})
        self.assertEqual(res.status_code, 202)
        job_id = res.json()["job_id"]

        for _ in range(40):
            status_res = self.client.get(f"/api/jobs/{job_id}")
            if status_res.json()["status"] == "completed":
                break
            time.sleep(0.02)

        self.assertEqual(status_res.status_code, 200)
        self.assertEqual(status_res.json()["status"], "completed")
        self.assertEqual(self.client.get("/api/jobs/unknown").status_code, 404)


if __name__ == "__main__":
    unittest.main()
