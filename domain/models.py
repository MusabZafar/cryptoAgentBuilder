"""Immutable domain entities and value objects."""
from __future__ import annotations

import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from domain.exceptions import InvalidCoinQueryError

_SAFE_QUERY_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ._-]{0,63}$")


class FrozenModel(BaseModel):
    model_config = ConfigDict(frozen=True)


class CoinQuery(FrozenModel):
    value: str

    @classmethod
    def parse(cls, raw: str | None) -> CoinQuery:
        cleaned = (raw or "").strip()
        if not cleaned or ".." in cleaned or not _SAFE_QUERY_RE.match(cleaned):
            raise InvalidCoinQueryError(
                "Invalid cryptocurrency query. Use 1-64 alphanumeric characters, spaces, '-', '_', or '.'."
            )
        return cls(value=cleaned)

    @property
    def slug(self) -> str:
        return self.value.lower()


class PricePoint(FrozenModel):
    date: str
    price: float


class CoinSearchItem(FrozenModel):
    id: str
    name: str
    symbol: str
    rank: int | None = None
    thumb: str | None = None


class TrendingCoin(FrozenModel):
    id: str
    name: str
    symbol: str
    rank: int | None = None
    price: float | str | None = None
    change_24h: float | None = None
    thumb: str | None = None


class TopCoin(FrozenModel):
    id: str
    name: str
    symbol: str
    rank: int | None = None
    image: str | None = None
    price: float | None = None
    market_cap: float | None = None
    volume_24h: float | None = None
    change_24h: float | None = None
    change_7d: float | None = None


class CoinOverview(FrozenModel):
    id: str
    name: str
    symbol: str
    rank: int | None = None
    image: str | None = None
    homepage: str | None = None
    categories: tuple[str, ...] = ()
    description: str = ""
    price: float | None = None
    market_cap: float | None = None
    volume_24h: float | None = None
    high_24h: float | None = None
    low_24h: float | None = None
    change_24h: float | None = None
    change_7d: float | None = None
    change_30d: float | None = None
    change_1y: float | None = None
    ath: float | None = None
    ath_change_pct: float | None = None
    circulating_supply: float | None = None
    max_supply: float | None = None


class VolatilityCones(FrozenModel):
    days_5_pct: float | None = None
    days_10_pct: float | None = None
    days_30_pct: float | None = None


class TechnicalIndicators(FrozenModel):
    days_available: int = 0
    regime: str = "Insufficient Data"
    sma7: float | None = None
    sma14: float | None = None
    sma30: float | None = None
    sma50: float | None = None
    ema12: float | None = None
    ema26: float | None = None
    macd_line: float | None = None
    macd_signal: float | None = None
    macd_hist: float | None = None
    rsi14: float | None = None
    bollinger_zscore: float | None = None
    max_drawdown_pct: float | None = None
    ret_5d: float | None = None
    ret_10d: float | None = None
    ret_30d: float | None = None
    ret_90d: float | None = None
    vol_daily: float | None = None
    vol_ann: float | None = None
    volatility_cones: VolatilityCones = Field(default_factory=VolatilityCones)
    sup10: float | None = None
    res10: float | None = None
    sup30: float | None = None
    res30: float | None = None
    vol7: float | None = None
    vol30: float | None = None
    vol_trend_pct: float | None = None


class TradeZones(FrozenModel):
    low7: float | None = None
    high7: float | None = None
    low30: float | None = None
    high30: float | None = None
    range_pos_pct: float | None = None
    bb_lower: float | None = None
    bb_mid: float | None = None
    bb_upper: float | None = None
    pivot: float | None = None
    s1: float | None = None
    s2: float | None = None
    r1: float | None = None
    r2: float | None = None
    adr14: float | None = None
    stop_buf_pct: float | None = None
    stop_s1: float | None = None
    stop_low30: float | None = None
    risk_reward_r1_vs_s1: float | None = None


class MarketSnapshot(FrozenModel):
    coin: CoinOverview
    chart: tuple[PricePoint, ...]
    technicals: TechnicalIndicators
    trade_zones: TradeZones
    indicators_through: str | None = None


class SavedReport(FrozenModel):
    exists: bool
    markdown: str = ""
    updated_at: str | None = None
    coin_id: str | None = None
    job_id: str | None = None


class StageStatus(FrozenModel):
    key: str
    label: str
    status: Literal["pending", "running", "done", "failed"]


class AnalysisJob(FrozenModel):
    job_id: str
    coin: str
    status: Literal["queued", "running", "completed", "failed"]
    started_at: str
    finished_at: str | None = None
    elapsed_s: float = 0.0
    error: str | None = None
    stages: tuple[StageStatus, ...] = ()
    outputs: dict[str, str] = Field(default_factory=dict)
    attempts: int = 0
