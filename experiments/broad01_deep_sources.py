"""Recover earlier annual-summary vintages from historical CSI 500 constituents for deep test 01."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path

import duckdb
import pandas as pd

from .broad01_sources import annual_index, download_doc
from .tech_sue_data import fetch_period
from .two_year_sectors import raw_shares, share_events

INTERVALS = Path("datasets/research-pilot-common/csi500.tsv")
EARLY = (2020, 2021, 2022)


def sample_code(code):
    return hashlib.sha256(code.encode()).digest()[0] < 192


def early_names():
    intervals = pd.read_csv(INTERVALS, sep="\t", names=["symbol", "start", "end"])
    intervals["code"] = intervals.symbol.str[2:].replace({"300114": "302132"})
    by_year = {}
    for year in EARLY:
        # Include every member that could fall at either historical formation day, before applying the code-hash sample.
        relevant = intervals[
            intervals.start.le(f"{year + 2}-02-29")
            & intervals.end.ge(f"{year + 1}-08-01")
        ]
        by_year[year] = sorted(
            code for code in relevant.code.unique() if sample_code(code)
        )
    return by_year


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--cache", type=Path, required=True)
    args = ap.parse_args()
    base = args.cache
    for d in ["shares", "pdf", "index", "annual"]:
        (base / d).mkdir(parents=True, exist_ok=True)
    by_year = early_names()
    manifest = base / "documents.csv"
    if not manifest.exists():
        tasks = [
            (codes[i : i + 8], year)
            for year, codes in by_year.items()
            for i in range(0, len(codes), 8)
        ]
        with ThreadPoolExecutor(max_workers=8) as pool:
            rows = [
                r
                for batch in pool.map(lambda job: annual_index(base, *job), tasks)
                for r in batch
            ]
        pd.DataFrame(rows).sort_values(["notice", "doc"]).drop_duplicates(
            ["code", "year"]
        ).to_csv(manifest, index=False)
    rows = pd.read_csv(manifest, dtype={"code": str}).fillna("").to_dict("records")
    print("Indexed", len(rows), "originals", flush=True)
    codes = sorted(set(c for selected in by_year.values() for c in selected))

    def get_shares():
        s, h = raw_shares(base / "shares", codes)
        events = share_events(s)
        with duckdb.connect() as con:
            con.register("events", events)
            con.table("events").to_parquet(str(base / "share-events.parquet"))
        (base / "shares.sha.json").write_text(json.dumps(h, sort_keys=True))

    with (
        ThreadPoolExecutor(max_workers=2) as pending,
        ThreadPoolExecutor(max_workers=10) as pool,
    ):
        stock_shares = pending.submit(get_shares)
        annual = pending.submit(
            lambda: [fetch_period(base / "annual", f"{y}-12-31") for y in (2018, 2019)]
        )
        docs = list(pool.map(lambda x: download_doc(base, x), rows))
        pd.DataFrame(docs).to_csv(manifest, index=False)
        stock_shares.result()
        annual.result()
    print("Downloaded", sum(bool(r["sha256"]) for r in docs), "originals", flush=True)


if __name__ == "__main__":
    main()
