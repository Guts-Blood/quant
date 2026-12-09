"""Test whether early peer guidance improves forecasts of silent firms' YTD earnings."""

import argparse
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import urlencode

import duckdb
import numpy as np
import pandas as pd

from .tech_preann_data import EXPRESS_FIELDS, FORECAST_FIELDS
from .tech_sue_data import A_SHARE, build_industries, fetch_period, sha256
from .two_year_actions import DATACENTER, download

ROOT = Path(__file__).resolve().parents[1]
PROTOCOL = ROOT / "configs/market-data/peer-news-pilot.json"
TECH = ["S27", "S71", "S72", "S73"]
FAMILIES = {
    "guidance": ("RPT_PUBLIC_OP_NEWPREDICT", FORECAST_FIELDS),
    "express": ("RPT_FCI_PERFORMANCEE", EXPRESS_FIELDS),
    "clock": (
        "RPT_PUBLIC_OP_NEWPREDICT",
        ["SECURITY_CODE", "NOTICE_DATE", "REPORT_DATE", "PREDICT_FINANCE_CODE"],
    ),
}


def source_pages(cache, task):
    family, period = task
    if family == "formal":
        return fetch_period(cache, period)[1]
    report, fields = FAMILIES[family]
    filt = f"(REPORT_DATE='{period}')"
    sort = "SECURITY_CODE,NOTICE_DATE"
    if family == "guidance":
        filt += '(PREDICT_FINANCE_CODE="004")'
    if family == "clock":
        sort += ",PREDICT_FINANCE_CODE"
    receipts, seen, page = [], 0, 1
    while True:
        params = {
            "reportName": report,
            "columns": ",".join(fields),
            "pageNumber": page,
            "pageSize": 500,
            "sortColumns": sort,
            "sortTypes": ",".join(["1"] * len(sort.split(","))),
            "source": "WEB",
            "client": "WEB",
            "filter": filt,
        }
        response, receipt = download(
            cache,
            f"{family}-{period}-{page}.json",
            DATACENTER + "?" + urlencode(params),
            lambda r: r.get("success") or r.get("code") == 9201,
        )
        receipts.append(receipt)
        result = response["result"]
        if not result:
            break
        seen += len(result["data"])
        if page == result["pages"]:
            if seen != result["count"]:
                raise ValueError(f"Incomplete {family} {period}: {seen}/{result['count']}")
            break
        page += 1
    return receipts


def sources(cache):
    cache.mkdir(parents=True, exist_ok=True)
    tasks = [
        (family, p.end_time.date().isoformat())
        for p in pd.period_range("2020Q1", "2026Q3", freq="Q")
        for family in (["formal"] if p.year < 2022 else ["formal", *FAMILIES])
    ]
    with ThreadPoolExecutor(max_workers=6) as pool:
        return sorted(
            (r for part in pool.map(lambda task: source_pages(cache, task), tasks) for r in part),
            key=lambda r: r["file"],
        )


def load_table(cache, prefix):
    data = []
    for f in sorted(cache.glob(prefix + "-*.json")):
        result = json.loads(f.read_bytes())["result"]
        if result:
            data.extend(result["data"])
    frame = pd.DataFrame(data).rename(
        columns={
            "SECURITY_CODE": "code",
            "REPORTDATE": "period",
            "REPORT_DATE": "period",
            "NOTICE_DATE": "notice",
        }
    )
    frame = frame.loc[frame.code.str.fullmatch(A_SHARE)].copy()
    frame["period"] = pd.to_datetime(frame.period).dt.normalize()
    frame["notice"] = pd.to_datetime(frame.notice).dt.normalize()
    return frame


def change(current, previous):
    scale = current.abs() + previous.abs()
    return (current - previous) / scale.where(scale.gt(0))


def records(cache):
    formal = load_table(cache, "cpd")
    formal = (
        formal[formal.SECURITY_TYPE_CODE.isin(["058001001", "058001008"])]
        .sort_values(["code", "period", "notice"])
        .drop_duplicates(["code", "period"])
    )
    formal["profit"] = pd.to_numeric(formal.PARENT_NETPROFIT)
    formal["release"] = pd.to_datetime(formal.EITIME)
    formal["update"] = pd.to_datetime(formal.UPDATE_DATE)
    formal["formal_early"] = pd.concat(
        [formal.release, formal.notice - pd.Timedelta(days=1)], axis=1
    ).min(axis=1)
    formal = formal[
        ["period", "code", "profit", "notice", "update", "formal_early", "SECURITY_NAME_ABBR"]
    ]
    lag = formal[["period", "code", "notice", "update", "profit"]].copy()
    lag["period"] += pd.DateOffset(years=1)
    formal = formal.merge(lag, on=["period", "code"], how="left", suffixes=("", "_py"))
    formal["actual"] = change(formal.profit, formal.profit_py)
    guidance = load_table(cache, "guidance")
    clock = load_table(cache, "clock")
    express = load_table(cache, "express")
    clocks = (
        pd.concat(
            [
                clock[["period", "code", "notice"]],
                guidance[["period", "code", "notice"]],
                express[["period", "code", "notice"]],
            ]
        )
        .groupby(["period", "code"])
        .notice.min()
    )
    earliest = (
        pd.concat(
            [
                (clocks - pd.Timedelta(days=1)).rename("other"),
                formal.set_index(["period", "code"]).formal_early,
            ],
            axis=1,
        )
        .min(axis=1)
        .rename("silent_until")
    )
    # All indicators set target's exclusion clock. Use bounded profit guidance for the source signal.
    first = guidance.sort_values("notice").drop_duplicates(["period", "code"], keep="first")
    duplicate = guidance.duplicated(["code", "period", "notice"], keep=False)
    ambiguous = (
        guidance.loc[duplicate, ["code", "period", "notice"]]
        .drop_duplicates()
        .assign(ambiguous=True)
    )
    first = first.merge(ambiguous, how="left", on=["code", "period", "notice"])
    first = first[first.ambiguous.isna()].copy()
    midpoint = (first.PREDICT_AMT_LOWER + first.PREDICT_AMT_UPPER) / 2
    first["signal"] = change(midpoint, first.PREYEAR_SAME_PERIOD)
    other = (
        pd.concat([express[["period", "code", "notice"]], formal[["period", "code", "notice"]]])
        .groupby(["period", "code"])
        .notice.min()
        .rename("other")
    )
    first = first.merge(other, how="left", on=["period", "code"])
    earliest_indicator = clock.groupby(["period", "code"]).notice.min().rename("first_guidance")
    first = first.merge(earliest_indicator, how="left", on=["period", "code"])
    valid = (
        first.notice.eq(first.first_guidance)
        & (first.other.isna() | first.notice.lt(first.other))
        & first.notice.ge(first.period)
        & first.notice.le(first.period + pd.Timedelta(days=60))
    )
    first = first[valid & first.signal.notna()]
    return formal, earliest, first


def construct(cache, industry_path):
    formal, earliest, first = records(cache)
    industries = build_industries(industry_path)
    predictions, audit = [], []
    for period in sorted(first.period.unique()):
        cal = pd.Timestamp(period)
        snapshot = industries.snapshot_date[industries.snapshot_date < cal].max()
        members = industries[
            industries.snapshot_date.eq(snapshot) & industries.l1.isin(TECH)
        ].copy()
        previous = formal[formal.period.isin([cal - pd.DateOffset(years=n) for n in (1, 2, 3)])]
        history = members[["code", "l2"]].merge(previous, on="code")
        target = members.merge(formal[formal.period.eq(cal)], how="left", on="code")
        first_clock = earliest.xs(cal, level="period").rename("silent_until")
        target = target.merge(first_clock, how="left", on="code")
        leads = (
            first[first.period.eq(cal)]
            .merge(members[["code", "l2"]], on="code")
            .sort_values(["notice", "code"])
        )
        for sector, group in leads.groupby("l2"):
            if len(group) < 2:
                continue
            lead_day = group.iloc[1].notice
            leaders = group[group.notice <= lead_day]
            when = lead_day + pd.Timedelta(days=1, hours=16)
            h = history[
                (history.l2 == sector)
                & history.notice.lt(when)
                & history.notice_py.lt(when)
                & history["update"].lt(when)
                & history.update_py.lt(when)
            ]
            counts = h.dropna(subset=["actual"]).groupby("period").size()
            if counts.ge(3).any():
                h = h[h.period.eq(counts[counts >= 3].index.max())]
                lag_years = cal.year - h.period.iloc[0].year
            else:
                h = h.iloc[:0]
                lag_years = np.nan
            ind = h.actual.median()
            signal = leaders.signal.median()
            oth = leads[(leads.l2 != sector) & (leads.notice <= lead_day)]
            place = oth.groupby("l2").signal.agg(["count", "median"])
            sham = place.loc[place["count"] >= 2, "median"].median()
            tgt = target[target.l2.eq(sector) & ~target.code.isin(leaders.code)].copy()
            silent = tgt.silent_until.isna() | tgt.silent_until.gt(when)
            tgt = tgt[silent].copy()
            # The later realized outcome comes only from the target's formal filing. Retain missing labels separately.
            tgt.loc[tgt.notice_py.isna() | tgt.notice_py.ge(when), "actual"] = np.nan
            tgt["quarter"] = str(cal.to_period("Q"))
            tgt["when"] = when
            tgt["industry_history"] = ind
            tgt["history_lag_years"] = lag_years
            tgt["peer"] = signal
            tgt["blend"] = (ind + signal) / 2
            tgt["placebo"] = (ind + sham) / 2
            tgt["lead_codes"] = "/".join(leaders.code)
            tgt["all_up"] = bool(leaders.signal.gt(0).all())
            tgt["all_down"] = bool(leaders.signal.lt(0).all())
            predictions.append(tgt)
            audit.append(
                {
                    "quarter": str(cal.to_period("Q")),
                    "l2": sector,
                    "when": when.isoformat(),
                    "n_leads": len(leaders),
                    "n_history": int(h.actual.count()),
                    "targets": len(tgt),
                    "labeled": int(tgt.actual.count()),
                    "peer": float(signal),
                }
            )
    panel = pd.concat(predictions, ignore_index=True)
    panel["zero"] = 0.0
    panel["half_history"] = panel.industry_history / 2
    return panel, pd.DataFrame(audit)


def scores(frame):
    subset = frame.dropna(subset=["actual"])
    out = {
        "n": len(subset),
        "issuers": subset.code.nunique(),
        "groups": len(subset[["quarter", "l2"]].drop_duplicates()),
    }
    if not len(subset):
        return out
    out["actual_positive"] = float((subset.actual > 0).mean())
    for col in ["zero", "industry_history", "half_history", "peer", "blend", "placebo"]:
        eligible = subset.dropna(subset=[col])
        if len(eligible):
            out[col] = {
                "n": len(eligible),
                "mae": float((eligible[col] - eligible.actual).abs().mean()),
                "accuracy": float(((eligible[col] > 0) == (eligible.actual > 0)).mean()),
            }
    return out


def price_marks(panel, daily):
    # Entire universe is used for the day clock. Raw open-to-close is free of overnight adjustment.
    quotes = duckdb.sql(
        """SELECT date, stock_code AS code, open, close, volume FROM read_parquet(?)
                            ORDER BY date""",
        params=[str(daily)],
    ).df()
    sessions = np.array(sorted(pd.to_datetime(quotes.date.unique())), dtype="datetime64[ns]")
    idx = np.searchsorted(sessions, panel.when.to_numpy(dtype="datetime64[ns]"), side="right")
    panel["entry"] = pd.NaT
    valid = idx < len(sessions)
    panel.loc[valid, "entry"] = sessions[idx[valid]]
    bars = quotes.rename(columns={"date": "entry"})
    out = panel.merge(bars, on=["entry", "code"], how="left")
    active = (
        (
            out.silent_until.isna()
            | out.silent_until.gt(out.entry + pd.Timedelta(hours=9, minutes=30))
        )
        & out.volume.gt(0)
        & out.open.gt(0)
        & out.close.gt(0)
    )
    out["intraday"] = (out.close / out.open - 1).where(active)
    return out


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cache", type=Path)
    parser.add_argument("industry", type=Path)
    parser.add_argument("out", type=Path)
    parser.add_argument("--prices", type=Path)
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    receipts = sources(args.cache)
    pd.DataFrame(receipts).to_csv(args.out / "sources.csv", index=False)
    panel, audit = construct(args.cache, args.industry)
    if args.prices:
        panel = price_marks(panel, args.prices)
    audit.to_csv(args.out / "cohorts.csv", index=False)
    panel.to_csv(args.out / "targets.csv", index=False)
    unrestricted = panel
    panel = unrestricted.dropna(subset=["industry_history"])
    paired = panel.dropna(subset=["placebo", "actual"])
    sets = {
        "all": panel,
        "selection": panel[panel.quarter < "2025"],
        "later": panel[panel.quarter >= "2025"],
        "paired": paired,
        "later_paired": paired[paired.quarter >= "2025"],
        "positive_leads": panel[panel.all_up],
        "positive_later": panel[panel.all_up & panel.quarter.ge("2025")],
        "positive_paired": paired[paired.all_up],
        "positive_later_paired": paired[paired.all_up & paired.quarter.ge("2025")],
        "negative_leads": panel[panel.all_down],
        "strict_one_year": panel[panel.history_lag_years.eq(1)],
        "strict_one_year_positive": panel[panel.history_lag_years.eq(1) & panel.all_up],
    }
    result = {k: scores(f) for k, f in sets.items()}
    result["by_period"] = {q: scores(g) for q, g in panel.groupby("quarter")}
    result["all_positive_no_history_gate"] = scores(unrestricted[unrestricted.all_up])
    result["positive_by_period"] = {q: scores(g) for q, g in panel[panel.all_up].groupby("quarter")}
    positive = panel[panel.all_up].dropna(subset=["actual"])
    errors = positive.assign(
        hist_error=(positive.industry_history - positive.actual).abs(),
        blend_error=(positive.blend - positive.actual).abs(),
        sham_error=(positive.placebo - positive.actual).abs(),
    )
    groups = errors.groupby(["quarter", "l2", "l2_name", "when", "lead_codes"], as_index=False).agg(
        targets=("code", "size"),
        mean_actual=("actual", "mean"),
        history_mae=("hist_error", "mean"),
        peer_blend_mae=("blend_error", "mean"),
        matched_placebo_mae=("sham_error", "mean"),
        matched_placebo_n=("sham_error", "count"),
    )
    groups.to_csv(args.out / "positive-cohorts.csv", index=False)
    result["positive_cohorts_improved"] = int(groups.peer_blend_mae.lt(groups.history_mae).sum())
    result["positive_targets_by_baseline_age"] = positive.history_lag_years.value_counts().to_dict()
    result["positive_lead_issuers"] = len(set("/".join(positive.lead_codes.unique()).split("/")))
    result["positive_issuer_target_links"] = int(positive.lead_codes.str.count("/").add(1).sum())
    result["n_source_filings"] = int(audit.n_leads.sum())
    result["n_source_issuers"] = len(set("/".join(panel.lead_codes.unique()).split("/")))
    result["silent_rows_before_labels"] = len(panel)
    result["date_range"] = [str(panel.when.min()), str(panel.when.max())]
    if args.prices:
        by_group = (
            panel.dropna(subset=["intraday"])
            .groupby(["quarter", "l2"])
            .agg(peer=("peer", "first"), intraday=("intraday", "mean"), names=("intraday", "count"))
        )
        result["opening_to_close_gross"] = {
            label: {"cohorts": len(g), "n": int(g.names.sum()), "mean": float(g.intraday.mean())}
            for label, g in by_group.groupby(np.where(by_group.peer > 0, "up", "nonpositive"))
        }
    result["hashes"] = {
        "protocol": sha256(PROTOCOL),
        "industry": sha256(args.industry),
        **{
            f: sha256(args.out / f)
            for f in ["targets.csv", "cohorts.csv", "sources.csv", "positive-cohorts.csv"]
        },
    }
    if args.prices:
        result["hashes"]["daily"] = sha256(args.prices)
    (args.out / "receipt.json").write_text(
        json.dumps(result, indent=2, ensure_ascii=False, allow_nan=False) + "\n"
    )


if __name__ == "__main__":
    main()
