"""Capture the exact local forecast pipeline definition at issuance."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

from domain.baseline import BASELINE_VERSION

CRYPTO_DIR = Path(__file__).resolve().parent.parent
COMPONENTS = (
    "application/market_service.py",
    "infrastructure/crew/crew_runner.py",
    "infrastructure/crew/llm_factory.py",
    "infrastructure/crew/tools.py",
    "infrastructure/crew/guardrails.py",
    "infrastructure/coingecko_client.py",
    "infrastructure/settings.py",
    "domain/forecast.py",
    "domain/quant.py",
    "domain/baseline.py",
    "requirements.txt",
)


def experiment_fingerprint(model: str, prompt_version: str) -> dict:
    components = {name: hashlib.sha256((CRYPTO_DIR / name).read_bytes()).hexdigest()
                  for name in COMPONENTS}
    definition = {"analysis_model": model, "prompt_version": prompt_version,
                  "baseline_method": BASELINE_VERSION, "components_sha256": components}
    canonical = json.dumps(definition, sort_keys=True, separators=(",", ":"))
    return {**definition, "experiment_id": hashlib.sha256(canonical.encode()).hexdigest()}
