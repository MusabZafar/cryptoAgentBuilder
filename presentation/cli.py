"""Command-line entrypoint for the 5-agent crypto analysis crew."""
from __future__ import annotations

import logging
import sys

from domain.models import CoinQuery
from presentation.container import build_container


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s - %(message)s",
    )
    container = build_container()
    missing = container.settings.missing_analysis_keys()
    if missing:
        raise SystemExit(f"Missing required keys in .env: {', '.join(missing)}")

    args = argv if argv is not None else sys.argv[1:]
    raw_coin = " ".join(args).strip()
    if not raw_coin:
        raw_coin = input("Which crypto do you want to research? ").strip() or "bitcoin"

    coin = CoinQuery.parse(raw_coin).value
    report = container.crew_runner.run(coin)
    print("\n\n========== FINAL REPORT ==========\n")
    print(report)
    print(f"\nSaved to {container.settings.report_file}")
    return 0
