"""Measure winning-day frequency at fixed industry and formation-period return."""
from __future__ import annotations

import json

import numpy as np
import pandas as pd

from .sector_shock_pilot import CONFIG, ROOT, digest, industries, market_panel, stage

CONFIG05 = ROOT / "research/broad-pilots/05-config.json"


def load_tape(through):
    base = ROOT / "datasets/sector-shock"
    cfg = json.loads(CONFIG.read_text())
    cfg["last_mark"] = through
    paths, industry_zip = stage(cfg, base)
    pool = ROOT / "datasets/research-pilot-common"
    days, codes, member, bars = market_panel(
        cfg, paths, pool / "csi500.tsv", pool / "corrections/membership.parquet"
    )
    sector, labels = industries(industry_zip, days, codes)
    return days, member, bars, sector, labels


def daily_components(member, bars, sector, min_peers):
    px, ref = bars["close"], bars["preclose"]
    valid = (bars["trade_status"].eq(1) & bars["amount"].gt(0) & px.gt(0)
             & ref.gt(0) & bars["is_st"].eq(0))
    ret = (px / ref - 1).where(valid)
    ref_return = ret * np.nan
    for industry in np.unique(sector):
        if industry < 0:
            continue
        cluster = sector.eq(industry)
        pool = cluster & valid & member
        total = ret.where(pool).sum(axis=1)
        count = pool.sum(axis=1)
        numerator = ret.where(pool, 0).rsub(total, axis=0)
        denominator = pool.astype(int).rsub(count, axis=0)
        peers = (numerator / denominator.where(denominator >= min_peers)).where(cluster)
        ref_return = ref_return.fillna(peers)
    rel = np.log1p(ret) - np.log1p(ref_return)
    return valid, ret, rel


def month_signals(days, member, bars, sector, cfg):
    valid, ret, relative_log = daily_components(member, bars, sector, cfg["min_peers"])
    history = cfg["lookback"]
    skip = cfg["skip"]
    required = cfg["min_observations"]
    frames = []
    # The final partial calendar month is never treated as a genuine rebalance date.
    month_ends = days[:-1][days[:-1].to_period("M") != days[1:].to_period("M")]
    for date in month_ends[month_ends >= cfg["first_signal"]]:
        t = days.get_loc(date)
        window = relative_log.iloc[t - skip - history + 1:t - skip + 1]
        observed = window.count()
        stock_window = ret.loc[window.index].where(window.notna())
        frame = pd.DataFrame({
            "sector": sector.loc[date], "up": window.gt(0).sum() / observed,
            "momentum": window.sum(), "volatility": stock_window.std(),
            "max_return": stock_window.max(), "n_observed": observed,
        })
        active = member.loc[date] & valid.loc[date] & sector.loc[date].ge(0)
        # On signal day at least five other tradeable members must still share the industry.
        peer_n = active.groupby(sector.loc[date]).transform("sum") - 1
        eligible = active & peer_n.ge(cfg["min_peers"]) & observed.ge(required)
        frame = frame[eligible].rename_axis("code").reset_index()
        frame["date"] = date
        frames.append(frame)
    return pd.concat(frames, ignore_index=True)


def match(frame, cfg, strict):
    """By closest momentum first; each issuer can occur once per date and rule."""
    records = []
    for (date, sector), stocks in frame.groupby(["date", "sector"], sort=True):
        g = stocks.sort_values("code").reset_index(drop=True)
        freq = g.up.to_numpy()
        strength = g.momentum.to_numpy()
        difference = freq[:, None] - freq[None, :]
        gap = np.abs(strength[:, None] - strength[None, :])
        eligible = (difference >= cfg["min_frequency_difference"] - 1e-12) & (gap <= cfg["momentum_caliper"])
        if strict:
            for col, tolerance in (("volatility", cfg["volatility_caliper"]), ("max_return", cfg["maximum_caliper"])):
                x = g[col].to_numpy()
                eligible &= np.abs(x[:, None] - x[None, :]) <= tolerance
        high, low = np.nonzero(eligible)
        order = np.lexsort((low, high, -difference[high, low], gap[high, low]))
        used = set()
        for index in order:
            a, b = high[index], low[index]
            if a in used or b in used:
                continue
            used.update((a, b))
            row = {"date": date, "sector": int(sector), "strict": strict}
            for leg, i in (("high", a), ("low", b)):
                for field in ("code", "up", "momentum", "volatility", "max_return"):
                    row[f"{leg}_{field}"] = g.at[i, field]
            records.append(row)
    return pd.DataFrame.from_records(records)


def forward_marks(signals, days, bars, horizons):
    """Next-open to horizon close, chaining exchange ex-rights reference prices."""
    close, open_px, ref = bars["close"], bars["open"], bars["preclose"]
    daily = (close / ref).where((close > 0) & (ref > 0))
    # Only explicit suspension records may carry forward the last marked value.
    daily = daily.mask(bars["trade_status"].eq(0), 1)
    tradable = bars["trade_status"].eq(1) & bars["amount"].gt(0)
    marks = {}
    for date in signals.date.unique():
        t = days.get_loc(date)
        for h in horizons:
            if t + h >= len(days):
                continue
            available = tradable.iloc[t + 1] & close.iloc[t + 1].gt(0) & open_px.iloc[t + 1].gt(0)
            gains = ((close.iloc[t + 1] / open_px.iloc[t + 1])
                     * daily.iloc[t + 2:t + h + 1].prod(min_count=h - 1) - 1).where(available)
            marks[(date, h)] = gains
    return marks


def apply_marks(table, marks, horizons, legs):
    blocks = []
    for date, group in table.groupby("date", sort=True):
        block = group.copy()
        for h in horizons:
            values = marks.get((date, h))
            for source, target in legs:
                block[f"{target}r{h}"] = block[source].map(values) if values is not None else np.nan
        blocks.append(block)
    return pd.concat(blocks, ignore_index=True)


def partial_ic(signals, horizons):
    """Residual Spearman correlation after industry and formation-period characteristics."""
    records = []
    for date, group in signals.groupby("date"):
        for h in horizons:
            col = f"r{h}"
            frame = group.dropna(subset=[col])
            if frame.empty:
                continue
            sectors = pd.get_dummies(frame.sector, dtype=float).to_numpy()
            ranks = frame[["up", col, "momentum", "volatility", "max_return"]].rank(pct=True)
            for strict in (False, True):
                controls = ["momentum", "volatility", "max_return"] if strict else ["momentum"]
                x = np.column_stack([sectors, ranks[controls]])
                y = ranks[["up", col]].to_numpy()
                residual = y - x @ np.linalg.lstsq(x, y, rcond=None)[0]
                records.append(dict(date=date, horizon=h, strict=strict, scored=len(frame),
                                    partial_ic=np.corrcoef(residual.T)[0, 1]))
    return pd.DataFrame(records)


def monthly_results(pairs, horizons):
    records = []
    for (date, strict), group in pairs.groupby(["date", "strict"]):
        winners = (group.high_momentum > 0) & (group.low_momentum > 0)
        losers = (group.high_momentum < 0) & (group.low_momentum < 0)
        for h in horizons:
            for name, subset in [("all", group), ("winners", group[winners]), ("losers", group[losers])]:
                hcol, lcol = f"high_r{h}", f"low_r{h}"
                scored = subset.dropna(subset=[hcol, lcol])
                if scored.empty:
                    continue
                records.append(dict(
                    date=date, strict=strict, segment=name, horizon=h,
                    pairs=len(subset), marked=len(scored), industries=scored.sector.nunique(),
                    high=scored[hcol].mean(), low=scored[lcol].mean(),
                    difference=(scored[hcol] - scored[lcol]).mean(),
                    high_up=scored.high_up.mean(), low_up=scored.low_up.mean(),
                    abs_momentum_gap=(scored.high_momentum - scored.low_momentum).abs().mean(),
                ))
    return pd.DataFrame.from_records(records)


def aggregate(months, cfg):
    records = []
    for (strict, segment, horizon), group in months.groupby(["strict", "segment", "horizon"]):
        g = group.sort_values("date")
        delta = g.difference.to_numpy()
        n = len(delta)
        block = cfg["bootstrap_months"]
        rng = np.random.default_rng(cfg["seed"])
        starts = rng.integers(0, n, (cfg["draws"], int(np.ceil(n / block))))
        indices = ((starts[:, :, None] + np.arange(block)) % n).reshape(len(starts), -1)[:, :n]
        bounds = np.quantile(delta[indices].mean(axis=1), [0.025, 0.975])
        records.append(dict(
            strict=bool(strict), segment=segment, horizon=int(horizon), months=n,
            first=str(g.date.min().date()), last=str(g.date.max().date()),
            matched_observations=int(g.pairs.sum()), marked_pairs=int(g.marked.sum()),
            high=float(g.high.mean()), low=float(g.low.mean()), spread=float(delta.mean()),
            ci95=bounds.tolist(), positive_months=int((delta > 0).sum()),
            average_frequency_gap=float((g.high_up - g.low_up).mean()),
            average_absolute_match_gap=float(g.abs_momentum_gap.mean()),
        ))
    return records


def main():
    cfg = json.loads(CONFIG05.read_text())
    output = ROOT / "research/broad-pilots"
    work = ROOT / "outputs/broad05"
    work.mkdir(exist_ok=True, parents=True)
    days, roster, bars, sectors, labels = load_tape(cfg["screen_cutoff"])
    signals = month_signals(days, roster, bars, sectors, cfg)
    pairs = pd.concat([match(signals, cfg, strict) for strict in (False, True)], ignore_index=True)
    marks = forward_marks(signals, days, bars, cfg["horizons"])
    pairs = apply_marks(pairs, marks, cfg["horizons"], [("high_code", "high_"), ("low_code", "low_")])
    labels_all = apply_marks(signals, marks, cfg["horizons"], [("code", "")])
    correlations = partial_ic(labels_all, cfg["horizons"])
    correlations.to_csv(output / "05-rank-ic.csv", index=False, float_format="%.9f")
    pairs["industry"] = pairs.sector.map(labels)
    pairfile = work / "stage1-pairs.csv"
    pairs.to_csv(pairfile, index=False, float_format="%.10f")
    longest = max(cfg["horizons"])
    complete = pairs[pairs.strict & pairs[f"high_r{longest}"].notna()
                     & pairs[f"low_r{longest}"].notna()]
    examples = complete[complete.date.eq(complete.date.max()) & complete.high_momentum.gt(0)
                        & complete.low_momentum.gt(0)]
    examples.to_csv(output / "05-examples.csv", index=False, float_format="%.9f")
    months = monthly_results(pairs, cfg["horizons"])
    months.to_csv(output / "05-months.csv", index=False, float_format="%.9f")
    counts = signals.groupby("date").code.nunique()
    receipt = {
        "snapshot": cfg["screen_cutoff"], "stage": "pre-2026 gross diagnostic",
        "scored_snapshots": int(len(counts)), "scored_min": int(counts.min()),
        "scored_median": float(counts.median()), "scored_max": int(counts.max()),
        "pairs_sha256": digest(pairfile), "config_sha256": digest(CONFIG05),
        "results": aggregate(months, cfg),
    }
    (output / "05-receipt.json").write_text(json.dumps(receipt, ensure_ascii=False, indent=2) + "\n")
    print(pd.DataFrame(receipt["results"])[["strict", "segment", "horizon", "months", "marked_pairs", "spread", "ci95"]].to_string(index=False))


if __name__ == "__main__":
    main()
