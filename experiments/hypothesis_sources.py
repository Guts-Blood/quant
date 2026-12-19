"""Collect dated primary releases, completed market observations and local research receipts."""
import csv
import hashlib
import html
import json
import math
import re
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, time as day_time, timedelta
from email.utils import parsedate_to_datetime
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from urllib.request import Request, urlopen
from xml.etree import ElementTree as ET
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
SHANGHAI = ZoneInfo("Asia/Shanghai")
FEEDS = {
    "美联储公告": "https://www.federalreserve.gov/feeds/press_all.xml",
    "NIST 公告": "https://www.nist.gov/news-events/news/rss.xml",
    "OpenAI 公告": "https://openai.com/news/rss.xml",
}
TREASURY = "https://home.treasury.gov/resource-center/data-chart-center/interest-rates/pages/xml?data=daily_treasury_real_yield_curve&field_tdr_date_value="
TENCENT = "https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?param={symbol},day,,,100,qfq"
CSINDEX = "https://www.csindex.com.cn/csindex-home/perf/index-perf?indexCode={code}&startDate={start:%Y%m%d}&endDate={end:%Y%m%d}"
GLD = "https://query1.finance.yahoo.com/v8/finance/chart/GLD?range=3mo&interval=1d"
REPO = "https://github.com/Guts-Blood/quant"
MAX_BYTES = 5_000_000


def download(url, raw_dir):
    request = Request(url, headers={"User-Agent": "FactorLab public investment research/1.0"})
    for attempt in range(2):
        try:
            with urlopen(request, timeout=15) as response:
                content = response.read(MAX_BYTES + 1)
            break
        except OSError:
            if attempt:
                raise
            time.sleep(1)
    if len(content) > MAX_BYTES:
        raise ValueError("来源文件超出大小上限")
    digest = hashlib.sha256(content).hexdigest()
    # Each archive name derives from its full content. Replace only complete bytes.
    dest = raw_dir / digest
    if not dest.exists():
        with NamedTemporaryFile(dir=raw_dir, delete=False) as temp:
            temp.write(content)
        Path(temp.name).replace(dest)
    return content, {"url": url, "sha256": digest, "captured_at": datetime.now(UTC).isoformat()}


def item(key, title, fact, url, when, *, other_urls=()):
    return {"key": key, "title": title, "fact": fact, "url": url,
            "public_at": when.isoformat(), "other_urls": list(other_urls)}


def news_key(url):
    parts = urlsplit(url)
    query = sorted((k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if not k.lower().startswith("utm_"))
    canonical = urlunsplit((parts.scheme.lower(), parts.netloc.lower(), parts.path.rstrip("/"), urlencode(query), ""))
    return "news-" + hashlib.sha256(canonical.encode()).hexdigest()[:16]


def parse_feed(content, cutoff):
    records = []
    entries = ET.fromstring(content).findall("./channel/item")
    if not entries:
        raise ValueError("RSS 没有可解析的条目")
    for entry in entries:
        url = (entry.findtext("link") or "").strip()
        parts = urlsplit(url)
        if parts.scheme not in ("https", "http") or not parts.netloc:
            continue
        url = urlunsplit((parts.scheme, parts.netloc, parts.path, parts.query, ""))
        try:
            when = parsedate_to_datetime(entry.findtext("pubDate") or "")
        except (TypeError, ValueError):
            continue
        if when.tzinfo is None or when > cutoff:
            continue
        title = " ".join(html.unescape(entry.findtext("title") or "").split())
        detail = html.unescape(re.sub(r"<[^>]*>", " ", entry.findtext("description") or ""))
        records.append(item(news_key(url), title, " ".join(detail.split())[:700], url, when))
    return records


def real_yields(bodies, cutoff):
    values = {}
    for url, content in bodies:
        for entry in ET.fromstring(content).findall("{*}entry"):
            value = entry.findtext(".//{*}TC_10YEAR")
            if not value:
                continue
            when = datetime.fromisoformat(entry.findtext("{*}updated"))
            day = date.fromisoformat(entry.findtext(".//{*}NEW_DATE")[:10])
            if when <= cutoff and day <= cutoff.astimezone(ZoneInfo("America/New_York")).date():
                values[day] = (float(value), when, url)
    days = sorted(values)
    if len(days) < 6:
        raise ValueError("共同可用的实际利率报价少于六期")
    day = days[-1]
    value, when, url = values[day]
    prior = values[days[-6]][0]
    change = (value - prior) * 100
    fact = f"{day} 美国十年期实际国债收益率 {value:.2f}%，较 {days[-6]} 的 {prior:.2f}% 变动 {change:+.0f} 基点。"
    obs = item(f"real10-{day}", "美国十年期实际利率", fact, url, when)
    obs["observation_day"] = str(day)
    obs["recent_values_pct"] = {str(d): values[d][0] for d in days[-25:]}
    return [obs]


def gold_prices(content, cutoff):
    result = json.loads(content)["chart"]["result"][0]
    if result["meta"]["symbol"] != "GLD" or result["meta"]["currency"] != "USD":
        raise ValueError("黄金 ETF 币种或代码不匹配")
    ny = ZoneInfo("America/New_York")
    closes = {}
    for stamp, close in zip(result["timestamp"], result["indicators"]["quote"][0]["close"], strict=True):
        day = datetime.fromtimestamp(stamp, ny).date()
        if close is not None and datetime.combine(day, day_time(16, 15), ny) <= cutoff:
            closes[day] = float(close)
    days = sorted(closes)
    if len(days) < 6:
        raise ValueError("黄金 ETF 完整交易日少于六日")
    day, base = days[-1], days[-6]
    change = 100 * (closes[day] / closes[base] - 1)
    fact = f"GLD 于 {day} 收盘 {closes[day]:.2f} 美元，较 {base} 的 {closes[base]:.2f} 美元变动 {change:+.2f}%。"
    obs = item(f"gld-{day}", "GLD 美元收盘价", fact, GLD, datetime.combine(day, day_time(16, 15), ny))
    obs["recent_closes_usd"] = {str(d): round(closes[d], 4) for d in days[-25:]}
    return [obs]


def relative_returns(bodies, cutoff):
    closes = []
    for symbol, content in bodies:
        rows = json.loads(content)["data"][symbol]["day"]
        closes.append({date.fromisoformat(row[0]): float(row[2]) for row in rows})
    return _relative_prices(closes, [TENCENT.format(symbol=s) for s, _ in bodies], cutoff)


def _official_index_returns(get, cutoff):
    # Always switch both price indexes together. Never use the H-series total returns.
    local = cutoff.astimezone(SHANGHAI)
    end = local.date() - timedelta(days=int(local.hour < 16))
    closes, urls = [], []
    for code in ("000905", "000300"):
        url = CSINDEX.format(code=code, start=end - timedelta(days=100), end=end)
        body = json.loads(get(url))
        if body["success"] is not True:
            raise ValueError(f"中证指数 {code} 返回错误")
        series = {}
        for row in body["data"]:
            day = date.fromisoformat(row["tradeDate"])
            price = float(row["close"])
            if row["indexCode"] != code or day in series or not math.isfinite(price) or price <= 0:
                raise ValueError(f"中证指数 {code} 代码、日期或收盘价无效")
            series[day] = price
        closes.append(series)
        urls.append(url)
    return _relative_prices(closes, urls, cutoff)


def _relative_prices(closes, urls, cutoff):
    common = sorted(set(closes[0]) & set(closes[1]))
    # The vendor can return an intraday bar labelled with today's date.
    days = [day for day in common if datetime.combine(day, day_time(16), SHANGHAI) <= cutoff]
    if len(days) < 21:
        raise ValueError("两指数的已完成共同交易日少于 21 日")
    day = days[-1]
    facts = []
    for horizon in (5, 20):
        base = days[-1-horizon]
        a, b = [100 * (series[day] / series[base] - 1) for series in closes]
        facts.append(f"{horizon} 个共同交易日（基日 {base}）中证500 {a:+.2f}%、沪深300 {b:+.2f}%，差 {a-b:+.2f} 个百分点")
    obs = item(f"csi-relative-{day}", "中证500相对沪深300的价格收益",
               f"{day} 收盘中证500 为 {closes[0][day]:.2f} 点、沪深300 为 {closes[1][day]:.2f} 点。" + "。".join(facts) + "。",
               urls[0], datetime.combine(day, day_time(16), SHANGHAI), other_urls=urls[1:])
    obs["recent_closes_500_300"] = {str(d): [closes[0][d], closes[1][d]] for d in days[-25:]}
    return [obs]


def local_receipts(cutoff):
    """Only published revisions count. Moving or editing a report never issues evidence."""
    with (ROOT / "research/receipts/publications.csv").open(encoding="utf-8", newline="") as stream:
        rows = list(csv.DictReader(stream))
    records = []
    seen = set()
    for row in rows:
        sha = row["revision"]
        key = f"repo-{row['study_id']}-{sha[:12]}"
        when = datetime.fromisoformat(row["public_at"])
        if not re.fullmatch("[0-9a-f]{40}", sha) or key in seen or when.tzinfo is None:
            raise ValueError(f"研究回执版本、时间或编号无效 {key}")
        seen.add(key)
        if when <= cutoff:
            records.append(item(key, row["title"], row["fact"],
                                f"{REPO}/blob/{sha}/{row['source_path']}", when))
    return records


def collect_sources(cutoff, start, raw_dir):
    raw_dir.mkdir(parents=True, exist_ok=True)
    names = [*FEEDS, "美国财政部实际利率", "GLD 行情", "中证500与沪深300", "仓库研究回执"]

    def collect(name):
        archive = []
        notes = {}

        def get(url):
            content, receipt = download(url, raw_dir)
            archive.append(receipt)
            return content

        try:
            if name in FEEDS:
                records = parse_feed(get(FEEDS[name]), cutoff)
            elif name == "美国财政部实际利率":
                year = cutoff.year
                years = [year - 1, year] if cutoff.month == 1 else [year]
                urls = [TREASURY + str(number) for number in years]
                records = real_yields([(url, get(url)) for url in urls], cutoff)
            elif name == "中证500与沪深300":
                try:
                    bodies = [(s, get(TENCENT.format(symbol=s))) for s in ("sh000905", "sh000300")]
                except OSError as exc:
                    notes["fallback_reason"] = f"腾讯行情获取失败，改查中证指数公司两条价格指数。{exc}"[:250]
                    records = _official_index_returns(get, cutoff)
                else:
                    records = relative_returns(bodies, cutoff)
            elif name == "GLD 行情":
                records = gold_prices(get(GLD), cutoff)
            else:
                records = local_receipts(cutoff)
            recent = [r for r in records if start < datetime.fromisoformat(r["public_at"]) <= cutoff
                      and ("observation_day" not in r or date.fromisoformat(r["observation_day"]) >= start.date())]
            captured = datetime.now(UTC).isoformat()
            for record in recent:
                record.update(source=name, captured_at=captured, archives=archive, **notes)
            latest = max((datetime.fromisoformat(r["public_at"]) for r in records), default=None)
            return {"source": name, "status": "ok", "latest": latest.isoformat() if latest else None,
                    "count": len(recent), "archives": archive, **notes}, recent
        except (OSError, ValueError, KeyError, IndexError, TypeError, ET.ParseError) as exc:
            return {"source": name, "status": "error", "reason": str(exc)[:250], "archives": archive, **notes}, []

    with ThreadPoolExecutor(max_workers=len(names)) as pool:
        results = list(pool.map(collect, names))
    observations = {entry["key"]: entry for _, entries in results for entry in entries}
    return [report for report, _ in results], observations
