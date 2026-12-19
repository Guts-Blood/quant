"""Synthetic counterexamples for scoring, credit assignment and observation quality."""

from itertools import product
from math import comb, sqrt
from statistics import fmean

from factorlab.evaluation.forecast import paired_brier


def gradient_probe():
    # All samples in a group share one future outcome. The two reports are
    # equally likely at the policy logit where the gradient is measured.
    n, truth = 16, 0.6
    low, high = 0.6, 0.9
    centered = standardized = 0.0
    for outcome, prob in ((0, 1 - truth), (1, truth)):
        # Opposite signs are possible because ratios depend on the outcome.
        diff = 2 * ((low - outcome) ** 2 - (high - outcome) ** 2)
        for k in range(1, n):  # uniform groups have zero centered advantage
            r = k / n
            weight = prob * comb(n, k) / 2**n
            term = weight * r * (1 - r) * diff
            sample_std = abs(diff) * sqrt(n * r * (1 - r) / (n - 1))
            centered += term
            standardized += term / (sample_std + 1e-6)
    return {
        "group_size": n,
        "truth_probability": truth,
        "reports": [low, high],
        "expected_vector_brier": [
            2 * (truth * (1 - p) ** 2 + (1 - truth) * p**2) for p in (low, high)
        ],
        "gradient_for_high_logit": {"centered": centered, "standardized": standardized},
    }


def selection_probe():
    outcomes = {k: {"status": "observed", "outcome": y} for k, y in (("a", 1), ("b", 0))}
    return {
        key: paired_brier(
            {"a": 0.5, "b": 0.5},
            {"A": {"a": 0.6, "b": 0.4}, "B": {"a": 0.8, "b": second}},
            outcomes,
        )
        for key, second in (("full", 0.9), ("abstain", None))
    }


def episode(rho, second_order, signal=None):
    """One unit initially, chosen quantity next, then finish the remaining order."""
    impact = cost = 0
    remaining = 3
    for t in range(3):
        if t == 0:
            quantity = 1
        elif t == 1:
            quantity = second_order(impact if signal is None else signal)
        else:
            quantity = remaining
        if not 0 <= quantity <= remaining:
            raise ValueError("Order exceeds remaining quantity")
        cost += quantity * (impact + quantity / 2)
        remaining -= quantity
        cost += 0.25 * remaining**2
        impact = rho * (impact + quantity)
    return cost


def execution_probe():
    def feedback(z):
        return 1 + z

    regimes = (0, 1)
    paths = {
        name: [episode(rho, policy) for rho in regimes]
        for name, policy in (("immediate", lambda z: 2), ("split", lambda z: 1), ("feedback", feedback))
    }
    paths["independent_signal"] = [episode(r, feedback, s) for r, s in product(regimes, repeat=2)]
    return {key: {"costs": values, "mean": fmean(values)} for key, values in paths.items()}


def run():
    return {"selection": selection_probe(), "execution": execution_probe(), "gradient": gradient_probe()}
