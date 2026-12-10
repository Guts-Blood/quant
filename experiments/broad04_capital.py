"""Capital required by growth. Frozen annual CSI 500 cohorts and financial-statement versions."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import time
from urllib.parse import urlencode
from urllib.request import urlopen

import duckdb
import numpy as np
import pandas as pd
from scipy.optimize import linear_sum_assignment

from .tech_sue_data import build_industries
from .two_year_statements import URL


ROOT = Path(__file__).resolve().parents[1]
RAW = ROOT / "outputs/broad04"
PUB = ROOT / "research/broad-pilots"
BASE = ROOT / "datasets/research-pilot-common"
SHENWAN = ROOT / "datasets/sector-shock/sources/shenwan.zip"
YEARS = range(2019, 2026)
FIELDS = {
    "GBALANCE": ["ACCOUNTS_RECE", "NOTE_RECE", "FINANCE_RECE", "CONTRACT_ASSET", "INVENTORY", "FIXED_ASSET", "GOODWILL", "TOTAL_ASSETS"],
    "GINCOME": ["OPERATE_INCOME", "OPERATE_COST"],
    "GCASHFLOW": ["NETCASH_OPERATE"],
}


def members():
    intervals = pd.read_csv(BASE / "csi500.tsv", sep="\t", names=["code", "start", "end"])
    intervals["code"] = intervals.code.str[2:]
    days = pd.DatetimeIndex(pd.read_csv(BASE / "calendar.txt", header=None)[0])
    with duckdb.connect() as con:
        exact = con.execute("SELECT * FROM read_parquet(?)", [str(BASE / "corrections/membership.parquet")]).df()
    out = {}
    for year in YEARS:
        date = days[(days.year == year) & (days.month == 6)][-1].date().isoformat()
        codes = (exact.loc[exact.date.eq(date), "stock_code"] if date >= "2024-08-01" else
                 intervals.loc[intervals.start.le(date) & intervals.end.ge(date), "code"])
        if len(set(codes)) != 500:
            raise ValueError(f"{date} membership coverage {len(set(codes))}")
        out[year] = (date, sorted(set(codes)))
    return out


def fetch_group(task):
    family, group = task
    params = {
        "reportName": f"RPT_F10_FINANCE_{family}",
        "columns": ",".join(["SECURITY_CODE", "SECURITY_NAME_ABBR", "ORG_TYPE", "REPORT_DATE",
                             "REPORT_TYPE", "NOTICE_DATE", "UPDATE_DATE", "CURRENCY", *FIELDS[family]]),
        "pageSize": 500, "sortColumns": "SECURITY_CODE,REPORT_DATE", "sortTypes": "1,1",
        "source": "WEB", "client": "WEB",
    }
    types = '"年报"' if family == "GBALANCE" else '"年报","中报"'
    cfilter = ",".join(f'"{c}"' for c in group)
    params["filter"] = (f"(SECURITY_CODE in ({cfilter}))(REPORT_TYPE in ({types}))"
                        "(REPORT_DATE>='2015-12-31')(REPORT_DATE<='2026-06-30')")
    records, manifest, page = [], [], 1
    while True:
        url = URL + "?" + urlencode(dict(params, pageNumber=page))
        path = RAW / "raw" / (hashlib.sha256(url.encode()).hexdigest() + ".json")
        for attempt in range(4):
            try:
                body = path.read_bytes() if path.exists() else urlopen(url, timeout=30).read()
                reply = json.loads(body)
                if not reply.get("result"):
                    raise ValueError(str(reply)[:300])
                if not path.exists():
                    path.write_bytes(body)
                break
            except (ValueError, OSError):
                if attempt == 3:
                    raise
                time.sleep(1 + attempt)
        data = reply["result"]
        records.extend(data["data"])
        manifest.append({"file": path.name, "sha256": hashlib.sha256(body).hexdigest(), "url": url})
        if page >= data["pages"]:
            if len(records) != data["count"]:
                raise ValueError("Incomplete filing response")
            return records, manifest
        page += 1


def collect():
    (RAW / "raw").mkdir(parents=True, exist_ok=True)
    codes = sorted(set().union(*(group for _, group in members().values())))
    manifest = []
    with ThreadPoolExecutor(max_workers=8) as pool, duckdb.connect() as con:
        for family in FIELDS:
            tasks = [(family, codes[i:i + 22]) for i in range(0, len(codes), 22)]
            parts = list(pool.map(fetch_group, tasks))
            frame = pd.DataFrame([r for rows, _ in parts for r in rows])
            manifest.extend(r for _, chunks in parts for r in chunks)
            if frame.duplicated(["SECURITY_CODE", "REPORT_DATE"]).any():
                raise ValueError("Ambiguous reporting period")
            con.register("df", frame)
            con.sql("select * from df").write_parquet(str(RAW / (family + ".parquet")), compression="zstd")
            con.unregister("df")
            print(family, len(frame), frame.REPORT_TYPE.value_counts().to_dict(), flush=True)
    (RAW / "sources.json").write_text(json.dumps(manifest, indent=2))




def statement_tables():
    result = {}
    with duckdb.connect() as con:
        for family in FIELDS:
            f = con.execute("SELECT * FROM read_parquet(?)", [str(RAW / f"{family}.parquet")]).df()
            f = f[(f.CURRENCY == "CNY") & (f.ORG_TYPE == "通用")].copy()
            f["date"] = f.REPORT_DATE.str[:10]
            # Date-only metadata do not establish intraday availability; require strictly earlier days.
            d = f[["NOTICE_DATE", "UPDATE_DATE"]].apply(lambda x: pd.to_datetime(x, errors="coerce"))
            f["available"] = d.max(axis=1).where(d.notna().all(axis=1))
            result[family] = f.set_index(["date", "SECURITY_CODE"]).sort_index()
    return result


def annual(tables, year):
    date = f"{year}-12-31"
    b = tables["GBALANCE"].loc[date]
    inc = tables["GINCOME"].loc[date]
    cf = tables["GCASHFLOW"].loc[date]
    a = pd.DataFrame(index=inc.index).assign(rev=inc.OPERATE_INCOME, gp=inc.OPERATE_INCOME - inc.OPERATE_COST,
                                              cfo=cf.NETCASH_OPERATE, gp_date=inc.available, cf_date=cf.available,
                                              name=inc.SECURITY_NAME_ABBR)
    a["signal_date"] = pd.concat([inc.available, b.available], axis=1).max(axis=1, skipna=False)
    a["book"] = b[["INVENTORY", "ACCOUNTS_RECE", "FIXED_ASSET"]].sum(axis=1, min_count=3)
    a["extra"] = b[["NOTE_RECE", "FINANCE_RECE", "CONTRACT_ASSET"]].fillna(0).sum(axis=1)
    a["goodwill_share"] = b.GOODWILL.fillna(0) / b.TOTAL_ASSETS
    return a


def future_labels(tables, year):
    """Four quarters July of formation year through June of the following calendar year."""
    def pull(family, field, date):
        a = tables[family].loc[date]
        return a[field].where(a.available.le("2026-12-10"))

    def trailing(family, field):
        return (pull(family, field, f"{year}-12-31") - pull(family, field, f"{year}-06-30")
                + pull(family, field, f"{year+1}-06-30"))
    return pd.DataFrame({"gp": trailing("GINCOME", "OPERATE_INCOME") - trailing("GINCOME", "OPERATE_COST"),
                         "cfo": trailing("GCASHFLOW", "NETCASH_OPERATE")})


def cohort(tables, ind, year, date, codes, mode, audited):
    lag = 2 if mode == "seasoned" else 1
    y = year - lag
    recent = annual(tables, y).copy()
    old = annual(tables, y - 3)
    if mode == "original_subset":
        original = audited.query("year == @y and status == 'four_original_fields'").set_index("code")
        recent = recent.reindex(original.index).copy()
        recent["book"] = original[["INVENTORY", "ACCOUNTS_RECE", "FIXED_ASSET"]].sum(axis=1, min_count=3)
        recent["rev"] = original["OPERATE_INCOME"]
        recent["signal_date"] = pd.to_datetime(original.public_date)
    d = ind[ind.snapshot_date.le(date)]
    names = d.loc[d.snapshot_date.eq(d.snapshot_date.max()) & d.code.isin(codes), ["code", "l2_name", "l1_name"]].set_index("code")
    f = names.join(recent).join(old.add_prefix("old_"))
    f = f[~f.l1_name.isin(["银行", "非银金融"])]
    f["input_complete"] = f[["rev", "old_rev", "book", "old_book"]].notna().all(axis=1) & (f.rev.gt(0) & f.old_rev.gt(0))
    if mode != "revised_diagnostic":
        f["eligible"] = f.input_complete & f.signal_date.lt(date) & f.old_signal_date.lt(date)
    else:
        f["eligible"] = f.input_complete
    f["cost"] = f.book / f.rev - f.old_book / f.old_rev
    f["cost_wide"] = (f.book + f.extra) / f.rev - (f.old_book + f.old_extra) / f.old_rev
    f["old_intensity"] = f.old_book / f.old_rev
    f["cagr"] = (f.rev / f.old_rev) ** (1 / 3) - 1
    f["log_size"] = np.log(f.rev.where(f.rev.gt(0)))
    f["gp_margin"] = f.gp / f.rev
    f["goodwill_change"] = (f.goodwill_share - f.old_goodwill_share).abs()
    labels = future_labels(tables, year)
    # Always measure the change from the last completed FY before formation, even for the seasoned score.
    base = annual(tables, year - 1)
    f["future_gp"] = (labels.gp - base.gp) / base.rev
    f["future_cfo"] = (labels.cfo - base.cfo) / base.rev
    return f


def paired(f, year, mode, variant):
    score = "cost_wide" if variant == "wider_receivables" else "cost"
    v = f[f.eligible].copy()
    if variant == "exclude_large_goodwill_changes":
        v = v[v.goodwill_change.le(.05)]
    out = []
    for industry, g in v.groupby("l2_name"):
        if len(g) < 4:
            continue
        g = g.sort_values([score, "log_size"], kind="stable")
        k = len(g) // 2
        lo, hi = g.iloc[:k], g.iloc[-k:]
        def distance(col):
            return abs(lo[col].to_numpy()[:, None] - hi[col].to_numpy()[None, :])
        growth, size = distance("cagr"), distance("log_size")
        ok = (growth <= 0.05) & (size <= np.log(4)) & (lo[score].to_numpy()[:,None] < hi[score].to_numpy()[None,:])
        dis = growth / .05 + size / np.log(4)
        if variant == "initial_intensity_match":
            start_gap = distance("old_intensity")
            ok &= start_gap <= .25
            dis += start_gap / .25
        rows, cols = linear_sum_assignment(np.where(ok, dis, 1e6))
        for i, j in zip(rows, cols):
            if not ok[i, j]:
                continue
            a, b = lo.iloc[i], hi.iloc[j]
            out.append({"mode": mode, "variant": variant, "year": year, "industry": industry,
                        "low_code": a.name, "high_code": b.name, "low_name": a["name"], "high_name": b["name"],
                        "low_cost": a[score], "high_cost": b[score], "low_growth": a.cagr, "high_growth": b.cagr,
                        "low_gp_lift": a.future_gp, "high_gp_lift": b.future_gp,
                        "low_cfo_lift": a.future_cfo, "high_cfo_lift": b.future_cfo,
                        "gp_spread": a.future_gp - b.future_gp, "cfo_spread": a.future_cfo - b.future_cfo})
    return out


def analyze():
    PUB.mkdir(exist_ok=True, parents=True)
    tables = statement_tables()
    ind = build_industries(SHENWAN)
    audited = (pd.read_csv(RAW / "filings-audit.csv", dtype={"code": str}) if (RAW / "filings-audit.csv").exists()
               else pd.DataFrame(columns=["year", "status", "code"]))
    coverage, result = [], []
    for year, (date, codes) in members().items():
        modes = ["strict", "revised_diagnostic"] + (["seasoned"] if year >= 2020 else [])
        if len(audited) and year - 1 in set(audited.year):
            modes.append("original_subset")
        for mode in modes:
            f = cohort(tables, ind, year, date, codes, mode, audited)
            coverage.append({"year": year, "date": date, "mode": mode, "index_members": len(codes), "classified_nonfinancial": len(f),
                             "complete": int(f.input_complete.sum()), "eligible": int(f.eligible.sum()),
                             "with_both_future_labels": int((f.eligible & f.future_gp.notna() & f.future_cfo.notna()).sum())})
            variants = ["main", "initial_intensity_match", "exclude_large_goodwill_changes", "wider_receivables"]
            if mode == "original_subset":
                variants = ["main", "initial_intensity_match"]
            for variant in variants:
                result.extend(paired(f, year, mode, variant))
    pairs = pd.DataFrame(result)
    groups = pairs.groupby(["mode", "variant"])
    summary = groups.agg(pairs=("year", "size"), years=("year", "nunique"), sectors=("industry", "nunique"),
                         gp_n=("gp_spread", "count"), gp_med=("gp_spread","median"), gp_mean=("gp_spread","mean"),
                         cfo_n=("cfo_spread","count"), cfo_med=("cfo_spread","median"), cfo_mean=("cfo_spread","mean")).reset_index()
    for metric in ["gp", "cfo"]:
        summary[metric + "_winning"] = groups[metric + "_spread"].apply(lambda s: s.dropna().gt(0).sum()).values
    main_pairs = pairs[pairs.variant.eq("main")].copy()
    main_pairs.to_csv(PUB / "04-pairs.csv", index=False, float_format="%.8f")
    year_summary = main_pairs.groupby(["mode", "year"]).agg(
        pairs=("year", "size"), industries=("industry", "nunique"), gp_n=("gp_spread", "count"),
        gp_median=("gp_spread", "median"), cfo_n=("cfo_spread", "count"), cfo_median=("cfo_spread", "median"))
    year_summary.to_csv(PUB / "04-by-year.csv", float_format="%.8f")
    manifest = pd.DataFrame(json.loads((RAW / "sources.json").read_text())).sort_values("file")
    manifest.to_csv(PUB / "04-statement-sources.csv.gz", index=False,
                    compression={"method": "gzip", "mtime": 0})
    summary.to_csv(PUB / "04-summary.csv", index=False, float_format="%.8f")
    pd.DataFrame(coverage).to_csv(PUB / "04-coverage.csv", index=False)
    if len(audited):
        audited.to_csv(PUB / "04-original-filings.csv", index=False)
    inputs = [BASE / "csi500.tsv", BASE / "calendar.txt", BASE / "corrections/membership.parquet", SHENWAN]
    pages = list((RAW / "raw").glob("*.json"))
    pdfs = list((RAW / "filings").glob("*.pdf"))
    def capture_times(paths):
        if not paths:
            return None
        mtimes = [p.stat().st_mtime for p in paths]
        return [datetime.fromtimestamp(t, timezone.utc).isoformat() for t in (min(mtimes), max(mtimes))]
    receipt = {
        "sha256": {str(p.relative_to(ROOT)): hashlib.sha256(p.read_bytes()).hexdigest() for p in inputs},
        "statement_pages": len(pages), "original_pdfs": len(pdfs), "raw_cache_first_last_utc": capture_times(pages),
        "pdf_cache_first_last_utc": capture_times(pdfs), "filing_availability": "date-only, strictly before formation",
        "stated_endpoint": "2026-12-10", "formation_years": list(YEARS),
        "outcome": "July to next June TTM, change versus latest completed FY / that FY revenue",
        "input_coverage": "Current and three-years-prior annual CNY consolidated statements. Timestamp of original for current features only in original_subset; max(notice,update) for all other inputs except revised_diagnostic.",
    }
    (PUB / "04-receipt.json").write_text(json.dumps(receipt, ensure_ascii=False, indent=2) + "\n")
    print(summary.to_string(index=False))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("step", choices=["collect", "analyze"])
    step = parser.parse_args().step
    if step == "collect":
        collect()
    else:
        analyze()
