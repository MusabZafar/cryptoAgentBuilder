"""Fetch and archive a historical Bitcoin benchmark diagnostic."""
from __future__ import annotations

import argparse
import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path

from domain.historical_benchmark import backtest_random_walk
from domain.quant import completed_closes_from_midnight_samples
from infrastructure.coingecko_client import CoinGeckoClient
from infrastructure.settings import CRYPTO_DIR, load_settings


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, help="Previously saved CoinGecko price response")
    parser.add_argument("--output", type=Path, default=CRYPTO_DIR / "data" / "backtests")
    args = parser.parse_args()
    now = datetime.now(timezone.utc)
    if args.input:
        raw = args.input.read_bytes()
        source = json.loads(raw)
    else:
        settings = load_settings()
        prices, _ = CoinGeckoClient(api_key=settings.coingecko_api_key).get_market_chart("bitcoin", 365)
        source = {"coin": "bitcoin", "currency": "usd", "days": 365,
                  "retrieved_at_utc": now.isoformat(), "prices": prices}
        raw = (json.dumps(source, indent=2) + "\n").encode("utf-8")
    if source.get("coin") != "bitcoin" or source.get("currency") != "usd":
        raise ValueError("Only archived Bitcoin/USD price data are supported")
    closes = completed_closes_from_midnight_samples(source["prices"], now.date())
    report = backtest_random_walk(closes)
    report["source_sha256"] = hashlib.sha256(raw).hexdigest()
    report["generated_at_utc"] = now.isoformat()
    report["source_note"] = "CoinGecko midnight samples treated as preceding UTC closes"
    destination = args.output / f"bitcoin-{report['source_sha256'][:16]}"
    destination.mkdir(parents=True, exist_ok=True)
    source_path = destination / "source.json"
    report_path = destination / "report.json"
    if source_path.exists() and source_path.read_bytes() != raw:
        raise ValueError("Existing source archive differs")
    if not source_path.exists():
        source_path.write_bytes(raw)
    report_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"report": str(report_path), "results": report["results"]}, indent=2))


if __name__ == "__main__":
    main()
