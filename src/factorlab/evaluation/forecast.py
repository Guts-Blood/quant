"""Paired probabilistic evaluation for a predeclared binary event."""

from collections import Counter
from math import isfinite
from statistics import fmean


def probability(value):
    if type(value) not in (int, float) or not 0 <= value <= 1 or not isfinite(value):
        raise ValueError("expected a finite probability in [0, 1]")
    return value


def paired_brier(baseline, predictions, outcomes):
    """Only compare observations shared by both arms and the baseline.

    Each mapping is keyed by subject. A missing arm, an abstention and an
    unavailable outcome have separate denominators. Lower Brier is better.
    """
    if not baseline or set(predictions) != {"A", "B"}:
        raise ValueError("expected a nonempty cohort and arms A and B")
    for mapping in [outcomes, *predictions.values()]:
        if mapping.keys() - baseline.keys():
            raise ValueError("unknown subject")
    counts = Counter()
    losses = []
    for subject, prior in baseline.items():
        probability(prior)
        answer = outcomes.get(subject, {"status": "pending"})
        status = answer["status"]
        if status not in {
            "observed",
            "missing",
            "not_triggered",
            "pending",
            "leaked",
            "late",
        }:
            raise ValueError("unknown outcome status")
        counts[status] += 1
        y = answer.get("outcome")
        if status == "observed":
            if type(y) is not int or y not in (0, 1):
                raise ValueError("invalid binary outcome")
        elif y is not None:
            raise ValueError("unresolved case cannot carry an outcome")
        probs = {"baseline": prior}
        for arm, values in predictions.items():
            if subject not in values:
                counts[f"absent_{arm}"] += 1
            elif values[subject] is None:
                counts[f"abstain_{arm}"] += 1
            else:
                probs[arm] = probability(values[subject])
        if status == "observed" and len(probs) == 3:
            losses.append({k: (v - y) ** 2 for k, v in probs.items()})
    scores = {
        k: fmean(row[k] for row in losses) if losses else None
        for k in ("baseline", "A", "B")
    }
    return {
        "cohort": len(baseline),
        "paired": len(losses),
        "counts": dict(counts),
        "brier": scores,
        "A_minus_B": scores["A"] - scores["B"] if losses else None,
        "baseline_minus_B": scores["baseline"] - scores["B"] if losses else None,
    }
