"""Audit risk differences and paired gross price diagnostics for the frozen six cohorts."""

import duckdb
import numpy as np
import pandas as pd

from .broad03_deep import DEST
from .broad03_deep_actions import SHARED, frozen
from .broad03_statements import signal_members


def main():
    paths = sorted((SHARED / "quotes").glob("*.parquet"))
    dates = pd.DatetimeIndex([p.stem for p in paths])
    members = signal_members()
    pairs = frozen()
    result = []
    for yr, group in pairs.groupby("year"):
        dt = group.decision.iloc[0]
        i = dates.get_loc(dt)
        files = paths[i - 60 : i + 62]
        names = list(members.loc[members.year.eq(yr), "code"])
        with duckdb.connect() as con:
            raw = con.execute(
                """select date,symbol,open,close,preclose,amount,is_st from read_parquet(?) where adjustflag=3
                               and trade_status=1 and symbol in (select unnest(?)) and close>0 and preclose>0 and open>0""",
                [list(map(str, files)), names],
            ).df()
        pre = raw[raw.date.between(dates[i - 59], dates[i]) & raw.is_st.eq(0)].copy()
        pre["r"] = pre.close / pre.preclose - 1
        pre["m"] = pre.groupby("date").r.transform("mean")
        post = raw[raw.date > dt].copy().set_index(["symbol", "date"]).sort_index()
        before = {}
        after = {}
        for code, g in pre.groupby("symbol"):
            if len(g) < 50:
                continue
            before[code] = [
                g.r.cov(g.m) / g.m.var(),
                g.r.std() * np.sqrt(252),
                g.amount.mean(),
            ]
        for code, g in post.groupby(level="symbol"):
            v = g.droplevel("symbol")
            out = []
            for n in (20, 60):
                ds = dates[i + 1 : i + n + 2]
                if len(v.index.intersection(ds)) != n + 1:
                    out.append(np.nan)
                    continue
                vv = v.loc[ds]
                out.append(
                    vv.close.iloc[0]
                    / vv.open.iloc[0]
                    * (vv.close / vv.preclose).iloc[1:-1].prod()
                    * vv.open.iloc[-1]
                    / vv.preclose.iloc[-1]
                    - 1
                )
            after[code] = out
        for s in group.itertuples():
            row = {"year": yr, "industry": s.industry}
            for a in ["persistent", "one_year"]:
                c = getattr(s, a)
                for k, v in zip(
                    ["beta", "ann_vol", "adv"], before.get(c, [np.nan] * 3)
                ):
                    row[a + "_" + k] = v
                for k, v in zip(["r20", "r60"], after.get(c, [np.nan] * 2)):
                    row[a + "_" + k] = v
            result.append(row)
    obj = pd.DataFrame(result)
    rows = []
    for segment, grp in [
        ("all", obj),
        ("early_extension", obj[obj.year.lt(2024)]),
        ("later_benchmark", obj[obj.year.ge(2024)]),
    ]:
        for k in ("beta", "ann_vol", "adv", "r20", "r60"):
            diff = grp["persistent_" + k] - grp["one_year_" + k]
            comp = grp[diff.notna()]
            # Additional pre-return restrictions on existing matches, never rematch based on realized returns.
            beta = (comp.persistent_beta - comp.one_year_beta).abs().le(0.30)
            vol = (comp.persistent_ann_vol / comp.one_year_ann_vol).between(0.80, 1.25)
            sub = comp[beta & vol]
            rows.append(
                {
                    "period": segment,
                    "metric": k,
                    "n": len(comp),
                    "persistent": comp["persistent_" + k].mean(),
                    "one_year": comp["one_year_" + k].mean(),
                    "gap": diff.mean(),
                    "tight_beta_vol_n": len(sub),
                    "tight_beta_vol_gap": (
                        sub["persistent_" + k] - sub["one_year_" + k]
                    ).mean(),
                }
            )
    pd.DataFrame(rows).to_csv(
        DEST / "03-deep-risk.csv", index=False, float_format="%.10g"
    )


if __name__ == "__main__":
    main()
