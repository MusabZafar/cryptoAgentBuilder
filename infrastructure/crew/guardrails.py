"""Deterministic CrewAI task output guardrails."""

import re
import math
from typing import Any
from datetime import date, datetime, timedelta, timezone

from domain.forecast import direction_labels, parse_forecast_rows, validate_forecast_geometry

_HORIZONS = (r"\b5[\s-]*day", r"\b10[\s-]*day", r"\b(?:1[\s-]*month|30[\s-]*day)")
_PRICE = re.compile(r"\$\s*\d[\d,]*(?:\.\d+)?")


def _horizon_lines(text: str, min_prices: int = 0) -> list[str | None]:
    lines = text.splitlines()
    return [next((line for line in lines if re.search(pattern, line, re.I)
                  and len(_PRICE.findall(line)) >= min_prices
                  and (min_prices == 0 or len(direction_labels(line)) == 1)), None)
            for pattern in _HORIZONS]


def _extract_text(result: Any) -> str:
    raw = getattr(result, "raw", None)
    return (raw if isinstance(raw, str) else str(result)).strip()


def validate_prediction_output(result: Any, origin_price: float | None = None,
                               require_probability: bool = False) -> tuple[bool, Any]:
    text = _extract_text(result)
    lower = text.lower()
    issues: list[str] = []

    try:
        rows = parse_forecast_rows(text, job_id="validation", coin="validation", issued_at=datetime.now(timezone.utc), origin_date="2000-01-01", origin_price=origin_price or 1)
        if origin_price is not None:
            validate_forecast_geometry(rows)
        if require_probability and any(row.p_increase is None for row in rows):
            issues.append("include P(Increase) as a numeric percentage on every horizon row")
    except ValueError as exc:
        issues.append(str(exc))
    if "financial advice" not in lower and "informational" not in lower:
        issues.append("include a brief 'not financial advice' disclaimer")

    if issues:
        return False, "Prediction output must " + "; ".join(issues) + "."
    return True, text


def validate_buy_sell_output(result: Any) -> tuple[bool, Any]:
    text = _extract_text(result)
    lower = text.lower()
    issues: list[str] = []

    if not re.search(r"\b(?:current signal|current action)\s*:\s*(?:buy|sell|wait|hold)\b", lower):
        issues.append("state a clear current signal (BUY, SELL, or WAIT / HOLD)")
    if not re.search(r"\b(stop[\s-]*loss|invalidation)\b[^\n]*\$\s*\d", text, re.I):
        issues.append("specify a concrete stop-loss or invalidation price level")
    if "buy" not in lower or ("sell" not in lower and "take-profit" not in lower and "take profit" not in lower):
        issues.append("specify both buy zone/triggers and sell/take-profit zone/triggers")
    if "financial advice" not in lower and "informational" not in lower:
        issues.append("include a brief 'not financial advice' disclaimer")

    if issues:
        return False, "Buy/sell strategy output must " + "; ".join(issues) + "."
    return True, text


def validate_report_output(result: Any) -> tuple[bool, Any]:
    text = _extract_text(result)
    lower = text.lower()
    issues: list[str] = []

    if len(text) < 300:
        issues.append("provide a complete markdown report (at least 300 characters)")
    for label, line in zip(("5-day", "10-day", "1-month"), _horizon_lines(text, min_prices=2), strict=True):
        if line is None or len(direction_labels(line)) != 1 or len(_PRICE.findall(line)) < 2:
            issues.append(f"include a {label} forecast row with direction and USD price")
    if not (
        "buy" in lower
        and "sell" in lower
        and re.search(r"\b(stop[\s-]*loss|invalidation)\b", lower)
    ):
        issues.append("include the Buy & Sell Timing Plan with stop-loss/invalidation levels")
    if "financial advice" not in lower and "informational" not in lower:
        issues.append("end with a 'not financial advice' disclaimer")

    if issues:
        return False, "Final report must " + "; ".join(issues) + "."
    return True, text


def validate_report_consistency(prediction: str, report: str, origin_date: date | None = None) -> None:
    """Reject changed directions, ranges, or UTC target dates in the final report."""
    predicted = _horizon_lines(prediction, min_prices=3)
    reported = _horizon_lines(report, min_prices=2)
    for label, horizon, source, final in zip(
        ("5-day", "10-day", "1-month"), (5, 10, 30), predicted, reported, strict=True
    ):
        if source is None or final is None:
            raise ValueError(f"Missing {label} forecast in prediction or report")
        source_direction = direction_labels(source)
        final_direction = direction_labels(final)
        if len(source_direction) != 1 or len(final_direction) != 1 or source_direction[0].lower() != final_direction[0].lower():
            raise ValueError(f"Final report changed the {label} direction")
        source_prices = [float(value.replace(",", "").removeprefix("$").strip()) for value in _PRICE.findall(source)[:2]]
        final_prices = [float(value.replace(",", "").removeprefix("$").strip()) for value in _PRICE.findall(final)[:2]]
        if len(source_prices) != 2 or len(final_prices) != 2 or any(
            not math.isclose(a, b, rel_tol=0.001, abs_tol=0.01)
            for a, b in zip(source_prices, final_prices, strict=True)
        ):
            raise ValueError(f"Final report changed the {label} price range")
        if origin_date is not None:
            target = (origin_date + timedelta(days=horizon)).isoformat()
            if target not in final:
                raise ValueError(f"Final report must label the {label} target date {target} UTC")
        source_probability = re.search(r"\bP\s*\(\s*Increase\s*\)\s*[:=]\s*(\d{1,3}(?:\.\d+)?)\s*%", source, re.I)
        if source_probability:
            final_probability = re.search(r"\bP\s*\(\s*Increase\s*\)\s*[:=]\s*(\d{1,3}(?:\.\d+)?)\s*%", final, re.I)
            if final_probability is None or float(final_probability[1]) != float(source_probability[1]):
                raise ValueError(f"Final report changed the {label} increase probability")
