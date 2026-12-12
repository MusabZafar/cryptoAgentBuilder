import tempfile
import unittest
import json
import hashlib
from pathlib import Path

from domain.evaluation import evaluate


class EvaluationTests(unittest.TestCase):
    def test_tampered_archived_forecast_is_rejected(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            run = root / "runs" / "abc"
            run.mkdir(parents=True)
            forecast = run / "forecasts.json"
            forecast.write_text("[]", encoding="utf-8")
            (run / "manifest.json").write_text(json.dumps({"file_sha256": {
                "forecasts.json": hashlib.sha256(forecast.read_bytes()).hexdigest(),
            }}), encoding="utf-8")
            forecast.write_text('[{"tampered": true}]', encoding="utf-8")
            prices = root / "prices.csv"
            prices.write_text("date,coin,close\n", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "checksum mismatch"):
                evaluate(root / "runs", prices)

    def test_walk_forward_exact_target_and_flat_baseline(self):
        with tempfile.TemporaryDirectory() as temp:
            prices = Path(temp) / "prices.csv"
            forecasts = Path(temp) / "forecasts.csv"
            prices.write_text("date,coin,close\n2026-01-01,btc,100\n2026-01-06,btc,110\n", encoding="utf-8")
            forecasts.write_text("date,coin,horizon,direction,lower,upper,origin_price\n2026-01-01,btc,5,increase,105,115,100\n", encoding="utf-8")
            result = evaluate(forecasts, prices)[0]
            self.assertEqual(result["directional_accuracy"], 1)
            self.assertEqual(result["range_coverage"], 1)
            self.assertLess(result["forecast_mape"], result["flat_baseline_mape"])

    def test_archived_forecasts_are_scored_without_manual_csv(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            run = root / "runs" / "abc"
            run.mkdir(parents=True)
            (run / "forecasts.json").write_text(json.dumps([{
                "origin_date": "2026-01-01", "coin": "btc", "horizon": 5,
                "direction": "increase", "lower": 105, "upper": 115, "origin_price": 100,
            }]), encoding="utf-8")
            prices = root / "prices.csv"
            prices.write_text("date,coin,close\n2026-01-01,btc,100\n2026-01-06,btc,110\n", encoding="utf-8")
            self.assertEqual(evaluate(root / "runs", prices)[0]["n"], 1)

    def test_multiple_archived_runs_on_same_date_are_distinct(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            for job_id in ("a", "b"):
                run = root / "runs" / job_id
                run.mkdir(parents=True)
                (run / "forecasts.json").write_text(json.dumps([{
                    "job_id": job_id, "origin_date": "2026-01-01", "coin": "btc",
                    "horizon": 5, "direction": "increase", "lower": 105,
                    "upper": 115, "origin_price": 100,
                }]), encoding="utf-8")
            prices = root / "prices.csv"
            prices.write_text("date,coin,close\n2026-01-06,btc,110\n", encoding="utf-8")
            self.assertEqual(evaluate(root / "runs", prices)[0]["n"], 1)
            self.assertEqual(evaluate(root / "runs", prices, all_runs=True)[0]["n"], 2)

    def test_staging_archives_are_excluded_from_production_metrics(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            run = root / "runs" / "staging-one"
            run.mkdir(parents=True)
            (run / "forecasts.json").write_text(json.dumps([{
                "job_id": "staging-one", "origin_date": "2026-01-01", "coin": "btc",
                "horizon": 5, "direction": "increase", "lower": 105,
                "upper": 115, "origin_price": 100,
            }]), encoding="utf-8")
            prices = root / "prices.csv"
            prices.write_text("date,coin,close\n2026-01-06,btc,110\n", encoding="utf-8")
            self.assertEqual(evaluate(root / "runs", prices), [])
            self.assertEqual(evaluate(root / "runs", prices, include_staging=True)[0]["n"], 1)

    def test_invalid_or_duplicate_prices_fail_closed(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            forecasts = root / "forecasts.csv"
            forecasts.write_text("date,coin,horizon,direction,lower,upper,origin_price\n2026-01-01,btc,5,increase,105,115,100\n", encoding="utf-8")
            prices = root / "prices.csv"
            prices.write_text("date,coin,close\n2026-01-01,btc,100\n2026-01-06,btc,0\n", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "Invalid close"):
                evaluate(forecasts, prices)
            prices.write_text("date,coin,close\n2026-01-01,btc,100\n2026-01-01,btc,101\n", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "Duplicate close"):
                evaluate(forecasts, prices)
