"""Exchange-neutral, paper-only order intentions and independent risk checks."""
from __future__ import annotations

import hashlib
from datetime import datetime, time, timedelta, timezone
from typing import Literal

from pydantic import BaseModel, Field

from domain.forecast import ForecastRecord


class PaperQuote(BaseModel):
    coin: str
    bid: float = Field(gt=0)
    ask: float = Field(gt=0)
    observed_at: datetime
    venue: str


class PaperPortfolio(BaseModel):
    equity_usd: float = Field(gt=0)
    peak_equity_usd: float = Field(gt=0)
    cash_usd: float = Field(ge=0)
    daily_pnl_usd: float
    gross_exposure_usd: float = Field(ge=0)
    coin_units: float = Field(ge=0)


class PaperRiskPolicy(BaseModel):
    max_allocation_fraction: float = Field(default=0.01, gt=0, le=0.01)
    max_daily_loss_fraction: float = Field(default=0.01, gt=0, le=0.01)
    max_drawdown_fraction: float = Field(default=0.05, gt=0, le=0.05)
    max_spread_bps: float = Field(default=25, gt=0, le=25)
    max_quote_age_seconds: int = Field(default=30, gt=0, le=30)
    fee_buffer_bps: float = Field(default=50, ge=0, le=50)


class PaperOrderIntent(BaseModel):
    intent_id: str
    job_id: str
    coin: str
    side: Literal["buy", "sell"]
    quantity: float = Field(gt=0)
    reference_price: float = Field(gt=0)
    quote_observed_at: datetime
    venue: str
    created_at: datetime
    scheduled_at: datetime
    policy_version: str = "long_cash_5d_paper_v1"


def plan_paper_order(
    forecast: ForecastRecord, quote: PaperQuote, portfolio: PaperPortfolio,
    now: datetime, policy: PaperRiskPolicy | None = None,
) -> PaperOrderIntent | None:
    """Plan a buy at the first midnight after issue or a sell at target midnight.

    No order is transmitted. A missed five-minute window is skipped, never
    represented by a later close as though it had filled on time.
    """
    policy = policy or PaperRiskPolicy()
    if now.tzinfo is None or quote.observed_at.tzinfo is None or forecast.issued_at.tzinfo is None:
        raise ValueError("All timestamps must be timezone aware")
    now = now.astimezone(timezone.utc)
    if forecast.horizon != 5 or quote.coin != forecast.coin or quote.ask < quote.bid:
        raise ValueError("Invalid coin, horizon, or quote")
    age = (now - quote.observed_at.astimezone(timezone.utc)).total_seconds()
    if age < 0 or age > policy.max_quote_age_seconds:
        raise ValueError("Quote is stale or future dated")
    spread_bps = (quote.ask - quote.bid) / ((quote.ask + quote.bid) / 2) * 10_000
    if spread_bps > policy.max_spread_bps:
        raise ValueError("Spread exceeds paper risk policy")
    origin = datetime.fromisoformat(forecast.origin_date).date()
    enter_at = datetime.combine(origin + timedelta(days=1), time.min, tzinfo=timezone.utc)
    exit_at = enter_at + timedelta(days=5)
    if enter_at <= now < enter_at + timedelta(minutes=5):
        if forecast.direction == "decrease":
            return None
        if portfolio.coin_units or portfolio.gross_exposure_usd:
            raise ValueError("Existing exposure blocks another entry")
        if portfolio.daily_pnl_usd <= -policy.max_daily_loss_fraction * portfolio.equity_usd:
            raise ValueError("Daily loss kill switch is active")
        if portfolio.equity_usd <= portfolio.peak_equity_usd * (1 - policy.max_drawdown_fraction):
            raise ValueError("Drawdown kill switch is active")
        budget = min(portfolio.equity_usd * policy.max_allocation_fraction,
                     portfolio.cash_usd)
        quantity = budget / (quote.ask * (1 + policy.fee_buffer_bps / 10_000))
        side, reference, scheduled = "buy", quote.ask, enter_at
    elif exit_at <= now < exit_at + timedelta(minutes=5):
        if forecast.direction == "decrease" or portfolio.coin_units <= 0:
            return None
        quantity = portfolio.coin_units
        side, reference, scheduled = "sell", quote.bid, exit_at
    else:
        raise ValueError("Outside frozen entry or exit execution window")
    if quantity <= 0:
        raise ValueError("No paper order capacity")
    identity = f"{forecast.job_id}:{forecast.coin}:{side}:{scheduled.isoformat()}"
    return PaperOrderIntent(
        intent_id=hashlib.sha256(identity.encode()).hexdigest(), job_id=forecast.job_id,
        coin=forecast.coin, side=side, quantity=quantity, reference_price=reference,
        quote_observed_at=quote.observed_at, venue=quote.venue,
        created_at=now, scheduled_at=scheduled,
    )
