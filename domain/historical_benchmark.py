"""Frozen, no-lookahead historical check of the zero-drift benchmark only."""
from __future__ import annotations

import math
import statistics
from datetime import date, timedelta
from typing import Sequence

from domain.baseline import ONE_SIGMA_COVERAGE
from domain.models import PricePoint


def backtest_random_walk(closes: Sequence[PricePoint]) -> dict:
    """Issue at 00:00 UTC after each known close; score exact future UTC closes.

    The historical spot proxy is the last close. This differs from live intraday
    spot forecasts and cannot validate the agent or a trading strategy.
    """
    ordered = sorted(closes, key=lambda row: row.date)
    if len({row.date for row in ordered}) != len(ordered):
        raise ValueError("Duplicate close dates")
    if any(not math.isfinite(row.price) or row.price <= 0 for row in ordered):
        raise ValueError("Closes must be finite and positive")
    by_day = {date.fromisoformat(row.date): row.price for row in ordered}
    results = []
    for horizon in (5, 10, 30):
        scored = []
        for origin in sorted(by_day):
            history = [by_day.get(origin - timedelta(days=offset)) for offset in range(30, -1, -1)]
            target = origin + timedelta(days=horizon + 1)
            actual = by_day.get(target)
            if actual is None or any(value is None for value in history):
                continue
            returns = [math.log(history[i] / history[i - 1]) for i in range(1, 31)]
            sigma = statistics.stdev(returns)
            if sigma <= 0:
                continue
            point = history[-1]
            width = sigma * math.sqrt(horizon + 1)
            scored.append({
                "origin_close_date": origin.isoformat(),
                "target_close_date": target.isoformat(),
                "absolute_percentage_error": abs(point - actual) / actual,
                "covered": point * math.exp(-width) <= actual <= point * math.exp(width),
            })
        # Overlapping windows are dependent; a spaced subset is separately shown.
        nonoverlap = []
        last_target = None
        for row in scored:
            origin = date.fromisoformat(row["origin_close_date"])
            if last_target is None or origin > last_target:
                nonoverlap.append(row)
                last_target = date.fromisoformat(row["target_close_date"])

        def summarize(rows: list[dict]) -> dict:
            return {
                "n": len(rows),
                "point_mape": sum(row["absolute_percentage_error"] for row in rows) / len(rows) if rows else None,
                "range_coverage": sum(row["covered"] for row in rows) / len(rows) if rows else None,
            }

        results.append({"horizon": horizon, "rolling": summarize(scored),
                        "nonoverlapping": summarize(nonoverlap)})
    return {
        "method": "log_random_walk_30_return_v2_historical_midnight_close_proxy",
        "nominal_coverage": ONE_SIGMA_COVERAGE,
        "first_close_date": ordered[0].date if ordered else None,
        "last_close_date": ordered[-1].date if ordered else None,
        "close_count": len(ordered),
        "results": results,
        "scope": "Historical benchmark diagnostics only; not agent, investment, or trading validation",
    }
