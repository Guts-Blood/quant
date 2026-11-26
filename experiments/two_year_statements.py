"""Collect cached consolidated statement snapshots for the CSI 500 member union."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import time
from urllib.parse import urlencode
from urllib.request import urlopen

import duckdb
import pandas as pd

REPORTS = {
    "GINCOME": "NETPROFIT",
    "GCASHFLOW": "NETCASH_OPERATE",
    "GBALANCE": "TOTAL_ASSETS",
}
URL = "https://datacenter-web.eastmoney.com/api/data/v1/get"
CONFIG = (
    Path(__file__).resolve().parents[1] / "configs/market-data/quality-two-year.json"
)


def fetch_group(raw, codes, report, cfg):
    rows, receipts, page = [], [], 1
    field = REPORTS[report]
    fields = [
        "SECURITY_CODE",
        "REPORT_DATE",
        "REPORT_TYPE",
        "NOTICE_DATE",
        "UPDATE_DATE",
        "CURRENCY",
        field,
    ]
    names = ",".join(f'"{c}"' for c in codes)
    while True:
        params = dict(
            reportName="RPT_F10_FINANCE_" + report,
            columns=",".join(fields),
            pageSize=500,
            sortColumns="SECURITY_CODE,REPORT_DATE",
            sortTypes="1,1",
            pageNumber=page,
            source="WEB",
            client="WEB",
            filter=f"(SECURITY_CODE in ({names}))(REPORT_DATE>='{cfg['periods_start']}')(REPORT_DATE<='{cfg['periods_end']}')",
        )
        url = URL + "?" + urlencode(params)
        key = hashlib.sha256(url.encode()).hexdigest()[:24]
        path = raw / (key + ".json")
        for attempt in range(4):
            try:
                body = (
                    path.read_bytes()
                    if path.exists()
                    else urlopen(url, timeout=40).read()
                )
                payload = json.loads(body)
                if not payload.get("result"):
                    raise ValueError(str(payload)[:180])
                if not path.exists():
                    path.write_bytes(body)
                break
            except Exception:
                if attempt == 3:
                    raise
                time.sleep(1 + attempt)
        result = payload["result"]
        rows.extend(result["data"])
        receipts.append(
            {"url": url, "file": path.name, "sha256": hashlib.sha256(body).hexdigest()}
        )
        if page == result["pages"]:
            if len(rows) != result["count"]:
                raise ValueError("Incomplete result pagination")
            break
        page += 1
    return [
        (
            r["SECURITY_CODE"],
            r["REPORT_DATE"],
            r["NOTICE_DATE"],
            r["UPDATE_DATE"],
            r["CURRENCY"],
            field,
            r[field],
        )
        for r in rows
    ], receipts


def collect(snapshot, folder):
    cfg = json.loads(CONFIG.read_bytes())
    raw = folder / "quality_statements_raw"
    raw.mkdir(exist_ok=True, parents=True)
    with duckdb.connect(str(snapshot / "market.duckdb"), read_only=True) as db:
        codes = [
            r[0]
            for r in db.execute(
                """select distinct stock_code from csi500_members
                where date between '2024-08-01' and ? order by 1""",
                [cfg["end"]],
            ).fetchall()
        ]
    tasks = [
        (codes[i : i + 20], report)
        for report in REPORTS
        for i in range(0, len(codes), 20)
    ]
    with ThreadPoolExecutor(max_workers=8) as ex:
        data = list(ex.map(lambda t: fetch_group(raw, *t, cfg), tasks))
    rows = pd.DataFrame(
        [r for part, _ in data for r in part],
        columns=[
            "stock_code",
            "period",
            "notice",
            "updated",
            "currency",
            "field",
            "value",
        ],
    )
    if rows.duplicated(["stock_code", "period", "field"]).any():
        raise ValueError("Ambiguous statement period")
    for col in ("period", "notice", "updated"):
        rows[col] = pd.to_datetime(rows[col])
    if not set(rows.stock_code).issubset(codes):
        raise ValueError("Unexpected security")
    with duckdb.connect() as db:
        db.register("items", rows)
        db.table("items").write_parquet(
            str(folder / "quality_statements.parquet"), compression="zstd"
        )
    (folder / "quality_statements_manifest.json").write_text(
        json.dumps(
            dict(
                collected_at=datetime.now(timezone.utc).isoformat(),
                unique_member_codes=len(codes),
                row_count=len(rows),
                codes_present=rows.stock_code.nunique(),
                entries=[r for _, part in data for r in part],
            ),
            ensure_ascii=False,
            indent=2,
        )
    )
    print(
        rows.groupby("field").agg(
            rows=("value", "size"),
            observed=("value", "count"),
            companies=("stock_code", "nunique"),
        )
    )


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("snapshot", type=Path)
    p.add_argument("folder", type=Path)
    a = p.parse_args()
    collect(a.snapshot, a.folder)
