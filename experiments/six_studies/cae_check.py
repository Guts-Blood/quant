"""Compare five-design shortlists on DrivAerML simulation labels.

Run with Python 3 and NumPy. No training or testing of Astra is involved.
Ashton et al., https://arxiv.org/pdf/2408.11969v2, dataset CC-BY-SA-4.0.
Source for the two accounting inputs, Mazda Integrated Report 2026 p. 101.
"""

import csv
import hashlib
import io
import json
import urllib.request
from pathlib import Path

import numpy as np

REVISION = "5d448b209bf654503c64ce7261c34fa125f46392"
ROOT = f"https://huggingface.co/datasets/neashton/drivaerml/resolve/{REVISION}/"
INPUTS = {
    "geom.csv": (
        "geo_parameters_all.csv",
        "2d4e8b3f166d1facab2a38821af2c3cc1dbba47cfbb7bf0814e3e0bf1fe3e829",
    ),
    "const.csv": (
        "force_mom_constref_all.csv",
        "4e9e003da38ccdcacad359451079888361eae221d3c8dad7fd5682250d257865",
    ),
    "var.csv": (
        "force_mom_all.csv",
        "360d0ea616ce5dec4c23f400e1d2e3436fcfab3837a5428688effd95f8f61dd8",
    ),
    "manifest": (
        "splits/manifest.json",
        "032a2e9f88926d9218a1943b51e650135cc78683cad6b0a38f3cf4f9dfba647d",
    ),
}


def read(local):
    name, digest = INPUTS[local]
    path = (
        Path(__file__).resolve().parents[2] / "datasets/six-studies/drivaerml" / local
    )
    if path.is_file():
        data = path.read_bytes()
    else:
        with urllib.request.urlopen(ROOT + name, timeout=30) as response:
            data = response.read()
    if hashlib.sha256(data).hexdigest() != digest:
        raise ValueError(f"Different data in {name}")
    return data.decode()


def rows(local):
    table = csv.reader(io.StringIO(read(local)))
    next(table)
    return {f"run_{k}": list(map(float, values)) for k, *values in table}


def evaluate(area, arm, manifest, designs, targets):
    train, test, val = [manifest[f"{arm}_{s}"] for s in ("train", "test", "val")]
    cases = train + test + val
    assert set(cases) <= targets.keys() and len(cases) == len(set(cases))
    # First target column is cd. Constant reference area keeps drag comparable.
    x, xt = [np.array([[1] + designs[k] for k in a]) for a in (train, test)]
    y, yt = [np.array([targets[k][0] for k in a]) for a in (train, test)]
    coef, _, rank, _ = np.linalg.lstsq(x, y, rcond=None)
    assert rank == 17
    pred = xt @ coef
    selected = np.argsort(pred)[:5]
    actual = np.argsort(yt)[:5]
    return {
        "area": area,
        "arm": arm,
        "n_train": len(train),
        "n_test": len(test),
        "mean_abs_pct_error": float(100 * np.mean(abs(pred / yt - 1))),
        "hits": len(set(selected) & set(actual)),
        "expected_random_hits": 25 / len(test),
        "regret_counts": float((yt[selected].min() - yt.min()) * 1000),
        "best_rank": int(np.argsort(pred).tolist().index(int(actual[0])) + 1),
        "predicted_top5": [test[i] for i in selected],
        "true_top5": [test[i] for i in actual],
    }


def main():
    designs = rows("geom.csv")
    labels = {"constant": rows("const.csv"), "varying": rows("var.csv")}
    manifest = json.loads(read("manifest"))
    assert len(designs) == 500 and len(labels["constant"]) == 484
    assert labels["constant"].keys() == labels["varying"].keys()
    assert manifest["full_test"] == manifest["scarce_test"] == manifest["medium_test"]
    arms = (
        "scarce",
        "medium",
        "full",
        "geometry",
        "low_drag",
        "high_drag",
        "rear_separation",
    )
    results = [
        evaluate(area, arm, manifest, designs, targets)
        for area, targets in labels.items()
        for arm in arms
    ]
    sales, research_costs = 4918172, 160870  # JPY millions, FY ending March 2026
    output = {
        "results": results,
        "r_and_d_net_savings_for_10bps": sales * 0.001 / research_costs,
        "sensitivity_10pct_exposure_20pct_savings_bp": research_costs
        * 0.10
        * 0.20
        / sales
        * 10000,
    }
    print(json.dumps(output, indent=2))


if __name__ == "__main__":
    main()
