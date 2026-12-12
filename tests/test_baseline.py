"""Reproducible benchmark uses only completed closes known at issue time."""
import json
import math
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from domain.baseline import build_baseline
from domain.historical_benchmark import backtest_random_walk
from domain.models import CoinOverview, MarketSnapshot, PricePoint, TechnicalIndicators, TradeZones
from domain.quality import load_archived_baselines, measure_quality
from infrastructure.report_repository import FileReportRepository
from infrastructure.experiment import experiment_fingerprint


class BaselineTests(unittest.TestCase):
    def snapshot(self):
        start = datetime(2026, 1, 1, tzinfo=timezone.utc).date()
        chart = []
        price = 100.0
        for i in range(31):
            if i:
                price *= 1.02 if i % 2 else 0.99
            chart.append(PricePoint(date=(start + timedelta(days=i)).isoformat(), price=price))
        return MarketSnapshot(
            coin=CoinOverview(id="bitcoin", name="Bitcoin", symbol="BTC", price=110.0),
            chart=tuple(chart), indicators_through="2026-01-31",
            technicals=TechnicalIndicators(), trade_zones=TradeZones(),
        )

    def test_baseline_is_deterministic_and_has_nominal_one_sigma_band(self):
        snapshot = self.snapshot()
        issued = datetime(2026, 2, 1, 12, tzinfo=timezone.utc)
        rows = build_baseline(snapshot, issued)
        self.assertEqual([row.horizon for row in rows], [5, 10, 30])
        self.assertTrue(all(row.point == 110.0 and row.lower < row.point < row.upper for row in rows))
        self.assertGreater(rows[2].upper - rows[2].lower, rows[0].upper - rows[0].lower)
        self.assertEqual(rows[0].source_closes_sha256, build_baseline(snapshot, issued)[0].source_closes_sha256)
        self.assertTrue(math.isclose(rows[0].nominal_coverage, 0.6826894921370859))
        self.assertEqual(rows[0].lead_days, 5.5)
        legacy = build_baseline(snapshot, issued, method="log_random_walk_30_return_v1")
        self.assertIsNone(legacy[0].lead_days)
        self.assertLess(legacy[0].upper, rows[0].upper)
        with self.assertRaisesRegex(ValueError, "stale"):
            build_baseline(snapshot.model_copy(update={"indicators_through": "2026-01-30"}), issued)

    def test_archived_baseline_is_recomputed_before_scoring(self):
        with tempfile.TemporaryDirectory() as temp:
            repo = FileReportRepository(Path(temp) / "latest.md")
            snapshot = self.snapshot()
            issued = datetime(2026, 2, 1, 12, tzinfo=timezone.utc)
            baseline = [row.model_dump(mode="json") for row in build_baseline(snapshot, issued)]
            evidence = {"observed_at": issued.isoformat(), "snapshot": snapshot.model_dump(),
                        "baseline_forecasts": baseline}
            prediction = (
                "5-Day: Increase $101-$120, confidence Low, invalidation below $95, P(Increase): 60%.\n"
                "10-Day: Increase $102-$125, confidence Low, invalidation below $94.\n"
                "1-Month: Decrease $80-$109, confidence Low, invalidation above $120.\n"
            )
            repo.write_run("job1", "bitcoin", "# Report", {
                "prediction": prediction, "_market_snapshot": json.dumps(evidence),
            })
            runs = Path(temp) / "data" / "runs"
            self.assertEqual(len(load_archived_baselines(runs)), 3)
            status = measure_quality(runs, Path(temp) / "missing.csv", issued.date())
            self.assertEqual(status["baseline_forecast_count"], 3)
            self.assertEqual(status["baseline_metrics"], [])
            self.assertFalse(status["release_gate"]["investment_validated"])
            stage_file = runs / "job1" / "stage-outputs.json"
            original_stage = stage_file.read_bytes()
            stage_file.write_bytes(original_stage + b" ")
            with self.assertRaisesRegex(ValueError, "stage-outputs.json checksum mismatch"):
                measure_quality(runs, Path(temp) / "missing.csv", issued.date())
            stage_file.write_bytes(original_stage)

            later = issued + timedelta(hours=1)
            later_evidence = {"observed_at": later.isoformat(),
                              "snapshot": snapshot.model_dump(),
                              "baseline_forecasts": [row.model_dump(mode="json")
                                                     for row in build_baseline(snapshot, later)]}
            repo.write_run("job2", "bitcoin", "# Report", {
                "prediction": prediction, "_market_snapshot": json.dumps(later_evidence),
            })
            outcomes = Path(temp) / "prices.csv"
            outcomes.write_text("date,coin,close\n2026-02-06,bitcoin,111\n", encoding="utf-8")
            scored = measure_quality(runs, outcomes, datetime(2026, 2, 8).date())
            self.assertEqual(scored["unique_production_forecast_count"], 3)
            self.assertEqual(scored["baseline_metrics"][0]["n"], 1)
            self.assertEqual(scored["paired_metrics"][0]["n"], 1)
            self.assertAlmostEqual(scored["paired_metrics"][0]["benchmark_point_mape"], 1 / 111)
            self.assertFalse(scored["skill_diagnostics"][0]["provenance_pinned"])
            self.assertAlmostEqual(scored["probability_metrics"][0]["brier_score"], 0.16)

    def test_experiment_fingerprint_changes_with_model(self):
        first = experiment_fingerprint("model-a", "prompt-v1")
        self.assertEqual(first, experiment_fingerprint("model-a", "prompt-v1"))
        self.assertNotEqual(first["experiment_id"],
                            experiment_fingerprint("model-b", "prompt-v1")["experiment_id"])

    def test_pinned_forecast_pairs_with_earlier_snapshot_baseline(self):
        with tempfile.TemporaryDirectory() as temp:
            repo = FileReportRepository(Path(temp) / "latest.md")
            snapshot = self.snapshot()
            observed = datetime(2026, 2, 1, 12, tzinfo=timezone.utc)
            evidence = {"observed_at": observed.isoformat(), "snapshot": snapshot.model_dump(),
                        "experiment": experiment_fingerprint("model-a", "prompt-v3"),
                        "baseline_forecasts": [row.model_dump(mode="json")
                                               for row in build_baseline(snapshot, observed)]}
            prediction = (
                "5-Day: Increase $101-$120, confidence Low, invalidation below $95, P(Increase): 60%.\n"
                "10-Day: Increase $102-$125, confidence Low, invalidation below $94, P(Increase): 55%.\n"
                "1-Month: Decrease $80-$109, confidence Low, invalidation above $120, P(Increase): 40%.\n"
            )
            repo.write_run("pinned", "bitcoin", "# Report", {
                "prediction": prediction, "_market_snapshot": json.dumps(evidence),
                "_prediction_issued_at": "2026-02-01T13:00:00Z",
            })
            outcome = Path(temp) / "prices.csv"
            outcome.write_text("date,coin,close\n2026-02-06,bitcoin,111\n", encoding="utf-8")
            report = measure_quality(Path(temp) / "data" / "runs", outcome,
                                     datetime(2026, 2, 8).date())
            self.assertEqual(report["pinned_production_forecast_count"], 3)
            self.assertEqual(report["paired_metrics"][0]["n"], 1)
            self.assertTrue(report["skill_diagnostics"][0]["provenance_pinned"])

    def test_historical_benchmark_requires_exact_future_close(self):
        start = datetime(2026, 1, 1, tzinfo=timezone.utc).date()
        closes = [PricePoint(date=(start + timedelta(days=i)).isoformat(),
                             price=100 * (1.01 ** i) * (1.001 if i % 2 else 1))
                  for i in range(90)]
        report = backtest_random_walk(closes)
        self.assertEqual(report["results"][0]["rolling"]["n"], 54)
        missing = [row for row in closes if row.date != (start + timedelta(days=40)).isoformat()]
        reduced = backtest_random_walk(missing)
        self.assertLess(reduced["results"][0]["rolling"]["n"], 54)
        self.assertLessEqual(reduced["results"][0]["nonoverlapping"]["n"],
                             reduced["results"][0]["rolling"]["n"])
