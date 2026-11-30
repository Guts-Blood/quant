"""Pure daily price/volume factors; positive scores always rank first.

Inputs are one symbol's Series on an explicit trading-session calendar, in
ascending order. Missing sessions must be present as NaN. Prices are adjusted
consistently by the data layer; return inputs are decimal simple returns.
These functions perform no I/O and never fill missing observations.
"""
from __future__ import annotations

from numbers import Integral

import numpy as np
import pandas as pd


def _window(value: int, name: str, minimum: int = 1) -> int:
    if isinstance(value, bool) or not isinstance(value, Integral) or value < minimum:
        raise ValueError(f"{name} must be an integer >= {minimum}")
    return int(value)


def _values(series: pd.Series, *, prices: bool = False) -> pd.Series:
    if not isinstance(series, pd.Series):
        raise TypeError("factor input must be a pandas Series")
    if not series.index.is_unique or not series.index.is_monotonic_increasing:
        raise ValueError("factor input index must be unique and ascending")
    values = pd.to_numeric(series, errors="raise").astype(float).copy()
    if np.isinf(values.to_numpy()).any():
        raise ValueError("factor input contains infinite values")
    if prices and (values.dropna() <= 0).any():
        raise ValueError("observed prices must be positive")
    return values


def reversal(prices: pd.Series, window: int = 5) -> pd.Series:
    """Negative trailing simple return, matching the original pilot formula."""
    window = _window(window, "window")
    values = _values(prices, prices=True)
    return (1.0 - values / values.shift(window)).rename("value")


def momentum(prices: pd.Series, lookback: int = 60, skip: int = 5) -> pd.Series:
    """Return from t-lookback to t-skip, excluding the recent skip sessions."""
    lookback = _window(lookback, "lookback")
    skip = _window(skip, "skip", minimum=0)
    if skip >= lookback:
        raise ValueError("skip must be smaller than lookback")
    values = _values(prices, prices=True)
    return (values.shift(skip) / values.shift(lookback) - 1.0).rename("value")


def low_volatility(returns: pd.Series, window: int = 20) -> pd.Series:
    """Negative rolling sample standard deviation (ddof=1), in decimal units."""
    window = _window(window, "window", minimum=2)
    values = _values(returns)
    if (values.dropna() < -1.0).any():
        raise ValueError("simple returns cannot be smaller than -1")
    return (-values.rolling(window, min_periods=window).std(ddof=1)).rename("value")


def _returns(series: pd.Series) -> pd.Series:
    values = _values(series)
    if (values.dropna() < -1.0).any():
        raise ValueError("simple returns cannot be smaller than -1")
    return values


def _jointly_observed(*series: pd.Series) -> list[pd.Series]:
    """Validate return inputs and blank every session where any input is missing."""
    values = [_returns(item) for item in series]
    index = values[0].index
    if any(not item.index.equals(index) for item in values[1:]):
        raise ValueError("factor inputs must share one index")
    present = pd.concat(values, axis=1).notna().all(axis=1)
    return [item.where(present) for item in values]


def low_beta(returns: pd.Series, market: pd.Series, window: int = 60) -> pd.Series:
    """Negative rolling OLS slope on the market return over complete joint windows."""
    window = _window(window, "window", minimum=3)
    stock, index = _jointly_observed(returns, market)
    rolling = index.rolling(window, min_periods=window)
    variance = rolling.var(ddof=1)
    covariance = stock.rolling(window, min_periods=window).cov(index, ddof=1)
    return (-covariance / variance.where(variance > 0)).rename("value")


def low_downside_volatility(returns: pd.Series, window: int = 60) -> pd.Series:
    """Negative root mean square of returns below zero (semideviation, divisor n)."""
    window = _window(window, "window", minimum=2)
    downside = _returns(returns).clip(upper=0.0)
    mean_square = (downside**2).rolling(window, min_periods=window).mean()
    return (-np.sqrt(mean_square)).rename("value")


def low_idiosyncratic_volatility(returns: pd.Series, market: pd.Series,
                                 window: int = 60) -> pd.Series:
    """Negative residual standard deviation of a rolling one-factor market regression.

    The residual variance uses n - 2 degrees of freedom (intercept and slope).
    """
    window = _window(window, "window", minimum=4)
    stock, index = _jointly_observed(returns, market)
    stock_var = stock.rolling(window, min_periods=window).var(ddof=1)
    index_var = index.rolling(window, min_periods=window).var(ddof=1)
    covariance = stock.rolling(window, min_periods=window).cov(index, ddof=1)
    explained = covariance**2 / index_var.where(index_var > 0)
    residual = (stock_var - explained).clip(lower=0.0) * (window - 1) / (window - 2)
    return (-np.sqrt(residual)).rename("value")


def low_max_return(returns: pd.Series, window: int = 20, top: int = 5) -> pd.Series:
    """Negative mean of the largest daily returns in each complete window."""
    window = _window(window, "window")
    top = _window(top, "top")
    if top > window:
        raise ValueError("top must not exceed window")
    values = _returns(returns)
    raw = values.to_numpy()
    result = np.full(len(raw), np.nan)
    if len(raw) >= window:
        windows = np.lib.stride_tricks.sliding_window_view(raw, window)
        complete = ~np.isnan(windows).any(axis=1)
        largest = np.sort(windows, axis=1)[:, -top:].mean(axis=1)
        result[window - 1:] = np.where(complete, -largest, np.nan)
    return pd.Series(result, index=values.index, name="value")
