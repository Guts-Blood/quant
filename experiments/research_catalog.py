"""One source for research routing. Study IDs and frozen evidence stay independent of paths."""

import re
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RESEARCH = ROOT / "research"


def catalog():
    return tomllib.loads((RESEARCH / "directions.toml").read_text(encoding="utf-8"))


def agenda(rows, config):
    """Validate the roadmap against the actual register, preserving editorial priority order."""
    ids = {r["编号"] for r in rows}
    if len(ids) != len(rows) or not set(config["daily_ids"]) <= ids:
        raise ValueError("研究编号重复或跟踪编号无效")
    directions = config["directions"]
    plan = {}
    roadmap = (RESEARCH / "ROADMAP.md").read_text(encoding="utf-8")
    for line in roadmap.splitlines():
        if not line.startswith("| ["):
            continue
        name, state, share, action, gate = [
            s.strip() for s in line.strip("|").split("|")
        ]
        match = re.fullmatch(r"\[([A-Z]+)\]\(([^)]+)\)", name)
        if not match or match[1] not in directions or match[1] in plan:
            raise ValueError(f"路线图方向无效或重复 {name}")
        code = match[1]
        route = directions[code]
        related = set(route["studies"])
        if (
            route["page"] != match[2]
            or not related <= ids
            or route["parent"] not in related
            or len(related) != len(route["studies"])
        ):
            raise ValueError(f"{code} 关联编号或页面不一致")
        if state not in {
            "NOW",
            "NEXT",
            "WATCH",
            "PAUSED",
            "FROZEN",
        } or not re.fullmatch(r"\d+%", share):
            raise ValueError(f"{code} 状态或预算无效")
        for key in ("page", "pilot"):
            if not (RESEARCH / route[key]).is_file():
                raise ValueError(f"{code} 缺少 {key}")
        plan[code] = dict(route, state=state, share=share, action=action, gate=gate)
    if (
        plan.keys() != directions.keys()
        or sum(int(d["share"][:-1]) for d in plan.values()) != 100
    ):
        raise ValueError("路线图方向不齐全或预算合计不为 100%")
    return plan


def homepage(plan, cases):
    lines = ["| 方向 | 顺序 | 本轮任务 |", "|---|---|---|"]
    for code, d in plan.items():
        lines.append(
            f"| [{code} · {d['title']}]({d['page']}) | {d['state']} · {d['share']} | {d['action']} |"
        )
    dates = sorted((v["review_on"], k) for k, v in cases.items() if v["review_on"])
    upcoming = sorted({day for day, _ in dates})[:3]
    rows = [f"{day} · `{key}`" for day, key in dates if day in upcoming]
    lines.extend(["", "**最近复核安排**　" + ("，".join(rows) or "暂无排期")])
    page = (RESEARCH / "README.md").read_text(encoding="utf-8")
    before, rest = page.split("<!-- agenda -->")
    _, after = rest.split("<!-- /agenda -->")
    return (
        before + "<!-- agenda -->\n" + "\n".join(lines) + "\n<!-- /agenda -->" + after
    )
