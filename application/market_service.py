"""Application service orchestrating market lookups and quant analytics."""
from __future__ import annotations

from datetime import datetime, timezone

from application.ports import MarketDataPort
from domain.exceptions import CoinNotFoundError
from domain.models import (
    CoinOverview,
    CoinQuery,
    CoinSearchItem,
    MarketSnapshot,
    PricePoint,
    TopCoin,
    TrendingCoin,
)
from domain.quant import (
    collapse_daily_series,
    completed_closes_from_midnight_samples,
    compute_technicals,
    compute_trade_zones,
    latest_consecutive_days,
)


class MarketService:
    def __init__(self, market_port: MarketDataPort) -> None:
        self._market = market_port

    def search(self, raw_query: str, limit: int = 10) -> list[CoinSearchItem]:
        cleaned = (raw_query or "").strip()
        if not cleaned:
            return []
        query = CoinQuery.parse(cleaned)
        return self._market.search_coins(query.value, limit=limit)

    def trending(self, limit: int = 10) -> list[TrendingCoin]:
        return self._market.get_trending(limit=limit)

    def top(self, limit: int = 10) -> list[TopCoin]:
        bounded = max(1, min(int(limit), 50))
        return self._market.get_top_coins(limit=bounded)

    def resolve_coin(self, raw_query: str) -> CoinOverview:
        query = CoinQuery.parse(raw_query)
        try:
            return self._market.get_coin_detail(query.slug)
        except CoinNotFoundError as exc:
            matches = self._market.search_coins(query.value, limit=1)
            if not matches:
                raise CoinNotFoundError(f"No cryptocurrency found matching '{query.value}'.") from exc
            return self._market.get_coin_detail(matches[0].id)

    def get_price_history(self, raw_query: str, days: int = 30) -> tuple[str, list[PricePoint]]:
        query = CoinQuery.parse(raw_query)
        bounded_days = max(1, min(int(days), 365))
        prices_raw, _ = self._market.get_market_chart(query.slug, days=bounded_days)
        return query.slug, collapse_daily_series(prices_raw)

    def get_snapshot(self, raw_query: str = "bitcoin") -> MarketSnapshot:
        overview = self.resolve_coin(raw_query)
        # 91 completed closes are needed for a genuine 90-day return. Request
        # two extra days because the provider can include today's partial day.
        prices_raw, volumes_raw = self._market.get_market_chart(overview.id, days=92)
        today_utc = datetime.now(timezone.utc).date()
        chart_points = completed_closes_from_midnight_samples(prices_raw, today_utc)
        volume_points = completed_closes_from_midnight_samples(volumes_raw, today_utc)
        usable_prices = latest_consecutive_days(chart_points)
        volume_by_date = {pt.date: pt.price for pt in volume_points}
        daily_prices = [pt.price for pt in usable_prices]
        # Missing volume must not shift the comparison window onto another date.
        daily_volumes = [volume_by_date[pt.date] for pt in usable_prices] if all(
            pt.date in volume_by_date for pt in usable_prices
        ) else []

        technicals = compute_technicals(daily_prices, daily_volumes)
        trade_zones = compute_trade_zones(daily_prices)

        return MarketSnapshot(
            coin=overview,
            chart=tuple(chart_points),
            technicals=technicals,
            trade_zones=trade_zones,
            indicators_through=usable_prices[-1].date if usable_prices else None,
        )
