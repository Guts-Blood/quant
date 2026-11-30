"""T-PREANN pilot: drift after the first preliminary profit disclosure of tech stocks.

An event is the earliest performance forecast or express report for a stock and report period
that precedes the formal report. Its disclosed year-to-date parent net profit replaces the
formal value in SUE, using formal-filing history released before the disclosure. Labels,
grouping, placebo, account and costs follow the T-SUE pilot so the two are comparable.
Protocol: ``configs/market-data/tech-preann-pilot.json``.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import subprocess

import duckdb
import numpy as np
import pandas as pd

from experiments.tech_sue import (
    ROOT, account_tables, assign_terciles, attach_market, dense, first_tradable_session, label,
    load_panel, period_spreads, sha256, summarize_spreads,
)
from factorlab.factors.earnings import seasonal_change, standardized_unexpected_earnings

CONFIG = ROOT / "configs/market-data/tech-preann-pilot.json"
SIGNALS = ("sue", "sue_price", "announcement_return")
CLOSE = pd.Timedelta(hours=15)


def forecast_value(f: pd.DataFrame) -> pd.Series:
    """Midpoint of the amount range; one bound if only one is given; else prior-year x (1 + growth)."""
    amount = f[["predict_amt_lower", "predict_amt_upper"]].mean(axis=1, skipna=True)
    growth = f[["add_amp_lower", "add_amp_upper"]].mean(axis=1, skipna=True)
    implied = (f.preyear_same_period * (1 + growth / 100)).where(f.preyear_same_period > 0)
    return amount.where(amount.notna(), implied)


def availability(records: pd.DataFrame, ann: pd.DataFrame, kind: str) -> pd.DataFrame:
    """Release moment from a same-day matched announcement of this kind, else 15:00 on the notice date."""
    matched = ann[ann.kind.eq(kind)].copy()
    matched["moment"] = matched[["display_time", "entry_time"]].max(axis=1)
    first = matched.groupby(["code", "notice_date"]).moment.min().rename("matched_time")
    out = records.join(first, on=["code", "notice_date"])
    out["available"] = out.matched_time.fillna(out.notice_date + CLOSE)
    out["timing"] = np.where(out.matched_time.notna(), "matched", "notice_close")
    return out


def formal_availability(filings: pd.DataFrame) -> pd.DataFrame:
    f = filings.copy()
    lag = (f.release_time.dt.normalize() - f.notice_date).dt.days
    f["formal_available"] = f[["release_time", "notice_date"]].max(axis=1).where(lag.between(-2, 1), f.notice_date)
    return f


def build_events(filings, forecasts, express, ann, sessions, cfg):
    forecasts = forecasts.sort_values(["code", "period", "notice_date"])
    forecasts = availability(forecasts, ann, "forecast")
    forecasts["value"] = forecast_value(forecasts)
    express = availability(express.sort_values(["code", "period", "notice_date"]), ann, "express")
    express["value"] = express.parent_netprofit
    cols = ["code", "period", "notice_date", "available", "timing", "value"]
    candidates = pd.concat([forecasts[cols + ["predict_type"]].assign(family="forecast"),
                            express[cols].assign(family="express")], ignore_index=True)
    candidates = candidates[candidates.period.dt.is_quarter_end]
    formal = formal_availability(filings)
    candidates = candidates.merge(formal[["code", "period", "formal_available"]], on=["code", "period"], how="left")
    candidates["before_formal"] = candidates.formal_available.isna() | (candidates.available < candidates.formal_available)
    pre = candidates[candidates.before_formal].sort_values(["code", "period", "available", "family"])
    events = pre.drop_duplicates(["code", "period"], keep="first").reset_index(drop=True)

    sig = cfg["signals"]["sue"]
    history = {code: g.sort_values("period") for code, g in formal.groupby("code")}
    sue, change = np.full(len(events), np.nan), np.full(len(events), np.nan)
    for i, ev in enumerate(events.itertuples()):
        past = history.get(ev.code)
        if past is None or not np.isfinite(ev.value):
            continue
        past = past[(past.period < ev.period) & (past.formal_available < ev.available)]
        ytd = pd.concat([past.set_index("period").parent_netprofit_ytd,
                         pd.Series([ev.value], index=[ev.period])])
        sue[i] = standardized_unexpected_earnings(ytd, window=sig["window"], min_periods=sig["min_periods"]).iloc[-1]
        change[i] = seasonal_change(ytd).iloc[-1]
    events["sue"], events["seasonal_change"] = sue, change
    events["day0"] = first_tradable_session(events.available, sessions)
    first_entry = max(sessions.searchsorted(pd.Timestamp(cfg["events"]["first_entry"])), 1)
    events["status"] = np.where(events.value.isna(), "missing_value",
                       np.where(events.day0 >= len(sessions), "after_data",
                       np.where(events.day0 < first_entry, "before_window", "ok")))
    events["quarter"] = events.period.dt.quarter
    revised = ann[ann.kind.eq("forecast") & ann.title.fillna("").str.contains("修正")]
    revised_keys = set(zip(revised.code, revised.notice_date))
    events["revision_flag"] = events.family.eq("forecast") & pd.Series(
        [k in revised_keys for k in zip(events.code, events.notice_date)], index=events.index)

    # Every dated disclosure, for the confirmation windows: formal reports, forecasts and express reports.
    disclosures = pd.concat([
        formal[["code", "period"]].assign(available=formal.formal_available, kind="formal"),
        forecasts[["code", "period", "available"]].assign(kind="forecast"),
        express[["code", "period", "available"]].assign(kind="express")], ignore_index=True)
    disclosures["day0"] = first_tradable_session(disclosures.available, sessions)
    disclosures = disclosures[disclosures.day0 < len(sessions)]
    return events, disclosures, {"forecast_timing": forecasts.timing.value_counts().to_dict(),
                                 "express_timing": express.timing.value_counts().to_dict(),
                                 "candidates": int(len(candidates)),
                                 "candidates_after_formal": int((~candidates.before_formal).sum())}


def windows_share(sample, marks, excess, excess_oc, codes, cfg, key):
    """Split each top/bottom event's 120-session path into disclosure-window days and the rest."""
    horizon = cfg["labels"]["concentration_horizon"]
    lo, hi = cfg["labels"]["announcement_window"]
    n = excess.shape[1]
    records = []
    for row in sample[sample.tercile.isin(["top", "bottom"])].itertuples():
        s, r = row.entry_sue, codes.get_loc(row.code)
        if s + horizon - 1 >= n or np.isnan(excess_oc[r, s]):
            continue
        path = np.concatenate([[excess_oc[r, s]], excess[r, s + 1:s + horizon]])
        mark = np.zeros(horizon, dtype=bool)
        for d in marks.get(key(row), ()):
            if s < d <= s + horizon - 1:
                for off in range(lo, hi + 1):
                    j = d + off - s
                    if 1 <= j < horizon:
                        mark[j] = True
        records.append({"universe": row.universe, "split": row.split, "tercile": row.tercile,
                        "car_all": np.nansum(path), "car_windows": np.nansum(path[mark]),
                        "window_days": int(mark.sum())})
    frame = pd.DataFrame(records)
    out = []
    for keys, group in frame.groupby(["universe", "split"]):
        means = group.groupby("tercile")[["car_all", "car_windows", "window_days"]].mean()
        spread_all = means.car_all["top"] - means.car_all["bottom"]
        spread_win = means.car_windows["top"] - means.car_windows["bottom"]
        day_share = group.window_days.mean() / horizon
        out.append({"universe": keys[0], "split": keys[1], "events": len(group),
                    "spread_all": spread_all, "spread_in_windows": spread_win,
                    "window_share_of_spread": spread_win / spread_all if spread_all else np.nan,
                    "window_share_of_days": day_share,
                    "concentration_ratio": (spread_win / spread_all) / day_share if spread_all and day_share else np.nan})
    return pd.DataFrame(out)


def decision(summary, conc):
    sel = summary[(summary.signal == "sue") & (summary.universe == "tech") & (summary.split == "selection")].iloc[0]
    c = conc[(conc.universe == "tech") & (conc.split == "selection")].iloc[0]
    drift = bool(max(sel.spread20_t, sel.spread60_t) >= 2)
    concentrated = bool(c.spread_in_windows > 0 and c.concentration_ratio >= 3)
    return {"t20": float(sel.spread20_t), "t60": float(sel.spread60_t), "drift_passes": drift,
            "spread_in_windows": float(c.spread_in_windows), "concentration_ratio": float(c.concentration_ratio),
            "concentration_passes": concentrated, "advance": drift and concentrated}


def run(build: Path, preann: Path, out: Path):
    cfg = json.loads(CONFIG.read_text(encoding="utf-8"))
    out.mkdir(parents=True, exist_ok=True)
    sessions, rows, filings = load_panel(build, cfg)
    with duckdb.connect() as con:
        forecasts = con.execute(f"SELECT * FROM '{preann}/forecasts.parquet'").df()
        express = con.execute(f"SELECT * FROM '{preann}/express.parquet'").df()
        ann = con.execute(f"SELECT code, notice_date, display_time, entry_time, kind, title FROM '{preann}/announcements.parquet'"
                          " WHERE kind IS NOT NULL").df()
    for frame, cols in ((forecasts, ("notice_date", "period")), (express, ("notice_date", "period")),
                        (ann, ("notice_date", "display_time", "entry_time")),
                        (filings, ("notice_date", "period", "release_time"))):
        for col in cols:
            frame[col] = pd.to_datetime(frame[col]).astype("datetime64[ns]")
    codes = pd.Index(sorted(rows.code.unique()))
    n = len(sessions)
    events, disclosures, build_counts = build_events(filings, forecasts, express, ann, sessions, cfg)
    e, excess = attach_market(events, rows, codes, sessions, cfg)
    excess_oc = dense(rows, codes, n, "excess_oc")
    horizons = cfg["labels"]["horizons"]
    e = label(e, excess, excess_oc, codes, horizons)
    holdout = pd.Timestamp(cfg["holdout"]["start"])
    e["entry_date"] = sessions[np.minimum(e.entry_sue.to_numpy(), n - 1)]
    e["split"] = np.where(e.entry_date >= holdout, "holdout", "selection")

    samples = {s: assign_terciles(e, s, cfg) for s in SIGNALS}
    spreads = pd.concat([period_spreads(samples[s], horizons, holdout) for s in SIGNALS], ignore_index=True)
    family = []
    for fam, group in samples["sue"].groupby("family"):
        both = group.groupby(["universe", "period"]).tercile.transform(lambda t: {"top", "bottom"} <= set(t))
        if both.any():
            family.append(period_spreads(group[both].assign(signal=f"sue_{fam}"), horizons, holdout))
    spreads = pd.concat([spreads] + family, ignore_index=True)
    summary = summarize_spreads(spreads, horizons)

    later = {code: np.unique(g.day0.to_numpy()) for code, g in disclosures.groupby("code")}
    formal_day = disclosures[disclosures.kind.eq("formal")].groupby(["code", "period"]).day0.min()
    same_period = {k: (v,) for k, v in formal_day.items()}
    conc = pd.concat([
        windows_share(samples["sue"], later, excess, excess_oc, codes, cfg, lambda r: r.code).assign(windows="all_later"),
        windows_share(samples["sue"], same_period, excess, excess_oc, codes, cfg,
                      lambda r: (r.code, r.period)).assign(windows="same_period_formal")], ignore_index=True)
    account_summary, yearly = account_tables(samples["sue"], rows, codes, sessions, cfg, holdout, out)
    verdict = decision(summary, conc[conc.windows.eq("all_later")])

    counts = e[e.eligible].groupby(["universe", "family", "period"]).size().rename("events").reset_index()
    lead = e[e.universe.eq("tech") & e.eligible].copy()
    formal = formal_availability(filings).set_index(["code", "period"]).formal_available
    lead["lead_days"] = (formal.reindex(pd.MultiIndex.from_frame(lead[["code", "period"]])).to_numpy()
                         - lead.available.to_numpy()) / np.timedelta64(1, "D")

    e.drop(columns=[c for c in e.columns if c.startswith("missing")]).to_csv(out / "events.csv", index=False)
    spreads.to_csv(out / "period_spreads.csv", index=False)
    summary.to_csv(out / "spread_summary.csv", index=False)
    conc.to_csv(out / "concentration.csv", index=False)
    account_summary.to_csv(out / "account_summary.csv", index=False)
    yearly.to_csv(out / "account_yearly.csv", index=False)
    counts.to_csv(out / "event_counts.csv", index=False)
    head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True).stdout.strip()
    dirty = bool(subprocess.run(["git", "status", "--porcelain"], cwd=ROOT, capture_output=True, text=True).stdout)
    receipt = {
        "run_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "config_sha256": sha256(CONFIG), "build_receipt_sha256": sha256(build / "receipt.json"),
        "preann_receipt_sha256": sha256(preann / "receipt.json"),
        "git_head": head, "working_tree_dirty": dirty,
        "event_status": {k: int(v) for k, v in events.status.value_counts().items()},
        "event_family": {k: int(v) for k, v in events[events.status.eq("ok")].family.value_counts().items()},
        "timing": {k: {str(a): int(b) for a, b in v.items()} if isinstance(v, dict) else v for k, v in build_counts.items()},
        "tech_lead_days_median": float(lead.lead_days.median()),
        "forecast_events_from_revision": int(events[events.status.eq("ok")].revision_flag.sum()),
        "sample_sizes": {s: {u: int((samples[s].universe == u).sum()) for u in ("tech", "placebo")} for s in SIGNALS},
        "decision": verdict,
    }
    (out / "receipt.json").write_text(json.dumps(receipt, ensure_ascii=False, indent=2), encoding="utf-8")
    return receipt


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("build", type=Path)
    parser.add_argument("preann", type=Path)
    parser.add_argument("out", type=Path)
    args = parser.parse_args(argv)
    print(json.dumps(run(args.build, args.preann, args.out), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
