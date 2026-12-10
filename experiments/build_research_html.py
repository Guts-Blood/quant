"""Refresh the workbench from the research register and published result tables."""
import csv
from html import escape
import json
from pathlib import Path
import re

from . import hypothesis_daily

ROOT = Path(__file__).resolve().parents[1]
PAGE = ROOT / "research/workbench.html"
START = '<script type="application/json" id="dataset">'

# Source table (identified by its first column) and columns to show in the overview.
TABLES = {
    "value": ("docs/TWO_YEAR_RESEARCH.md", "历史组合", None),
    "quality": ("docs/QUALITY_TWO_YEAR.md", "选股范围", None),
    "risk": ("docs/LOWVOL_STAGE1.md", "组合",
             ["组合", "留出期收益", "留出期回撤", "留出期夏普"]),
    "sue": ("docs/TECH_SUE_PILOT.md", "选型期（2021-07 至 2025-12）",
            ["选型期（2021-07 至 2025-12）", "年化", "最大回撤"]),
    "preann": ("docs/TECH_PREANN_PILOT.md", "选型期（2021-07 至 2025-12）",
               ["选型期（2021-07 至 2025-12）", "年化", "最大回撤"]),
    "scenarios": ("research/evidence.md", "研究", None),
}


def result_table(key, docs):
    path, first_column, columns = TABLES[key]
    lines = iter(docs[path].splitlines())
    for line in lines:
        if line.startswith(f"| {first_column} |"):
            headers = line.strip("|").split("|")
            headers = [cell.strip() for cell in headers]
            if columns is None or all(column in headers for column in columns):
                break
    else:
        raise ValueError(f"Missing table or columns for {key} in {path}")
    positions = [headers.index(col) for col in columns] if columns else range(len(headers))
    heading = "".join(f'<th scope="col">{escape(headers[i])}</th>' for i in positions)
    if not re.fullmatch(r"[|:\s-]+", next(lines, "")):
        raise ValueError(f"Invalid table header for {key} in {path}")
    body = []
    for line in lines:
        if not line.startswith("|"):
            break
        cells = [cell.strip() for cell in line.strip("|").split("|")]
        if len(cells) != len(headers):
            raise ValueError(f"Invalid table row for {key} in {path}: {line}")
        row = "".join(f'<th scope="row">{escape(cells[i])}</th>' if i == 0
                      else f"<td>{escape(cells[i])}</td>" for i in positions)
        body.append(f"<tr>{row}</tr>")
    if not body:
        raise ValueError(f"Empty table for {key} in {path}")
    return (f'<div class="tablewrap"><table><thead><tr>{heading}</tr></thead>'
            f'<tbody>{"".join(body)}</tbody></table></div>')


def main():
    days = hypothesis_daily.history()
    with (ROOT / "research/studies.csv").open(encoding="utf-8", newline="") as source:
        rows = hypothesis_daily.register_view(list(csv.DictReader(source)), days)
    page = PAGE.read_text(encoding="utf-8")
    before, rest = page.split(START)
    _, after = rest.split("</script>", 1)
    paths = {r["依据（仓库相对路径）"] for r in rows}
    paths.update(re.findall(r'data-doc="([^"]+)"', before))
    paths.update(path for path, _, _ in TABLES.values())
    latest_daily = f"research/hypotheses/daily/{days[-1]['day']}.md" if days else None
    if latest_daily:
        paths.add(latest_daily)
    docs = {path: (ROOT / path).read_text(encoding="utf-8") for path in sorted(paths)}
    for key in TABLES:
        start = f"<!-- report-table {key} -->"
        prefix, section = before.split(start)
        _, suffix = section.split("<!-- /report-table -->", 1)
        before = prefix + start + result_table(key, docs) + "<!-- /report-table -->" + suffix
    data = json.dumps({"rows": rows, "docs": docs, "latest_daily": latest_daily}, ensure_ascii=False).replace("<", r"\u003c")
    updated = before + START + data + "</script>" + after
    if updated != page:
        PAGE.write_text(updated, encoding="utf-8")


if __name__ == "__main__":
    main()
