"""Provider check; --live persists a forecast archive without publishing latest."""
from __future__ import annotations

import argparse
import json
import uuid
from datetime import datetime, timezone

from application.market_service import MarketService
from infrastructure.coingecko_client import CoinGeckoClient
from infrastructure.crew.crew_runner import CrewAIAnalysisRunner
from infrastructure.report_repository import FileReportRepository
from infrastructure.settings import load_settings


def main() -> int:
    parser = argparse.ArgumentParser(description="Check market data and optionally run the full crew")
    parser.add_argument("--coin", default="bitcoin")
    parser.add_argument("--live", action="store_true", help="Run the five paid provider-backed agent tasks")
    args = parser.parse_args()
    settings = load_settings()
    market = MarketService(CoinGeckoClient(api_key=settings.coingecko_api_key))
    snapshot = market.get_snapshot(args.coin)
    if not snapshot.coin.price or snapshot.technicals.days_available < 50:
        raise SystemExit("Market check failed: missing price or fewer than 50 completed daily closes")
    print(json.dumps({"market": "ok", "coin_id": snapshot.coin.id,
                      "indicators_through": snapshot.indicators_through,
                      "completed_days": snapshot.technicals.days_available}))
    if not args.live:
        return 0
    missing = settings.missing_analysis_keys() + settings.missing_analysis_runtime()
    if missing:
        raise SystemExit("Live check prerequisites unavailable: " + ", ".join(missing))
    report_repo = FileReportRepository(settings.report_file)
    runner = CrewAIAnalysisRunner(settings, market, report_repo)
    job_id = "staging-" + uuid.uuid4().hex
    stages: dict[int | str, str] = {}

    def record_stage(index: int, output: str) -> None:
        stages[index] = output
        if index == 2:
            stages["prediction_issued_at"] = datetime.now(timezone.utc).isoformat()
        if index >= 0:
            print(json.dumps({"stage_completed": index + 1, "chars": len(output)}), flush=True)

    result = runner.run(snapshot.coin.id, on_stage_complete=record_stage)
    if not result.strip() or not all(index in stages for index in range(5)):
        raise SystemExit("Live check failed: one or more stages did not complete")
    outputs = {key: stages[index] for index, key in enumerate(("market", "news", "prediction", "buy_sell", "report"))}
    outputs["_market_snapshot"] = stages[-1]
    outputs["_prediction_issued_at"] = stages["prediction_issued_at"]
    evidence = json.loads(stages[-1])
    if [row["horizon"] for row in evidence.get("baseline_forecasts", [])] != [5, 10, 30]:
        raise SystemExit("Live check failed: reproducible baseline is missing")
    run_path = report_repo.write_run(job_id, snapshot.coin.id, result, outputs, run_kind="staging")
    if report_repo.read_run(job_id) != result:
        raise SystemExit("Live check failed: archived report integrity check failed")
    forecasts = json.loads((run_path.parent / "forecasts.json").read_text(encoding="utf-8"))
    if [item["horizon"] for item in forecasts] != [5, 10, 30]:
        raise SystemExit("Live check failed: archived forecasts are incomplete")
    print(json.dumps({"crew": "ok", "stages": 5, "forecasts": len(forecasts), "baseline_forecasts": 3,
                      "report_chars": len(result), "run_id": job_id}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
