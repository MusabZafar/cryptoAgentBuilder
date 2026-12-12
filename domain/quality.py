"""Ex ante archive checks and out-of-sample forecast readiness."""
from __future__ import annotations

import csv
import hashlib
import json
import re
from collections import Counter
from collections import defaultdict
from datetime import date, timedelta
from pathlib import Path

from domain.evaluation import evaluate
from domain.baseline import BaselineForecast, build_baseline
from domain.forecast import ForecastRecord
from domain.forecast_skill import paired_skill_diagnostic
from domain.models import MarketSnapshot
from domain.quant import completed_closes_from_midnight_samples
from domain.signal_simulation import simulate_long_cash
from infrastructure.paper_ledger import PaperLedger


def verify_archive_files(run_dir: Path, manifest: dict) -> None:
    """Verify every file declared by a modern run before using its evidence."""
    allowed = {"report.md", "forecasts.json", "baseline-forecasts.json",
               "market-snapshot.json", "stage-outputs.json"}
    hashes = manifest.get("file_sha256")
    if hashes is None:
        return
    if not isinstance(hashes, dict):
        raise ValueError(f"Invalid archive checksums: {run_dir}")
    for name, expected in hashes.items():
        if name not in allowed or not isinstance(expected, str):
            raise ValueError(f"Invalid archived file declaration: {run_dir}")
        path = run_dir / name
        if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != expected:
            raise ValueError(f"Archived {name} checksum mismatch: {path}")


def archive_run_kind(runs_dir: Path, job_id: str) -> str:
    manifest_path = runs_dir / job_id / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8")) if manifest_path.exists() else {}
    kind = manifest.get("run_kind", "staging" if job_id.startswith("staging-") else "production")
    if kind not in {"staging", "production"}:
        raise ValueError(f"Invalid archived run kind: {job_id}")
    return kind


def archive_experiment(runs_dir: Path, job_id: str) -> tuple[str, bool]:
    manifest_path = runs_dir / job_id / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8")) if manifest_path.exists() else {}
    experiment = manifest.get("experiment") or {}
    if experiment.get("experiment_id"):
        evidence = json.loads((runs_dir / job_id / "market-snapshot.json").read_text(encoding="utf-8"))
        if evidence.get("experiment") != experiment:
            raise ValueError(f"Archived experiment definition mismatch: {job_id}")
        return experiment["experiment_id"], True
    legacy = (manifest.get("analysis_model"), manifest.get("prompt_version"),
              manifest.get("baseline_method"))
    return "legacy-unpinned:" + hashlib.sha256(json.dumps(legacy).encode()).hexdigest()[:16], False


def load_archived_forecasts(runs_dir: Path) -> list[ForecastRecord]:
    records: list[ForecastRecord] = []
    seen: set[tuple[str, int]] = set()
    for path in sorted(runs_dir.glob("*/forecasts.json")):
        raw = path.read_bytes()
        manifest_path = path.parent / "manifest.json"
        if manifest_path.exists():
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            verify_archive_files(path.parent, manifest)
            report_path = path.parent / "report.md"
            if manifest.get("report_sha256") and (
                not report_path.exists()
                or hashlib.sha256(report_path.read_bytes()).hexdigest() != manifest["report_sha256"]
            ):
                raise ValueError(f"Archived report checksum mismatch: {path}")
            hashes = manifest.get("file_sha256")
            if hashes is not None and hashlib.sha256(raw).hexdigest() != hashes.get("forecasts.json"):
                raise ValueError(f"Archived forecast checksum mismatch: {path}")
        for item in json.loads(raw):
            record = ForecastRecord.model_validate(item)
            if record.job_id != path.parent.name or record.issued_at.date().isoformat() != record.origin_date:
                raise ValueError(f"Forecast identity or issue date mismatch: {path}")
            key = (record.job_id, record.horizon)
            if key in seen:
                raise ValueError(f"Duplicate archived forecast horizon: {path}")
            seen.add(key)
            records.append(record)
    return records


def load_outcomes(prices_csv: Path) -> dict[tuple[str, date], float]:
    if not prices_csv.exists():
        return {}
    outcomes: dict[tuple[str, date], float] = {}
    verified_sources: dict[str, tuple[str, dict[date, float]]] = {}
    with prices_csv.open(newline="", encoding="utf-8") as handle:
        for row in csv.DictReader(handle):
            key = (row["coin"], date.fromisoformat(row["date"]))
            value = float(row["close"])
            if key in outcomes or not 0 < value < float("inf"):
                raise ValueError(f"Duplicate or invalid outcome for {key}")
            digest = row.get("source_sha256")
            if digest:
                if not re.fullmatch(r"[0-9a-f]{64}", digest):
                    raise ValueError(f"Invalid outcome source checksum for {key}")
                if digest not in verified_sources:
                    path = prices_csv.parent / "outcome-sources" / f"{digest}.json"
                    raw = path.read_bytes()
                    if hashlib.sha256(raw).hexdigest() != digest:
                        raise ValueError(f"Outcome source checksum mismatch: {path}")
                    source = json.loads(raw)
                    retrieved = date.fromisoformat(source["retrieved_at_utc"][:10])
                    source_closes = {
                        date.fromisoformat(point.date): point.price
                        for point in completed_closes_from_midnight_samples(source["prices"], retrieved)
                    }
                    verified_sources[digest] = source["coin"], source_closes
                source_coin, source_closes = verified_sources[digest]
                if source_coin != key[0] or source_closes.get(key[1]) != value:
                    raise ValueError(f"Outcome differs from archived source for {key}")
            outcomes[key] = value
    return outcomes


def load_archived_baselines(runs_dir: Path, include_staging: bool = True) -> list[BaselineForecast]:
    baselines: list[BaselineForecast] = []
    for path in sorted(runs_dir.glob("*/baseline-forecasts.json")):
        manifest_path = path.parent / "manifest.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        verify_archive_files(path.parent, manifest)
        run_kind = archive_run_kind(runs_dir, path.parent.name)
        if run_kind == "staging" and not include_staging:
            continue
        expected = manifest.get("file_sha256", {}).get(path.name)
        if not expected or hashlib.sha256(path.read_bytes()).hexdigest() != expected:
            raise ValueError(f"Archived baseline checksum mismatch: {path}")
        rows = [BaselineForecast.model_validate(item) for item in json.loads(path.read_text(encoding="utf-8"))]
        if len(rows) != 3 or {row.horizon for row in rows} != {5, 10, 30}:
            raise ValueError(f"Archived baseline horizons are incomplete: {path}")
        evidence = json.loads((path.parent / "market-snapshot.json").read_text(encoding="utf-8"))
        snapshot = MarketSnapshot.model_validate(evidence["snapshot"])
        recomputed = build_baseline(snapshot, rows[0].issued_at, method=rows[0].method)
        if [row.model_dump(mode="json") for row in rows] != [row.model_dump(mode="json") for row in recomputed]:
            raise ValueError(f"Archived baseline differs from its source closes: {path}")
        baselines.extend(rows)
    return baselines


def first_production_forecasts(records: list[ForecastRecord], runs_dir: Path) -> list[ForecastRecord]:
    """Freeze one issue per coin, UTC origin date, and horizon for prospective scoring."""
    first: dict[tuple[str, str, int], ForecastRecord] = {}
    for record in records:
        if archive_run_kind(runs_dir, record.job_id) != "production":
            continue
        key = (record.coin, record.origin_date, record.horizon)
        previous = first.get(key)
        if previous is None or (record.issued_at, record.job_id) < (previous.issued_at, previous.job_id):
            first[key] = record
    return list(first.values())


def measure_quality(runs_dir: Path, prices_csv: Path, today_utc: date) -> dict:
    records = load_archived_forecasts(runs_dir)
    all_baselines = load_archived_baselines(runs_dir)
    baselines = load_archived_baselines(runs_dir, include_staging=False)
    selected_records = first_production_forecasts(records, runs_dir)
    experiments = {record.job_id: archive_experiment(runs_dir, record.job_id)
                   for record in selected_records}
    pinned_forecasts = sum(experiments[record.job_id][1] for record in selected_records)
    baseline_by_job: dict[tuple[str, int], BaselineForecast] = {}
    for path in runs_dir.glob("*/baseline-forecasts.json"):
        if archive_run_kind(runs_dir, path.parent.name) != "production":
            continue
        for item in json.loads(path.read_text(encoding="utf-8")):
            row = BaselineForecast.model_validate(item)
            baseline_by_job[(path.parent.name, row.horizon)] = row
    outcomes = load_outcomes(prices_csv)
    unverified_outcome_sources = 0
    if prices_csv.exists():
        with prices_csv.open(newline="", encoding="utf-8") as handle:
            unverified_outcome_sources = sum(
                not row.get("source_sha256") for row in csv.DictReader(handle)
            )
    statuses = Counter()
    horizons: dict[int, Counter] = {}
    checks = Counter()
    run_kinds = Counter()
    production_statuses = Counter()
    details = []
    for record in records:
        run_kind = archive_run_kind(runs_dir, record.job_id)
        run_kinds[run_kind] += 1
        target = date.fromisoformat(record.origin_date) + timedelta(days=record.horizon)
        key = (record.coin, target)
        status = "pending" if target >= today_utc else "scored" if key in outcomes else "missing_outcome"
        statuses[status] += 1
        if run_kind == "production":
            production_statuses[status] += 1
        horizons.setdefault(record.horizon, Counter())[status] += 1
        midpoint = (record.lower + record.upper) / 2
        center_change_pct = (midpoint / record.origin_price - 1) * 100
        direction_ok = (center_change_pct > 0) if record.direction == "increase" else (center_change_pct < 0)
        invalidation_ok = (record.invalidation < record.origin_price) if record.direction == "increase" else (record.invalidation > record.origin_price)
        checks["direction_center_mismatch"] += not direction_ok
        checks["invalidation_side_mismatch"] += not invalidation_ok
        details.append({
            "job_id": record.job_id, "run_kind": run_kind,
            "coin": record.coin, "origin_date": record.origin_date,
            "target_date": target.isoformat(), "horizon": record.horizon, "status": status,
            "band_width_pct_of_origin": (record.upper - record.lower) / record.origin_price * 100,
            "center_change_pct": center_change_pct, "confidence": record.confidence,
            "direction_center_consistent": direction_ok, "invalidation_side_consistent": invalidation_ok,
        })
    metrics = evaluate(runs_dir, prices_csv, as_of_utc=today_utc) if outcomes else []
    baseline_groups: dict[tuple[str, int], list[tuple[float, bool]]] = defaultdict(list)
    paired_groups: dict[tuple[str, int], list[tuple[float, float, bool, bool]]] = defaultdict(list)
    skill_observations: dict[tuple[str, int, str], list[tuple[date, float, float]]] = defaultdict(list)
    probability_observations: dict[tuple[str, int, str], list[tuple[float, bool]]] = defaultdict(list)
    for record in selected_records:
        target = date.fromisoformat(record.origin_date) + timedelta(days=record.horizon)
        actual = outcomes.get((record.coin, target)) if target < today_utc else None
        baseline = baseline_by_job.get((record.job_id, record.horizon))
        if actual is None or baseline is None:
            continue
        baseline_error = abs(baseline.point - actual) / actual
        agent_error = abs((record.lower + record.upper) / 2 - actual) / actual
        baseline_groups[(record.coin, record.horizon)].append(
            (baseline_error, baseline.lower <= actual <= baseline.upper)
        )
        paired_groups[(record.coin, record.horizon)].append((
            agent_error, baseline_error, agent_error < baseline_error,
            record.lower <= actual <= record.upper,
        ))
        experiment_id, _ = experiments[record.job_id]
        skill_observations[(record.coin, record.horizon, experiment_id)].append((
            date.fromisoformat(record.origin_date), agent_error, baseline_error,
        ))
        if record.p_increase is not None:
            probability_observations[(record.coin, record.horizon, experiment_id)].append(
                (record.p_increase, actual > record.origin_price)
            )
    baseline_metrics = [
        {"coin": coin, "horizon": horizon, "n": len(values),
         "point_mape": sum(item[0] for item in values) / len(values),
         "range_coverage": sum(item[1] for item in values) / len(values),
         "nominal_coverage": 0.6826894921370859}
        for (coin, horizon), values in sorted(baseline_groups.items())
    ]
    paired_metrics = [
        {"coin": coin, "horizon": horizon, "n": len(values),
         "agent_midpoint_mape": sum(item[0] for item in values) / len(values),
         "benchmark_point_mape": sum(item[1] for item in values) / len(values),
         "mean_paired_mape_difference": sum(item[0] - item[1] for item in values) / len(values),
         "agent_lower_error_fraction": sum(item[2] for item in values) / len(values),
         "agent_range_coverage": sum(item[3] for item in values) / len(values)}
        for (coin, horizon), values in sorted(paired_groups.items())
    ]
    family_tests = 3 * len({(record.coin, experiments[record.job_id][0])
                            for record in selected_records})
    skill_diagnostics = []
    for (coin, horizon, experiment_id), values in sorted(skill_observations.items()):
        diagnostic = paired_skill_diagnostic(values, horizon, family_tests=family_tests)
        pinned = not experiment_id.startswith("legacy-unpinned:")
        diagnostic["diagnostic_pass"] = diagnostic["diagnostic_pass"] and pinned
        skill_diagnostics.append({"coin": coin, "experiment_id": experiment_id,
                                  "provenance_pinned": pinned, **diagnostic})
    probability_metrics = [
        {"coin": coin, "horizon": horizon, "experiment_id": experiment_id,
         "n": len(values),
         "brier_score": sum((prob - int(event)) ** 2 for prob, event in values) / len(values),
         "flat_probability_brier": sum((0.5 - int(event)) ** 2 for _, event in values) / len(values),
         "mean_predicted_increase": sum(prob for prob, _ in values) / len(values),
         "observed_increase_frequency": sum(event for _, event in values) / len(values)}
        for (coin, horizon, experiment_id), values in sorted(probability_observations.items())
    ]
    legacy_archives = sum(
        1 for path in runs_dir.glob("*/forecasts.json")
        if not (path.parent / "manifest.json").exists()
        or "file_sha256" not in json.loads((path.parent / "manifest.json").read_text(encoding="utf-8"))
    )
    scored_production = sum(
        date.fromisoformat(record.origin_date) + timedelta(days=record.horizon) < today_utc
        and (record.coin, date.fromisoformat(record.origin_date)
             + timedelta(days=record.horizon)) in outcomes
        for record in selected_records
    )
    paper_path = prices_csv.parent / "paper.sqlite3"
    paper_status = {"intents": 0, "fills": 0, "unverified_external_receipts": 0,
                    "source_authenticity": "no_paper_fill_source", "open_intents": 0,
                    "realized_net_pnl_usd": None, "adverse_execution_shortfall_bps": None,
                    "closed_jobs": 0}
    if paper_path.exists():
        ledger = PaperLedger(paper_path)
        try:
            paper_status = ledger.report()
        finally:
            ledger.close()
    release_reasons = []
    if scored_production == 0:
        release_reasons.append("No matured production forecasts have observed target closes")
    else:
        release_reasons.append("Prospective performance requires sufficient independent outcomes across horizons and regimes")
    release_reasons.extend([
        "New agent probabilities are uncalibrated until independently scored and calibrated",
        "Paper order intents have risk checks but no authenticated exchange execution adapter",
        "Trading performance after observed fees, spread, slippage, and failed fills has not been measured",
    ])
    if pinned_forecasts == 0:
        release_reasons.append("No production forecasts have a frozen experiment fingerprint")
    if paper_status["fills"] == 0:
        release_reasons.append("No forward paper order fills have been recorded")
    if unverified_outcome_sources:
        release_reasons.append(f"{unverified_outcome_sources} observed closes lack archived source evidence")
    return {
        "as_of_utc": today_utc.isoformat(), "total_forecasts": len(records),
        "forecast_counts_by_run_kind": dict(run_kinds),
        "status_counts": dict(statuses),
        "production_status_counts": dict(production_statuses),
        "by_horizon": {str(h): dict(counts) for h, counts in sorted(horizons.items())},
        "ex_ante_checks": dict(checks), "metrics": metrics, "forecasts": details,
        "baseline_forecast_count": len(all_baselines), "production_baseline_count": len(baselines),
        "baseline_metrics": baseline_metrics,
        "paired_metrics": paired_metrics,
        "skill_diagnostics": skill_diagnostics,
        "probability_metrics": probability_metrics,
        "signal_simulation": simulate_long_cash(selected_records, outcomes, today_utc),
        "unique_production_forecast_count": len(selected_records),
        "pinned_production_forecast_count": pinned_forecasts,
        "paper_execution": paper_status,
        "scoring_policy": "production_only_first_issued_per_coin_origin_date_horizon",
        "legacy_archives_without_forecast_checksum": legacy_archives,
        "observed_closes_without_source_checksum": unverified_outcome_sources,
        "calibration_status": "insufficient_scored_probabilities" if not probability_metrics else
                              "descriptive_only_requires_independent_calibration_sample",
        "release_gate": {
            "investment_validated": False,
            "automated_trading_validated": False,
            "scored_production_forecasts": scored_production,
            "reasons": release_reasons,
        },
    }
