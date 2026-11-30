"""Public-source approximation of the two-year CSI 500 replay panel, for V-LOWVOL.

This is not the research version. The exact panel (SHA-256 in
configs/market-data/two-year-research-receipt.json) needs the Drive parent snapshot. This
rebuild keeps the same session range and column contract as experiments/two_year_panel.py
so the unchanged replay engines can run on it, from public inputs only:

- Hugging Face ``CryUshio/ashare-market-base`` daily bars and valuation (pe_ttm, ST, turnover).
- Ex-date returns, price bands, located cash/share distributions and Shenwan industry
  snapshots derived from those bars and Eastmoney ``RPT_SHAREBONUS_DET``.
- CSI 500 daily constituents from BaoStock ``query_zz500_stocks`` (weekly-updated lists).
- H00905 total-return closes from CSI, checked against the research version's digest.

Known differences: exchange preclose is replaced by the ex-date reference
(prior close less cash, divided by one plus the share ratio); payment and new-share listing
dates are assumed equal to the ex-date; market_cap is a float-cap proxy; membership follows
BaoStock's list instead of the reconciled official changes. Run replays in reference_proxy mode.

Subcommands: ``stage`` copies inputs and records hashes, ``sessions`` writes the session list,
``membership`` (needs the baostock package only) fetches constituents, ``build`` writes
panel.parquet, benchmark.parquet and receipt.json.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path

START, END = "2024-08-01", "2026-11-19"
BENCH_URL = ("https://www.csindex.com.cn/csindex-home/perf/index-perf"
             "?indexCode=H00905&startDate=20240725&endDate=20261119")
RESEARCH_BENCH_DIGEST = "c56bc7198af89920f2f3d5f7c535e1beab674a74d41a48a716dd6b7be4536321"
INPUTS = ("daily.parquet", "valuation.parquet", "returns.parquet", "industries.parquet",
          "sessions.parquet")


def sha(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def stage(hf_dir, build_dir, out):
    """Copy public inputs into an isolated folder and record where each came from."""
    out.mkdir(parents=True, exist_ok=True)
    sources = {}
    for name in INPUTS:
        origin = (hf_dir if name in ("daily.parquet", "valuation.parquet") else build_dir) / name
        target = out / name
        if not target.exists():
            shutil.copyfile(origin, target)
        if sha(target) != sha(origin):
            raise ValueError(f"Staged copy differs from its origin: {name}")
        sources[name] = {"origin": str(origin), "sha256": sha(target)}
    manifest = hf_dir / "manifest.json"
    if manifest.exists():
        sources["hf_manifest"] = json.loads(manifest.read_text())
    (out / "sources.json").write_text(json.dumps(sources, indent=2) + "\n")
    return sources


def sessions(inputs, out):
    import duckdb

    with duckdb.connect() as db:
        dates = db.execute("SELECT CAST(date AS DATE) FROM read_parquet(?) WHERE date BETWEEN ? AND ? "
                           "ORDER BY 1", [str(inputs / "sessions.parquet"), START, END]).fetchall()
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("".join(f"{day}\n" for (day,) in dates))
    return len(dates)


def membership(session_file, out):
    """Fetch the BaoStock CSI 500 list valid on each session; cache one CSV row per member."""
    import baostock as bs

    days = [line.strip() for line in session_file.read_text().splitlines() if line.strip()]
    login = bs.login()
    if login.error_code != "0":
        raise RuntimeError(login.error_msg)
    rows = []
    try:
        for day in days:
            result = bs.query_zz500_stocks(date=day)
            members = []
            while result.error_code == "0" and result.next():
                members.append(result.get_row_data())
            if result.error_code != "0" or len(members) != 500:
                raise ValueError(f"BaoStock list for {day}: {result.error_code} {len(members)}")
            rows.extend((day, updated, code.split(".")[1]) for updated, code, _ in members)
    finally:
        bs.logout()
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("w", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(["date", "list_date", "stock_code"])
        writer.writerows(rows)
    return len(days)


def benchmark(raw_dir, dates):
    import numpy as np
    import pandas as pd

    from experiments.two_year_quotes import observation_digest, raw_json

    raw_dir.mkdir(parents=True, exist_ok=True)
    payload = raw_json(raw_dir / "h00905.json", BENCH_URL)
    levels = [(r["tradeDate"], r["close"]) for r in payload["data"]]
    index = pd.DataFrame(payload["data"])
    if set(index.indexCode) != {"H00905"} or index.tradeDate.duplicated().any():
        raise ValueError("Invalid benchmark source")
    index["date"] = pd.to_datetime(index.tradeDate, format="%Y%m%d")
    index = index.sort_values("date")
    index["return"] = index.close.pct_change(fill_method=None)
    index = index[index.date.between(START, END)]
    index = index.rename(columns={"indexCode": "index_code"})[["date", "close", "return",
                                                                "index_code"]]
    if index.date.tolist() != list(dates) or not np.isfinite(index["return"]).all():
        raise ValueError("Benchmark/calendar mismatch")
    return index, observation_digest(levels) == RESEARCH_BENCH_DIGEST


def build(inputs, member_file, out):
    import duckdb
    import numpy as np
    import pandas as pd

    staged = json.loads((inputs / "sources.json").read_text())
    for name in INPUTS:
        if sha(inputs / name) != staged[name]["sha256"]:
            raise ValueError(f"Staged input changed: {name}")
    members = pd.read_csv(member_file, dtype={"stock_code": str}, parse_dates=["date"])
    members["date"] = members.date.astype("datetime64[ns]")
    dates = pd.DatetimeIndex(sorted(members.date.unique()))
    counts = members.groupby("date").stock_code.nunique()
    if not counts.eq(500).all() or members.duplicated(["date", "stock_code"]).any():
        raise ValueError("Every session needs exactly 500 distinct constituents")
    with duckdb.connect() as db:
        calendar = pd.DatetimeIndex([d for (d,) in db.execute(
            "SELECT date FROM read_parquet(?) WHERE date BETWEEN ? AND ? ORDER BY date",
            [str(inputs / "sessions.parquet"), START, END]).fetchall()]).astype("datetime64[ns]")
        if not calendar.equals(dates):
            raise ValueError("Membership sessions differ from the bar calendar")
        db.register("wanted", pd.DataFrame({"code": sorted(members.stock_code.unique())}))
        bars = db.execute("""
            SELECT r.code AS stock_code, CAST(r.date AS TIMESTAMP) AS date, r.open, r.close,
                   r.amount, d.volume, r.is_st, r."limit" AS band, r.ret, r.ret_status,
                   r.cash_per_share, r.share_ratio, r.float_mcap, v.pe_ttm
            FROM read_parquet(?) r
            JOIN read_parquet(?) d ON d.stock_code = r.code AND d.date = r.date
            LEFT JOIN read_parquet(?) v ON v.stock_code = r.code AND v.date = r.date
            WHERE r.code IN (SELECT code FROM wanted) AND r.date BETWEEN ? AND ?
        """, [str(inputs / "returns.parquet"), str(inputs / "daily.parquet"),
              str(inputs / "valuation.parquet"), START, END]).df()
        industries = db.execute("""
            SELECT CAST(snapshot_date AS TIMESTAMP) AS snapshot_date, code AS stock_code,
                   l1_name AS industry
            FROM read_parquet(?) WHERE code IN (SELECT code FROM wanted) AND l1_name IS NOT NULL
        """, [str(inputs / "industries.parquet")]).df()
    if bars.duplicated(["stock_code", "date"]).any():
        raise ValueError("Duplicate security session in public bars")
    bars["date"] = pd.to_datetime(bars.date).astype("datetime64[ns]")
    industries["snapshot_date"] = pd.to_datetime(industries.snapshot_date).astype("datetime64[ns]")
    member_keys = members[["date", "stock_code"]].assign(member=True)
    panel = bars.merge(member_keys, on=["date", "stock_code"], how="outer")
    panel["member"] = panel.member.eq(True)
    panel = panel.sort_values(["stock_code", "date"]).reset_index(drop=True)
    # The ex-date reference plays the exchange preclose; unexplained jumps stay unknown.
    panel["preclose"] = panel.close / (1 + panel.ret)
    panel["limit_up"] = (panel.preclose * (1 + panel.band)).round(2)
    panel["limit_down"] = (panel.preclose * (1 - panel.band)).round(2)
    panel["adj_return"] = panel.ret
    panel["tradable"] = panel.volume.gt(0) & panel.open.gt(0)
    panel["market_cap"] = panel.float_mcap
    cash = panel.cash_per_share.fillna(0.0).gt(0)
    shares = panel.share_ratio.fillna(0.0).gt(0)
    panel["action"] = np.select([cash & shares, cash, shares], ["cash_stock", "cash", "stock"],
                                "none")
    panel["pay_date"] = panel.date.where(cash)
    panel["share_listing_date"] = panel.date.where(shares)
    industries = industries.sort_values("snapshot_date")
    panel = pd.merge_asof(panel.sort_values("date"), industries, left_on="date",
                          right_on="snapshot_date", by="stock_code", direction="backward")
    keep = ["date", "stock_code", "open", "close", "preclose", "volume", "amount", "tradable",
            "is_st", "limit_down", "limit_up", "adj_return", "pe_ttm", "market_cap", "industry",
            "member", "action", "cash_per_share", "share_ratio", "pay_date", "share_listing_date",
            "ret_status"]
    panel = panel[keep].sort_values(["date", "stock_code"]).reset_index(drop=True)
    bench, digest_match = benchmark(out / "raw", dates)
    in_index = panel[panel.member]
    quality = {
        "member_sessions": int(len(in_index)),
        "member_sessions_without_bar": int(in_index.close.isna().sum()),
        "member_sessions_missing_return": int(in_index.adj_return.isna().sum()),
        "member_unexplained_jumps": int(in_index.ret_status.eq("unexplained_jump").sum()),
        "member_missing_pe": int(in_index.pe_ttm.isna().sum()),
        "member_missing_industry": int(in_index.industry.isna().sum()),
        "member_cash_events": int((in_index.action.isin(["cash", "cash_stock"])).sum()),
        "member_share_events": int((in_index.action.isin(["stock", "cash_stock"])).sum()),
        "industries": int(in_index.industry.nunique()),
        "codes": int(panel.stock_code.nunique()),
    }
    out.mkdir(parents=True, exist_ok=True)
    with duckdb.connect() as db:
        for name, table in (("panel", panel), ("benchmark", bench)):
            db.register(name, table)
            db.execute(f"COPY {name} TO '{out / (name + '.parquet')}' (FORMAT PARQUET)")
    receipt = {
        "built_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "approximation_of": "datasets/two_year/panel.parquet (historical-replay-v1)",
        "sessions": [str(dates[0].date()), str(dates[-1].date()), len(dates)],
        "inputs": staged,
        "membership": {"source": "BaoStock query_zz500_stocks", "file": str(member_file),
                       "sha256": sha(member_file)},
        "benchmark": {"url": BENCH_URL, "matches_research_digest": digest_match,
                      "raw_sha256": sha(out / "raw" / "h00905.json")},
        "assumptions": ["preclose = (prior close - cash) / (1 + share ratio) on the ex-date",
                        "cash pay date and new-share listing date equal the ex-date",
                        "market_cap is a float-cap proxy from turnover",
                        "membership follows BaoStock lists, not reconciled official changes"],
        "quality": quality,
        "outputs": {name: sha(out / name) for name in ("panel.parquet", "benchmark.parquet")},
    }
    (out / "receipt.json").write_text(json.dumps(receipt, indent=2, ensure_ascii=False) + "\n")
    return receipt


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    p = commands.add_parser("stage")
    p.add_argument("hf_dir", type=Path)
    p.add_argument("build_dir", type=Path)
    p.add_argument("out", type=Path)
    p = commands.add_parser("sessions")
    p.add_argument("inputs", type=Path)
    p.add_argument("out", type=Path)
    p = commands.add_parser("membership")
    p.add_argument("sessions", type=Path)
    p.add_argument("out", type=Path)
    p = commands.add_parser("build")
    p.add_argument("inputs", type=Path)
    p.add_argument("membership", type=Path)
    p.add_argument("out", type=Path)
    args = parser.parse_args(argv)
    if args.command == "stage":
        result = stage(args.hf_dir, args.build_dir, args.out)
    elif args.command == "sessions":
        result = sessions(args.inputs, args.out)
    elif args.command == "membership":
        result = membership(args.sessions, args.out)
    else:
        result = build(args.inputs, args.membership, args.out)
    json.dump(result, sys.stdout, indent=2, ensure_ascii=False, default=str)
    print()


if __name__ == "__main__":
    main()
