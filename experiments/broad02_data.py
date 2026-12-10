"""Fetch the income statement columns needed for the operating-improvement pilot."""

import argparse
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import urlopen

import duckdb

ENDPOINT = "https://datacenter-web.eastmoney.com/api/data/v1/get"
COLUMNS = [
    "SECURITY_CODE",
    "SECURITY_NAME_ABBR",
    "REPORT_DATE",
    "ORG_TYPE",
    "NOTICE_DATE",
    "UPDATE_DATE",
    "TOTAL_OPERATE_INCOME",
    "OPERATE_PROFIT",
]


def fetch(cache, roster):
    cache.mkdir(parents=True, exist_ok=True)
    with duckdb.connect() as con:
        members = sorted(
            set(
                con.execute(
                    "select distinct stock_code from read_parquet(?)", [str(roster)]
                )
                .df()
                .stock_code
            )
            | {"300114"}
        )
    groups = [members[i : i + 12] for i in range(0, len(members), 12)]

    def get(codes):
        path = cache / f"income-{codes[0]}-{codes[-1]}.json"
        if path.exists():
            return
        selected = ",".join(f'"{s}"' for s in codes)
        args = {
            "reportName": "RPT_F10_FINANCE_GINCOME",
            "columns": ",".join(COLUMNS),
            "pageSize": 500,
            "pageNumber": 1,
            "sortColumns": "SECURITY_CODE,REPORT_DATE",
            "sortTypes": "1,1",
            "filter": f"(SECURITY_CODE in ({selected}))(REPORT_DATE>='2021-01-01')(REPORT_DATE<='2026-09-30')",
        }
        url = ENDPOINT + "?" + urlencode(args)
        with urlopen(url, timeout=35) as response:
            payload = json.load(response)
        result = payload.get("result") or {}
        if not result.get("data") or len(result["data"]) != result["count"]:
            raise ValueError(f"Incomplete source for {codes}: {payload.get('message')}")
        path.write_text(
            json.dumps({"url": url, "data": result["data"]}, ensure_ascii=False)
        )

    with ThreadPoolExecutor(max_workers=5) as pool:
        list(pool.map(get, groups))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cache", type=Path)
    parser.add_argument(
        "--roster",
        type=Path,
        default=Path("datasets/research-pilot-common/corrections/membership.parquet"),
    )
    args = parser.parse_args()
    fetch(args.cache, args.roster)
