"""Port interfaces decoupling application services from external providers."""
from __future__ import annotations

from typing import Callable, Protocol

from domain.models import (
    CoinOverview,
    CoinSearchItem,
    SavedReport,
    TopCoin,
    TrendingCoin,
)


class MarketDataPort(Protocol):
    def search_coins(self, query: str, limit: int = 10) -> list[CoinSearchItem]:
        ...

    def get_trending(self, limit: int = 10) -> list[TrendingCoin]:
        ...

    def get_top_coins(self, limit: int = 10) -> list[TopCoin]:
        ...

    def get_coin_detail(self, coin_id: str) -> CoinOverview:
        ...

    def get_market_chart(
        self, coin_id: str, days: int
    ) -> tuple[list[list[float]], list[list[float]]]:
        ...


class ReportRepositoryPort(Protocol):
    def read_latest(self) -> SavedReport:
        ...

    def write_latest(self, markdown: str, coin_id: str | None = None, job_id: str | None = None) -> SavedReport:
        ...


class CrewRunnerPort(Protocol):
    def run(
        self,
        coin: str,
        on_stage_complete: Callable[[int, str], None] | None = None,
    ) -> str:
        ...
