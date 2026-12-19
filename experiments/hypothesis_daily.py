"""Collect a research inbox, seal a dated editorial decision and replay the hypothesis ledger."""
import argparse
import csv
import json
import os
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from tempfile import NamedTemporaryFile

from .daily_brief import (build_desk, calendar_changes, calendar_lines, check_refs, check_snapshot,
                          due_events, front, instant, required)
from .daily_exceptions import collect_exceptions
from .daily_industry import collect_industry
from .daily_radar import collect_radar
from .research_catalog import catalog
from .hypothesis_sources import FEEDS, ROOT, SHANGHAI, collect_sources, download, item, news_key

DAILY = ROOT / "research/hypotheses/daily"
REGISTER = ROOT / "research/studies.csv"
OUT = ROOT / "outputs/hypotheses-daily"
RAW = ROOT / "datasets/hypotheses-daily/raw"
CLOSED = {"推翻", "结项"}
STATES = {"待证", "支持", "削弱", "推翻", "结项", "待数据"}
ROUTES = {"因子", "科技新闻", "宏观事件"}


def read(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def write(path, value, *, exclusive=False):
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as f:
        temp = Path(f.name)
        try:
            f.write(value)
            f.flush()
            os.fsync(f.fileno())
        except BaseException:
            temp.unlink(missing_ok=True)
            raise
    try:
        if exclusive:
            os.link(temp, path)
        else:
            temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def encoded(value):
    return json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n"


def history(directory=DAILY):
    return [read(p) for p in sorted(directory.glob("????-??-??.json"))]


def base_rows():
    with REGISTER.open(encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


def tracking(rows, days):
    cases = {}
    daily_ids = set(catalog()["daily_ids"])
    for row in rows:
        if row["编号"] in daily_ids:
            cases[row["编号"]] = {"id": row["编号"], "title": row["研究"], "claim": row["推进条件"],
                                 "status": row["阶段"], "finding": row["已知证据"],
                                 "next": row["下一步"], "review_on": None, "last": row["最近核验"]}
    for report in days:
        for card in report["new"]:
            cases[card["id"]] = {**card, "status": "待证", "last": report["day"],
                                 "born": report["day"], "finding": card["trigger"], "next": card["measure"]}
        for update in report["reviews"]:
            case = cases[update["id"]]
            if update["status"] != "待数据":
                case["status"] = update["status"]
            case.update({k: update[k] for k in ("finding", "review_on", "next")})
            case["last"] = report["day"]
    return cases


def register_view(rows, days):
    """Project daily cards and follow-ups into the original workbench's CSV columns."""
    view = {row["编号"]: dict(row) for row in rows}
    for key, case in tracking(rows, days).items():
        if "born" in case:
            view[key] = {"编号": key, "研究": case["title"], "策略线": "通用", "领域": case["route"],
                         "周期": "前瞻跟踪", "推进条件": case["falsifier"],
                         "依据（仓库相对路径）": f"research/hypotheses/daily/{case['born']}.md"}
        row = view[key]
        row.update({"阶段": case["status"], "最近核验": case["last"], "已知证据": case["finding"],
                    "下一步": case["next"] + (f"（{case['review_on']} 复核）" if case["review_on"] else "")})
    return list(view.values())


def evidence_rows(days):
    for report in days:
        for entry in report["new"] + report["reviews"]:
            for key in entry["refs"]:
                obs = report["evidence"][key]
                yield {"study_id": entry["id"], "step": entry.get("route", "复核"),
                       "public_on": obs["public_at"][:10], "recorded_on": report["day"],
                       "finding": obs["fact"] or obs["title"], "source": obs["url"]}


def scan(deadline=None):
    now = datetime.now(timezone.utc)
    if deadline and instant(deadline) < now:
        raise ValueError("不能回填已截止的日报")
    day = now.astimezone(SHANGHAI).date()
    days = history()
    if days and days[-1]["day"] == str(day):
        print(f"当日日报已封存  {DAILY / (str(day) + '.json')}")
        return
    last = datetime.fromisoformat(days[-1]["cutoff"]) if days else now
    start = min(last, now - timedelta(hours=72))
    if days:
        failed = {r["source"] for r in days[-1]["coverage"] if r["status"] == "error"}
        for source in failed:
            last_success = next((d["cutoff"] for d in reversed(days) if any(
                r["source"] == source and r["status"] == "ok" for r in d["coverage"])), None)
            start = min(start, datetime.fromisoformat(last_success) if last_success else now - timedelta(days=7))
    start = max(now - timedelta(days=7), start)
    with ThreadPoolExecutor(max_workers=4) as pool:
        radar = pool.submit(collect_radar, now, start, RAW)
        industry = pool.submit(collect_industry, now, start, RAW)
        outside = pool.submit(collect_exceptions, now, start, RAW)
        coverage, records = collect_sources(now, start, RAW)
        checks, leads, calendar = radar.result()
        sector_checks, sector_leads = industry.result()
        outside_checks, outside_leads = outside.result()
    coverage.extend(checks + sector_checks + outside_checks)
    calendar_changes(calendar, days)
    # A lead never consumes the first full-text verification of the same URL.
    for key, obs in list(records.items()):
        if obs["source"] in FEEDS:
            leads[key] = dict(records.pop(key), lead_only=True, kind="rss_summary")
    for key, obs in {**leads, **sector_leads, **outside_leads}.items():
        records["lead-" + key] = dict(obs, key="lead-" + key)
    seen = {k for report in days for k in report["seen"]}
    for key, obs in records.items():
        obs["previously_seen"] = key in seen
    captured = datetime.now(timezone.utc)
    path = OUT / str(day) / (now.strftime("%H%M%S%f") + ".json")
    value = {"schema_version": 2, "day": str(day), "scan_started_at": now.isoformat(),
             "deadline": deadline, "cutoff": captured.isoformat(), "captured_at": captured.isoformat(),
             "calendar": calendar, "due_events": due_events(days, now),
             "window_start": start.isoformat(), "last_cutoff": days[-1]["cutoff"] if days else None,
             "coverage": coverage, "observations": records, "cases": tracking(base_rows(), days)}
    check_snapshot(value, captured)
    write(path, encoded(value))
    print(path)
    for row in coverage:
        print(row["source"], row["status"], row.get("count", 0), row.get("reason", ""))


def attach(path, args):
    snapshot = read(path)
    stamp = instant(args.public_at)
    if stamp > instant(snapshot["scan_started_at"]):
        raise ValueError("补充原件的公开时间须带时区且不晚于本轮截止")
    if not args.url.startswith("https://"):
        raise ValueError("补充原件需要 HTTPS 来源地址")
    RAW.mkdir(parents=True, exist_ok=True)
    _, archive = download(args.url, RAW)
    key = news_key(args.url)
    days = history()
    if args.revision:
        previous = [obs for day in days for obs in day["evidence"].values()]
        previous.extend(snapshot["observations"].values())
        for old in previous:
            if old.get("lead_only") or news_key(old["url"]) != key:
                continue
            if (instant(old["public_at"]) >= stamp or
                    any(a["sha256"] == archive["sha256"] for a in old.get("archives", []))):
                raise ValueError("修订须晚于旧版且原件内容有变化")
        key += "-" + stamp.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    obs = item(key, args.title, args.fact, args.url, stamp)
    # Supplemental sources may predate the window and support a review or comparison.
    obs.update(source=args.source, previously_seen=any(key in d["seen"] for d in days),
               captured_at=archive["captured_at"], archives=[archive])
    previous = snapshot["observations"].get(key)
    if previous and previous.get("attached"):
        if previous["archives"][0]["sha256"] != archive["sha256"] or previous["public_at"] != obs["public_at"]:
            raise ValueError("同网址不能覆盖原版本，实质更新请使用 --revision")
        obs.update(captured_at=previous["captured_at"], archives=previous["archives"])
    obs["attached"] = True
    snapshot["observations"][key] = obs
    snapshot["coverage"].append({"source": args.source, "status": "ok", "count": 1,
                                 "latest": stamp.isoformat(), "archives": [archive]})
    completed = datetime.now(timezone.utc)
    snapshot["captured_at"] = snapshot["cutoff"] = completed.isoformat()
    check_snapshot(snapshot, completed)
    write(path, encoded(snapshot))
    print(key)


def template(snapshot):
    reviews = [{"id": key, "status": "", "finding": "", "next": "", "review_on": None, "refs": []}
               for key, case in snapshot["cases"].items() if case["status"] not in CLOSED
               and (not case["review_on"] or case["review_on"] <= snapshot["day"])]
    followups = [{"event_id": key, "finding": "", "check_at": None, "refs": []}
                 for key in snapshot.get("due_events", {})]
    return {"day": snapshot["day"], "new": [], "reviews": reviews,
            "desk": {"focus": [], "outside": "", "minutes": None, "baselines": [], "skipped": [], "followups": followups}}


def inbox(snapshot):
    """List research leads without having to read all archive metadata."""
    print(snapshot["day"], "公开信息截止", snapshot["scan_started_at"])
    for review in template(snapshot)["reviews"]:
        case = snapshot["cases"][review["id"]]
        print("到期", review["id"], case["title"], case["next"])
    for key, event in snapshot.get("due_events", {}).items():
        print("待核查", key, event["next_source"], event["falsifier"])
    for row in snapshot["coverage"]:
        if row["status"] == "error" or row.get("window_truncated"):
            print("缺口", row["source"], row.get("reason") or f"最早仅到 {row.get('oldest')}")
    for key, row in snapshot["observations"].items():
        state = "待核" if row.get("lead_only") else "已采"
        if row["previously_seen"]:
            state += "·重复"
        print(state, key, row.get("role", row["source"]), row["title"], row["url"])
    print("\n".join(calendar_lines(snapshot)))


def prepare(snapshot, draft, rows, days, *, sealed_at=None):
    sealed_at = sealed_at or datetime.now(timezone.utc)
    modern = snapshot.get("schema_version") == 2
    if modern:
        check_snapshot(snapshot, sealed_at)
    elif "desk" in draft or "schema_version" in snapshot:
        raise ValueError("快照与编辑稿版本不匹配，请重新采集")
    day = date.fromisoformat(snapshot["day"])
    if modern and days and instant(snapshot["scan_started_at"]) <= instant(days[-1]["cutoff"]):
        raise ValueError("本轮扫描时间须晚于上次截稿")
    if days and days[-1]["day"] >= str(day):
        raise ValueError("日报必须按上海日期顺序封存")
    if snapshot["last_cutoff"] != (days[-1]["cutoff"] if days else None):
        raise ValueError("底层台账已更新，请重新采集或恢复匹配版本")
    if draft.get("day") != str(day):
        raise ValueError("编辑稿与采集日期不一致")
    additions, reviews = draft["new"], draft["reviews"]
    if not isinstance(additions, list) or not isinstance(reviews, list) or len(additions) > 3:
        raise ValueError("每天可提出 0 至 3 条新假设")
    cases = tracking(rows, days)
    prior_ids = set(cases) | {r["编号"] for r in rows}
    touched = set()
    refs = set()
    observations = snapshot["observations"]
    seen = {k for report in days for k in report["seen"]}
    used_by_case = {}
    for report in days:
        for prior in report["new"] + report["reviews"]:
            used_by_case.setdefault(prior["id"], set()).update(prior["refs"])
    new_triggers = set()
    for is_new, entries in ((True, additions), (False, reviews)):
        for entry in entries:
            required(entry, "id")
            key = entry["id"]
            if key in touched or not re.fullmatch(r"[A-Z0-9][A-Z0-9-]{1,63}", key):
                raise ValueError(f"编号无效或重复 {key}")
            touched.add(key)
            cited = entry.get("refs")
            check_refs(cited, observations)
            refs.update(cited)
            if is_new:
                required(entry, "title route trigger claim measure control falsifier")
                if key in prior_ids or entry["route"] not in ROUTES:
                    raise ValueError(f"研究编号已存在或入口无效 {key}")
                fresh = {k for k in cited if k not in seen and
                         datetime.fromisoformat(observations[k]["public_at"]) > datetime.fromisoformat(snapshot["window_start"])}
                if not fresh - new_triggers:
                    raise ValueError(f"{key} 需要独立的新触发材料")
                new_triggers.update(fresh)
            else:
                required(entry, "status finding next")
                if key not in cases or entry["status"] not in STATES:
                    raise ValueError(f"复核引用了未知研究或状态 {key}")
                if entry["status"] in {"支持", "削弱", "推翻", "结项"} and not set(cited) - used_by_case.get(key, set()):
                    raise ValueError(f"{key} 改判需引用该研究尚未使用的新证据")
            due = entry.get("review_on")
            if not is_new and entry["status"] in CLOSED:
                if due is not None:
                    raise ValueError("已关闭假设的复核日应为空")
            elif not due or date.fromisoformat(due) <= day:
                raise ValueError(f"{key} 需要未来的复核日")
    overdue = {key for key, c in cases.items() if c["status"] not in CLOSED and
               (not c["review_on"] or c["review_on"] <= str(day))}
    if overdue - touched:
        raise ValueError("到期假设缺少复核 " + ", ".join(sorted(overdue - touched)))
    report = {k: snapshot[k] for k in ("day", "cutoff", "captured_at", "window_start", "coverage")}
    if modern:
        versions = build_desk(draft.get("desk"), snapshot, days, prior_ids | touched, refs, sealed_at)
        report.update({k: snapshot[k] for k in ("schema_version", "scan_started_at", "deadline", "calendar")})
        # Preserve the denominator without republishing article excerpts for rejected leads.
        public_fields = ("source", "title", "url", "public_at", "accepted_at", "updated_at", "captured_at",
                         "kind", "role", "symbol", "lead_only", "previously_seen")
        inbox = {key: {k: obs[k] for k in public_fields if k in obs}
                 for key, obs in observations.items() if key not in refs}
        report.update(desk=draft["desk"], versions=versions, inbox=inbox)
    report.update(new=additions, reviews=reviews, seen=sorted(observations),
                  evidence={k: observations[k] for k in sorted(refs)})
    return report


def markdown(report, *, brief=False):
    cutoff = datetime.fromisoformat(report["cutoff"]).astimezone(SHANGHAI)
    timing = f"材料截止上海时间 {cutoff:%Y-%m-%d %H:%M}。"
    if "desk" in report:
        start = instant(report["scan_started_at"]).astimezone(SHANGHAI)
        timing = f"上海时间 {start:%H:%M:%S} 前公开，{cutoff:%H:%M:%S} 取回截稿。"
    if report.get("sealed_at"):
        sealed = datetime.fromisoformat(report["sealed_at"]).astimezone(SHANGHAI)
        timing += f"假设登记于 {sealed:%H:%M}。"
    lines = [f"# {report['day']} 投资假设日报", "", timing, ""]
    if "desk" in report:
        lines.extend(front(report))
        if brief:
            return "\n".join(lines)
    lines.extend(["## 新假设", ""])

    def sources(entry):
        for key in entry["refs"]:
            ev = report["evidence"][key]
            urls = [ev["url"], *ev.get("other_urls", [])]
            links = " · ".join(f"[{ev['source'] if i == 0 else '对照数据'}]({u})" for i, u in enumerate(urls))
            lines.append(f"- {ev['fact'] or ev['title']} {links}")
        lines.append("")

    if not report["new"]:
        lines.extend(["本轮没有新增可验证的假设。", ""])
    for card in report["new"]:
        lines.extend([f"### {card['title']}", "", f"{card['id']} · {card['route']} · {card['review_on']} 复核", "",
                      card["trigger"], "", card["claim"], "", f"观察指标　{card['measure']}", "",
                      f"比较基准　{card['control']}", "", f"改判条件　{card['falsifier']}", ""])
        sources(card)
    lines.extend(["## 原假设复核", ""])
    if not report["reviews"]:
        lines.extend(["本轮没有到期或出现实质新证据的研究。", ""])
    for rev in report["reviews"]:
        lines.extend([f"### {rev['id']} · {rev['status']}", "", rev["finding"], "",
                      rev["next"] + (f"（{rev['review_on']} 再查）。" if rev["review_on"] else ""), ""])
        sources(rev)
    if "desk" in report:
        if report["desk"].get("followups"):
            lines.extend(["## 上期问题核验", ""])
            for check in report["desk"]["followups"]:
                next_time = check["check_at"]
                state = f"{next_time} 再查" if next_time else "已核"
                lines.extend([f"**{check['event_id']}**　{check['finding']}（{state}）", ""])
                sources(check)
        lines.extend(calendar_lines(report))
        desk = report["desk"]
        minutes = f"{desk['minutes']} 分钟" if desk.get("minutes") else "未计时"
        lines.extend([f"核查耗时　{minutes}。留存 {len(desk['baselines'])} 项可供后续核对的预期，"
                      f"{len(desk['skipped'])} 组未采用理由详见同日 JSON。", ""])
    lines.extend(["## 来源覆盖", ""])
    for row in report["coverage"]:
        coverage = (f"窗口内 {row['count']} 条，最近记录 {row.get('latest') or '未知'}"
                    if row["status"] == "ok" else "采集失败，" + row["reason"])
        if row.get("fallback_reason"):
            coverage += "。" + row["fallback_reason"]
        if row.get("window_truncated"):
            coverage += f"。页面最早记录 {row.get('oldest') or '未知'}，未覆盖完整窗口"
        lines.append(f"- {row['source']}　{coverage}")
    return "\n".join(lines) + "\n"


def publish(snapshot_path, draft_path, directory=DAILY):
    snapshot, draft = read(snapshot_path), read(draft_path)
    day = date.fromisoformat(snapshot["day"]).isoformat()
    dest = directory / f"{day}.json"

    def check_existing():
        existing = read(dest)
        if any(existing.get(k) != draft.get(k) for k in ("day", "new", "reviews", "desk")):
            raise ValueError("同日已有不同日报，保留首次封存的决定")
        return existing

    if dest.exists():
        report = check_existing()
    else:
        sealed_at = datetime.now(timezone.utc)
        if sealed_at.astimezone(SHANGHAI).date().isoformat() != day:
            raise ValueError("前瞻日报按实际登记日封存，请采集当前材料，旧决策可用 show 回放")
        report = prepare(snapshot, draft, base_rows(), history(directory), sealed_at=sealed_at)
        report["sealed_at"] = sealed_at.isoformat()
        markdown(report)  # Check rendering before the immutable write.
        try:
            write(dest, encoded(report), exclusive=True)
        except FileExistsError:
            report = check_existing()
    write(dest.with_suffix(".md"), markdown(report))
    print(dest)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="cmd", required=True)
    collect = commands.add_parser("collect")
    collect.add_argument("--deadline", help="可选的绝对截稿上限，ISO 8601 带时区")
    listing = commands.add_parser("inbox")
    listing.add_argument("snapshot", type=Path)
    init = commands.add_parser("template")
    init.add_argument("snapshot", type=Path)
    preview = commands.add_parser("preview")
    preview.add_argument("snapshot", type=Path)
    preview.add_argument("draft", type=Path)
    add = commands.add_parser("attach")
    add.add_argument("snapshot", type=Path)
    for name in ("url", "public-at", "source", "title", "fact"):
        add.add_argument("--" + name, required=True)
    add.add_argument("--revision", action="store_true", help="同网址的有日期实质修订，按新版公开时刻单独登记")
    pub = commands.add_parser("publish")
    pub.add_argument("snapshot", type=Path)
    pub.add_argument("draft", type=Path)
    show = commands.add_parser("show")
    show.add_argument("--date", type=date.fromisoformat)
    show.add_argument("--brief", action="store_true", help="只看新版日报首页")
    commands.add_parser("track")
    args = parser.parse_args()
    try:
        if args.cmd == "collect":
            scan(args.deadline)
        elif args.cmd == "inbox":
            inbox(read(args.snapshot))
        elif args.cmd == "template":
            print(encoded(template(read(args.snapshot))), end="")
        elif args.cmd == "preview":
            print(markdown(prepare(read(args.snapshot), read(args.draft), base_rows(), history())))
        elif args.cmd == "attach":
            attach(args.snapshot, args)
        elif args.cmd == "publish":
            if read(args.snapshot).get("schema_version") != 2:
                raise ValueError("新版封存须重新采集，查看旧日报请用 show")
            publish(args.snapshot, args.draft)
        elif args.cmd == "track":
            for case in tracking(base_rows(), history()).values():
                print(case["id"], case["status"], case["review_on"] or "—", case["title"], case["next"])
        else:
            days = history()
            if args.date:
                days = [r for r in days if r["day"] == str(args.date)]
            print(markdown(days[-1], brief=args.brief) if days else "没有对应日期的日报。")
    except (ValueError, KeyError, TypeError, OSError) as exc:
        parser.exit(1, f"{exc}\n")


if __name__ == "__main__":
    main()
