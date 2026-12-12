"""Pure quantitative finance calculations with zero I/O or framework dependencies."""
from __future__ import annotations

import math
import statistics
from datetime import date, datetime, timedelta, timezone
from typing import Sequence

from domain.models import PricePoint, TechnicalIndicators, TradeZones, VolatilityCones


def format_usd(value: float | None) -> str:
    if value is None:
        return "n/a"
    if abs(value) >= 1:
        return f"${value:,.2f}"
    return f"${value:.8f}".rstrip("0").rstrip(".")


def format_pct(value: float | None) -> str:
    return "n/a" if value is None else f"{value:+.2f}%"


def collapse_daily_series(points: Sequence[Sequence[float]]) -> list[PricePoint]:
    """Collapse [timestamp_ms, value] pairs to one latest value per UTC day, oldest to newest."""
    by_day: dict[str, float] = {}
    for pair in sorted((p for p in points if len(p) >= 2), key=lambda p: p[0]):
        if not math.isfinite(pair[0]) or not math.isfinite(pair[1]) or pair[1] < 0:
            continue
        try:
            day_str = datetime.fromtimestamp(pair[0] / 1000.0, tz=timezone.utc).strftime("%Y-%m-%d")
        except (OverflowError, OSError, ValueError):
            continue
        by_day[day_str] = float(pair[1])
    return [PricePoint(date=day, price=by_day[day]) for day in sorted(by_day)]


def completed_closes_from_midnight_samples(
    points: Sequence[Sequence[float]], today_utc: date
) -> list[PricePoint]:
    """CoinGecko >90-day 00:00 UTC samples represent the preceding day's close."""
    by_day: dict[str, float] = {}
    for pair in points:
        if len(pair) < 2 or not all(isinstance(v, (int, float)) and math.isfinite(v) for v in pair[:2]):
            continue
        if pair[1] <= 0:
            continue
        try:
            observed = datetime.fromtimestamp(pair[0] / 1000.0, tz=timezone.utc)
        except (OverflowError, OSError, ValueError):
            continue
        if observed.time().hour or observed.time().minute or observed.time().second or observed.time().microsecond:
            continue
        close_day = observed.date() - timedelta(days=1)
        if close_day < today_utc:
            by_day[close_day.isoformat()] = float(pair[1])
    return [PricePoint(date=day, price=by_day[day]) for day in sorted(by_day)]


def latest_consecutive_days(points: Sequence[PricePoint]) -> list[PricePoint]:
    """Use only the latest uninterrupted UTC daily run for rolling indicators."""
    if not points:
        return []
    start = len(points) - 1
    while start > 0:
        if date.fromisoformat(points[start].date) - date.fromisoformat(points[start - 1].date) != timedelta(days=1):
            break
        start -= 1
    return list(points[start:])


def ema_series(values: Sequence[float], period: int) -> list[float | None]:
    """Compute an O(N) Exponential Moving Average series aligned to `values`."""
    n = len(values)
    if period <= 0 or n < period:
        return [None] * n

    result: list[float | None] = [None] * (period - 1)
    k = 2.0 / (period + 1)
    ema = sum(values[:period]) / period
    result.append(ema)
    for price in values[period:]:
        ema = price * k + ema * (1.0 - k)
        result.append(ema)
    return result


def macd_values(
    values: Sequence[float], fast: int = 12, slow: int = 26, signal: int = 9
) -> tuple[float | None, float | None, float | None]:
    """Compute (macd_line, signal_line, histogram) in O(N) time."""
    if len(values) < slow:
        return None, None, None
    fast_ema = ema_series(values, fast)
    slow_ema = ema_series(values, slow)
    macd_series = [
        f - s for f, s in zip(fast_ema, slow_ema, strict=True) if f is not None and s is not None
    ]
    if not macd_series:
        return None, None, None
    macd_line = macd_series[-1]
    sig_series = ema_series(macd_series, signal)
    macd_signal = sig_series[-1] if sig_series else None
    macd_hist = (macd_line - macd_signal) if macd_signal is not None else None
    return macd_line, macd_signal, macd_hist


def wilder_rsi(values: Sequence[float], period: int = 14) -> float | None:
    """Compute Wilder's Relative Strength Index over daily closes."""
    if period <= 0 or len(values) <= period:
        return None
    deltas = [values[i] - values[i - 1] for i in range(1, len(values))]
    gains = [max(d, 0.0) for d in deltas]
    losses = [max(-d, 0.0) for d in deltas]
    avg_gain = sum(gains[:period]) / period
    avg_loss = sum(losses[:period]) / period
    for gain, loss in zip(gains[period:], losses[period:], strict=True):
        avg_gain = (avg_gain * (period - 1) + gain) / period
        avg_loss = (avg_loss * (period - 1) + loss) / period
    if avg_gain == 0 and avg_loss == 0:
        return 50.0
    if avg_loss == 0:
        return 100.0
    rs = avg_gain / avg_loss
    return 100.0 - (100.0 / (1.0 + rs))


def log_return_volatility(
    values: Sequence[float], window: int = 30
) -> tuple[float | None, float | None]:
    """Compute daily log-return volatility (%) and annualized volatility (% via sqrt(365))."""
    log_rets = [
        math.log(values[i] / values[i - 1])
        for i in range(1, len(values))
        if values[i] > 0 and values[i - 1] > 0
    ]
    recent = log_rets[-window:]
    if window < 2 or len(recent) < window:
        return None, None
    daily_std = statistics.stdev(recent)
    daily_pct = daily_std * 100.0
    ann_pct = daily_std * math.sqrt(365.0) * 100.0
    return daily_pct, ann_pct


def max_drawdown_pct(values: Sequence[float]) -> float | None:
    """Compute peak-to-trough maximum drawdown as a non-positive percentage."""
    positives = [v for v in values if v > 0]
    if len(positives) < 2:
        return None
    peak = positives[0]
    worst = 0.0
    for price in positives[1:]:
        if price > peak:
            peak = price
        dd = (price - peak) / peak * 100.0
        if dd < worst:
            worst = dd
    return worst


def classify_regime(
    current: float,
    sma30: float | None,
    sma50: float | None,
    macd_hist: float | None,
    rsi14: float | None,
) -> str:
    if sma30 is None:
        return "Insufficient Data"
    if rsi14 is not None and rsi14 <= 30.0 and current < sma30:
        return "Oversold Bounce Watch"
    if rsi14 is not None and rsi14 >= 70.0 and current > sma30:
        return "Overbought Pullback Risk"
    if current > sma30 and (sma50 is None or sma30 >= sma50) and (macd_hist is None or macd_hist >= 0):
        return "Bullish Uptrend"
    if current < sma30 and (sma50 is None or sma30 <= sma50) and (macd_hist is None or macd_hist <= 0):
        return "Bearish Downtrend"
    return "Consolidation / Transition"


def _sma(values: Sequence[float], period: int) -> float | None:
    return sum(values[-period:]) / period if len(values) >= period else None


def _return_pct(values: Sequence[float], lookback: int) -> float | None:
    if len(values) > lookback and values[-1 - lookback] > 0:
        prev = values[-1 - lookback]
        return (values[-1] - prev) / prev * 100.0
    return None


def compute_technicals(
    daily_prices: Sequence[float], daily_volumes: Sequence[float]
) -> TechnicalIndicators:
    if not daily_prices:
        return TechnicalIndicators()

    n_days = len(daily_prices)
    current = daily_prices[-1]
    sma7 = _sma(daily_prices, 7)
    sma14 = _sma(daily_prices, 14)
    sma30 = _sma(daily_prices, 30)
    sma50 = _sma(daily_prices, 50)

    ema12_list = ema_series(daily_prices, 12)
    ema26_list = ema_series(daily_prices, 26)
    ema12 = ema12_list[-1]
    ema26 = ema26_list[-1]

    macd_line, macd_signal, macd_hist = macd_values(daily_prices)
    rsi14 = wilder_rsi(daily_prices, 14)
    vol_daily, vol_ann = log_return_volatility(daily_prices, window=30)

    cones = VolatilityCones(
        days_5_pct=(vol_daily * math.sqrt(5.0)) if vol_daily is not None else None,
        days_10_pct=(vol_daily * math.sqrt(10.0)) if vol_daily is not None else None,
        days_30_pct=(vol_daily * math.sqrt(30.0)) if vol_daily is not None else None,
    )

    zscore = None
    if n_days >= 20:
        win20 = daily_prices[-20:]
        bb_mid = sum(win20) / 20.0
        bb_std = statistics.pstdev(win20)
        zscore = ((current - bb_mid) / bb_std) if bb_std > 0 else 0.0

    ret_90d = _return_pct(daily_prices, 90)

    vol7 = vol30 = vol_trend_pct = None
    if len(daily_volumes) >= 30:
        vol7 = sum(daily_volumes[-7:]) / 7.0
        v30_slice = daily_volumes[-30:]
        vol30 = sum(v30_slice) / len(v30_slice)
        if vol30 > 0:
            vol_trend_pct = (vol7 - vol30) / vol30 * 100.0

    win10 = daily_prices[-10:] if n_days >= 10 else None
    win30 = daily_prices[-30:] if n_days >= 30 else None

    return TechnicalIndicators(
        days_available=n_days,
        regime=classify_regime(current, sma30, sma50, macd_hist, rsi14),
        sma7=sma7,
        sma14=sma14,
        sma30=sma30,
        sma50=sma50,
        ema12=ema12,
        ema26=ema26,
        macd_line=macd_line,
        macd_signal=macd_signal,
        macd_hist=macd_hist,
        rsi14=rsi14,
        bollinger_zscore=zscore,
        max_drawdown_pct=max_drawdown_pct(daily_prices),
        ret_5d=_return_pct(daily_prices, 5),
        ret_10d=_return_pct(daily_prices, 10),
        ret_30d=_return_pct(daily_prices, 30),
        ret_90d=ret_90d,
        vol_daily=vol_daily,
        vol_ann=vol_ann,
        volatility_cones=cones,
        sup10=min(win10) if win10 else None,
        res10=max(win10) if win10 else None,
        sup30=min(win30) if win30 else None,
        res30=max(win30) if win30 else None,
        vol7=vol7,
        vol30=vol30,
        vol_trend_pct=vol_trend_pct,
    )


def compute_trade_zones(daily_prices_90: Sequence[float]) -> TradeZones:
    daily_prices = list(daily_prices_90[-30:])
    if not daily_prices:
        return TradeZones()

    current = daily_prices[-1]
    n_days = len(daily_prices)

    win7 = daily_prices[-7:] if n_days >= 7 else None
    low7, high7 = (min(win7), max(win7)) if win7 else (None, None)
    low30, high30 = (min(daily_prices), max(daily_prices)) if n_days >= 30 else (None, None)
    range_pos_pct = (
        ((current - low30) / (high30 - low30) * 100.0) if high30 > low30 else 50.0
    ) if low30 is not None and high30 is not None else None

    bb_lower = bb_mid = bb_upper = None
    if n_days >= 20:
        win20 = daily_prices[-20:]
        bb_mid = sum(win20) / 20.0
        bb_std = statistics.pstdev(win20)
        bb_upper = bb_mid + 2.0 * bb_std
        bb_lower = max(0.0, bb_mid - 2.0 * bb_std)

    pivot = r1 = s1 = r2 = s2 = None
    if low30 is not None and high30 is not None:
        pivot = (high30 + low30 + current) / 3.0
        r1 = 2.0 * pivot - low30
        s1 = max(0.0, 2.0 * pivot - high30)
        r2 = pivot + (high30 - low30)
        s2 = max(0.0, pivot - (high30 - low30))

    abs_moves = [
        abs(daily_prices[i] - daily_prices[i - 1]) / daily_prices[i - 1] * 100.0
        for i in range(1, n_days)
        if daily_prices[i - 1] > 0
    ][-14:]

    adr14 = stop_buf_pct = stop_s1 = stop_low30 = None
    if n_days >= 15 and len(abs_moves) == 14:
        adr14 = sum(abs_moves) / len(abs_moves)
        stop_buf_pct = 1.5 * adr14
        if s1 is not None and low30 is not None:
            stop_s1 = max(0.0, s1 * (1.0 - stop_buf_pct / 100.0))
            stop_low30 = max(0.0, low30 * (1.0 - stop_buf_pct / 100.0))

    rr_r1_vs_s1 = None
    if s1 is not None and r1 is not None and s1 < current < r1:
        rr_r1_vs_s1 = (r1 - current) / (current - s1)

    return TradeZones(
        low7=low7,
        high7=high7,
        low30=low30,
        high30=high30,
        range_pos_pct=range_pos_pct,
        bb_lower=bb_lower,
        bb_mid=bb_mid,
        bb_upper=bb_upper,
        pivot=pivot,
        s1=s1,
        s2=s2,
        r1=r1,
        r2=r2,
        adr14=adr14,
        stop_buf_pct=stop_buf_pct,
        stop_s1=stop_s1,
        stop_low30=stop_low30,
        risk_reward_r1_vs_s1=rr_r1_vs_s1,
    )
