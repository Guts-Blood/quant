"""Recompute or check FCST-002 receipts without modifying any research record."""

import argparse
import hashlib
import json
from pathlib import Path

from . import audit, cases, controls, dojo, eps, livemacro

REPORT = cases.ROOT / "research/agent-feedback"


def digest(root, paths):
    return {path: hashlib.sha256((root / path).read_bytes()).hexdigest() for path in paths}


def internal():
    inputs = [
        "research/cash-value/filings.csv",
        "research/hypotheses/daily/2026-12-18.json",
        cases.DAILY, cases.DCF, "configs/market-data/pilot-disclosures.json",
    ]
    return {
        "study": "FCST-002", "mode": "retrospective_and_synthetic",
        "input_revision": "a53b252be90384883c505bcde5b434530ba2e0d7",
        "sha256": digest(cases.ROOT, inputs),
        "audit": audit.run(), "cases": cases.run(), "controls": controls.run(),
    }


def external(site, earnings, macro):
    return {
        "study": "FCST-002", "mode": "public_snapshot_diagnostics",
        "dojo": dojo.run(site),
        "epsbench": {
            "commit_expected": "bbf988108b59e240b7f045867ffdca54515e5b25",
            "sha256": digest(earnings, [
                "data/instances.csv", "data/prices.csv", "data/ground_truth.csv",
                "data/scores.csv", "stage_1_schema_building/schema_verification_149.csv",
            ]),
            **eps.run(earnings),
        },
        "live_macro": {
            "commit_expected": "ef52f2ce115ad3c8020ae591b04e60ec5a08ed2c",
            "sha256": digest(macro, [
                "Results/ground_truth/data/field_releases_live.csv",
                "Results/data_from_serverA_serverB/final_analysis_data/"
                "model_gpt-5-search-api/2025-11_demand_sectoral_activity.csv",
            ]),
            **livemacro.run(macro),
        },
    }


def stable(value):
    """Ignore sub-picounit floating point differences between platforms."""
    if isinstance(value, float):
        return round(value, 12)
    if isinstance(value, dict):
        return {k: stable(v) for k, v in value.items()}
    if isinstance(value, list):
        return [stable(v) for v in value]
    return value


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--external", type=Path, nargs=3, metavar=("DOJO_SITE", "EPSBENCH", "LIVE_MACRO"))
    parser.add_argument("--check", action="store_true", help="verify the selected receipt")
    args = parser.parse_args()
    name = "external.json" if args.external else "receipt.json"
    result = external(*args.external) if args.external else internal()
    encoded = json.dumps(stable(result), ensure_ascii=False, indent=2, allow_nan=False)
    if args.check:
        if json.loads(encoded) != json.loads((REPORT / name).read_bytes()):
            parser.error(f"{name} differs. Inspect inputs and full output before replacing it.")
        print(f"Verified FCST-002 {name}")
    else:
        print(encoded)


if __name__ == "__main__":
    main()
