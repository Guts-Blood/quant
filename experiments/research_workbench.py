"""Browse the branch research register and inspect the E/P ledger without writing to it."""
import argparse
import csv
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REGISTER = ROOT / "research" / "studies.csv"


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


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--search", metavar="关键词", help="按全部关键词筛选，输入编号可查看单项")
    group.add_argument("--ep-status", action="store_true", help="只读核验当前正式 E/P 账本")
    args = parser.parse_args()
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
        rows = list(csv.DictReader(source))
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
