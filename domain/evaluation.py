"""Walk-forward scoring of archived forecasts against later observed closes."""
from __future__ import annotations

import csv
import hashlib
import json
import math
from collections import defaultdict
from datetime import date, timedelta
from pathlib import Path

HORIZONS = (5, 10, 30)


def evaluate(forecasts: Path, prices: Path, as_of_utc: date | None = None,
             include_staging: bool = False, all_runs: bool = False) -> list[dict]:
    """CSV columns: forecast date,coin,horizon,direction,lower,upper,origin_price;
    prices date,coin,close. Missing exact target dates are excluded, never filled forward.
    """
    closes = {}
    with prices.open(newline="", encoding="utf-8") as handle:
        for row in csv.DictReader(handle):
            key = (row["coin"], date.fromisoformat(row["date"]))
            value = float(row["close"])
            if not math.isfinite(value) or value <= 0:
                raise ValueError(f"Invalid close for {key[0]} on {key[1]}")
            if key in closes:
                raise ValueError(f"Duplicate close for {key[0]} on {key[1]}")
            closes[key] = value
    groups: dict[tuple[str, int], list[tuple[bool, bool, float, float]]] = defaultdict(list)
    if forecasts.is_dir():
        archived = True
        rows = []
        first_by_origin: dict[tuple[str, str, int], dict] = {}
        seen_run_horizons: set[tuple[str, int]] = set()
        for path in sorted(forecasts.glob("*/forecasts.json")):
            manifest_path = path.parent / "manifest.json"
            run_kind = "staging" if path.parent.name.startswith("staging-") else "production"
            if manifest_path.exists():
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
                run_kind = manifest.get("run_kind", run_kind)
                file_hashes = manifest.get("file_sha256")
                if file_hashes is not None:
                    expected = file_hashes.get("forecasts.json")
                    if not expected or hashlib.sha256(path.read_bytes()).hexdigest() != expected:
                        raise ValueError(f"Archived forecast checksum mismatch: {path}")
            if run_kind == "staging" and not include_staging:
                continue
            for row in json.loads(path.read_text(encoding="utf-8")):
                run_key = (row.get("job_id", path.parent.name), int(row["horizon"]))
                if run_key in seen_run_horizons:
                    raise ValueError(f"Duplicate horizon in archived run: {path}")
                seen_run_horizons.add(run_key)
                if all_runs:
                    rows.append(row)
                    continue
                key = (row["coin"], row.get("origin_date", row.get("date")), int(row["horizon"]))
                previous = first_by_origin.get(key)
                if previous is None or (row.get("issued_at", ""), run_key[0]) < (
                    previous.get("issued_at", ""), previous.get("job_id", "")
                ):
                    first_by_origin[key] = row
        if not all_runs:
            rows = list(first_by_origin.values())
    else:
        archived = False
        with forecasts.open(newline="", encoding="utf-8") as handle:
            rows = list(csv.DictReader(handle))
    seen_forecasts = set()
    for row in rows:
            coin = row["coin"]
            origin = date.fromisoformat(row.get("origin_date", row.get("date")))
            horizon = int(row["horizon"])
            key = (row.get("job_id") if archived else None, coin, origin, horizon)
            if key in seen_forecasts:
                raise ValueError(f"Duplicate forecast for {coin} on {origin} at {horizon} days")
            seen_forecasts.add(key)
            if horizon not in HORIZONS:
                raise ValueError(f"Unsupported horizon: {horizon}")
            start = float(row["origin_price"])
            lower, upper = float(row["lower"]), float(row["upper"])
            direction = row["direction"].lower()
            if direction not in ("increase", "decrease") or not all(math.isfinite(x) and x > 0 for x in (start, lower, upper)) or lower > upper:
                raise ValueError(f"Invalid forecast for {coin} on {origin}")
            observed_origin = closes.get((coin, origin))
            if not archived and (observed_origin is None or not math.isclose(start, observed_origin, rel_tol=0.01)):
                raise ValueError(f"Origin price is missing or differs from observed close for {coin} on {origin}")
            target = origin + timedelta(days=horizon)
            if as_of_utc is not None and target >= as_of_utc:
                continue
            actual = closes.get((coin, target))
            if actual is None:
                continue
            midpoint = (lower + upper) / 2
            groups[(coin, horizon)].append((
                (actual > start) if direction == "increase" else (actual < start),
                lower <= actual <= upper,
                abs(midpoint - actual) / actual,
                abs(start - actual) / actual,
            ))
    return [{
        "coin": coin, "horizon": horizon, "n": len(rows),
        "directional_accuracy": sum(r[0] for r in rows) / len(rows),
        "range_coverage": sum(r[1] for r in rows) / len(rows),
        "forecast_mape": sum(r[2] for r in rows) / len(rows),
        "flat_baseline_mape": sum(r[3] for r in rows) / len(rows),
    } for (coin, horizon), rows in sorted(groups.items())]
