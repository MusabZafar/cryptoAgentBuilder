"""Prospective signal simulation must respect issuance, close timing, and costs."""
from datetime import date, datetime, timezone

from domain.forecast import ForecastRecord
from domain.signal_simulation import simulate_long_cash


def forecast(day: int, direction: str) -> ForecastRecord:
    return ForecastRecord(
        job_id=f"job-{day}", coin="bitcoin",
        issued_at=datetime(2026, 1, day, 12, tzinfo=timezone.utc),
        origin_date=f"2026-01-{day:02d}", origin_price=100, horizon=5,
        direction=direction, lower=101 if direction == "increase" else 80,
        upper=120 if direction == "increase" else 99,
        confidence="low", invalidation=90 if direction == "increase" else 110,
    )


def test_nonoverlapping_long_cash_and_future_close_gate():
    rows = [forecast(1, "increase"), forecast(3, "increase"), forecast(7, "decrease")]
    closes = {("bitcoin", date(2026, 1, 1)): 100.0,
              ("bitcoin", date(2026, 1, 6)): 110.0,
              ("bitcoin", date(2026, 1, 7)): 110.0,
              ("bitcoin", date(2026, 1, 12)): 100.0}
    before = simulate_long_cash(rows, closes, date(2026, 1, 5))["coins"][0]
    assert before["completed_windows"] == 0
    assert before["pending_windows"] == 2
    after = simulate_long_cash(rows, closes, date(2026, 1, 13))["coins"][0]
    assert after["completed_windows"] == 2
    assert after["long_windows"] == 1
    low, high = after["cost_scenarios"][0], after["cost_scenarios"][2]
    assert low["strategy_compounded_return"] > high["strategy_compounded_return"]
    assert low["strategy_compounded_return"] > low["matched_buy_hold_compounded_return"]
