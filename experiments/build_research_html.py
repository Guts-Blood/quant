"""Refresh the embedded register and offline source documents in the research frontend."""
import csv
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PAGE = ROOT / "research/workbench.html"
START = '<script type="application/json" id="dataset">'


def main():
    with (ROOT / "research/studies.csv").open(encoding="utf-8", newline="") as source:
        rows = list(csv.DictReader(source))
    paths = sorted({r["依据（仓库相对路径）"] for r in rows})
    docs = {path: (ROOT / path).read_text(encoding="utf-8") for path in paths}
    data = json.dumps({"rows": rows, "docs": docs}, ensure_ascii=False).replace("<", r"\u003c")
    page = PAGE.read_text(encoding="utf-8")
    before, rest = page.split(START)
    _, after = rest.split("</script>", 1)
    updated = before + START + data + "</script>" + after
    if updated != page:
        PAGE.write_text(updated, encoding="utf-8")


if __name__ == "__main__":
    main()
