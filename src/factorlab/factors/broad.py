"""Historical characteristics for the six broad cross-sectional pilots.

Inputs to the financial functions are aligned, already published figures. Cross-sectional
industry matching, eligibility and subsequent returns belong to the research callers.
"""

from __future__ import annotations

import pandas as pd


def normalized_earnings_yield(latest, previous, earlier, market_cap):
    """Median of three consecutive published fiscal-year parent profits divided by market cap."""
    profits = pd.concat([latest, previous, earlier], axis=1)
    return profits.median(axis=1, skipna=False) / market_cap.where(market_cap.gt(0))


def operating_margin_improvement(profit, revenue, prior_profit, prior_revenue):
    """Year-on-year change in operating margin on the same reporting basis."""
    return profit / revenue.where(revenue.gt(0)) - prior_profit / prior_revenue.where(
        prior_revenue.gt(0)
    )


def cash_conversion_persistence(current_quality, previous_quality):
    """Among currently cash-backed profits, was the previous year's quality also positive?"""
    complete = current_quality.gt(0) & previous_quality.notna()
    return previous_quality.gt(0).astype(float).where(complete)


def capital_efficiency_change(operating_assets, revenue, prior_assets, prior_revenue):
    """Decrease in selected operating assets per unit of sales over three annual intervals."""
    old = prior_assets / prior_revenue.where(prior_revenue.gt(0))
    new = operating_assets / revenue.where(revenue.gt(0))
    return old - new


def trend_continuity(relative_return, window=105, skip=21, min_observations=100):
    """Share of observed sessions outperforming contemporaneous peers, before the skip window."""
    if window < 1 or skip < 0 or not 1 <= min_observations <= window:
        raise ValueError("Invalid trend history, skip or minimum observation count")
    up = relative_return.gt(0).astype(float).where(relative_return.notna())
    return up.shift(skip).rolling(window, min_periods=min_observations).mean()


def industry_price_delay(contemporaneous_r2, full_r2):
    """Fraction of full-model R-squared contributed by the lagged industry terms.

    Both nested regressions use identical past observations and an intercept. The event's
    later signed industry shock is applied separately by the study.
    """
    valid = full_r2.gt(1e-8) & full_r2.le(1.0 + 1e-10) & contemporaneous_r2.ge(-1e-10)
    valid &= contemporaneous_r2.le(full_r2 + 1e-10)
    return ((full_r2 - contemporaneous_r2) / full_r2.where(valid)).clip(0, 1)


def two_year_cash_floor(current_cfo, current_profit, prior_cfo, prior_profit):
    """Lower cash conversion in two profitable years, on a bounded comparable scale."""

    def conversion(cash, profit):
        denominator = cash.abs() + profit.abs()
        return (cash - profit) / denominator.where(profit.gt(0))

    current = conversion(current_cfo, current_profit)
    prior = conversion(prior_cfo, prior_profit)
    return pd.concat([current, prior], axis=1).min(axis=1, skipna=False)


def cash_value_rank_blend(ep_percentile, cash_percentile):
    """Equal weight of ranks measured on the same contemporaneous eligible stock pool."""
    valid = ep_percentile.between(0, 1) & cash_percentile.between(0, 1)
    return ((ep_percentile + cash_percentile) / 2).where(valid)
