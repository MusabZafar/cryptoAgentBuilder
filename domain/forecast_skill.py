"""Prespecified, conservative diagnostic of prospective paired forecast skill."""
from __future__ import annotations

import math
from datetime import date, timedelta


def paired_skill_diagnostic(
    observations: list[tuple[date, float, float]], horizon: int, family_tests: int = 3,
) -> dict:
    """Use nonoverlapping origins and an exact one-sided paired sign test.

    The binomial reference assumes independent win signs; market dependence may
    remain even after spacing, so this is not an investment approval test.
    """
    if horizon not in (5, 10, 30):
        raise ValueError("Unsupported horizon")
    if family_tests < 3:
        raise ValueError("At least three horizon tests belong to the family")
    selected = []
    last_target = None
    for origin, agent_error, benchmark_error in sorted(observations):
        if not all(math.isfinite(x) and x >= 0 for x in (agent_error, benchmark_error)):
            raise ValueError("Errors must be finite and nonnegative")
        if last_target is None or origin > last_target:
            selected.append((agent_error, benchmark_error))
            last_target = origin + timedelta(days=horizon)
    wins = sum(agent < benchmark for agent, benchmark in selected)
    losses = sum(agent > benchmark for agent, benchmark in selected)
    ties = len(selected) - wins - losses
    effective_n = wins + losses
    one_sided_p = (sum(math.comb(effective_n, k) for k in range(wins, effective_n + 1))
                   / 2**effective_n) if effective_n else None
    agent_mape = sum(a for a, _ in selected) / len(selected) if selected else None
    benchmark_mape = sum(b for _, b in selected) / len(selected) if selected else None
    return {
        "horizon": horizon, "nonoverlapping_n": len(selected),
        "wins": wins, "losses": losses, "ties": ties,
        "agent_mape": agent_mape, "benchmark_mape": benchmark_mape,
        "one_sided_sign_p": one_sided_p,
        "family_tests": family_tests,
        "diagnostic_pass": (effective_n >= 30 and one_sided_p <= 0.05 / family_tests
                            and agent_mape < benchmark_mape),
        "assumption": "Win signs treated as independent after horizon spacing; residual market dependence possible",
    }
