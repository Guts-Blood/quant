"""Collect annual consolidated financials for the broad cash-persistence study."""

import argparse
import hashlib
import json
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import urlopen

import duckdb
import pandas as pd

from .two_year_statements import URL

FIELDS = {
    "GINCOME": [
        "NETPROFIT",
        "TOTAL_OPERATE_INCOME",
        "ASSET_IMPAIRMENT_INCOME",
        "CREDIT_IMPAIRMENT_INCOME",
    ],
    "GBALANCE": ["TOTAL_ASSETS"],
    "GCASHFLOW": ["NETCASH_OPERATE"],
}
BASE = ["SECURITY_CODE", "REPORT_DATE", "NOTICE_DATE", "UPDATE_DATE", "CURRENCY"]
MARKET = Path("datasets/sector-shock")
MEMBERS = Path("datasets/research-pilot-common")


def signal_members():
    """One last May close per year, using official repairs where available."""
    with duckdb.connect() as con:
        markets = pd.DatetimeIndex(
            con.execute(
                "select distinct date from read_parquet(?) order by date",
                [str(MARKET / "sources/valuation.parquet")],
            )
            .df()
            .date
        )
        verified = con.execute(
            "select * from read_parquet(?)",
            [str(MEMBERS / "corrections/membership.parquet")],
        ).df()
    history = pd.read_csv(
        MEMBERS / "csi500.tsv",
        sep="\t",
        header=None,
        names=["ticker", "start", "end"],
        parse_dates=["start", "end"],
    )
    rows = []
    for year in range(2021, 2027):
        day = markets[(markets.year == year) & (markets.month == 5)].max()
        if day >= verified.date.min():
            codes = verified.loc[verified.date.eq(day), "stock_code"]
        else:
            codes = history.loc[
                history.start.le(day) & history.end.ge(day), "ticker"
            ].str[2:]
        codes = sorted(set(codes))
        if len(codes) != 500:
            raise ValueError(f"Expected 500 CSI constituents on {day}: {len(codes)}")
        rows.extend((year, day, code) for code in codes)
    return pd.DataFrame(rows, columns=["year", "decision", "code"])


def fetch(task):
    group, family, raw = task
    rows, receipts = [], []
    names = ",".join(f'"{k}"' for k in group)
    for page in range(1, 51):
        params = {
            "reportName": "RPT_F10_FINANCE_" + family,
            "columns": ",".join(BASE + FIELDS[family]),
            "pageSize": 500,
            "sortColumns": "SECURITY_CODE,REPORT_DATE",
            "sortTypes": "1,1",
            "pageNumber": page,
            "source": "WEB",
            "client": "WEB",
            "filter": f"(SECURITY_CODE in ({names}))(REPORT_TYPE=\"年报\")(REPORT_DATE>='2016-12-31')(REPORT_DATE<='2025-12-31')",
        }
        url = URL + "?" + urlencode(params)
        path = raw / (hashlib.sha256(url.encode()).hexdigest()[:24] + ".json")
        for attempt in range(4):
            try:
                body = (
                    path.read_bytes()
                    if path.exists()
                    else urlopen(url, timeout=22).read()
                )
                payload = json.loads(body)
                if not payload.get("success"):
                    raise ValueError(payload.get("message"))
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
                raise ValueError("Incomplete source page sequence")
            break
    return family, rows, receipts


def collect(out):
    raw = out / "raw"
    raw.mkdir(parents=True, exist_ok=True)
    codes = sorted(signal_members().code.unique())
    tasks = [
        (codes[i : i + 35], f, raw) for i in range(0, len(codes), 35) for f in FIELDS
    ]
    by_family = {f: [] for f in FIELDS}
    receipts = []
    with ThreadPoolExecutor(max_workers=5) as pool:
        for family, rows, entries in pool.map(fetch, tasks):
            by_family[family].extend(rows)
            receipts.extend(entries)
    frames = []
    for family, rows in by_family.items():
        frame = pd.DataFrame(rows)
        frame = frame.loc[frame.CURRENCY.eq("CNY")].copy()
        if frame.duplicated(["SECURITY_CODE", "REPORT_DATE"]).any():
            raise ValueError("Duplicate security/fiscal year: " + family)
        # Missing notice/update stamps do not prove availability.
        date = frame[["NOTICE_DATE", "UPDATE_DATE"]].apply(pd.to_datetime)
        frame["known_" + family] = date.max(axis=1, skipna=False) + pd.Timedelta(days=1)
        frames.append(
            frame[["SECURITY_CODE", "REPORT_DATE", "known_" + family, *FIELDS[family]]]
        )
    data = frames[0].merge(frames[1], how="outer").merge(frames[2], how="outer")
    data = data.rename(columns={"SECURITY_CODE": "code", "REPORT_DATE": "period"})
    data["fiscal"] = pd.to_datetime(data.period).dt.year
    with duckdb.connect() as conn:
        conn.register("annual", data)
        conn.table("annual").write_parquet(
            str(out / "annual.parquet"), compression="zstd"
        )
    manifest = {
        "retrieved_utc": datetime.now(UTC).isoformat(),
        "codes": len(codes),
        "rows": len(data),
        "entries": receipts,
    }
    (out / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n"
    )
    print(
        f"{len(data)} issuer years, {len(codes)} requested tickers, {len(receipts)} source pages"
    )


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--out", type=Path, default=Path("outputs/broad03"))
    collect(p.parse_args().out)
