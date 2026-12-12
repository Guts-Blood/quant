"""Restore implemented distributions of the six historical May CSI 500 cohorts."""

import argparse
import json
import re
import shutil
import subprocess
from calendar import monthrange
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from decimal import Decimal
from pathlib import Path
from urllib.parse import urlencode

import duckdb
import pandas as pd

from ..two_year_actions import day, fetch_month, fetch_security, per_share
from ..two_year_share_notices import acquire, issuer_dates

ROOT = Path(__file__).resolve().parents[2]
SHARED = ROOT / "datasets/broad-common"
PILOTS = ROOT / "research/broad-pilots"
OUT = ROOT / "research/cash-value"
CACHE = ROOT / "outputs/cash-value/actions"
ALIAS = {"300114": "302132"}
FIELDS = [
    "date",
    "stock_code",
    "cash_per_share",
    "bonus_ratio",
    "pay_date",
    "share_listing_date",
    "share_credit_date",
    "record_date",
    "notice_date",
    "plan",
    "terms_source",
    "payment_source",
    "shares_source",
    "issuer_sha256",
]
DATES = [
    "date",
    "pay_date",
    "share_listing_date",
    "share_credit_date",
    "record_date",
    "notice_date",
]


def scopes():
    calendar = pd.DatetimeIndex(
        [p.stem for p in sorted((SHARED / "quotes").glob("*.parquet"))]
    )
    early = pd.read_csv(
        ROOT / "datasets/research-pilot-common/csi500.tsv",
        sep="\t",
        names=["code", "start", "end"],
    )
    early["code"] = early.code.str[2:].replace(ALIAS)
    late = duckdb.read_parquet(
        str(ROOT / "datasets/research-pilot-common/corrections/membership.parquet")
    ).df()
    rows = []
    for year in range(2021, 2027):
        cutoff = calendar[(calendar.year == year) & (calendar.month == 5)].max()
        i = calendar.get_loc(cutoff)
        if year <= 2024:
            stamp = str(cutoff.date())
            names = early.loc[early.start.le(stamp) & early.end.ge(stamp), "code"]
        else:
            names = late.loc[late.date.eq(cutoff), "stock_code"].replace(ALIAS)
        if len(set(names)) != 500:
            raise ValueError(f"Unexpected May membership count in {year}")
        if year == 2026:
            last = "2026-09-08"
        else:
            next_may = calendar[
                (calendar.year == year + 1) & (calendar.month == 5)
            ].max()
            last = str(calendar[calendar.get_loc(next_may) + 1].date())
        rows.extend(
            (str(cutoff.date()), c, str(calendar[i + 1].date()), last)
            for c in sorted(set(names))
        )
    return pd.DataFrame(rows, columns=["decision", "stock_code", "first", "last"])


def seed(raw):
    raw.mkdir(parents=True, exist_ok=True)
    (raw / "notices").mkdir(exist_ok=True)
    roots = [SHARED / "actions/actions_raw", ROOT / "outputs/broad03/deep/actions_raw"]
    for directory in roots:
        if not directory.is_dir():
            continue
        for f in directory.rglob("*"):
            if f.suffix not in (".json", ".pdf", ".html"):
                continue
            dest = raw / f.relative_to(directory)
            if not dest.exists():
                shutil.copyfile(f, dest)


def cross_and_f10(scopes, raw, workers):
    bounds = {
        m
        for a, b in scopes[["first", "last"]].drop_duplicates().itertuples(index=False)
        for m in pd.period_range(a, b, freq="M")
    }
    with ThreadPoolExecutor(workers) as pool:
        monthly = list(
            pool.map(
                lambda m: fetch_month(
                    raw,
                    (
                        date(m.year, m.month, 1),
                        date(m.year, m.month, monthrange(m.year, m.month)[1]),
                    ),
                ),
                sorted(bounds),
            )
        )
        f10 = list(
            pool.map(
                lambda c: fetch_security(raw, c),
                sorted(set(scopes.stock_code) | set(ALIAS)),
            )
        )
    receipts = [rec for _, recs in monthly for rec in recs] + [rec for _, rec in f10]
    keys = {
        c: list(zip(g["first"], g["last"])) for c, g in scopes.groupby("stock_code")
    }

    def included(c, ex):
        if not ex:
            return False
        return any(a <= ex <= b for a, b in keys.get(ALIAS.get(c, c), []))

    plans, peers = {}, {}
    for items, monthly_receipts in monthly:
        for ix, r in enumerate(items):
            c, ex = r["SECURITY_CODE"], day(r["EX_DIVIDEND_DATE"])
            if r["ASSIGN_PROGRESS"] == "实施分配" and included(c, ex):
                r["source_url"] = monthly_receipts[ix // 500]["url"]
                plans.setdefault((c, ex), []).append(r)
    for items, rec in f10:
        for r in items:
            c, ex = r["SECURITY_CODE"], day(r["EX_DIVIDEND_DATE"])
            if r["ASSIGN_PROGRESS"] == "实施方案" and included(c, ex):
                r["source_url"] = rec["url"]
                peers.setdefault((c, ex), []).append(r)
    result = []
    for key in sorted(set(plans) | set(peers)):
        c, ex = key
        entries = list(plans.get(key, []))
        matches = peers.get(key, [])
        if len(entries) < len(matches):
            existing = [
                tuple(
                    Decimal(str(x[k] or 0))
                    for k in ("BONUS_RATIO", "IT_RATIO", "PRETAX_BONUS_RMB")
                )
                for x in entries
            ]
            for r in matches:
                m = re.fullmatch(
                    r"10(?:送([\d.]+))?(?:转([\d.]+))?(?:派([\d.]+)元)?",
                    r["IMPL_PLAN_PROFILE"],
                )
                if not m or not any(m.groups()):
                    raise ValueError(
                        f"Unparsed supplemental distribution {key} {r['IMPL_PLAN_PROFILE']}"
                    )
                terms = tuple(Decimal(x or 0) for x in m.groups())
                if terms in existing:
                    existing.remove(terms)
                else:
                    bonus, transfer, cash = terms
                    entries.append(
                        dict(
                            r,
                            PRETAX_BONUS_RMB=str(cash),
                            BONUS_RATIO=str(bonus),
                            IT_RATIO=str(transfer),
                            REPORT_DATE=None,
                        )
                    )
        record_dates = {day(r["EQUITY_RECORD_DATE"]) for r in entries}
        if len(record_dates) != 1 or len(
            {r.get("REPORT_DATE") for r in entries}
        ) != len(entries):
            raise ValueError(f"Ambiguous same-date plans {key}")
        record = record_dates.pop()
        payable = [
            r
            for r in matches
            if day(r["EQUITY_RECORD_DATE"]) == record and r.get("PAY_CASH_DATE")
        ]
        dates = {day(r["PAY_CASH_DATE"]) for r in payable}
        pay = dates.pop() if len(dates) == 1 else None
        result.append(
            {
                "stock_code": ALIAS.get(c, c),
                "date": ex,
                "record_date": record,
                "cash_per_share": float(
                    sum(per_share(r["PRETAX_BONUS_RMB"]) for r in entries)
                ),
                "bonus_ratio": float(
                    sum(
                        per_share(r["BONUS_RATIO"]) + per_share(r["IT_RATIO"])
                        for r in entries
                    )
                ),
                "notice_date": max(day(r["NOTICE_DATE"]) for r in entries),
                "pay_date": pay,
                "share_listing_date": None,
                "share_credit_date": None,
                "plan": " | ".join(r["IMPL_PLAN_PROFILE"] for r in entries),
                "terms_source": " | ".join(
                    dict.fromkeys(r["source_url"] for r in entries)
                ),
                "shares_source": None,
                "payment_source": payable[0]["source_url"] if pay else None,
                "issuer_sha256": None,
            }
        )
    return pd.DataFrame(result), receipts


def reuse_prior(frame):
    files = [
        (SHARED / "actions/actions.csv", "shared-v1"),
        (PILOTS / "03-deep-actions.csv", "03-deep-actions.csv"),
        (
            PILOTS / "01-deep-verified-distributions.csv",
            "01-deep-verified-distributions.csv",
        ),
    ]
    for f, name in files:
        prior = pd.read_csv(f, dtype={"stock_code": str}).fillna("")
        source = {(row.stock_code, row.date): row for row in prior.itertuples()}
        for i, row in frame.iterrows():
            other = source.get((row.stock_code, row.date))
            if other is None:
                continue
            if (
                abs(other.cash_per_share - row.cash_per_share) > 1e-6
                or abs(other.bonus_ratio - row.bonus_ratio) > 1e-6
            ):
                raise ValueError(
                    f"Prior implemented terms differ on {row.stock_code} {row.date}"
                )
            for col, evidence in [
                ("pay_date", "payment_source"),
                ("share_listing_date", "shares_source"),
                ("share_credit_date", "shares_source"),
            ]:
                val = getattr(other, col, "")
                if not val:
                    continue
                if row[col] and str(row[col]) != val:
                    raise ValueError(
                        f"Prior settlement date differs on {row.stock_code} {row.date}"
                    )
                frame.at[i, col] = val
                if name.endswith("verified-distributions.csv"):
                    frame.at[i, evidence] = other.url
                    frame.at[i, "issuer_sha256"] = other.sha256
                elif not frame.at[i, evidence]:
                    frame.at[i, evidence] = (
                        getattr(other, "listing_source", "")
                        if evidence == "shares_source"
                        else ""
                    )
                    if not frame.at[i, evidence]:
                        frame.at[i, evidence] = name
    return frame


def notice(row, raw, orgs):
    code, published = row.stock_code, row.notice_date
    folder = raw / "notices"
    args = {
        "pageNum": 1,
        "pageSize": 30,
        "column": "sse" if code.startswith("6") else "szse",
        "tabName": "fulltext",
        "plate": "",
        "stock": code + "," + orgs[code],
        "seDate": published + "~" + published,
        "searchkey": "",
        "isHLtitle": "true",
        "sortName": "",
        "sortType": "",
    }
    endpoint = "https://www.cninfo.com.cn/new/hisAnnouncement/query"
    idx, receipt = acquire(
        folder / f"listing-{code}-{published}.json",
        endpoint + "?" + urlencode(args),
        args,
    )
    docs = [
        a
        for a in json.loads(idx).get("announcements") or []
        if a["secCode"] == code
        and re.search(
            r"(?:权益分派|权益分配|利润分配|转增股本|分红派息|年度分红)(?:[（(]A股[）)])?(?:实施的?公告|实施方案|公告)",
            a["announcementTitle"],
        )
    ]
    if len(docs) != 1:
        raise ValueError(f"Ambiguous issuer PDF count {len(docs)}")
    url = "https://static.cninfo.com.cn/" + docs[0]["adjunctUrl"]
    path = folder / f"{code}-{published}.pdf"
    _, meta = acquire(path, url)
    txt = subprocess.check_output(["pdftotext", "-layout", path, "-"], text=True)
    compact = re.sub(r"\s+", "", re.sub(r"\n[ \t]*[-－]\s*\d+\s*[-－]\s*\f", "", txt))
    values = {}
    if row.bonus_ratio > 0:
        try:
            orig = row._replace(
                notice_date=pd.Timestamp(published),
                record_date=pd.Timestamp(row.record_date),
                date=pd.Timestamp(row.date),
            )
            listed, credited, _, _ = issuer_dates(txt, orig)
            if listed:
                values["share_listing_date"] = listed
            if credited:
                values["share_credit_date"] = credited
        except ValueError:
            pass
    dashes = r"(\d{4})[/.-](\d{1,2})[/.-](\d{1,2})"
    chinese = r"(\d{4})年(\d{1,2})月(\d{1,2})日"
    pay = re.search(
        r"(?:(?:现金红利|现金股利|红利|股息)(?:及转增股份)?(?:将)?于|红利发放日[：:])"
        + chinese
        + r"(?:[（(]星期.[）)])?",
        compact,
    )
    if pay:
        paid = date(*map(int, pay.groups())).isoformat()
        if paid >= row.date:
            values["pay_date"] = paid
    listed = re.search(r"无限售条件流通股上市日期[：:]" + chinese, compact)
    if listed:
        values["share_listing_date"] = date(*map(int, listed.groups())).isoformat()
    credit = re.search(
        r"(?:本次所转股|本次所送（转）股|本行本次转增的A股股份)于"
        + chinese
        + r"直接记入股东证券账户",
        compact,
    )
    if credit:
        values["share_credit_date"] = date(*map(int, credit.groups())).isoformat()
    for page in txt.split("\f"):
        dense = re.sub(r"\s+", "", page)
        if (
            "股权登记日" not in dense
            or "现金红利" not in dense
            or "发放" not in dense
            and "放日" not in dense
        ):
            continue
        lines = page.splitlines()
        for i, line in enumerate(lines):
            dates = [date(*map(int, a)).isoformat() for a in re.findall(dashes, line)]
            if (
                len(dates) == 2
                and dates == [row.record_date, row.date]
                and re.search(r"[ＡA]股", line)
                and i + 1 < len(lines)
                and row.bonus_ratio == 0
            ):
                extra = re.fullmatch(r"\s*" + dashes + r"\s*", lines[i + 1])
                if extra and date(*map(int, extra.groups())).isoformat() == row.date:
                    dates.append(row.date)
            if len(dates) not in (3, 4) or dates[:2] != [row.record_date, row.date]:
                continue
            if len(dates) == 3 and row.bonus_ratio == 0:
                values["pay_date"] = dates[-1]
            if (
                len(dates) == 4
                and row.bonus_ratio > 0
                and ("上市日" in dense or "市日" in dense)
            ):
                values.update(pay_date=dates[-1], share_listing_date=dates[2])
    return values, url, meta["sha256"], [receipt, meta]


def fix_dates(frame, raw, workers):
    folder = raw / "notices"
    data, meta = acquire(
        folder / "orgs.json", "https://www.cninfo.com.cn/new/data/szse_stock.json"
    )
    orgs = {r["code"]: r["orgId"] for r in json.loads(data)["stockList"]}
    missing = frame[
        (frame.pay_date.isna() & frame.cash_per_share.gt(0))
        | (frame.share_listing_date.isna() & frame.bonus_ratio.gt(0))
    ]
    receipts = [meta]
    print("Checking issuer notices", len(missing), flush=True)

    def resolve(r):
        try:
            return notice(r, raw, orgs)
        except (KeyError, ValueError, OSError, subprocess.CalledProcessError) as why:
            return (
                {},
                None,
                None,
                [{"stock_code": r.stock_code, "date": r.date, "error": str(why)}],
            )

    with ThreadPoolExecutor(workers) as pool:
        for r, (found, url, sha, resources) in zip(
            missing.itertuples(), pool.map(resolve, missing.itertuples()), strict=True
        ):
            receipts.extend(resources)
            for k, v in found.items():
                if getattr(r, k) and getattr(r, k) != v:
                    raise ValueError(
                        f"Conflicting issuer date {r.stock_code} {r.date} {k}: {getattr(r, k)} vs {v}"
                    )
                if (k == "pay_date" and not r.cash_per_share) or (
                    k != "pay_date" and not r.bonus_ratio
                ):
                    continue
                frame.at[r.Index, k] = v
                frame.at[
                    r.Index, "payment_source" if k == "pay_date" else "shares_source"
                ] = url
                frame.at[r.Index, "issuer_sha256"] = sha
    # The 2021 distribution PDF prints 2020 on its cash line. The next annual
    # report explicitly confirms the completion date of that cash-only plan.
    check = (
        frame.stock_code.eq("000623")
        & frame.date.eq("2021-07-09")
        & frame.pay_date.isna()
    )
    if check.any():
        url = "https://static.cninfo.com.cn/finalpage/2022-04-16/1212942642.PDF"
        file = folder / "pay-000623-annual.pdf"
        _, meta = acquire(file, url)
        text = subprocess.check_output(["pdftotext", "-layout", file, "-"], text=True)
        compact = re.sub(r"\s+", "", text)
        evidence = r"每10股派发现金红利2元.{0,45}上述利润分配方案于2021年7月9日实施完毕"
        if (
            meta["sha256"]
            != "0349cec64abc1e8ba5125a0318c658f47b2389b64ba2774942d18886bead2a85"
            or not re.search(evidence, compact)
        ):
            raise ValueError("Missing annual confirmation of the July 2021 payment")
        frame.loc[check, ["pay_date", "payment_source", "issuer_sha256"]] = [
            "2021-07-09",
            url,
            meta["sha256"],
        ]
        receipts.append(meta)
    return frame, receipts


def audit_quotes_and_distributions(cohort, out, cache):
    files = sorted(
        p
        for p in (SHARED / "quotes").glob("*.parquet")
        if "2021-05-28" <= p.stem <= "2026-09-08"
    )
    with duckdb.connect(config={"threads": 3}) as db:
        db.register("cohort", cohort)
        raw = db.execute(
            """
            WITH tape AS (
                SELECT symbol, date, close, preclose, open, trade_status,
                    lag(close) OVER (PARTITION BY symbol ORDER BY date) AS prev
                FROM read_parquet(?)
                WHERE adjustflag='3' AND symbol IN (
                    SELECT stock_code FROM cohort UNION SELECT '300114'
                )
            ), coded AS (
                SELECT *, CASE WHEN symbol='300114' THEN '302132' ELSE symbol END AS stock_code
                FROM tape
            )
            SELECT * FROM coded r WHERE prev>0 AND preclose>0 AND abs(prev-preclose)>.005
            AND EXISTS (
                SELECT 1 FROM cohort c WHERE c.stock_code=r.stock_code
                AND r.date BETWEEN CAST(c.first AS DATE) AND CAST(c.last AS DATE)
            )
            ORDER BY date, stock_code
        """,
            [[str(p) for p in files]],
        ).df()
        historical = db.execute(
            """
            SELECT DISTINCT h.* FROM read_parquet(?) h WHERE progress='实施'
            AND EXISTS (
                SELECT 1 FROM cohort c
                WHERE c.stock_code=CASE WHEN h.stock_code='300114' THEN '302132' ELSE h.stock_code END
                AND h.ex_date BETWEEN c.first AND c.last
            ) ORDER BY ex_date, stock_code
        """,
            [str(ROOT / "datasets/sector-shock/sources/dividends.parquet")],
        ).df()
    raw.date = raw.date.dt.strftime("%Y-%m-%d")
    raw.to_csv(cache / "all-reference-resets.csv", index=False)
    unmatched = raw.merge(out[["date", "stock_code"]], how="left", indicator=True)
    unmatched[unmatched._merge.eq("left_only")].to_csv(
        cache / "unmatched-reference-resets.csv", index=False
    )
    historical.to_csv(cache / "independent-dividend-archive.csv", index=False)
    historical.stock_code = historical.stock_code.replace(ALIAS)
    lookup = (
        historical.rename(columns={"ex_date": "date"})
        .groupby(["date", "stock_code"])
        .agg(
            cash=("cash_dividend", "sum"),
            bonus=("bonus_shares", "sum"),
            transfer=("transfer_shares", "sum"),
        )
        .reset_index()
    )
    compare = lookup.merge(out, on=["date", "stock_code"], how="left", indicator=True)
    if not compare._merge.eq("both").all():
        raise ValueError(
            "Independent archive has implemented event(s) absent from register"
        )
    differences = compare[
        (compare.cash / 10 - compare.cash_per_share).abs().gt(0.0001)
        | ((compare.bonus + compare.transfer) / 10 - compare.bonus_ratio)
        .abs()
        .gt(0.0001)
    ]
    differences.to_csv(cache / "independent-rate-differences.csv", index=False)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--workers", type=int, default=7)
    ap.add_argument("--out", type=Path, default=OUT)
    ap.add_argument("--cache", type=Path, default=CACHE)
    args = ap.parse_args()
    raw = args.cache / "raw"
    seed(raw)
    args.out.mkdir(parents=True, exist_ok=True)
    cohort = scopes()
    frame, receipts = cross_and_f10(cohort, raw, args.workers)
    print(
        "Indexed actions",
        len(frame),
        "of which bonus",
        int(frame.bonus_ratio.gt(0).sum()),
        flush=True,
    )
    frame = reuse_prior(frame)
    frame[FIELDS].to_csv(args.cache / "before-issuer.csv", index=False)
    frame, more = fix_dates(frame, raw, args.workers)
    if frame.duplicated(["date", "stock_code"]).any():
        raise ValueError("Duplicate distributions")
    for k in ["pay_date", "share_listing_date", "share_credit_date"]:
        if (frame[k].notna() & (frame[k] < frame.date)).any():
            raise ValueError(f"Date precedes ex-date for {k}")
    if (frame.notice_date > frame.date).any() or (frame.record_date > frame.date).any():
        raise ValueError("Event notice or record after ex date")
    out = frame.sort_values(["date", "stock_code"])[FIELDS]
    out.to_csv(args.out / "actions.csv", index=False)
    audit_quotes_and_distributions(cohort, out, args.cache)
    (args.cache / "receipts.json").write_text(
        json.dumps(receipts + more, ensure_ascii=False, indent=2)
    )
    print(
        "Total",
        len(out),
        "missing positive cash pay",
        len(out[out.cash_per_share.gt(0) & out.pay_date.isna()]),
        "missing positive-share listing",
        len(out[out.bonus_ratio.gt(0) & out.share_listing_date.isna()]),
        flush=True,
    )


if __name__ == "__main__":
    main()
