"""Two chronological self-financing tests of normalized versus TTM earnings in historical CSI 500 stocks."""

import argparse
from collections import defaultdict
import json
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd

from .broad01_earnings import (
    MEMBERS,
    PUBLIC,
    QUOTE,
    ROOT,
    annuals,
    pairs,
    price_labels,
    source_values,
)
from .broad01_deep_replay import simulate
from .broad01_deep_sources import INTERVALS, sample_code
from .broad01_pdf import transcribe
from .broad01_sources import PDF
from .sector_shock_pilot import industries
from .two_year_rankings import allocate

CFG = ROOT / "configs/market-data/broad01-deep.json"


def original_only(folder):
    found = []
    for row in (
        pd.read_csv(folder / "documents.csv", dtype={"code": str})
        .fillna("")
        .itertuples(index=False)
    ):
        text_path = folder / "pdf" / (row.doc + ".txt")
        if not row.sha256 or not text_path.exists():
            continue
        match = transcribe(text_path.read_text(errors="replace"), row.year)
        if match:
            amounts, line = match
            url = getattr(row, "source_url", "") or PDF.format(row.doc)
            found.append(
                (
                    row.code,
                    row.year,
                    row.doc,
                    row.notice,
                    row.sha256,
                    line,
                    url,
                    *amounts,
                )
            )
    return pd.DataFrame(
        found,
        columns=[
            "code",
            "year",
            "doc",
            "doc_notice",
            "pdf_sha256",
            "text_line",
            "url",
            "latest",
            "previous",
            "earlier",
        ],
    )


def make_targets(g, k):
    out = {"normalized_top": [], "ttm_top": [], "matched_high": [], "matched_low": []}
    if not len(g):
        return out, pd.DataFrame()
    seats = allocate(g.sector, k)
    for sector, group in g.groupby("sector"):
        for name, column in [("normalized_top", "normalized"), ("ttm_top", "ep")]:
            out[name].extend(
                group.sort_values([column, "code"], ascending=[False, True])
                .head(int(seats[sector]))
                .code
            )
    matched = pd.DataFrame(pairs(g))
    if len(matched):
        seats = allocate(matched.industry, min(k, len(matched)))
        for industry, group in matched.groupby("industry"):
            priority = group.assign(gap=group.high_normalized - group.low_normalized)
            chosen = priority.sort_values(
                ["gap", "high_code"], ascending=[False, True]
            ).head(int(seats[industry]))
            out["matched_high"].extend(chosen.high_code)
            out["matched_low"].extend(chosen.low_code)
    return out, matched


def load_inputs(cache, late_cache, annual_cache, db, config):
    inputs = []
    later_annual = annuals(annual_cache)
    inputs_forecast = pd.concat(
        [annuals(cache / "annual"), later_annual], verify_integrity=True
    )
    for offset, (era, folder) in enumerate(
        [("independent", cache), ("discovery", late_cache)]
    ):
        raw = original_only(folder)
        vendor = source_values(folder, inputs_forecast)
        raw["era"] = era
        raw.to_csv(folder / "independent-parsed.csv", index=False)
        comparison = raw.merge(
            vendor, on=["code", "year"], suffixes=("_raw", "_verify")
        )
        r = {}
        for field in ["latest", "previous", "earlier"]:
            relative = (
                comparison[field + "_raw"] - comparison[field + "_verify"]
            ).abs() / comparison[field + "_verify"].abs().clip(lower=1e6)
            r[field + "_diff_gt_one_percent"] = int(relative.gt(0.01).sum())
        docs = pd.read_csv(folder / "documents.csv", dtype={"code": str})
        cover = pd.DataFrame(
            [
                dict(
                    era=era,
                    year=y,
                    indexed=len(gr),
                    retrieved=int(gr.sha256.notna().sum()),
                    original_only=int(raw.year.eq(y).sum()),
                    vendor_corroborated=int(vendor.year.eq(y).sum()),
                    overlap=int(comparison.year.eq(y).sum()),
                )
                for y, gr in docs.groupby("year")
            ]
        )
        cap = db.execute(
            "SELECT * FROM read_parquet(?)", [str(folder / "share-events.parquet")]
        ).df()
        print("PDF check", era, len(raw), len(vendor), len(comparison), r, flush=True)
        inputs.append((raw, cover, cap))
    return inputs, inputs_forecast


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--cache", type=Path, required=True)
    ap.add_argument("--late-cache", type=Path, required=True)
    ap.add_argument("--annual-cache", type=Path, required=True)
    ap.add_argument("--out", type=Path, default=PUBLIC)
    args = ap.parse_args()
    out = args.out
    out.mkdir(exist_ok=True, parents=True)
    cfg = json.loads(CFG.read_text())
    files = sorted((ROOT / "datasets/broad-common/quotes").glob("*.parquet"))
    days = pd.DatetimeIndex([p.stem for p in files])
    day_file = dict(zip(days, files))
    db = duckdb.connect(config={"threads": 2})
    inputs, annual = load_inputs(
        args.cache, args.late_cache, args.annual_cache, db, cfg
    )
    orig = pd.concat([r[0] for r in inputs])
    orig.to_csv(out / "01-deep-annual-originals.csv", index=False)
    pd.concat([r[1] for r in inputs]).to_csv(
        out / "01-deep-source-coverage.csv", index=False
    )
    intervals = pd.read_csv(INTERVALS, sep="\t", names=["code", "start", "end"])
    intervals["code"] = intervals.code.str[2:].replace({"300114": "302132"})
    members = db.execute("SELECT * FROM read_parquet(?)", [str(MEMBERS)]).df()
    members["code"] = members.stock_code.replace({"300114": "302132"})
    codes = sorted(set(orig.code))
    sector, names = industries(QUOTE / "sources/shenwan.zip", days, codes)
    positions = []
    allpairs = []
    coverage = []
    weights = defaultdict(dict)
    for i, era in enumerate(["independent", "discovery"]):
        original, _, caps = inputs[i]
        for month in cfg[era + "_periods"]:
            day = days[days.strftime("%Y-%m") == month].max()
            date = str(day.date())
            if era == "independent":
                universe = set(
                    intervals.loc[
                        intervals.start.le(date) & intervals.end.ge(date), "code"
                    ]
                )
            else:
                universe = set(members.loc[members.date.eq(day), "code"])
            if len(universe) != 500:
                raise ValueError(f"Roster {date}: {len(universe)}")
            sub = {c for c in universe if sample_code(c)}
            fy = day.year - (1 if day.month == 8 else 2)
            g = original.loc[
                original.code.isin(sub)
                & original.year.eq(fy)
                & original.doc_notice.lt(date)
            ].copy()
            bars = db.execute(
                "SELECT symbol as code,close,amount,trade_status,is_st FROM read_parquet(?) WHERE adjustflag='3'",
                [str(day_file[day])],
            ).df()
            g = g.merge(bars, on="code")
            val = db.execute(
                "SELECT stock_code AS code,pe_ttm FROM read_parquet(?) WHERE date=?",
                [str(QUOTE / "sources/valuation.parquet"), day],
            ).df()
            g = g.merge(val, on="code")
            active = (
                caps[caps.share_available_date.le(day)]
                .sort_values("share_available_date")
                .drop_duplicates("stock_code", keep="last")
            )
            g = g.merge(
                active[["stock_code", "total_shares"]],
                left_on="code",
                right_on="stock_code",
            )
            g["sector"] = g.code.map(sector.loc[day])
            g = g[
                g.pe_ttm.gt(0)
                & g.sector.gt(0)
                & g.total_shares.gt(0)
                & g.close.gt(0)
                & g.amount.gt(0)
                & g.trade_status.eq(1)
                & g.is_st.eq(0)
            ].copy()
            g["industry"] = g.sector.map(names)
            g["date"] = date
            g["cap"] = g.total_shares * g.close
            g["ep"] = 1 / g.pe_ttm
            g["normalized"] = (
                g[["latest", "previous", "earlier"]].median(axis=1) / g.cap
            )
            outcome = annual.xs(fy + 1, level="year")
            g["name"] = g.code.map(annual.xs(fy, level="year").name)
            g["future_ep"] = g.code.map(outcome.profit) / g.cap
            g["fy_latest_ep"] = g.latest / g.cap
            g["future_change"] = g.future_ep - g.fy_latest_ep
            g["forward_126"] = np.nan
            g["forward_252"] = np.nan
            arms, matched = make_targets(g, cfg["positions"])
            trade = days[days.get_loc(day) + 1]
            for arm, tickers in arms.items():
                weights[era, arm][trade] = tickers
                positions += [
                    dict(
                        era=era,
                        signal=date,
                        trade=str(trade.date()),
                        arm=arm,
                        code=c,
                        industry=g.set_index("code").at[c, "industry"],
                    )
                    for c in tickers
                ]
            if len(matched):
                matched.insert(0, "era", era)
                allpairs.append(matched)
            coverage.append(
                dict(
                    era=era,
                    date=date,
                    fiscal=fy,
                    members=len(universe),
                    code_sample=len(sub),
                    eligible=len(g),
                    industries=g.sector.nunique(),
                    matched=len(matched),
                    scored_earnings=g.future_ep.notna().sum(),
                    normalized_mae=(g.future_ep - g.normalized).abs().mean(),
                    ttm_mae=(g.future_ep - g.ep).abs().mean(),
                )
            )
        for arm in cfg["arms"]:
            weights[era, arm][pd.Timestamp(cfg[era + "_last_exit"])] = []
    pd.DataFrame(coverage).to_csv(out / "01-deep-period-coverage.csv", index=False)
    selected = pd.DataFrame(positions)
    selected.to_csv(out / "01-deep-selections.csv", index=False)
    matched = pd.concat(allpairs, ignore_index=True)
    wanted = set(selected.code) | set(matched.high_code) | set(matched.low_code)
    wanted = pd.DataFrame(
        {"symbol": sorted(wanted | ({"300114"} if "302132" in wanted else set()))}
    )
    db.register("wanted", wanted)
    q = db.execute(
        """SELECT date,symbol AS code,open,high,low,close,preclose,trade_status,is_st,volume
        FROM read_parquet(?) JOIN wanted USING(symbol) WHERE adjustflag='3' AND date>='2021-08-01'
        AND NOT (symbol='300114' AND date>='2025-02-17' OR symbol='302132' AND date<'2025-02-17')
        ORDER BY date,code""",
        [[str(p) for p in files if p.stem >= "2021-08-01"]],
    ).df()
    q["code"] = q.code.replace({"300114": "302132"})
    by_code = {c: b.set_index("date") for c, b in q.groupby("code")}
    for leg in ["high", "low"]:
        matched[leg + "_forward_126"] = [
            price_labels(by_code[c], days, days.get_loc(pd.Timestamp(d)) + 1, 126)
            for d, c in zip(matched.date, matched[leg + "_code"])
        ]
    matched.to_csv(out / "01-deep-matched.csv", index=False, float_format="%.9g")
    tape = {
        d: {r.code: r for r in b.itertuples(index=False)} for d, b in q.groupby("date")
    }
    actions = db.execute(
        "SELECT * FROM read_parquet(?)",
        [str(ROOT / "datasets/broad-common/actions/actions.parquet")],
    ).df()
    historical_cash = pd.read_csv(
        args.cache / "early-cash.csv",
        dtype={"stock_code": str},
        parse_dates=["date", "pay_date"],
    )
    historical_cash["bonus_ratio"] = 0.0
    historical_cash["share_listing_date"] = pd.NaT
    verified = pd.read_csv(
        PUBLIC / "01-deep-verified-distributions.csv",
        dtype={"stock_code": str},
        parse_dates=["date", "notice_date", "pay_date", "share_listing_date"],
    )
    if not verified.notice_date.le(verified.date).all():
        raise ValueError("Corporate action was announced after ex-date")
    keys = ["date", "stock_code"]
    historical_cash = historical_cash.loc[
        ~historical_cash.set_index(keys).index.isin(verified.set_index(keys).index)
    ]
    actions = pd.concat([actions, historical_cash, verified], ignore_index=True)
    if actions.duplicated(["date", "stock_code"]).any():
        raise ValueError("Duplicate historical corporate action")
    amap = {(r.date, r.stock_code): r for r in actions.itertuples(index=False)}
    ledgers = defaultdict(list)
    for (era, arm), targets in weights.items():
        for multiple in (0, 1, 2):
            for typ, ledger in simulate(
                arm, targets, tape, amap, days, multiple, cfg, era
            ).items():
                ledgers[typ].append(ledger)
    tables = {k: pd.concat(v, ignore_index=True) for k, v in ledgers.items()}
    for k, v in tables.items():
        if k == "holdings":
            v.to_csv(args.cache / f"01-deep-{k}.csv", index=False, float_format="%.8g")
        else:
            v.to_csv(out / f"01-deep-{k}.csv", index=False, float_format="%.9g")
    sensitivity = []
    contribution_rows = []
    for era in ("independent", "discovery"):
        net = (
            tables["orders"]
            .query("era == @era and cost_multiplier == 1 and reason == 'filled'")
            .copy()
        )
        net["cash"] = np.where(net.side.eq("sell"), net.gross, -net.gross) - net.fees
        flows = [net[["arm", "code", "cash"]]]
        events = tables["actions"]
        paid = events.loc[
            events.era.eq(era)
            & events.cost_multiplier.eq(1)
            & events.method.isin(
                [
                    "dividend_receivable",
                    "reference_reset_proxy",
                    "fractional_share_proxy",
                ]
            ),
            ["arm", "code", "amount"],
        ].rename(columns={"amount": "cash"})
        flows.append(paid)
        pnl = pd.concat(flows).groupby(["code", "arm"]).cash.sum().unstack(fill_value=0)
        pnl["difference"] = pnl.normalized_top - pnl.ttm_top
        first_industry = (
            selected.loc[selected.era.eq(era)]
            .sort_values(["signal", "arm"])
            .drop_duplicates("code")
            .set_index("code")
            .industry
        )
        pnl["industry"] = pnl.index.map(first_industry)
        pnl["era"] = era
        contribution_rows.append(pnl.reset_index())
        final = (
            tables["nav"]
            .query("era == @era and cost_multiplier == 1")
            .groupby("arm")
            .last()
        )
        if not final.equity.eq(0).all():
            raise ValueError("Contribution audit requires both final liquidations")
        if (
            abs(
                pnl.difference.sum()
                - (final.at["normalized_top", "nav"] - final.at["ttm_top", "nav"])
            )
            > 0.2
        ):
            raise ValueError(
                "Attribution did not reconcile to total ending wealth difference"
            )
        for label, removed in [
            ("issuer", {pnl.difference.idxmax()}),
            (
                "industry",
                set(
                    pnl.index[
                        pnl.industry.eq(
                            pnl.groupby("industry").difference.sum().idxmax()
                        )
                    ]
                ),
            ),
        ]:
            exclusion = (
                next(iter(removed))
                if label == "issuer"
                else pnl.loc[next(iter(removed)), "industry"]
            )
            row = {
                "era": era,
                "exclusion": label,
                "excluded": exclusion,
                "original_contribution_pp": 100
                * pnl.loc[list(removed), "difference"].sum()
                / cfg["initial_cash"],
            }
            for arm in ["normalized_top", "ttm_top"]:
                prior = weights[era, arm]
                reduced = {
                    day: [c for c in codes if c not in removed]
                    for day, codes in prior.items()
                }
                new_nav = simulate(arm, reduced, tape, amap, days, 1, cfg, era)["nav"]
                row[arm] = new_nav.nav.iloc[-1] / cfg["initial_cash"] - 1
            row["net_spread"] = row["normalized_top"] - row["ttm_top"]
            sensitivity.append(row)
    pd.DataFrame(sensitivity).to_csv(
        out / "01-deep-exclusions.csv", index=False, float_format="%.9g"
    )
    pd.concat(contribution_rows).to_csv(
        out / "01-deep-attribution.csv", index=False, float_format="%.9g"
    )
    summ = []
    half = []
    for keys, g in tables["nav"].groupby(["era", "arm", "cost_multiplier"]):
        era, arm, mult = keys
        initial = cfg["initial_cash"]
        v = g.nav.to_numpy()
        nav = np.r_[initial, v]
        orders = tables["orders"]
        order = orders[
            orders.era.eq(era) & orders.arm.eq(arm) & orders.cost_multiplier.eq(mult)
        ]
        terminal = g.iloc[-1]
        summ.append(
            dict(
                era=era,
                arm=arm,
                cost_multiplier=mult,
                total_return=v[-1] / initial - 1,
                max_drawdown=np.min(nav / np.maximum.accumulate(nav) - 1),
                fills=order.reason.eq("filled").sum(),
                rejects=order.reason.ne("filled").sum(),
                half_turnover=g.half_turnover.sum(),
                fees=g.fees.sum(),
                slippage=g.slippage.sum(),
                final_cash=terminal.cash,
                final_equity=terminal.equity,
                final_receivables=terminal.receivables,
                stale_days=int(g.stale_value.gt(0).sum()),
            )
        )
        trade_dates = sorted(weights[era, arm])
        prev = initial
        for n, start in enumerate(trade_dates[:-1]):
            stop = trade_dates[n + 1]
            sub = g[
                g.date.ge(start)
                & (g.date.le(stop) if n == len(trade_dates) - 2 else g.date.lt(stop))
            ]
            endnav = sub.nav.iloc[-1]
            half.append(
                dict(
                    era=era,
                    arm=arm,
                    cost_multiplier=mult,
                    start=start,
                    end=sub.date.iloc[-1],
                    period_return=endnav / prev - 1,
                    half_turnover=sub.half_turnover.sum(),
                    fees=sub.fees.sum(),
                    slippage=sub.slippage.sum(),
                )
            )
            prev = endnav
    pd.DataFrame(summ).to_csv(
        out / "01-deep-summary.csv", index=False, float_format="%.9g"
    )
    pd.DataFrame(half).to_csv(
        out / "01-deep-periods.csv", index=False, float_format="%.9g"
    )
    print(pd.DataFrame(coverage).to_string(index=False))
    print(pd.DataFrame(summ).to_string(index=False))


if __name__ == "__main__":
    main()
