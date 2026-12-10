"""Industry-conditioned operating-margin improvement and prior-price response, gross diagnostics."""

import argparse
import hashlib
import json
from pathlib import Path

import numpy as np
import pandas as pd

from experiments.sector_shock_pilot import industries, market_panel

ROOT = Path(__file__).resolve().parents[1]
COMMON = ROOT / "datasets/research-pilot-common"
MARKET = ROOT / "datasets/sector-shock"


def market():
    paths = sorted((MARKET / "quotes").glob("*.parquet"))
    config = json.loads(
        (ROOT / "configs/market-data/sector-shock-pilot.json").read_text()
    )
    days, codes, roster, bars = market_panel(
        config, paths, COMMON / "csi500.tsv", COMMON / "corrections/membership.parquet"
    )
    sectors, names = industries(MARKET / "sources/shenwan.zip", days, codes)
    valid = bars["trade_status"].eq(1) & bars["amount"].gt(0) & bars["preclose"].gt(0)
    ret = (bars["close"] / bars["preclose"] - 1).where(valid)
    tradable = roster & valid & bars["is_st"].eq(0)
    relative = pd.DataFrame(np.nan, index=days, columns=codes)
    for sector_id, name in names.items():
        if name in {"银行", "非银金融"}:
            continue
        peer_mask = tradable & sectors.eq(sector_id)
        subtotal = ret.where(peer_mask).sum(axis=1)
        count = peer_mask.sum(axis=1)
        rest = (
            ret.mul(peer_mask).rsub(subtotal, axis=0).div(peer_mask.rsub(count, axis=0))
        )
        relative = relative.mask(
            sectors.eq(sector_id) & ((peer_mask.rsub(count, axis=0)) >= 5),
            np.log1p(ret) - np.log1p(rest),
        )
    move = relative.rolling(63, min_periods=63).sum()
    spread = {}
    for h in (20, 60):
        opening_day = (bars["close"] / bars["open"]).where(valid)
        # Labels are next open through h-th close. Require h traded positive-price observations.
        tail = np.log1p(ret).rolling(h - 1, min_periods=h - 1).sum().shift(-h)
        spread[h] = np.expm1(np.log(opening_day.shift(-1)) + tail)
    frames = []
    months = pd.Series(days, index=days).groupby(days.to_period("M")).last()
    annuals = [days[days >= f"{y}-05-01"][0] for y in (2024, 2025, 2026)]
    for d in sorted(
        set(annuals) | set(months[(months >= "2024-05-01") & (months < "2026-10-01")])
    ):
        values = pd.DataFrame(
            {
                "code": codes,
                "date": d,
                "industry": sectors.loc[d].map(names).values,
                "move": move.loc[d].values,
                "eligible": tradable.loc[d].values,
                "r20": spread[20].loc[d].values,
                "r60": spread[60].loc[d].values,
                "annual": d in annuals,
            }
        )
        values = values.loc[
            values.eligible & values.move.notna() & values.industry.notna()
        ]
        frames.append(values)
    return pd.concat(frames, ignore_index=True)


def statements(raw):
    rows = [
        row
        for path in sorted(raw.glob("income-*.json"))
        for row in json.loads(path.read_text())["data"]
    ]
    f = pd.DataFrame(rows).rename(
        columns={
            "SECURITY_CODE": "code",
            "SECURITY_NAME_ABBR": "name",
            "REPORT_DATE": "period",
            "NOTICE_DATE": "notice",
            "UPDATE_DATE": "updated",
            "OPERATE_PROFIT": "profit",
            "TOTAL_OPERATE_INCOME": "revenue",
        }
    )
    for k in ("period", "notice", "updated"):
        f[k] = pd.to_datetime(f[k]).dt.normalize()
    f["code"] = f.code.replace({"300114": "302132"})
    return f.sort_values(["period", "code", "updated"]).drop_duplicates(
        ["code", "period"], keep="last"
    )


def annual_selection(points, f):
    # Deterministic balanced audit chosen by industry coverage and identifier, never by labels.
    base = f[f.period.dt.month.eq(12)].copy()
    base["year"] = base.period.dt.year
    old = base[["code", "year", "revenue", "profit"]].copy()
    old["year"] += 1
    base = base.merge(old, on=["code", "year"], suffixes=("", "_prev"))
    signals = points[points.annual].copy()
    signals["year"] = signals.date.dt.year - 1
    signals = signals.merge(base, on=["code", "year"]).query("notice < date")
    selections = []
    for _, batch in signals.groupby("date"):
        largest = batch.industry.value_counts().sort_index().nlargest(5).index
        for industry in largest:
            group = batch[batch.industry.eq(industry)].copy()
            group["order"] = group.code.map(
                lambda c: hashlib.sha256(("broad02-v1/" + c).encode()).hexdigest()
            )
            selections.append(group.sort_values("order").head(14))
    return pd.concat(selections, ignore_index=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("raw", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    points = market()
    points.to_pickle(args.output / "prices.pkl")
    f = statements(args.raw)
    annual_selection(points, f).to_csv(
        args.output / "annual-selection.csv", index=False
    )


if __name__ == "__main__":
    main()
