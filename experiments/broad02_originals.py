"""Validate annual operating-margin inputs against timestamped issuer annual-report PDFs."""

import argparse
import hashlib
import json
import re
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import urlencode

import pandas as pd

ANNOUNCEMENTS = "https://np-anotice-stock.eastmoney.com/api/security/ann"


def cached(url, path):
    if not path.exists():
        tmp = path.with_suffix(".tmp")
        subprocess.run(
            ["curl", "-fsSL", "--max-time", "40", "--retry", "2", url, "-o", str(tmp)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            check=True,
        )
        tmp.replace(path)
    return path


def paired_values(lines, keys, v0, v1):
    for i, line in enumerate(lines):
        compact = re.sub(r"\s+", "", line)
        if not any(k in compact for k in keys):
            continue
        nearby = (
            " ".join(lines[i : i + 2])
            .replace("，", ",")
            .replace("－", "-")
            .replace("−", "-")
        )
        numbers = [
            token.replace(",", "")
            for token in re.findall(r"(?<![\d.])-?\d[\d,]*(?:\.\d+)?(?![\d.])", nearby)
        ]
        for scale in (1, 1000, 10000, 1e6):
            if min(abs(v0), abs(v1)) / scale < 100:
                continue
            for offset, value in enumerate(numbers):
                digits = len(value.partition(".")[2])
                if abs(float(value) - v0 / scale) > 0.50001 * 10**-digits:
                    continue
                for subsequent in numbers[offset + 1 :]:
                    digits = len(subsequent.partition(".")[2])
                    if abs(float(subsequent) - v1 / scale) <= 0.50001 * 10**-digits:
                        return True
    return False


def check_one(r, cache):
    code, year, day = r.code, r.year, pd.Timestamp(r.notice)
    ans = {
        "date": str(r.date)[:10],
        "code": code,
        "name": r.name,
        "year": year,
        "verified": False,
    }
    try:
        url = (
            ANNOUNCEMENTS
            + "?"
            + urlencode(
                {
                    "sr": -1,
                    "page_size": 100,
                    "page_index": 1,
                    "ann_type": "A",
                    "stock_list": code,
                    "begin_time": (day - pd.Timedelta(days=4)).date(),
                    "end_time": (day + pd.Timedelta(days=3)).date(),
                }
            )
        )
        index = json.loads(
            cached(url, cache / f"index-{code}-{year}.json").read_bytes()
        )["data"]["list"]
        found = [
            x
            for x in index
            if str(year) in x["title"]
            and any(
                c.get("column_name") == "年度报告全文" for c in x.get("columns", [])
            )
            and not any(
                term in x["title"]
                for term in ("摘要", "英文", "修订", "更正", "更新", "取消", "补充后")
            )
        ]
        found.sort(key=lambda x: x.get("display_time") or x["notice_date"])
        if not found:
            ans["status"] = "archive_not_found"
            return ans
        ann = found[0]
        art = ann["art_code"]
        original = f"https://pdf.dfcfw.com/pdf/H2_{art}_1.pdf"
        stamp = ann.get("display_time") or ann["notice_date"]
        ans.update(art=art, title=ann["title"], display=stamp, original=original)
        if stamp[:10] >= str(r.date)[:10]:
            ans["status"] = "unavailable_by_signal"
            return ans
        pdf = cached(original, cache / f"{art}.pdf")
        ans["sha256"] = hashlib.sha256(pdf.read_bytes()).hexdigest()
        txt = cache / f"{art}.txt"
        if not txt.exists():
            subprocess.run(
                ["pdftotext", "-layout", str(pdf), str(txt)],
                timeout=30,
                stderr=subprocess.PIPE,
                check=True,
            )
        lines = txt.read_text(errors="replace").splitlines()
        # Four vendor numbers must be present on their own labelled statement rows.
        # Inspect the consolidated-income section, not individual-issuer statements.
        starts = [
            i
            for i, line in enumerate(lines)
            if re.fullmatch(r"[0-9二三四五、，,\.．\s（）()]*合并利润表\s*", line)
        ]
        approved = False
        for i in starts:
            section = lines[i : i + 225]
            for j, line in enumerate(section[1:], 1):
                if re.fullmatch(
                    r"[0-9二三四五六、，,\.．\s（）()]*(母公司利润表|合并现金流量表)\s*",
                    line,
                ):
                    section = section[:j]
                    break
            if paired_values(
                section, ["营业总收入", "一、营业收入"], r.revenue, r.revenue_prev
            ) and paired_values(section, ["营业利润"], r.profit, r.profit_prev):
                approved = True
                break
        ans.update(
            verified=approved,
            status="verified" if approved else "tables_or_numbers_not_matched",
        )
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as ex:
        ans["status"] = type(ex).__name__
    return ans


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("selection", type=Path)
    parser.add_argument("cache", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    args.cache.mkdir(parents=True, exist_ok=True)
    data = pd.read_csv(args.selection, dtype={"code": str})
    with ThreadPoolExecutor(max_workers=10) as pool:
        records = list(
            pool.map(
                lambda row: check_one(row, args.cache), data.itertuples(index=False)
            )
        )
    out = pd.DataFrame(records)
    out.to_csv(args.output, index=False)
    print(out.groupby(["year", "status"]).size().to_string())


if __name__ == "__main__":
    main()
