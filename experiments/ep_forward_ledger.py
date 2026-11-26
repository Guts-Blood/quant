"""Seal observed CSI 500 E/P signals, then settle six paper books on the next session."""

from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, time
from decimal import Decimal
from functools import lru_cache
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import exchange_calendars as xc
import numpy as np
import pandas as pd

from .market_version import checksum
from .two_year_rankings import (
    CONTROLS,
    EXECUTION,
    ROOT,
    TABLES,
    MarketTape,
    pair_control,
    read_frame,
    replay,
    retain,
)

CST = ZoneInfo("Asia/Shanghai")
PROTOCOL = ROOT / "configs/market-data/ep-forward.json"
MARKET_COLS = [
    "open",
    "close",
    "volume",
    "preclose",
    "tradable",
    "limit_down",
    "limit_up",
    "industry",
    "action",
    "cash_per_share",
    "pay_date",
    "share_ratio",
    "share_listing_date",
]


def canonical(value):
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )


def digest(value):
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def local(value):
    stamp = datetime.fromisoformat(str(value))
    if stamp.tzinfo is None:
        raise ValueError("Source timestamps must carry a timezone")
    return stamp.astimezone(CST)


def implementation_pin():
    paths = [
        Path(__file__),
        ROOT / "experiments/two_year_rankings.py",
        ROOT / "src/factorlab/backtest/engine.py",
        ROOT / "src/factorlab/backtest/daily.py",
    ]
    return digest({p.name: checksum(p) for p in paths})


def system_time():
    return datetime.now(CST)


@lru_cache(maxsize=1)
def calendar():
    return xc.get_calendar("XSHG")


def adjacent(day, step):
    return calendar().session_offset(day, step).date().isoformat()


def verify_protocol():
    data = json.loads(PROTOCOL.read_bytes())
    for name, pin in data["source_sha256"].items():
        source = ROOT / name
        if name.startswith("configs/") and checksum(source) != pin:
            raise ValueError(f"Frozen dependency changed: {name}")
    return data


@contextmanager
def ledger(path, protocol, writable):
    if not writable and not path.exists():
        yield None
        return
    if writable:
        path.parent.mkdir(parents=True, exist_ok=True)
    uri = path.resolve().as_uri() + ("?mode=rwc" if writable else "?mode=ro")
    db = sqlite3.connect(uri, uri=True, timeout=30, isolation_level=None)
    try:
        if writable:
            db.execute("PRAGMA synchronous=FULL")
            db.execute("BEGIN IMMEDIATE")
            db.execute(
                "CREATE TABLE IF NOT EXISTS registration(pin TEXT NOT NULL UNIQUE)"
            )
            db.execute("""CREATE TABLE IF NOT EXISTS events (
                seq INTEGER PRIMARY KEY, kind TEXT NOT NULL, session TEXT NOT NULL, payload TEXT NOT NULL,
                parent TEXT NOT NULL, hash TEXT NOT NULL UNIQUE, UNIQUE(kind,session))""")
            for table in ("registration", "events"):
                for operation in ("UPDATE", "DELETE"):
                    db.execute(f"""CREATE TRIGGER IF NOT EXISTS no_{operation}_{table}
                      BEFORE {operation} ON {table} BEGIN SELECT RAISE(ABORT, 'immutable journal'); END""")
            if db.execute("SELECT count(*) FROM registration").fetchone()[0] == 0:
                db.execute("INSERT INTO registration VALUES (?)", (digest(protocol),))
        if (
            not writable
            and not db.execute("SELECT name FROM sqlite_master LIMIT 1").fetchone()
        ):
            yield None
            return
        if db.execute("SELECT pin FROM registration").fetchall() != [
            (digest(protocol),)
        ]:
            raise ValueError("Protocol does not match ledger registration")
        yield db
        if writable:
            db.commit()
    finally:
        db.close()


def events(db, protocol):
    tip = digest(protocol)
    result = []
    if db is not None:
        for seq, kind, day, payload, parent, token in db.execute(
            "SELECT * FROM events ORDER BY seq"
        ):
            row = json.loads(payload)
            expected = digest([tip, len(result) + 1, kind, day, row])
            if tip != parent or expected != token or seq != len(result) + 1:
                raise ValueError("Broken journal order or hash chain")
            tip = token
            result.append((kind, day, row))
    return result, tip


def append(db, history, tip, kind, day, record):
    seq = len(history) + 1
    token = digest([tip, seq, kind, day, record])
    db.execute(
        "INSERT INTO events VALUES (?,?,?,?,?,?)",
        (seq, kind, day, canonical(record), tip, token),
    )
    return token


def read_bundle(folder, kind):
    raw = (folder / "manifest.json").read_bytes()
    m = json.loads(raw)
    day = m["date"]
    if day != pd.Timestamp(day).date().isoformat() or not calendar().is_session(day):
        raise ValueError(f"Not an XSHG session: {day}")
    if m["kind"] != kind:
        raise ValueError(f"Expected {kind} input")
    name = "panel.parquet" if kind == "signal" else "execution.parquet"
    pin = m["files"][name]
    file = folder / name
    if checksum(file) != pin:
        raise ValueError("Input bytes do not match the source manifest")
    df = read_frame(file)
    if checksum(file) != pin or (folder / "manifest.json").read_bytes() != raw:
        raise ValueError("Source bundle changed during read")
    df["date"] = pd.to_datetime(df.date)
    if df.date.dt.tz is not None or not (df.date == df.date.dt.normalize()).all():
        raise ValueError("Market session labels must be local calendar dates")
    if (
        not df.stock_code.astype(str).str.fullmatch(r"[0-9]{6}").all()
        or df.duplicated(["date", "stock_code"]).any()
    ):
        raise ValueError("Invalid security-session keys")
    if df.date.max() != pd.Timestamp(day) or (df.date.gt(pd.Timestamp(day))).any():
        raise ValueError("Missing requested date or future observations")
    available, ingested = local(m["available_at"]), local(m["ingested_at"])
    return m, df, day, available, ingested, hashlib.sha256(raw).hexdigest()


def timing_ok(day, available, ingested, captured, protocol):
    current = captured.astimezone(CST)
    close = datetime.combine(pd.Timestamp(day).date(), time(15), CST)
    cutoff = datetime.combine(
        pd.Timestamp(day).date(), time.fromisoformat(protocol["signal_time"]), CST
    )
    return (
        close <= available <= current <= cutoff
        and close <= ingested <= current
        and day >= protocol["first_signal_date"]
        and current >= local(protocol["registered_at"])
    )


def score_day(frame, day, cfg, protocol, previous):
    n = cfg["min_history"]
    dates = calendar().sessions_window(day, -n)
    frame = frame[frame.date.isin(dates)].copy()
    if sorted(frame.date.unique()) != list(dates):
        raise ValueError(
            "Need all 61 consecutive XSHG sessions through the signal close"
        )
    close = frame.pivot(index="date", columns="stock_code", values="close")
    tradable = frame.pivot(index="date", columns="stock_code", values="tradable").eq(
        True
    )
    history = (close.gt(0) & tradable).sum()
    liquid = frame.pivot(index="date", columns="stock_code", values="amount").tail(
        cfg["liquidity_window"]
    )
    liquidity = liquid.mean().where(liquid.notna().all())
    rets = frame.pivot(index="date", columns="stock_code", values="adj_return").tail(
        cfg["volatility_window"]
    )
    lowvol = rets.std().where(rets.notna().all())
    last = frame.loc[frame.date.eq(day)].set_index("stock_code").sort_index()
    if last.member.eq(True).sum() != 500:
        raise ValueError("Signal close must contain 500 unique active members")
    s = last[
        last.member.eq(True)
        & last.tradable.eq(True)
        & last.is_st.eq(False)
        & last.close.gt(0)
        & last.market_cap.gt(0)
        & np.isfinite(last.market_cap)
        & last.industry.notna()
        & last.industry.astype(str).str.strip().ne("")
    ].copy()
    s["liquidity"] = liquidity
    s = s.loc[s.index.intersection(history.index[history.ge(n)])]
    s = s.loc[
        s.liquidity.ge(cfg["min_mean_amount"]) & lowvol.reindex(s.index).notna()
    ].copy()
    pe = s.pe_ttm.where(s.pe_ttm.gt(0))
    s["value"] = (1 / pe).rank(pct=True, na_option="top")
    g = s.groupby("industry")
    s["size_rank"] = g.market_cap.rank(pct=True)
    s["liquid_rank"] = g.liquidity.rank(pct=True)
    prev = previous or {}
    chosen = {}
    for sector, slots in protocol["seats"].items():
        names = (
            s[s.industry.eq(sector)]
            .sort_values("value", ascending=False, kind="stable")
            .index.tolist()
        )
        chosen[sector] = retain(names, prev.get("chosen", {}).get(sector, []), slots)
    treated = [name for names in chosen.values() for name in names]
    pairs = {}
    for k, arm in enumerate(CONTROLS, 1):
        pairs[arm], _ = pair_control(
            s, treated, prev.get("pairs", {}).get(arm, {}), k, day
        )
    targets = {
        "industry_value": treated,
        **{arm: list(mapping.values()) for arm, mapping in pairs.items()},
    }
    wanted = set().union(*[set(v) for v in targets.values()])
    sizing = {}
    for row in last.itertuples():
        if (
            pd.notna(row.close)
            and row.close > 0
            and pd.notna(row.volume)
            and row.volume >= 0
        ):
            if row.volume != int(row.volume):
                raise ValueError("Volume must be whole shares")
            sizing[row.Index] = [
                float(row.close),
                int(row.volume),
                str(row.industry) if pd.notna(row.industry) else "",
            ]
    if not wanted <= sizing.keys():
        raise ValueError("Selected security lacks a previous close or volume")
    return {
        "chosen": chosen,
        "pairs": pairs,
        "targets": targets,
        "sizing": sizing,
        "eligible": len(s),
        "members": 500,
    }


def sealed_inputs(frame, day, available, ingested, stamp, manifest, protocol):
    current = stamp.astimezone(CST)
    if available > current or ingested > current:
        raise ValueError("Input provenance lies in the future")
    latest = frame[frame.date.eq(day)]
    for field in (
        "available_at",
        "ingested_at",
        "quote_at",
        "quote_ingested_at",
        "valuation_ingested_at",
        "source_observed_at",
    ):
        if field in frame:
            values = frame[field].dropna()
            if not values.empty:
                if not all(pd.Timestamp(v).tzinfo is not None for v in values.unique()):
                    raise ValueError(f"Timezone missing from {field}")
                maximum = pd.to_datetime(values, utc=True).max().to_pydatetime()
                if maximum > current or maximum > max(available, ingested):
                    raise ValueError(f"Uncovered input timestamp: {field}")
    members = latest[latest.member.eq(True)]
    row_ok = (
        "strict_cutoff_ok" not in members or members.strict_cutoff_ok.eq(True).all()
    )
    return bool(
        manifest.get("complete") is True
        and manifest.get("strict_cutoff_ok") is True
        and manifest.get("rehearsal") is not True
        and row_ok
        and timing_ok(day, available, ingested, current, protocol)
    )


def seal(db_path, folder, *, preview=False):
    protocol = verify_protocol()
    m, frame, day, available, ingested, source = read_bundle(folder, "signal")
    # Preview opens an existing database in read-only mode. It can also run before registration.
    with ledger(db_path, protocol, not preview) as db:
        history, tip = events(db, protocol)
        version = implementation_pin()
        if not preview and any(
            r["implementation_sha256"] != version for _, _, r in history
        ):
            raise ValueError(
                "Frozen implementation does not match the observed journal"
            )
        previous = [(d, r) for k, d, r in history if k == "signal" and d < day]
        same = next((r for k, d, r in history if k == "signal" and d == day), None)
        if same and not preview:
            if same["manifest_sha256"] != source:
                raise ValueError("Signal already sealed with different input")
            return {"status": "already_sealed", "date": day, "record": same}
        if not preview and any(d > day for _, d, _ in history):
            raise ValueError("Cannot insert a signal into a later journal")
        model = score_day(
            frame,
            day,
            json.loads(EXECUTION.read_bytes()),
            protocol,
            previous[-1][1] if previous else None,
        )
        now = system_time()
        ok = sealed_inputs(frame, day, available, ingested, now, m, protocol)
        if not preview and not ok:
            raise ValueError(
                "Cannot seal a late, incomplete, backdated or rehearsal signal"
            )
        record = {
            **model,
            "date": day,
            "trade_date": adjacent(day, 1),
            "manifest_sha256": source,
            "input_hashes": m["files"],
            "implementation_sha256": version,
            "sealed_at": now.isoformat(),
            "protocol_sha256": digest(protocol),
        }
        if preview:
            return {
                "status": "rehearsal",
                "would_meet_live_cutoff": ok,
                "record": record,
            }
        # Evaluate wall time once more immediately before inserting the immutable decision.
        written = system_time()
        if not timing_ok(day, available, ingested, written, protocol):
            raise ValueError("Cutoff elapsed before sealing")
        record["sealed_at"] = written.isoformat()
        token = append(db, history, tip, "signal", day, record)
        if not timing_ok(day, available, ingested, system_time(), protocol):
            raise ValueError("Cutoff elapsed before finalizing the signal")
        return {
            "status": "sealed",
            "date": day,
            "target_hash": digest(record["targets"]),
            "event_hash": token,
        }


def latest_codes(history, on=None):
    settled = [r for k, d, r in history if k == "settlement" and (on is None or d < on)]
    stocks = {row["code"] for row in settled[-1]["holdings"]} if settled else set()
    sig = [
        r
        for k, d, r in history
        if k == "signal" and (on is None or r["trade_date"] == on)
    ]
    if sig:
        stocks.update(code for names in sig[-1]["targets"].values() for code in names)
    return stocks


class SizingTape:
    def __init__(self, signals):
        self.sizing = {pd.Timestamp(day): row["sizing"] for day, row in signals.items()}

    def get(self, day, code):
        row = self.sizing.get(day, {}).get(code)
        if row is None:
            return None
        return SimpleNamespace(
            info=SimpleNamespace(close=Decimal(str(row[0]))), volume=row[1]
        )


def json_frame(frame):
    return json.loads(
        frame.to_json(
            orient="records", date_format="iso", date_unit="ms", double_precision=15
        )
    )


def execution_input(frame, day, held_or_targeted, signals, previous):
    if (
        not frame.date.eq(day).all()
        or frame.member.eq(True).sum() != 500
        or not frame.member.isin([True, False]).all()
    ):
        raise ValueError(
            "Expected one execution session and 500 unique effective members"
        )
    if frame.duplicated("stock_code").any():
        raise ValueError("Duplicated execution rows")
    last = frame.set_index("stock_code")
    if not held_or_targeted <= set(last.index):
        raise ValueError(
            f"Missing execution coverage: {sorted(held_or_targeted - set(last.index))}"
        )
    cols = set(MARKET_COLS) - {"industry"}
    if not cols <= set(last.columns) or "limit_exempt" not in last:
        raise ValueError(
            f"Incomplete execution fields: {sorted(cols - set(last.columns))}"
        )
    prices = last.reindex(sorted(held_or_targeted)).copy()
    if not prices.empty:
        if (
            not prices.tradable.isin([True, False]).all()
            or not prices.limit_exempt.isin([True, False]).all()
        ):
            raise ValueError("Unknown trade status or limit regime")
        if (
            not prices.close.gt(0).all()
            or not prices.preclose.gt(0).all()
            or not prices.volume.ge(0).all()
        ):
            raise ValueError("Missing execution marks, volume or reference price")
        traded = prices.tradable.eq(True)
        bounded = ~prices.limit_exempt.eq(True)
        if not prices.loc[traded, "open"].gt(0).all():
            raise ValueError("Tradable instrument lacks raw open")
        for field in ("close", "open"):
            scope = bounded & (traded if field == "open" else True)
            if (
                not prices.loc[scope, field]
                .between(prices.loc[scope, "limit_down"], prices.loc[scope, "limit_up"])
                .all()
            ):
                raise ValueError("Invalid exchange price bounds")
        cash = prices.action.isin(["cash", "cash_stock"])
        share = prices.action.isin(["stock", "shares", "cash_stock"])
        if (
            not prices.loc[cash, "cash_per_share"].gt(0).all()
            or not prices.loc[share, "share_ratio"].gt(0).all()
            or not prices.loc[~cash, "cash_per_share"].fillna(0).eq(0).all()
            or not prices.loc[~share, "share_ratio"].fillna(0).eq(0).all()
        ):
            raise ValueError("Mismatch between distribution type and per-share terms")
        for mask, field in ((cash, "pay_date"), (share, "share_listing_date")):
            if not pd.to_datetime(prices.loc[mask, field]).ge(pd.Timestamp(day)).all():
                raise ValueError("Missing or invalid distribution settlement date")
        if not prices.action.isin(
            ["none", "cash", "stock", "shares", "cash_stock"]
        ).all():
            raise ValueError(
                "Unverified corporate action for held or targeted instrument"
            )
        if "action_status" in prices and not prices.action_status.eq("ok").all():
            raise ValueError("Corporate-action evidence incomplete")
        if ("strict_ready" in prices and not prices.strict_ready.eq(True).all()) or (
            "execution_ok" in prices and not prices.execution_ok.eq(True).all()
        ):
            raise ValueError("Execution evidence incomplete")
    # Attribution uses the last known signal classification if the execution source only provides prices.
    sector = {r["code"]: r["industry"] for r in previous.get("holdings", [])}
    if signals:
        sector.update(
            {code: data[2] for code, data in signals["sizing"].items() if data[2]}
        )
    derived = pd.Series(prices.index.map(sector), index=prices.index)
    prices["industry"] = (
        prices.industry.fillna(derived) if "industry" in prices else derived
    )
    if not prices.empty and prices.industry.isna().any():
        raise ValueError("Missing industry for tracked instrument")
    rows = json_frame(prices[MARKET_COLS].reset_index())
    return rows, sorted(frame.loc[frame.member.eq(True), "stock_code"])


def computed_day(history, current, protocol):
    settlements = [(d, r) for k, d, r in history if k == "settlement"]
    signals = {d: r for k, d, r in history if k == "signal"}
    all_days = [*settlements, (current["date"], current)]
    calendar_dates = pd.DatetimeIndex(
        [
            pd.Timestamp(adjacent(all_days[0][0], -1)),
            *[pd.Timestamp(d) for d, _ in all_days],
        ]
    )
    prices = []
    books = {arm: {} for arm in protocol["arms"]}
    for d, rec in all_days:
        trade = pd.Timestamp(d)
        signal = signals.get(adjacent(d, -1))
        members = set(rec["members"])
        for arm, target_history in books.items():
            target = None
            if signal:
                raw = (
                    signal["targets"][arm]
                    if arm == "industry_value"
                    else [
                        peer
                        for treated, peer in signal["pairs"][arm].items()
                        if treated in members
                    ]
                )
                target = [c for c in raw if c in members]
            target_history[trade] = target
        prices.extend({**row, "date": trade} for row in rec["bars"])
    frame = pd.DataFrame(prices, columns=["date", "stock_code", *MARKET_COLS])
    tape = MarketTape(frame.set_index(["date", "stock_code"]))
    sizing = SizingTape(signals)
    cfg = json.loads(EXECUTION.read_bytes())
    report = {k: [] for k in TABLES}
    for arm, targets in books.items():
        outputs = replay(
            arm, targets, tape, calendar_dates, cfg, "strict", sizing_tape=sizing
        )
        for key, records in zip(TABLES, outputs):
            df = pd.DataFrame(
                (r for r in records if r[0] == calendar_dates[-1]), columns=TABLES[key]
            )
            report[key].extend(json_frame(df))
        if settlements:
            prior = next(v for v in settlements[-1][1]["daily"] if v["arm"] == arm)
            if outputs[0][-2][2] != prior["nav"]:
                raise ValueError(f"Historical book did not reproduce: {arm}")
    return report


def settle(db_path, folder):
    protocol = verify_protocol()
    m, frame, day, available, ingested, source = read_bundle(folder, "execution")
    with ledger(db_path, protocol, True) as db:
        history, tip = events(db, protocol)
        version = implementation_pin()
        if any(r["implementation_sha256"] != version for _, _, r in history):
            raise ValueError(
                "Frozen implementation does not match the observed journal"
            )
        previous = [(d, r) for k, d, r in history if k == "settlement"]
        already = next((r for d, r in previous if d == day), None)
        if already:
            if already["manifest_sha256"] != source:
                raise ValueError("Conflicting source for a booked day")
            return {
                "status": "already_settled",
                "date": day,
                "official_observation": already["official_observation"],
            }
        now = system_time().astimezone(CST)
        close = datetime.combine(pd.Timestamp(day).date(), time(15), CST)
        if not (
            m.get("complete") is True
            and m.get("rehearsal") is not True
            and close <= available <= now
            and close <= ingested <= now
        ):
            raise ValueError(
                "Late-market information is future, incomplete, simulated or not yet closed"
            )
        for field in (
            "quote_at",
            "quote_ingested_at",
            "source_observed_at",
            "available_at",
            "ingested_at",
        ):
            if field in frame:
                values = frame[field].dropna()
                if not values.empty:
                    if any(pd.Timestamp(v).tzinfo is None for v in values.unique()):
                        raise ValueError(f"Timezone missing from execution {field}")
                    if pd.to_datetime(values, utc=True).max() > min(
                        now, max(available, ingested)
                    ):
                        raise ValueError(f"Future execution evidence: {field}")
        signals = {d: r for k, d, r in history if k == "signal"}
        if not signals:
            return {
                "status": "awaiting_first_sealed_signal",
                "date": day,
                "official_observation": False,
            }
        expected = (
            adjacent(previous[-1][0], 1)
            if previous
            else min(r["trade_date"] for r in signals.values())
        )
        if day != expected:
            raise ValueError(f"Next unsettled exchange session is {expected}")
        signal = signals.get(adjacent(day, -1))
        rows, members = execution_input(
            frame,
            day,
            latest_codes(history, day),
            signal,
            previous[-1][1] if previous else {},
        )
        record = {
            "date": day,
            "booked_at": now.isoformat(),
            "manifest_sha256": source,
            "input_hashes": m["files"],
            "implementation_sha256": version,
            "bars": rows,
            "members": members,
            "signal_hash": digest(signal) if signal else None,
        }
        report = computed_day(history, record, protocol)
        observed = bool(
            signal
            and all(signal["targets"].values())
            and all(row["equity"] > 0 for row in report["daily"])
        )
        record.update(report)
        record["official_observation"] = observed
        token = append(db, history, tip, "settlement", day, record)
        return {
            "status": "settled",
            "date": day,
            "event_hash": token,
            "official_observation": observed,
            "daily": report["daily"],
        }


def status(db_path, needed=False, on=None, register=False):
    protocol = verify_protocol()
    with ledger(db_path, protocol, register) as db:
        history, tip = events(db, protocol)
        if needed:
            return {"required_codes": sorted(latest_codes(history, on))}
        books = [row for kind, _, row in history if kind == "settlement"]
        signals = [row for kind, _, row in history if kind == "signal"]
        first_trade = min((r["trade_date"] for r in signals), default=None)
        last = books[-1] if books else None
        return {
            "study_id": protocol["study_id"],
            "first_signal_date": protocol["first_signal_date"],
            "sealed_signals": len(signals),
            "last_signal": signals[-1]["date"] if signals else None,
            "settled_sessions": len(books),
            "official_observations": sum(r["official_observation"] for r in books),
            "last_settlement": last["date"] if last else None,
            "next_settlement": adjacent(last["date"], 1) if last else first_trade,
            "daily": last["daily"]
            if last
            else [
                {
                    "arm": k,
                    "nav": protocol["initial_cash"],
                    "cash": protocol["initial_cash"],
                    "equity": 0,
                    "return": None,
                }
                for k in protocol["arms"]
            ],
            "event_chain": tip,
            "protocol_sha256": digest(protocol),
        }


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument(
        "command", choices=["init", "preview", "seal", "settle", "status", "needed"]
    )
    p.add_argument("--db", type=Path, required=True)
    p.add_argument("--bundle", type=Path)
    p.add_argument("--day", help="Optional trade day for required codes")
    p.add_argument("--out", type=Path, help="Write canonical JSON in a new file")
    a = p.parse_args()
    if a.command in ("seal", "preview", "settle"):
        if not a.bundle:
            p.error("--bundle is required")
        result = (
            settle(a.db, a.bundle)
            if a.command == "settle"
            else seal(a.db, a.bundle, preview=a.command == "preview")
        )
    else:
        result = status(
            a.db, needed=a.command == "needed", on=a.day, register=a.command == "init"
        )
    if a.out:
        a.out.parent.mkdir(parents=True, exist_ok=True)
        with a.out.open("x", encoding="utf-8") as f:
            f.write(canonical(result) + "\n")
    else:
        print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
