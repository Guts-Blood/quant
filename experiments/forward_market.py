"""Capture a CSI 500 close without backdating price or valuation availability."""

import argparse
import json
import re
import time as wall_time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, time
from hashlib import sha256
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

import duckdb
import exchange_calendars as xc
import numpy as np
import pandas as pd

from .two_year_quotes import QUOTE_COMMIT

CST = ZoneInfo("Asia/Shanghai")
VALUATIONS = "https://datacenter-web.eastmoney.com/api/data/v1/get"
BENCHMARK = "https://www.csindex.com.cn/csindex-home/perf/index-perf"
SOURCE = "https://raw.githubusercontent.com/yangyangzhao0211/ashare-daily/"
WARMUP_ANCHOR = pd.Timestamp("2026-11-19")


def clock():
    return datetime.now(UTC)


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def write_parquet(frame, path):
    with duckdb.connect(config={"threads": 1}) as db:
        db.register("records", frame)
        db.execute("COPY records TO ? (FORMAT PARQUET)", [str(path)])


def read_frame(path):
    with duckdb.connect() as db:
        return db.read_parquet(str(path)).df()


def archive(folder, name, url):
    started = clock()
    req = Request(
        url, headers={"User-Agent": "Mozilla/5.0", "Accept-Encoding": "identity"}
    )
    for attempt in range(3):
        try:
            with urlopen(req, timeout=20) as response:
                data = response.read()
                http_date = response.headers.get("Date")
            break
        except (HTTPError, URLError, TimeoutError, OSError) as exc:
            failure = {
                "url": url,
                "received_at": clock().isoformat(),
                "error": str(exc),
                "attempt": attempt + 1,
            }
            (folder / (name + f".attempt-{attempt + 1}.json")).write_text(
                json.dumps(failure)
            )
            if attempt == 2:
                raise
            wall_time.sleep(attempt + 1)
    finished = clock()
    path = folder / name
    path.write_bytes(data)
    return {
        "file": name,
        "url": url,
        "request_at": started.isoformat(),
        "received_at": finished.isoformat(),
        "http_date": http_date,
        "sha256": digest(path),
    }, data


def symbol(code):
    if code.startswith(("6", "9")):
        return "sh" + code
    if code.startswith(("0", "3")):
        return "sz" + code
    raise ValueError(f"Unsupported listing {code}")


def spot_row(fields, code, target, received):
    if fields[2] != code:
        raise ValueError("Wire ticker mismatch")
    quote_time = datetime.strptime(fields[30], "%Y%m%d%H%M%S").replace(tzinfo=CST)
    price, previous, opening = map(float, fields[3:6])
    high, low = map(float, fields[33:35])
    # Field 35 contains last/aggregate-volume/aggregate-amount (yuan). Shanghai
    # depositary receipts can report units, while ordinary shares report lots.
    pieces = fields[35].split("/")
    amount = float(pieces[2])
    wire_volume = float(fields[36])
    tradable = amount > 0 and wire_volume > 0
    if tradable:
        multipliers = [
            m
            for m in (1, 100)
            if low * 0.998 <= amount / (wire_volume * m) <= high * 1.002
        ]
        if len(multipliers) != 1:
            raise ValueError(f"Ambiguous Tencent volume units {code}")
        volume = wire_volume * multipliers[0]
    else:
        volume = 0
    return {
        "date": target,
        "stock_code": code,
        "name": fields[1],
        "open": opening,
        "high": high,
        "low": low,
        "close": price,
        "preclose": previous,
        "amount": amount,
        "volume": volume,
        "tradable": tradable,
        "is_st": bool(re.match(r"^(?:S\*?ST|\*?ST)", fields[1], re.IGNORECASE)),
        "limit_up": float(fields[47] or "nan"),
        "limit_down": float(fields[48] or "nan"),
        "quote_at": quote_time.isoformat(),
        "quote_ingested_at": received,
        "source": "Tencent dated close",
        "same_session_close": (
            quote_time.date() == target
            and quote_time.time() >= time(15)
            and quote_time <= datetime.fromisoformat(received)
        ),
        "volume_precision": "vendor aggregate volume",
        "quote_source_date": quote_time.date().isoformat(),
    }


def market_capture(session, requested, root):
    capture = clock().strftime("%Y%m%dT%H%M%S%fZ")
    out = root / "market" / session.isoformat() / capture
    out.mkdir(parents=True)
    try:
        return _collect(session, requested, out, capture)
    except Exception as exc:
        (out / "failure.json").write_text(
            json.dumps(
                {
                    "kind": "market",
                    "date": session.isoformat(),
                    "capture_id": capture,
                    "complete": False,
                    "failed_at": clock().isoformat(),
                    "reason": str(exc),
                },
                ensure_ascii=False,
                indent=2,
            )
            + "\n"
        )
        raise


def _collect(session, requested, out, capture):
    local = clock().astimezone(CST)
    calendar = xc.get_calendar("XSHG")
    if pd.Timestamp(session) not in calendar.sessions or session > local.date():
        raise ValueError("Expected completed Shanghai exchange session")
    if session == local.date() and local.time() < time(15):
        raise ValueError("Close has not occurred")
    target = session.isoformat()
    raw = out / "raw"
    raw.mkdir(parents=True)
    codes = sorted(set(requested))
    if len(codes) != len(requested) or not all(
        re.fullmatch(r"[0-9]{6}", c) for c in codes
    ):
        raise ValueError("Duplicate or invalid ticker")
    blocks = [codes[i : i + 65] for i in range(0, len(codes), 65)]
    wire, items, quotes = [], [], []

    def valuations(args):
        i, tickers = args
        terms = ",".join(f'"{c}"' for c in tickers)
        params = {
            "reportName": "RPT_VALUEANALYSIS_DET",
            "columns": "SECURITY_CODE,SECURITY_NAME_ABBR,TRADE_DATE,PE_TTM,TOTAL_MARKET_CAP,CLOSE_PRICE",
            "filter": f"(TRADE_DATE='{target}')(SECURITY_CODE in ({terms}))",
            "pageSize": 100,
            "pageNumber": 1,
            "source": "WEB",
            "client": "WEB",
        }
        receipt, body = archive(
            raw, f"valuations-{i}.json", VALUATIONS + "?" + urlencode(params)
        )
        decoded = json.loads(body)
        result = decoded.get("result")
        if not result and decoded.get("code") != 9201:
            raise ValueError(f"Valuation source failed: {decoded.get('message')}")
        records = [] if not result else result["data"]
        if result and (len(records) != result["count"] or result["pages"] != 1):
            raise ValueError("Truncated daily valuation page")
        if any(
            r["SECURITY_CODE"] not in tickers or r["TRADE_DATE"][:10] != target
            for r in records
        ):
            raise ValueError("Wrong day or symbol in valuation response")
        return receipt, [
            {
                "stock_code": r["SECURITY_CODE"],
                "market_cap": r["TOTAL_MARKET_CAP"],
                "pe_ttm": r["PE_TTM"],
                "valuation_close": r["CLOSE_PRICE"],
                "valuation_ingested_at": receipt["received_at"],
            }
            for r in records
        ]

    def today_quotes(args):
        i, tickers = args
        receipt, body = archive(
            raw,
            f"quotes-{i}.txt",
            "https://qt.gtimg.cn/q=" + ",".join(map(symbol, tickers)),
        )
        rows = []
        for sym, payload in re.findall(
            r'v_((?:sh|sz)\d{6})="([^"]*)"', body.decode("gb18030")
        ):
            code = sym[2:]
            if code not in tickers:
                raise ValueError("Unrequested Tencent symbol")
            fields = payload.split("~")
            if len(fields) >= 49 and fields[30]:
                rows.append(spot_row(fields, code, session, receipt["received_at"]))
        return receipt, rows

    with ThreadPoolExecutor(max_workers=6) as pool:
        for receipt, rows in pool.map(valuations, enumerate(blocks)):
            wire.append(receipt)
            items.extend(rows)
        if session == local.date():
            for receipt, rows in pool.map(today_quotes, enumerate(blocks)):
                wire.append(receipt)
                quotes.extend(rows)
    if session < local.date():
        base = SOURCE + QUOTE_COMMIT + "/data/v5/"
        # A later run may need a more recent repository revision. Resolve and archive
        # its SHA explicitly instead of silently changing the historic baseline source.
        rev = QUOTE_COMMIT
        if target > "2026-11-25":
            git_receipt, body = archive(
                raw,
                "upstream-head.json",
                "https://api.github.com/repos/yangyangzhao0211/ashare-daily/commits/HEAD",
            )
            wire.append(git_receipt)
            rev = json.loads(body)["sha"]
            if not re.fullmatch(r"[0-9a-f]{40}", rev):
                raise ValueError("Bad quote repository revision")
            base = SOURCE + rev + "/data/v5/"
        proof, body = archive(
            raw, "quote-qa.json", base + "quality/" + target + ".json"
        )
        daily, bar_bytes = archive(
            raw, "exchange-day.parquet", base + f"daily/{session.year}/{target}.parquet"
        )
        wire.extend([proof, daily])
        audit = json.loads(body)
        if (
            audit["date"] != target
            or audit["status"] != "complete"
            or audit["sha256"] != sha256(bar_bytes).hexdigest()
        ):
            raise ValueError("Unverified daily price archive")
        bars = read_frame(raw / "exchange-day.parquet")
        bars = bars[bars.symbol.isin(codes)].copy()
        if (
            not pd.to_datetime(bars.date).eq(pd.Timestamp(session)).all()
            or not bars.adjustflag.eq(3).all()
        ):
            raise ValueError("Unexpected adjusted or wrong-date daily bar")
        for row in bars.itertuples():
            if row.symbol == "689009":
                continue
            bp = (
                20
                if row.symbol.startswith(("30", "68"))
                else (5 if row.is_st and target < "2026-07-06" else 10)
            )
            up = (round(row.preclose * 100) * (100 + bp) + 50) // 100 / 100
            down = (round(row.preclose * 100) * (100 - bp) + 50) // 100 / 100
            quotes.append(
                {
                    "date": session,
                    "stock_code": row.symbol,
                    "name": row.name,
                    "open": row.open,
                    "high": row.high,
                    "low": row.low,
                    "close": row.close,
                    "preclose": row.preclose,
                    "volume": row.volume or 0,
                    "amount": row.amount or 0,
                    "tradable": bool(row.trade_status),
                    "is_st": bool(row.is_st),
                    "limit_up": up,
                    "limit_down": down,
                    "quote_at": None,
                    "quote_ingested_at": daily["received_at"],
                    "source": "BaoStock historical archive",
                    "same_session_close": True,
                    "quote_source_date": target,
                    "volume_precision": "shares",
                }
            )
        if "689009" in codes:
            receipt, body = archive(
                raw,
                "cdr.json",
                "https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?"
                + urlencode(
                    {
                        "param": f"sh689009,day,{(pd.Timestamp(session) - pd.Timedelta(days=12)).date()},{target},12,"
                    }
                ),
            )
            wire.append(receipt)
            history = json.loads(body)["data"]["sh689009"]["day"]
            last = history[-1]
            if last[0] != target or len(history) < 2 or len(last) > 7:
                raise ValueError("Missing CDR trade or unrecognized corporate action")
            cash = 0
            if len(last) > 6:
                note = last[6]
                if note["FHcontent"] != "10派" + note["fh_sh"] + "元":
                    raise ValueError(
                        "CDR noncash distribution requires separate reference"
                    )
                cash = float(note["fh_sh"]) / 10
            pre = round(float(history[-2][2]) - cash, 2)
            # Sohu's notional is in ten-thousand yuan, shown to two decimals.
            fina, wire2 = archive(
                raw,
                "cdr-notional.json",
                "https://q.stock.sohu.com/hisHq?"
                + urlencode(
                    {
                        "code": "cn_689009",
                        "start": session.strftime("%Y%m%d"),
                        "end": session.strftime("%Y%m%d"),
                    }
                ),
            )
            wire.append(fina)
            matches = [
                r
                for block in json.loads(wire2)
                if block.get("code") == "cn_689009"
                for r in block.get("hq", [])
                if r[0] == target
            ]
            if len(matches) != 1 or abs(float(matches[0][2]) - float(last[2])) > 0.005:
                raise ValueError("CDR notional does not match the dated close")
            amount = float(matches[0][8]) * 10000
            quotes.append(
                {
                    "date": session,
                    "stock_code": "689009",
                    "name": "九号公司",
                    "open": float(last[1]),
                    "close": float(last[2]),
                    "high": float(last[3]),
                    "low": float(last[4]),
                    "preclose": pre,
                    "volume": float(last[5]),
                    "amount": amount,
                    "tradable": float(last[5]) > 0,
                    "is_st": False,
                    "limit_up": (round(pre * 100) * 120 + 50) // 100 / 100,
                    "limit_down": (round(pre * 100) * 80 + 50) // 100 / 100,
                    "quote_at": None,
                    "quote_ingested_at": fina["received_at"],
                    "source": "Tencent historical CDR",
                    "same_session_close": True,
                    "volume_precision": "shares",
                    "quote_source_date": target,
                }
            )
    frame = pd.DataFrame({"stock_code": codes}).merge(
        pd.DataFrame(quotes), on="stock_code", how="left", validate="one_to_one"
    )
    vals = pd.DataFrame(
        items,
        columns=[
            "stock_code",
            "market_cap",
            "pe_ttm",
            "valuation_close",
            "valuation_ingested_at",
        ],
    )
    frame = frame.merge(vals, on="stock_code", how="left", validate="one_to_one")
    frame["date"] = pd.Timestamp(session)
    frame["adj_return"] = (frame.close / frame.preclose - 1).where(frame.preclose.gt(0))
    frame.loc[frame.tradable.eq(False), ["amount", "volume"]] = 0
    frame["available_at"] = pd.concat(
        [
            pd.to_datetime(frame[c], utc=True)
            for c in ("quote_ingested_at", "valuation_ingested_at")
        ],
        axis=1,
    ).max(axis=1)
    deadline = datetime.combine(session, time(16), tzinfo=CST)
    frame["pricing_match"] = (frame.close - frame.valuation_close).abs().le(0.005)
    frame["valid_row"] = (
        frame.same_session_close.eq(True)
        & frame.pricing_match
        & frame.market_cap.gt(0)
        & frame.close.gt(0)
        & frame.preclose.gt(0)
        & frame.amount.ge(0)
        & frame.volume.ge(0)
        & frame.tradable.notna()
        & frame.is_st.notna()
        & frame.pe_ttm.notna()
        & frame.limit_up.gt(0)
        & frame.limit_down.gt(0)
    )
    frame["strict_cutoff_ok"] = frame.valid_row & frame.available_at.le(deadline)
    write_parquet(frame, out / "market.parquet")
    # Index publication has its own clock and does not enter E/P selection. Keep the
    # final minutes free for sealing the stock signal; the next after-close capture
    # can recover the official close with its actual receipt time.
    remaining_seconds = (deadline - clock()).total_seconds()
    benchmark_windows = () if 0 <= remaining_seconds <= 150 else (3, 16)
    benchmark_note = (
        "Deferred benchmark retrieval near the signal deadline"
        if not benchmark_windows
        else None
    )
    for lookback in benchmark_windows:
        try:
            rec, rawindex = archive(
                raw,
                f"benchmark-{lookback}.json",
                BENCHMARK
                + "?"
                + urlencode(
                    {
                        "indexCode": "H00905",
                        "startDate": calendar.sessions_window(session, -lookback)[
                            0
                        ].strftime("%Y%m%d"),
                        "endDate": session.strftime("%Y%m%d"),
                    }
                ),
            )
            wire.append(rec)
            ix = pd.DataFrame(json.loads(rawindex)["data"]).sort_values("tradeDate")
            ix["return"] = ix.close.pct_change(fill_method=None)
            ix["date"] = pd.to_datetime(ix.tradeDate, format="%Y%m%d")
            prior = calendar.previous_session(session)
            if prior not in ix.date.values:
                raise ValueError("Missing previous benchmark close")
            ix = ix[ix.date.eq(pd.Timestamp(session))].rename(
                columns={"indexCode": "index_code"}
            )
            if (
                len(ix) != 1
                or ix.index_code.iloc[0] != "H00905"
                or not np.isfinite(ix["return"].iloc[0])
            ):
                raise ValueError("Official index value missing for this session")
            ix["ingested_at"] = rec["received_at"]
            write_parquet(
                ix[["date", "index_code", "close", "return", "ingested_at"]],
                out / "benchmark.parquet",
            )
            benchmark_note = None
            break
        except (ValueError, TypeError, KeyError, OSError) as exc:
            benchmark_note = str(exc)
    report = {
        "date": target,
        "capture_id": capture,
        "complete": bool(frame.valid_row.all()),
        "strict_cutoff_ok": bool(frame.strict_cutoff_ok.all() and clock() <= deadline),
        "kind": "market",
        "available_at": frame.available_at.max().isoformat(),
        "ingested_at": clock().isoformat(),
        "requested": len(frame),
        "valid_rows": int(frame.valid_row.sum()),
        "price_rows": int(frame.close.notna().sum()),
        "valuation_rows": int(frame.market_cap.gt(0).sum()),
        "price_agreements": int(frame.pricing_match.sum()),
        "strict_row_count": int(frame.strict_cutoff_ok.sum()),
        "benchmark_issue": benchmark_note,
        "sources": wire,
        "files": {p.name: digest(p) for p in out.glob("*.parquet")},
    }
    (out / "manifest.json").write_text(
        json.dumps(report, indent=2, ensure_ascii=False) + "\n"
    )
    return out


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("date", type=date.fromisoformat)
    p.add_argument("--roster", type=Path, required=True)
    p.add_argument("--root", type=Path, default=Path("datasets/ep_forward"))
    a = p.parse_args()
    roster = (
        read_frame(a.roster)
        if a.roster.suffix == ".parquet"
        else pd.read_csv(a.roster, dtype={"stock_code": str})
    )
    if "date" in roster:
        roster = roster[pd.to_datetime(roster.date).eq(pd.Timestamp(a.date))]
    if len(roster) < 500:
        raise ValueError("Expected all 500 members, optionally with held securities")
    print(market_capture(a.date, roster.stock_code.tolist(), a.root))


if __name__ == "__main__":
    main()
