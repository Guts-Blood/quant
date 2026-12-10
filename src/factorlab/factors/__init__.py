"""Uniform date/symbol factor API backed by small, pure formulas."""
from __future__ import annotations

from collections.abc import Iterable, Mapping

import numpy as np
import pandas as pd

from ..data.panel import prepare_panel
from .broad import (
    capital_efficiency_change, cash_conversion_persistence, industry_price_delay,
    normalized_earnings_yield, operating_margin_improvement, trend_continuity,
    two_year_cash_floor, cash_value_rank_blend,
)
from .earnings import announcement_return, standardized_unexpected_earnings
from .price_volume import (
    low_beta,
    low_downside_volatility,
    low_idiosyncratic_volatility,
    low_max_return,
    low_volatility,
    momentum,
    reversal,
)
from .value import earnings_yield

# New factors add a formula and metadata; execution and account state stay outside.
CATALOG = {
    "reversal": {"columns": ("adj_close",), "function": reversal,
                 "hypothesis": "Recent price changes partially reverse."},
    "momentum": {"columns": ("adj_close",), "function": momentum,
                 "hypothesis": "Intermediate trends persist beyond recent noise."},
    "lowvol": {"columns": ("return",), "function": low_volatility,
               "hypothesis": "Lower realized volatility earns a relative premium."},
    "lowbeta": {"columns": ("return", "market_return"), "function": low_beta,
                "hypothesis": "Lower market beta limits drawdowns more than it lowers returns."},
    "lowdownside": {"columns": ("return",), "function": low_downside_volatility,
                    "hypothesis": "Smaller losses on down days persist and cushion drawdowns."},
    "lowidio": {"columns": ("return", "market_return"), "function": low_idiosyncratic_volatility,
                "hypothesis": "Lower idiosyncratic volatility avoids single-name blowups and "
                              "earns a premium over high-volatility names."},
    "lowmax": {"columns": ("return",), "function": low_max_return,
               "hypothesis": "Lottery-like stocks with extreme recent daily gains later underperform."},
    "value": {"columns": ("pe_ttm",), "function": earnings_yield,
              "hypothesis": "Higher positive trailing earnings yield predicts returns."},
    "normalized_earnings_yield": {
        "columns": ("annual_parent_profit", "prior_annual_parent_profit", "two_year_prior_parent_profit", "market_cap"),
        "function": normalized_earnings_yield,
        "hypothesis": "At similar trailing earnings yields, sustainable earnings better identify cheap stocks.",
    },
    "operating_margin_improvement": {
        "columns": ("ttm_operating_profit", "ttm_revenue", "prior_year_ttm_operating_profit", "prior_year_ttm_revenue"),
        "function": operating_margin_improvement,
        "hypothesis": "At similar operating improvements, weak recent relative returns can indicate underreaction.",
    },
    "cash_conversion_persistence": {
        "columns": ("cash_conversion_quality", "previous_year_cash_conversion_quality"),
        "function": cash_conversion_persistence,
        "hypothesis": "Repeated positive cash-flow-minus-profit predicts sustained cash generation.",
    },
    "two_year_cash_floor": {
        "columns": ("current_cfo", "current_profit", "prior_cfo", "prior_profit"),
        "function": two_year_cash_floor,
        "hypothesis": "The weaker cash-conversion year distinguishes repeated from one-off cash backing.",
    },
    "cash_value_rank_blend": {
        "columns": ("ep_percentile", "cash_percentile"),
        "function": cash_value_rank_blend,
        "hypothesis": "Profitability backed by operating cash improves the forward ranking of earnings yield.",
    },
    "capital_efficiency_change": {
        "columns": ("selected_operating_assets", "annual_revenue", "three_year_prior_operating_assets", "three_year_prior_revenue"),
        "function": capital_efficiency_change,
        "hypothesis": "At similar sales growth, a lower additional capital requirement predicts stronger cash generation.",
    },
    "trend_continuity": {
        "columns": ("industry_excess_return",), "function": trend_continuity,
        "hypothesis": "At similar cumulative returns, frequent industry outperformance is more persistent.",
    },
    "industry_price_delay": {
        "columns": ("contemporaneous_r2", "industry_lags_r2"), "function": industry_price_delay,
        "hypothesis": "Prices historically slow to absorb industry news respond after an industry move.",
    },
    # Event factors: called on one symbol's quarterly filings or announcement window, not via compute().
    "sue": {"columns": ("parent_netprofit_ytd",), "basis": "fiscal_quarter",
            "function": standardized_unexpected_earnings,
            "hypothesis": "Prices underreact to quarterly profit changes that are large "
                          "relative to their own history."},
    "announcement_return": {"columns": ("industry_excess_return",), "basis": "announcement",
                            "function": announcement_return,
                            "hypothesis": "The first price reaction to a periodic report "
                                          "continues in the same direction."},
}


def compute(panel: pd.DataFrame, name: str, *, calendar: Iterable,
            parameters: Mapping | None = None) -> pd.DataFrame:
    """Return date, symbol, factor, value and missing_reason on the given calendar.

    Scores use information at each session's close; execution must occur later.
    Numeric inputs must already reflect the appropriate historical data vintage.
    No future-return columns are passed to a factor formula.
    """
    if name not in CATALOG:
        raise ValueError(f"unknown factor {name!r}; choose from {sorted(CATALOG)}")
    spec = CATALOG[name]
    if spec.get("basis", "session") != "session":
        raise ValueError(f"{name} uses {spec['basis']} inputs; call CATALOG[{name!r}]['function'] "
                         "on one symbol's series instead of compute()")
    columns = tuple(spec["columns"])
    aligned = prepare_panel(panel, calendar=calendar, required=columns)
    outputs = []
    for symbol, group in aligned.groupby("symbol", sort=True):
        history = group.set_index("date")
        present = history[list(columns)].notna().all(axis=1)
        values = spec["function"](*(history[c] for c in columns), **dict(parameters or {}))
        values = values.where(history["observed"] & present)
        if np.isinf(values.to_numpy()).any():
            raise ValueError(f"nonfinite output from {name}")
        reason = pd.Series("", index=history.index, dtype="object")
        reason.loc[values.isna()] = "insufficient_history_or_missing_window"
        reason.loc[~present] = "missing_input"
        if name == "value":
            pe = history[columns[0]]
            reason.loc[pe.notna() & (pe <= 0)] = "nonpositive_pe"
        reason.loc[~history["observed"]] = "missing_observation"
        outputs.append(pd.DataFrame({
            "date": history.index, "symbol": symbol, "factor": name,
            "value": values.to_numpy(), "missing_reason": reason.to_numpy(),
        }))
    return pd.concat(outputs, ignore_index=True).sort_values(
        ["date", "symbol"], kind="stable"
    ).reset_index(drop=True)


__all__ = ["CATALOG", "compute", "reversal", "momentum", "low_volatility", "low_beta",
           "low_downside_volatility", "low_idiosyncratic_volatility", "low_max_return",
           "earnings_yield", "standardized_unexpected_earnings", "announcement_return",
           "normalized_earnings_yield", "operating_margin_improvement", "cash_conversion_persistence",
           "capital_efficiency_change", "trend_continuity", "industry_price_delay",
           "two_year_cash_floor", "cash_value_rank_blend"]
