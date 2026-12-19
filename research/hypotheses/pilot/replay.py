"""复算四组公开历史样本。仅读本地输入，表中金额和来源详见 README。"""
import csv
import hashlib
import json
import re
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from statistics import mean, median

HERE = Path(__file__).resolve().parent
RESEARCH = HERE.parents[1]
PLAN = json.loads((HERE / "protocol.json").read_bytes())
SH = timezone(timedelta(hours=8))


def read(path):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        return list(csv.DictReader(stream))


def check(path, digest):
    if hashlib.sha256(path.read_bytes().replace(b"\r\n", b"\n")).hexdigest() != digest:
        raise ValueError(f"输入版本变化，请核对 {path}")


def sh(text):
    stamp = datetime.fromisoformat(text)
    assert stamp.tzinfo is not None
    return stamp.astimezone(SH)


def daily():
    reports = {}
    names = re.compile(r"博通|甲骨文|美光|捷普|Broadcom|Oracle|Micron|Jabil|\b(?:AVGO|ORCL|MU|JBL)\b", re.I)
    for day, ref in sorted(PLAN["reports"].items()):
        path = HERE.parent / "daily" / day
        for ext in ("md", "json"):
            check(path.with_suffix("." + ext), ref[ext + "_sha256"])
        assert not names.search(path.with_suffix(".md").read_text(encoding="utf-8"))
        r = json.loads(path.with_suffix(".json").read_bytes())
        reports[day] = r
        assert day == r["day"] and sh(r["cutoff"]) <= sh(r["captured_at"]) <= sh(r["sealed_at"]) <= sh(PLAN["asof"])
        assert all(sh(item["public_at"]) <= sh(r["cutoff"]) for item in r["evidence"].values())
        assert all(set(item["refs"]) <= r["evidence"].keys() for item in r["new"] + r["reviews"])
        print(day, sh(r["cutoff"]).strftime("%H:%M:%S"), *(len(r[k]) for k in ("new", "reviews", "evidence")))
    cards = [item for r in reports.values() for item in r["new"]]
    reviews = [item for r in reports.values() for item in r["reviews"]]
    ended = {item["id"] for item in reviews if not item["review_on"]}
    print("新增、复核、证据条数", len(cards), len(reviews), sum(len(r["evidence"]) for r in reports.values()))
    print("未结项科技卡", sum(c["route"] == "科技新闻" and c["id"] not in ended for c in cards))
    print("已结项", sorted(ended))
    quote = reports["2026-12-18"]["evidence"]["csi-relative-2026-12-17"]["recent_closes_500_300"]
    window = next(c["audit"]["window"] for c in reviews if c["id"].startswith("CSI-") and not c["review_on"])
    assert len(window) == 6 and window[0] == "2026-12-10" and window[-1] == "2026-12-17"
    a, b = quote[window[0]]
    print("相对回报，百分点", [round(100 * (quote[d][0] / a - quote[d][1] / b), 4) for d in window])
    g = next(c["audit"] for c in reviews if c["id"].startswith("GOLD-") and not c["review_on"])
    rate = g["real10_pct"]["2026-12-16"]
    print("黄金", rate, g["close_usd"]["2026-12-16"], "未触发" if rate < 2.86 else "已触发")
    for item in read(HERE / "events.csv"):
        released = sh(PLAN["reaction"]["sources"][item["ticker"]]["release_est"])
        assert sh(item["published"]) <= sh(item["modified"]) < released <= sh(item["accepted"])
        first = next(d for d, r in reports.items() if released <= sh(r["cutoff"]))
        delta = 100 * (float(item["revenue_bn"]) / float(item["expected_bn"]) - 1)
        print(item["ticker"], "事前值", item["expected_bn"], "最早可列期次", first, f"{delta:+.2f}%")
    reaction(reports)
    return next(c["audit"]["history_2025"] for c in reports["2026-12-19"]["reviews"] if c["id"].startswith("CF-"))


def reaction(reports):
    cfg = PLAN["reaction"]
    # 2026 年 12 月为美国东部标准时间。仅用当期 Nasdaq 有记录的常规交易日。
    sessions = {d: sh(d + "T09:30:00-05:00") for d in sorted(cfg["us_sessions"])}
    prices = {(r["ticker"], r["session_us"]): r for r in read(HERE / "reaction.csv")}

    def first_open(t):
        return next(d for d, stamp in sessions.items() if stamp > t)

    def full_day(row, prefix=""):
        gap = float(row[prefix + "gap_pct"])
        intraday = float(row[prefix + "intraday_pct"])
        return gap + intraday + gap * intraday / 100

    print("发稿后首日、跳空%、全天%、全天对 QQQ 差值、早报后首日、日内%、QQQ 日内%、差值")
    for ticker, record in cfg["sources"].items():
        if ticker == "QQQ":
            continue
        released = sh(record["release_est"])
        issue = next(r for r in reports.values() if released <= sh(r["cutoff"]))
        first, after = first_open(released), first_open(sh(issue["sealed_at"]))
        r, s = prices[ticker, first], prices[ticker, after]
        stock, index = float(s["intraday_pct"]), float(s["qqq_intraday_pct"])
        print(ticker, first, f'{float(r["gap_pct"]):+.2f}', f"{full_day(r):+.2f}",
              f'{full_day(r)-full_day(r, "qqq_"):+.2f}', after, f"{stock:+.2f}", f"{index:+.2f}", f"{stock-index:+.2f}")


def peers():
    cfg = PLAN["quarter_pairs"]
    rows = read(HERE / "quarters.csv")
    nv, amd = ([r for r in rows if r["ticker"] == ticker] for ticker in ("NVDA", "AMD"))
    for company in (nv, amd):
        for r in company:
            r["rev"] = int(r["rev_m"])
            r["mid"] = int(r["next_mid_m"])
            t = sh(r["accepted_utc"])
            r["cutoff"] = t.replace(hour=8, minute=30, second=0)
            if t >= r["cutoff"]:
                r["cutoff"] += timedelta(days=1)

    def residuals(history):
        return [b["rev"] / a["mid"] - 1 for a, b in zip(history, history[1:])]

    lookback = cfg["lookback"]
    assert len(nv) == len(amd) == 28 and nv[lookback + 1]["period"] == cfg["first_target"] and nv[-1]["period"] == cfg["last_target"]
    errors, delays = [], []
    for i in range(lookback, len(nv) - 1):
        n, a = nv[i], amd[i]
        assert a["cutoff"] < n["cutoff"] < sh(amd[i+1]["accepted_utc"]) < amd[i+1]["cutoff"] < sh(nv[i+1]["accepted_utc"])
        delays.append((sh(nv[i+1]["accepted_utc"]).date() - amd[i+1]["cutoff"].date()).days)
        x, y = (residuals(company[i-lookback:i+1]) for company in (nv, amd))
        # 基线冻结后才读同业披露。评分目标为再下一份英伟达季报。
        m = n["mid"]
        fixed = [n["rev"], 2*n["rev"] - nv[i-1]["rev"], m, m + int(n["next_width_m"]), m*(1+median(x))]
        surprise = amd[i+1]["rev"] / a["mid"] - 1
        updated = [m * (1 + mean(x) + w*(surprise - mean(y))) for w in cfg["peer_weights"]]
        estimates = fixed + [m * (1 + surprise)] + updated
        actual = nv[i+1]["rev"]
        errors.append([100 * abs(f / actual - 1) for f in estimates])
    print("日历日 最短、中位、最长", min(delays), median(delays), max(delays))
    print("季数、持平、趋势、中点、上沿、中位校正、直接映射、均值校正加同业 0/25/50/100%、全额改善季数")
    for group in (errors, errors[:8], errors[8:], errors[:4] + errors[8:]):
        print(len(group), *(f"{mean(col):.2f}" for col in zip(*group)), sum(e[-1] < e[6] for e in group))


def dram():
    def next_day(day):
        return day + timedelta(days=3 if day.weekday() == 4 else 1)

    all_rows = read(HERE / "dram.csv")
    quoted = {date.fromisoformat(r["date"]): r for r in all_rows if r["status"] == "quoted"}
    print("列表、日期、报价", sum(int(r["listings"]) for r in all_rows), len(all_rows), len(quoted))
    pairs = {}
    for d, r in quoted.items():
        after = next_day(d)
        if not r["down"] or after not in quoted or d.month <= 9 < after.month:
            continue
        price, weak = int(r["down"]), int(r["weak"])
        pairs[d] = ([0, weak, price, price * weak], int(quoted[after]["down"]))
    print("样本、实际下跌、各法(答对/报跌/误报) 依次为不跌、弱词、价格、同时满足")
    for days, lag in [(list(pairs), False), ([d for d in pairs if d.month <= 9], False),
                      ([d for d in pairs if d.month > 9], False), ([d for d in pairs if next_day(d) in pairs], True)]:
        actual = [pairs[next_day(d) if lag else d][1] for d in days]
        scores = []
        for pred in zip(*(pairs[d][0] for d in days)):
            tp = sum(p*y for p, y in zip(pred, actual))
            scores.append((sum(p == y for p, y in zip(pred, actual)), sum(pred), sum(pred)-tp))
        print(len(days), sum(actual), *scores)


def cash(history):
    def amounts(row, prefix):
        return tuple(Decimal(row[prefix + key]) for key in ("cfo", "profit"))

    def passes(pair):
        return pair[0] > pair[1] > 0

    cutoff = sh(PLAN["cash"]["asof"]).date().isoformat()
    filings = read(RESEARCH / "cash-value/filings.csv")
    first = {r["code"]: r for r in filings if r["fiscal_year"] == "2024" and r["reliable"] == "True"}
    q3 = read(HERE / "cash.csv")
    assert len(q3) == len(first) == 113 and first.keys() == {r["code"] for r in q3}
    preds = {}
    for r in q3:
        code = r["code"]
        assert first[code]["available_at"][:10] <= first[code]["date"] < cutoff
        assert all(r[key].split("/")[-2] < cutoff for key in ("url", "old_url"))
        if code in history:
            assert r["sha256"] == history[code]["sha256"]
        annual, current, prior = amounts(first[code], "current_"), amounts(r, ""), amounts(r, "prior_")
        seasonal = [now + full - same for now, full, same in zip(current, annual, prior)]
        preds[code] = (passes(annual), passes(current), passes(seasonal), prior == amounts(r, "old_"))
    # 只在此处读取下一年标签。退池公司的年报来自独立补查。
    outcomes = {r["code"]: r for r in filings if r["fiscal_year"] == "2025" and r["reliable"] == "True"}
    for r in read(RESEARCH / "rounds/2026-12-13/followup.csv"):
        if r["year"] == "2025":
            assert r["code"] not in outcomes
            outcomes[r["code"]] = r
    assert first.keys() <= outcomes.keys()
    assert all(outcomes[c].get("notice_date", outcomes[c].get("notice")) > cutoff for c in first)
    print("三季报指纹已收录", len(first.keys() & history.keys()))
    for strict in (True, False):
        rows = [(a, b, s, passes(amounts(outcomes[c], "current_")))
                for c, (a, b, s, ok) in preds.items() if ok or not strict]
        print("样本、上年/前三季/季节法正确数", len(rows), *(sum(r[i] == r[3] for r in rows) for i in range(3)))
        for subset in ((0,), (2,), (0, 2)):
            pick = [r for r in rows if all(r[1] != r[i] for i in subset)]
            print("分歧样本、其中前三季错、等量随机期望", len(pick), sum(r[1] != r[3] for r in pick),
                  round(len(pick) * sum(r[1] != r[3] for r in rows) / len(rows), 2))


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("请用普通 Python 运行，保留输入核验")
    for path, digest in PLAN["inputs"].items():
        check(RESEARCH / path, digest)
    archived = daily()
    peers()
    dram()
    cash(archived)
