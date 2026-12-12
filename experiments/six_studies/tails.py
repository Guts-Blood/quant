"""Recompute diagnostic 05 from the published cash-value ledgers. No backtest.

From the repository root: python -m experiments.six_studies.tails
Optional --out PATH writes the audit tables. Requires numpy and pandas.
"""

import argparse
import hashlib
import json
from pathlib import Path

import numpy as np
import pandas as pd

ARMS = ("ep", "blend", "cash_quality")
SEED = 20261212
N = 20000


def run(root):
    def read(path):
        return pd.read_csv(
            root / path, dtype={"code": str}, float_precision="round_trip"
        )

    cfg = json.loads((root / "protocol.json").read_text(encoding="utf-8"))
    receipt = json.loads((root / "replay-receipt.json").read_text(encoding="utf-8"))
    paths = (
        "protocol.json",
        "replay-receipt.json",
        "scores.csv",
        "selections.csv",
        "nav.csv.gz",
    )
    hashes = {
        name: hashlib.sha256((root / name).read_bytes()).hexdigest() for name in paths
    }
    assert hashes["protocol.json"] == receipt["protocol_sha256"]
    scores = read("scores.csv").sort_values(["date", "code"])
    picks = read("selections.csv").query("schedule == 'quarterly'")
    nav = read("nav.csv.gz").query("era == 'quarterly' and cost_multiplier == 1")
    assert not scores.duplicated(["date", "code"]).any()
    assert (scores.available_at <= scores.date).all()
    assert not nav.duplicated(["arm", "date"]).any()
    assert (nav.nav - nav.equity - nav.cash - nav.receivables).abs().max() < 0.011
    calendar = sorted(nav.date.unique())
    rng = np.random.default_rng(SEED)
    annual = {}
    results, samples = [], []
    null = np.zeros((N, 2), dtype=int)
    for dt, g in scores.groupby("date"):
        g = g.copy()
        entry = calendar[calendar.index(dt) + 1]
        vintage = int(g.vintage.iat[0])
        assert g.vintage.nunique() == 1
        names = picks[picks.entry == entry]
        assert set(names.query("arm=='equal_weight'").code) == set(g.code)
        counts = g.industry.value_counts().sort_index()
        raw = cfg["positions"] * counts / len(g)
        seats = np.floor(raw).astype(int)
        seats.loc[
            (raw - seats)
            .sort_values(kind="stable", ascending=False)
            .index[: cfg["positions"] - seats.sum()]
        ] += 1
        for arm in ARMS:
            g[arm + "_in"] = g.code.isin(names[names.arm == arm].code)
            assert g[arm + "_in"].sum() == cfg["positions"]
            assert g.loc[g[arm + "_in"], "r60"].notna().all()
        m = g.r60.count()
        k = int(np.ceil(m * 0.05))
        rank = g.r60.rank(ascending=False, method="min")
        g["winner"] = rank <= k
        g["strict"] = rank <= np.floor(0.05 * m)
        g["loser"] = g.r60.rank(ascending=True, method="min") <= k
        assert g.winner.sum() == g.loser.sum() == k
        g["quota"] = g.industry.map(seats)
        g["entry"] = entry
        samples.append(g)
        base = np.zeros(2)
        for sector, block in g.groupby("industry"):
            q = int(seats.at[sector])
            for arm in ARMS:
                assert set(
                    block.sort_values([arm, "code"], ascending=[False, True])
                    .head(q)
                    .code
                ) == set(block.loc[block[arm + "_in"], "code"])
            if not q:
                continue
            # Missing labels affect evaluation only; compare against portfolios
            # conditional on q labelled stocks in this industry and quarter.
            labelled = block[block.r60.notna()]
            assert len(labelled) >= q
            tail = labelled[["winner", "loser"]].to_numpy(dtype=int)
            base += q * tail.mean(axis=0)
            # Keep the same random stock priority within each May vintage.
            arrs = []
            for code in labelled.code:
                if (vintage, code) not in annual:
                    annual[vintage, code] = rng.random(N)
                arrs.append(annual[vintage, code])
            order = np.argsort(np.column_stack(arrs), axis=1)[:, :q]
            null += tail[order].sum(axis=1)
        for arm in ARMS:
            chosen = g.loc[g[arm + "_in"]]
            results.append(
                {
                    "date": dt,
                    "entry": entry,
                    "vintage": vintage,
                    "arm": arm,
                    "n": m,
                    "k": k,
                    "winner": chosen.winner.sum(),
                    "loser": chosen.loser.sum(),
                    "winner_base": base[0],
                    "loser_base": base[1],
                    "mean60": chosen.r60.mean(),
                    "upper60": chosen.r60.where(chosen.winner, 0).mean(),
                    "lower60": chosen.r60.where(chosen.loser, 0).mean(),
                    "middle60": chosen.r60.where(
                        ~(chosen.winner | chosen.loser), 0
                    ).mean(),
                }
            )
    frame = pd.concat(samples)
    panel = pd.DataFrame(results)
    summary = []
    for arm, sub in panel.groupby("arm"):
        sel = frame[frame[arm + "_in"]]
        item = {
            "arm": arm,
            "seats": len(sel),
            "companies": sel.code.nunique(),
            "floor_winners": int(sel.strict.sum()),
            "floor_eligible": int(frame.strict.sum()),
            "mean_winner": float(sel.loc[sel.winner, "r60"].mean()),
        }
        for j, tail in enumerate(("winner", "loser")):
            hit = sel[sel[tail]]
            item[tail] = {
                "events": len(hit),
                "unique": hit.code.nunique(),
                "captured_dates": hit.date.nunique(),
                "available": int(frame[tail].sum()),
                "reachable": int(frame.loc[frame.quota.gt(0), tail].sum()),
                "expected": float(sub[tail + "_base"].sum()),
                "random_interval": np.percentile(null[:, j], [2.5, 97.5]).tolist(),
                "random_at_least": float((null[:, j] >= len(hit)).mean()),
                "early": int((hit.date < cfg["split_first_late_signal"]).sum()),
                "late": int((hit.date >= cfg["split_first_late_signal"]).sum()),
            }
        assert np.allclose(sub.mean60, sub.upper60 + sub.middle60 + sub.lower60)
        item.update(sub[["mean60", "upper60", "middle60", "lower60"]].mean().to_dict())
        summary.append(item)
    return frame, panel, {"n": N, "seed": SEED, "files": hashes, "summary": summary}


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--repo", type=Path, default=Path.cwd())
    p.add_argument("--out", type=Path)
    args = p.parse_args()
    events, dates, stats = run(args.repo / "research/cash-value")
    print(json.dumps(stats, ensure_ascii=False, indent=2))
    if args.out:
        args.out.mkdir(parents=True, exist_ok=True)
        events[events.winner | events.loser][
            [
                "date",
                "entry",
                "vintage",
                "industry",
                "code",
                "quota",
                "r60",
                "winner",
                "strict",
                "loser",
                "ep_in",
                "blend_in",
                "cash_quality_in",
            ]
        ].to_csv(args.out / "extremes.csv", index=False)
        dates.to_csv(args.out / "counts.csv", index=False)
        (args.out / "receipt.json").write_text(
            json.dumps(stats, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
