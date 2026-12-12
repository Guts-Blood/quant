"""Tech SUE pilot: event drift, disclosure-window concentration, placebo and a fee-adjusted account.

Reads the tables built by ``experiments.tech_sue_data`` and the frozen protocol in
``configs/market-data/tech-sue-pilot.json``. Signals use only filings released before the first
tradable open; labels start at that open. Results go to an output directory with a receipt.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import subprocess

import duckdb
import numpy as np
import pandas as pd

from factorlab.factors.earnings import announcement_return, seasonal_change, standardized_unexpected_earnings

ROOT = Path(__file__).resolve().parents[2]
CONFIG = ROOT / "configs/market-data/tech-sue-pilot.json"
FINANCIAL_L1 = ("S48", "S49")
SIGNALS = ("sue", "sue_price", "announcement_return")
OPEN = pd.Timedelta(hours=9, minutes=30)


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def first_tradable_session(available: pd.Series, session_dates: pd.DatetimeIndex) -> np.ndarray:
    """Index of the first session whose 09:30 open is strictly after each availability time."""
    opens = (session_dates + OPEN).to_numpy()
    times = pd.to_datetime(available).astype("datetime64[ns]").to_numpy()
    return np.searchsorted(opens, times, side="right")


def load_panel(build: Path, cfg: dict):
    with duckdb.connect() as con:
        sessions = con.execute(f"SELECT date FROM '{build}/sessions.parquet' ORDER BY session_index").df().date
        rows = con.execute(f"""SELECT code, date, session_index, amount, is_st, ret, ret_oc, up_limit_open,
                                      float_mcap FROM '{build}/returns.parquet' ORDER BY date, code""").df()
        industries = con.execute(f"SELECT snapshot_date, code, l1, l1_name FROM '{build}/industries.parquet'"
                                 " ORDER BY snapshot_date").df()
        filings = con.execute(f"SELECT * FROM '{build}/filings.parquet' ORDER BY code, period").df()
    sessions = pd.DatetimeIndex(pd.to_datetime(sessions).astype("datetime64[ns]"))
    rows["date"] = pd.to_datetime(rows.date).astype("datetime64[ns]")
    industries["snapshot_date"] = pd.to_datetime(industries.snapshot_date).astype("datetime64[ns]")
    rows = pd.merge_asof(rows, industries, left_on="date", right_on="snapshot_date", by="code",
                         allow_exact_matches=False).drop(columns="snapshot_date")
    rows = rows.sort_values(["code", "date"]).reset_index(drop=True)
    u = cfg["universe"]
    grouped = rows.groupby("code", sort=False)
    rows["mean_amount"] = grouped.amount.transform(
        lambda s: s.rolling(u["liquidity_window"], min_periods=u["liquidity_window"]).mean())
    first = grouped.session_index.transform("min")
    listed = first.eq(0) | (rows.session_index - first >= u["min_listed_sessions"])
    rows["eligible"] = (rows.mean_amount >= u["min_mean_amount"]) & ~rows.is_st & listed & rows.amount.gt(0)
    rows["eligible_prev"] = rows.groupby("code", sort=False).eligible.shift(fill_value=False).astype(bool)
    tech = set(u["tech_l1"])
    rows["universe"] = np.where(rows.l1.isin(tech), "tech",
                       np.where(rows.l1.notna() & ~rows.l1.isin(FINANCIAL_L1), "placebo", ""))
    members = rows[rows.eligible_prev & rows.l1.notna()]
    bench = members.groupby(["session_index", "l1"]).agg(bench_ret=("ret", "mean"), bench_oc=("ret_oc", "mean"))
    rows = rows.join(bench, on=["session_index", "l1"])
    rows["excess"] = rows.ret - rows.bench_ret
    rows["excess_oc"] = rows.ret_oc - rows.bench_oc
    return sessions, rows, filings


def dense(rows: pd.DataFrame, codes: pd.Index, n_sessions: int, column: str, fill=np.nan, dtype=float):
    matrix = np.full((len(codes), n_sessions), fill, dtype=dtype)
    matrix[codes.get_indexer(rows.code), rows.session_index.to_numpy()] = rows[column].to_numpy(dtype=dtype)
    return matrix


def build_events(filings: pd.DataFrame, sessions: pd.DatetimeIndex, cfg: dict) -> pd.DataFrame:
    events = filings.copy()
    sig = cfg["signals"]["sue"]
    parts = []
    for code, group in events.groupby("code", sort=False):
        ytd = group.set_index("period").parent_netprofit_ytd
        frame = pd.DataFrame({
            "sue": standardized_unexpected_earnings(ytd, window=sig["window"], min_periods=sig["min_periods"]),
            "seasonal_change": seasonal_change(ytd)}, index=ytd.index)
        full = ytd.copy()
        full.index = full.index.to_period("Q-DEC")
        full = full.reindex(pd.period_range(full.index.min(), full.index.max(), freq="Q-DEC"))
        base = full.shift(4)
        calc = ((full / base - 1.0) * 100.0).where(base > 0)
        frame["computed_yoy_pct"] = calc.reindex(ytd.index.to_period("Q-DEC")).to_numpy()
        frame["code"] = code
        parts.append(frame.reset_index())
    signals = pd.concat(parts, ignore_index=True)
    events = events.merge(signals, on=["code", "period"], how="left")
    events["yoy_gap_pp"] = (events.computed_yoy_pct - events.published_profit_yoy_pct).abs()
    events["revision_flag"] = events.yoy_gap_pp > 1.0
    low, high = cfg["events"]["release_time_tolerance_days"]
    lag = (events.release_time.dt.normalize() - events.notice_date).dt.days
    available = events[["release_time", "notice_date"]].max(axis=1)
    events["day0"] = first_tradable_session(available, sessions)
    events["status"] = np.where(~lag.between(low, high), "release_time_out_of_tolerance",
                       np.where(events.day0 >= len(sessions), "after_data", "ok"))
    first_entry = sessions.searchsorted(pd.Timestamp(cfg["events"]["first_entry"]))
    events.loc[events.status.eq("ok") & (events.day0 < max(first_entry, 1)), "status"] = "before_window"
    events["quarter"] = events.period.dt.quarter
    return events


def attach_market(events, rows, codes, sessions, cfg):
    n = len(sessions)
    idx = rows.set_index(["code", "session_index"])
    ok = events.status.eq("ok") & events.code.isin(codes)
    e = events[ok].copy()
    prev = pd.MultiIndex.from_arrays([e.code, e.day0 - 1])
    day0 = pd.MultiIndex.from_arrays([e.code, e.day0])
    e["universe"] = idx.universe.reindex(prev).to_numpy()
    e["l1_name"] = idx.l1_name.reindex(prev).to_numpy()
    e["eligible"] = idx.eligible.reindex(prev).astype("boolean").fillna(False).to_numpy(dtype=bool)
    e["float_mcap"] = idx.float_mcap.reindex(prev).to_numpy()
    e["sue_price"] = e.seasonal_change / e.float_mcap.where(e.float_mcap > 0)
    traded = idx.amount.reindex(day0).fillna(0).to_numpy() > 0
    up = idx.up_limit_open.reindex(day0).astype("boolean").fillna(True).to_numpy(dtype=bool)
    e["tradable_sue"] = traded & ~up
    # The announcement return is known at the close of day0 + 1; entry is the next open.
    ear = pd.Series(np.nan, index=e.index)
    excess = dense(rows, codes, n, "excess")
    for code, group in e.groupby("code", sort=False):
        series = pd.Series(excess[codes.get_loc(code)], index=np.arange(n))
        flags = pd.Series(False, index=series.index)
        flags.iloc[group.day0.to_numpy()] = True
        score = announcement_return(series, flags, before=cfg["signals"]["announcement_return"]["before"],
                                    after=cfg["signals"]["announcement_return"]["after"])
        ends = group.day0 + cfg["signals"]["announcement_return"]["after"]
        valid = ends < n
        ear.loc[group.index[valid]] = score.to_numpy()[ends[valid].to_numpy()]
    e["announcement_return"] = ear
    e["entry_sue"] = e.day0
    e["entry_ear"] = e.day0 + cfg["signals"]["announcement_return"]["after"] + 1
    entry = pd.MultiIndex.from_arrays([e.code, e.entry_ear])
    traded = idx.amount.reindex(entry).fillna(0).to_numpy() > 0
    up = idx.up_limit_open.reindex(entry).astype("boolean").fillna(True).to_numpy(dtype=bool)
    e["tradable_ear"] = traded & ~up & (e.entry_ear < n).to_numpy()
    return e, excess


def cumulative(matrix_oc, matrix, rows_i, entry, horizon):
    """Entry-session open-to-close plus later close-to-close excess; NaN if the window is incomplete."""
    n = matrix.shape[1]
    out = np.full(len(entry), np.nan)
    missing = np.zeros(len(entry), dtype=int)
    complete = entry + horizon - 1 < n
    for k in np.flatnonzero(complete):
        r, s = rows_i[k], entry[k]
        first = matrix_oc[r, s]
        later = matrix[r, s + 1:s + horizon]
        if np.isnan(first):
            continue
        missing[k] = int(np.isnan(later).sum())
        out[k] = first + np.nansum(later)
    return out, missing


def label(e, excess, excess_oc, codes, horizons):
    rows_i = codes.get_indexer(e.code)
    for signal, entry_col in (("sue", "entry_sue"), ("announcement_return", "entry_ear")):
        entry = e[entry_col].to_numpy()
        for h in horizons:
            car, missing = cumulative(excess_oc, excess, rows_i, entry, h)
            e[f"car{h}_{'sue' if signal == 'sue' else 'ear'}"] = car
            e[f"missing{h}_{'sue' if signal == 'sue' else 'ear'}"] = missing
    return e


def assign_terciles(e, signal, cfg):
    entry = "ear" if signal == "announcement_return" else "sue"
    sample = e[e.universe.isin(["tech", "placebo"]) & e.eligible & e[f"tradable_{entry}"] & e[signal].notna()].copy()
    sizes = sample.groupby(["universe", "period"])[signal].transform("size")
    sample = sample[sizes >= cfg["events"]["min_group_size"]]
    pct = sample.groupby(["universe", "period"])[signal].rank(pct=True, method="average")
    sample["tercile"] = np.where(pct > 2 / 3, "top", np.where(pct <= 1 / 3, "bottom", "middle"))
    sample["signal"] = signal
    sample["score"] = sample[signal]
    sample["entry_kind"] = entry
    return sample


def period_spreads(sample, horizons, holdout):
    entry = sample.entry_kind.iloc[0]
    records = []
    for (universe, period), group in sample.groupby(["universe", "period"]):
        rec = {"signal": sample.signal.iloc[0], "universe": universe, "period": period.date().isoformat(),
               "n": len(group), "split": group.split.mode().iloc[0]}
        for h in horizons:
            col = f"car{h}_{entry}"
            means = group.groupby("tercile")[col].mean()
            rec[f"top{h}"], rec[f"bottom{h}"] = means.get("top"), means.get("bottom")
            rec[f"spread{h}"] = rec[f"top{h}"] - rec[f"bottom{h}"]
            valid = group[["score", col]].dropna()
            rec[f"ic{h}"] = valid.iloc[:, 0].rank().corr(valid.iloc[:, 1].rank()) if len(valid) > 10 else np.nan
        records.append(rec)
    return pd.DataFrame(records)


def summarize_spreads(spreads, horizons):
    out = []
    for keys, group in spreads.groupby(["signal", "universe", "split"]):
        rec = dict(zip(["signal", "universe", "split"], keys), periods=len(group), events=int(group.n.sum()))
        for h in horizons:
            s = group[f"spread{h}"].dropna()
            rec[f"spread{h}_mean"] = s.mean()
            rec[f"spread{h}_t"] = s.mean() / (s.std(ddof=1) / np.sqrt(len(s))) if len(s) > 2 else np.nan
            rec[f"spread{h}_positive_share"] = (s > 0).mean()
            rec[f"ic{h}_mean"] = group[f"ic{h}"].mean()
        out.append(rec)
    return pd.DataFrame(out)


def concentration(sample, events_all, excess, excess_oc, codes, cfg):
    horizon = cfg["labels"]["concentration_horizon"]
    lo, hi = cfg["labels"]["announcement_window"]
    n = excess.shape[1]
    later = events_all[events_all.status.eq("ok")].groupby("code").day0.apply(lambda s: np.unique(s.to_numpy()))
    records = []
    for k, row in enumerate(sample[sample.tercile.isin(["top", "bottom"])].itertuples()):
        s = row.entry_sue
        if s + horizon - 1 >= n or np.isnan(excess_oc[codes.get_loc(row.code), s]):
            continue
        r = codes.get_loc(row.code)
        path = np.concatenate([[excess_oc[r, s]], excess[r, s + 1:s + horizon]])
        mark = np.zeros(horizon, dtype=bool)
        for d in later.get(row.code, np.array([], dtype=int)):
            if s < d <= s + horizon - 1:
                for off in range(lo, hi + 1):
                    j = d + off - s
                    if 1 <= j < horizon:
                        mark[j] = True
        records.append({"universe": row.universe, "period": row.period, "tercile": row.tercile,
                        "split": row.split, "car_all": np.nansum(path), "car_windows": np.nansum(path[mark]),
                        "window_days": int(mark.sum())})
    frame = pd.DataFrame(records)
    out = []
    for keys, group in frame.groupby(["universe", "split"]):
        means = group.groupby("tercile")[["car_all", "car_windows", "window_days"]].mean()
        spread_all = means.car_all["top"] - means.car_all["bottom"]
        spread_win = means.car_windows["top"] - means.car_windows["bottom"]
        out.append({"universe": keys[0], "split": keys[1], "events": len(group),
                    "top_car_all": means.car_all["top"], "bottom_car_all": means.car_all["bottom"],
                    "spread_all": spread_all, "spread_in_windows": spread_win,
                    "window_share_of_spread": spread_win / spread_all if spread_all else np.nan,
                    "window_share_of_days": group.window_days.mean() / horizon})
    return pd.DataFrame(out)


def portfolio(sample, rows, codes, sessions, cfg, universe, side):
    p = cfg["portfolio"]
    n = len(sessions)
    data = sample[sample.universe.eq(universe)].sort_values("entry_sue")
    dates = sessions[data.entry_sue.to_numpy()].to_numpy()
    values = data.sue.to_numpy()
    selected = []
    for i, day in enumerate(dates):
        lo = np.searchsorted(dates, day - np.timedelta64(365, "D"), side="left")
        hi = np.searchsorted(dates, day, side="left")
        prior = values[lo:hi]
        if len(prior) < 100:
            continue
        q = np.quantile(prior, 2 / 3 if side == "long" else 1 / 3)
        if (side == "long" and values[i] >= q) or (side == "short" and values[i] <= q):
            selected.append(i)
    picks = data.iloc[selected]
    hold = p["hold_sessions"]
    positions = []
    for code, group in picks.groupby("code"):
        current = None
        for s in sorted(set(group.entry_sue)):
            if current and s <= current[2]:
                current[2] = min(max(current[2], s + hold - 1), n - 1)
            else:
                if current:
                    positions.append(current)
                current = [code, s, min(s + hold - 1, n - 1)]
        positions.append(current)
    ret = np.nan_to_num(dense(rows, codes, n, "ret"))
    ret_oc = np.nan_to_num(dense(rows, codes, n, "ret_oc"))
    gross = np.zeros(n)
    active = np.zeros(n)
    entries = np.zeros(n)
    exits = np.zeros(n)
    for code, s, x in positions:
        r = codes.get_loc(code)
        gross[s] += ret_oc[r, s]
        gross[s + 1:x + 1] += ret[r, s + 1:x + 1]
        active[s:x + 1] += 1
        entries[s] += 1
        if x < n - 1:
            exits[x] += 1
    with np.errstate(invalid="ignore", divide="ignore"):
        mean = np.where(active > 0, gross / active, 0.0)
        cost = np.where(active > 0, (entries * p["costs_bps"]["buy"] + exits * p["costs_bps"]["sell"])
                        / 10000.0 / active, 0.0)
    start = int(picks.entry_sue.min()) if len(picks) else n
    frame = pd.DataFrame({"date": sessions, "gross": mean, "net": mean - cost, "net_double": mean - 2 * cost,
                          "positions": active, "entries": entries, "exits": exits})
    return frame.iloc[start:].reset_index(drop=True), len(positions)


def benchmark(rows, sessions, universe):
    members = rows[rows.eligible_prev & rows.universe.eq(universe)]
    series = members.groupby("session_index").ret.mean()
    return pd.Series(series.reindex(np.arange(len(sessions))).fillna(0).to_numpy(), index=sessions)


def stats(returns: pd.Series) -> dict:
    r = returns.dropna()
    if r.empty:
        return {}
    wealth = (1 + r).cumprod()
    years = len(r) / 252
    return {"sessions": len(r), "total": wealth.iloc[-1] - 1, "annual": wealth.iloc[-1] ** (1 / years) - 1,
            "vol": r.std() * np.sqrt(252), "sharpe": r.mean() / r.std() * np.sqrt(252) if r.std() else np.nan,
            "max_drawdown": (wealth / wealth.cummax() - 1).min()}


def account_tables(sample, rows, codes, sessions, cfg, holdout, out):
    """Long and short SUE accounts per universe, written to CSV, with split and yearly summaries."""
    accounts, account_rows = {}, []
    bench = {u: benchmark(rows, sessions, u) for u in ("tech", "placebo")}
    for universe in ("tech", "placebo"):
        for side in ("long", "short"):
            frame, count = portfolio(sample, rows, codes, sessions, cfg, universe, side)
            frame["benchmark"] = bench[universe].reindex(frame.date).to_numpy()
            accounts[(universe, side)] = frame
            frame.to_csv(out / f"account_{universe}_{side}.csv", index=False)
            for split, mask in (("all", frame.date >= frame.date.min()), ("selection", frame.date < holdout),
                                ("holdout", frame.date >= holdout)):
                part = frame[mask]
                for kind in ("gross", "net", "net_double", "benchmark"):
                    rec = {"universe": universe, "side": side, "split": split, "series": kind,
                           "positions_opened": count, "mean_positions": part.positions.mean()}
                    rec.update(stats(part[kind]))
                    if kind != "benchmark":
                        active = part[kind] - part.benchmark
                        rec["active_annual"] = active.mean() * 252
                        rec["information_ratio"] = active.mean() / active.std() * np.sqrt(252) if active.std() else np.nan
                    account_rows.append(rec)
    yearly = []
    for (universe, side), frame in accounts.items():
        for year, part in frame.groupby(frame.date.dt.year):
            rec = {"universe": universe, "side": side, "year": year}
            for kind in ("net", "benchmark"):
                rec[f"{kind}_total"] = (1 + part[kind]).prod() - 1
            yearly.append(rec)
    yearly = pd.DataFrame(yearly)
    return pd.DataFrame(account_rows), yearly


def run(build: Path, out: Path):
    cfg = json.loads(CONFIG.read_text(encoding="utf-8"))
    out.mkdir(parents=True, exist_ok=True)
    sessions, rows, filings = load_panel(build, cfg)
    codes = pd.Index(sorted(rows.code.unique()))
    n = len(sessions)
    events = build_events(filings, sessions, cfg)
    e, excess = attach_market(events, rows, codes, sessions, cfg)
    excess_oc = dense(rows, codes, n, "excess_oc")
    horizons = cfg["labels"]["horizons"]
    e = label(e, excess, excess_oc, codes, horizons)
    holdout = pd.Timestamp(cfg["holdout"]["start"])
    e["entry_date"] = sessions[np.minimum(e.entry_sue.to_numpy(), n - 1)]
    e["split"] = np.where(e.entry_date >= holdout, "holdout", "selection")

    samples = {s: assign_terciles(e, s, cfg) for s in SIGNALS}
    spreads = pd.concat([period_spreads(samples[s], horizons, holdout) for s in SIGNALS], ignore_index=True)
    summary = summarize_spreads(spreads, horizons)
    clean = samples["sue"][~samples["sue"].revision_flag.fillna(False)]
    clean = clean.assign(signal="sue_unrevised")
    spreads_clean = period_spreads(clean, horizons, holdout)
    by_quarter = []
    for q, group in samples["sue"].groupby("quarter"):
        part = period_spreads(group, horizons, holdout)
        part["quarter"] = q
        by_quarter.append(part)
    by_quarter = pd.concat(by_quarter, ignore_index=True)
    summary = pd.concat([summary, summarize_spreads(spreads_clean, horizons)], ignore_index=True)
    quarter_summary = by_quarter.groupby(["universe", "quarter"]).agg(
        periods=("period", "size"), events=("n", "sum"),
        spread20_mean=("spread20", "mean"), spread60_mean=("spread60", "mean")).reset_index()
    conc = concentration(samples["sue"], events, excess, excess_oc, codes, cfg)

    account_summary, yearly = account_tables(samples["sue"], rows, codes, sessions, cfg, holdout, out)

    monthly = rows[rows.universe.eq("tech")].assign(month=lambda d: d.date.dt.to_period("M"))
    month_end = monthly.groupby("month").session_index.max()
    snap = monthly[monthly.session_index.isin(month_end)]
    universe_counts = snap.groupby(["month", "l1_name"]).agg(
        listed=("code", "nunique"), eligible=("eligible", "sum")).reset_index()
    universe_counts["month"] = universe_counts.month.astype(str)
    event_counts = e.groupby(["universe", "period", "status"]).size().rename("events").reset_index()
    status_counts = events.status.value_counts().to_dict()

    e.drop(columns=[c for c in e.columns if c.startswith("missing")]).to_csv(out / "events.csv", index=False)
    spreads.to_csv(out / "period_spreads.csv", index=False)
    spreads_clean.to_csv(out / "period_spreads_unrevised.csv", index=False)
    by_quarter.to_csv(out / "period_spreads_by_quarter.csv", index=False)
    summary.to_csv(out / "spread_summary.csv", index=False)
    quarter_summary.to_csv(out / "quarter_summary.csv", index=False)
    conc.to_csv(out / "concentration.csv", index=False)
    account_summary.to_csv(out / "account_summary.csv", index=False)
    yearly.to_csv(out / "account_yearly.csv", index=False)
    universe_counts.to_csv(out / "universe_counts.csv", index=False)
    event_counts.to_csv(out / "event_counts.csv", index=False)
    head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True).stdout.strip()
    dirty = bool(subprocess.run(["git", "status", "--porcelain"], cwd=ROOT, capture_output=True, text=True).stdout)
    revision = events.revision_flag.where(events.published_profit_yoy_pct.notna() & events.computed_yoy_pct.notna())
    receipt = {
        "run_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "config_sha256": sha256(CONFIG), "build_receipt_sha256": sha256(build / "receipt.json"),
        "git_head": head, "working_tree_dirty": dirty,
        "filing_status": {k: int(v) for k, v in status_counts.items()},
        "revision_flag_share": float(revision.mean()),
        "sample_sizes": {s: {u: int((samples[s].universe == u).sum()) for u in ("tech", "placebo")} for s in SIGNALS},
    }
    (out / "receipt.json").write_text(json.dumps(receipt, ensure_ascii=False, indent=2), encoding="utf-8")
    return receipt


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("build", type=Path)
    parser.add_argument("out", type=Path)
    args = parser.parse_args(argv)
    print(json.dumps(run(args.build, args.out), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
