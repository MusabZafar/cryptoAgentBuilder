"""Frozen, hypothetical long/cash rule for prospective forecast evaluation."""
from __future__ import annotations

from collections import defaultdict
from datetime import date, timedelta

from domain.forecast import ForecastRecord


def select_nonoverlapping_five_day(rows: list[ForecastRecord]) -> list[ForecastRecord]:
    selected = []
    last_target: dict[str, date] = {}
    for row in sorted((item for item in rows if item.horizon == 5),
                      key=lambda item: (item.coin, item.origin_date, item.issued_at, item.job_id)):
        origin = date.fromisoformat(row.origin_date)
        if row.coin not in last_target or origin > last_target[row.coin]:
            selected.append(row)
            last_target[row.coin] = origin + timedelta(days=5)
    return selected


def simulate_long_cash(
    forecasts: list[ForecastRecord], closes: dict[tuple[str, date], float], as_of_utc: date
) -> dict:
    """Use first issued 5-day forecast, one nonoverlapping window per coin.

    An Increase enters at the issue-date UTC close and exits at the target-date
    UTC close. A Decrease holds cash. Close prices are hypothetical fill proxies.
    """
    groups: dict[str, list[ForecastRecord]] = defaultdict(list)
    for row in forecasts:
        if row.horizon == 5:
            groups[row.coin].append(row)
    results = []
    for coin, rows in sorted(groups.items()):
        selected = select_nonoverlapping_five_day(rows)
        completed = []
        missing_closes = 0
        for row in selected:
            origin = date.fromisoformat(row.origin_date)
            target = origin + timedelta(days=5)
            if target >= as_of_utc:
                continue
            entry = closes.get((coin, origin))
            exit_price = closes.get((coin, target))
            if entry is None or exit_price is None:
                missing_closes += 1
                continue
            completed.append((row.direction == "increase", entry, exit_price))

        scenarios = []
        for cost_bps in (10, 25, 50):
            side_cost = cost_bps / 10_000
            strategy_equity = benchmark_equity = 1.0
            peak = 1.0
            max_drawdown = 0.0
            for buy, entry, exit_price in completed:
                buy_hold_return = exit_price * (1 - side_cost) / (entry * (1 + side_cost)) - 1
                strategy_equity *= 1 + (buy_hold_return if buy else 0)
                benchmark_equity *= 1 + buy_hold_return
                peak = max(peak, strategy_equity)
                max_drawdown = min(max_drawdown, strategy_equity / peak - 1)
            scenarios.append({
                "cost_bps_per_side": cost_bps,
                "strategy_compounded_return": strategy_equity - 1 if completed else None,
                "matched_buy_hold_compounded_return": benchmark_equity - 1 if completed else None,
                "strategy_max_closed_trade_drawdown": max_drawdown if completed else None,
            })
        results.append({"coin": coin, "completed_windows": len(completed),
                        "long_windows": sum(buy for buy, _, _ in completed),
                        "missing_entry_or_exit_close": missing_closes,
                        "pending_windows": sum(date.fromisoformat(row.origin_date)
                                               + timedelta(days=5) >= as_of_utc for row in selected),
                        "cost_scenarios": scenarios})
    return {
        "policy": "first_issued_5d_long_or_cash_nonoverlapping_v1",
        "entry": "issue_date_utc_close_after_forecast",
        "exit": "exact_5d_target_utc_close",
        "fill_model": "daily_close_proxy_not_actual_exchange_fills",
        "scope": "Hypothetical signal diagnostic; not investment or trading validation",
        "coins": results,
    }
