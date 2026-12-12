"""Collect two years of consolidated earnings and cash flows directly from one point-in-time filing."""

import argparse
import json
import re
import subprocess
import time
import unicodedata
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from hashlib import sha256
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import Request, urlopen

import pandas as pd

from ..broad03_statements import signal_members
from ..tech_sue_data import build_industries
from ..two_year_share_notices import acquire

CACHE = Path("outputs/cash-value/filings")
RESULT = Path("research/cash-value/filings.csv")
OTHER = [Path("outputs/broad02/official"), Path("outputs/broad04/filings")]
ANN = "https://np-anotice-stock.eastmoney.com/api/security/ann?"
SEED = "cash-value-2026-v1:"
LOCATOR = Path("datasets/cash-value/locator")
FROZEN = 120
FINANCIAL = {"S48", "S49"}
CN = timezone(timedelta(hours=8))


def sample():
    cpd = {}
    for p in LOCATOR.glob("cpd-*-12-31-*.json"):
        for row in json.loads(p.read_bytes())["result"]["data"]:
            key = int(row["REPORTDATE"][:4]), row["SECURITY_CODE"]
            cpd[key] = row["NOTICE_DATE"][:10], row["SECURITY_NAME_ABBR"]
    members = signal_members()
    sectors = build_industries(Path("datasets/sector-shock/sources/shenwan.zip"))
    selected = []
    for day, group in members.groupby("decision"):
        prior = sectors.loc[sectors.snapshot_date.lt(day), "snapshot_date"].max()
        pool = group.merge(
            sectors[sectors.snapshot_date.eq(prior)], on="code", how="left"
        )
        pool = pool[pool.l1.notna() & ~pool.l1.isin(FINANCIAL)].copy()
        pool["code_hash"] = pool.code.map(
            lambda c: sha256((SEED + c).encode()).hexdigest()
        )
        counts = pool.groupby("l1").size()
        # Each industry receives one seat first. Apportion remaining seats by residual capacity.
        exact = (counts - 1) * (FROZEN - len(counts)) / (counts.sum() - len(counts))
        quota = exact.astype(int) + 1
        for k in (
            (exact % 1)
            .sort_values(ascending=False, kind="stable")
            .index[: int(FROZEN - quota.sum())]
        ):
            quota[k] += 1
        for industry, g in pool.sort_values("code_hash").groupby("l1"):
            for r in g.head(quota[industry]).itertuples():
                fy = day.year - 1
                day0, name = cpd.get((fy, r.code), ("", ""))
                selected.append(
                    {
                        "date": day.date().isoformat(),
                        "code": r.code,
                        "name": name,
                        "fiscal_year": fy,
                        "l1": r.l1,
                        "l1_name": r.l1_name,
                        "industry_asof": prior.date().isoformat(),
                        "code_hash": r.code_hash,
                        "sector_pool_size": int(counts[industry]),
                        "sector_seats": int(quota[industry]),
                        "locator_notice": day0,
                    }
                )
    return sorted(selected, key=lambda r: (r["code_hash"], r["date"]))


def fetch(url, file, pdf=False):
    if file.exists():
        return file
    error = None
    for trial in range(3):
        try:
            req = Request(url, headers={"User-Agent": "Mozilla/5.0"})
            with urlopen(req, timeout=28) as resp:
                body = resp.read()
            if pdf and not body.startswith(b"%PDF"):
                raise ValueError("non-PDF body")
            if not pdf:
                json.loads(body)["data"]["list"]
            tmp = file.with_suffix(".part")
            tmp.write_bytes(body)
            tmp.replace(file)
            return file
        except (OSError, ValueError, KeyError, TypeError) as exc:
            error = exc
            time.sleep(trial + 0.2)
    raise OSError(str(error))


def locate(r):
    fy, code = r["fiscal_year"], r["code"]
    base = {
        "sr": -1,
        "page_size": 100,
        "page_index": 1,
        "ann_type": "A",
        "stock_list": code,
    }
    if r["locator_notice"]:
        notice = datetime.fromisoformat(r["locator_notice"]).date()
        early = (notice - timedelta(days=4)).isoformat()
        late = (notice + timedelta(days=3)).isoformat()
    else:
        early, late = f"{fy + 1}-01-01", r["date"]
    choices = []
    pre = OTHER[0] / f"index-{code}-{fy}.json"
    if pre.exists():
        choices.append((None, pre))
    broad = OTHER[1] / f"{code}-{fy}-list.json"
    if broad.exists():
        choices.append((None, broad))
    choices.extend(
        [
            (
                ANN + urlencode(dict(base, begin_time=early, end_time=late)),
                CACHE / f"ann-{code}-{fy}.json",
            ),
            (
                ANN
                + urlencode(
                    dict(
                        base,
                        begin_time=f"{fy + 1}-01-01",
                        end_time=r["date"],
                        f_node=1,
                        s_node=1,
                    )
                ),
                CACHE / f"broad-{code}-{fy}.json",
            ),
        ]
    )
    for url, dest in choices:
        if url:
            fetch(url, dest)
        hits = []
        for x in json.loads(dest.read_bytes())["data"]["list"]:
            title = x["title"]
            if str(fy) not in title or not any(
                c["column_name"] == "年度报告全文" for c in x.get("columns", [])
            ):
                continue
            if any(
                term in title
                for term in (
                    "摘要",
                    "英文",
                    "修订",
                    "更正",
                    "更新",
                    "取消",
                    "补充",
                    "调整后",
                )
            ):
                continue
            if code not in {c.get("stock_code") for c in x["codes"]}:
                continue
            day = x["notice_date"][:10]
            shown = (x.get("display_time") or day)[:19]
            available = max(day, shown[:10])
            # A date without an intraday timestamp is usable after the end of that calendar day.
            if len(shown) == 10 or shown[11:] == "00:00:00" or shown[:10] < day:
                available = (
                    datetime.fromisoformat(available) + timedelta(days=1)
                ).isoformat(sep=" ")
            else:
                available = shown
            hits.append((available, x["art_code"], title, day, shown))
        if hits:
            avail, art, title, day, shown = min(hits)
            return {
                "available_at": avail,
                "art": art,
                "title": title,
                "notice_date": day,
                "display_time": shown,
                "index_sha256": sha256(dest.read_bytes()).hexdigest(),
                "original_url": f"https://pdf.dfcfw.com/pdf/H2_{art}_1.pdf",
            }
    return {}


def locate_cninfo(r, orgs):
    code, fy = r["code"], r["fiscal_year"]
    org = orgs.get(code)
    if not org:
        return {}
    if r["locator_notice"]:
        d = datetime.fromisoformat(r["locator_notice"]).date()
        span = f"{d - timedelta(days=4)}~{d + timedelta(days=3)}"
    else:
        span = f"{fy + 1}-01-01~{r['date']}"
    params = {
        "pageNum": 1,
        "pageSize": 50,
        "column": "sse" if code.startswith("6") else "szse",
        "tabName": "fulltext",
        "plate": "",
        "stock": code + "," + org,
        "seDate": span,
        "searchkey": "",
        "isHLtitle": "true",
        "sortName": "",
        "sortType": "",
    }
    dest = CACHE / f"cninfo-{code}-{fy}.json"
    body, _ = acquire(
        dest, "https://www.cninfo.com.cn/new/hisAnnouncement/query", params
    )
    hits = []
    listing = json.loads(body)
    pages = [(row, sha256(body).hexdigest()) for row in listing["announcements"] or []]
    total = listing.get("totalRecordNum") or 0
    if pages and len(pages) < total:
        page_size = len(pages)
        for page in range(2, min(15, (total + page_size - 1) // page_size) + 1):
            params.update(pageNum=page, pageSize=page_size)
            body, _ = acquire(
                CACHE / f"cninfo-{code}-{fy}-p{page}.json",
                "https://www.cninfo.com.cn/new/hisAnnouncement/query",
                params,
            )
            pages.extend(
                (row, sha256(body).hexdigest())
                for row in json.loads(body)["announcements"] or []
            )
    for row, digest in pages:
        name = re.sub(r"<[^>]*>", "", row["announcementTitle"])
        if row["secCode"] != code or not re.search(
            rf"{fy}年(?:度|年度)报告(?:全文)?(?:[（(]中文(?:版)?[)）])?$", name
        ):
            continue
        if any(
            term in name
            for term in (
                "摘要",
                "英文",
                "修订",
                "更正",
                "取消",
                "补充",
                "更新",
                "调整后",
            )
        ):
            continue
        stamp = datetime.fromtimestamp(row["announcementTime"] / 1000, CN)
        day = stamp.date().isoformat()
        available = (stamp + timedelta(days=1)).date().isoformat() + " 00:00:00"
        hits.append(
            (available, row["announcementId"], name, day, row["adjunctUrl"], digest)
        )
    if not hits:
        return {}
    available, art, name, day, url, digest = min(hits)
    return {
        "available_at": available,
        "art": "CN" + str(art),
        "title": name,
        "notice_date": day,
        "display_time": day,
        "original_url": "https://static.cninfo.com.cn/" + url,
        "index_sha256": digest,
    }


def fallback(workers):
    directory, _ = acquire(
        CACHE / "cninfo-orgs.json", "https://www.cninfo.com.cn/new/data/szse_stock.json"
    )
    orgs = {r["code"]: r["orgId"] for r in json.loads(directory)["stockList"]}
    files = sorted(CACHE.glob("receipt-*.json"))

    def one(file):
        prev = json.loads(file.read_bytes())
        if prev["status"] not in {
            "download_error",
            "index_missing",
            "fallback_error",
            "fallback_missing",
        }:
            return
        errors = prev.get("error", "index_missing")
        try:
            ann = locate_cninfo(prev, orgs)
            if not ann:
                prev.update(status="fallback_missing", error=errors)
            else:
                prev.update(ann)
                if ann["available_at"] > prev["date"] + " 15:00:00":
                    prev.update(status="late")
                else:
                    pdf = CACHE / (ann["art"] + ".pdf")
                    fetch(ann["original_url"], pdf, pdf=True)
                    prev.update(
                        status="downloaded",
                        error="",
                        pdf_path=str(pdf),
                        sha256=sha256(pdf.read_bytes()).hexdigest(),
                        acquired_at=datetime.now(CN).isoformat(timespec="seconds"),
                    )
        except (
            OSError,
            ValueError,
            KeyError,
            TypeError,
            subprocess.SubprocessError,
        ) as exc:
            prev.update(status="fallback_error", error=f"{errors} | {exc}"[:210])
        tmp = file.with_suffix(".tmp")
        tmp.write_text(json.dumps(prev, ensure_ascii=False))
        tmp.replace(file)

    with ThreadPoolExecutor(max_workers=workers) as pool:
        list(pool.map(one, files))


def obtain(r):
    ans = {**r, "status": "index_missing", "reliable": False}
    try:
        ann = locate(r)
        if not ann:
            return ans
        ans.update(ann)
        if ann["available_at"] > r["date"] + " 15:00:00":
            ans["status"] = "late"
            return ans
        art = ann["art"]
        pdf = next(
            (p / f"{art}.pdf" for p in OTHER if (p / f"{art}.pdf").exists()),
            CACHE / (art + ".pdf"),
        )
        fetch(ann["original_url"], pdf, pdf=True)
        ans.update(
            sha256=sha256(pdf.read_bytes()).hexdigest(),
            pdf_path=str(pdf),
            status="downloaded",
            acquired_at=datetime.now(CN).isoformat(timespec="seconds"),
        )
    except (
        OSError,
        ValueError,
        KeyError,
        TypeError,
        subprocess.SubprocessError,
    ) as exc:
        ans.update(status="download_error", error=str(exc)[:210])
    return ans


def grab(workers):
    CACHE.mkdir(exist_ok=True, parents=True)
    tasks = sample()

    def one(row):
        file = CACHE / f"receipt-{row['code']}-{row['fiscal_year']}.json"
        if (
            file.exists()
            and json.loads(file.read_bytes())["status"] != "download_error"
        ):
            return json.loads(file.read_bytes())
        result = obtain(row)
        tmp = file.with_suffix(".tmp")
        tmp.write_text(json.dumps(result, ensure_ascii=False))
        tmp.replace(file)
        return result

    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(one, r) for r in tasks]
        for n, future in enumerate(as_completed(futures), 1):
            future.result()
            if not n % 60:
                print(f"fetched {n}/{len(tasks)}", flush=True)


NORMAL = str.maketrans(
    {"−": "-", "﹣": "-", "–": "-", "—": "-", "‒": "-", "\u00a0": " "}
)
MONEY = re.compile(
    r"(?<![\w,.])(?:\(\s*)?-?\s*(?:\d{1,3}(?:,\d{3})+(?:\.\d{1,4})?|\d+\.\d{1,4})(?:\s*\))?(?![\d.,])",
    re.ASCII,
)
HEAD = re.compile(
    r"^[第0-9一二三四五六七八九十()、,.:章节\-]*((?:合并|母公司)(?:股东权益变动表|所有者权益变动表|利润表|现金流量表|资产负债表))(?:\(续\))?$"
)
UNITS = {"元": 1, "千元": 1000, "万元": 10000, "百万元": 1000000}
FIELDS = [
    "date",
    "code",
    "fiscal_year",
    "l1",
    "l1_name",
    "status",
    "reliable",
    "current_cfo",
    "current_profit",
    "prior_cfo",
    "prior_profit",
    "notice_date",
    "available_at",
    "original_url",
    "sha256",
    "name",
    "art",
    "title",
    "locator_notice",
    "display_time",
    "acquired_at",
    "index_sha256",
    "restatement",
    "restatement_evidence",
    "prior_vs_last_original",
    "prior_cfo_delta",
    "prior_profit_delta",
    "cfo_page",
    "profit_page",
    "cfo_unit",
    "profit_unit",
    "cfo_currency_evidence",
    "profit_currency_evidence",
    "cfo_excerpt",
    "profit_excerpt",
    "cfo_header",
    "profit_header",
    "error",
    "industry_asof",
    "code_hash",
    "sector_pool_size",
    "sector_seats",
    "source_archive",
    "archive_attempts",
]


def normal(line):
    return unicodedata.normalize("NFKC", line).translate(NORMAL)


def compact(line):
    return "".join(line.split())


def restatement(full):
    marker = re.search(
        r"(?:是否需(?:要)?追溯调整或重述以前年度会计数据|是否因会计政策变更及会计差错更正等追溯调整或重述以前年度会计数据)(.{0,58})",
        full,
    )
    if marker:
        txt = marker[1]
        if re.search(r"[√☑✓✔\uf052]是", txt) or re.match(r"[:：]?是□否", txt):
            return "declared_yes", txt
        if re.search(r"[√☑✓✔\uf052]否", txt):
            return "declared_no", txt
    return "unknown", marker[1] if marker else ""


def extract_table(lines, packed, indexes, heads, field, fy, currency, cover_year):
    title = "合并现金流量表" if field == "cfo" else "合并利润表"
    errors = []
    for s, heading in heads:
        if heading != title:
            continue
        end = min(
            next((i for i, t in heads if i > s and t != title), len(lines)), s + 350
        )
        year_columns = rf"{fy}年(?:度)?[^\d]{{0,16}}{fy - 1}年"
        rel_columns = r"(?:本(?:期|年(?:度)?)(?:发生额|金额|累计数|数)?)(?:上(?:期|年(?:度)?)(?:发生额|金额|累计数|数)?)"
        start = next(
            (
                j
                for j in range(s + 1, min(s + 21, end))
                if "项目" in packed[j]
                or re.search(year_columns, packed[j])
                or re.search(rel_columns, packed[j])
            ),
            None,
        )
        if start is None:
            continue
        header = "".join(packed[s : start + 3])
        # Both year labels on the same table line, current on the left.
        ok_years = any(re.search(year_columns, p) for p in packed[s + 1 : start + 4])
        if not ok_years and (str(fy) + "年" in header or cover_year):
            ok_years = any(re.search(rel_columns, p) for p in packed[s + 1 : start + 4])
        if not ok_years:
            curcols = [
                m.start()
                for line in lines[s + 1 : start + 4]
                for m in re.finditer(rf"{fy}\s*年", line)
            ]
            precols = [
                m.start()
                for line in lines[s + 1 : start + 4]
                for m in re.finditer(rf"{fy - 1}\s*年", line)
            ]
            ok_years = bool(curcols and precols and max(precols) > max(curcols) + 4)
        if not ok_years:
            errors.append("years")
            continue
        unit = re.search(
            r"(?:金额)?单位[:/]?(?:为|是|均为)?(?:人民币)?(百万元|万元|千元|元)", header
        )
        if not unit:
            unit = re.search(r"人民币(百万元|万元|千元|元)", header)
        if not unit:
            errors.append("unit")
            continue
        if re.search(r"(?:币种|单位)[:/]?(?:美元|港[币元]|美金|欧元)", header):
            errors.append("currency")
            continue
        local = next((p[:100] for p in packed[s : start + 3] if "人民币" in p), "")
        proof = local or currency
        if not proof:
            errors.append("currency")
            continue
        for j in range(start + 1, end):
            if field == "profit":
                if not re.match(
                    r"^(?:[四五六七八0-9]+[、.])?净利润(?:\(|/|$|[-0-9])", packed[j]
                ):
                    continue
            else:
                if not packed[j].startswith("经营活动产生的"):
                    continue
            pieces = []
            label = ""
            values = []
            for k in range(j, min(j + 4, end)):
                line = lines[k]
                ns = list(MONEY.finditer(line))
                line_label = compact(MONEY.sub("", line))
                if (
                    k > j
                    and ns
                    and re.fullmatch(
                        r"(?:附注)?[0-9()一二三四五六七八九十百、.]+", line_label
                    )
                ):
                    line_label = ""
                if k > j and (
                    re.match(
                        r"^(?:[一二三四五六七八九十0-9]+[、.]|\([一二三四五六七八九十0-9]+\)|其中|归属|投资)",
                        line_label,
                    )
                    or (values and ns)
                ):
                    break
                label += line_label
                pieces.append(line.strip())
                if ns:
                    values.extend(m[0].strip() for m in ns)
                target = (
                    "经营活动产生的现金流量净额" in label if field == "cfo" else True
                )
                if len(values) == 2 and target:
                    break
            if len(values) != 2 or (
                field == "cfo" and "经营活动产生的现金流量净额" not in label
            ):
                continue

            def cast(cell, scale=UNITS[unit[1]]):
                raw = compact(cell).replace(",", "")
                if raw.startswith("(") and raw.endswith(")"):
                    raw = "-" + raw[1:-1]
                return format(Decimal(raw) * scale, "f")

            try:
                a, b = map(cast, values)
            except ArithmeticError:
                continue
            return {
                f"current_{field}": a,
                f"prior_{field}": b,
                f"{field}_page": indexes[j],
                f"{field}_unit": unit[1],
                f"{field}_currency_evidence": proof,
                f"{field}_excerpt": " | ".join(pieces)[:430],
                f"{field}_header": header[:190],
            }
        errors.append("amounts")
    raise ValueError(f"{field}:" + (",".join(errors) or "heading"))


def parse_file(r, fresh=False):
    art = r["art"]
    txt = next(
        (p / f"{art}.txt" for p in OTHER if (p / f"{art}.txt").exists()),
        CACHE / (art + ".txt"),
    )
    if fresh:
        raw = subprocess.check_output(
            ["pdftotext", "-layout", r["pdf_path"], "-"],
            stderr=subprocess.PIPE,
            timeout=100,
        )
        pages = raw.decode(errors="replace").split("\f")
    elif not txt.exists():
        tmp = txt.with_suffix(".txtpart")
        subprocess.run(
            ["pdftotext", "-layout", r["pdf_path"], str(tmp)],
            stderr=subprocess.PIPE,
            check=True,
            timeout=90,
        )
        tmp.replace(txt)
    if not fresh:
        pages = txt.read_text(errors="replace").split("\f")
    lines, indexes = [], []
    for i, page in enumerate(pages, 1):
        part = page.splitlines()
        lines.extend(normal(l) for l in part)
        indexes.extend([i] * len(part))
    packed = [compact(l) for l in lines]
    full = "".join(packed)
    # Accept explicit issuer/group functional currency or financial-statement presentation currency.
    definitions = [
        r"(?:本(?:公司|集团|公司及其子公司)(?:的)?(?:以|采用|选择)?人民币(?:作为|为)记[账帐]本位币)",
        r"(?:本(?:公司|集团)(?:及(?:其)?(?:境内)?子公司)?(?:的)?记[账帐]本位币(?:为|是|采用|均为|为中国法定货币)?人民币)",
        r"(?:本(?:公司|集团)财务报表(?:的)?(?:以|采用)人民币(?:列报|编制|呈报))",
        r"(?:财务报表(?:以|均以)人民币(?:元|列报|编制|呈报))",
        r"(?:人民币(?:作为|为)(?:本公司|本集团)(?:的)?记[账帐]本位币)",
        r"(?:记[账帐]本位币(?:为|:|是)?人民币[。;；])",
        r"(?:本财务报表以人民币(?:列报|编制|呈报|列示))",
        r"(?:本(?:公司|集团)编制本财务报表时所采用的货币为人民币)",
        r"(?:本(?:公司|集团)(?:及(?:其|本公司)?(?:境内)?子公司)?(?:采用|以)人民币(?:作为|为)记[账帐]本位币)",
        r"(?:记[账帐]本位币(?:采用|以)?人民币(?:为|作为)记[账帐]本位币)",
        r"(?:记[账帐]本位币人民币[。5五])",
        r"(?:记[账帐]本位币[:。]?(?:本)?公司(?:采用|以)人民币(?:作为|为)记[账帐]本位币)",
        r"(?:记[账帐]本位币.{0,40}?(?:本公司|本集团|公司)以人民币为记[账帐]本位币)",
        r"(?:本集团及本公司.{0,10}?人民币(?:为|作为)记[账帐]本位币)",
        r"(?:本公司记[账帐]本位币和编制本财务报表所采用的货币均为人民币)",
        r"(?:除有特别说明外,均以人民币元为单位表示)",
        r"(?:记[账帐]本位币公司(?:的)?记[账帐]本位币为人民币)",
    ]
    currency = next((m[0] for expr in definitions if (m := re.search(expr, full))), "")
    heads = [
        (i, m[1])
        for i, p in enumerate(packed)
        if len(p) < 38 and (m := HEAD.fullmatch(p))
    ]
    ans = {}
    errs = []
    for field in ("profit", "cfo"):
        try:
            cover_year = bool(
                re.search(rf"{r['fiscal_year']}年(?:年|度)?(?:度)?报告", full[:18000])
            )
            ans.update(
                extract_table(
                    lines,
                    packed,
                    indexes,
                    heads,
                    field,
                    r["fiscal_year"],
                    currency,
                    cover_year,
                )
            )
        except ValueError as exc:
            errs.append(str(exc))
    ans["restatement"], ans["restatement_evidence"] = restatement(full[:180000])
    if any(
        "经重列" in ans.get(f"{f}_header", "")
        or "调整后" in ans.get(f"{f}_header", "")
        or "经重述" in ans.get(f"{f}_header", "")
        for f in ("cfo", "profit")
    ):
        ans["restatement"] = "statement_restated"
    if errs:
        ans.update(status="parse_unresolved", reliable=False, error=";".join(errs))
    else:
        ans.update(status="verified", reliable=True)
    return ans


def parse_receipt(r, force=False):
    if r["status"] != "downloaded":
        return r
    out = CACHE / f"read-{r['code']}-{r['fiscal_year']}.json"
    if out.exists() and not force:
        return {**r, **json.loads(out.read_bytes())}
    try:
        data = parse_file(r)
    except (
        OSError,
        ValueError,
        KeyError,
        TypeError,
        subprocess.SubprocessError,
    ) as exc:
        data = {"status": "parse_error", "reliable": False, "error": str(exc)[:200]}
    tmp = out.with_suffix(".part")
    tmp.write_text(json.dumps(data, ensure_ascii=False))
    tmp.replace(out)
    return {**r, **data}


def publish(rows):
    valid = {(r["code"], r["fiscal_year"]): r for r in rows if r.get("reliable")}
    for (_, fy), r in valid.items():
        prior = valid.get((r["code"], fy - 1))
        if prior:
            dc = Decimal(r["prior_cfo"]) - Decimal(prior["current_cfo"])
            dp = Decimal(r["prior_profit"]) - Decimal(prior["current_profit"])
            r.update(
                prior_cfo_delta=format(dc, "f"),
                prior_profit_delta=format(dp, "f"),
                prior_vs_last_original="difference" if dc or dp else "identical",
            )
        else:
            r["prior_vs_last_original"] = "no_comparison"
    for r in rows:
        art = r.get("art", "")
        if art.startswith("CN"):
            r.update(
                source_archive="cninfo",
                archive_attempts="eastmoney_unresolved|cninfo_original",
            )
        elif art.startswith("AN"):
            r.update(source_archive="eastmoney", archive_attempts="eastmoney_original")
        elif r["status"].startswith("fallback"):
            r.update(archive_attempts="eastmoney_unresolved|cninfo_unresolved")
    frame = pd.DataFrame(rows).reindex(columns=FIELDS).sort_values(["date", "code"])
    RESULT.parent.mkdir(parents=True, exist_ok=True)
    tmp = RESULT.with_suffix(".pending")
    frame.to_csv(tmp, index=False)
    tmp.replace(RESULT)


def read_all(workers, force=False):
    rows = sample()
    indexed = {
        (r["code"], r["fiscal_year"]): dict(r, status="pending", reliable=False)
        for r in rows
    }
    receipts = [
        json.loads(p.read_bytes()) for p in sorted(CACHE.glob("receipt-*.json"))
    ]
    for r in receipts:
        read = CACHE / f"read-{r['code']}-{r['fiscal_year']}.json"
        old = (
            json.loads(read.read_bytes())
            if r["status"] == "downloaded" and read.exists()
            else {}
        )
        indexed[r["code"], r["fiscal_year"]] = {**r, **old}
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(parse_receipt, r, force) for r in receipts]
        for n, future in enumerate(as_completed(futures), 1):
            r = future.result()
            indexed[r["code"], r["fiscal_year"]] = r
            if n % 100 == 0:
                publish(list(indexed.values()))
    publish(list(indexed.values()))
    print(
        pd.DataFrame(indexed.values()).groupby(["date", "status"]).size().to_string(),
        flush=True,
    )


def replay(workers, limit=0):
    """Restore original PDFs directly from the frozen CSV, authenticate, and re-read all reliable rows."""
    rows = pd.read_csv(RESULT, dtype=str, keep_default_na=False).to_dict("records")
    tasks = [r for r in rows if r["reliable"].lower() == "true"]
    if limit:
        tasks = tasks[:limit]
    CACHE.mkdir(exist_ok=True, parents=True)

    def one(r):
        art = r["art"]
        pdf = next(
            (p / f"{art}.pdf" for p in OTHER if (p / f"{art}.pdf").exists()),
            CACHE / (art + ".pdf"),
        )
        fetch(r["original_url"], pdf, pdf=True)
        if sha256(pdf.read_bytes()).hexdigest() != r["sha256"]:
            raise ValueError(f"{art}: PDF digest differs from frozen receipt")
        # A replay generates fresh text from the authenticated PDF, including when other text caches exist.
        result = parse_file(
            {**r, "fiscal_year": int(r["fiscal_year"]), "pdf_path": str(pdf)},
            fresh=True,
        )
        if not result["reliable"]:
            raise ValueError(f"{art}: {result.get('error')}")
        for key in ("current_profit", "prior_profit", "current_cfo", "prior_cfo"):
            if Decimal(result[key]) != Decimal(r[key]):
                raise ValueError(f"{art}: {key} differs")
        return art

    with ThreadPoolExecutor(max_workers=workers) as pool:
        verified = list(pool.map(one, tasks))
    print(f"Fresh PDF-derived figures agree for {len(verified)} original filings.")


def audit():
    import duckdb

    frame = pd.read_csv(RESULT, dtype={"code": str})
    reliable = frame[frame.reliable].copy()
    reliable["audit_rank"] = [
        sha256(f"audit2:{c}:{y}".encode()).hexdigest()
        for c, y in zip(reliable.code, reliable.fiscal_year)
    ]
    picks = (
        reliable.sort_values("audit_rank")
        .groupby("date")
        .head(2)
        .sort_values(["date", "audit_rank"])
    )
    audit_rows = []
    for r in picks.to_dict("records"):
        receipt = json.loads(
            (CACHE / f"receipt-{r['code']}-{r['fiscal_year']}.json").read_bytes()
        )
        item = {
            k: r[k]
            for k in (
                "date",
                "code",
                "fiscal_year",
                "profit_page",
                "cfo_page",
                "original_url",
                "sha256",
            )
        }
        for field in ("profit", "cfo"):
            page = str(int(r[field + "_page"]))
            text = subprocess.check_output(
                ["pdftotext", "-f", page, "-l", page, "-raw", receipt["pdf_path"], "-"]
            ).decode()
            # -raw emits PDF content-stream order rather than the column layout used to build the signal.
            raw = normal(text)
            scale = UNITS[r[field + "_unit"]]
            a, b = [
                Decimal(str(r[w + "_" + field])) / scale for w in ("current", "prior")
            ]
            formatted = [format(v, ",.2f") for v in (a, b)]
            pat = lambda v: re.escape(v).replace(r"\-", r"[-]\s*")
            days = re.search(pat(formatted[0]) + r"\s+" + pat(formatted[1]), raw)
            if not days:
                digits = compact(raw)
                for style in [",.2f", ",.0f"]:
                    av, bv = format(a, style), format(b, style)
                    if compact(av + bv) in digits:
                        days = True
                        break
            item.update(
                {
                    f"{field}_raw_order_confirmed": bool(days),
                    f"current_{field}": r["current_" + field],
                    f"prior_{field}": r["prior_" + field],
                    f"{field}_layout_excerpt": r[field + "_excerpt"],
                }
            )
        audit_rows.append(item)
    pd.DataFrame(audit_rows).to_csv(RESULT.parent / "filings-audit.csv", index=False)
    stats = {}
    for date, g in frame.groupby("date"):
        q = g[g.reliable]
        stats[date] = {
            "selected": len(g),
            "located_pdf": int(g.sha256.notna().sum()),
            "complete": len(q),
            "industries_selected": int(g.l1.nunique()),
            "industries_complete": int(q.l1.nunique()),
            "issuer_pool": int(g.drop_duplicates("l1").sector_pool_size.sum()),
            "nonpositive_current_profit": int(q.current_profit.le(0).sum()),
            "negative_current_cfo": int(q.current_cfo.lt(0).sum()),
        }
    summary = {
        "years": stats,
        "pdf_files": int(frame.sha256.notna().sum()),
        "status": frame.status.value_counts().to_dict(),
        "original_archives": frame.source_archive.value_counts().to_dict(),
        "restatement_declaration": reliable.restatement.value_counts().to_dict(),
        "prior_vs_last_original": reliable.prior_vs_last_original.value_counts().to_dict(),
    }
    path = Path("outputs/broad03/annual.parquet")
    if path.exists():
        table = duckdb.sql(
            f"select code,fiscal,NETPROFIT,NETCASH_OPERATE from '{path}'"
        ).df()
        results = {}
        for kind, offset in (("current", 0), ("prior", 1)):
            merged = reliable.assign(ref_year=reliable.fiscal_year - offset).merge(
                table,
                left_on=["code", "ref_year"],
                right_on=["code", "fiscal"],
                how="left",
                validate="many_to_one",
            )
            for field, sym in (("profit", "NETPROFIT"), ("cfo", "NETCASH_OPERATE")):
                inp, ref = merged[kind + "_" + field], merged[sym]
                valid = ref.notna()
                results[kind + "_" + field] = {
                    "available": int(valid.sum()),
                    "agree_within_two_fen": int(
                        (valid & (inp - ref).abs().le(0.02)).sum()
                    ),
                    "opposite_same_absolute": int(
                        (valid & (inp * ref < 0) & (inp + ref).abs().le(0.02)).sum()
                    ),
                }
        summary["latest_vendor_retrospective_only"] = results
    (RESULT.parent / "filings-checks.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2) + "\n"
    )


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("action", choices=["grab", "fallback", "read", "replay", "audit"])
    ap.add_argument("--workers", type=int, default=6)
    ap.add_argument("--force", action="store_true")
    ap.add_argument(
        "--locator-dir",
        type=Path,
        default=LOCATOR,
        help="optional directory of dated cpd announcement indexes",
    )
    ap.add_argument("--cache-dir", type=Path, default=CACHE)
    ap.add_argument(
        "--limit", type=int, default=0, help="optional smoke-test limit for replay"
    )
    args = ap.parse_args()
    LOCATOR, CACHE = args.locator_dir, args.cache_dir
    if args.action == "grab":
        grab(args.workers)
    elif args.action == "fallback":
        fallback(args.workers)
    elif args.action == "replay":
        replay(args.workers, args.limit)
    elif args.action == "audit":
        audit()
    else:
        read_all(args.workers, args.force)
