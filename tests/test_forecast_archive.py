import json
import hashlib
import tempfile
import unittest
from datetime import date
from pathlib import Path

from domain.forecast import parse_forecast_rows
from infrastructure.crew.guardrails import validate_prediction_output, validate_report_consistency
from infrastructure.report_repository import FileReportRepository
from infrastructure.experiment import experiment_fingerprint
from domain.quality import archive_experiment


PREDICTION = (
    "5-Day: Increase $100-$105, confidence Low, invalidation below $95.\n"
    "10-Day: Increase $100-$110, confidence Medium, invalidation below $94.\n"
    "1-Month: Decrease $80-$100, confidence Low, invalidation above $110.\n"
    "Not financial advice."
)


class ForecastArchiveTests(unittest.TestCase):
    def test_heading_mentions_do_not_duplicate_forecast_rows(self):
        records = parse_forecast_rows("## 5-Day Outlook\n" + PREDICTION,
                                      job_id="j", coin="btc", issued_at="2026-01-01T00:00:00Z",
                                      origin_date="2026-01-01", origin_price=100)
        self.assertEqual(len(records), 3)

    def test_new_probability_requirement_preserves_legacy_rows(self):
        legacy = parse_forecast_rows(PREDICTION, job_id="j", coin="btc",
                                     issued_at="2026-01-01T00:00:00Z",
                                     origin_date="2026-01-01", origin_price=100)
        self.assertTrue(all(row.p_increase is None for row in legacy))
        valid, _ = validate_prediction_output(PREDICTION, 100, require_probability=True)
        self.assertFalse(valid)
        with_probabilities = PREDICTION.replace("invalidation below $95.",
                                                "invalidation below $95, P(Increase): 60%.")
        with_probabilities = with_probabilities.replace("invalidation below $94.",
                                                        "invalidation below $94, P(Increase): 55%.")
        with_probabilities = with_probabilities.replace("invalidation above $110.",
                                                        "invalidation above $110, P(Increase): 40%.")
        valid, _ = validate_prediction_output(with_probabilities, 100, require_probability=True)
        self.assertTrue(valid)
        report = with_probabilities.replace("5-Day:", "5-Day 2026-01-06:").replace(
            "10-Day:", "10-Day 2026-01-11:").replace("1-Month:", "1-Month 2026-01-31:")
        validate_report_consistency(with_probabilities, report, date(2026, 1, 1))
        with self.assertRaisesRegex(ValueError, "increase probability"):
            validate_report_consistency(with_probabilities,
                                        report.replace("P(Increase): 60%", "P(Increase): 61%"),
                                        date(2026, 1, 1))
    def test_latest_report_keeps_coin_identity(self):
        with tempfile.TemporaryDirectory() as temp:
            repo = FileReportRepository(Path(temp) / "latest.md")
            saved = repo.write_latest("# ETH report", coin_id="ethereum", job_id="job1")
            self.assertEqual(saved.coin_id, "ethereum")
            self.assertEqual(repo.read_latest().job_id, "job1")
            (Path(temp) / "latest.md.json").write_text("invalid json", encoding="utf-8")
            self.assertIsNone(repo.read_latest().coin_id)

    def test_parse_rejects_duplicate_horizon(self):
        with self.assertRaises(ValueError):
            parse_forecast_rows(PREDICTION + "\n5-Day: Increase $100-$110, confidence Low, invalidation below $90.",
                                job_id="j", coin="btc", issued_at="2026-01-01T00:00:00Z",
                                origin_date="2026-01-01", origin_price=100)

    def test_archive_rejects_direction_inconsistent_with_range(self):
        with tempfile.TemporaryDirectory() as temp:
            repo = FileReportRepository(Path(temp) / "latest.md")
            snapshot = {"observed_at": "2026-01-01T00:00:00Z", "snapshot": {
                "coin": {"id": "btc", "price": 100}, "chart": [],
            }}
            contradictory = PREDICTION.replace("5-Day: Increase $100-$105", "5-Day: Increase $80-$90")
            with self.assertRaisesRegex(ValueError, "direction, range, and invalidation disagree"):
                repo.write_run("bad-geometry", "btc", "report", {
                    "prediction": contradictory, "_market_snapshot": json.dumps(snapshot),
                })
            self.assertFalse((Path(temp) / "data" / "runs" / "bad-geometry").exists())

    def test_run_archive_contains_typed_forecasts_and_snapshot(self):
        with tempfile.TemporaryDirectory() as temp:
            repo = FileReportRepository(Path(temp) / "latest.md")
            snapshot = {"observed_at": "2026-01-01T00:00:00Z", "snapshot": {
                "coin": {"id": "btc", "price": 100}, "chart": [{"date": "2026-01-01", "price": 100}],
            }, "experiment": experiment_fingerprint("model-a", "prompt-v1")}
            repo.write_run("job1", "btc", "report", {
                "prediction": PREDICTION, "_market_snapshot": json.dumps(snapshot),
                "_prediction_issued_at": "2026-01-01T00:01:00Z",
            })
            run = Path(temp) / "data" / "runs" / "job1"
            records = json.loads((run / "forecasts.json").read_text(encoding="utf-8"))
            self.assertEqual([r["horizon"] for r in records], [5, 10, 30])
            self.assertEqual(records[0]["coin"], "btc")
            self.assertEqual(records[0]["issued_at"], "2026-01-01T00:01:00Z")
            manifest = json.loads((run / "manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(manifest["report_sha256"], hashlib.sha256((run / "report.md").read_bytes()).hexdigest())
            self.assertEqual(archive_experiment(Path(temp) / "data" / "runs", "job1"),
                             (snapshot["experiment"]["experiment_id"], True))
            self.assertEqual(set(manifest["file_sha256"]), {"report.md", "stage-outputs.json", "forecasts.json", "market-snapshot.json"})
            self.assertEqual(repo.read_run("job1"), "report")
            (run / "forecasts.json").write_text("[]", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "checksum mismatch"):
                repo.read_run("job1")

    def test_invalid_prediction_leaves_no_partial_run(self):
        with tempfile.TemporaryDirectory() as temp:
            repo = FileReportRepository(Path(temp) / "latest.md")
            snapshot = {"observed_at": "2026-01-01T00:00:00Z", "snapshot": {
                "coin": {"id": "btc", "price": 100}, "chart": [{"date": "2026-01-01", "price": 100}],
            }}
            with self.assertRaises(ValueError):
                repo.write_run("bad", "btc", "report", {
                    "prediction": "invalid", "_market_snapshot": json.dumps(snapshot),
                })
            self.assertFalse((Path(temp) / "data" / "runs" / "bad").exists())

    def test_pinned_forecast_rejects_cross_midnight_issue(self):
        with tempfile.TemporaryDirectory() as temp:
            repo = FileReportRepository(Path(temp) / "latest.md")
            evidence = {"observed_at": "2026-01-01T23:59:00Z", "snapshot": {
                "coin": {"id": "btc", "price": 100}, "chart": [],
            }, "experiment": experiment_fingerprint("model-a", "prompt-v1")}
            with self.assertRaisesRegex(ValueError, "after the UTC origin date"):
                repo.write_run("late", "btc", "report", {
                    "prediction": PREDICTION, "_market_snapshot": json.dumps(evidence),
                    "_prediction_issued_at": "2026-01-02T00:01:00Z",
                })
