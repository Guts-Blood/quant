"""Build public-source inputs for the tech SUE pilot: releases, distributions, returns, industries.

Sources are pinned or cached so a rebuild can be checked against the receipt:
- Hugging Face ``CryUshio/ashare-market-base`` at a fixed revision: unadjusted daily bars,
  turnover and ST flags for Shanghai/Shenzhen A-shares.
- The Shenwan monthly industry archive already pinned by ``two_year_sectors``.
- Eastmoney data-center reports, cached per request: ``RPT_LICO_FN_CPD`` (periodic reports
  with parent net profit, published YoY growth and the release timestamp ``EITIME``) and
  ``RPT_SHAREBONUS_DET`` (implemented cash and share distributions by ex-date).

Outputs are Parquet tables plus ``receipt.json`` with input hashes, collection time and
quality counts. Returns use exchange ex-date arithmetic on unadjusted closes; stock-days whose
move exceeds the price band without a known corporate action are left missing and counted.
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import tempfile
from urllib.parse import urlencode
import zipfile

import duckdb
import exchange_calendars as xcals
import numpy as np
import pandas as pd

from .two_year_actions import DATACENTER, download, fetch_month
from .two_year_sectors import SECTORS_SHA

HF_REPO = "CryUshio/ashare-market-base"
HF_REVISION = "5ca4d8ce0ba25a395684e3baf250d4a1a603fdb9"
A_SHARE = r"^(00[0-3]|30[01]|60[0135]|68[89])\d{3}$"
FIRST_PERIOD, LAST_PERIOD = "2019-03-31", "2026-09-30"
ACTIONS_FIRST, ACTIONS_LAST = date(2021, 5, 1), date(2026, 11, 30)
CHINEXT_20PCT = pd.Timestamp("2020-08-24")
CPD_FIELDS = ["SECURITY_CODE", "SECURITY_NAME_ABBR", "SECURITY_TYPE_CODE", "TRADE_MARKET",
              "REPORTDATE", "DATATYPE", "NOTICE_DATE", "UPDATE_DATE", "EITIME",
              "PARENT_NETPROFIT", "SJLTZ", "TOTAL_OPERATE_INCOME", "YSTZ"]


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for block in iter(lambda: source.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def quarter_ends(first: str, last: str) -> list[str]:
    return [p.end_time.date().isoformat() for p in pd.period_range(first, last, freq="Q-DEC")]


def fetch_period(cache: Path, period: str):
    rows, receipts, page = [], [], 1
    while True:
        params = dict(reportName="RPT_LICO_FN_CPD", columns=",".join(CPD_FIELDS), pageNumber=page,
                      pageSize=500, sortColumns="SECURITY_CODE,NOTICE_DATE", sortTypes="1,1",
                      source="WEB", client="WEB", filter=f"(REPORTDATE='{period}')")
        response, receipt = download(cache, f"cpd-{period}-{page}.json",
                                     DATACENTER + "?" + urlencode(params),
                                     lambda r: r.get("success") or r.get("code") == 9201)
        receipts.append(receipt)
        result = response["result"]
        if not result:
            break
        rows.extend(result["data"])
        if page == result["pages"]:
            if len(rows) != result["count"]:
                raise ValueError(f"Incomplete period {period}: {len(rows)} of {result['count']}")
            break
        page += 1
    return rows, receipts


def months(first: date, last: date):
    start, bounds = first, []
    while start <= last:
        end = min((start.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1), last)
        bounds.append((start, end))
        start = end + timedelta(days=1)
    return bounds


def build_filings(raw: Path, workers: int):
    cache = raw / "cpd"
    cache.mkdir(parents=True, exist_ok=True)
    with ThreadPoolExecutor(max_workers=workers) as pool:
        parts = list(pool.map(lambda p: fetch_period(cache, p), quarter_ends(FIRST_PERIOD, LAST_PERIOD)))
    rows = [r for part, _ in parts for r in part]
    receipts = [r for _, part in parts for r in part]
    frame = pd.DataFrame(rows, columns=CPD_FIELDS)
    frame = frame[frame.SECURITY_CODE.str.fullmatch(A_SHARE)].copy()
    frame = frame.rename(columns={
        "SECURITY_CODE": "code", "SECURITY_NAME_ABBR": "name", "REPORTDATE": "period",
        "DATATYPE": "report_type", "NOTICE_DATE": "notice_date", "UPDATE_DATE": "update_date",
        "EITIME": "release_time", "PARENT_NETPROFIT": "parent_netprofit_ytd",
        "SJLTZ": "published_profit_yoy_pct", "TOTAL_OPERATE_INCOME": "revenue_ytd",
        "YSTZ": "published_revenue_yoy_pct", "SECURITY_TYPE_CODE": "security_type",
        "TRADE_MARKET": "market"})
    for col in ("period", "notice_date", "update_date", "release_time"):
        frame[col] = pd.to_datetime(frame[col])
    duplicated = frame.duplicated(["code", "period"], keep=False)
    if duplicated.any():
        # Keep the earliest release; later rows for the same period are corrections we cannot date.
        frame = frame.sort_values(["code", "period", "release_time"]).drop_duplicates(["code", "period"])
    return frame.sort_values(["code", "period"]).reset_index(drop=True), receipts, int(duplicated.sum())


def build_actions(raw: Path, workers: int):
    cache = raw / "actions"
    cache.mkdir(parents=True, exist_ok=True)
    with ThreadPoolExecutor(max_workers=workers) as pool:
        parts = list(pool.map(lambda b: fetch_month(cache, b), months(ACTIONS_FIRST, ACTIONS_LAST)))
    rows = [r for part, _ in parts for r in part]
    receipts = [r for _, part in parts for r in part]
    frame = pd.DataFrame(rows)
    frame = frame[frame.SECURITY_CODE.str.fullmatch(A_SHARE) & frame.EX_DIVIDEND_DATE.notna()
                  & frame.ASSIGN_PROGRESS.eq("实施分配")].copy()
    for col in ("PRETAX_BONUS_RMB", "BONUS_RATIO", "IT_RATIO"):
        frame[col] = pd.to_numeric(frame[col], errors="coerce").fillna(0.0) / 10.0
    frame["ex_date"] = pd.to_datetime(frame.EX_DIVIDEND_DATE).dt.normalize()
    keys = ["SECURITY_CODE", "ex_date", "REPORT_DATE", "PRETAX_BONUS_RMB", "BONUS_RATIO", "IT_RATIO"]
    frame = frame.drop_duplicates(keys)
    actions = frame.groupby(["SECURITY_CODE", "ex_date"], as_index=False).agg(
        cash_per_share=("PRETAX_BONUS_RMB", "sum"), bonus_shares=("BONUS_RATIO", "sum"),
        transfer_shares=("IT_RATIO", "sum"), plans=("REPORT_DATE", "count"))
    actions = actions.rename(columns={"SECURITY_CODE": "code"})
    actions["share_ratio"] = actions.bonus_shares + actions.transfer_shares
    return actions, receipts


def price_limit(code: pd.Series, dates: pd.Series, st: pd.Series) -> np.ndarray:
    star = code.str.startswith(("688", "689"))
    chinext = code.str.startswith(("300", "301")) & (dates >= CHINEXT_20PCT)
    wide = star | chinext
    return np.where(wide, 0.20, np.where(st, 0.05, 0.10))


def build_returns(hf: Path, actions: pd.DataFrame, sessions: pd.DatetimeIndex):
    with duckdb.connect() as con:
        bars = con.execute(f"""
            SELECT d.stock_code AS code, d.date, d.open, d.high, d.low, d.close, d.volume, d.amount,
                   v.turn, v.is_st
            FROM read_parquet(?) d LEFT JOIN read_parquet(?) v USING (stock_code, date)
            WHERE regexp_full_match(d.stock_code, '{A_SHARE}') AND d.date BETWEEN ? AND ?
            ORDER BY code, date""", [str(hf / "daily.parquet"), str(hf / "valuation.parquet"),
                                     sessions[0], sessions[-1]]).df()
    bars["date"] = pd.to_datetime(bars.date).dt.normalize().astype("datetime64[ns]")
    off_calendar = int((~bars.date.isin(sessions)).sum())
    bars = bars[bars.date.isin(sessions) & bars.close.gt(0) & bars.open.gt(0)].copy()
    # An ex-date during a suspension takes effect on the stock's next traded session.
    located = pd.merge_asof(actions.sort_values("ex_date"),
                            bars[["code", "date"]].sort_values("date"),
                            left_on="ex_date", right_on="date", by="code", direction="forward")
    unmatched_actions = int(located.date.isna().sum())
    located = located.dropna(subset=["date"]).groupby(["code", "date"], as_index=False)[
        ["cash_per_share", "share_ratio"]].sum()
    bars = bars.merge(located, on=["code", "date"], how="left").sort_values(["code", "date"])
    bars[["cash_per_share", "share_ratio"]] = bars[["cash_per_share", "share_ratio"]].fillna(0.0)
    position = pd.Series(np.arange(len(sessions)), index=sessions)
    bars["session_index"] = bars.date.map(position).astype(int)
    group = bars.groupby("code", sort=False)
    bars["prev_close"] = group.close.shift()
    bars["prev_session_index"] = group.session_index.shift()
    bars["listed_obs"] = group.cumcount()
    bars["reference"] = (bars.prev_close - bars.cash_per_share) / (1.0 + bars.share_ratio)
    bars["ret"] = bars.close / bars.reference - 1.0
    bars["ret_oc"] = bars.close / bars.open - 1.0
    bars["is_st"] = bars.is_st.fillna(False).astype(bool)
    bars["limit"] = price_limit(bars.code, bars.date, bars.is_st)
    contiguous = bars.session_index - bars.prev_session_index == 1
    bars["up_limit_open"] = bars.open >= (bars.reference * (1 + bars.limit)).round(2) - 0.005
    bars["down_limit_open"] = bars.open <= (bars.reference * (1 - bars.limit)).round(2) + 0.005
    # A move beyond the band on consecutive sessions after the listing week implies an unknown action.
    suspect = contiguous & bars.listed_obs.gt(5) & (bars.ret.abs() > bars.limit + 0.02)
    bars["ret_status"] = np.where(bars.prev_close.isna(), "first_observation",
                         np.where(suspect, "unexplained_jump", np.where(contiguous, "ok", "after_gap")))
    bars.loc[bars.ret_status.isin(["first_observation", "unexplained_jump"]), "ret"] = np.nan
    bars.loc[bars.prev_close.isna(), ["up_limit_open", "down_limit_open"]] = False
    turn = bars.turn.where(bars.turn > 0)
    bars["float_shares"] = bars.volume / (turn / 100.0)
    bars["float_shares_med20"] = bars.groupby("code", sort=False).float_shares.transform(
        lambda s: s.rolling(20, min_periods=5).median())
    bars["float_mcap"] = bars.close * bars.float_shares_med20
    keep = ["code", "date", "session_index", "open", "close", "amount", "is_st", "limit", "ret",
            "ret_oc", "ret_status", "up_limit_open", "down_limit_open", "cash_per_share",
            "share_ratio", "float_mcap"]
    counts = bars.ret_status.value_counts().to_dict()
    return bars[keep].reset_index(drop=True), {"off_calendar_rows": off_calendar,
                                               "actions_without_later_bar": unmatched_actions,
                                               "return_status": {k: int(v) for k, v in counts.items()}}


def build_industries(archive: Path):
    if sha256(archive) != SECTORS_SHA:
        raise ValueError("Incorrect historical industry archive")
    frames = []
    with zipfile.ZipFile(archive) as source, tempfile.TemporaryDirectory() as td, duckdb.connect() as con:
        names = sorted(n for n in source.namelist()
                       if n.startswith("shenwan_industry/20") and n.endswith("/industry_baseline.parquet"))
        for name in names:
            path = Path(td) / "baseline.parquet"
            path.write_bytes(source.read(name))
            frames.append(con.execute("SELECT date, level, industry_code, symbol FROM read_parquet(?)",
                                      [str(path)]).df())
        catalog_path = Path(td) / "catalog.parquet"
        catalog_path.write_bytes(source.read("shenwan_industry/industry_catalog.parquet"))
        catalog = con.execute("""SELECT DISTINCT level, industry_code, industry_name
                                 FROM read_parquet(?) WHERE level IN (1, 2)""", [str(catalog_path)]).df()
    table = pd.concat(frames, ignore_index=True)
    table = table[table.level.isin([1, 2])]
    table["code"] = table.symbol.str[:6]
    wide = table.pivot_table(index=["date", "code"], columns="level", values="industry_code",
                             aggfunc="first").reset_index()
    wide.columns = ["snapshot_date", "code", "l1", "l2"]
    wide["snapshot_date"] = pd.to_datetime(wide.snapshot_date).astype("datetime64[ns]")
    names = catalog.drop_duplicates(["level", "industry_code"], keep="last")
    l1 = names[names.level == 1].set_index("industry_code").industry_name
    l2 = names[names.level == 2].set_index("industry_code").industry_name
    wide["l1_name"], wide["l2_name"] = wide.l1.map(l1), wide.l2.map(l2)
    return wide.sort_values(["snapshot_date", "code"]).reset_index(drop=True)


def write(frame: pd.DataFrame, path: Path):
    with duckdb.connect() as con:
        con.register("frame", frame)
        con.execute(f"COPY frame TO '{path}' (FORMAT PARQUET)")
    return {"file": path.name, "rows": int(len(frame)), "sha256": sha256(path)}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("hf", type=Path, help="directory with manifest.json, daily.parquet, valuation.parquet")
    parser.add_argument("shenwan", type=Path, help="pinned shenwan_industry.zip")
    parser.add_argument("out", type=Path)
    parser.add_argument("--workers", type=int, default=4)
    args = parser.parse_args(argv)
    manifest = {f["path"]: f for f in json.loads((args.hf / "manifest.json").read_text())["files"]}
    inputs = {}
    for table in ("daily", "valuation"):
        digest = sha256(args.hf / f"{table}.parquet")
        if digest != manifest[f"{table}.parquet"]["sha256"]:
            raise ValueError(f"{table}.parquet does not match the pinned manifest")
        inputs[table] = {"repo": HF_REPO, "revision": HF_REVISION, "sha256": digest}
    inputs["shenwan"] = {"sha256": SECTORS_SHA}
    args.out.mkdir(parents=True, exist_ok=True)
    raw = args.out / "raw"
    started = datetime.now(timezone.utc).isoformat(timespec="seconds")
    calendar = xcals.get_calendar("XSHG")
    sessions = calendar.sessions_in_range("2021-05-17", "2026-11-27").tz_localize(None)

    filings, cpd_receipts, duplicate_rows = build_filings(raw, args.workers)
    actions, action_receipts = build_actions(raw, args.workers)
    returns, return_counts = build_returns(args.hf, actions, sessions)
    industries = build_industries(args.shenwan)
    sessions_frame = pd.DataFrame({"date": sessions, "session_index": np.arange(len(sessions))})

    outputs = [write(filings, args.out / "filings.parquet"), write(actions, args.out / "actions.parquet"),
               write(returns, args.out / "returns.parquet"), write(industries, args.out / "industries.parquet"),
               write(sessions_frame, args.out / "sessions.parquet")]
    receipt = {
        "built_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "eastmoney_collection_started_utc": started,
        "inputs": inputs,
        "eastmoney": {"cpd_responses": len(cpd_receipts), "action_responses": len(action_receipts),
                      "cpd_periods": [FIRST_PERIOD, LAST_PERIOD],
                      "action_ex_dates": [ACTIONS_FIRST.isoformat(), ACTIONS_LAST.isoformat()],
                      "duplicate_code_period_rows": duplicate_rows,
                      "response_sha256": hashlib.sha256("".join(
                          sorted(r["sha256"] for r in cpd_receipts + action_receipts)).encode()).hexdigest()},
        "sessions": [sessions[0].date().isoformat(), sessions[-1].date().isoformat(), len(sessions)],
        "returns": return_counts,
        "outputs": outputs,
    }
    (args.out / "receipt.json").write_text(json.dumps(receipt, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(receipt, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
