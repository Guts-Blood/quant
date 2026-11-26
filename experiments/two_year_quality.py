"""Quality research using date-censored, current-vintage consolidated CNY reports."""

import argparse
import json
from pathlib import Path

import numpy as np
import pandas as pd

from .market_version import checksum
from .two_year_rankings import (
    EXECUTION,
    TABLES,
    MarketTape,
    allocate,
    prepare,
    read_frame,
    replay,
    retain,
)
from .two_year_statements import CONFIG

INDEX = ["date", "stock_code"]
FLOW = ["NETCASH_OPERATE", "NETPROFIT"]


def eligible_scores(raw):
    rows = raw.loc[raw.currency.eq("CNY")].copy()
    rows["available"] = rows[["notice", "updated"]].max(
        axis=1, skipna=False
    ) + pd.Timedelta(days=1)
    v = rows.pivot(index=["stock_code", "period"], columns="field", values="value")
    d = rows.pivot(index=["stock_code", "period"], columns="field", values="available")
    latest_notice = rows.groupby(["stock_code", "period"]).notice.min()
    scores = []
    for code, end in v.index:
        previous = end - pd.DateOffset(years=1)
        year_end = pd.Timestamp(year=end.year - 1, month=12, day=31)
        dates = [(end, k) for k in FLOW] + [
            (end, "TOTAL_ASSETS"),
            (previous, "TOTAL_ASSETS"),
        ]
        if end.month != 12:
            dates += [(p, k) for p in (previous, year_end) for k in FLOW]
        if any((code, period) not in d.index for period, field in dates):
            continue
        values = [v.at[(code, p), k] for p, k in dates]
        available = [d.at[(code, p), k] for p, k in dates]
        if any(pd.isna(x) for x in values + available) or min(values[2:4]) <= 0:
            continue
        cfo, profit, end_asset, start_asset = values[:4]
        if end.month != 12:
            last_cfo, last_profit, fy_cfo, fy_profit = values[4:]
            cfo += fy_cfo - last_cfo
            profit += fy_profit - last_profit
        score = (cfo - profit) / ((start_asset + end_asset) * 0.5)
        scores.append(
            (code, end, max(available), score, cfo, profit, start_asset, end_asset)
        )
    periods = pd.DataFrame(
        scores,
        columns=[
            "stock_code",
            "period",
            "available",
            "quality",
            "cfo_ttm",
            "profit_ttm",
            "assets_start",
            "assets_end",
        ],
    )
    return periods, latest_notice.dropna().add(pd.Timedelta(days=1)).rename(
        "notice_live"
    ).reset_index()


def snapshots(periods, notice, dates, codes):
    coverage = []
    for code in codes:
        comp = periods[periods.stock_code.eq(code)].sort_values("period")
        known = notice[notice.stock_code.eq(code)]
        if comp.empty or known.empty:
            continue
        cutoff = dates.to_numpy()[:, None]
        ends, starts = comp.period.to_numpy(), comp.available.to_numpy()
        live = starts[None, :] <= cutoff
        indexes = np.where(live, np.arange(len(ends))[None, :], -1).max(axis=1)
        chosen = comp.iloc[indexes.clip(min=0)]
        current = np.where(
            known.notice_live.to_numpy()[None, :] <= cutoff,
            known.period.to_numpy()[None, :],
            np.datetime64("1900-01-01"),
        ).max(axis=1)
        ages = (dates.to_numpy() - chosen.period.to_numpy()) / np.timedelta64(1, "D")
        eligible = (indexes >= 0) & (ages >= 0) & (ages <= 550)
        fresh = eligible & (ages <= 190) & (current == chosen.period.to_numpy())
        coverage.append(
            pd.DataFrame(
                dict(
                    date=dates,
                    stock_code=code,
                    period=chosen.period.to_numpy(),
                    age_days=ages,
                    live_period=current,
                    quality=chosen.quality.to_numpy(),
                    available=chosen.available.to_numpy(),
                    fresh=fresh,
                    eligible=eligible,
                )
            )[eligible]
        )
    return pd.concat(coverage, ignore_index=True).set_index(INDEX).sort_index()


def label(frame, h):
    op = frame.open.unstack()
    entry = frame.tradable.eq(True).unstack()
    ref = frame.preclose.unstack()
    close = frame.close.unstack()
    cash_adjusted = frame.adj_return.unstack().add(1)
    # Next open to h sessions later open. Interior suspensions use the supplied marks.
    daily = (close / op).shift(-1) * (op / ref).shift(-h - 1)
    for j in range(2, h + 1):
        daily *= cash_adjusted.shift(-j)
    return (
        daily.sub(1)
        .where(entry.shift(-1).eq(True) & entry.shift(-h - 1).eq(True))
        .stack()
        .rename(f"ret{h}")
    )


def conditional(groups, label_name):
    groups = groups.copy()
    keys = ["date", "industry"]
    g = groups.groupby(keys)
    groups["third"] = np.floor(
        3 * (g.value.rank(method="first") - 1) / g.value.transform("size")
    ).astype(int)
    keys.append("third")
    g = groups.groupby(keys)
    size = g.value.transform("size")
    rank = g.quality.rank(method="average")
    third = np.floor(size / 3)
    groups["leg"] = np.select(
        [(size >= 6) & (rank <= third), (size >= 6) & (rank > size - third)],
        ["low", "high"],
        default="",
    )
    bins = (
        groups[groups.leg.ne("")].groupby(keys + ["leg"])[label_name].mean().unstack()
    )
    if not {"low", "high"} <= set(bins.columns):
        return pd.DataFrame()
    bins = bins.dropna(subset=["low", "high"])
    return (
        (bins.high - bins.low)
        .groupby("date")
        .agg(["size", "mean"])
        .rename(columns={"size": "cells", "mean": "high_minus_low"})
    )


def fixed_selection(day, seats, previous):
    selections = {"value_sector": [], "value_quality_sector": []}
    groups = dict(tuple(day.groupby("industry")))
    for sector, n in seats.items():
        if n < 1:
            continue
        eligible = groups.get(sector, day.iloc[:0]).sort_values(
            "value", ascending=False, kind="stable"
        )
        cheap = eligible.head((len(eligible) + 2) // 3).copy()
        cheap["value_quality"] = (
            2 * cheap.value.rank(pct=True) + cheap.quality.rank(pct=True)
        ) / 3
        for arm, key in [
            ("value_sector", "value"),
            ("value_quality_sector", "value_quality"),
        ]:
            order = cheap.sort_values(
                key, ascending=False, kind="stable"
            ).index.tolist()
            chosen = retain(order, previous.get((arm, sector), []), n)
            previous[arm, sector] = chosen
            selections[arm].extend(chosen)
    return selections


def source_crosscheck(raw, output):
    pin = CONFIG.with_name("quality-2023q3-filings.json")
    if not pin.exists():
        return None
    fields = {
        "profit": "NETPROFIT",
        "cash_flow": "NETCASH_OPERATE",
        "assets": "TOTAL_ASSETS",
    }
    periods = {"2022Q3": "2022-09-30", "2022FY": "2022-12-31", "2023Q3": "2023-09-30"}
    rows = []
    lookup = raw.set_index(["stock_code", "period", "field"])
    for filing in json.loads(pin.read_bytes())["filings"]:
        for metric, current, _, page in filing["facts"]:
            idx = (
                filing["symbol"],
                pd.Timestamp(periods[filing["kind"]]),
                fields[metric],
            )
            if idx not in lookup.index:
                continue
            r = lookup.loc[idx]
            unit = float(filing["source_unit_to_cny"])
            orig = float(current) * unit
            rows.append(
                dict(
                    stock_code=idx[0],
                    period=idx[1],
                    metric=metric,
                    issuer_value=orig,
                    vendor_value=r.value,
                    issuer_published=filing["published"],
                    vendor_notice=r.notice,
                    vendor_updated=r.updated,
                    difference=r.value - orig,
                    within_rounding=abs(r.value - orig)
                    <= max(0.01, 0.005 * unit + 0.001),
                    issuer_url=filing["source"],
                    issuer_page=page,
                )
            )
    out = pd.DataFrame(rows)
    out.to_csv(output / "issuer-crosscheck.csv", index=False)
    return {
        "fields_compared": len(out),
        "companies_compared": out.stock_code.nunique(),
        "differences_beyond_rounding": int((~out.within_rounding).sum()),
        "reference_sha256": checksum(pin),
    }


def spread_stats(series):
    if len(series) < 2:
        return None
    vals = series.to_numpy()
    rng = np.random.default_rng(278)
    n = len(vals)
    block = min(40, n)
    starts = rng.integers(n, size=(2000, (n + block - 1) // block))
    index = (starts[:, :, None] + np.arange(block)) % n
    means = vals[index.reshape(2000, -1)[:, :n]].mean(axis=1)
    return dict(
        mean=float(vals.mean()),
        pos_days=int((vals > 0).sum()),
        lower=float(np.quantile(means, 0.025)),
        upper=float(np.quantile(means, 0.975)),
    )


def portfolio(frame, dates, scores, cfg, start, output, tag, seats):
    books = {
        k: {}
        for k in ("value", "value_quality", "value_sector", "value_quality_sector")
    }
    sector_previous = {}
    target_stats = []
    before = {k: [] for k in books}
    pool = scores.copy()
    group = pool.groupby(level="date")
    v = group.value.rank(pct=True)
    pool["value_quality"] = (2 * v + group.quality.rank(pct=True)) / 3
    daily = {day: items.droplevel("date") for day, items in pool.groupby(level="date")}
    sizes = []
    pos = dates.get_loc(pd.Timestamp(start))
    for signal, trade in zip(dates[pos - 1 : -1], dates[pos:]):
        day = daily.get(signal, pool.iloc[:0].droplevel("date"))
        members = frame.loc[trade, "member"].eq(True)
        sizes.append(len(day))
        for arm in ("value", "value_quality"):
            order = day.sort_values(arm, ascending=False, kind="stable").index.tolist()
            before[arm] = retain(order, before[arm], cfg["max_positions"])
            books[arm][trade] = [c for c in before[arm] if members[c]]
        for arm, codes in fixed_selection(day, seats, sector_previous).items():
            kept = [c for c in codes if members[c]]
            books[arm][trade] = kept
            target_stats.append((trade, arm, len(kept), day.loc[kept, "value"].mean()))
    pd.DataFrame(target_stats, columns=["date", "arm", "slots", "mean_ep_rank"]).to_csv(
        output / f"{tag}-sector-target-stats.csv", index=False
    )
    tape = MarketTape(frame)
    tables = {k: [] for k in TABLES}
    for arm, targets in books.items():
        result = replay(arm, targets, tape, dates, cfg, "strict")
        for k, items in zip(TABLES, result):
            tables[k].extend(items)
    tables = {k: pd.DataFrame(v, columns=TABLES[k]) for k, v in tables.items()}
    for k, df in tables.items():
        df.to_csv(output / f"{tag}-{k}.csv.gz", index=False)
    attributed = (
        tables["pnl"].groupby(["industry", "arm"]).net_pnl.sum().unstack(fill_value=0)
    )
    for label, base, overlay in [
        ("unconstrained", "value", "value_quality"),
        ("fixed_sector", "value_sector", "value_quality_sector"),
    ]:
        attributed[label + "_increment_yuan"] = attributed[overlay] - attributed[base]
        contribution = attributed[label + "_increment_yuan"]
        attributed[label + "_excluding_sector_pp"] = (
            (contribution.sum() - contribution) * 100 / cfg["initial_cash"]
        )
    attributed.to_csv(output / f"{tag}-sector-attribution.csv")
    nav = tables["daily"].pivot(index="date", columns="arm", values="nav")
    statistics = []
    for period, part in [
        ("all", nav),
        *nav.groupby(nav.index.year),
        *nav.groupby(nav.index.to_period("Q")),
    ]:
        previous = nav.shift(1, fill_value=cfg["initial_cash"]).loc[part.index[0]]
        results = part.iloc[-1] / previous - 1
        statistics.append(
            dict(
                scope=tag,
                period=str(period),
                n=len(part),
                **results.to_dict(),
                increment=results.value_quality - results.value,
                sector_increment=results.value_quality_sector - results.value_sector,
            )
        )
    stats = pd.DataFrame(statistics)
    stats.to_csv(output / f"{tag}-portfolios.csv", index=False)
    return dict(
        sessions=len(nav),
        nonempty_signals=int(np.sum(np.array(sizes) > 0)),
        signals_10_names=int(np.sum(np.array(sizes) >= 10)),
        full=stats.iloc[0].to_dict(),
    )


def main(args):
    cfg = json.loads(EXECUTION.read_bytes())
    plan = json.loads(CONFIG.read_bytes())
    start, end = plan["start"], plan["end"]
    panel = read_frame(args.folder / "panel.parquet")
    dates, frame, scores, audit = prepare(panel, start, end, cfg)
    raw = read_frame(args.folder / "quality_statements.parquet")
    periods, notices = eligible_scores(raw)
    signals = snapshots(periods, notices, dates, frame.index.levels[1])
    output = args.output
    output.mkdir(parents=True, exist_ok=True)
    periods.to_csv(output / "period-scores.csv.gz", index=False)
    # Only the common positive-earnings, nonfinancial, eligible population enters either arm.
    candidates = scores[
        ~scores.industry.str.contains("银行|非银金融")
        & frame.pe_ttm.reindex(scores.index).gt(0)
    ].copy()
    common = candidates.join(
        signals[["quality", "period", "available", "age_days", "fresh"]], how="left"
    )
    for horizon in (5, 20):
        common = common.join(label(frame, horizon), how="left")
    signal_days = dates[dates.get_loc(pd.Timestamp(start)) - 1 : -1]
    common = common[common.index.get_level_values("date").isin(signal_days)]
    cov = common.groupby("date").agg(
        candidates=("value", "size"),
        conservative=("fresh", "sum"),
        older=("quality", "count"),
        age_median=("age_days", "median"),
    )
    cov.to_csv(output / "coverage.csv")
    common[
        ["industry", "value", "quality", "period", "available", "age_days", "fresh"]
    ].to_csv(output / "signal-panel.csv.gz")
    seats = allocate(common.loc[signal_days[0]].industry, cfg["max_positions"])
    seats.rename("seats").to_csv(output / "industry-seats.csv")
    reports = {}
    for tag, mask in [
        ("latest", common.fresh.eq(True)),
        ("lagged", common.quality.notna()),
    ]:
        subset = common[mask].copy()
        subreport = portfolio(frame, dates, subset, cfg, start, output, tag, seats)
        for horizon in (5, 20):
            spreads = conditional(subset.reset_index(), f"ret{horizon}")
            spreads.to_csv(output / f"{tag}-spreads-{horizon}.csv")
            subreport[f"spread_{horizon}"] = {
                "days": len(spreads),
                "stats": spread_stats(spreads.high_minus_low) if len(spreads) else None,
            }
        reports[tag] = subreport
    meta = {
        "snapshot_type": "current_vendor_record_after_both_timestamps_only; original/superseded versions absent",
        "protocol_sha256": checksum(CONFIG),
        "panel_sha256": checksum(args.folder / "panel.parquet"),
        "statements_sha256": checksum(args.folder / "quality_statements.parquet"),
        "coverage": cov[["candidates", "conservative", "older"]]
        .sum()
        .astype(int)
        .to_dict(),
        "execution_mode": "strict",
        "scope_original_check": source_crosscheck(raw, output),
        "scopes": reports,
    }
    (output / "summary.json").write_text(json.dumps(meta, indent=2, default=str) + "\n")
    print(json.dumps(meta, indent=2, default=str))


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("folder", type=Path)
    p.add_argument("output", type=Path)
    main(p.parse_args())
