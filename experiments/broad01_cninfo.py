"""Recover missing issuer original summaries from CNINFO's public archive by dated, paginated searches."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
import hashlib
import json
from pathlib import Path
import re
import subprocess
from urllib.parse import urlencode
from urllib.request import Request, urlopen

import pandas as pd

from .broad01_sources import PDF, get


def search(base, bounds):
    start, end = bounds
    args = dict(
        column="szse",
        tabName="fulltext",
        pageSize=30,
        category="category_ndbg_szsh;",
        stock="",
        searchkey="年度报告摘要",
        seDate=f"{start}~{end}",
        sortName="code",
        sortType="asc",
        isHLtitle="true",
        plate="",
    )
    hits = []
    page = 1
    while True:
        path = base / "cninfo-pages" / f"{start}-{end}-{page}.json"
        if not path.exists():
            for attempt in range(3):
                try:
                    query = Request(
                        "https://www.cninfo.com.cn/new/hisAnnouncement/query?"
                        + urlencode(dict(args, pageNum=page)),
                        data=urlencode(dict(args, pageNum=page)).encode(),
                        headers={
                            "User-Agent": "Mozilla/5.0",
                            "Referer": "https://www.cninfo.com.cn/",
                        },
                    )
                    payload = urlopen(query, timeout=20).read()
                    json.loads(payload)
                    path.write_bytes(payload)
                    break
                except (OSError, ValueError):
                    if attempt == 2:
                        raise
        found = json.loads(path.read_bytes())
        records = found.get("announcements") or []
        hits.extend(records)
        if (
            not records
            or not found.get("hasMore")
            or page * 30 >= found["totalRecordNum"]
        ):
            break
        page += 1
    return hits


def restore(base, row, hit_by_key):
    row.setdefault("source_url", "")
    if row["sha256"]:
        if not row["source_url"]:
            row["source_url"] = PDF.format(row["doc"])
        return row
    hit = hit_by_key.get((row["code"], row["year"], row["notice"]))
    if not hit:
        return row
    url = "https://static.cninfo.com.cn/" + hit["adjunctUrl"]
    path = base / "pdf" / (row["doc"] + ".pdf")
    try:
        data = get(url, path)
        subprocess.run(
            ["pdftotext", "-layout", str(path), str(path.with_suffix(".txt"))],
            check=True,
            capture_output=True,
        )
        row["sha256"] = hashlib.sha256(data).hexdigest()
        row["source_url"] = url
    except (ValueError, OSError, subprocess.CalledProcessError):
        pass
    return row


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--cache", type=Path, required=True)
    base = ap.parse_args().cache
    (base / "cninfo-pages").mkdir(exist_ok=True)
    docs = pd.read_csv(base / "documents.csv", dtype={"code": str}).fillna("")
    jobs = []
    for y in sorted(docs.loc[docs.sha256.eq(""), "year"].unique()):
        d = date(y + 1, 1, 1)
        while d <= date(y + 1, 6, 30):
            end = min(d + timedelta(days=6), date(y + 1, 6, 30))
            # Fetch only weeks containing unexplained issuer records.
            if docs[
                docs.sha256.eq("") & docs.notice.between(d.isoformat(), end.isoformat())
            ].shape[0]:
                jobs.append((d, end))
            d = end + timedelta(days=1)
    by_key = {}
    with ThreadPoolExecutor(max_workers=7) as pool:
        for page in pool.map(lambda b: search(base, b), jobs):
            for hit in page:
                title = re.sub(r"<[^>]+>|\s+", "", hit["announcementTitle"])
                year = re.search(r"(20\d\d)年?年度报告摘要", title)
                if not year or any(
                    w in title for w in ["更正", "更新", "英文", "修订"]
                ):
                    continue
                path = hit.get("adjunctUrl") or ""
                if not re.match(r"finalpage/\d{4}-\d\d-\d\d/\d+\.pdf$", path, re.I):
                    continue
                key = (hit["secCode"], int(year.group(1)), path.split("/")[1])
                by_key.setdefault(key, hit)
    with ThreadPoolExecutor(max_workers=9) as pool:
        rows = list(
            pool.map(lambda row: restore(base, row, by_key), docs.to_dict("records"))
        )
    pd.DataFrame(rows).to_csv(base / "documents.csv", index=False)
    print(
        "Originals with verified PDF after exchange-mandated archive fallback",
        sum(bool(x["sha256"]) for x in rows),
        flush=True,
    )


if __name__ == "__main__":
    main()
