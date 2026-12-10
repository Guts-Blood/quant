"""Normalize three annual issuer earnings in CSI 500 and test incremental predictions against contemporaneous E/P."""

import argparse
import json
from pathlib import Path
import re

import duckdb
import numpy as np
import pandas as pd
from scipy.optimize import linear_sum_assignment

from .sector_shock_pilot import industries

ROOT = Path(__file__).resolve().parents[1]
PUBLIC = ROOT / "research/broad-pilots"
QUOTE = ROOT / "datasets/sector-shock"
MEMBERS = ROOT / "datasets/research-pilot-common/corrections/membership.parquet"
PERIODS = ("2024-08", "2025-02", "2025-08", "2026-02")
NUM = re.compile(
    r"(?<![\d.])[-+−－]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?[%％]?(?![\d.])"
)


def official_table(text, fiscal, references):
    """Require all three corroborating monetary amounts in the original profit table.

    A verification by amount tolerates wrapping of the Chinese label and reporting-unit
    rounding. Ambiguous or reformatted PDFs without all three amounts are left missing.
    The printed monetary values, rather than the reference values, enter the factor.
    """
    lines = text.replace("，", ",").splitlines()
    chinese = [re.sub(r"[^\u3400-\u9fff]", "", line) for line in lines]
    year = str(fiscal - 2)
    headers = [
        i
        for i, line in enumerate(lines)
        if year in line
        and all(
            str(y) in "".join(lines[max(0, i - 5) : i + 6])
            for y in (fiscal, fiscal - 1)
        )
    ]
    for j, line in enumerate(lines):
        if not any(0 <= j - h <= 58 for h in headers):
            continue
        context = "".join(chinese[max(0, j - 5) : j + 6])
        if "归属" not in context or "净利润" not in context:
            continue
        # Slightly offset the scan for layouts in which an amount is alone on the next line.
        tokens = [
            t
            for t in NUM.findall(" ".join(lines[j : j + 3]))
            if not t.endswith(("%", "％"))
        ]
        found = []
        for unit in (1, 1000, 10000, 1000000, 100000000):
            candidates = []
            for token in tokens:
                value = float(
                    token.replace(",", "").replace("−", "-").replace("－", "-")
                )
                digits = len(token.split(".")[-1]) if "." in token else 0
                candidates.append(
                    (value * unit, unit * 0.501 * 10 ** (-digits) + 0.002)
                )
            scan = iter(candidates)
            confirmed = []
            for target in references:
                for printed, tolerance in scan:
                    if (
                        tolerance <= abs(target) * 0.001
                        and abs(printed - target) <= tolerance
                    ):
                        confirmed.append(printed)
                        break
            if len(confirmed) == 3:
                found.append(confirmed)
        if len(found) == 1:
            return found[0], j + 1
    return None


def annuals(raw):
    rows = []
    for path in sorted(raw.glob("cpd-*-12-31-*.json")):
        for r in json.loads(path.read_bytes())["result"]["data"]:
            rows.append(
                [
                    r["SECURITY_CODE"],
                    int(r["REPORTDATE"][:4]),
                    r["SECURITY_NAME_ABBR"],
                    r["NOTICE_DATE"][:10],
                    r["UPDATE_DATE"][:10],
                    r["PARENT_NETPROFIT"],
                ]
            )
    return pd.DataFrame(
        rows, columns=["code", "year", "name", "notice", "update", "profit"]
    ).set_index(["code", "year"], verify_integrity=True)


def source_values(cache, profits):
    parsed = []
    docs = pd.read_csv(cache / "documents.csv", dtype={"code": str}).fillna("")
    for doc in docs.itertuples(index=False):
        if not doc.sha256 or (doc.code, doc.year) not in profits.index:
            continue
        keys = [(doc.code, y) for y in (doc.year, doc.year - 1, doc.year - 2)]
        ref = profits.profit.reindex(keys).to_numpy(dtype=float)
        if not np.isfinite(ref).all() or min(abs(ref)) < 10000:
            continue
        path = cache / "pdf" / (doc.doc + ".txt")
        table = official_table(path.read_text(errors="replace"), doc.year, ref)
        if table:
            values, line = table
            parsed.append(
                [doc.code, doc.year, doc.doc, doc.notice, doc.sha256, line, *values]
            )
    return pd.DataFrame(
        parsed,
        columns=[
            "code",
            "year",
            "doc",
            "doc_notice",
            "pdf_sha256",
            "text_line",
            "latest",
            "previous",
            "earlier",
        ],
    )


def pairs(frame):
    selected = []
    for _, group in frame.groupby("sector"):
        group = group.sort_values(["normalized", "code"], kind="stable")
        mid = len(group) // 2
        if not mid:
            continue
        low, high = group.iloc[:mid], group.iloc[-mid:]
        ep = np.abs(high.ep.values[:, None] - low.ep.values)
        size = np.abs(np.log(high.cap.values[:, None] / low.cap.values))
        spread = high.normalized.values[:, None] - low.normalized.values
        ok = (ep <= 0.01) & (size <= np.log(3)) & (spread >= 0.01)
        x, y = linear_sum_assignment(np.where(ok, ep / 0.01 + size / np.log(3), 1e7))
        for hi, lo in zip(x, y):
            if not ok[hi, lo]:
                continue
            h, l = high.iloc[hi], low.iloc[lo]
            row = {"date": h.date, "industry": h.industry}
            for label, leg in [("high", h), ("low", l)]:
                for key in [
                    "code",
                    "name",
                    "doc",
                    "ep",
                    "normalized",
                    "cap",
                    "future_change",
                    "forward_126",
                    "forward_252",
                    "future_ep",
                    "fy_latest_ep",
                ]:
                    row[f"{label}_{key}"] = leg[key]
            selected.append(row)
    return selected


def price_labels(stock, days, entry_idx, horizon):
    end = entry_idx + horizon - 1
    if end >= len(days):
        return np.nan
    bars = stock.reindex(days[entry_idx : end + 1])
    first, last = bars.iloc[0], bars.iloc[-1]
    if not (
        first.trade_status == 1
        and first.open > 0
        and last.trade_status == 1
        and last.close > 0
    ):
        return np.nan
    observed = bars.trade_status.eq(1)
    if (bars.loc[observed, ["preclose", "close"]] <= 0).any().any():
        return np.nan
    steps = (bars.close / bars.preclose).where(observed, 1).copy()
    steps.iloc[0] = first.close / first.open
    return steps.prod() - 1


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--cache", type=Path, required=True)
    ap.add_argument("--annual-cache", type=Path, required=True)
    args = ap.parse_args()
    PUBLIC.mkdir(parents=True, exist_ok=True)
    profits = annuals(args.annual_cache)
    evidence = source_values(args.cache, profits)
    evidence.to_csv(PUBLIC / "01-annual-sources.csv", index=False)
    with duckdb.connect() as db:
        members = db.execute("SELECT * FROM read_parquet(?)", [str(MEMBERS)]).df()
        members["code"] = members.stock_code.replace({"300114": "302132"})
        codes = sorted(set(members.code))
        scope = pd.DataFrame({"symbol": codes})
        db.register("scope", scope)
        bars = db.execute(
            """SELECT date,symbol AS code,open,close,preclose,trade_status,is_st,amount
              FROM read_parquet(?) JOIN scope USING(symbol) WHERE adjustflag='3' ORDER BY date""",
            [str(QUOTE / "quotes/*.parquet")],
        ).df()
        vals = db.execute(
            "SELECT stock_code AS code,date,pe_ttm FROM read_parquet(?)",
            [str(QUOTE / "sources/valuation.parquet")],
        ).df()
        shares = db.execute(
            "SELECT * FROM read_parquet(?)", [str(args.cache / "share-events.parquet")]
        ).df()
    bars.date = pd.to_datetime(bars.date)
    days = pd.DatetimeIndex(sorted(bars.date.unique()))
    by_code = {c: b.set_index("date") for c, b in bars.groupby("code")}
    sector, names = industries(QUOTE / "sources/shenwan.zip", days, codes)
    dates = [
        members.loc[members.date.dt.strftime("%Y-%m").eq(mo), "date"].max()
        for mo in PERIODS
    ]
    coverage = []
    matches = []
    panels = []
    for day in dates:
        fy = day.year - (1 if day.month == 8 else 2)
        m = members[members.date.eq(day)][["date", "code"]]
        g = m.merge(bars[bars.date.eq(day)], on=["date", "code"]).merge(
            vals[vals.date.eq(day)], on=["date", "code"]
        )
        g = g[
            g.is_st.eq(0)
            & g.trade_status.eq(1)
            & g.amount.gt(0)
            & g.close.gt(0)
            & g.pe_ttm.gt(0)
        ].copy()
        g["sector"] = g.code.map(sector.loc[day])
        g = g[g.sector.gt(0)]
        g["industry"] = g.sector.map(names)
        sh = (
            shares[shares.share_available_date.le(day)]
            .sort_values("share_available_date")
            .drop_duplicates("stock_code", keep="last")
        )
        g = g.merge(
            sh[["stock_code", "total_shares"]], left_on="code", right_on="stock_code"
        )
        g = g[g.total_shares.gt(0)].copy()
        g["cap"] = g.close * g.total_shares
        g["ep"] = 1 / g.pe_ttm
        eligible = len(g)
        strict = profits.reset_index().query("year>=@fy-2 and year<=@fy")
        strict = strict[
            strict.code.isin(g.code)
            & strict["update"].lt(str(day.date()))
            & strict.notice.lt(str(day.date()))
        ]
        strict_count = int(strict.groupby("code").profit.count().eq(3).sum())
        ann = evidence[
            evidence.year.eq(fy) & evidence.doc_notice.lt(str(day.date()))
        ].copy()
        g = g.merge(ann, on="code")
        g["normalized"] = g[["latest", "previous", "earlier"]].median(axis=1) / g.cap
        g["fy_latest_ep"] = g.latest / g.cap
        one = profits.xs(fy + 1, level="year")
        g["future_profit"] = g.code.map(one.profit)
        g["future_change"] = (g.future_profit - g.latest) / g.cap
        g["future_ep"] = g.future_profit / g.cap
        g["name"] = g.code.map(profits.xs(fy, level="year").name)
        for horizon in (126, 252):
            g[f"forward_{horizon}"] = [
                price_labels(by_code[c], days, days.get_loc(day) + 1, horizon)
                for c in g.code
            ]
        g["date"] = str(day.date())
        panels.append(g)
        matches.extend(pairs(g))
        future = g.dropna(subset=["future_ep"])
        coverage.append(
            dict(
                date=str(day.date()),
                fiscal=fy,
                members=len(m),
                eligible=eligible,
                frozen_vendor=strict_count,
                source_confirmed=len(g),
                industries=g.sector.nunique(),
                labeled=len(future),
                mae_ttm=(future.future_ep - future.ep).abs().mean(),
                mae_latest_fy=(future.future_ep - future.fy_latest_ep).abs().mean(),
                mae_median=(future.future_ep - future.normalized).abs().mean(),
                mae_half=(future.future_ep - (future.normalized + future.ep) / 2)
                .abs()
                .mean(),
            )
        )
    panel = pd.concat(panels)
    pairs_table = pd.DataFrame(matches)
    for q in (
        "future_change",
        "future_ep",
        "forward_126",
        "forward_252",
        "normalized",
        "ep",
    ):
        pairs_table["spread_" + q] = pairs_table["high_" + q] - pairs_table["low_" + q]
    coverage = pd.DataFrame(coverage)
    pairs_table.to_csv(PUBLIC / "01-pairs.csv", index=False, float_format="%.9g")
    coverage.to_csv(PUBLIC / "01-coverage.csv", index=False, float_format="%.9g")
    outfile = args.cache / "formation-panel.csv"
    panel.to_csv(outfile, index=False)
    print(coverage.to_string(index=False))
    print(
        pairs_table.groupby("date")[[c for c in pairs_table if c.startswith("spread_")]]
        .agg(["count", "mean"])
        .round(5)
        .to_string()
    )
    print(
        "confirmed annual documents",
        len(evidence),
        "score rows",
        len(panel),
        "distinct issuers",
        panel.code.nunique(),
    )


if __name__ == "__main__":
    main()
