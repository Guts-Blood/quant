"""Collect issuer-published A-share annual summaries and point-in-time share counts for pilot 01."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path
import re
import subprocess
from urllib.parse import urlencode
from urllib.request import Request, urlopen

import duckdb
import pandas as pd

from .two_year_sectors import raw_shares, share_events

ENDPOINT = "https://np-anotice-stock.eastmoney.com/api/security/ann?"
PDF = "https://pdf.dfcfw.com/pdf/H2_{}_1.pdf"


def get(url, path):
    if path.exists():
        return path.read_bytes()
    for attempt in range(3):
        try:
            with urlopen(
                Request(url, headers={"User-Agent": "Mozilla/5.0"}), timeout=22
            ) as response:
                data = response.read()
            if not data or (path.suffix == ".pdf" and not data.startswith(b"%PDF")):
                raise ValueError(f"Unexpected response for {path.name}")
            if path.suffix == ".json":
                json.loads(data)
            path.write_bytes(data)
            return data
        except (OSError, ValueError):
            if attempt == 2:
                raise


def annual_index(base, batch, year):
    node = base / "index"
    begin, end = f"{year + 1}-01-01", f"{year + 1}-06-30"
    params = dict(
        sr=-1,
        page_size=100,
        ann_type="A",
        f_node=1,
        s_node=1,
        begin_time=begin,
        end_time=end,
        stock_list=",".join(batch),
        client_source="web",
    )
    found = []
    page = 1
    while True:
        url = ENDPOINT + urlencode(dict(params, page_index=page))
        path = node / f"{year}-{batch[0]}-{batch[-1]}-{page}.json"
        result = json.loads(get(url, path))["data"]
        for item in result["list"]:
            title = re.sub(r"\s+", "", item["title"])
            if not re.search(rf"{year}年(?:年度报告摘要|年报摘要|度报告摘要)", title):
                continue
            # The earliest original is the price-time evidence. Exclude correction and translation copies.
            if any(word in title for word in ("更正", "修订", "更新", "英文", "取消")):
                continue
            for sec in item["codes"]:
                if sec["stock_code"] in batch:
                    found.append(
                        {
                            "code": sec["stock_code"],
                            "year": year,
                            "doc": item["art_code"],
                            "notice": item["notice_date"][:10],
                            "title": title,
                        }
                    )
        if page * 100 >= result["total_hits"]:
            break
        page += 1
    return found


def download_doc(base, row):
    path = base / "pdf" / (row["doc"] + ".pdf")
    text = path.with_suffix(".txt")
    try:
        body = get(PDF.format(row["doc"]), path)
        if not text.exists():
            subprocess.run(
                ["pdftotext", "-layout", str(path), str(text)],
                check=True,
                capture_output=True,
            )
        row["sha256"] = hashlib.sha256(body).hexdigest()
    except (OSError, ValueError, subprocess.CalledProcessError):
        row["sha256"] = ""
    return row


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--cache", type=Path, required=True)
    ap.add_argument(
        "--membership",
        type=Path,
        default=Path("datasets/research-pilot-common/corrections/membership.parquet"),
    )
    args = ap.parse_args()
    for sub in ["shares", "index", "pdf"]:
        (args.cache / sub).mkdir(parents=True, exist_ok=True)
    with duckdb.connect() as con:
        members = con.execute(
            "SELECT * FROM read_parquet(?)", [str(args.membership)]
        ).df()
    codes = sorted(set(members.stock_code.replace({"300114": "302132"})))
    annual_path = args.cache / "documents.csv"
    if annual_path.exists():
        found = (
            pd.read_csv(annual_path, dtype={"code": str}).fillna("").to_dict("records")
        )
    else:
        jobs = []
        for year in [2023, 2024]:
            mask = members.date.between(f"{year + 1}-08-01", f"{year + 2}-02-28")
            participants = sorted(
                set(members.loc[mask, "stock_code"].replace({"300114": "302132"}))
            )
            jobs.extend(
                (participants[i : i + 8], year) for i in range(0, len(participants), 8)
            )
        with ThreadPoolExecutor(max_workers=8) as pool:
            indexed = pool.map(lambda job: annual_index(args.cache, *job), jobs)
            docs = pd.DataFrame(row for batch in indexed for row in batch)
        docs = docs.sort_values(["notice", "doc"]).drop_duplicates(["year", "code"])
        docs.to_csv(annual_path, index=False)
        found = docs.to_dict("records")
    print("Original summaries:", len(found), flush=True)
    with ThreadPoolExecutor(max_workers=10) as pool:
        manifests = list(pool.map(lambda row: download_doc(args.cache, row), found))
    pd.DataFrame(manifests).to_csv(annual_path, index=False)
    raw, shas = raw_shares(args.cache / "shares", codes)
    share_table = share_events(raw)
    with duckdb.connect() as con:
        con.register("events", share_table)
        con.table("events").to_parquet(str(args.cache / "share-events.parquet"))
    (args.cache / "shares.sha.json").write_text(
        json.dumps(shas, sort_keys=True, indent=2)
    )
    print(
        "Retrieved",
        sum(bool(x["sha256"]) for x in manifests),
        "PDFs and",
        len(share_table),
        "share events",
    )


if __name__ == "__main__":
    main()
