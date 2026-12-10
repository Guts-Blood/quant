"""Restore historical distributions for the frozen matched cohorts with per-event ex dates."""

import hashlib
import json
import re
import shutil
import subprocess
from calendar import monthrange
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path

import duckdb
import pandas as pd

from .two_year_actions import day, download, fetch_month, fetch_security, per_share
from .two_year_share_notices import acquire, issuer_share_dates

BASE = Path("outputs/broad03/deep")
SHARED = Path("datasets/broad-common")
PAIRS = Path("research/broad-pilots/03-pairs.csv")


def frozen():
    return pd.read_csv(
        PAIRS, dtype={"persistent": str, "one_year": str}, parse_dates=["decision"]
    )


def intervals():
    tape = sorted((SHARED / "quotes").glob("*.parquet"))
    days = pd.DatetimeIndex([p.stem for p in tape])
    rows = []
    for year, cohort in frozen().groupby("year"):
        i = days.get_loc(cohort.decision.iloc[0])
        for code in sorted(set(cohort.persistent) | set(cohort.one_year)):
            rows.append((code, year, days[i + 1], days[i + 80]))
    return pd.DataFrame(rows, columns=["stock_code", "year", "first", "last"])


def issuer_payment(row, raw, orgs):
    code = row.stock_code
    notice = row.notice_date.date().isoformat()
    folder = raw / "notices"
    query = {
        "pageNum": 1,
        "pageSize": 30,
        "column": "sse" if code.startswith("6") else "szse",
        "tabName": "fulltext",
        "plate": "",
        "stock": code + "," + orgs[code],
        "seDate": notice + "~" + notice,
        "searchkey": "",
        "isHLtitle": "true",
        "sortName": "",
        "sortType": "",
    }
    index, index_meta = acquire(
        folder / f"listing-{code}-{notice}.json",
        "https://www.cninfo.com.cn/new/hisAnnouncement/query",
        query,
    )
    docs = [
        x
        for x in json.loads(index)["announcements"] or []
        if re.search(
            r"(权益分派|权益分配|利润分配|转增股本|分红派息)实施的?公告",
            x["announcementTitle"],
        )
        and x["secCode"] == code
    ]
    if len(docs) != 1:
        raise ValueError(f"Ambiguous original {code} {notice}")
    pdf = folder / f"{code}-{notice}.pdf"
    _, meta = acquire(pdf, "https://static.cninfo.com.cn/" + docs[0]["adjunctUrl"])
    text = subprocess.check_output(["pdftotext", "-layout", pdf, "-"], text=True)
    compact = re.sub(r"\s+", "", text)
    hit = re.search(
        r"(?:现金红利|现金股利|红利|股息)(?:将)?于(\d{4})年(\d{1,2})月(\d{1,2})日(?:通|直|由|划|发)",
        compact,
    )
    if hit:
        return pd.Timestamp(date(*map(int, hit.groups()))), [index_meta, meta]
    for page in text.split("\f"):
        if "现金红利" not in page or "股权登记日" not in page:
            continue
        for line in page.splitlines():
            values = [
                pd.Timestamp(date(*map(int, x)))
                for x in re.findall(r"(\d{4})[/-](\d{1,2})[/-](\d{1,2})", line)
            ]
            if len(values) not in (3, 4) or values[:2] != [row.record_date, row.date]:
                continue
            if (
                len(values) == 3
                or values[2] == values[3]
                or row.share_listing_date == values[2]
            ):
                return values[-1], [index_meta, meta]
    raise ValueError(f"No original cash date: {code} {notice}")


def collect():
    raw = BASE / "actions_raw"
    raw.mkdir(exist_ok=True, parents=True)
    scopes = intervals()
    direct = (
        duckdb.connect()
        .execute(
            "select * from read_parquet(?)", [str(SHARED / "actions/actions.parquet")]
        )
        .df()
    )
    direct = direct.merge(scopes, on="stock_code")
    direct = direct[direct.date.between(direct["first"], direct["last"])]
    threshold = pd.Timestamp("2024-08-01")
    early = scopes[scopes["first"].lt(threshold)]
    months = sorted(
        {
            m
            for start, stop in early[["first", "last"]].itertuples(index=False)
            for m in pd.period_range(
                start, min(stop, threshold - pd.Timedelta(days=1)), freq="M"
            )
        }
    )

    def get_month(m):
        return fetch_month(
            raw,
            (
                date(m.year, m.month, 1),
                date(m.year, m.month, monthrange(m.year, m.month)[1]),
            ),
        )

    with ThreadPoolExecutor(5) as pool:
        data = list(pool.map(get_month, months))
    receipts = [s for _, e in data for s in e]
    bycode = {code: set(g.year) for code, g in early.groupby("stock_code")}
    rows = []
    for plans, _ in data:
        for r in plans:
            code = r["SECURITY_CODE"]
            ex = pd.Timestamp(r["EX_DIVIDEND_DATE"]).normalize()
            if (
                ex.year not in bycode.get(code, set())
                or ex >= threshold
                or r["ASSIGN_PROGRESS"] != "实施分配"
            ):
                continue
            rows.append(
                {
                    "stock_code": code,
                    "date": ex,
                    "record_date": pd.Timestamp(r["EQUITY_RECORD_DATE"]),
                    "notice_date": pd.Timestamp(r["NOTICE_DATE"]),
                    "cash_per_share": float(per_share(r["PRETAX_BONUS_RMB"])),
                    "bonus_ratio": float(
                        per_share(r["BONUS_RATIO"]) + per_share(r["IT_RATIO"])
                    ),
                    "plan": r["IMPL_PLAN_PROFILE"],
                }
            )
    short = pd.DataFrame(rows).merge(early, on="stock_code")
    short = short[short.date.between(short["first"], short["last"])].copy()
    codes = sorted(set(early.stock_code))

    def get_security(code):
        source = SHARED / "actions/actions_raw" / f"f10-{code}.json"
        target = raw / source.name
        if source.exists() and not target.exists():
            shutil.copyfile(source, target)
        return fetch_security(raw, code)

    with ThreadPoolExecutor(5) as pool:
        f10 = list(pool.map(get_security, codes))
    receipts.extend(e for _, e in f10)
    pay = {}
    for plans, _ in f10:
        for r in plans:
            key = (
                r["SECURITY_CODE"],
                day(r.get("EX_DIVIDEND_DATE")),
                day(r.get("EQUITY_RECORD_DATE")),
            )
            if (
                key[1] is not None
                and r["ASSIGN_PROGRESS"] == "实施方案"
                and r.get("PAY_CASH_DATE")
            ):
                pay.setdefault(key, set()).add(day(r["PAY_CASH_DATE"]))
    short["pay_date"] = [
        next(iter(found)) if len(found) == 1 else None
        for r in short.itertuples()
        for found in [
            pay.get((r.stock_code, day(str(r.date)), day(str(r.record_date))), set())
        ]
    ]
    short["pay_date"] = pd.to_datetime(short.pay_date)
    if short.duplicated(["stock_code", "date"]).any():
        raise ValueError("Multiple plans require resolution")
    bonus = short[short.bonus_ratio.gt(0)].copy()
    listing = {}
    for row in bonus.itertuples():
        url = f"https://vip.stock.finance.sina.com.cn/corp/go.php/vISSUE_ShareBonus/stockid/{row.stock_code}.phtml"

        def parse(body):
            tables = re.findall(
                r"<tr[^>]*>(.*?)</tr>",
                body.decode("gb18030", errors="replace"),
                flags=re.IGNORECASE | re.DOTALL,
            )
            return [
                [
                    re.sub(r"<[^>]+>", "", v).strip()
                    for v in re.findall(
                        r"<td[^>]*>(.*?)</td>", t, flags=re.IGNORECASE | re.DOTALL
                    )
                ]
                for t in tables
            ]

        table, receipt = download(
            raw,
            f"sina-{row.stock_code}.html",
            url,
            lambda data: len(data) > 0,
            parser=parse,
        )
        receipts.append(receipt)
        picks = [
            pd.Timestamp(x[7])
            for x in table
            if len(x) == 9
            and x[4] == "实施"
            and x[5] == str(row.date.date())
            and x[6] == str(row.record_date.date())
            and re.fullmatch(r"\d{4}-\d{2}-\d{2}", x[7])
            and abs(float(per_share(x[1]) + per_share(x[2])) - row.bonus_ratio) < 1e-6
        ]
        if len(picks) != 1:
            try:
                source, extra = issuer_share_dates(
                    bonus[
                        bonus.stock_code.eq(row.stock_code) & bonus.date.eq(row.date)
                    ].assign(source_stock_code=row.stock_code),
                    raw,
                    1,
                )
                receipts.extend(extra)
                first = source[row.stock_code, row.date]
                if not first.get("share_listing_date"):
                    raise ValueError("Only credit date available")
                picks = [pd.Timestamp(first["share_listing_date"])]
            except ValueError:
                # Both original notices use four date columns; listing and cash pay differ.
                checked = {
                    "601568": (
                        "b60a298e597d73d12636ae5b1c04eaa183fcbc4330d339282f7569a8ffc164c8",
                        "2022-06-02",
                    ),
                    "600056": (
                        "26c48f1ff448f7d0a93b5e421e363b18520a87af0bfa6c18efdc6ab06e4c3d8f",
                        "2022-06-27",
                    ),
                }
                pdf = raw / "notices" / f"{row.stock_code}-{row.notice_date.date()}.pdf"
                if (
                    row.stock_code not in checked
                    or not pdf.exists()
                    or hashlib.sha256(pdf.read_bytes()).hexdigest()
                    != checked[row.stock_code][0]
                ):
                    raise
                idx = (
                    raw
                    / "notices"
                    / f"listing-{row.stock_code}-{row.notice_date.date()}.json"
                )
                source = json.loads(idx.read_bytes())["announcements"][0]["adjunctUrl"]
                receipts.append(
                    {
                        "file": pdf.name,
                        "sha256": checked[row.stock_code][0],
                        "url": "https://static.cninfo.com.cn/" + source,
                    }
                )
                picks = [pd.Timestamp(checked[row.stock_code][1])]
        listing[row.stock_code, row.date] = picks[0]
    short["share_listing_date"] = [
        listing.get((r.stock_code, r.date), pd.NaT) for r in short.itertuples()
    ]
    short["share_credit_date"] = pd.NaT
    candidates = short[short.pay_date.isna() & short.cash_per_share.gt(0)]
    folder = raw / "notices"
    folder.mkdir(parents=True, exist_ok=True)
    directory, meta = acquire(
        folder / "orgs.json", "https://www.cninfo.com.cn/new/data/szse_stock.json"
    )
    orgs = {r["code"]: r["orgId"] for r in json.loads(directory)["stockList"]}
    receipts.append(meta)

    def retry_one(row):
        try:
            return issuer_payment(row, raw, orgs)
        except (ValueError, KeyError) as e:
            print("issuer-pay lookup:", e, flush=True)
            return pd.NaT, []

    with ThreadPoolExecutor(6) as pool:
        for index, (paid, extra) in zip(
            candidates.index, pool.map(retry_one, candidates.itertuples()), strict=True
        ):
            short.at[index, "pay_date"] = paid
            receipts.extend(extra)
    fields = [
        "stock_code",
        "year",
        "date",
        "record_date",
        "pay_date",
        "cash_per_share",
        "bonus_ratio",
        "share_listing_date",
        "share_credit_date",
        "plan",
    ]
    actions = pd.concat([short[fields], direct[fields]], ignore_index=True).sort_values(
        ["date", "stock_code"]
    )
    actions.to_csv(BASE / "actions.csv", index=False)
    (BASE / "action_sources.json").write_text(
        json.dumps(receipts, indent=2, ensure_ascii=False) + "\n"
    )
    print(
        "annual action counts",
        actions.groupby("year").size().to_dict(),
        "unverified pays",
        actions[actions.cash_per_share.gt(0) & actions.pay_date.isna()].to_dict(
            "records"
        ),
        "share credit only",
        actions[actions.bonus_ratio.gt(0) & actions.share_listing_date.isna()][
            fields[:-1]
        ].to_dict("records"),
    )


if __name__ == "__main__":
    collect()
