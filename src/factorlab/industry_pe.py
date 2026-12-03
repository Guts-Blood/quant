"""Monthly CSI 500 industry seats, ranked by the existing trailing earnings yield."""
from __future__ import annotations

import hashlib

import numpy as np
import pandas as pd

from .data.inputs import ResearchData, load_inputs, signal_cutoffs
from .experiments.config import load_config
from .factors import earnings_yield
from .factors.price_volume import _window
from .universe import eligible_universe, membership_mask


def _candidates(data, calendar, signals, next_session, policy):
    if data.membership is None:
        raise ValueError("industry-pe requires dated CSI 500 membership events")
    panel = data.panel.loc[data.panel.date.between(calendar[0], calendar[-1])].copy()
    fields = ["date", "symbol", "industry", "market_cap", "pe_ttm", "return", "close"]
    if not set(fields).issubset(panel):
        raise ValueError(f"industry-pe panel is missing {sorted(set(fields) - set(panel))}")
    mode = data.provenance["availability_mode"]
    clock = data.provenance["signal_time"]
    # Qualification counts tradable raw closes. Adjusted returns only establish
    # the common 20-session coverage of the studied universe; they do not rank it.
    universe = eligible_universe(
        panel.assign(adj_close=panel.close), calendar=calendar, membership=data.membership,
        signal_time=clock, availability_mode=mode, min_history=policy["min_history"],
        liquidity_window=policy["liquidity_window"], min_amount=policy["min_amount"],
    )
    grid = universe.merge(panel[fields], on=["date", "symbol"], how="left",
                          validate="one_to_one", indicator=True)
    window = policy["return_window"]
    observations = grid.groupby("symbol", sort=False)["return"].transform(
        lambda s: s.rolling(window, min_periods=1).count()
    )
    grid = grid.assign(returns_complete=observations.eq(window)).loc[grid.date.isin(signals)].copy()
    complete_roster = grid.groupby("date").member.sum().reindex(signals).eq(500)
    if not complete_roster.all():
        raise ValueError(f"incomplete CSI 500 roster on {complete_roster[~complete_roster].index[0].date()}")
    absent = grid.member & grid["_merge"].ne("both")
    if absent.any():
        row = grid.loc[absent].iloc[0]
        raise ValueError(f"missing CSI 500 member row on {row.date.date()} for {row.symbol}")
    grid["next_member"] = membership_mask(grid, data.membership, signal_time=clock,
                                          availability_mode=mode, effective_dates=next_session)
    industry_known = grid.industry.astype("string").str.strip().fillna("").ne("")
    valid = (grid.eligible & grid.returns_complete & grid.market_cap.gt(0)
             & np.isfinite(grid.market_cap) & industry_known)
    candidates = grid.loc[valid].copy()
    candidates["ep"] = earnings_yield(candidates.pe_ttm)
    return candidates.set_index(["date", "symbol"]).sort_index()


def _select(day, industries, previous, retain_rank):
    # The sorted index breaks ties by code, including missing/nonpositive PE at the bottom.
    ranked = day.sort_values("ep", ascending=False, kind="stable", na_position="last")
    result = {}
    for industry in industries:
        names = ranked.index[ranked.industry.eq(industry)]
        incumbents = names[:retain_rank]
        result[industry] = next((code for code in previous.values() if code in incumbents),
                                names[0] if len(names) else None)
    return result


def target_history(data: ResearchData, *, start, as_of, policy):
    """Replay choices from the sleeve's first signal. Each sheet uses only that close's data."""
    industries = policy["industries"]
    if (not isinstance(industries, list) or len(industries) != 10
            or any(not isinstance(s, str) or not s.strip() for s in industries)
            or len(set(industries)) != len(industries)):
        raise ValueError("industry-pe requires ten distinct named industries with one seat each")
    retain_rank = _window(policy["retain_rank"], "retain_rank")
    warmup = max(_window(policy[k], k) for k in ("min_history", "liquidity_window", "return_window"))
    start, as_of = pd.Timestamp(start), pd.Timestamp(as_of)
    if start > as_of or start not in data.calendar or as_of not in data.calendar:
        raise ValueError("start and as-of must be ordered exchange sessions")
    first, last = data.calendar.get_loc(start), data.calendar.get_loc(as_of)
    if first < warmup - 1 or last + 1 >= len(data.calendar):
        raise ValueError(f"calendar needs {warmup} sessions through the first signal and the next open after as-of")
    calendar = data.calendar[first - warmup + 1:last + 1]
    signals = data.calendar[first:last + 1]
    next_session = dict(zip(signals, data.calendar[first + 1:last + 2], strict=True))
    candidates = _candidates(data, calendar, signals, next_session, policy)
    groups = {day: group.droplevel("date") for day, group in candidates.groupby(level="date", sort=False)}
    empty = candidates.iloc[:0].droplevel("date")
    previous = {}
    previous_month = None
    sheets = []
    for signal in signals:
        day = groups.get(signal, empty)
        month = signal.to_period("M")
        refresh = month != previous_month
        if refresh:
            previous = _select(day, industries, previous, retain_rank)
        seats = []
        cash_seats = 0
        for industry in industries:
            code = previous[industry]
            if code not in day.index or not day.at[code, "next_member"]:
                previous[industry] = None
                cash_seats += 1
                seats.append({"industry": industry, "symbol": None, "target_weight": 0.0,
                              "pe_ttm": None, "reference_close": None})
            else:
                pe = day.at[code, "pe_ttm"]
                seats.append({"industry": industry, "symbol": code, "target_weight": 1 / len(industries),
                              "pe_ttm": float(pe) if pd.notna(pe) else None,
                              "reference_close": float(day.at[code, "close"])})
        sheets.append({"signal_date": signal.date().isoformat(), "trade_date": next_session[signal].date().isoformat(),
                       "monthly_refresh": refresh, "cash_weight": cash_seats / len(industries), "seats": seats})
        previous_month = month
    return sheets


def signal_from_config(path, *, as_of, start=None):
    config, source, raw_config = load_config(path)
    policy = config["strategy"]
    start = pd.Timestamp(start or policy["first_signal"]).date()
    data = load_inputs(config["data"], base_dir=source.parent, as_of=pd.Timestamp(as_of))
    sheet = target_history(data, start=start, as_of=as_of, policy=policy)[-1]
    cutoff = signal_cutoffs([as_of], data.provenance["signal_time"]).iloc[0].tz_convert("Asia/Shanghai")
    return {"strategy": "csi500-industry-pe-monthly", "config_sha256": hashlib.sha256(raw_config).hexdigest(),
            "first_signal": start.isoformat(),
            "signal_cutoff": cutoff.isoformat(), **sheet, "source_id": data.provenance["source_id"],
            "availability_mode": data.provenance["availability_mode"],
            "historical_reconstruction": data.provenance["historical_reconstruction"],
            "inputs": data.provenance["files"]}
