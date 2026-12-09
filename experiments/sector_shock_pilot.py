"""Daily industry shocks: pair low-volume and normal-volume resilient CSI 500 stocks."""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path
import subprocess

import duckdb
import numpy as np
import pandas as pd

from .two_year_sectors import SECTORS_SHA, SECTORS_URL

ROOT = Path(__file__).resolve().parents[1]
CONFIG = ROOT / "configs/market-data/sector-shock-pilot.json"
GITHUB = "https://api.github.com/repos/yangyangzhao0211/ashare-daily/git/trees/"
RAW = "https://raw.githubusercontent.com/yangyangzhao0211/ashare-daily/"


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def fetch(url, path):
    path.parent.mkdir(exist_ok=True, parents=True)
    if not path.exists():
        tmp = path.with_suffix(path.suffix + ".partial")
        subprocess.run(
            ["curl", "-fsSL", "--retry", "3", "--max-time", "35", url, "-o", str(tmp)],
            check=True,
        )
        tmp.replace(path)


def stage(config, base):
    commit = config["quote_commit"]
    tree_path = base / "sources/quote-tree.json"
    fetch(f"{GITHUB}{commit}?recursive=1", tree_path)
    tree = json.loads(tree_path.read_bytes())
    if tree["truncated"] or tree["sha"] != commit:
        raise ValueError("Incomplete or wrong quote revision")
    entries = [
        e
        for e in tree["tree"]
        if e["path"].startswith("data/v5/daily/")
        and e["path"].endswith(".parquet")
        and config["inputs_start"] <= Path(e["path"]).stem <= config["last_mark"]
    ]

    def get_quote(entry):
        path = base / "quotes" / Path(entry["path"]).name
        fetch(f"{RAW}{commit}/{entry['path']}", path)
        data = path.read_bytes()
        git_id = hashlib.sha1(f"blob {len(data)}\0".encode() + data).hexdigest()
        if git_id != entry["sha"]:
            raise ValueError(f"Quote blob mismatch {path}")
        return path

    with ThreadPoolExecutor(max_workers=12) as pool:
        paths = list(pool.map(get_quote, entries))
    sector_path = base / "sources/shenwan.zip"
    fetch(SECTORS_URL, sector_path)
    if digest(sector_path) != SECTORS_SHA:
        raise ValueError("Industry archive mismatch")
    return sorted(paths), sector_path


def market_panel(config, paths, historical, verified):
    """Read all bars for current and past constituents, including post-exit observations."""
    if (
        digest(verified)
        != "7bf39c09e2161847b56967d36710936c27cafdf983277b90b00e574398e27699"
    ):
        raise ValueError("Historical member-day hash mismatch")
    if (
        digest(historical)
        != "34038ebb8ca5f4f711a16ff55e9654cdc0ea3a680c0d1056e17143900d68c67c"
    ):
        raise ValueError("Historical interval hash mismatch")
    intervals = pd.read_csv(historical, sep="\t", names=["symbol", "start", "end"])
    intervals = intervals[
        (intervals.end >= config["inputs_start"]) & (intervals.start < "2024-08-01")
    ].copy()
    intervals["code"] = intervals.symbol.str[2:].replace({"300114": "302132"})
    with duckdb.connect() as db:
        members = db.execute("select * from read_parquet(?)", [str(verified)]).df()
        members["code"] = members.stock_code.replace({"300114": "302132"})
        codes = sorted(set(intervals.code) | set(members.code))
        security = pd.DataFrame({"symbol": sorted(set(codes) | {"300114"})})
        db.register("security", security)
        bars = db.execute(
            """
            select date, symbol, open, high, low, close, preclose, amount, volume,
                   turnover, is_st, trade_status from read_parquet(?) join security using(symbol)
            where adjustflag=3 and not (symbol='300114' and date>='2025-02-17'
              or symbol='302132' and date<'2025-02-17')
            order by date, symbol""",
            [[str(p) for p in paths]],
        ).df()
    bars["symbol"] = bars.symbol.replace({"300114": "302132"})
    if bars.duplicated(["symbol", "date"]).any():
        raise ValueError("Duplicate stock and date")
    days = pd.DatetimeIndex(sorted(bars.date.unique()))
    roster = pd.DataFrame(False, index=days, columns=codes)
    for r in intervals.itertuples():
        roster.loc[r.start : min(r.end, "2024-07-31"), r.code] = True
    row_index = days.get_indexer(members.date)
    in_window = row_index >= 0
    roster.values[
        row_index[in_window], roster.columns.get_indexer(members.code[in_window])
    ] = True
    if not roster.sum(axis=1).eq(500).all():
        raise ValueError(
            f"Stock pool is incomplete: {roster.sum(axis=1).value_counts()}"
        )
    fields = {
        name: bars.pivot(index="date", columns="symbol", values=name).reindex(
            index=days, columns=codes
        )
        for name in bars
        if name not in {"date", "symbol"}
    }
    return days, codes, roster, fields


def industries(path, days, codes):
    """Use the opening month baseline and replay frozen L1 membership changes."""
    from zipfile import ZipFile
    import tempfile

    with (
        ZipFile(path) as archive,
        tempfile.TemporaryDirectory() as td,
        duckdb.connect() as db,
    ):
        tables = []
        names = [
            f"{days[0]:%Y-%m}/industry_baseline",
            "industry_changes",
            "industry_catalog",
        ]
        for name in names:
            tmp = Path(td) / "table.parquet"
            tmp.write_bytes(archive.read(f"shenwan_industry/{name}.parquet"))
            tables.append(
                db.execute(
                    "select * from read_parquet(?) where level=1", [str(tmp)]
                ).df()
            )
    baseline, changes, catalog = tables
    for table in (baseline, changes):
        table["code"] = table.symbol.str[:6].replace({"300114": "302132"})
    initial = baseline[baseline.code.isin(codes)].set_index("code").industry_code
    updates = changes[
        changes.code.isin(codes) & changes.date.gt(baseline.date.max())
    ].copy()
    values = pd.DataFrame(index=days, columns=codes, dtype=float)
    # Use yesterday's classification for the entire day; a dated, untimed change takes effect next session.
    values.iloc[0] = initial.str.removeprefix("S").astype(int).reindex(codes)
    for (date, code), group in updates.groupby(["date", "code"], sort=True):
        idx = days.searchsorted(pd.Timestamp(date), side="right")
        adds = group.loc[group.action.eq("ADD"), "industry_code"]
        if len(adds) > 1:
            raise ValueError(f"Conflicting industry {date} {code}")
        if idx < len(days):
            values.at[days[idx], code] = (
                int(adds.iloc[0].removeprefix("S")) if len(adds) else -1
            )
    labels = catalog.drop_duplicates("industry_code", keep="last")
    return values.ffill().fillna(-1).astype(int), dict(
        zip(
            labels.industry_code.str.removeprefix("S").astype(int), labels.industry_name
        )
    )


def signal_frame(config, roster, sector, bars):
    px, ref = bars["close"], bars["preclose"]
    trade = bars["trade_status"].eq(1) & bars["amount"].gt(0) & ref.gt(0) & px.gt(0)
    ret = (px / ref - 1).where(trade)
    tradable = roster & trade & bars["is_st"].eq(0)
    band = pd.DataFrame(
        np.where(px.columns.str.startswith(("30", "68")), 0.20, 0.10)[None, :]
        * np.ones((len(px), 1)),
        index=px.index,
        columns=px.columns,
    )
    up = np.floor((ref * 100).round() * (1 + band) + 0.50001) / 100
    dn = np.floor((ref * 100).round() * (1 - band) + 0.50001) / 100
    supported = (bars["low"] >= dn - 0.00001) & (bars["high"] <= up + 0.00001)
    signal_ok = (
        tradable
        & supported
        & ~((bars["high"] == bars["low"]) & ((px >= up) | (px <= dn)))
    )
    rr = ret.where(tradable)
    market = rr.mean(axis=1)
    span = config["risk_lookback"]
    beta = ret.rolling(span).cov(market).div(market.rolling(span).var(), axis=0).shift()
    vol = ret.rolling(span).std().shift()
    adv = (
        bars["amount"].where(trade).rolling(config["amount_lookback"]).median().shift()
    )
    amount_ratio = bars["amount"] / adv
    # BaoStock turnover is in percent, hence this float-market-cap proxy uses volume/(turnover/100).
    shares = (
        100 * bars["volume"] / bars["turnover"].where(bars["turnover"] > 0)
    ).where(trade)
    size = shares.rolling(20, min_periods=18).median().shift() * px.shift()
    frames = []
    for sid in sorted(set(np.unique(sector.values)) - {-1}):
        inside = sector.eq(sid) & tradable
        day_total = rr.where(inside).sum(axis=1)
        n = inside.sum(axis=1)
        # Each column carries the historical series of this sector with that issuer removed
        # whenever it was actually in this sector's portfolio on the historical day.
        codes = inside.columns[inside.any(axis=0)]
        own = inside[codes]
        other_count = own.astype(int).rsub(n, axis=0)
        peer = (
            rr[codes]
            .where(own, 0)
            .rsub(day_total, axis=0)
            .div(other_count)
            .where(other_count >= config["sector_min_other_members"])
        )
        hist = peer.shift().rolling(config["prior_sector_sessions"])
        low = hist.quantile(config["shock_quantile"])
        calm_lo = hist.quantile(config["calm_quantiles"][0])
        calm_hi = hist.quantile(config["calm_quantiles"][1])
        shock = peer.le(low) & peer.lt(0)
        calm = peer.ge(calm_lo) & peer.le(calm_hi)
        relative = ret[codes] - peer
        lowvol = (
            vol[codes]
            .where(own)
            .rank(axis=1, pct=True)
            .le(config["max_sector_volatility_rank"])
        )
        ok = (
            signal_ok[codes]
            & own
            & lowvol
            & relative.gt(config["minimum_relative_return"])
            & (shock | calm)
            & size[codes].gt(0)
            & beta[codes].notna()
            & adv[codes].gt(0)
        )
        ratio = amount_ratio[codes]
        ok &= ratio.lt(config["thin_max_ratio_exclusive"]) | ratio.ge(
            config["normal_min_ratio_inclusive"]
        )
        ok.loc[: pd.Timestamp(config["signal_start"]) - pd.Timedelta(days=1)] = False
        ok.loc[pd.Timestamp(config["signal_end"]) + pd.Timedelta(days=1) :] = False
        i, j = np.where(ok)
        if not len(i):
            continue
        frames.append(
            pd.DataFrame(
                {
                    "date": px.index[i],
                    "code": codes[j],
                    "sector": sid,
                    "regime": np.where(shock.to_numpy()[i, j], "shock", "calm"),
                    "thin": ratio.to_numpy()[i, j] < config["thin_max_ratio_exclusive"],
                    "relative": relative.to_numpy()[i, j],
                    "beta": beta[codes].to_numpy()[i, j],
                    "logsize": np.log(size[codes].to_numpy()[i, j]),
                    "logadv": np.log(adv[codes].to_numpy()[i, j]),
                    "amount_ratio": ratio.to_numpy()[i, j],
                }
            )
        )
    return pd.concat(frames, ignore_index=True), ret, trade, supported, up, dn


def pair(config, signals):
    from scipy.optimize import linear_sum_assignment

    result = []
    dims = ["relative", "beta", "logsize", "logadv"]
    lim = config["matching_calipers"]
    cap = np.array(
        [
            lim["relative_return"],
            lim["beta"],
            *([np.log(lim["size_and_liquidity_ratio"])] * 2),
        ]
    )
    for (day, sid, regime), block in signals.groupby(
        ["date", "sector", "regime"], sort=True
    ):
        thin = block[block.thin].sort_values("code").reset_index(drop=True)
        normal = block[~block.thin].sort_values("code").reset_index(drop=True)
        if thin.empty or normal.empty:
            continue
        gaps = (
            abs(thin[dims].to_numpy()[:, None, :] - normal[dims].to_numpy()[None, :, :])
            / cap
        )
        dist = np.where(gaps.max(axis=2) <= 1, gaps.sum(axis=2), 1e8)
        ii, jj = linear_sum_assignment(dist)
        for i, j in zip(ii, jj):
            if dist[i, j] >= 1e8:
                continue
            row = dict(
                date=day,
                sector=int(sid),
                regime=regime,
                thin=thin.code[i],
                normal=normal.code[j],
            )
            for field in ["amount_ratio", *dims]:
                row["thin_" + field], row["normal_" + field] = (
                    thin[field][i],
                    normal[field][j],
                )
            result.append(row)
    return pd.DataFrame(result)


def possible_pairs(config, signals):
    """Keep the full feasible bipartite graph before looking up disclosures or labels."""
    keep = set()
    limits = config["matching_calipers"]
    for _, group in signals.groupby(["date", "sector", "regime"]):
        thin, normal = group[group.thin], group[~group.thin]
        if thin.empty or normal.empty:
            continue
        ok = np.ones((len(thin), len(normal)), dtype=bool)
        for key, limit in [
            ("relative", limits["relative_return"]),
            ("beta", limits["beta"]),
            ("logsize", np.log(limits["size_and_liquidity_ratio"])),
            ("logadv", np.log(limits["size_and_liquidity_ratio"])),
        ]:
            ok &= (
                abs(thin[key].to_numpy()[:, None] - normal[key].to_numpy()[None, :])
                <= limit
            )
        i, j = np.nonzero(ok)
        keep.update(thin.index[i])
        keep.update(normal.index[j])
    return signals.loc[sorted(keep)].copy()


def disclosures(signals, dates, directory):
    """Screen any issuer filing publicly displayed since the previous decision cutoff."""
    from urllib.parse import urlencode

    directory.mkdir(parents=True, exist_ok=True)

    def inspect(item):
        code, group = item
        first = group.date.min() - pd.Timedelta(days=18)
        last = group.date.max() + pd.Timedelta(days=10)
        start, end = first.date().isoformat(), last.date().isoformat()
        records = {}
        page = 1
        while True:
            params = dict(
                sr=-1,
                page_size=100,
                page_index=page,
                ann_type="A",
                stock_list=code,
                begin_time=start,
                end_time=end,
                client_source="web",
            )
            url = (
                "https://np-anotice-stock.eastmoney.com/api/security/ann?"
                + urlencode(params)
            )
            path = directory / f"{code}-{start}-{end}-{page}.json"
            fetch(url, path)
            response = json.loads(path.read_bytes())
            if not response.get("success") or response["data"] is None:
                raise ValueError(f"Unconfirmed announcement coverage {code}")
            body = response["data"]
            for row in body["list"]:
                if code not in {c.get("stock_code") for c in row["codes"]}:
                    raise ValueError(f"Wrong issuer {code}")
                # display_time is a public display timestamp; eiTime can reflect ingestion.
                stamp = row.get("display_time")
                if stamp:
                    time = pd.Timestamp(stamp[:19])
                else:
                    time = pd.Timestamp(row["notice_date"][:10]) + pd.Timedelta(days=1)
                records[row["art_code"]] = time
            if page * 100 >= body["total_hits"]:
                if len(records) != body["total_hits"]:
                    raise ValueError(f"Announcement pagination or duplicates {code}")
                break
            page += 1
        hits = []
        for d in group.date.unique():
            t = pd.Timestamp(d)
            prev = dates[dates.get_loc(t) - 1] + pd.Timedelta(hours=16)
            today = t + pd.Timedelta(hours=16)
            docs = sorted(k for k, v in records.items() if prev < v <= today)
            hits.append((t, code, "|".join(docs)))
        return hits

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(inspect, signals.groupby("code")))
    return pd.DataFrame(
        [r for group in results for r in group], columns=["date", "code", "filings"]
    )


def label_pairs(pairs, roster, sector, bars, ret, trade, supported, up, dn, cfg, costs):
    """Measure exchange-reference returns and a separate conservative two-order illustration."""
    price = {k: v.to_numpy() for k, v in bars.items()}
    good = trade.to_numpy()
    nonst = bars["is_st"].eq(0).to_numpy()
    price_ok = good & supported.to_numpy() & nonst
    lo, hi = dn.to_numpy(), up.to_numpy()
    dates, codes = roster.index, roster.columns
    op, cl, ref = price["open"], price["close"], price["preclose"]
    volume = price["volume"]
    # All cost comparisons use the identical fixed pair; mark-only paths include rejected orders.
    trad_buy = price_ok & (op < hi - 1e-6) & (op > lo + 1e-6)
    trad_sell = price_ok & (cl > lo + 1e-6) & (cl < hi - 1e-6)
    ret_np = ret.to_numpy()
    roster_np, sector_np = roster.to_numpy(), sector.to_numpy()
    ticket = cfg["round_trip_ticket_cny"]
    slip = float(costs["slippage_bps"]) / 1e4
    commission = float(costs["commission_bps"]) / 1e4
    transfer = float(costs["transfer_bps"]) / 1e4
    tax = float(costs["sell_tax_bps"]) / 1e4
    participation = float(costs["participation"])
    minimum = float(costs["min_commission"])
    paths = []
    for row in pairs.itertuples(index=False):
        t = dates.get_loc(row.date)
        a, b = codes.get_indexer([row.thin, row.normal])
        start, end = t + 1, t + 5
        ix = np.array([a, b])
        peers = np.flatnonzero(roster_np[t] & (sector_np[t] == row.sector) & good[t])
        peers = np.setdiff1d(peers, ix)
        with np.errstate(invalid="ignore", divide="ignore"):
            gap = op[start] / ref[start] - 1
            d1 = cl[start] / op[start]
            returns = np.vstack([d1, 1 + ret_np[start + 1 : end + 1]])
            cumulative = np.cumprod(returns, axis=0) - 1
        valid = (
            good[start : end + 1].all(axis=0)
            & np.isfinite(cumulative[-1])
            & np.isfinite(gap)
        )
        ref_peers = peers[valid[peers]]
        r = {"sector_peers": int(len(ref_peers))}
        legs_ok = valid[ix].all() and len(ref_peers) >= 2
        for leg, k in zip(["thin", "normal"], ix):
            r[leg + "_reference_change"] = bool(
                np.any(abs(cl[t:end, k] - ref[start : end + 1, k]) > 0.005)
            )
            r[leg + "_gap"] = (
                float(gap[k]) if good[start, k] and np.isfinite(gap[k]) else np.nan
            )
            r[leg + "_peer_gap"] = (
                r[leg + "_gap"] - np.mean(gap[ref_peers]) if len(ref_peers) else np.nan
            )
            for h in range(5):
                val = float(cumulative[h, k]) if legs_ok else np.nan
                r[f"{leg}_d{h + 1}"] = val
                r[f"{leg}_peer_d{h + 1}"] = (
                    val - np.mean(cumulative[h, ref_peers]) if legs_ok else np.nan
                )
            available = np.flatnonzero(trad_buy[start : end + 1, k])
            r[leg + "_first_unlocked_open"] = (
                int(available[0] + 1) if len(available) else None
            )
            reference_jump = np.any(
                abs(cl[start:end, k] - ref[start + 1 : end + 1, k]) > 0.005
            )
            lot = 200 if codes[k].startswith("688") else 100
            # Buy quantity is fixed at the signal close. Reserve 5% cash for the opening gap.
            qty = int(ticket * 0.95 / cl[t, k] // 100) * 100
            reason = "ok"
            if not trad_buy[start, k]:
                reason = "next_open_unavailable"
            elif not trad_sell[end, k]:
                reason = "fifth_close_unavailable"
            elif not valid[k]:
                reason = "incomplete_five_session_path"
            elif reference_jump:
                reason = "corporate_action_during_holding"
            elif (
                qty < lot or qty > min(volume[t, k], volume[end - 1, k]) * participation
            ):
                reason = "order_size_or_capacity"
            net = np.nan
            if reason == "ok":
                buy = qty * op[start, k] * (1 + slip)
                sell = qty * cl[end, k] * (1 - slip)
                spent = buy + max(minimum, buy * commission) + buy * transfer
                received = (
                    sell - max(minimum, sell * commission) - sell * (transfer + tax)
                )
                if spent > ticket:
                    reason = "insufficient_cash_after_opening_gap"
                elif (
                    op[start, k] * (1 + slip) > hi[start, k]
                    or cl[end, k] * (1 - slip) < lo[end, k]
                ):
                    reason = "slippage_outside_band"
                else:
                    net = (received - spent) / ticket
            r[leg + "_net"] = net
            r[leg + "_execution"] = reason
        paths.append(r)
    return pd.concat([pairs.reset_index(drop=True), pd.DataFrame(paths)], axis=1)


def stats(group):
    """Equal matched-pair averages, in percentage points; include only common finite labels."""
    out = {
        "pairs": len(group),
        "days": group.date.nunique(),
        "sectors": group.sector.nunique(),
    }
    for key in [
        "gap",
        *(f"d{h}" for h in range(1, 6)),
        "peer_gap",
        *(f"peer_d{h}" for h in range(1, 6)),
        "net",
    ]:
        thin, normal = group["thin_" + key], group["normal_" + key]
        ok = thin.notna() & normal.notna()
        if ok.any():
            diff = thin[ok] - normal[ok]
            out[key] = {
                "n": int(ok.sum()),
                "thin_pct": float(100 * thin[ok].mean()),
                "normal_pct": float(100 * normal[ok].mean()),
                "diff_pp": float(100 * diff.mean()),
                "thin_underperformed": int((diff < 0).sum()),
            }
        else:
            out[key] = {"n": 0}
    return out


def uncertainty(result, sessions):
    """Resample common contiguous calendar blocks for both regimes, preserving paired stock dates."""
    periods = np.arange(len(sessions)) // 20
    grid = pd.DataFrame(index=sessions)
    for name in ["shock", "calm"]:
        data = result[result.regime == name].copy()
        data["diff"] = 100 * (data.thin_d5 - data.normal_d5)
        daily = data.groupby("date")["diff"].agg(["sum", "count"])
        grid[name + "_sum"] = daily["sum"]
        grid[name + "_count"] = daily["count"]
    blocks = grid.fillna(0).groupby(periods).sum().to_numpy()
    draws = np.random.default_rng(90210).integers(len(blocks), size=(5000, len(blocks)))
    samples = blocks[draws].sum(axis=1)
    ok = (samples[:, 1] > 0) & (samples[:, 3] > 0)
    x, y = samples[ok, 0] / samples[ok, 1], samples[ok, 2] / samples[ok, 3]
    return {
        "block_sessions": 20,
        "blocks": len(blocks),
        "valid_draws": int(ok.sum()),
        "shock_pp": np.quantile(x, [0.025, 0.975]).tolist(),
        "calm_pp": np.quantile(y, [0.025, 0.975]).tolist(),
        "shock_minus_calm_pp": np.quantile(x - y, [0.025, 0.975]).tolist(),
    }


def run(cfg_path, base, historical, verified, out, refresh_notices=False):
    cfg = json.loads(cfg_path.read_bytes())
    paths, industry_source = stage(cfg, base)
    dates, codes, roster, bars = market_panel(cfg, paths, historical, verified)
    sector, labels = industries(industry_source, dates, codes)
    signals, ret, trade, supported, up, dn = signal_frame(cfg, roster, sector, bars)
    feasible = possible_pairs(cfg, signals)
    if refresh_notices:
        notices = disclosures(feasible, dates, base / "notices")
    else:
        screen = ROOT / "research/receipts/sector-shock/disclosure-screen.csv"
        notices = pd.read_csv(
            screen, dtype={"code": str}, keep_default_na=False, parse_dates=["date"]
        )
        if set(map(tuple, feasible[["date", "code"]].to_numpy())) != set(
            map(tuple, notices[["date", "code"]].to_numpy())
        ):
            raise ValueError(
                "Frozen disclosure screen does not cover the exact pre-outcome candidate set"
            )
    screened = feasible.merge(notices, on=["date", "code"], validate="many_to_one")
    pairs = pair(cfg, screened[screened.filings.eq("")])
    costs = json.loads((ROOT / cfg["execution_cost_config"]).read_bytes())["costs"]
    result = label_pairs(
        pairs, roster, sector, bars, ret, trade, supported, up, dn, cfg, costs
    )
    result["industry"] = result.sector.map(labels)
    out.mkdir(parents=True, exist_ok=True)
    pairpath = out / "pairs.csv"
    result.to_csv(pairpath, index=False, float_format="%.10f")
    notices.to_csv(out / "disclosure-screen.csv", index=False)
    samples = {}
    for name, group in result.groupby("regime"):
        full = stats(group)
        full["by_calendar_year"] = {
            str(y): stats(v) for y, v in group.groupby(group.date.dt.year)
        }
        full["by_period"] = {
            lab: stats(v)
            for lab, v in group.groupby(
                np.where(group.date < cfg["split_date"], "first", "second")
            )
        }
        full["execution"] = {
            s: {k: int(n) for k, n in group[s + "_execution"].value_counts().items()}
            for s in ["thin", "normal"]
        }
        full["entry_open_delays"] = {
            s: {
                str(k): int(n)
                for k, n in group[s + "_first_unlocked_open"]
                .value_counts(dropna=False)
                .items()
            }
            for s in ["thin", "normal"]
        }
        gaps = group.assign(spread=group.thin_d5 - group.normal_d5).dropna(
            subset=["spread"]
        )
        bydate = gaps.groupby("date").spread.agg(["sum", "count", "mean"])
        if len(bydate) > 1:
            loo = (bydate["sum"].sum() - bydate["sum"]) / (
                bydate["count"].sum() - bydate["count"]
            )
            full["d5_equal_date_pp"] = float(100 * bydate["mean"].mean())
            full["leave_one_date_out_range_pp"] = [
                float(loo.min() * 100),
                float(loo.max() * 100),
            ]
        full["first_pair"], full["last_pair"] = (
            group.date.min().date().isoformat(),
            group.date.max().date().isoformat(),
        )
        samples[name] = full
    block = uncertainty(
        result, dates[(dates >= cfg["signal_start"]) & (dates <= cfg["signal_end"])]
    )
    summary = {
        "block_interval": block,
        "script_sha256": digest(Path(__file__)),
        "config_sha256": digest(cfg_path),
        "membership_sha256": digest(verified),
        "early_membership_sha256": digest(historical),
        "quote_commit": cfg["quote_commit"],
        "quote_partitions": len(paths),
        "industry_sha256": digest(industry_source),
        "screen_sha256": digest(out / "disclosure-screen.csv"),
        "pairs_sha256": digest(pairpath),
        "scope": {
            "signal_sessions": int(
                roster.loc[cfg["signal_start"] : cfg["signal_end"]].shape[0]
            ),
            "first": cfg["signal_start"],
            "last": cfg["signal_end"],
            "match_columns": list(signals.columns),
            "classifiable_rows": int(len(signals)),
            "possible_candidate_stock_days": int(len(feasible)),
            "filing_stock_days_removed": int(screened.filings.ne("").sum()),
            "feasible_issuers_checked": int(feasible.code.nunique()),
        },
        "samples": samples,
    }
    (out / "receipt.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    )
    for name in samples:
        print(
            name,
            samples[name]["pairs"],
            samples[name]["gap"],
            samples[name]["d5"],
            samples[name]["net"],
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=CONFIG)
    parser.add_argument("--cache", type=Path, default=Path("datasets/sector-shock"))
    parser.add_argument(
        "--historical",
        type=Path,
        default=Path("datasets/research-pilot-common/csi500.tsv"),
    )
    parser.add_argument(
        "--verified",
        type=Path,
        default=Path("datasets/research-pilot-common/corrections/membership.parquet"),
    )
    parser.add_argument("--out", type=Path, default=Path("outputs/sector-shock-pilot"))
    parser.add_argument(
        "--refresh-notices",
        action="store_true",
        help="Rebuild the public issuer filing screen",
    )
    args = parser.parse_args()
    run(
        args.config,
        args.cache,
        args.historical,
        args.verified,
        args.out,
        args.refresh_notices,
    )
