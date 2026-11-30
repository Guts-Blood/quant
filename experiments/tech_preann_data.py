"""Collect performance forecasts, express reports and their release times for the T-PREANN pilot.

Three cached Eastmoney sources, fetched in calendar-month windows by notice date:
- ``RPT_PUBLIC_OP_NEWPREDICT`` rows for indicator 004 (parent net profit), with amount and
  growth ranges, the prior-year value and the forecast type.
- ``RPT_FCI_PERFORMANCEE`` express reports with parent net profit.
- The announcement list for the financial-report category, whose display and entry times give
  the release moment of each forecast or express announcement.

Outputs ``forecasts.parquet``, ``express.parquet``, ``announcements.parquet`` and
``receipt.json`` with response hashes and counts. Values are stored as published.
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timezone
import hashlib
import json
from pathlib import Path
import time
from urllib.error import HTTPError
from urllib.parse import urlencode

import pandas as pd

from .tech_sue_data import A_SHARE, months, sha256, write
from .two_year_actions import DATACENTER, download

ANNOUNCEMENTS = "https://np-anotice-stock.eastmoney.com/api/security/ann"
FIRST, LAST = date(2021, 5, 1), date(2026, 11, 27)
FORECAST_FIELDS = ["SECURITY_CODE", "NOTICE_DATE", "REPORT_DATE", "PREDICT_FINANCE_CODE",
                   "PREDICT_AMT_LOWER", "PREDICT_AMT_UPPER", "ADD_AMP_LOWER", "ADD_AMP_UPPER",
                   "PREDICT_TYPE", "PREYEAR_SAME_PERIOD", "IS_LATEST", "FORECAST_STATE"]
EXPRESS_FIELDS = ["SECURITY_CODE", "NOTICE_DATE", "UPDATE_DATE", "REPORT_DATE", "PARENT_NETPROFIT",
                  "PARENT_NETPROFIT_SQ", "TOTAL_OPERATE_INCOME", "EITIME"]


def datacenter(cache: Path, report: str, fields: list[str], extra: str, bounds):
    start, end = bounds
    rows, receipts, page = [], [], 1
    while True:
        params = dict(reportName=report, columns=",".join(fields), pageNumber=page, pageSize=500,
                      sortColumns="NOTICE_DATE,SECURITY_CODE", sortTypes="1,1", source="WEB", client="WEB",
                      filter=f"(NOTICE_DATE>='{start}')(NOTICE_DATE<='{end}'){extra}")
        response, receipt = download(cache, f"{report}-{start}-{page}.json", DATACENTER + "?" + urlencode(params),
                                     lambda r: r.get("success") or r.get("code") == 9201)
        receipts.append(receipt)
        result = response["result"]
        if not result:
            break
        rows.extend(result["data"])
        if page == result["pages"]:
            if len(rows) != result["count"]:
                raise ValueError(f"Incomplete {report} {start}: {len(rows)} of {result['count']}")
            break
        page += 1
    return rows, receipts


def polite(cache: Path, name: str, url: str, accept, pause: float = 1.0, waits=(60, 120, 300, 600)):
    """The announcement host answers HTTP 567 when polled too fast: pause between requests, back off on 567."""
    if (cache / name).exists():
        return download(cache, name, url, accept)
    for wait in (0, *waits):
        time.sleep(wait or pause)
        try:
            return download(cache, name, url, accept)
        except HTTPError as exc:
            if exc.code != 567 or wait == waits[-1]:
                raise


# The list API splits boards: SHA,SZA omits ChiNext (CYB); STAR (KCB) is queried too and deduplicated.
BOARDS = (("SHA,SZA", "ann"), ("CYB", "ann-cyb"), ("KCB", "ann-kcb"))


def announcements(cache: Path, bounds, board: str = "SHA,SZA", prefix: str = "ann"):
    start, end = bounds
    rows, receipts, page, total = [], [], 1, None
    while True:
        params = dict(sr=-1, page_size=100, page_index=page, ann_type=board, client_source="web",
                      f_node=1, s_node=0, begin_time=str(start), end_time=str(end))
        response, receipt = polite(cache, f"{prefix}-{start}-{page}.json", ANNOUNCEMENTS + "?" + urlencode(params),
                                   lambda r: isinstance(r, dict) and isinstance(r.get("data"), dict))
        receipts.append(receipt)
        data = response["data"]
        total = data["total_hits"]
        batch = data.get("list") or []
        for item in batch:
            columns = "|".join(c.get("column_name", "") for c in item.get("columns") or [])
            for code in item.get("codes") or []:
                rows.append({"code": code.get("stock_code"), "notice_date": item.get("notice_date"),
                             "display_time": item.get("display_time"), "entry_time": item.get("eiTime"),
                             "title": item.get("title"), "columns": columns, "art_code": item.get("art_code")})
        if not batch or page * 100 >= total:
            break
        page += 1
    return rows, receipts, total


def clock(value: pd.Series) -> pd.Series:
    """Parse '2026-01-30 17:01:05:476' style stamps; the trailing millisecond field is dropped."""
    return pd.to_datetime(value.str.slice(0, 19), errors="coerce").astype("datetime64[ns]")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("out", type=Path)
    parser.add_argument("--workers", type=int, default=4)
    args = parser.parse_args(argv)
    raw = args.out / "raw"
    for name in ("forecast", "express", "ann"):
        (raw / name).mkdir(parents=True, exist_ok=True)
    started = datetime.now(timezone.utc).isoformat(timespec="seconds")
    windows = months(FIRST, LAST)
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        forecast_parts = list(pool.map(lambda b: datacenter(raw / "forecast", "RPT_PUBLIC_OP_NEWPREDICT",
                                                            FORECAST_FIELDS, '(PREDICT_FINANCE_CODE="004")', b), windows))
        express_parts = list(pool.map(lambda b: datacenter(raw / "express", "RPT_FCI_PERFORMANCEE",
                                                           EXPRESS_FIELDS, "", b), windows))
    # One request at a time: the announcement host rate-limits parallel polling.
    ann_parts = [announcements(raw / "ann", b, board, prefix) for board, prefix in BOARDS for b in windows]

    forecasts = pd.DataFrame([r for rows, _ in forecast_parts for r in rows], columns=FORECAST_FIELDS)
    forecasts = forecasts[forecasts.SECURITY_CODE.str.fullmatch(A_SHARE)].rename(columns=str.lower)
    forecasts = forecasts.rename(columns={"security_code": "code", "report_date": "period"})
    express = pd.DataFrame([r for rows, _ in express_parts for r in rows], columns=EXPRESS_FIELDS)
    express = express[express.SECURITY_CODE.str.fullmatch(A_SHARE)].rename(columns=str.lower)
    express = express.rename(columns={"security_code": "code", "report_date": "period", "eitime": "vendor_time"})
    for frame, cols in ((forecasts, ("notice_date", "period")),
                        (express, ("notice_date", "update_date", "period", "vendor_time"))):
        for col in cols:
            frame[col] = pd.to_datetime(frame[col]).astype("datetime64[ns]")
    for col in ("predict_amt_lower", "predict_amt_upper", "add_amp_lower", "add_amp_upper", "preyear_same_period"):
        forecasts[col] = pd.to_numeric(forecasts[col], errors="coerce")
    for col in ("parent_netprofit", "parent_netprofit_sq", "total_operate_income"):
        express[col] = pd.to_numeric(express[col], errors="coerce")
    forecasts = forecasts.drop_duplicates().sort_values(["code", "period", "notice_date"]).reset_index(drop=True)
    express = express.drop_duplicates().sort_values(["code", "period", "notice_date"]).reset_index(drop=True)

    ann = pd.DataFrame([r for rows, _, _ in ann_parts for r in rows])
    ann = ann[ann.code.fillna("").str.fullmatch(A_SHARE)].drop_duplicates(["art_code", "code"]).copy()
    ann["notice_date"] = pd.to_datetime(ann.notice_date.str.slice(0, 10)).astype("datetime64[ns]")
    ann["display_time"], ann["entry_time"] = clock(ann.display_time), clock(ann.entry_time)
    ann["kind"] = None
    text = ann["columns"] + " " + ann.title.fillna("")
    ann.loc[text.str.contains("业绩预告"), "kind"] = "forecast"
    ann.loc[text.str.contains("业绩快报"), "kind"] = "express"
    ann = ann.sort_values(["code", "notice_date", "display_time"]).reset_index(drop=True)

    args.out.mkdir(parents=True, exist_ok=True)
    receipts = [r for _, recs in forecast_parts + express_parts for r in recs] + \
               [r for _, recs, _ in ann_parts for r in recs]
    outputs = [write(forecasts, args.out / "forecasts.parquet"), write(express, args.out / "express.parquet"),
               write(ann, args.out / "announcements.parquet")]
    receipt = {
        "built_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "collection_started_utc": started,
        "notice_dates": [FIRST.isoformat(), LAST.isoformat()],
        "responses": len(receipts),
        "response_sha256": hashlib.sha256("".join(sorted(r["sha256"] for r in receipts)).encode()).hexdigest(),
        "announcement_hits_by_month": {f"{board}:{b[0]}": t for (board, _), b, (_, _, t) in
                                       zip([x for x in BOARDS for _ in windows], windows * len(BOARDS), ann_parts)},
        "announcement_kinds": {str(k): int(v) for k, v in ann.kind.value_counts(dropna=False).items()},
        "outputs": outputs,
    }
    (args.out / "receipt.json").write_text(json.dumps(receipt, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({k: v for k, v in receipt.items() if k != "announcement_hits_by_month"}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
