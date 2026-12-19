"""Private, offline 20-session editorial comparison. See research/hypotheses/daily/trial.md."""
import argparse
import hashlib
import re
import tomllib
from datetime import UTC, date, datetime, time, timedelta
from statistics import median
from zoneinfo import ZoneInfo

from .daily_brief import instant
from .hypothesis_daily import ROOT, SHANGHAI, encoded, read, write

OUT = ROOT / "outputs/daily-trial"
CONFIG = ROOT / "configs/daily-radar.toml"
NY = ZoneInfo("America/New_York")
ARMS = ("A", "B", "C")


def now():
    return datetime.now(UTC)


def require(condition, message):
    if not condition:
        raise ValueError(message)


def key(value):
    require(isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,79}", value),
            "编号只允许字母、数字、短线和下划线")
    return value


def text(value):
    require(isinstance(value, str) and value.strip(), "文本不能为空")
    return value


def save(path, record):
    try:
        write(path, encoded(record), exclusive=True)
    except FileExistsError:
        raise ValueError("已封存，不可覆盖") from None
    return {"saved": str(path.relative_to(OUT))}


def register(plan):
    trial = key(plan["id"])
    start = day = date.fromisoformat(plan["first_session"])
    limit = plan["budget_minutes"]
    require(type(limit) is int and 0 < limit <= 180, "每组预算须为 1–180 分钟")
    raw = CONFIG.read_bytes()
    closed = tomllib.loads(raw.decode())["closed"]
    sessions = {}
    while len(sessions) < 20:
        require(str(day.year) in closed, f"缺少 {day.year} 休市表")
        if day.weekday() < 5 and day.strftime("%m-%d") not in closed[str(day.year)]:
            cutoff = datetime.combine(day + timedelta(days=1), time(8, 30), SHANGHAI)
            sessions[str(day)] = dict(freeze_before=datetime.combine(day, time(), NY).isoformat(),
                                      cutoff=cutoff.isoformat(),
                                      close=(cutoff + timedelta(minutes=limit)).isoformat())
        day += timedelta(days=1)
    stamp = now()
    require(str(start) in sessions and stamp < instant(sessions[str(start)]["freeze_before"]),
            "须在首个美股交易日纽约零点前登记")
    return save(OUT / trial / "plan.json",
                dict(id=trial, rule=text(plan["rule"]), seed=text(plan["seed"]),
                     budget_minutes=limit, sessions=sessions, registered_at=stamp.isoformat(),
                     calendar_sha256=hashlib.sha256(raw).hexdigest()))


def context(trial, day):
    root = OUT / key(trial)
    plan = read(root / "plan.json")
    require(day in plan["sessions"], "不在锁定的 20 个交易日内")
    return root / day, plan, plan["sessions"][day]


def freeze(trial, day, events):
    folder, plan, window = context(trial, day)
    require(isinstance(events, list), "分母须为列表，无候选请填 []")
    ids = set()
    for row in events:
        event = key(row["id"])
        require(event not in ids and row["kind"] in ("calendar", "due"), "编号重复或类型有误")
        ids.add(event)
        text(row["question"])
        text(row["benchmark"])
        require(row["conflict"] is None or type(row["conflict"]) is bool, "冲突须为 true/false/null")
    for path in folder.parent.glob("*/pool.json"):
        require(ids.isdisjoint(r["id"] for r in read(path)["events"]), "同一事件不能重复计分")
    controls = [r["id"] for r in events if r["conflict"] is False]
    salt = plan["seed"] + "|" + day + "|"
    sample = min(controls, key=lambda k: hashlib.sha256((salt + k).encode()).digest(), default=None)
    stamp = now()
    require(instant(plan["registered_at"]) <= stamp < instant(window["freeze_before"]), "仅可在交易日纽约零点前冻结分母")
    return save(folder / "pool.json", dict(frozen_at=stamp.isoformat(), events=events, sample=sample))


def brief(trial, day, arm):
    folder, plan, window = context(trial, day)
    require(arm in ARMS, "未知组别")
    pool = read(folder / "pool.json")
    fields = ["id", "kind", "question"]
    if arm != "A":
        fields.append("benchmark")
    if arm == "C":
        fields.append("conflict")
    rows = [{k: r[k] for k in fields} for r in pool["events"] if arm != "A" or r["kind"] == "due"]
    result = dict(day=day, arm=arm, budget_minutes=plan["budget_minutes"], events=rows, **window)
    if arm == "C":
        result["audit_sample"] = pool["sample"]
        rows.sort(key=lambda r: (r["conflict"] is not True, r["id"] != pool["sample"]))
    return result


def proof(evidence, end):
    text(evidence["fact"])
    require(text(evidence["url"]).startswith(("https://", "http://"))
            and re.fullmatch("[0-9a-f]{64}", evidence["sha256"]), "原件链接或指纹无效")
    captured = instant(evidence["captured_at"])
    require(instant(evidence["public_at"]) <= captured <= end, "公开或采集时刻越界")
    return captured


def seal(trial, day, arm, draft):
    folder, plan, window = context(trial, day)
    require(arm in ARMS and draft["arm"] == arm and draft["day"] == day, "稿件日期或组别不符")
    pool = read(folder / "pool.json")
    cutoff = instant(window["cutoff"])
    research, reading = draft["research_minutes"], draft["reading_minutes"]
    require(all(type(x) is int and x >= 0 for x in (research, reading))
            and 0 < research + reading <= plan["budget_minutes"], "用时须为非负整数且合计不超预算")
    rows = draft["rows"]
    expected = {r["id"] for r in pool["events"]}
    require(isinstance(rows, list) and len(rows) == len(expected) and {r["id"] for r in rows} == expected, "须逐一列出全部候选")
    conflicts = {r["id"] for r in pool["events"] if r["conflict"] is True}
    attempted = set()
    published = 0
    for row in rows:
        text(row["reason"])
        state = row["status"]
        require(state in ("reported", "checked", "skipped", "missing"), "未知查证状态")
        if state != "skipped":
            attempted.add(row["id"])
        if state in ("reported", "checked"):
            require(proof(row["evidence"], cutoff) >= instant(pool["frozen_at"]), "分母冻结前已采集")
        else:
            require(row.get("evidence") is None, "未查或缺失不得登记有效证据")
        if state == "reported":
            published += 1
            require(type(row.get("call")) is bool, "入选须给出二元判断")
        else:
            require(row.get("call") is None, "舍弃项不能登记预测")
        if arm == "C" and row["id"] == pool["sample"]:
            require(state != "skipped", "C 组须尝试核查抽中项")
    if arm == "C" and attempted - conflicts - {pool["sample"]}:
        require(conflicts <= attempted, "C 组扩大抽查前，须优先尝试核查冲突项")
    require(published <= 3 and (not published or reading > 0), "最多三条，有入选须记录阅读时间")
    stamp = now()
    require(cutoff <= stamp < instant(window["close"]), "只在本期封存窗内收件，过时不补")
    return save(folder / f"{arm}.json", dict(arm=arm, day=day, sealed_at=stamp.isoformat(),
                research_minutes=research, reading_minutes=reading, rows=rows, cutoff=window["cutoff"]))


def resolve(trial, day, event, fact):
    folder, _, window = context(trial, day)
    pool = read(folder / "pool.json")
    events = {r["id"]: r for r in pool["events"]}
    require(key(event) in events, "未登记事件")
    require(set(fact) == {"id", "material", "actual", "proof"} and fact["id"] == event,
            "仅提交该事件的独立裁决")
    require(type(fact["material"]) is bool and type(fact["actual"]) is bool, "须给出两项二元裁决")
    stamp = now()
    require(stamp >= instant(window["close"]), "本期尚未封窗")
    captured = proof(fact["proof"], stamp)
    published = instant(fact["proof"]["public_at"])
    require(captured >= instant(window["close"]), "裁决须在封窗后独立取证")
    if events[event]["kind"] == "calendar" and fact["material"]:
        require(published > instant(pool["frozen_at"]), "冻结前已公布，不能算新发现")
    require(published <= instant(window["cutoff"]) or not fact["material"],
            "截止后才公开的结果不能计作当天应报事实")
    return save(folder / "judgments" / (event + ".json"), dict(**fact, resolved_at=stamp.isoformat()))


def summarize(days, ledger, judgments):
    total = {k: 0 for k in ("sessions", "research_minutes", "reading_minutes")}
    for doc in days:
        total["sessions"] += 1
        for k in ("research_minutes", "reading_minutes"):
            total[k] += doc[k]
    minutes = total["research_minutes"] + total["reading_minutes"]
    for state in ("reported", "checked", "skipped", "missing"):
        total[state] = sum(r["status"] == state for r in ledger.values())
    observed = ledger.keys() & judgments.keys()
    material = {k for k in observed if judgments[k]["material"]}
    alerts = {k for k in observed if ledger[k]["status"] == "reported"}
    useful = sum(ledger[k]["call"] == judgments[k]["actual"] for k in alerts & material)
    total.update(candidates=len(ledger), pending=len(ledger) - len(observed), judged=len(observed),
                 material=len(material), missed=len(material - alerts), false_alert=len(alerts - material),
                 wrong=len(alerts & material) - useful, useful=useful,
                 useful_per_hour=60 * useful / minutes if minutes and observed else None)
    return total


def compare(before, after, judgments):
    paired = before.keys() & after.keys()
    material = {k for k in paired if k in judgments and judgments[k]["material"]}
    lead = []
    corrected = spoiled = only_old = only_new = different = 0
    for k in sorted(material):
        a, b = before[k], after[k]
        old, new = a.get("evidence"), b.get("evidence")
        if old and new and old["sha256"] != new["sha256"]:
            different += 1
        elif old and new:
            diff = instant(old["captured_at"]) - instant(new["captured_at"])
            lead.append(diff.total_seconds() / 60)
        only_old += bool(old and not new)
        only_new += bool(new and not old)
        if a["status"] == b["status"] == "reported" and a["call"] != b["call"]:
            corrected += b["call"] == judgments[k]["actual"]
            spoiled += a["call"] == judgments[k]["actual"]
    both_reported = sum(before[k]["status"] == after[k]["status"] == "reported" for k in material)
    return dict(paired=len(paired), material=len(material), both_captured=len(lead), both_reported=both_reported,
                different_version=different, first_capture_lead_minutes=median(lead) if lead else None,
                earlier=sum(x > 0 for x in lead), later=sum(x < 0 for x in lead),
                only_before=only_old, only_after=only_new, corrected=corrected, spoiled=spoiled)


def score(trial):
    root = OUT / key(trial)
    windows = read(root / "plan.json")["sessions"]
    require(now() >= max(instant(w["close"]) for w in windows.values()), "20 期尚未全部封窗")
    days = {a: [] for a in ARMS}
    ledger = {a: {} for a in ARMS}
    judgments, candidates, unfrozen, empty, sample = {}, set(), [], [], set()
    for day in windows:
        folder = root / day
        if not (folder / "pool.json").exists():
            unfrozen.append(day)
            continue
        frozen = read(folder / "pool.json")
        if frozen["sample"]:
            sample.add(frozen["sample"])
        pool = frozen["events"]
        if not pool:
            empty.append(day)
        for row in pool:
            k = row["id"]
            require(k not in candidates, "发现跨期重复事件")
            candidates.add(k)
            fact = folder / "judgments" / (k + ".json")
            if fact.exists():
                judgments[k] = read(fact)
        for arm in ARMS:
            path = folder / f"{arm}.json"
            if path.exists():
                doc = read(path)
                days[arm].append(doc)
                ledger[arm].update({r["id"]: r for r in doc["rows"]})
    complete = not unfrozen and not (candidates - judgments.keys()) and all(len(d) == 20 for d in days.values())
    arms = {}
    for a in ARMS:
        arms[a] = summarize(days[a], ledger[a], judgments)
        if not complete:
            arms[a]["useful_per_hour"] = None
        arms[a]["missing_sessions"] = len(windows) - len(unfrozen) - len(days[a])
        arms[a]["unsubmitted_events"] = len(candidates - ledger[a].keys())
        verified = arms[a]["reported"] + arms[a]["checked"]
        arms[a]["evidence_coverage"] = verified / len(candidates) if candidates else None
    pairs = {a + "_to_" + b: compare(ledger[a], ledger[b], judgments) for a, b in zip(ARMS, ARMS[1:])}
    return dict(complete=complete, sessions=len(windows), unfrozen=unfrozen, empty=empty, candidates=len(candidates),
                pending=sorted(candidates - judgments.keys()), arms=arms, pairs=pairs,
                random_audit=dict(drawn=len(sample), judged=len(sample & judgments.keys()),
                                  material=sum(judgments[k]["material"] for k in sample & judgments.keys())))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    cmds = parser.add_subparsers(required=True)
    for action, args in [(register, "file"), (freeze, "trial day file"), (brief, "trial day arm"),
                         (seal, "trial day arm file"), (resolve, "trial day event file"), (score, "trial")]:
        sub = cmds.add_parser(action.__name__)
        sub.set_defaults(run=action, fields=args.split())
        for arg in args.split():
            sub.add_argument(arg)
    args = parser.parse_args()
    try:
        result = args.run(*(read(args.file) if k == "file" else getattr(args, k) for k in args.fields))
    except (OSError, KeyError, TypeError, ValueError) as exc:
        parser.error(str(exc))
    print(encoded(result), end="")


if __name__ == "__main__":
    main()
