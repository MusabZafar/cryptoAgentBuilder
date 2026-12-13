"""Score archived runs or forecast CSV: python evaluate.py data/runs prices.csv"""
import json
import argparse
from pathlib import Path

from domain.evaluation import evaluate

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("forecasts", type=Path)
    parser.add_argument("prices", type=Path)
    parser.add_argument("--include-staging", action="store_true", help="Include staging research runs")
    parser.add_argument("--all-runs", action="store_true", help="Count repeated same-day runs separately")
    args = parser.parse_args()
    print(json.dumps(evaluate(args.forecasts, args.prices,
                              include_staging=args.include_staging, all_runs=args.all_runs), indent=2))
