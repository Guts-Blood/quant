"""Live discovery only. Never turn current calendars or filing indexes into historical evidence."""
import hashlib
import html
import json
import re
import time
import tomllib
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from threading import Lock
from zoneinfo import ZoneInfo

from .hypothesis_sources import ROOT, download, item, news_key, parse_feed

CONFIG = ROOT / "configs/daily-radar.toml"
NY = ZoneInfo("America/New_York")
NASDAQ = "https://api.nasdaq.com/api/calendar/earnings?date="
SEC = "https://data.sec.gov/submissions/CIK{:010d}.json"
FORMS = {"8-K", "6-K", "10-K", "10-Q", "20-F", "40-F"}
SEC_LOCK = Lock()
_last_sec = 0.0


def _now():
    return datetime.now(UTC)


def sessions(cutoff, closed):
    """Next five regular session opens, including today's if it is still ahead."""
    ny = cutoff.astimezone(NY)
    day = ny.date() + timedelta(days=(ny.hour, ny.minute) >= (9, 30))
    result = []
    while len(result) < 5:
        if str(day.year) not in closed:
            raise ValueError(f"缺少 {day.year} 年美股休市表，请更新 {CONFIG.name}")
        if day.weekday() < 5 and day.strftime("%m-%d") not in closed[str(day.year)]:
            result.append(day)
        day += timedelta(days=1)
    return result


def _throttle():
    # Even with concurrent issuers, start no more than four requests per second.
    global _last_sec
    with SEC_LOCK:
        time.sleep(max(0, _last_sec + .25 - time.monotonic()))
        _last_sec = time.monotonic()


def filings(body, symbol, cik, cutoff):
    data = json.loads(body)
    if int(data["cik"]) != cik or symbol not in data["tickers"]:
        raise ValueError("SEC 代码或 CIK 不匹配")
    data = data["filings"]["recent"]
    fields = ("form", "items", "accessionNumber", "acceptanceDateTime", "primaryDocument")
    records = []
    for form, codes, accession, stamp, doc in zip(*(data[k] for k in fields), strict=True):
        if form.removesuffix("/A") not in FORMS:
            continue
        when = datetime.fromisoformat(stamp)
        if when.tzinfo is None or not re.fullmatch(r"\d{10}-\d{2}-\d{6}", accession):
            raise ValueError("SEC 接收时刻或文件编号无效")
        if when > cutoff:
            continue
        base = f"https://www.sec.gov/Archives/edgar/data/{cik}/{accession.replace('-', '')}/"
        url = base + accession + "-index.htm"
        title = f"{symbol} · {form}" + (f" · {codes}" if codes else "")
        record = item(news_key(url), title, f"SEC 已接收 {title}，需核对申报正文和附件。",
                      url, when, other_urls=[base + doc, SEC.format(cik)])
        record["accepted_at"], record["public_at"] = record["public_at"], None
        records.append(dict(record, form=form, accession=accession, items=codes))
    return records


def _calendar(body, day, issuers):
    payload = json.loads(body)
    if payload["status"]["rCode"] != 200:
        raise ValueError("Nasdaq 日历接口返回错误")
    data = payload["data"]
    # asOf labels the scheduled session, not the time estimates became known.
    weekday = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")[day.weekday()]
    month = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()[day.month - 1]
    if data["asOf"] not in {f"{weekday}, {month} {n}, {day.year}" for n in (day.day, f"{day.day:02}")}:
        raise ValueError(f"Nasdaq 交易日不符 {data['asOf']}")
    rows = data["rows"]
    if rows is None:
        return []
    if not isinstance(rows, list):
        raise ValueError("Nasdaq 日历行无效")
    output = []
    for row in rows:
        # The session can still be ahead even when a pre-market print is out.
        if row.get("eps") not in (None, "", "N/A", "--"):
            continue
        symbol = row["symbol"].strip().upper()
        if not symbol:
            raise ValueError("Nasdaq 日历代码为空")
        output.append(dict(date=day.isoformat(), symbol=symbol, name=row["name"],
                           role=issuers[symbol][1] if symbol in issuers else "名单外",
                           watchlist=symbol in issuers, status="tentative", time=row["time"],
                           eps_forecast=row.get("epsForecast") or None, estimate_count=row.get("noOfEsts"),
                           fiscal_period=row.get("fiscalQuarterEnding"), market_cap=row.get("marketCap"),
                           public_at=None, url=NASDAQ + str(day), kind="earnings_calendar"))
    return output


def collect_radar(cutoff, start, raw_dir):
    """Return coverage, non-citable leads and a separate live, all-symbol calendar.

    cutoff caps dated announcements. The caller freezes the final collection clock
    after return. Nasdaq estimates have no publication timestamp and are first
    available at captured_at. They never enter the dated observation dictionary.
    """
    if start.tzinfo is None or cutoff.tzinfo is None or start >= cutoff:
        raise ValueError("请提供带时区且有序的窗口")
    raw_dir.mkdir(parents=True, exist_ok=True)
    config_bytes = CONFIG.read_bytes()
    cfg = tomllib.loads(config_bytes.decode())
    version = {"version": cfg["version"], "config_sha256": hashlib.sha256(config_bytes).hexdigest()}
    issuers = cfg["issuers"]
    jobs = []
    coverage = []
    try:
        days = sessions(cutoff, cfg["closed"])
        jobs += [(f"Nasdaq 财报日历 {day}", "calendar", day, NASDAQ + str(day)) for day in days]
        for notice in cfg.get("confirmations", []):
            if (notice["date"] in {str(day) for day in days}
                    and datetime.fromisoformat(notice["public_at"]) <= cutoff):
                jobs.append((f"IR 日程 {notice['symbol']}", "ir", notice, notice["url"]))
    except ValueError as exc:
        coverage.append(dict(source="Nasdaq 财报日历", status="error", reason=str(exc), archives=[], **version))
    jobs += [(name, "rss_summary", symbol, url) for name, (symbol, url) in cfg["feeds"].items()]
    jobs += [(f"SEC 接收 {symbol}", "sec_index", symbol, SEC.format(cik))
             for symbol, (cik, _) in issuers.items()]

    def fetch(job):
        name, kind, target, url = job
        report = dict(source=name, archives=[], **version)
        try:
            if kind == "sec_index":
                _throttle()
            body, receipt = download(url, raw_dir)
            captured = (datetime.fromisoformat(receipt["captured_at"]).astimezone(UTC)
                        if "captured_at" in receipt else _now())
            stamp = captured.isoformat()
            report.update(archives=[dict(receipt, captured_at=stamp)], captured_at=stamp)
            end = min(cutoff, captured)
            if kind == "calendar":
                if target < sessions(captured, cfg["closed"])[0]:
                    raise ValueError("已开市，禁止补采历史预期")
                rows = _calendar(body, target, issuers)
                latest = None
            elif kind == "ir":
                latest = datetime.fromisoformat(target["public_at"])
                text = " ".join(html.unescape(re.sub(r"<[^>]+>", " ", body.decode())).split())
                if latest > end or target["quote"] not in text or target["symbol"] not in text:
                    raise ValueError("预告尚未公开或原句不符")
                rows = [dict(target, **receipt)]
            else:
                cik, role = issuers[target]
                rows = (filings(body, target, cik, end) if kind == "sec_index" else parse_feed(body, end))
                clock = "accepted_at" if kind == "sec_index" else "public_at"
                latest = max((datetime.fromisoformat(r[clock]) for r in rows), default=None)
                rows = [r for r in rows if start < datetime.fromisoformat(r[clock]) <= end]
                for row in rows:
                    row.update(kind=kind, symbol=target, role=role)
            for row in rows:
                row.update(report, lead_only=True)
            report.update(status="ok", latest=latest.isoformat() if latest else None, count=len(rows))
            return report, rows
        except Exception as exc:  # Isolate HTTP, malformed feeds and vendor schema changes per source.
            report.update(status="error", reason=f"{type(exc).__name__}: {exc}"[:250])
            return report, []

    observations, calendar, confirmed = {}, [], {}
    with ThreadPoolExecutor(max_workers=6) as pool:
        for (_, kind, _, _), (report, rows) in zip(jobs, pool.map(fetch, jobs), strict=True):
            coverage.append(report)
            if kind == "calendar":
                calendar.extend(rows)
            elif kind == "ir":
                for note in rows:
                    confirmed[note["date"], note["symbol"]] = note
            else:
                observations.update((r["key"], r) for r in rows)
    for row in calendar:
        note = confirmed.get((row["date"], row["symbol"]))
        if note and row["time"] in ("time-not-supplied", note["time"]):
            row.update(status="confirmed", time=note["time"], confirmation=note,
                       captured_at=max(row["captured_at"], note["captured_at"]),
                       archives=row["archives"] + note["archives"])
    return coverage, observations, calendar
