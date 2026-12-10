"""Test whether delayed response to industry information predicts next-open relative returns."""

import argparse
import json
from pathlib import Path

import numpy as np
import pandas as pd
from scipy.optimize import linear_sum_assignment

from . import sector_shock_pilot as source


ROOT = Path(__file__).resolve().parents[1]
PROTOCOL = ROOT / "research/broad-pilots/06-protocol.json"
SOURCE_CONFIG = ROOT / "configs/market-data/sector-shock-pilot.json"


def load_inputs(cache, membership):
    config = json.loads(SOURCE_CONFIG.read_text())
    paths, industry_archive = source.stage(config, cache)
    days, codes, roster, bars = source.market_panel(
        config, paths, membership / "csi500.tsv", membership / "corrections/membership.parquet"
    )
    sector, names = source.industries(industry_archive, days, codes)
    return days, codes, roster, bars, sector, names, {
        "quote_commit": config["quote_commit"], "partitions": len(paths),
        "industry_sha256": source.digest(industry_archive),
        "membership_sha256": source.digest(membership / "corrections/membership.parquet"),
        "preperiod_membership_sha256": source.digest(membership / "csi500.tsv"),
    }


def build_panel(bars, roster, sector, rules):
    f = {name: x.to_numpy() for name, x in bars.items()}
    code = roster.columns
    band = np.where(code.str.startswith(("30", "68")), 0.20, 0.10)
    # Price bands need the reference price, including corporate-action resets.
    ref = np.round(f["preclose"] * 100)
    up = np.floor(ref * (1 + band) + 0.50001) / 100
    down = np.floor(ref * (1 - band) + 0.50001) / 100
    traded = (f["trade_status"] == 1) & (f["close"] > 0) & (ref > 0) & (f["amount"] > 0)
    normal = traded & (f["is_st"] == 0)
    inside_band = (f["high"] <= up + 0.00001) & (f["low"] >= down - 0.00001)
    locked = (f["high"] == f["low"]) & ((f["close"] >= up) | (f["close"] <= down))
    eligible = normal & inside_band & ~locked
    ret = np.where(traded, f["close"] / f["preclose"] - 1, np.nan)
    member = roster.to_numpy()
    valid_member = member & normal
    value = np.where(valid_member, ret, 0)
    count = valid_member.sum(axis=1, keepdims=True) - valid_member
    market = (value.sum(axis=1, keepdims=True) - value) / count
    sec = sector.to_numpy()
    peer = np.full_like(ret, np.nan)
    for sid in np.unique(sec[sec >= 0]):
        belongs = sec == sid
        eligible_peer = belongs & valid_member
        value = np.where(eligible_peer, ret, 0)
        denom = eligible_peer.sum(axis=1, keepdims=True) - eligible_peer
        num = value.sum(axis=1, keepdims=True) - value
        np.divide(num, denom, out=peer, where=belongs & (denom >= rules["min_other_industry_members"]))
    return {
        **f, "eligible": eligible, "traded": traded, "raw": ret, "sector": sec,
        "peer": peer, "z": peer - market, "market": market, "member": member,
        "up": up, "down": down, "in_band": inside_band,
    }


def sorted_scores(t, p, rules, code):
    window = rules["lookback"]
    impulse = rules["shock_days"]
    # First impulse date is t-impulse+1. Last training date is exactly t-impulse.
    stop = t - impulse + 1
    begin = stop - window
    lag_n = rules["industry_lags"]
    sid = p["sector"][t]
    current = p["member"][t] & p["eligible"][stop:t+1].all(axis=0) & (sid >= 0)
    fixed_sector = (p["sector"][begin-lag_n:t+1] == sid).all(axis=0)
    shock = np.log1p(p["peer"][stop:t+1]).sum(axis=0) - np.log1p(p["market"][stop:t+1]).sum(axis=0)
    relative = np.log1p(p["raw"][stop:t+1]).sum(axis=0) - np.log1p(p["peer"][stop:t+1]).sum(axis=0)
    liq_start = stop - rules["liquidity_lookback"]
    liquid = p["eligible"][liq_start:stop]
    n_liquid = liquid.sum(axis=0)
    usable = n_liquid > 0
    adv = np.full(liquid.shape[1], np.nan)
    adv[usable] = np.nanmedian(np.where(liquid[:, usable], p["amount"][liq_start:stop, usable], np.nan), axis=0)
    candidates = current & fixed_sector & np.isfinite(shock) & np.isfinite(relative) & (adv > 0) & (n_liquid >= 18)
    rows = []
    for j in np.flatnonzero(candidates):
        y = p["raw"][begin:stop, j]
        x = np.column_stack([np.ones(window), p["market"][begin:stop, j]] + [
            p["z"][begin-lag:stop-lag, j] for lag in range(lag_n+1)
        ])
        valid = np.isfinite(x).all(axis=1) & np.isfinite(y) & p["eligible"][begin:stop, j]
        if valid.sum() < rules["minimum_observations"]:
            continue
        x, y = x[valid], y[valid]
        total = np.sum((y - y.mean()) ** 2)
        if total <= 0:
            continue
        full, _, full_rank, _ = np.linalg.lstsq(x, y, rcond=None)
        if full_rank != x.shape[1]:
            continue
        base = np.linalg.lstsq(x[:, :3], y, rcond=None)[0]
        r2_f = 1 - np.sum((y - x @ full) ** 2) / total
        r2_r = 1 - np.sum((y - x[:, :3] @ base) ** 2) / total
        if r2_f <= 1e-8:
            continue
        rows.append({
            "j": j, "code": code[j], "sector": sid[j], "delay": (r2_f-r2_r)/r2_f,
            "shock": shock[j], "market_beta": base[1], "industry_beta": base[2],
            "log_adv": np.log(adv[j]), "pre_relative_return": relative[j],
            "lag_sum": full[3:].sum(),
        })
    return pd.DataFrame(rows)


def matched_rows(scored, rules):
    cutoffs = rules["matching"]
    scales = np.array([cutoffs["market_beta"], cutoffs["industry_beta"], np.log(cutoffs["log_adv_ratio"]),
                       cutoffs["pre_relative_return"]])
    dims = ["market_beta", "industry_beta", "log_adv", "pre_relative_return"]
    if scored.empty:
        return
    for sector, group in scored.groupby("sector"):
        if len(group) < rules["min_sector_for_ranks"]:
            continue
        group = group.sort_values(["delay", "code"])
        n = len(group) // 3
        group = group.copy()
        group["regime"] = np.where(group.shock.abs() >= rules["shock_min"], "shock", "quiet")
        group["sign"] = np.sign(group.shock).astype(int)
        slow, fast = group.iloc[-n:], group.iloc[:n]
        for (regime, sign), left in slow.groupby(["regime", "sign"]):
            right = fast[(fast.regime == regime) & (fast.sign == sign)]
            if right.empty or sign == 0:
                continue
            gap = np.abs(left[dims].to_numpy()[:, None, :] - right[dims].to_numpy()[None, :, :]) / scales
            feasible = (gap <= 1).all(axis=2)
            cost = np.where(feasible, (gap**2).sum(axis=2), 1e9)
            l_idx, r_idx = linear_sum_assignment(cost)
            for a, b in zip(l_idx, r_idx):
                if feasible[a, b]:
                    yield sector, regime, sign, left.iloc[a], right.iloc[b]


def outcome(p, t, j, horizon):
    start, end = t + 1, t + horizon
    if end >= len(p["raw"]):
        return np.nan
    if not p["traded"][start:end+1, j].all() or np.any(p["is_st"][start:end+1, j] != 0):
        return np.nan
    # Both stock legs represent independent buys and sales. Exclude possible one-sided locks.
    if (not np.isfinite(p["open"][start, j]) or p["open"][start, j] <= 0 or
            not p["in_band"][start, j] or not p["in_band"][end, j] or
            p["open"][start, j] >= p["up"][start, j] or p["close"][end, j] <= p["down"][end, j]):
        return np.nan
    return (p["close"][start, j] / p["open"][start, j] *
            np.prod(1 + p["raw"][start+1:end+1, j]) - 1)


def eval_at(t, p, rules, codes):
    scores = sorted_scores(t, p, rules, codes)
    records = []
    for sec, regime, sign, s, f in matched_rows(scores, rules):
        line = {"sector": sec, "regime": regime, "sign": sign}
        for arm, stock in (("slow", s), ("fast", f)):
            line[arm] = stock.code
            for key in ["shock", "delay", "pre_relative_return", "lag_sum", "log_adv", "market_beta", "industry_beta"]:
                line[f"{arm}_{key}"] = stock[key]
            for h in (rules["primary_horizon"], rules["secondary_horizon"]):
                line[f"{arm}_{h}"] = outcome(p, t, int(stock.j), h)
        records.append(line)
    return len(scores), records


def interval_pp(aligned, rules):
    # Same four consecutive decision-date blocks for each arm, including dates without eligible pairs.
    block = rules["bootstrap_block_signals"]
    blocks = [a.dropna().to_numpy() for _, a in aligned.groupby(np.arange(len(aligned)) // block)]
    sums = np.array([b.sum() for b in blocks])
    counts = np.array([len(b) for b in blocks])
    rng = np.random.default_rng(rules["bootstrap_seed"])
    indices = rng.integers(0, len(blocks), (rules["bootstrap_repetitions"], len(blocks)))
    totals = counts[indices].sum(axis=1)
    boot = sums[indices].sum(axis=1)[totals>0] / totals[totals>0]
    return list(100 * np.quantile(boot, [.025, .975])) if len(boot) else None


def describe(frame, dates, horizon, rules):
    slow, fast = f"slow_{horizon}", f"fast_{horizon}"
    v = frame.dropna(subset=[slow, fast]).copy()
    v["signed"] = v.sign * (v[slow] - v[fast])
    v["raw_spread"] = v[slow] - v[fast]
    by_date = v.groupby("date")[[slow, fast, "signed", "raw_spread"]].mean()
    aligned = by_date.signed.reindex(dates)
    return {
        "candidate_pairs": len(frame), "complete_pairs": len(v), "dates": len(by_date),
        "industries": int(v.sector.nunique()), "signed_equal_date_pp": 100 * by_date.signed.mean(),
        "raw_equal_date_slow_minus_fast_pp": 100 * by_date.raw_spread.mean(),
        "slow_equal_date_pct": 100 * by_date[slow].mean(), "fast_equal_date_pct": 100 * by_date[fast].mean(),
        "winning_dates": int(by_date.signed.gt(0).sum()),
        "block95_signed_pp": interval_pp(aligned, rules),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache", type=Path, default=ROOT / "datasets/sector-shock")
    parser.add_argument("--membership", type=Path, default=ROOT / "datasets/research-pilot-common")
    parser.add_argument("--out", type=Path, default=ROOT / "outputs/broad06")
    args = parser.parse_args()
    rules = json.loads(PROTOCOL.read_text())
    days, codes, roster, bars, sec, names, sources = load_inputs(args.cache, args.membership)
    p = build_panel(bars, roster, sec, rules)
    records, completion = [], []
    grid = np.arange(days.searchsorted(rules["sample_start"]), days.searchsorted(rules["sample_end"], side="right"),
                     rules["sample_stride"])
    for t in grid:
        score_n, result = eval_at(t, p, rules, codes)
        day = str(days[t].date())
        for row in result:
            row["date"] = day
            row["industry"] = names[row["sector"]]
        completion.append({"date": day, "scores": score_n, "matched_pairs": len(result)})
        records.extend(result)
    frame = pd.DataFrame(records)
    dates = [row["date"] for row in completion]
    summary = {}
    for h in (rules["primary_horizon"], rules["secondary_horizon"]):
        # Exclude decision dates with administratively truncated horizon from inference.
        full_dates = [d for t, d in zip(grid, dates) if t+h < len(days)]
        g = frame[frame.date.isin(full_dates)]
        shock = g[g.regime.eq("shock")]
        groups = {
            "primary": shock, "up": shock[shock.sign.eq(1)], "down": shock[shock.sign.eq(-1)],
            "quiet": g[g.regime.eq("quiet")],
            "early": shock[shock.date.lt(rules["split"])], "late": shock[shock.date.ge(rules["split"])],
            "positive_lag_sum_slow": shock[shock.slow_lag_sum.gt(0)],
        }
        for k, sub in groups.items():
            sd = [d for d in full_dates if (k != "early" or d < rules["split"]) and (k != "late" or d >= rules["split"])]
            summary[f"{k}_{h}"] = describe(sub, sd, h, rules)
        signed_paths = shock.assign(raw_spread=shock[f"slow_{h}"] - shock[f"fast_{h}"])
        by_sign = signed_paths.groupby(["date", "sign"]).raw_spread.mean().unstack()
        interaction = (by_sign[1] - by_sign[-1]).reindex(full_dates)
        summary[f"up_minus_down_interaction_{h}"] = {
            "dates": int(interaction.count()),
            "slow_fast_up_minus_down_pp": 100 * interaction.mean(),
            "interval_pp": interval_pp(interaction, rules),
        }
    args.out.mkdir(exist_ok=True, parents=True)
    pairs = args.out / "06-pairs.csv"
    frame.to_csv(pairs, index=False, float_format="%.10g")
    by_regime = []
    for row in completion:
        day_sample = frame[frame.date.eq(row["date"])]
        record = dict(row)
        for typ in ["shock", "quiet"]:
            sub = day_sample[day_sample.regime.eq(typ)]
            record[f"{typ}_candidates"] = len(sub)
            for h in (rules["primary_horizon"], rules["secondary_horizon"]):
                spread = sub.sign * (sub[f"slow_{h}"] - sub[f"fast_{h}"])
                record[f"{typ}_{h}_n"] = int(spread.count())
                record[f"{typ}_{h}_signed_pp"] = 100 * spread.mean()
        by_regime.append(record)
    dated = args.out / "06-dates.csv"
    pd.DataFrame(by_regime).to_csv(dated, index=False, float_format="%.10g")
    receipt = {"source": sources, "protocol_sha256": source.digest(PROTOCOL),
               "script_sha256": source.digest(Path(__file__)), "pair_sha256": source.digest(pairs),
               "dates_sha256": source.digest(dated), "summary": summary,
               "decision_dates": len(dates), "first_date": dates[0], "last_date": dates[-1],
               "score_count_min_median_max": np.quantile([r["scores"] for r in completion], [0, .5, 1]).tolist()}
    (args.out / "06-results.json").write_text(json.dumps(receipt, ensure_ascii=False, indent=2, allow_nan=False)+"\n")


if __name__ == "__main__":
    main()
