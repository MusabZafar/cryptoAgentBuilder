"""Maturity, immutable outcome collection, and ex ante forecast checks."""
import csv
import json
import tempfile
import unittest
from datetime import date, datetime, timezone
from pathlib import Path

from domain.quality import measure_quality
from infrastructure.outcomes import collect_due_outcomes
from infrastructure.report_repository import FileReportRepository


PREDICTION = (
    "5-Day: Increase $101-$110, confidence Low, invalidation below $95.\n"
    "10-Day: Increase $102-$115, confidence Low, invalidation below $94.\n"
    "1-Month: Decrease $80-$99, confidence Low, invalidation above $110.\n"
)


class FakeClient:
    def __init__(self):
        self.calls = 0

    def get_market_chart(self, coin, days):
        self.calls += 1
        self.coin = coin
        self.days = days
        entry = datetime(2026, 1, 2, tzinfo=timezone.utc)
        exit_day = datetime(2026, 1, 7, tzinfo=timezone.utc)
        return [[int(entry.timestamp() * 1000), 100.0],
                [int(exit_day.timestamp() * 1000), 106.0]], []


class ForecastQualityTests(unittest.TestCase):
    def test_pending_then_scored_with_frozen_target_close(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            repo = FileReportRepository(root / "latest.md")
            evidence = {"observed_at": "2026-01-01T12:00:00Z", "snapshot": {
                "coin": {"id": "bitcoin", "price": 100}, "chart": [],
            }}
            repo.write_run("job1", "bitcoin", "# Report", {
                "prediction": PREDICTION, "_market_snapshot": json.dumps(evidence),
            })
            runs = root / "data" / "runs"
            outcomes = root / "data" / "outcomes.csv"
            client = FakeClient()
            before = measure_quality(runs, outcomes, date(2026, 1, 2))
            self.assertEqual(before["status_counts"], {"pending": 3})
            self.assertEqual(before["metrics"], [])
            self.assertEqual(collect_due_outcomes(runs, outcomes, date(2026, 1, 2), client), 1)
            self.assertEqual(client.calls, 1)

            self.assertEqual(collect_due_outcomes(runs, outcomes, date(2026, 1, 8), client), 1)
            self.assertEqual((client.coin, client.days), ("bitcoin", 365))
            self.assertEqual(collect_due_outcomes(runs, outcomes, date(2026, 1, 8), client), 0)
            self.assertEqual(client.calls, 2)
            with outcomes.open(newline="", encoding="utf-8") as handle:
                rows = list(csv.DictReader(handle))
            self.assertEqual(len(rows), 2)
            self.assertEqual([(row["date"], float(row["close"])) for row in rows],
                             [("2026-01-01", 100.0), ("2026-01-06", 106.0)])
            self.assertTrue(all(row["source_sha256"] for row in rows))
            source_path = root / "data" / "outcome-sources" / f"{rows[1]['source_sha256']}.json"
            original_source = source_path.read_bytes()
            source_path.write_bytes(original_source + b" ")
            with self.assertRaisesRegex(ValueError, "Outcome source checksum mismatch"):
                measure_quality(runs, outcomes, date(2026, 1, 8))
            source_path.write_bytes(original_source)
            after = measure_quality(runs, outcomes, date(2026, 1, 8))
            self.assertEqual(after["status_counts"], {"scored": 1, "pending": 2})
            self.assertEqual(after["metrics"][0]["directional_accuracy"], 1.0)
            self.assertEqual(after["legacy_archives_without_forecast_checksum"], 0)

    def test_future_dated_price_cannot_score_early(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            runs = root / "runs"
            run = runs / "job1"
            run.mkdir(parents=True)
            (run / "forecasts.json").write_text(json.dumps([{
                "job_id": "job1", "coin": "bitcoin", "issued_at": "2026-01-01T12:00:00Z",
                "origin_date": "2026-01-01", "origin_price": 100, "horizon": 5,
                "direction": "increase", "lower": 101, "upper": 110,
                "confidence": "low", "invalidation": 95,
            }]), encoding="utf-8")
            prices = root / "prices.csv"
            prices.write_text("date,coin,close\n2026-01-06,bitcoin,106\n", encoding="utf-8")
            report = measure_quality(runs, prices, date(2026, 1, 2))
            self.assertEqual(report["status_counts"], {"pending": 1})
            self.assertEqual(report["metrics"], [])

    def test_collector_ignores_staging_targets(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            run = root / "runs" / "staging-one"
            run.mkdir(parents=True)
            (run / "forecasts.json").write_text(json.dumps([{
                "job_id": "staging-one", "coin": "bitcoin", "issued_at": "2026-01-01T12:00:00Z",
                "origin_date": "2026-01-01", "origin_price": 100, "horizon": 5,
                "direction": "increase", "lower": 101, "upper": 110,
                "confidence": "low", "invalidation": 95,
            }]), encoding="utf-8")
            client = FakeClient()
            self.assertEqual(collect_due_outcomes(root / "runs", root / "prices.csv", date(2026, 1, 8), client), 0)
            self.assertEqual(client.calls, 0)

    def test_existing_close_gets_source_only_when_values_match(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            prices = root / "prices.csv"
            prices.write_text("date,coin,close\n2026-01-01,bitcoin,100\n", encoding="utf-8")
            self.assertEqual(collect_due_outcomes(root / "runs", prices,
                                                   date(2026, 1, 3), FakeClient()), 0)
            with prices.open(newline="", encoding="utf-8") as handle:
                row = next(csv.DictReader(handle))
            self.assertEqual(float(row["close"]), 100.0)
            self.assertTrue(row["source_sha256"])

            prices.write_text("date,coin,close\n2026-01-01,bitcoin,101\n", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "differs from frozen close"):
                collect_due_outcomes(root / "runs", prices, date(2026, 1, 3), FakeClient())
