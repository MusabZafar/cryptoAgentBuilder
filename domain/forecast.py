"""Typed forecast records extracted from the agent's constrained horizon rows."""
from __future__ import annotations

import re
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field, model_validator

_HORIZONS = ((5, r"\b5[\s-]*day"), (10, r"\b10[\s-]*day"), (30, r"\b(?:1[\s-]*month|30[\s-]*day)"))
_MONEY = re.compile(r"\$\s*([\d,]+(?:\.\d+)?)")


def direction_labels(line: str) -> list[str]:
    """The P(Increase) field is not a second directional forecast."""
    without_probability = re.sub(r"\bP\s*\(\s*Increase\s*\)", "", line, flags=re.I)
    return re.findall(r"\b(increase|decrease)\b", without_probability, re.I)


class ForecastRecord(BaseModel):
    job_id: str
    coin: str
    issued_at: datetime
    origin_date: str
    origin_price: float = Field(gt=0)
    horizon: Literal[5, 10, 30]
    direction: Literal["increase", "decrease"]
    lower: float = Field(gt=0)
    upper: float = Field(gt=0)
    confidence: Literal["low", "medium", "high"]
    invalidation: float = Field(gt=0)
    p_increase: float | None = Field(default=None, ge=0, le=1)

    @model_validator(mode="after")
    def valid_range(self):
        if self.lower > self.upper:
            raise ValueError("Forecast lower bound exceeds upper bound")
        return self


def parse_forecast_rows(text: str, **metadata) -> list[ForecastRecord]:
    records = []
    for horizon, pattern in _HORIZONS:
        matches = []
        for line in text.splitlines():
            if not re.search(pattern, line, re.I):
                continue
            directions = direction_labels(line)
            prices = _MONEY.findall(line)
            confidence = re.search(r"\b(low|medium|high)\b", line, re.I)
            invalidation = re.search(r"\b(invalidation|invalid|below|above)\b[^\n]*\$\s*\d", line, re.I)
            if len(directions) == 1 and len(prices) >= 3 and confidence and invalidation:
                matches.append(line)
        if len(matches) != 1:
            raise ValueError(f"Expected exactly one complete {horizon}-day forecast row, found {len(matches)}")
        line = matches[0]
        directions = direction_labels(line)
        prices = [float(value.replace(",", "")) for value in _MONEY.findall(line)]
        confidence = re.search(r"\b(low|medium|high)\b", line, re.I)
        probability = re.search(r"\bP\s*\(\s*Increase\s*\)\s*[:=]\s*(\d{1,3}(?:\.\d+)?)\s*%", line, re.I)
        records.append(ForecastRecord(
            **metadata, horizon=horizon, direction=directions[0].lower(),
            lower=prices[0], upper=prices[1], confidence=confidence[1].lower(),
            invalidation=prices[-1],
            p_increase=float(probability[1]) / 100 if probability else None,
        ))
    return records


def validate_forecast_geometry(records: list[ForecastRecord]) -> None:
    """Reject directional calls contradicted by their own numeric ranges or invalidation."""
    for row in records:
        midpoint = (row.lower + row.upper) / 2
        if row.direction == "increase":
            valid = midpoint > row.origin_price and row.invalidation < row.origin_price
        else:
            valid = midpoint < row.origin_price and row.invalidation > row.origin_price
        if not valid:
            raise ValueError(f"{row.horizon}-day direction, range, and invalidation disagree")
