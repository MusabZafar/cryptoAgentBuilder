"""Report archived forecast quality; optionally collect matured outcomes from CoinGecko."""
from __future__ import annotations

import argparse
import json
from datetime import datetime, timezone
from pathlib import Path

from domain.quality import measure_quality
from infrastructure.coingecko_client import CoinGeckoClient
from infrastructure.outcomes import collect_due_outcomes
from infrastructure.settings import CRYPTO_DIR, load_settings


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runs", type=Path, default=CRYPTO_DIR / "data" / "runs")
    parser.add_argument("--outcomes", type=Path, default=CRYPTO_DIR / "data" / "outcomes.csv")
    parser.add_argument("--collect", action="store_true", help="Fetch and freeze matured UTC closes")
    parser.add_argument("--output", type=Path, help="Save the quality report as JSON")
    args = parser.parse_args()
    today_utc = datetime.now(timezone.utc).date()
    added = 0
    if args.collect:
        settings = load_settings()
        added = collect_due_outcomes(args.runs, args.outcomes, today_utc,
                                     CoinGeckoClient(api_key=settings.coingecko_api_key))
    result = measure_quality(args.runs, args.outcomes, today_utc)
    result["outcomes_added"] = added
    rendered = json.dumps(result, indent=2)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(rendered + "\n", encoding="utf-8")
    print(rendered)


if __name__ == "__main__":
    main()
