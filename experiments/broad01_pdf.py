"""Transcribe unambiguous three-year earnings tables without querying any subsequent vendor value."""

import re

from .broad01_earnings import NUM

LABEL = re.compile("归属于(?:上市公司|母公司|公司|本公司|本行)股东的?净利润")
UNIT = re.compile(
    r"单位[：:]?(?:人民币)?(?:[（(]人民币[）)])?(百万元|千元|万元|亿元|元)"
)
UNITS = {"元": 1, "千元": 1000, "万元": 10000, "百万元": 1000000, "亿元": 100000000}


def transcribe(text, year):
    lines = text.replace("，", ",").splitlines()
    compact = [re.sub(r"\s+", "", l) for l in lines]
    chinese = [re.sub(r"[^\u3400-\u9fff]", "", l) for l in lines]
    tokens = [NUM.findall(l) for l in lines]
    candidates = []
    for j, values in enumerate(tokens):
        if len(values) not in (4, 6):
            continue
        # Join only label fragments adjacent to this one numeric row; avoid borrowing the next table row.
        before = []
        for i in range(j - 1, max(-1, j - 4), -1):
            if len(tokens[i]) >= 2:
                break
            before.insert(0, chinese[i])
        after = []
        for i in range(j + 1, min(j + 4, len(lines))):
            if len(tokens[i]) >= 2:
                break
            after.append(chinese[i])
        field = "".join(before) + chinese[j] + "".join(after)
        if not LABEL.search(field):
            continue
        header = "".join(compact[max(0, j - 48) : j])
        if not re.search(
            rf"{year}年?.{{0,150}}{year - 1}年?.{{0,150}}{year - 2}", header
        ):
            continue
        units = UNIT.findall("".join(compact[max(0, j - 78) : j + 1]))
        if not units:
            continue
        scale = UNITS[units[-1]]
        if len(values) == 4:
            y1, y2, pct = 1, 3, 2
        else:
            keys = [
                line
                for line in compact[max(0, j - 26) : j]
                if "调整前" in line and "调整后" in line
            ]
            if not keys:
                continue
            before_first = keys[-1].find("调整前") < keys[-1].find("调整后")
            y1, y2, pct = 1 + int(before_first), 4 + int(before_first), 3
        if any(values[k].endswith(("%", "％")) for k in [0, y1, y2]):
            continue
        vals = [
            float(v.replace(",", "").replace("−", "-").replace("－", "-").rstrip("%％"))
            for v in values
        ]
        if vals[y1] == 0:
            continue
        computed = 100 * (vals[0] - vals[y1]) / abs(vals[y1])
        if abs(vals[pct] - computed) > max(0.06, abs(computed) * 0.0005):
            continue
        candidates.append(([vals[k] * scale for k in [0, y1, y2]], j + 1))
    # Ambiguous text/figures (e.g. a neighboring nonrecurring item row) are never auto-selected.
    if len({tuple(r[0]) for r in candidates}) == 1:
        return candidates[0]
    return None
