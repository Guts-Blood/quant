"""Recover earlier cash distributions with published payment dates; leave ambiguous events to the marked proxy."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import gzip
import json
from pathlib import Path
import re

import pandas as pd

from .broad01_deep_sources import early_names
from .two_year_actions import fetch_security


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--cache", required=True, type=Path)
    base = ap.parse_args().cache
    folder = base / "actions"
    folder.mkdir(exist_ok=True)
    shared = Path("datasets/broad-common/actions/actions_raw")

    def get(code):
        path = shared / f"f10-{code}.json"
        if path.exists():
            data = path.read_bytes()
            rows = (
                json.loads(
                    gzip.decompress(data) if data.startswith(b"\x1f\x8b") else data
                ).get("fhyx")
                or []
            )
        else:
            rows, _ = fetch_security(folder, code)
            data = (folder / f"f10-{code}.json").read_bytes()
        source = hashlib.sha256(data).hexdigest()
        out = []
        for r in rows:
            ex = (r.get("EX_DIVIDEND_DATE") or "")[:10]
            pay = (r.get("PAY_CASH_DATE") or "")[:10]
            notice = (r.get("NOTICE_DATE") or "")[:10]
            if (
                not ("2021-08-01" <= ex < "2024-08-01")
                or r.get("ASSIGN_PROGRESS") != "实施方案"
            ):
                continue
            a = re.fullmatch(r"10派([\d.]+)元", r["IMPL_PLAN_PROFILE"] or "")
            out.append(
                {
                    "stock_code": code,
                    "date": ex,
                    "pay_date": pay,
                    "cash_per_share": float(a[1]) / 10
                    if a and pay >= ex and notice and notice <= ex
                    else None,
                    "sha256": source,
                    "plan": r["IMPL_PLAN_PROFILE"],
                }
            )
        return out

    codes = sorted({c for group in early_names().values() for c in group})
    with ThreadPoolExecutor(max_workers=6) as pool:
        observations = pd.DataFrame(
            row for rows in pool.map(get, codes) for row in rows
        )
    records = observations[
        ~observations.duplicated(["stock_code", "date"], keep=False)
        & observations.cash_per_share.gt(0)
    ]
    records.to_csv(base / "early-cash.csv", index=False)
    print(
        "Verified earlier cash settlements",
        len(records),
        "issuers",
        records.stock_code.nunique(),
    )


if __name__ == "__main__":
    main()
