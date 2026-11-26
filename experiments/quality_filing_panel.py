"""Compare point-in-time filing scores and the frozen price baseline in the December 2023 pilot."""
import argparse
from decimal import Decimal
import json
from importlib.metadata import version
from pathlib import Path

import pandas as pd

from factorlab.backtest.daily import simulate
from factorlab.labels import forward_returns
from .market_research import CONFIG, execution_bars, shortlist
from .market_reconciliation import reconcile
from . import market_research, market_reconciliation
from .market_version import checksum, open_snapshot

FILINGS = CONFIG.with_name("quality-2023q3-filings.json")
METRICS = ("cash_flow", "profit", "assets")
WINDOW_END = pd.Timestamp("2024-01-05")
SIGNAL_START = pd.Timestamp("2023-12-08")


def filing_values():
    """Rebuild the cutoff-specific, comparable subset and retain crossed-basis diagnostics."""
    facts = []
    for report in json.loads(FILINGS.read_bytes())["filings"]:
        available = pd.Timestamp(report["published"]) + pd.Timedelta(days=1)
        for metric, current, previous, page in report["facts"]:
            facts.append({
                "symbol": report["symbol"], "name": report["name"], "kind": report["kind"],
                "published": report["published"], "available_local_date": available, "ingested": report["ingested"],
                "title": report["title"], "source": report["source"], "sha256": report["sha256"],
                "metric": metric, "pdf_page": page, "source_unit_to_cny":report["source_unit_to_cny"],
                "current_cny": Decimal(current) * report["source_unit_to_cny"],
                "comparative_cny": Decimal(previous) * report["source_unit_to_cny"],
            })
    facts = pd.DataFrame(facts)
    cutoff = SIGNAL_START + pd.Timedelta(hours=16)
    visible = facts[facts.available_local_date <= cutoff].sort_values("published", kind="stable")
    cur = visible.drop_duplicates(["symbol", "kind", "metric"], keep="last")
    results = []
    for symbol, group in cur.groupby("symbol"):
        g = group.set_index(["kind", "metric"])
        if len(g) != 9:
            raise ValueError(f"Incomplete set of filings for {symbol}")
        now = g.loc["2023Q3"].current_cny
        old = g.loc["2022Q3"].current_cny
        year = g.loc["2022FY"].current_cny
        comp = g.loc["2023Q3"].comparative_cny
        cfo = now.cash_flow + (year.cash_flow - old.cash_flow)
        profit = now.profit + (year.profit - old.profit)
        assets = (now.assets + old.assets) / 2
        differences = [k for k in METRICS if comp[k] != (year[k] if k == "assets" else old[k])]
        score = (cfo - profit) / assets
        results.append({
            "symbol":symbol, "name":group.name.iloc[0], "valid_from":group.available_local_date.max(),
            "cash_flow_ttm_as_reported":cfo, "net_profit_ttm_as_reported":profit,
            "starting_assets":old.assets, "ending_assets":now.assets, "average_assets":assets,
            "score_as_reported":score, "comparison_differences":"|".join(differences),
            "strict_score":None if differences else float(score),
        })
    return facts, pd.DataFrame(results)


def ranks_and_labels(db, scores, calendar, trade_days, cfg):
    # Request all eligible price-ranked names. The score and historical filters come from the frozen baseline.
    ranks = shortlist(db, calendar, trade_days, {**cfg, "max_positions":550,"retain_rank":0}, calendar[0])
    scores = scores.dropna(subset=["strict_score"])
    ranks = ranks.merge(scores[["symbol","strict_score"]], on="symbol", validate="many_to_one")
    group = ranks.groupby("signal_date")
    ranks["baseline"] = group.score.rank(pct=True)
    ranks["quality"] = group.strict_score.rank(pct=True)
    ranks["baseline_plus_quality"] = (2 * ranks.baseline + ranks.quality) / 3
    quotes = db.execute("""
        SELECT d.date, d.stock_code AS symbol, d.open, d.close, e.adj_return, e.tradable
        FROM daily AS d JOIN execution AS e USING(date,stock_code)
        WHERE stock_code IN (SELECT unnest(?)) ORDER BY symbol,date
    """, [scores.symbol.tolist()]).df()
    adj_close = (1 + quotes.adj_return).groupby(quotes.symbol).cumprod()
    quotes["adj_open"] = (adj_close * quotes.open / quotes.close).where(quotes.tradable)
    labels = forward_returns(quotes, calendar=calendar, price_column="adj_open", horizon=5, entry_lag=1)
    return ranks.merge(labels.rename(columns={"date":"signal_date"}), on=["signal_date","symbol"], validate="one_to_one")


def portfolio(db, df, calendar, cfg, name, dest):
    holdings, targets = [], []
    for day, scores in df.groupby("signal_date"):
        scores = scores.sort_values([name, "symbol"], ascending=[False,True])
        ordered = list(scores.symbol)
        retained = [code for code in holdings if code in ordered[:cfg["retain_rank"]]]
        holdings = (retained + [code for code in ordered if code not in retained])[:cfg["max_positions"]]
        selected = scores[scores.symbol.isin(holdings)].copy()
        targets.append(selected.assign(date=day, weight=selected.member_on_trade_date.astype(float)/cfg["max_positions"],
                                       signal_valid=True))
    targets = pd.concat(targets, ignore_index=True)
    bars = execution_bars(db, set(targets.symbol), df.signal_date.min(), WINDOW_END)
    result = simulate(bars, targets, calendar=calendar, start=df.trade_date.min(), end=WINDOW_END,
                      initial_cash=cfg["initial_cash"], costs=cfg["costs"], max_positions=cfg["max_positions"],
                      missing_signal="hold", signal_time=cfg["signal_time"])
    result["reconciliation"] = reconcile(result, bars, cfg["initial_cash"])
    dest.mkdir(exist_ok=True)
    targets[["date","trade_date","symbol","member_on_trade_date","weight",name]].to_csv(dest/"targets.csv",index=False)
    for key in ("daily","holdings","orders","reconciliation"):
        result[key].to_csv(dest/(key+".csv"), index=False)
    return {"portfolio":name, **result["summary"], "ending_nav":result["daily"].nav.iloc[-1],
            "mean_actual_exposure":(result["daily"].market_value/result["daily"].nav).mean(),
            "reconciled_days":len(result["reconciliation"])}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("snapshot", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    out = args.output
    out.mkdir(parents=True,exist_ok=True)
    facts, scores = filing_values()
    facts.to_csv(out/"filing_facts.csv",index=False,encoding="utf-8-sig")
    cfg = json.loads(CONFIG.read_bytes())
    with open_snapshot(args.snapshot) as (db, manifest, digest):
        if digest != checksum(CONFIG.with_name("2026-11-25-pilot-v1.json")):
            raise ValueError("Wrong market snapshot")
        calendar = pd.DatetimeIndex(db.execute("SELECT DISTINCT date FROM daily ORDER BY date").df().date)
        trades = calendar[(calendar > SIGNAL_START) & (calendar <= WINDOW_END)]
        members = db.execute("""SELECT m.date,m.stock_code AS symbol,v.industry FROM csi500_members AS m
            JOIN valuation AS v USING(date,stock_code) WHERE m.date BETWEEN ? AND ? ORDER BY symbol""",
            [SIGNAL_START, trades[-2]]).df()
        nonfinancial = members[members.industry.notna() & ~members.industry.isin(["银行","非银金融"])]
        selected = nonfinancial[nonfinancial.date.eq(SIGNAL_START)].sort_values("symbol").drop_duplicates("industry")
        if set(selected.symbol) | {"600820"} != set(scores.symbol):
            raise ValueError("Source batch disagrees with frozen selection")
        scores = scores.merge(nonfinancial[nonfinancial.date.eq(SIGNAL_START)][["symbol","industry"]],
                              on="symbol",validate="one_to_one")
        scores.to_csv(out/"company_scores.csv",index=False,encoding="utf-8-sig")
        coverage = nonfinancial.merge(scores[["symbol","strict_score","score_as_reported"]],
                                     how="left",on="symbol",validate="many_to_one")
        coverage.to_csv(out/"coverage_member_days.csv.gz",index=False,compression={"method":"gzip","mtime":0})
        eligible = ranks_and_labels(db,scores,calendar,trades,cfg)
        eligible.to_csv(out/"rank_and_labels.csv",index=False)
        ic = []
        for day,group in eligible.groupby("signal_date"):
            common = group.dropna(subset=["forward_return"])
            if len(common)<3:
                continue
            y = common.forward_return.rank()
            ic.append({"signal_date":day,"label_start":common.label_start.iloc[0],"label_end":common.label_end.iloc[0],
                       "sample_size":len(common), **{n:common[n].rank().corr(y) for n in ("baseline","quality","baseline_plus_quality")}})
        ic=pd.DataFrame(ic)
        ic["incremental_rank_ic"] = ic.baseline_plus_quality - ic.baseline
        ic.to_csv(out/"daily_ic.csv",index=False)
        results=[portfolio(db,eligible,calendar,cfg,n,out/n) for n in ("baseline","baseline_plus_quality")]
        pd.DataFrame(results).to_csv(out/"portfolio_comparison.csv",index=False)
    receipt = {
        "snapshot_sha256": digest, "filing_config_sha256": checksum(FILINGS), "baseline_config_sha256": checksum(CONFIG),
        "code_sha256": {p.name:checksum(p) for p in (Path(__file__), Path(market_research.__file__), Path(market_reconciliation.__file__))},
        "software": {name:version(name) for name in ("duckdb","pandas","numpy")},
        "source_pdf_count": int(facts.source.nunique()), "collected_at": "See per-filing ingested timestamps",
        "sample_frozen_on_historical_membership": str(SIGNAL_START.date()), "strict_scored_companies":int(scores.strict_score.count()),
        "membership_days":int(len(coverage)), "scored_membership_days":int(coverage.strict_score.count()),
        "experiment_basis": "retrospective/public as-of reconstructed from dated filings",
        "outputs_sha256": {str(p.relative_to(out)): checksum(p) for p in sorted(out.rglob("*.csv*"))},
    }
    (out/"run.json").write_text(json.dumps(receipt,indent=2)+"\n")
    print(scores[["name", "strict_score", "comparison_differences"]].to_string(index=False))
    print("Coverage",coverage.strict_score.count(),len(coverage),coverage.symbol.nunique())
    print("IC", ic.mean(numeric_only=True).to_dict())
    print(pd.DataFrame(results).to_string(index=False))


if __name__=="__main__":
    main()
