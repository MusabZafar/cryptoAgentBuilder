"""Thin CrewAI BaseTool adapters delegating all logic to MarketService."""
from __future__ import annotations

from typing import Type

from crewai.tools import BaseTool
from crewai_tools import SerperDevTool
from pydantic import BaseModel, Field

from application.market_service import MarketService
from domain.exceptions import DomainError
from domain.quant import format_pct, format_usd


class CoinQueryInput(BaseModel):
    query: str = Field(..., description="Coin name or ticker symbol, e.g. 'bitcoin', 'ETH', 'solana'.")


class CoinIdInput(BaseModel):
    coin_id: str = Field(..., description="CoinGecko coin id, e.g. 'bitcoin', 'ethereum', 'solana'.")


class CoinHistoryInput(BaseModel):
    coin_id: str = Field(..., description="CoinGecko coin id, e.g. 'bitcoin'.")
    days: int = Field(30, description="Number of days of history (1-365).")


class TopCoinsInput(BaseModel):
    limit: int = Field(10, description="How many top coins to return (1-50).")


class NoInput(BaseModel):
    pass


class CoinSearchTool(BaseTool):
    name: str = "Crypto Coin Search"
    description: str = (
        "Search for a cryptocurrency by name or ticker symbol. Returns matching coins with "
        "their CoinGecko id, symbol, and market-cap rank."
    )
    args_schema: Type[BaseModel] = CoinQueryInput
    market_service: MarketService

    def _run(self, query: str) -> str:
        try:
            coins = self.market_service.search(query, limit=8)
        except DomainError as exc:
            return f"Error searching coins: {exc}"
        if not coins:
            return f"No coins found for '{query}'."
        lines = [
            f"- id: {c.id} | name: {c.name} | symbol: {c.symbol} "
            f"| market cap rank: {c.rank or 'n/a'}"
            for c in coins
        ]
        return f"Search results for '{query}':\n" + "\n".join(lines)


class CoinMarketDataTool(BaseTool):
    name: str = "Crypto Market Data"
    description: str = (
        "Get live price and market data for a cryptocurrency by its CoinGecko id: price, "
        "market cap, volume, 24h/7d/30d/1y change, all-time high, supply, and overview."
    )
    args_schema: Type[BaseModel] = CoinIdInput
    market_service: MarketService

    def _run(self, coin_id: str) -> str:
        try:
            d = self.market_service.resolve_coin(coin_id)
        except DomainError as exc:
            return f"Could not fetch '{coin_id}': {exc}"
        return "\n".join(
            [
                f"{d.name} ({d.symbol}) - id: {d.id} - rank #{d.rank or 'n/a'}",
                f"Price: {format_usd(d.price)}",
                f"Market cap: {format_usd(d.market_cap)}",
                f"24h volume: {format_usd(d.volume_24h)}",
                f"24h high / low: {format_usd(d.high_24h)} / {format_usd(d.low_24h)}",
                f"Change 24h: {format_pct(d.change_24h)} | 7d: {format_pct(d.change_7d)} | "
                f"30d: {format_pct(d.change_30d)} | 1y: {format_pct(d.change_1y)}",
                f"All-time high: {format_usd(d.ath)} ({format_pct(d.ath_change_pct)} from ATH)",
                f"Circulating supply: {d.circulating_supply or 'n/a'} | "
                f"Max supply: {d.max_supply or 'unlimited/n/a'}",
                f"Categories: {', '.join(d.categories) or 'n/a'}",
                f"Homepage: {d.homepage or 'n/a'}",
                f"About: {d.description or 'n/a'}",
            ]
        )


class CoinPriceHistoryTool(BaseTool):
    name: str = "Crypto Price History"
    description: str = (
        "Get a daily price-history summary (start/end price, min, max, % change, sampled closes) "
        "for a cryptocurrency over the last N days."
    )
    args_schema: Type[BaseModel] = CoinHistoryInput
    market_service: MarketService

    def _run(self, coin_id: str, days: int = 30) -> str:
        try:
            slug, points = self.market_service.get_price_history(coin_id, days=days)
        except DomainError as exc:
            return f"Error fetching price history: {exc}"
        if not points:
            return f"No price history for '{coin_id}'."
        prices = [p.price for p in points]
        step = max(1, len(prices) // 10)
        samples = ", ".join(format_usd(p) for p in prices[::step])
        change = ((prices[-1] - prices[0]) / prices[0] * 100.0) if prices[0] > 0 else None
        return (
            f"{slug} price history ({len(prices)} daily closes, USD):\n"
            f"Start: {format_usd(prices[0])} | End: {format_usd(prices[-1])} | Change: {format_pct(change)}\n"
            f"Min: {format_usd(min(prices))} | Max: {format_usd(max(prices))}\n"
            f"Sampled prices (oldest -> newest): {samples}"
        )


class TrendingCoinsTool(BaseTool):
    name: str = "Trending Crypto Coins"
    description: str = "Get the coins currently trending on CoinGecko."
    args_schema: Type[BaseModel] = NoInput
    market_service: MarketService

    def _run(self) -> str:
        try:
            coins = self.market_service.trending(limit=10)
        except DomainError as exc:
            return f"Error fetching trending coins: {exc}"
        lines = [
            f"- {c.name} ({c.symbol}) | id: {c.id} | rank: {c.rank or 'n/a'} "
            f"| price: {c.price or 'n/a'} | 24h: {format_pct(c.change_24h)}"
            for c in coins
        ]
        return "Trending coins:\n" + ("\n".join(lines) or "none")


class TopCoinsTool(BaseTool):
    name: str = "Top Crypto Coins by Market Cap"
    description: str = "List the top N cryptocurrencies by market cap with price and 24h/7d change."
    args_schema: Type[BaseModel] = TopCoinsInput
    market_service: MarketService

    def _run(self, limit: int = 10) -> str:
        try:
            coins = self.market_service.top(limit=limit)
        except DomainError as exc:
            return f"Error fetching top coins: {exc}"
        lines = [
            f"{c.rank}. {c.name} ({c.symbol}) | id: {c.id} | price: {format_usd(c.price)} "
            f"| mcap: {format_usd(c.market_cap)} | 24h: {format_pct(c.change_24h)} "
            f"| 7d: {format_pct(c.change_7d)}"
            for c in coins
        ]
        return f"Top {len(coins)} coins by market cap:\n" + "\n".join(lines)


class CoinTechnicalIndicatorsTool(BaseTool):
    name: str = "Crypto Technical Indicators"
    description: str = (
        "Compute daily technical indicators from 90 days of history: market regime, "
        "SMA-7/14/30/50, EMA-12/26, MACD, RSI-14, Bollinger Z-score, 90d max drawdown, "
        "5d/10d/30d/90d momentum, log-return volatility, 5d/10d/30d 1-sigma expected move cones, "
        "10/30 completed-close extrema as reference levels, and 7d vs 30d volume trend."
    )
    args_schema: Type[BaseModel] = CoinIdInput
    market_service: MarketService

    def _run(self, coin_id: str) -> str:
        try:
            snap = self.market_service.get_snapshot(coin_id)
        except DomainError as exc:
            return f"Error computing technical indicators for '{coin_id}': {exc}"

        t = snap.technicals
        current = snap.coin.price or 0.0

        def _sma_line(val: float | None) -> str:
            if val is None or val <= 0:
                return "n/a"
            pos = "above" if current >= val else "below"
            diff = (current - val) / val * 100.0
            return f"{format_usd(val)} (price {pos}, {format_pct(diff)})"

        macd_str = "n/a"
        if t.macd_line is not None:
            sig_part = f" | Signal: {t.macd_signal:+.2f}" if t.macd_signal is not None else ""
            hist_part = f" | Hist: {t.macd_hist:+.2f}" if t.macd_hist is not None else ""
            bias = "Bullish" if (t.macd_hist if t.macd_hist is not None else t.macd_line) >= 0 else "Bearish"
            macd_str = f"{t.macd_line:+.2f}{sig_part}{hist_part} ({bias})"

        rsi_str = "n/a"
        if t.rsi14 is not None:
            tag = "Overbought" if t.rsi14 >= 70 else "Oversold" if t.rsi14 <= 30 else "Neutral"
            rsi_str = f"{t.rsi14:.2f} ({tag})"

        cones = t.volatility_cones
        cones_str = (
            f"5d +/-{cones.days_5_pct:.2f}% | 10d +/-{cones.days_10_pct:.2f}% | "
            f"30d +/-{cones.days_30_pct:.2f}%"
            if cones.days_5_pct is not None
            else "n/a"
        )

        vol_str = (
            f"{t.vol_daily:.2f}% daily (~{t.vol_ann:.1f}% annualized)"
            if t.vol_daily is not None and t.vol_ann is not None
            else "n/a"
        )

        vol_trend = (
            f"7d avg {format_usd(t.vol7)} vs 30d avg {format_usd(t.vol30)} ({format_pct(t.vol_trend_pct)})"
            if t.vol_trend_pct is not None
            else "n/a"
        )

        return "\n".join(
            [
                f"Technical indicators for '{snap.coin.id}' ({t.days_available} completed UTC daily closes through {snap.indicators_through or 'n/a'}; live spot {format_usd(current)}):",
                f"Market Regime: {t.regime}",
                f"SMA-7: {_sma_line(t.sma7)}",
                f"SMA-14: {_sma_line(t.sma14)}",
                f"SMA-30: {_sma_line(t.sma30)}",
                f"SMA-50: {_sma_line(t.sma50)}",
                f"EMA-12: {format_usd(t.ema12)} | EMA-26: {format_usd(t.ema26)}",
                f"MACD (12,26,9): {macd_str}",
                f"RSI (14): {rsi_str} | Bollinger Z-Score: {f'{t.bollinger_zscore:+.2f}' if t.bollinger_zscore is not None else 'n/a'}",
                f"Momentum -> 5d: {format_pct(t.ret_5d)} | 10d: {format_pct(t.ret_10d)} | 30d: {format_pct(t.ret_30d)} | 90d: {format_pct(t.ret_90d)}",
                f"90d Max Drawdown: {format_pct(t.max_drawdown_pct)}",
                f"30d Log-Return Volatility: {vol_str}",
                f"1-Sigma Volatility Cones: {cones_str}",
                f"10-close Min / Max: {format_usd(t.sup10)} / {format_usd(t.res10)}",
                f"30-close Min / Max: {format_usd(t.sup30)} / {format_usd(t.res30)}",
                f"Volume Trend: {vol_trend}",
            ]
        )


class CoinTradeZonesTool(BaseTool):
    name: str = "Crypto Buy/Sell Zones"
    description: str = (
        "Compute key buy and sell reference levels from completed closes: 7/30-close extrema, 30-close range position, "
        "20-close Bollinger Bands, rolling pivot-style levels (P, S1, S2, R1, R2), R1/S1 risk-reward ratio, "
        "14d average daily move %, and 1.5x ADR14 stop-loss buffer levels."
    )
    args_schema: Type[BaseModel] = CoinIdInput
    market_service: MarketService

    def _run(self, coin_id: str) -> str:
        try:
            snap = self.market_service.get_snapshot(coin_id)
        except DomainError as exc:
            return f"Error computing trade zones for '{coin_id}': {exc}"

        z = snap.trade_zones
        bb_str = (
            f"Lower {format_usd(z.bb_lower)} | Mid {format_usd(z.bb_mid)} | Upper {format_usd(z.bb_upper)}"
            if z.bb_mid is not None
            else "n/a"
        )
        stop_str = (
            f"-{z.stop_buf_pct:.2f}% (1.5x ADR14 -> {format_usd(z.stop_s1)} below S1 / "
            f"{format_usd(z.stop_low30)} below 30d low)"
            if z.stop_buf_pct is not None
            else "n/a"
        )
        rr_str = f"{z.risk_reward_r1_vs_s1:.2f}x" if z.risk_reward_r1_vs_s1 is not None else "n/a"

        return "\n".join(
            [
                f"Buy/sell reference zones for '{snap.coin.id}' (completed UTC closes through {snap.indicators_through or 'n/a'}; live spot {format_usd(snap.coin.price)}):",
                f"7-close Min / Max: {format_usd(z.low7)} / {format_usd(z.high7)}",
                f"30-close Min / Max: {format_usd(z.low30)} / {format_usd(z.high30)} "
                f"(current at {f'{z.range_pos_pct:.1f}%' if z.range_pos_pct is not None else 'n/a'} of 30d range)",
                f"20d Bollinger Bands: {bb_str}",
                f"Rolling Pivot-Style Levels (30-close min/max/latest): P {format_usd(z.pivot)} | S1 {format_usd(z.s1)} | "
                f"S2 {format_usd(z.s2)} | R1 {format_usd(z.r1)} | R2 {format_usd(z.r2)}",
                f"14d Avg Daily Move: {f'{z.adr14:.2f}%' if z.adr14 is not None else 'n/a'} | "
                f"Pivot R1/S1 Risk-Reward: {rr_str}",
                f"Stop-Loss Buffer Reference: {stop_str}",
            ]
        )


def build_toolsets(market_service: MarketService) -> dict[str, list[BaseTool]]:
    coin_search = CoinSearchTool(market_service=market_service)
    market_data = CoinMarketDataTool(market_service=market_service)
    price_history = CoinPriceHistoryTool(market_service=market_service)
    trending = TrendingCoinsTool(market_service=market_service)
    top_coins = TopCoinsTool(market_service=market_service)
    technicals = CoinTechnicalIndicatorsTool(market_service=market_service)
    trade_zones = CoinTradeZonesTool(market_service=market_service)

    news_search = SerperDevTool(search_type="news", n_results=10)
    web_search = SerperDevTool(n_results=10)

    return {
        "market": [coin_search, market_data, price_history, trending, top_coins],
        "news": [news_search, web_search],
        "prediction": [technicals, price_history],
        "trade": [trade_zones, technicals],
    }
