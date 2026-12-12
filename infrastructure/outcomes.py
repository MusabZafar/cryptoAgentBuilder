"""Freeze first observed CoinGecko UTC daily closes for matured forecast targets."""
from __future__ import annotations

import csv
import hashlib
import json
import os
import tempfile
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from domain.quality import archive_run_kind, load_archived_forecasts, load_outcomes
from domain.quant import completed_closes_from_midnight_samples
from infrastructure.coingecko_client import CoinGeckoClient


def collect_due_outcomes(runs_dir: Path, prices_csv: Path, today_utc: date,
                         client: CoinGeckoClient) -> int:
    existing = load_outcomes(prices_csv)
    previous: list[dict[str, str]] = []
    if prices_csv.exists():
        with prices_csv.open(newline="", encoding="utf-8") as handle:
            previous = list(csv.DictReader(handle))
    due: dict[str, set[date]] = defaultdict(set)
    for row in previous:
        close_date = date.fromisoformat(row["date"])
        if not row.get("source_sha256") and close_date < today_utc:
            due[row["coin"]].add(close_date)
    for record in load_archived_forecasts(runs_dir):
        if archive_run_kind(runs_dir, record.job_id) != "production":
            continue
        origin = date.fromisoformat(record.origin_date)
        # A prospective long/cash test enters only after the issue-day close is known.
        if record.horizon == 5 and origin < today_utc and (record.coin, origin) not in existing:
            due[record.coin].add(origin)
        target = date.fromisoformat(record.origin_date) + timedelta(days=record.horizon)
        if target < today_utc and (record.coin, target) not in existing:
            due[record.coin].add(target)
    additions: list[dict[str, str]] = []
    source_by_close: dict[tuple[str, date], str] = {}
    for coin, targets in sorted(due.items()):
        prices, _ = client.get_market_chart(coin, days=365)
        source = (json.dumps({"coin": coin, "retrieved_at_utc": datetime.now(timezone.utc).isoformat(),
                              "prices": prices}, separators=(",", ":")) + "\n").encode("utf-8")
        source_sha256 = hashlib.sha256(source).hexdigest()
        closes = {date.fromisoformat(point.date): point.price
                  for point in completed_closes_from_midnight_samples(prices, today_utc)}
        matched = targets & closes.keys()
        if matched:
            source_dir = prices_csv.parent / "outcome-sources"
            source_dir.mkdir(parents=True, exist_ok=True)
            source_path = source_dir / f"{source_sha256}.json"
            if source_path.exists() and source_path.read_bytes() != source:
                raise ValueError(f"Outcome source checksum collision: {source_path}")
            if not source_path.exists():
                source_path.write_bytes(source)
        for target in sorted(targets):
            if target in closes:
                source_by_close[(coin, target)] = source_sha256
                if (coin, target) in existing:
                    if existing[(coin, target)] != closes[target]:
                        raise ValueError(f"Archived outcome source differs from frozen close: {coin} {target}")
                    continue
                additions.append({
                    "date": target.isoformat(), "coin": coin, "close": repr(closes[target]),
                    "source": "coingecko_market_chart_utc_midnight",
                    "recorded_at": datetime.now(timezone.utc).isoformat(),
                    "source_sha256": source_sha256,
                })
    enriched = 0
    for row in previous:
        if not row.get("source_sha256"):
            digest = source_by_close.get((row["coin"], date.fromisoformat(row["date"])))
            if digest:
                row["source_sha256"] = digest
                enriched += 1
    if not additions and not enriched:
        return 0
    prices_csv.parent.mkdir(parents=True, exist_ok=True)
    staged = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", newline="", encoding="utf-8",
                                         dir=prices_csv.parent, delete=False) as handle:
            staged = handle.name
            writer = csv.DictWriter(handle, fieldnames=("date", "coin", "close", "source",
                                                        "recorded_at", "source_sha256"))
            writer.writeheader()
            writer.writerows(previous + additions)
        os.replace(staged, prices_csv)
    finally:
        if staged and os.path.exists(staged):
            os.remove(staged)
    return len(additions)
