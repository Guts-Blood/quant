"""Earnings-surprise factors on point-in-time quarterly filings and announcement windows.

Quarterly inputs are one symbol's year-to-date values indexed by calendar-quarter period ends
in ascending order, using only filings visible at the decision time. Missing quarters stay
missing and are never filled. Announcement inputs are one symbol's daily excess returns on an
explicit session calendar. Positive scores rank first. No function performs I/O.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from .price_volume import _values, _window


def _quarterly(ytd: pd.Series) -> pd.Series:
    if not isinstance(ytd, pd.Series):
        raise TypeError("quarterly input must be a pandas Series")
    index = pd.DatetimeIndex(ytd.index)
    if not index.is_unique or not index.is_monotonic_increasing:
        raise ValueError("quarterly input index must be unique and ascending")
    periods = index.to_period("Q-DEC")
    if not (index.normalize() == periods.end_time.normalize()).all():
        raise ValueError("quarterly input must be indexed by calendar quarter ends")
    values = pd.to_numeric(ytd, errors="raise").astype(float)
    if np.isinf(values.to_numpy()).any():
        raise ValueError("quarterly input contains infinite values")
    full = pd.period_range(periods.min(), periods.max(), freq="Q-DEC") if len(periods) else periods
    return pd.Series(values.to_numpy(), index=periods).reindex(full)


def _restore(result: pd.Series, ytd: pd.Series) -> pd.Series:
    index = pd.DatetimeIndex(ytd.index)
    return pd.Series(result.reindex(index.to_period("Q-DEC")).to_numpy(), index=ytd.index, name="value")


def single_quarter(ytd: pd.Series) -> pd.Series:
    """Quarter flow from year-to-date filings: Q1 as filed, later quarters minus the prior YTD."""
    full = _quarterly(ytd)
    flow = full - full.shift(1)
    first = full.index.quarter == 1
    flow[first] = full[first]
    return _restore(flow, ytd)


def seasonal_change(ytd: pd.Series, lag: int = 4) -> pd.Series:
    """Quarter flow minus the same quarter ``lag`` quarters earlier."""
    lag = _window(lag, "lag")
    flow = _quarterly(single_quarter(ytd))
    return _restore(flow - flow.shift(lag), ytd)


def standardized_unexpected_earnings(ytd: pd.Series, window: int = 8, min_periods: int = 4) -> pd.Series:
    """Seasonal quarter change scaled by the dispersion of earlier seasonal changes.

    SUE_t = (Q_t - Q_{t-4}) / std(change_{t-window} .. change_{t-1}); the current change never
    enters its own scale. Fewer than ``min_periods`` earlier changes, or zero dispersion,
    leaves the score missing.
    """
    window = _window(window, "window", 2)
    min_periods = _window(min_periods, "min_periods", 2)
    if min_periods > window:
        raise ValueError("min_periods must not exceed window")
    change = _quarterly(seasonal_change(ytd))
    scale = change.shift(1).rolling(window, min_periods=min_periods).std()
    return _restore(change / scale.where(scale > 0), ytd)


def announcement_return(excess: pd.Series, events: pd.Series, before: int = 1, after: int = 1) -> pd.Series:
    """Summed excess return over sessions [event - before, event + after].

    ``events`` flags each announcement's first tradable session on the same index. The score is
    placed on the window's last session, when it first becomes known. A missing return inside
    the window, or a window running past the data, leaves the score missing.
    """
    before = _window(before, "before", 0)
    after = _window(after, "after", 0)
    values = _values(excess)
    if not isinstance(events, pd.Series) or not events.index.equals(values.index):
        raise ValueError("events must share the excess-return index")
    width = before + after + 1
    sums = values.rolling(width, min_periods=width).sum().to_numpy()
    out = np.full(len(values), np.nan)
    for position in np.flatnonzero(events.fillna(False).astype(bool).to_numpy()):
        end = position + after
        if position - before >= 0 and end < len(values):
            out[end] = sums[end]
    return pd.Series(out, index=values.index, name="value")
