"""Discover selected off-list 8-K items on one rolling SEC Atom page, not a market census."""
import hashlib
import re
import tomllib
from datetime import datetime
from xml.etree import ElementTree as ET

from .daily_radar import CONFIG, _throttle
from .hypothesis_sources import download, item, news_key

FEED = "https://www.sec.gov/cgi-bin/browse-edgar?action=getcurrent&type=8-K&owner=include&count=100&output=atom"
SOURCE = "SEC 名单外 8-K 条目（仅最新一页，最多 100 条）"
ITEMS = {"1.02": "重大协议终止", "2.06": "重大减值", "4.02": "以往财报或审计意见不再可靠"}
INDEX = re.compile(r"https://www\.sec\.gov/Archives/edgar/data/(\d+)/(\d{18})/(\d{10}-\d{2}-\d{6})-index\.htm")


def _stamp(value):
    stamp = datetime.fromisoformat(value)
    if stamp.tzinfo is None:
        raise ValueError("SEC 更新时刻缺少时区")
    return stamp


def _scan(body, watched, start, end, report):
    feed = ET.fromstring(body)
    generated = _stamp(feed.findtext("{*}updated"))
    entries = feed.findall("{*}entry")
    if not entries or generated <= start:
        raise ValueError("SEC 最新 8-K 页为空或早于窗口")
    report.update(feed_updated_at=generated.isoformat(), scanned=len(entries))
    rows, times, classified = {}, [], 0
    for entry in entries:
        form = entry.find("{*}category").attrib["term"]
        if form not in {"8-K", "8-K/A"}:
            continue
        codes = set(re.findall(r"\bItem\s+(\d\.\d\d):", entry.findtext("{*}summary") or ""))
        classified += bool(codes)
        updated = _stamp(entry.findtext("{*}updated"))
        if updated > end:
            continue
        times.append(updated)
        if updated <= start:
            continue
        matches = [code for code in ITEMS if code in codes]
        if not matches:
            continue
        url = entry.find("{*}link").attrib["href"]
        link = INDEX.fullmatch(url)
        if not link or link[2] != link[3].replace("-", ""):
            raise ValueError("SEC 原文索引地址或申报编号异常")
        cik = int(link[1])
        if cik in watched:
            continue
        name = " ".join(entry.findtext("{*}title").split())
        label = "、".join(f"{code} {ITEMS[code]}" for code in matches)
        fact = f"SEC 索引含 {label}。需核实原文、替代协议及财务影响，条目本身不代表利空。"
        row = item(news_key(url), f"{name} · {label}", fact, url, updated)
        # Atom updated is an index clock. It does not establish first publication.
        row["updated_at"], row["public_at"] = row["public_at"], None
        rows[row["key"]] = dict(row, symbol=f"CIK {cik:010d}", role="名单外反例", kind="sec_exception",
                                form=form, items=matches, accession=link[3], lead_only=True, **report)
    if not classified:
        raise ValueError("SEC 索引没有可识别的 8-K 条目标记")
    if times:
        report.update(oldest=min(times).isoformat(), latest=max(times).isoformat())
    report.update(status="ok", count=len(rows), window_truncated=not times or min(times) > start)
    return rows


def collect_exceptions(cutoff, start, raw_dir):
    """Fetch one capped page. No per-issuer downloads, pagination or retrospective fills."""
    if start.tzinfo is None or cutoff.tzinfo is None or start >= cutoff:
        raise ValueError("请提供带时区且有序的窗口")
    report = dict(source=SOURCE, archives=[])
    try:
        config = CONFIG.read_bytes()
        cfg = tomllib.loads(config.decode())
        watched = {cik for cik, _ in cfg["issuers"].values()}
        report.update(version=cfg["version"], config_sha256=hashlib.sha256(config).hexdigest())
        raw_dir.mkdir(parents=True, exist_ok=True)
        _throttle()
        body, receipt = download(FEED, raw_dir)
        report.update(archives=[receipt], captured_at=receipt["captured_at"])
        end = min(cutoff, _stamp(receipt["captured_at"]))
        rows = _scan(body, watched, start, end, report)
        return [report], rows
    except Exception as exc:
        report.update(status="error", reason=f"{type(exc).__name__}: {exc}"[:250])
        return [report], {}
