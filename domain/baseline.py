"""Frozen random-walk benchmark, issued alongside agent scenarios."""
from __future__ import annotations

import hashlib
import json
import math
import statistics
from datetime import datetime, time, timedelta, timezone
from typing import Literal

from pydantic import BaseModel, Field

from domain.models import MarketSnapshot
from domain.quant import latest_consecutive_days

BASELINE_VERSION = "log_random_walk_30_return_v2"
ONE_SIGMA_COVERAGE = 0.6826894921370859


class BaselineForecast(BaseModel):
    method: Literal["log_random_walk_30_return_v1", "log_random_walk_30_return_v2"] = BASELINE_VERSION
    coin: str
    issued_at: datetime
    origin_date: str
    origin_price: float = Field(gt=0)
    indicators_through: str
    source_closes_sha256: str
    horizon: Literal[5, 10, 30]
    point: float = Field(gt=0)
    lower: float = Field(gt=0)
    upper: float = Field(gt=0)
    nominal_coverage: float = ONE_SIGMA_COVERAGE
    lead_days: float | None = None


def build_baseline(snapshot: MarketSnapshot, issued_at: datetime,
                   method: str = BASELINE_VERSION) -> list[BaselineForecast]:
    """Use only the last 31 consecutive completed closes; zero log drift is the benchmark."""
    if method not in {"log_random_walk_30_return_v1", BASELINE_VERSION}:
        raise ValueError("Unknown benchmark version")
    if issued_at.tzinfo is None:
        raise ValueError("Benchmark issue time must be timezone aware")
    issued_at = issued_at.astimezone(timezone.utc)
    closes = latest_consecutive_days(snapshot.chart)[-31:]
    spot = snapshot.coin.price
    if len(closes) != 31 or spot is None or not math.isfinite(spot) or spot <= 0:
        raise ValueError("Benchmark requires 31 consecutive completed closes and a positive spot price")
    if closes[-1].date != snapshot.indicators_through or closes[-1].date != (
        issued_at.date() - timedelta(days=1)
    ).isoformat():
        raise ValueError("Benchmark close dates are stale or include the issue date")
    prices = [point.price for point in closes]
    if any(not math.isfinite(value) or value <= 0 for value in prices):
        raise ValueError("Benchmark close prices must be finite and positive")
    returns = [math.log(prices[i] / prices[i - 1]) for i in range(1, len(prices))]
    sigma = statistics.stdev(returns)
    if not math.isfinite(sigma) or sigma <= 0:
        raise ValueError("Benchmark volatility must be finite and positive")
    source = json.dumps([point.model_dump() for point in closes], separators=(",", ":"))
    source_hash = hashlib.sha256(source.encode("utf-8")).hexdigest()
    common = {
        "coin": snapshot.coin.id, "issued_at": issued_at, "origin_date": issued_at.date().isoformat(),
        "origin_price": spot, "indicators_through": closes[-1].date,
        "source_closes_sha256": source_hash,
    }
    rows = []
    for horizon in (5, 10, 30):
        target_close = datetime.combine(issued_at.date() + timedelta(days=horizon + 1), time.min,
                                        tzinfo=timezone.utc)
        lead_days = horizon if method.endswith("v1") else (target_close - issued_at).total_seconds() / 86400.0
        rows.append(BaselineForecast(
            **common, method=method, horizon=horizon, point=spot,
            lower=spot * math.exp(-sigma * math.sqrt(lead_days)),
            upper=spot * math.exp(sigma * math.sqrt(lead_days)),
            lead_days=None if method.endswith("v1") else lead_days,
        ))
    return rows
