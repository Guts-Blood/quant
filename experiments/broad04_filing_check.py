"""Verify recent signal fields against the companies' original Chinese annual reports."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path
import re
import subprocess
import time
from urllib.parse import urlencode
from urllib.request import urlopen

import duckdb
import pandas as pd

from .broad04_capital import RAW, SHENWAN, build_industries, members

BASE_URL = "https://np-anotice-stock.eastmoney.com/api/security/ann?"
TARGETS = {"汽车零部件", "专用设备", "电网设备", "化学制品", "工业金属"}
CHECK = {"ACCOUNTS_RECE": "应收账款", "INVENTORY": "存货", "FIXED_ASSET": "固定资产", "OPERATE_INCOME": "营业收入"}


def fetch(url, path):
    if path.is_file():
        return path.read_bytes()
    for i in range(3):
        try:
            data = urlopen(url, timeout=30).read()
            path.write_bytes(data)
            return data
        except OSError:
            if i == 2:
                raise
            time.sleep(1 + i)


def published_value(table, label):
    """Extract the first amount (current period) on an explicitly identified consolidated row."""
    header = re.sub(r"\s+", "", "".join(table[:20]))
    unit = re.search(r"单位[:：](?:人民币)?(百万元|万元|千元|元)", header)
    if unit is None:
        return None
    multiplier = {"元": 1, "千元": 1_000, "万元": 10_000, "百万元": 1_000_000}[unit[1]]
    for line in table:
        if re.match(r"^\s*(?:其中[：:]\s*)?" + label + r"\s+", line):
            numbers = re.findall(r"-?[\d,，]+\.\d{2}(?!\d)", line.replace("，", ","))
            if len(numbers) == 2:
                return float(numbers[0].replace(",", "")) * multiplier
    return None


def table_section(lines, heading, next_headings):
    matches = [i for i, l in enumerate(lines) if heading in re.sub(r"\s+", "", l) and len(l.strip()) < 75]
    for i in matches:
        nearby = [re.sub(r"\s+", "", l) for l in lines[i + 1:i + 26]]
        if not any("项目" in l for l in nearby):
            continue
        for j in range(i + 8, min(i + 420, len(lines))):
            if any(h in re.sub(r"\s+", "", lines[j]) for h in next_headings) and len(lines[j].strip()) < 75:
                return lines[i:j]
    return []


def audit(task):
    code, year, vendor = task
    folder = RAW / "filings"
    params = dict(sr=-1, page_size=100, page_index=1, ann_type="A", stock_list=code, f_node=1, s_node=1,
                  begin_time=f"{year+1}-01-01", end_time=f"{year+1}-06-30")
    url = BASE_URL + urlencode(params)
    result = {"code": code, "year": year, "search_url": url}
    try:
        listings = json.loads(fetch(url, folder / f"{code}-{year}-list.json"))["data"]["list"]
        valid = [r for r in listings if any(a["column_name"] == "年度报告全文" for a in r["columns"])
                 and str(year) in r["title"] and not any(t in r["title"] for t in ["英文", "摘要", "取消", "更正", "修订", "更新", "调整"])]
        if not valid:
            return {**result, "status": "original_not_found"}
        ann = min(valid, key=lambda x: (x["notice_date"], x.get("eiTime", ""), x["art_code"]))
        public = ann["notice_date"][:10]
        address = f"https://pdf.dfcfw.com/pdf/H2_{ann['art_code']}_1.pdf"
        path = folder / (ann["art_code"] + ".pdf")
        data = fetch(address, path)
        result.update({"public_date": public, "file": address, "sha256": hashlib.sha256(data).hexdigest()})
        converted = subprocess.run(["pdftotext", "-layout", str(path), "-"], check=True, capture_output=True).stdout.decode("utf-8")
        lines = converted.splitlines()
        balance = table_section(lines, "合并资产负债表", ["母公司资产负债表", "合并利润表"])
        income = table_section(lines, "合并利润表", ["母公司利润表", "合并现金流量表"])
        for field, label in CHECK.items():
            tab = balance if field != "OPERATE_INCOME" else income
            value = published_value(tab, label)
            result[field] = value
            if value is not None and pd.notna(vendor[field]):
                result[field + "_agrees"] = abs(value - vendor[field]) <= 0.011
        result["status"] = "four_original_fields" if all(result.get(k) is not None for k in CHECK) else "partially_readable"
        return result
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as e:
        return {**result, "status": "error", "error": str(e)[:180]}


def main():
    (RAW / "filings").mkdir(exist_ok=True)
    ind = build_industries(SHENWAN)
    roster = members()
    with duckdb.connect() as con:
        balance = con.execute("SELECT * FROM read_parquet(?)", [str(RAW / "GBALANCE.parquet")]).df()
        income = con.execute("SELECT * FROM read_parquet(?)", [str(RAW / "GINCOME.parquet")]).df()
    combined = balance.merge(income[["SECURITY_CODE", "REPORT_DATE", "OPERATE_INCOME"]], on=["SECURITY_CODE", "REPORT_DATE"])
    jobs = []
    for formation in (2022, 2023, 2024, 2025):
        date, codes = roster[formation]
        sub = ind[ind.snapshot_date.le(date)]
        pool = sub[sub.snapshot_date.eq(sub.snapshot_date.max()) & sub.code.isin(codes) & sub.l2_name.isin(TARGETS)]
        year = formation-1
        table = combined[combined.REPORT_DATE.str[:10].eq(f"{year}-12-31")].set_index("SECURITY_CODE")
        for code in pool.code:
            if code in table.index:
                jobs.append((code, year, table.loc[code]))
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(audit, jobs))
    df = pd.DataFrame(results).sort_values(["code", "year"])
    df.to_csv(RAW / "filings-audit.csv", index=False)
    print(df.groupby("status").size().to_string(), flush=True)


if __name__ == "__main__":
    main()
