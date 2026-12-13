"""Unit tests for domain validation, application services, and crew guardrails."""
from __future__ import annotations

import sys
import threading
import time
import unittest
import tempfile
from datetime import date, datetime, timezone, timedelta
from pathlib import Path

CRYPTO_DIR = Path(__file__).resolve().parent.parent
if str(CRYPTO_DIR) not in sys.path:
    sys.path.insert(0, str(CRYPTO_DIR))

from application.analysis_service import AnalysisService  # noqa: E402
from application.market_service import MarketService  # noqa: E402
from domain.exceptions import (  # noqa: E402
    AnalysisAlreadyRunningError,
    CoinNotFoundError,
    ConfigurationError,
    InvalidCoinQueryError,
)
from domain.models import (  # noqa: E402
    CoinOverview,
    AnalysisJob,
    CoinQuery,
    CoinSearchItem,
    SavedReport,
    StageStatus,
    TopCoin,
    TrendingCoin,
)
from infrastructure.crew.guardrails import (  # noqa: E402
    validate_buy_sell_output,
    validate_prediction_output,
    validate_report_output,
    validate_report_consistency,
)
from infrastructure.job_store import SqliteJobStore  # noqa: E402


class FakeMarketPort:
    def __init__(self) -> None:
        self.details = {
            "ethereum": CoinOverview(id="ethereum", name="Ethereum", symbol="ETH", rank=2, price=3000.0)
        }

    def search_coins(self, query: str, limit: int = 10) -> list[CoinSearchItem]:
        if query.lower() in ("eth", "ethereum"):
            return [CoinSearchItem(id="ethereum", name="Ethereum", symbol="ETH", rank=2)]
        return []

    def get_trending(self, limit: int = 10) -> list[TrendingCoin]:
        return []

    def get_top_coins(self, limit: int = 10) -> list[TopCoin]:
        return []

    def get_coin_detail(self, coin_id: str) -> CoinOverview:
        if coin_id not in self.details:
            raise CoinNotFoundError(f"Unknown coin: {coin_id}")
        return self.details[coin_id]

    def get_market_chart(self, coin_id: str, days: int) -> tuple[list[list[float]], list[list[float]]]:
        base = 1700006400_000
        prices = [
            [base + i * 86400_000, 2800.0 + i * 5.0 + (20.0 if i % 3 == 2 else -10.0)]
            for i in range(days)
        ]
        vols = [[base + i * 86400_000, 1_000_000.0 + i * 1000.0] for i in range(days)]
        return prices, vols


class FakeReportRepo:
    def __init__(self) -> None:
        self.report = SavedReport(exists=False)

    def read_latest(self) -> SavedReport:
        return self.report

    def write_latest(self, markdown: str, coin_id: str | None = None, job_id: str | None = None) -> SavedReport:
        self.report = SavedReport(exists=True, markdown=markdown, updated_at="2026-12-08T00:00:00Z")
        return self.report


class BlockingCrewRunner:
    def __init__(self) -> None:
        self.release = threading.Event()
        self.started = threading.Event()

    def run(self, coin: str, on_stage_complete=None) -> str:
        self.started.set()
        self.release.wait(timeout=3.0)
        if on_stage_complete:
            for idx in range(5):
                on_stage_complete(idx, f"stage-{idx}-{coin}")
        return f"final-report-{coin}"


class ServicesAndGuardrailsTests(unittest.TestCase):
    def test_coin_query_sanitization(self) -> None:
        self.assertEqual(CoinQuery.parse("  Solana ").value, "Solana")
        for bad in ("", "   ", "../etc/passwd", "bitcoin/markets", "a" * 65, "btc?foo=1"):
            with self.assertRaises(InvalidCoinQueryError):
                CoinQuery.parse(bad)

    def test_market_service_resolves_ticker_via_search_fallback(self) -> None:
        svc = MarketService(FakeMarketPort())
        snap = svc.get_snapshot("ETH")
        self.assertEqual(snap.coin.id, "ethereum")
        self.assertEqual(len(snap.chart), 92)
        self.assertNotEqual(snap.technicals.regime, "Insufficient Data")

    def test_gap_in_price_history_limits_indicator_window(self) -> None:
        class GappedMarket(FakeMarketPort):
            def get_market_chart(self, coin_id: str, days: int):
                prices, volumes = super().get_market_chart(coin_id, days)
                return prices[:40] + prices[41:], volumes[:40] + volumes[41:]

        snap = MarketService(GappedMarket()).get_snapshot("ETH")
        self.assertEqual(len(snap.chart), 91)
        self.assertEqual(snap.technicals.days_available, 51)
        self.assertIsNone(snap.technicals.ret_90d)

    def test_current_utc_day_is_not_used_as_completed_close(self) -> None:
        class LiveDayMarket(FakeMarketPort):
            def get_market_chart(self, coin_id: str, days: int):
                today = datetime.now(timezone.utc).date()
                start = today - timedelta(days=90)
                prices = [[int(datetime.combine(start + timedelta(days=i), datetime.min.time(), timezone.utc).timestamp() * 1000), 100.0 + i] for i in range(91)]
                return prices, [[t, 1000.0] for t, _ in prices]

        snap = MarketService(LiveDayMarket()).get_snapshot("ETH")
        self.assertEqual(len(snap.chart), 91)
        self.assertEqual(snap.technicals.days_available, 91)
        self.assertIsNotNone(snap.technicals.ret_90d)
        self.assertEqual(snap.indicators_through, (datetime.now(timezone.utc).date() - timedelta(days=1)).isoformat())

    def test_midnight_sample_is_prior_close_and_intraday_sample_is_excluded(self) -> None:
        class DailyMarket(FakeMarketPort):
            def get_market_chart(self, coin_id: str, days: int):
                today = datetime.now(timezone.utc).date()
                start = today - timedelta(days=91)
                prices = [[int(datetime.combine(start + timedelta(days=i), datetime.min.time(), timezone.utc).timestamp() * 1000), 100.0 + i] for i in range(92)]
                prices.append([int(datetime.combine(today, datetime.min.time(), timezone.utc).timestamp() * 1000) + 3600000, 9999.0])
                return prices, [[t, 1000.0] for t, _ in prices]

        snap = MarketService(DailyMarket()).get_snapshot("ETH")
        yesterday = (datetime.now(timezone.utc).date() - timedelta(days=1)).isoformat()
        self.assertEqual(snap.indicators_through, yesterday)
        self.assertEqual(snap.chart[-1].date, yesterday)
        self.assertEqual(snap.chart[-1].price, 191.0)
        self.assertNotIn(9999.0, [point.price for point in snap.chart])

    def test_analysis_service_lifecycle_concurrency_and_eviction(self) -> None:
        repo = FakeReportRepo()
        runner = BlockingCrewRunner()
        svc = AnalysisService(
            crew_runner=runner,
            report_repo=repo,
            readiness_check=lambda: [],
            max_jobs=2,
        )

        job = svc.start_analysis("bitcoin")
        self.assertEqual(job.status, "running")
        self.assertTrue(runner.started.wait(timeout=1.0))

        with self.assertRaises(AnalysisAlreadyRunningError) as ctx:
            svc.start_analysis("solana")
        self.assertEqual(ctx.exception.active_job_id, job.job_id)

        runner.release.set()
        for _ in range(50):
            current = svc.get_job(job.job_id)
            if current.status == "completed":
                break
            time.sleep(0.02)

        self.assertEqual(current.status, "completed")
        self.assertEqual(current.outputs["report"], "stage-4-bitcoin")
        self.assertTrue(all(s.status == "done" for s in current.stages))

        # Verify bounded job retention (max_jobs=2)
        for next_coin in ("ethereum", "solana"):
            j = svc.start_analysis(next_coin)
            for _ in range(50):
                if svc.get_job(j.job_id).status == "completed":
                    break
                time.sleep(0.02)
        self.assertEqual(len(svc.list_jobs()), 2)

    def test_analysis_service_requires_keys(self) -> None:
        svc = AnalysisService(
            crew_runner=BlockingCrewRunner(),
            report_repo=FakeReportRepo(),
            readiness_check=lambda: ["AGENTROUTER_API_KEY"],
        )
        with self.assertRaises(ConfigurationError):
            svc.start_analysis("bitcoin")

    def test_job_survives_service_restart(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            store = SqliteJobStore(Path(temp) / "jobs.sqlite3")
            store.save(AnalysisJob(job_id="saved", coin="bitcoin", status="running", started_at="2026-12-08T00:00:00Z", stages=(StageStatus(key="market", label="Market", status="running"),)))
            restarted = AnalysisService(BlockingCrewRunner(), FakeReportRepo(), lambda: [], job_store=store)
            self.assertEqual(restarted.get_job("saved").status, "failed")
            self.assertEqual(restarted.get_job("saved").stages[0].status, "failed")
            store.close()

    def test_guardrails_accept_valid_and_reject_incomplete(self) -> None:
        good_pred = (
            "5-Day: Increase $100-$105, confidence Low, invalidation below $95.\n"
            "10-Day: Increase $100-$110, confidence Medium, invalidation below $94.\n"
            "1-Month: Decrease $80-$100, confidence Low, invalidation above $110.\n"
            "Not financial advice."
        )
        self.assertTrue(validate_prediction_output(good_pred)[0])
        self.assertTrue(validate_prediction_output(good_pred, 100)[0])
        self.assertFalse(validate_prediction_output(good_pred.replace("$100-$105", "$80-$90"), 100)[0])
        self.assertFalse(validate_prediction_output("Bitcoin might go up soon.")[0])

        good_bs = (
            "Current Signal: WAIT / HOLD. Buy zone: $42,000-$43,000. "
            "Sell / take-profit target: $52,000. Stop-loss: $39,800. Not financial advice."
        )
        self.assertTrue(validate_buy_sell_output(good_bs)[0])
        self.assertFalse(validate_buy_sell_output("Just buy bitcoin.")[0])

        good_report = (
            "# Bitcoin Report\n"
            + ("Market analysis details. " * 20)
            + "\n5-Day: Increase $100-$105.\n10-Day: Increase $100-$110.\n1-Month: Decrease $80-$100.\n"
            "Buy zone $42,000, Sell target $52,000, Stop-loss $39,500.\n"
            "For informational purposes only. Not financial advice."
        )
        self.assertTrue(validate_report_output(good_report)[0])
        self.assertFalse(validate_report_output("Too short")[0])
        self.assertFalse(validate_report_output(good_report.replace("1-Month: Decrease $80-$100.", ""))[0])
        self.assertFalse(validate_prediction_output(good_pred.replace("10-Day: Increase", "10-Day: Unclear"))[0])
        self.assertFalse(validate_buy_sell_output("BUY $100. Sell $110. Stop-loss $90. Not financial advice.")[0])
        validate_report_consistency(good_pred, good_report)
        with self.assertRaises(ValueError):
            validate_report_consistency(good_pred, good_report.replace("10-Day: Increase", "10-Day: Decrease"))
        with self.assertRaisesRegex(ValueError, "price range"):
            validate_report_consistency(good_pred, good_report.replace("$100-$110", "$100-$120"))
        dated_report = good_report.replace("5-Day: ", "5-Day 2026-01-06: ").replace(
            "10-Day: ", "10-Day 2026-01-11: "
        ).replace("1-Month: ", "1-Month 2026-01-31: ")
        validate_report_consistency(good_pred, dated_report, date(2026, 1, 1))
        with self.assertRaisesRegex(ValueError, "target date 2026-01-06"):
            validate_report_consistency(good_pred, dated_report.replace("2026-01-06", "2026-01-05"), date(2026, 1, 1))


if __name__ == "__main__":
    unittest.main()
