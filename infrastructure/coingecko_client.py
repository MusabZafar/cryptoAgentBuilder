"""Resilient CoinGecko HTTP client implementing MarketDataPort."""
from __future__ import annotations

import threading
import time
from collections import OrderedDict
from typing import Any
from urllib.parse import quote

import requests

from domain.exceptions import CoinNotFoundError, RateLimitError, UpstreamServiceError
from domain.models import CoinOverview, CoinSearchItem, TopCoin, TrendingCoin

COINGECKO_BASE = "https://api.coingecko.com/api/v3"
_RETRYABLE_STATUSES = {429, 502, 503, 504}


class CoinGeckoClient:
    def __init__(
        self,
        api_key: str | None = None,
        timeout: float = 20.0,
        cache_ttl_seconds: float = 60.0,
        max_cache_entries: int = 256,
        max_retries: int = 2,
    ) -> None:
        self._timeout = timeout
        self._cache_ttl = cache_ttl_seconds
        self._max_cache_entries = max_cache_entries
        self._max_retries = max_retries
        self._cache_lock = threading.Lock()
        self._cache: OrderedDict[tuple[str, tuple[tuple[str, Any], ...]], tuple[float, Any]] = (
            OrderedDict()
        )
        self._session = requests.Session()
        self._session.headers.update(
            {
                "accept": "application/json",
                "User-Agent": "crypto-agent-studio/2.0",
            }
        )
        if api_key:
            self._session.headers["x-cg-demo-api-key"] = api_key

    def _get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        key = (path, tuple(sorted((params or {}).items())))
        now = time.monotonic()

        with self._cache_lock:
            cached = self._cache.get(key)
            if cached and (now - cached[0]) < self._cache_ttl:
                self._cache.move_to_end(key)
                return cached[1]

        url = f"{COINGECKO_BASE}{path}"
        last_exc: Exception | None = None

        for attempt in range(self._max_retries + 1):
            try:
                resp = self._session.get(url, params=params, timeout=self._timeout)
            except requests.RequestException as exc:
                last_exc = exc
                if attempt < self._max_retries:
                    time.sleep(0.5 * (2**attempt))
                    continue
                raise UpstreamServiceError(f"Network error calling CoinGecko: {exc}") from exc

            if resp.status_code == 404:
                raise CoinNotFoundError(f"Coin not found on CoinGecko ({path}).")

            if resp.status_code in _RETRYABLE_STATUSES and attempt < self._max_retries:
                retry_after = resp.headers.get("Retry-After")
                delay = 0.75 * (2**attempt)
                if retry_after:
                    try:
                        delay = min(float(retry_after), 5.0)
                    except ValueError:
                        pass
                time.sleep(max(0.1, delay))
                continue

            if resp.status_code == 429:
                raise RateLimitError(
                    "CoinGecko rate limit reached. Please wait a moment and try again."
                )

            if resp.status_code >= 400:
                raise UpstreamServiceError(
                    f"CoinGecko API error ({resp.status_code}): {resp.text[:200]}"
                )

            try:
                data = resp.json()
            except ValueError as exc:
                raise UpstreamServiceError("CoinGecko returned invalid JSON.") from exc
            if not isinstance(data, (dict, list)):
                raise UpstreamServiceError("CoinGecko returned an unexpected JSON value.")
            with self._cache_lock:
                self._cache[key] = (time.monotonic(), data)
                self._cache.move_to_end(key)
                while len(self._cache) > self._max_cache_entries:
                    self._cache.popitem(last=False)
            return data

        raise UpstreamServiceError(f"CoinGecko request failed: {last_exc}")

    def search_coins(self, query: str, limit: int = 10) -> list[CoinSearchItem]:
        coins = self._get("/search", {"query": query}).get("coins", [])[:limit]
        return [
            CoinSearchItem(
                id=c["id"],
                name=c.get("name") or c["id"],
                symbol=(c.get("symbol") or "").upper(),
                rank=c.get("market_cap_rank"),
                thumb=c.get("thumb"),
            )
            for c in coins
            if c.get("id")
        ]

    def get_trending(self, limit: int = 10) -> list[TrendingCoin]:
        raw = self._get("/search/trending").get("coins", [])[:limit]
        result: list[TrendingCoin] = []
        for entry in raw:
            item = entry.get("item", {})
            data = item.get("data", {})
            change = (data.get("price_change_percentage_24h") or {}).get("usd")
            if not item.get("id"):
                continue
            result.append(
                TrendingCoin(
                    id=item["id"],
                    name=item.get("name") or item["id"],
                    symbol=(item.get("symbol") or "").upper(),
                    rank=item.get("market_cap_rank"),
                    price=data.get("price"),
                    change_24h=change,
                    thumb=item.get("thumb"),
                )
            )
        return result

    def get_top_coins(self, limit: int = 10) -> list[TopCoin]:
        raw = self._get(
            "/coins/markets",
            {
                "vs_currency": "usd",
                "order": "market_cap_desc",
                "per_page": limit,
                "page": 1,
                "price_change_percentage": "24h,7d",
            },
        )
        return [
            TopCoin(
                id=c["id"],
                name=c.get("name") or c["id"],
                symbol=(c.get("symbol") or "").upper(),
                rank=c.get("market_cap_rank"),
                image=c.get("image"),
                price=c.get("current_price"),
                market_cap=c.get("market_cap"),
                volume_24h=c.get("total_volume"),
                change_24h=c.get("price_change_percentage_24h_in_currency"),
                change_7d=c.get("price_change_percentage_7d_in_currency"),
            )
            for c in raw
            if c.get("id")
        ]

    def get_coin_detail(self, coin_id: str) -> CoinOverview:
        safe_id = quote(coin_id.strip().lower(), safe="")
        detail = self._get(
            f"/coins/{safe_id}",
            {
                "localization": "false",
                "tickers": "false",
                "community_data": "false",
                "developer_data": "false",
            },
        )
        market = detail.get("market_data", {})
        usd = lambda key: (market.get(key) or {}).get("usd")  # noqa: E731
        desc_sentences = (detail.get("description", {}).get("en") or "").split(". ")[:2]
        about = ". ".join(s.strip() for s in desc_sentences if s.strip())
        if about and not about.endswith("."):
            about += "."
        image_obj = detail.get("image") or {}
        links_obj = detail.get("links") or {}
        homepage = (links_obj.get("homepage") or [None])[0] or None

        return CoinOverview(
            id=detail.get("id") or coin_id,
            name=detail.get("name") or coin_id,
            symbol=(detail.get("symbol") or "").upper(),
            rank=detail.get("market_cap_rank"),
            image=image_obj.get("large") or image_obj.get("small"),
            homepage=homepage,
            categories=tuple(c for c in (detail.get("categories") or []) if c)[:6],
            description=about,
            price=usd("current_price"),
            market_cap=usd("market_cap"),
            volume_24h=usd("total_volume"),
            high_24h=usd("high_24h"),
            low_24h=usd("low_24h"),
            change_24h=market.get("price_change_percentage_24h"),
            change_7d=market.get("price_change_percentage_7d"),
            change_30d=market.get("price_change_percentage_30d"),
            change_1y=market.get("price_change_percentage_1y"),
            ath=usd("ath"),
            ath_change_pct=(market.get("ath_change_percentage") or {}).get("usd"),
            circulating_supply=market.get("circulating_supply"),
            max_supply=market.get("max_supply"),
        )

    def get_market_chart(
        self, coin_id: str, days: int
    ) -> tuple[list[list[float]], list[list[float]]]:
        safe_id = quote(coin_id.strip().lower(), safe="")
        data = self._get(
            f"/coins/{safe_id}/market_chart",
            {"vs_currency": "usd", "days": days},
        )
        return data.get("prices", []), data.get("total_volumes", [])
