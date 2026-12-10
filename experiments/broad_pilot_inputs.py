"""Restore broad-pilot quote and corporate-action inputs using their pinned source revisions."""

import argparse
import hashlib
import json
from pathlib import Path
from urllib.request import urlopen

import duckdb

from .sector_shock_pilot import CONFIG, stage
from .tech_sue_data import HF_REPO, HF_REVISION
from .two_year_actions import build as build_actions

MEMBER_SHA = "7bf39c09e2161847b56967d36710936c27cafdf983277b90b00e574398e27699"
DIVIDEND_SHA = "19122560a1311be4641cce038a9582903d8b6dce906e29e6992a74aeca81f8bb"


def restore_actions(cache, membership):
    if hashlib.sha256(membership.read_bytes()).hexdigest() != MEMBER_SHA:
        raise ValueError("Expected the corrected historical CSI 500 member-day table")
    dividends = cache / "sources/dividends.parquet"
    if not dividends.exists():
        url = f"https://huggingface.co/datasets/{HF_REPO}/resolve/{HF_REVISION}/base/dividends.parquet"
        data = urlopen(url, timeout=60).read()
        if hashlib.sha256(data).hexdigest() != DIVIDEND_SHA:
            raise ValueError("Dividend source checksum mismatch")
        dividends.parent.mkdir(parents=True, exist_ok=True)
        dividends.write_bytes(data)
    if hashlib.sha256(dividends.read_bytes()).hexdigest() != DIVIDEND_SHA:
        raise ValueError("Cached dividend checksum mismatch")
    snapshot = cache / "snapshot"
    snapshot.mkdir(parents=True, exist_ok=True)
    with duckdb.connect(str(snapshot / "market.duckdb")) as db:
        db.execute(
            "CREATE OR REPLACE TABLE csi500_members AS SELECT * FROM read_parquet(?)",
            [str(membership)],
        )
        db.execute(
            "CREATE OR REPLACE TABLE dividends AS SELECT * FROM read_parquet(?)",
            [str(dividends)],
        )
    build_actions(snapshot, cache / "actions", workers=6)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache", type=Path, default=Path("datasets/broad-common"))
    parser.add_argument(
        "--membership",
        type=Path,
        default=Path("datasets/research-pilot-common/corrections/membership.parquet"),
    )
    parser.add_argument(
        "--actions",
        action="store_true",
        help="Rebuild cash/stock distribution terms for the corrected membership window",
    )
    args = parser.parse_args()
    config = json.loads(CONFIG.read_text())
    prices, industry = stage({**config, "inputs_start": "2019-01-02"}, args.cache)
    print(
        f"{len(prices)} verified quote partitions from {prices[0].stem} through {prices[-1].stem}; {industry.name}"
    )
    if args.actions:
        restore_actions(args.cache, args.membership)


if __name__ == "__main__":
    main()
