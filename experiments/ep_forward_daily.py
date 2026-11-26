"""Run one Shanghai close: seal first, then reconcile outstanding paper sessions."""

import argparse
import fcntl
import json
import sqlite3
import time as wall_time
from datetime import date, datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd

from . import ep_forward_ledger as journal
from . import forward_execution
from .ep_forward_report import summarize
from .market_version import checksum

ZONE = ZoneInfo("Asia/Shanghai")


def now():
    return datetime.now(ZONE)


def receipt(folder, label, payload):
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{now():%H%M%S%f}-{label}.json"
    with path.open("x") as stream:
        json.dump(
            payload, stream, indent=2, ensure_ascii=False, allow_nan=False, default=str
        )
    return path


def roster_for(day, root):
    from .forward_roster import capture_context

    folder = root / "context" / str(day)
    for manifest in sorted(folder.glob("*/roster_manifest.json")):
        if (manifest.parent / "roster.csv").is_file():
            capture_context(day, manifest.parent)
            return manifest.parent
    dest = folder / now().strftime("%Y%m%dT%H%M%S%f")
    dest.mkdir(parents=True)
    capture_context(day, dest)
    return dest


def collect_market(day, root, roster, needed):
    from .forward_market import market_capture

    codes = set(
        pd.read_csv(roster / "roster.csv", dtype={"stock_code": str}).stock_code
    )
    return market_capture(day, sorted(codes | set(needed)), root)


def market_for_marks(day, root, wanted, roster=None, fallback_codes=()):
    from .forward_market import market_capture, read_frame

    for m in sorted((root / "market" / str(day)).glob("*/manifest.json")):
        meta = json.loads(m.read_bytes())
        path = m.parent / "market.parquet"
        if path.exists() and checksum(path) == meta["files"].get(path.name):
            rows = read_frame(path)
            usable = rows.stock_code[rows.valid_row.eq(True)]
            if set(wanted) <= set(usable):
                return m.parent
    if roster is None:
        return market_capture(day, sorted(set(wanted) or set(fallback_codes)), root)
    return collect_market(day, root, roster, wanted)


def mark_through(day, root, db, log):
    results = []
    while True:
        state = journal.status(db)
        requested = state["next_settlement"]
        if not requested or date.fromisoformat(requested) > day:
            return results
        session = date.fromisoformat(requested)
        previous = date.fromisoformat(journal.adjacent(requested, -1))
        roster = roster_for(session, root)
        required = journal.status(db, needed=True, on=requested)["required_codes"]
        names = set(pd.read_csv(roster / "roster.csv", dtype=str).stock_code) | set(
            required
        )
        evidence = root / "settlement_inputs" / requested
        evidence.mkdir(parents=True, exist_ok=True)
        codes = evidence / (now().strftime("%H%M%S%f") + "-codes.csv")
        pd.DataFrame({"stock_code": sorted(names)}).to_csv(codes, index=False)
        market = market_for_marks(session, root, required, roster)
        prior = market_for_marks(previous, root, required, fallback_codes=names)
        terms = forward_execution.collect(codes, session, root / "actions")
        bundle = forward_execution.assemble(
            session,
            market / "market.parquet",
            prior / "market.parquet",
            terms / "actions.parquet",
            roster / "roster.csv",
            [],
            root / "execution",
            required_codes=set(required),
        )
        settled = journal.settle(db, bundle)
        results.append(
            {"date": requested, "status": settled["status"], "bundle": str(bundle)}
        )
        receipt(log, "booked", results[-1])


def backup_ledger(db, day, tip):
    backup = db.parent / "backups" / f"{day}-{tip}.sqlite3"
    backup.parent.mkdir(exist_ok=True)
    if not backup.exists():
        tmp = backup.with_suffix(".partial")
        with sqlite3.connect(db) as src, sqlite3.connect(tmp) as dest:
            src.backup(dest)
        if journal.status(tmp)["event_chain"] != tip:
            raise ValueError("Backup failed ledger-chain verification")
        tmp.replace(backup)
    return backup


def run(root, rehearsal=False):
    from .forward_signal import build_snapshot

    day = now().date()
    if not journal.calendar().is_session(str(day)):
        return {"date": str(day), "status": "market_closed"}
    db = root / "ledger.sqlite3"
    # If an existing study loses its local ledger, never recreate the books silently.
    if not db.is_file():
        raise ValueError(
            "Registered ledger missing; restore its latest verified local backup"
        )
    state = journal.status(db)
    first = date.fromisoformat(state["first_signal_date"])
    if not rehearsal and day < first:
        backup_ledger(db, day, state["event_chain"])
        return {
            "date": str(day),
            "status": "registered_waiting_for_first_signal",
            "first_signal": str(first),
        }
    if now().time() < time(15):
        return {"date": str(day), "status": "market_not_yet_closed"}
    report = {"date": str(day), "rehearsal": rehearsal}
    log = root / "runs" / str(day)
    end = datetime.combine(day, time(16), ZONE)
    while True:
        try:
            if not rehearsal and state["last_signal"] == str(day):
                report["signal"] = "already_sealed"
                break
            if not rehearsal and now() > end:
                report["signal"] = "missed_cutoff"
                break
            sealed = root / "snapshots" / str(day)
            if not rehearsal and (sealed / "manifest.json").exists():
                snapshot = sealed
            else:
                context = roster_for(day, root)
                needed = journal.status(db, needed=True, on=str(day))["required_codes"]
                market = collect_market(day, root, context, needed)
                snapshot = build_snapshot(
                    day,
                    root,
                    market,
                    context,
                    Path("datasets/two_year/panel.parquet"),
                    rehearsal=rehearsal,
                )
            outcome = journal.seal(db, snapshot, preview=rehearsal)
            report.update({"signal": outcome["status"], "snapshot": str(snapshot)})
            if rehearsal:
                receipt(log, "preview", outcome)
                report["eligible"] = outcome["record"]["eligible"]
            break
        except (ValueError, OSError, KeyError, RuntimeError) as exc:
            receipt(log, "signal-attempt", {"error": str(exc)})
            if rehearsal or now() + timedelta(seconds=50) > end:
                report.update({"signal": "incomplete", "signal_error": str(exc)})
                break
            wall_time.sleep(45)
    if not rehearsal:
        try:
            report["settlements"] = mark_through(day, root, db, log)
        except (ValueError, OSError, KeyError, RuntimeError) as exc:
            report["settlement_pending"] = str(exc)
    status = journal.status(db)
    report.update(
        {
            k: status[k]
            for k in (
                "last_signal",
                "last_settlement",
                "sealed_signals",
                "settled_sessions",
                "event_chain",
            )
        }
    )
    report["metrics"] = summarize(root, day)
    receipt(log, "run", report)
    # A SQLite backup is transaction-consistent even when the original uses WAL.
    if not rehearsal:
        backup_ledger(db, day, status["event_chain"])
    return report


if __name__ == "__main__":
    args = argparse.ArgumentParser(description=__doc__)
    args.add_argument("--root", type=Path, default=Path("datasets/ep_forward"))
    args.add_argument("--rehearsal", action="store_true")
    a = args.parse_args()
    a.root.mkdir(parents=True, exist_ok=True)
    with (a.root / ".daily.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        print(
            json.dumps(
                run(a.root, a.rehearsal), ensure_ascii=False, indent=2, default=str
            )
        )
