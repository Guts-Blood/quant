"""Live public industry leads. Archive sources locally, expose only headlines and checks."""
import html
import json
import re
from datetime import UTC, datetime

from .hypothesis_sources import download, item, news_key, parse_feed

MEMORY = "https://www.trendforce.com/news/tag/dram/"
ENERGY = "https://www.eia.gov/rss/todayinenergy.xml"
WEEKLY = re.compile(
    r"""<a\b[^>]*?\shref=["'](https://www\.trendforce\.com/news/\d{4}/\d\d/\d\d/"""
    r"""insights-memory-spot-price-update-[a-z0-9-]+/)["']"""
)


def _aware(value):
    stamp = datetime.fromisoformat(value)
    if stamp.tzinfo is None:
        raise ValueError("缺少时区")
    return stamp


def _memory(get):
    index, listing = get(MEMORY)
    links = set(WEEKLY.findall(index.decode()))
    if not links:
        raise ValueError("TrendForce 专题首页没有可核验的现货周报链接")
    # The live window is at most seven days. URL dates are for discovery only.
    for url in sorted(links, reverse=True)[:2]:
        body, receipt = get(url)
        blocks = re.findall(r"""<script\b[^>]*type=["']application/ld\+json["'][^>]*>(.*?)</script>""",
                            body.decode(), re.S | re.I)
        articles = [d for d in map(json.loads, blocks) if isinstance(d, dict) and d.get("@type") == "NewsArticle"]
        if len(articles) != 1 or articles[0]["mainEntityOfPage"]["@id"] != url:
            raise ValueError("TrendForce 周报原文与索引不符")
        article = articles[0]
        title = " ".join(html.unescape(article["headline"]).split())
        if "Memory Spot Price Update" not in title:
            raise ValueError("TrendForce 周报标题不符")
        stamp = _aware(article["datePublished"])
        if "dateModified" in article:
            stamp = max(stamp, _aware(article["dateModified"]))
        fact = "存储现货周报已更新。请核对规格、报价日和库存变化，另查公司产品组合与合同定价。"
        yield item(news_key(url), title, fact, url, stamp), [listing, receipt]


def _energy(get):
    body, receipt = get(ENERGY)
    # The public feed occasionally contains empty article IDs. Never surface those.
    rows = [r for r in parse_feed(body, datetime.max.replace(tzinfo=UTC))
            if r["title"] and re.fullmatch(r"https://www\.eia\.gov/todayinenergy/detail\.php\?id=\d+", r["url"])]
    if not rows:
        raise ValueError("EIA 没有同时具备正文链接、标题和发布时间的条目")
    for row in rows:
        row["fact"] = "EIA 发布能源市场分析。请核对统计期、供需和价格口径，区分计划与实际交付。"
        yield row, [receipt]


def collect_industry(cutoff, start, raw_dir):
    """Return coverage and non-citable leads. Never treat the quotation date as availability."""
    if start.tzinfo is None or cutoff.tzinfo is None or start >= cutoff:
        raise ValueError("请提供带时区且有序的窗口")
    raw_dir.mkdir(parents=True, exist_ok=True)
    coverage, observations = [], {}
    for source, symbol, reader in (("TrendForce 存储现货周报", "DRAM", _memory),
                                   ("EIA Today in Energy", "ENERGY", _energy)):
        report = dict(source=source, archives=[])
        coverage.append(report)

        def get(url):
            body, receipt = download(url, raw_dir)
            captured = _aware(receipt["captured_at"]) if "captured_at" in receipt else datetime.now(UTC)
            archive = dict(receipt, captured_at=captured.astimezone(UTC).isoformat())
            report["archives"].append(archive)
            report["captured_at"] = archive["captured_at"]
            return body, archive

        rows, latest = {}, None
        try:
            for row, archives in reader(get):
                when = _aware(row["public_at"])
                captured = _aware(archives[-1]["captured_at"])
                if when > min(cutoff, captured):
                    continue
                latest = max(when, latest) if latest else when
                if when > start:
                    previous = rows.get(row["key"])
                    if previous and (previous["title"] != row["title"] or previous["public_at"] != row["public_at"]):
                        raise ValueError("同一原文链接对应多组标题或发布时间，需人工核对")
                    rows[row["key"]] = dict(row, source=source, kind="industry", symbol=symbol,
                                            role="行业价格", lead_only=True, archives=archives,
                                            captured_at=captured.isoformat())
            report.update(status="ok", latest=latest.isoformat() if latest else None, count=len(rows))
            observations.update(rows)
        except Exception as exc:  # Do not pass partial leads from a failed source.
            report.update(status="error", reason=f"{type(exc).__name__}: {exc}"[:250])
    return coverage, observations
