"""Join independently sourced CSI 500 research inputs on explicit historical member-days."""
import argparse
import json
import tempfile
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd

from .market_version import checksum
from .execution_window import write_parquet

KEYS = ["date", "stock_code"]
START = "2024-08-01"
END = "2026-11-19"


def attach(frame, supplement):
    supplement = supplement.copy()
    supplement["date"] = pd.to_datetime(supplement.date)
    if not supplement.stock_code.str.fullmatch(r"[0-9]{6}").all():
        raise ValueError("Invalid exchange code")
    return frame.merge(supplement, on=KEYS, how="left", validate="one_to_one")


def build(snapshot, source):
    paths = {k: source / f"{k}.parquet" for k in ("quotes", "sectors", "actions", "benchmark", "membership", "deppon-pe")}
    with duckdb.connect(str(snapshot / "market.duckdb"), read_only=True) as db:
        db.execute("""CREATE TEMP TABLE sample_days AS
            SELECT date FROM trading_calendar WHERE date BETWEEN ? AND ?""", [START, END])
        db.register("membership", db.read_parquet(str(paths["membership"])).df())
        grid = db.sql("""WITH codes AS (SELECT DISTINCT stock_code FROM membership)
            SELECT s.date,c.stock_code,m.stock_code IS NOT NULL AS member,
                   v.pe_ttm, v.is_st AS parent_is_st,
                   d.close AS parent_close, d.amount AS parent_amount
            FROM sample_days s CROSS JOIN codes c
            LEFT JOIN membership m ON m.date=s.date AND m.stock_code=c.stock_code
            LEFT JOIN daily d ON d.date=s.date AND d.stock_code=c.stock_code
            LEFT JOIN valuation v ON v.date=s.date AND v.stock_code=c.stock_code
            ORDER BY c.stock_code,s.date""").df()
        supplement_pe = db.read_parquet(str(paths["deppon-pe"])).project("date,stock_code,pe_ttm AS supplement_pe").df()
        quotes = db.read_parquet(str(paths["quotes"])).df()
        sectors = db.read_parquet(str(paths["sectors"])).project("date,stock_code,industry,market_cap").df()
        actions = db.read_parquet(str(paths["actions"])).df()
    member_count = grid.groupby("date").member.sum()
    if not (member_count == 500).all():
        raise ValueError("Incomplete historical constituency")
    fact = attach(attach(attach(grid, quotes), sectors), supplement_pe)
    fact["pe_source"] = np.select([fact.pe_ttm.notna(), fact.supplement_pe.notna()],
                                  ["parent_valuation", "filing_and_market_cap"], default="missing")
    fact["pe_ttm"] = fact.pe_ttm.fillna(fact.supplement_pe)
    fact = fact.drop(columns=["supplement_pe"])
    fact["quote_observed"] = fact.close.gt(0)
    both = fact.quote_observed & fact.parent_close.notna()
    disagreement = both & fact.close.sub(fact.parent_close).abs().gt(0.011)
    changes = fact.loc[disagreement, KEYS + ["close", "parent_close", "member"]]
    changes.to_csv(source / "close_disagreements.csv", index=False)
    # Parent-only raw closes can mark holdings. Unknown trade status cannot support a fill.
    fact["close"] = fact.close.fillna(fact.parent_close)
    fact["tradable"] = fact.tradable.eq(True) & fact.band_supported.eq(True)
    fact["limit_exempt"] = False
    fact["is_st"] = fact.is_st.where(fact.is_st.notna(), fact.parent_is_st)
    subset = ["date", "stock_code", "cash_per_share", "pay_date", "bonus_ratio"]
    if "share_listing_date" in actions:
        subset.append("share_listing_date")
    act = actions[subset].rename(columns={"bonus_ratio": "share_ratio"}).copy()
    act["has_distribution"] = True
    fact = attach(fact, act)
    if "share_listing_date" not in fact:
        fact["share_listing_date"] = pd.NaT
    fact = fact.sort_values(["stock_code", "date"])
    last = fact.groupby("stock_code").close.shift()
    ref_changed = last.notna() & fact.preclose.notna() & last.sub(fact.preclose).abs().gt(0.005)
    cash = fact.cash_per_share.gt(0)
    shares = fact.share_ratio.gt(0)
    fact["action"] = np.select([cash & shares, cash, shares, ref_changed],
                               ["cash_stock", "cash", "stock", "reference_only"], default="none")
    eval_window = fact.date.between("2024-11-20", END)
    members = fact[eval_window & fact.member]
    receipt = {
        "parent_manifest_sha256": checksum(snapshot / "manifest.json"),
        "supplements_sha256": {k: checksum(p) for k,p in paths.items()},
        "universe_codes": int(grid.stock_code.nunique()), "evaluation_sessions": int(members.date.nunique()),
        "member_days": len(members), "missing_quote_member_days": int((~members.quote_observed).sum()),
        "missing_industry_member_days": int(members.industry.isna().sum()),
        "missing_cap_member_days": int((members.market_cap.isna() | members.market_cap.le(0)).sum()),
        "close_conflicts_member_days": int((disagreement & grid.member & grid.date.ge("2024-11-20")).sum()),
        "pe_sources": members.pe_source.value_counts().to_dict(),
        "actions": members.action.value_counts().to_dict(),
        "stable_identity": {"300114": "302132", "effective": "2025-02-17",
                            "source": "https://disc.static.szse.cn/disc/disk03/finalpage/2025-02-15/cedb693a-f5ee-4463-9682-ea33d406b569.PDF"},
        "pricing": "Use reference-return source raw prices for both executions and marks. Parent-only close is mark-only.",
        "member_policy": "Frozen parent with three official 50-pair adjustments applied on the effective trading day.",
    }
    with tempfile.TemporaryDirectory(dir=source) as tmp:
        result = Path(tmp) / "panel.parquet"
        write_parquet(fact, result)
        result.replace(source / "panel.parquet")
    receipt["panel_sha256"] = checksum(source / "panel.parquet")
    (source / "panel_manifest.json").write_text(json.dumps(receipt, indent=2, ensure_ascii=False)+"\n")
    print(json.dumps(receipt, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("snapshot", type=Path)
    parser.add_argument("sources", type=Path)
    args = parser.parse_args()
    build(args.snapshot, args.sources)
