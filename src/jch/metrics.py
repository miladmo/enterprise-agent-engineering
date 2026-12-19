"""Aggregate episode records into condition summaries.

Escalation precision is the share of questions asked about a belief that was
wrong; recall is the share of wrong beliefs that were asked about. Calibration
uses the Brier score (Brier, 1950) and the expected calibration error with ten
equal-width bins (Guo et al., 2017). Confidence intervals are percentile
bootstrap intervals over episodes; paired differences resample the same
episode seeds for both conditions.
"""

from __future__ import annotations

import random
from statistics import mean


def brier(pairs: list[tuple[float, int]]) -> float | None:
    return mean((c - y) ** 2 for c, y in pairs) if pairs else None


def ece(pairs: list[tuple[float, int]], bins: int = 10) -> float | None:
    if not pairs:
        return None
    total = 0.0
    for b in range(bins):
        lo, hi = b / bins, (b + 1) / bins
        sel = [(c, y) for c, y in pairs if (lo <= c < hi) or (b == bins - 1 and c == 1.0)]
        if sel:
            total += len(sel) / len(pairs) * abs(mean(c for c, _ in sel) - mean(y for _, y in sel))
    return total


def _ratio(num: int, den: int) -> float | None:
    return num / den if den else None


def summarize(records: list[dict]) -> dict:
    pairs = [tuple(p) for r in records for p in r["calibration"]]
    q = sum(r["questions"] for r in records)
    return {
        "episodes": len(records),
        "success_rate": mean(r["success"] for r in records),
        "step_accuracy": sum(r["steps_correct"] for r in records) / sum(r["n_steps"] for r in records),
        "questions_per_episode": q / len(records),
        "duplicate_questions_per_episode": mean(r["duplicate_questions"] for r in records),
        "escalation_precision": _ratio(sum(r["wrong_beliefs_asked"] for r in records), q),
        "escalation_recall": _ratio(sum(r["wrong_beliefs_asked"] for r in records),
                                    sum(r["wrong_beliefs"] for r in records)),
        "context_losses_per_episode": mean(r["context_losses"] for r in records),
        "utility_per_episode": mean(r["utility"] for r in records),
        "brier": brier(pairs), "ece": ece(pairs),
        "parse_errors": sum(r.get("parse_errors", 0) for r in records),
    }


def bootstrap_ci(values: list[float], n_boot: int = 2000, level: float = 0.95, seed: int = 0
                 ) -> tuple[float, float]:
    rng = random.Random(seed)
    n = len(values)
    stats = sorted(mean(values[rng.randrange(n)] for _ in range(n)) for _ in range(n_boot))
    lo = stats[int((1 - level) / 2 * n_boot)]
    hi = stats[min(n_boot - 1, int((1 + level) / 2 * n_boot))]
    return lo, hi


def paired_difference(a: list[dict], b: list[dict], key: str, n_boot: int = 2000, seed: int = 0) -> dict:
    """Mean of b minus a on matching seeds, with a percentile bootstrap interval."""
    by_seed = {r["seed"]: r for r in a}
    diffs = [r[key] - by_seed[r["seed"]][key] for r in b if r["seed"] in by_seed]
    if len(diffs) != len(b) or len(diffs) != len(a):
        raise ValueError("Paired comparison needs the same episode seeds in both conditions.")
    lo, hi = bootstrap_ci(diffs, n_boot, seed=seed)
    return {"metric": key, "mean_difference": mean(diffs), "ci95": [lo, hi], "n": len(diffs)}
