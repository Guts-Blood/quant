"""Independent earlier-period test of slow industry response with matched long-only books."""

import argparse
import hashlib
import json
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd

from . import broad06_delay as pilot
from . import sector_shock_pilot as source

ROOT = pilot.ROOT
CONFIG = ROOT / "research/broad-pilots/06-deep-protocol.json"


def history(market_root, members, cfg, rules):
    spec = json.loads(pilot.SOURCE_CONFIG.read_text())
    tree = json.loads((ROOT / "datasets/sector-shock/sources/quote-tree.json").read_text())
    if tree["sha"] != spec["quote_commit"] or tree["truncated"]:
        raise ValueError("Unexpected quote source tree")
    paths = []
    for row in tree["tree"]:
        gitpath = Path(row["path"])
        if (
            not gitpath.as_posix().startswith("data/v5/daily/")
            or gitpath.suffix != ".parquet"
            or not cfg["warmup_from"] <= gitpath.stem <= cfg["mark_to"]
        ):
            continue
        path = market_root / gitpath.name
        data = path.read_bytes()
        if hashlib.sha1(f"blob {len(data)}\0".encode() + data).hexdigest() != row["sha"]:
            raise ValueError(f"Revision mismatch: {path}")
        paths.append(path)
    paths.sort()
    spec["inputs_start"] = paths[0].stem
    days, codes, roster, bars = source.market_panel(
        spec, paths, members / "csi500.tsv", members / "corrections/membership.parquet"
    )
    sector_file = ROOT / "datasets/sector-shock/sources/shenwan.zip"
    if source.digest(sector_file) != source.SECTORS_SHA:
        raise ValueError("Wrong historical industry archive")
    sector, names = source.industries(sector_file, days, codes)
    p = pilot.build_panel(bars, roster, sector, rules)
    # ChiNext widened from 10% to 20% on 2020-08-24. STAR had 20% throughout.
    for i, day in enumerate(days):
        growth = np.asarray([s.startswith("30") for s in codes])
        star = np.asarray([s.startswith("68") for s in codes])
        wide = star | (growth & (day >= pd.Timestamp("2020-08-24")))
        band = np.where(wide, 0.20, np.where(p["is_st"][i] == 1, 0.05, 0.10))
        ref = np.round(p["preclose"][i] * 100)
        p["up"][i] = np.floor(ref * (1 + band) + 0.50001) / 100
        p["down"][i] = np.floor(ref * (1 - band) + 0.50001) / 100
    p["in_band"] = (p["low"] >= p["down"] - 0.00001) & (p["high"] <= p["up"] + 0.00001)
    locked = (p["low"] == p["high"]) & ((p["close"] >= p["up"]) | (p["close"] <= p["down"]))
    p["eligible"] = p["traded"] & (p["is_st"] == 0) & p["in_band"] & ~locked
    meta = {
        "historical_membership_sha256": source.digest(members / "csi500.tsv"),
        "sector_archive_sha256": source.digest(sector_file),
        "quote_commit": spec["quote_commit"],
        "verified_quote_days": len(days),
        "start": str(days[0].date()),
        "end": str(days[-1].date()),
    }
    return days, codes, p, names, meta


def candidates(days, codes, p, cfg, rules):
    rows, scans = [], []
    times = np.arange(
        days.searchsorted(cfg["first_signal"]),
        days.searchsorted(cfg["last_signal"], side="right"),
        rules["sample_stride"],
    )
    for t in times:
        scored = pilot.sorted_scores(t, p, rules, codes)
        scans.append({"index": int(t), "date": str(days[t].date()), "scored": len(scored)})
        for sec, regime, sign, slow, fast in pilot.matched_rows(scored, rules):
            if regime != "shock":
                continue
            row = {
                "index": int(t),
                "date": str(days[t].date()),
                "sector": sec,
                "sign": sign,
                "mean_abs_shock": abs((slow.shock + fast.shock) / 2),
                "min_adv": min(slow.log_adv, fast.log_adv),
            }
            for arm, s in [("slow", slow), ("fast", fast)]:
                j = int(s.j)
                row[arm] = s.code
                row[arm + "_delay"] = s.delay
                row[arm + "_5"] = pilot.outcome(p, t, j, cfg["horizon"])
                row[arm + "_j"] = j
            rows.append(row)
    return pd.DataFrame(rows), pd.DataFrame(scans)


def select_books(pairs, cfg):
    chosen = pairs.sort_values(
        ["index", "sign", "sector", "min_adv", "slow", "fast"],
        ascending=[True, True, True, False, True, True],
    ).drop_duplicates(["index", "sign", "sector"])
    chosen = (
        chosen.sort_values(
            ["index", "sign", "mean_abs_shock", "sector"], ascending=[True, True, False, True]
        )
        .groupby(["index", "sign"], group_keys=False)
        .head(cfg["max_sectors_each_signal"])
        .copy()
    )
    chosen["pair_id"] = chosen.date + "/" + chosen.slow + "/" + chosen.fast
    return chosen


def event_checks(pairs, scans, days, rules, cfg):
    rows = {}
    for name, buy in [
        ("all", scans),
        (
            "exclude_rebalance",
            scans[
                scans["index"].map(
                    lambda t: not np.isin(days[t - 4 : t + cfg["horizon"] + 1].month, [6, 12]).any()
                )
            ],
        ),
    ]:
        dates = buy.date.tolist()
        both = []
        for tag, sign in [("weak", -1), ("strong", 1)]:
            s = pairs[pairs.date.isin(dates) & pairs.sign.eq(sign)].copy()
            s["fast_slow"] = s.fast_5 - s.slow_5
            x = s.groupby("date").fast_slow.mean().reindex(dates)
            rows[name + "_" + tag] = {
                "attempted": len(s),
                "scored_pairs": int(s.fast_slow.count()),
                "dates": int(x.count()),
                "positive_dates": int(x.gt(0).sum()),
                "fast_minus_slow_pp": 100 * x.mean(),
                "block95_pp": pilot.interval_pp(x, rules),
            }
            both.append(x)
        interaction = both[0] - both[1]
        rows[name + "_interaction"] = {
            "dates": int(interaction.count()),
            "weak_minus_strong_pp": 100 * interaction.mean(),
            "block95_pp": pilot.interval_pp(interaction, rules),
        }
    return rows


def main():
    a = argparse.ArgumentParser(description=__doc__)
    a.add_argument("--quote-dir", type=Path, default=ROOT / "datasets/broad-common/quotes")
    a.add_argument("--membership", type=Path, default=ROOT / "datasets/research-pilot-common")
    a.add_argument("--output", type=Path, default=ROOT / "outputs/broad06-deep")
    a.add_argument("--reuse-candidates", action="store_true")
    a.add_argument("--prepare-only", action="store_true")
    args = a.parse_args()
    cfg = json.loads(CONFIG.read_text())
    rules = json.loads(pilot.PROTOCOL.read_text())
    days, codes, p, names, meta = history(args.quote_dir, args.membership, cfg, rules)
    args.output.mkdir(parents=True, exist_ok=True)
    pairpath = args.output / "candidates.parquet"
    scanpath = args.output / "scans.csv"
    manifest = args.output / "candidate-cache.json"
    expect = {
        "history": meta,
        "protocol": source.digest(CONFIG),
        "pilot_protocol": source.digest(pilot.PROTOCOL),
        "pilot_script": source.digest(Path(pilot.__file__)),
        "script": source.digest(Path(__file__)),
    }
    if args.reuse_candidates:
        cached = json.loads(manifest.read_text())
        if (
            cached["inputs"] != expect
            or cached["pairs"] != source.digest(pairpath)
            or cached["scans"] != source.digest(scanpath)
        ):
            raise ValueError("Cached candidate inputs or outputs changed")
        with duckdb.connect() as db:
            pairs = db.execute("SELECT * FROM read_parquet(?)", [str(pairpath)]).df()
        scans = pd.read_csv(scanpath)
    else:
        pairs, scans = candidates(days, codes, p, cfg, rules)
        with duckdb.connect() as db:
            db.register("candidates", pairs)
            db.execute("COPY candidates TO ? (FORMAT PARQUET)", [str(pairpath)])
        scans.to_csv(scanpath, index=False)
        manifest.write_text(
            json.dumps(
                {
                    "inputs": expect,
                    "pairs": source.digest(pairpath),
                    "scans": source.digest(scanpath),
                },
                indent=2,
            )
            + "\n"
        )
    chosen = select_books(pairs, cfg)
    chosen["industry"] = chosen.sector.map(names)
    tmp = event_checks(pairs, scans, days, rules, cfg)
    (args.output / "events.json").write_text(json.dumps(tmp, allow_nan=False, indent=2) + "\n")
    print(
        "early events", len(pairs), "chosen", len(chosen), "decision dates", len(scans), flush=True
    )
    if not args.prepare_only:
        from .broad06_deep_books import run_books

        run_books(
            days, codes, p, pairs, chosen, scans, rules, cfg, meta, tmp, args.output, args.quote_dir
        )


if __name__ == "__main__":
    main()
