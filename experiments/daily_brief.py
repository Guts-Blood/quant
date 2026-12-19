"""Point-in-time evidence checks and a short research desk view. No forecast scoring."""
import math
from datetime import date, datetime
from decimal import Decimal

from .hypothesis_sources import SHANGHAI

SLOTS = ("变化", "反例", "核查")
STAGES = {"技术", "签约", "交付", "验收", "计费", "回款", "经营", "指引", "价格", "宏观", "研究"}
BASES = ("共识", "公司指引", "原判断")
DIMENSIONS = ("symbol", "period", "kpi", "unit")


def required(entry, fields):
    for key in fields.split():
        if not isinstance(entry.get(key), str) or not entry[key].strip():
            raise ValueError(f"缺少文本字段 {key}")


def instant(value):
    if not isinstance(value, str) or (when := datetime.fromisoformat(value)).tzinfo is None:
        raise ValueError("时刻须带时区")
    return when


def check_snapshot(snapshot, sealed_at):
    start = instant(snapshot["scan_started_at"])
    end = instant(snapshot["cutoff"])
    if not start <= instant(snapshot["captured_at"]) <= end <= sealed_at:
        raise ValueError("须按扫描、采集、截稿、封存排序")
    if snapshot.get("deadline") and end > instant(snapshot["deadline"]):
        raise ValueError("已超过预设截稿时间")
    if any(str(t.astimezone(SHANGHAI).date()) != snapshot["day"] for t in (start, end)):
        raise ValueError("扫描与截稿必须在日报当天")
    for record in [*snapshot["observations"].values(), *snapshot["calendar"]]:
        capture = instant(record["captured_at"])
        if not start <= capture <= instant(snapshot["captured_at"]):
            raise ValueError("材料采集时间在本轮窗口外")
        if record.get("public_at") is not None:
            if instant(record["public_at"]) > min(start, capture):
                raise ValueError("材料晚于公开信息截止")
        elif not record.get("lead_only"):
            raise ValueError("证据缺少公开时刻")
        for archive in record["archives"]:
            if instant(archive["captured_at"]) > capture:
                raise ValueError("原件归档晚于记录采集时间")


def check_refs(keys, observations):
    if (not isinstance(keys, list) or not set(keys) <= observations.keys()
            or len(keys) != len(set(keys))):
        raise ValueError("引文没有在本轮采集或存在重复")
    if any(observations[k].get("lead_only") for k in keys):
        raise ValueError("索引、摘要及日历只供找线索，请先用 attach 核验原件")


def _number(value):
    if type(value) not in (float, int) or not math.isfinite(value):
        raise ValueError("数值须为有限数字")
    return value


def _dimensions(row):
    required(row, " ".join(DIMENSIONS))
    return tuple(row[k] for k in DIMENSIONS)


def _comparisons(metric, actual_at, days):
    """One latest sealed vintage per basis. Never look up a current forecast page."""
    identity = _dimensions(metric)
    # A later 10-Q or restatement cannot reset the surprise clock.
    for past in days:
        for event in past.get("desk", {}).get("focus", []):
            for earlier in event.get("metrics", []):
                if _dimensions(earlier) == identity and instant(earlier["released_at"]) < actual_at:
                    raise ValueError("已封存的实绩首发时刻不可后移")
    found = {}
    for past in reversed(days):
        for base in past.get("desk", {}).get("baselines", []):
            if _dimensions(base) != identity or base["basis"] in found:
                continue
            obs = past["evidence"][base["ref"]]
            if not instant(obs["public_at"]) <= instant(obs["captured_at"]) <= instant(past["sealed_at"]) < actual_at:
                continue
            found[base["basis"]] = dict(day=past["day"], ref=base["ref"], url=obs["url"],
                                        value=base["value"], captured_at=obs["captured_at"])
    return found


def due_events(days, as_of):
    """Replay only open desk reminders. Hypothesis windows remain independent."""
    pending = {}
    for report in days:
        desk = report.get("desk", {})
        for event in desk.get("focus", []):
            pending[event["event_id"]] = event
        for check in desk.get("followups", []):
            key = check["event_id"]
            if check["check_at"]:
                pending[key] = dict(pending[key], check_at=check["check_at"])
            else:
                del pending[key]
    return {key: item for key, item in pending.items() if instant(item["check_at"]) <= as_of}


def build_desk(desk, snapshot, days, cases, refs, sealed_at):
    """Validate the editorial decisions, deriving the version and comparator receipts."""
    if not isinstance(desk, dict):
        raise ValueError("请用 template 生成含 desk 的编辑稿")
    required(desk, "outside")
    if not all(isinstance(desk.get(k), list) for k in ("focus", "baselines", "skipped")):
        raise ValueError("focus、baselines、skipped 都应为列表")
    if desk.get("minutes") is not None and _number(desk["minutes"]) <= 0:
        raise ValueError("阅读分钟数必须为正，未测量时填 null")
    observations = snapshot["observations"]
    bases = set()
    for base in desk["baselines"]:
        identity = (_dimensions(base), base["basis"])
        if base["basis"] not in BASES or identity in bases:
            raise ValueError("预期来源不明或同口径版本重复")
        bases.add(identity)
        _number(base["value"])
        check_refs([base["ref"]], observations)
        refs.add(base["ref"])

    prior = {}
    for report in days:
        for old in report.get("desk", {}).get("focus", []):
            prior.setdefault(old["event_id"], []).append(old)
    previous_refs = {r for history in prior.values() for old in history for r in old["refs"]}
    slots, events, versions = set(), set(), {}
    for entry in desk["focus"]:
        required(entry, "event_id slot symbol occurred_on stage change prior counter action next_source check_at falsifier")
        slot, key = entry["slot"], entry["event_id"]
        if slot not in SLOTS or slot in slots or key in events:
            raise ValueError("首页每个事件及变化、反例、核查各限一条")
        slots.add(slot)
        events.add(key)
        if entry["stage"] not in STAGES or (entry.get("case_id") and entry["case_id"] not in cases):
            raise ValueError("未知的验证环节或研究编号")
        if instant(entry["check_at"]) <= sealed_at:
            raise ValueError("核验时间须晚于封存")
        if date.fromisoformat(entry["occurred_on"]) > date.fromisoformat(snapshot["day"]):
            raise ValueError("事件尚未发生，请放入日历")
        check_refs(entry["refs"], observations)
        refs.update(entry["refs"])
        old = prior.get(key, [])
        if not set(entry["refs"]) - previous_refs:
            raise ValueError("首页必须引用未在首页用过的核验材料")
        previous_refs.update(entry["refs"])
        if old and (old[-1]["symbol"], old[-1]["occurred_on"]) != (entry["symbol"], entry["occurred_on"]):
            raise ValueError("同一事件不能更换主体或发生日")
        comparisons = []
        metrics = set()
        for metric in entry.get("metrics", []):
            _number(metric["actual"])
            identity = _dimensions(metric)
            if identity in metrics or metric["symbol"] != entry["symbol"] or metric["ref"] not in entry["refs"]:
                raise ValueError("实绩口径重复、主体或引文不一致")
            metrics.add(identity)
            # A later filing must not move the first public release of the actual figure.
            first = instant(metric["released_at"])
            if first > instant(observations[metric["ref"]]["public_at"]):
                raise ValueError("首次披露不能晚于实绩来源")
            comparisons.append(_comparisons(metric, first, days))
        versions[key] = dict(version=len(old) + 1, comparisons=comparisons)

    # A substantive new version itself fulfils the reminder. Otherwise record the
    # result or defer explicitly, including days with no front-page stories.
    due = set(due_events(days, instant(snapshot["scan_started_at"]))) - events
    for check in desk.get("followups", []):
        required(check, "event_id finding")
        key = check["event_id"]
        if key not in due:
            raise ValueError("核查提醒未到期、重复或已有新版本")
        due.remove(key)
        check_refs(check["refs"], observations)
        refs.update(check["refs"])
        if check["check_at"] is None:
            if not set(check["refs"]) - previous_refs:
                raise ValueError("完成核查须附新原件，缺资料时请约下次时间")
        elif instant(check["check_at"]) <= sealed_at:
            raise ValueError("延期核查须指向未来")
    if due:
        raise ValueError("首页事件到期未核查 " + ", ".join(sorted(due)))

    skipped = set()
    for reject in desk["skipped"]:
        required(reject, "reason")
        keys = reject["refs"]
        if not keys or not set(keys) <= observations.keys() - refs - skipped:
            raise ValueError("未采用的候选须存在且不能与引文或其他舍弃记录重复")
        skipped.update(keys)
    return versions


def calendar_changes(calendar, days):
    """Compare only matching dates. Rolling into the horizon is not a new issuer announcement."""
    previous = days[-1].get("calendar", []) if days else []
    old = {(row["date"], row["symbol"]): row for row in previous}
    by_period = {(r["symbol"], r["fiscal_period"]): r for r in previous if r.get("fiscal_period")}
    for row in calendar:
        ref = old.get((row["date"], row["symbol"]))
        if not ref and row.get("fiscal_period"):
            ref = by_period.get((row["symbol"], row["fiscal_period"]))
        row["changes"] = {key: ref.get(key) for key in ("date", "time", "status", "fiscal_period", "eps_forecast", "estimate_count")
                          if ref and ref.get(key) != row.get(key)}


def _metric_line(metric, bases):
    fields = [f"{metric['period']} {metric['kpi']} 实际 {metric['actual']} {metric['unit']}"]
    for basis in BASES:
        if basis not in bases:
            fields.append(f"{basis}缺同口径前值")
            continue
        base = bases[basis]
        delta = Decimal(str(metric["actual"])) - Decimal(str(base["value"]))
        fields.append(f"[{basis} {base['value']}（{base['day']} 封存）]({base['url']})，差 {delta:+f}")
    return " · ".join(fields)


def front(report):
    lines = ["## 今天先看什么", ""]
    entries = sorted(report["desk"]["focus"], key=lambda e: SLOTS.index(e["slot"]))
    if not entries:
        lines.extend([f"本期首页未选入事件。新增 {len(report['new'])} 条，复核 {len(report['reviews'])} 条。", ""])
    for entry in entries:
        info = report["versions"][entry["event_id"]]
        title = f"{entry['symbol']} · {entry['slot']} · {entry['stage']}"
        links = " · ".join(f"[{v['source']}]({v['url']})" for v in (report["evidence"][k] for k in entry["refs"]))
        due = instant(entry["check_at"]).astimezone(SHANGHAI)
        lines.extend([f"### {title}　{entry['change']}", "", f"原判断　{entry['prior']}", ""])
        for metric, bases in zip(entry.get("metrics", []), info["comparisons"], strict=True):
            lines.extend([_metric_line(metric, bases), ""])
        lines.extend([f"最强反证　{entry['counter']}", "", f"今天做什么　{entry['action']}", "",
                      f"下一步　{due:%Y-%m-%d %H:%M} 上海时间查{entry['next_source']}。{entry['falsifier']}", "",
                      f"{entry['occurred_on']} · {entry['event_id']} v{info['version']} · {links}", ""])
    lines.extend(["**名单外排查**　" + report["desk"]["outside"], ""])
    failures = [r["source"] for r in report["coverage"] if r["status"] == "error" or r.get("window_truncated")]
    if failures:
        lines.extend(["**数据缺口**　" + "、".join(failures), ""])
    return lines


def calendar_lines(report):
    calendar = report["calendar"]
    watched = [row for row in calendar if row["watchlist"] or row["status"] == "confirmed" or row["changes"]]
    lines = ["## 未来五个美股交易日", "",
             f"已取回 {len(calendar)} 个财报日程，其中名单外 {sum(not r['watchlist'] for r in calendar)} 个。"
             "仅列跟踪、公司确认或发生变化的记录。日历按抓取时点留存，预估无首发时刻，日期可能变化。", ""]
    for row in watched[:10]:
        note = row.get("confirmation")
        status = f"[公司确认]({note['url']})" if note else "暂定"
        timing = {"time-pre-market": "盘前", "time-after-hours": "盘后"}.get(row["time"], "时段待核")
        fields = {"time": "时段", "date": "日期", "status": "确认状态", "fiscal_period": "期间",
                  "eps_forecast": "EPS 预估", "estimate_count": "机构数"}
        changes = "、".join(f"{fields[k]} {v or '缺失'} → {row[k] or '缺失'}" for k, v in row["changes"].items())
        eps = (f" · {row['fiscal_period'] or '财季待核'} EPS 预估 {row['eps_forecast']}"
               f"（{row['estimate_count'] or '未知'} 份，仅线索）") if row.get("eps_forecast") else ""
        lines.append(f"- {row['date']} {timing} · [{row['symbol']}]({row['url']}) · {row['role']} · {status}{eps}　{changes}".rstrip())
    if len(watched) > 10:
        lines.append(f"- 另 {len(watched) - 10} 条见同期 JSON。")
    return lines + [""]
