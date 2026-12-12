"""Browse the branch research register and inspect the E/P ledger without writing to it."""
import argparse
import csv
import sys
from datetime import date
from itertools import chain
from pathlib import Path

from . import hypothesis_daily, research_catalog

ROOT = Path(__file__).resolve().parents[1]
REGISTER = ROOT / "research" / "studies.csv"
EVIDENCE = ROOT / "research" / "hypotheses" / "evidence.csv"


def select(rows, query):
    terms = query.casefold().split()
    matches = []
    for row in rows:
        searchable = " ".join(row.values()).casefold()
        if all(term in searchable for term in terms):
            matches.append(row)
    return matches


def display(rows, query):
    matches = select(rows, query)
    if not matches:
        print("没有符合条件的研究。")
    elif len(matches) == 1:
        for field, value in matches[0].items():
            print(f"{field}  {value}")
    else:
        for row in matches:
            print(f"{row['编号']:<12} {row['策略线']} · {row['阶段']} · {row['研究']}（{row['周期']}）")
        print(f"共 {len(matches)} 项")


def display_evidence(study_id, cutoff, clock):
    visible = []
    with EVIDENCE.open(encoding="utf-8", newline="") as source:
        for row in chain(csv.DictReader(source), hypothesis_daily.evidence_rows(hypothesis_daily.history())):
            if row["study_id"] != study_id:
                continue
            published = date.fromisoformat(row["public_on"]) if row["public_on"] else None
            recorded = date.fromisoformat(row["recorded_on"])
            known = published if clock == "public" else max(recorded, published or recorded)
            if known is not None and (cutoff is None or known <= cutoff):
                visible.append((known, row["public_on"], row))
    print(f"{study_id} · {clock} · {cutoff or '全部日期'} · {len(visible)} 条证据")
    for _, _, row in sorted(visible, key=lambda item: item[:2]):
        dates = f"公开 {row['public_on']}" if row["public_on"] else "公开日未登记"
        if clock == "observed":
            dates += f" · 收录 {row['recorded_on']}"
        print(f"{dates} · {row['step']} · {row['finding']}\n  {row['source']}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--search", metavar="关键词", help="按全部关键词筛选，输入编号可查看单项")
    directions = research_catalog.catalog()["directions"]
    group.add_argument("--direction", type=str.upper, choices=directions, help="按长期方向查询关联研究")
    group.add_argument("--ep-status", action="store_true", help="只读核验当前正式 E/P 账本")
    group.add_argument("--evidence", metavar="编号", help="按研究编号列出原始证据")
    parser.add_argument("--as-of", type=date.fromisoformat, metavar="YYYY-MM-DD", help="证据截止日，包含当日")
    parser.add_argument("--clock", choices=("observed", "public"), help="按实际收录或来源公开日期查询证据，默认 observed")
    args = parser.parse_args()
    if (args.as_of or args.clock) and args.evidence is None:
        parser.error("--as-of 和 --clock 用于 --evidence 查询")
    if args.ep_status:
        ledger = ROOT / "datasets" / "ep_forward" / "ledger.sqlite3"
        if not ledger.is_file():
            parser.exit(1, "当前工作区缺少已登记账本。最近一次人工核验见 research/studies.csv。\n")
        from experiments.ep_forward_ledger import status

        result = status(ledger)
        for key, label in (("last_signal", "最近信号"), ("last_settlement", "最近结算"),
                           ("sealed_signals", "封存信号数"), ("settled_sessions", "结算日数")):
            value = result[key]
            print(f"{label}  {value if value is not None else '暂无'}")
        return
    with REGISTER.open(encoding="utf-8", newline="") as source:
        rows = hypothesis_daily.register_view(list(csv.DictReader(source)), hypothesis_daily.history())
    if args.evidence is not None:
        study_id = args.evidence.upper()
        if not any(row["编号"] == study_id for row in rows):
            parser.error(f"台账中没有研究编号 {study_id}")
        display_evidence(study_id, args.as_of, args.clock or "observed")
        return
    if args.direction:
        route = directions[args.direction]
        print(f"{args.direction} · {route['title']}  research/{route['page']}")
        print(f"先导报告  research/{route['pilot']}")
        display([r for r in rows if r["编号"] in route["studies"]], "")
        return
    display(rows, args.search or "")
    if args.search is None and sys.stdin.isatty():
        while True:
            try:
                query = input("\n输入编号或关键词（空格叠加筛选，直接回车退出） › ").strip()
            except EOFError:
                return
            if not query:
                return
            display(rows, query)


if __name__ == "__main__":
    main()
