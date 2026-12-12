"""Unit tests for the pure quantitative finance engine."""
from __future__ import annotations

import math
import statistics
import sys
import unittest
from pathlib import Path

CRYPTO_DIR = Path(__file__).resolve().parent.parent
if str(CRYPTO_DIR) not in sys.path:
    sys.path.insert(0, str(CRYPTO_DIR))

from domain.quant import (  # noqa: E402
    classify_regime,
    collapse_daily_series,
    completed_closes_from_midnight_samples,
    compute_technicals,
    compute_trade_zones,
    ema_series,
    log_return_volatility,
    macd_values,
    max_drawdown_pct,
    wilder_rsi,
)


class QuantEngineTests(unittest.TestCase):
    def test_midnight_sample_maps_to_previous_utc_close(self) -> None:
        from datetime import date

        points = [[1765324800000, 101.0], [1765328400000, 102.0]]  # 2025-12-10 00:00 and 01:00 UTC
        closes = completed_closes_from_midnight_samples(points, date(2025, 12, 10))
        self.assertEqual([(p.date, p.price) for p in closes], [("2025-12-09", 101.0)])

    def test_collapse_daily_series_deduplicates_utc_days_sorted(self) -> None:
        points = [
            [1700092800_000, 102.0],  # 2023-11-16 00:00 UTC
            [1700006400_000, 100.0],  # 2023-11-15 00:00 UTC
            [1700049600_000, 105.5],  # 2023-11-15 12:00 UTC (latest for Nov 15)
        ]
        collapsed = collapse_daily_series(points)
        self.assertEqual(len(collapsed), 2)
        self.assertEqual(collapsed[0].date, "2023-11-15")
        self.assertEqual(collapsed[0].price, 105.5)
        self.assertEqual(collapsed[1].date, "2023-11-16")
        self.assertEqual(collapsed[1].price, 102.0)

    def test_ema_series_linear_and_exact_seed(self) -> None:
        prices = [10.0, 11.0, 12.0, 13.0, 14.0]
        emas = ema_series(prices, 3)
        self.assertEqual(emas[:2], [None, None])
        self.assertAlmostEqual(emas[2], 11.0)
        k = 2.0 / 4.0
        expected_3 = 13.0 * k + 11.0 * (1 - k)
        self.assertAlmostEqual(emas[3], expected_3)

        self.assertEqual(ema_series([1.0, 2.0], 5), [None, None])

    def test_macd_values_positive_in_uptrend(self) -> None:
        uptrend = [100.0 + i * 2.0 for i in range(60)]
        macd_line, sig, hist = macd_values(uptrend)
        self.assertIsNotNone(macd_line)
        self.assertIsNotNone(sig)
        self.assertIsNotNone(hist)
        self.assertGreater(macd_line, 0.0)
        self.assertGreater(sig, 0.0)

    def test_wilder_rsi_edge_cases(self) -> None:
        up = [float(i) for i in range(1, 30)]
        down = [float(100 - i) for i in range(1, 30)]
        flat = [50.0] * 30
        self.assertEqual(wilder_rsi(up, 14), 100.0)
        self.assertEqual(wilder_rsi(down, 14), 0.0)
        self.assertEqual(wilder_rsi(flat, 14), 50.0)
        self.assertIsNone(wilder_rsi([1.0, 2.0, 3.0], 14))

    def test_log_return_volatility_and_cones(self) -> None:
        # Build explicit alternating series so daily log returns are non-zero
        alt = [100.0]
        for i in range(1, 40):
            alt.append(alt[-1] * (1.02 if i % 2 == 1 else 0.985))
        daily_pct, ann_pct = log_return_volatility(alt, window=30)
        self.assertIsNotNone(daily_pct)
        self.assertIsNotNone(ann_pct)
        self.assertAlmostEqual(ann_pct, daily_pct * math.sqrt(365.0), places=6)

        tech = compute_technicals(alt, [1_000_000.0] * 40)
        self.assertIsNotNone(tech.volatility_cones.days_5_pct)
        self.assertAlmostEqual(
            tech.volatility_cones.days_10_pct,
            tech.vol_daily * math.sqrt(10.0),
            places=6,
        )
        self.assertEqual(log_return_volatility([100.0] * 30, window=30), (None, None))

    def test_max_drawdown_pct(self) -> None:
        prices = [100.0, 120.0, 90.0, 60.0, 110.0]
        mdd = max_drawdown_pct(prices)
        self.assertAlmostEqual(mdd, -50.0, places=4)
        self.assertEqual(max_drawdown_pct([10.0, 20.0, 30.0]), 0.0)

    def test_trade_zones_bollinger_ddof0_and_pivots(self) -> None:
        prices = [100.0 + float(i % 5) for i in range(31)]
        zones = compute_trade_zones(prices)
        win20 = prices[-20:]
        expected_mid = sum(win20) / 20.0
        expected_std = statistics.pstdev(win20)
        self.assertAlmostEqual(zones.bb_mid, expected_mid, places=6)
        self.assertAlmostEqual(zones.bb_upper, expected_mid + 2.0 * expected_std, places=6)
        self.assertAlmostEqual(zones.bb_lower, expected_mid - 2.0 * expected_std, places=6)

        expected_pivot = (zones.high30 + zones.low30 + prices[-1]) / 3.0
        self.assertAlmostEqual(zones.pivot, expected_pivot, places=6)
        self.assertGreater(zones.r1, zones.pivot)
        self.assertLess(zones.s1, zones.pivot)

    def test_trade_zones_use_exact_windows_and_require_history(self) -> None:
        prices = [1.0] + [100.0] * 30
        zones = compute_trade_zones(prices)
        self.assertEqual(zones.low30, 100.0)
        self.assertEqual(zones.low7, 100.0)
        short = compute_trade_zones([100.0, 101.0])
        self.assertIsNone(short.low7)
        self.assertIsNone(short.low30)
        self.assertIsNone(short.pivot)
        self.assertIsNone(short.adr14)
        self.assertIsNone(compute_technicals([100.0] * 9, []).sup10)
        self.assertIsNone(compute_technicals([100.0] * 29, []).sup30)

    def test_classify_regime(self) -> None:
        self.assertEqual(classify_regime(110.0, 100.0, 95.0, 1.2, 55.0), "Bullish Uptrend")
        self.assertEqual(classify_regime(90.0, 100.0, 105.0, -1.2, 42.0), "Bearish Downtrend")
        self.assertEqual(classify_regime(85.0, 100.0, 105.0, -1.2, 24.0), "Oversold Bounce Watch")
        self.assertEqual(classify_regime(130.0, 100.0, 95.0, 2.0, 76.0), "Overbought Pullback Risk")
        self.assertEqual(classify_regime(100.0, None, None, None, None), "Insufficient Data")

    def test_insufficient_history_does_not_label_short_return_as_90d(self) -> None:
        tech = compute_technicals([100.0 + i for i in range(90)], [1000.0] * 90)
        self.assertIsNone(tech.ret_90d)
        self.assertIsNone(compute_technicals([100.0] * 20, [1000.0] * 20).vol_trend_pct)

    def test_invalid_market_points_are_dropped(self) -> None:
        points = collapse_daily_series([[1700006400000, 100.0], [1700092800000, float("nan")], [1700179200000, -1.0]])
        self.assertEqual(len(points), 1)


if __name__ == "__main__":
    unittest.main()
