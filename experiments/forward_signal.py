"""Assemble a cutoff-aware ranking panel from a specified close capture and filed roster."""

import argparse
import json
import os
import tempfile
from datetime import date, datetime, time
from pathlib import Path

import duckdb
import exchange_calendars as xc
import pandas as pd

from .forward_market import (
    CST,
    WARMUP_ANCHOR,
    clock,
    digest,
    market_capture,
    read_frame,
    write_parquet,
)

WARM_FIELDS = [
    "date",
    "stock_code",
    "close",
    "amount",
    "volume",
    "tradable",
    "adj_return",
]


def manifest(folder, kind, when):
    bundle = json.loads((folder / "manifest.json").read_bytes())
    if bundle["kind"] != kind or bundle["date"] != when:
        raise ValueError(f"Unexpected {kind} day in {folder}")
    for name, hash_ in bundle["files"].items():
        if digest(folder / name) != hash_:
            raise ValueError(f"Changed {name} in {folder}")
    if kind == "market":
        for raw in bundle["sources"]:
            if digest(folder / "raw" / raw["file"]) != raw["sha256"]:
                raise ValueError(f"Market source changed in {folder}")
    return bundle


def source_record(path):
    return {"path": str(path.resolve()), "sha256": digest(path)}


def warmup(day, root, as_of, required_codes):
    """Prefer timely source archives. Complete historical backfills may supply past features only."""
    eligible = []
    for candidate in (root / "market" / day).glob("*/manifest.json"):
        bundle = json.loads(candidate.read_bytes())
        if (
            bundle.get("kind") != "market"
            or bundle.get("date") != day
            or not bundle.get("complete")
            or bundle.get("requested", 0) < 500
            or datetime.fromisoformat(bundle["ingested_at"]) > min(as_of, clock())
        ):
            continue
        eligible.append(
            (not bool(bundle.get("strict_cutoff_ok")), bundle["ingested_at"], candidate)
        )
    for _, _, candidate in sorted(eligible):
        bundle = manifest(candidate.parent, "market", day)
        panel = read_frame(candidate.parent / "market.parquet")
        if not pd.to_datetime(panel.date).eq(pd.Timestamp(day)).all():
            raise ValueError(f"Warmup date mismatch on {day}")
        if (
            required_codes.issubset(set(panel.stock_code))
            and panel.stock_code.nunique() >= 500
        ):
            return (
                panel[WARM_FIELDS],
                source_record(candidate),
                datetime.fromisoformat(bundle["ingested_at"]),
            )
    if date.fromisoformat(day) >= clock().astimezone(CST).date() or clock() > as_of:
        raise ValueError(f"No known complete warmup for {day}")
    backfill = market_capture(date.fromisoformat(day), sorted(required_codes), root)
    bundle = manifest(backfill, "market", day)
    stamp = datetime.fromisoformat(bundle["ingested_at"])
    if stamp > as_of:
        raise ValueError("Historical warmup first acquired after decision cutoff")
    panel = read_frame(backfill / "market.parquet")
    if (
        set(panel.stock_code) != required_codes
        or not pd.to_datetime(panel.date).eq(pd.Timestamp(day)).all()
    ):
        raise ValueError("Historical backfill did not address all requested stocks")
    # The complete published BaoStock partition covers the then-listed universe. A later IPO
    # absent on this day keeps its unavailable history and cannot pass the 61-session rule.
    if (
        len(panel) < 500
        or bundle["price_rows"] == 0
        or (panel.tradable.eq(True) & panel.amount.isna()).any()
    ):
        raise ValueError("Historical warmup pricing incomplete")
    return panel[WARM_FIELDS], source_record(backfill / "manifest.json"), stamp


def build_snapshot(
    session: date,
    root: Path,
    market: Path,
    universe: Path,
    history_panel: Path,
    *,
    rehearsal: bool = False,
) -> Path:
    """Seal once. An incomplete or after-deadline attempt never claims a live snapshot directory."""
    day = session.isoformat()
    receipt = manifest(market, "market", day)
    dest = (
        (root / "rehearsals" / day / receipt["capture_id"])
        if rehearsal
        else (root / "snapshots" / day)
    )
    if (dest / "manifest.json").is_file():
        existing = manifest(dest, "signal", day)
        if not rehearsal and (
            not existing["strict_cutoff_ok"] or existing.get("rehearsal")
        ):
            raise ValueError("Previously stored live snapshot is invalid")
        return dest
    roster_path = universe / "roster.csv"
    evidence_path = universe / "roster_manifest.json"
    roster = pd.read_csv(roster_path, dtype={"stock_code": str})
    context = json.loads(evidence_path.read_bytes())
    if (
        "date" in roster and not pd.to_datetime(roster.date).eq(pd.Timestamp(day)).all()
    ) or (
        len(roster) != 500
        or roster.stock_code.duplicated().any()
        or not roster.stock_code.str.fullmatch(r"\d{6}").all()
        or not roster.member.eq(True).all()
    ):
        raise ValueError("Expected the supplied day's 500 unique CSI 500 members")
    if context["date"] != day or context["roster_sha256"] != digest(roster_path):
        raise ValueError("Roster file differs from its receipt")
    for name, raw in context["sources"].items():
        if digest(universe / "roster_raw" / name) != raw["sha256"]:
            raise ValueError(f"Roster or industry source changed: {name}")
    now = clock()
    cutoff = datetime.combine(session, time(16), tzinfo=CST)
    close = datetime.combine(session, time(15), tzinfo=CST)
    roster_seen = datetime.fromisoformat(context["collected_at"])
    if not rehearsal and (
        not receipt["strict_cutoff_ok"]
        or not close <= now <= cutoff
        or roster_seen > now
        or context.get("asof_status") != "contemporaneous"
    ):
        raise ValueError(
            "Market or roster was late, or capture is outside the signal window"
        )
    last = read_frame(market / "market.parquet")
    if (
        not pd.to_datetime(last.date).eq(pd.Timestamp(day)).all()
        or last.stock_code.duplicated().any()
    ):
        raise ValueError("Incorrect final-session quotes")
    last = last.merge(
        roster[["stock_code", "member", "industry"]],
        on="stock_code",
        how="left",
        validate="one_to_one",
    )
    last["member"] = last.member.eq(True)
    active = last[last.member]
    if len(active) != 500 or not active.valid_row.eq(True).all():
        raise ValueError("Incomplete current member market capture")
    if not rehearsal and not active.strict_cutoff_ok.eq(True).all():
        raise ValueError("At least one member missed the current cutoff")
    dates = xc.get_calendar("XSHG").sessions_window(day, -61)
    baseline_dates = dates[dates <= WARMUP_ANCHOR]
    rows = []
    dependencies = {
        "roster": source_record(roster_path),
        "roster_manifest": source_record(evidence_path),
        "current_market": source_record(market / "manifest.json"),
        "warmup_captures": [],
    }
    seen = [
        roster_seen,
        datetime.fromisoformat(receipt["available_at"]),
        datetime.fromisoformat(receipt["ingested_at"]),
    ]
    if len(baseline_dates):
        pin = (
            Path(__file__).resolve().parents[1]
            / "configs/market-data/two-year-research-receipt.json"
        )
        expected = json.loads(pin.read_bytes())["files"][
            "datasets/two_year/panel.parquet"
        ]
        if digest(history_panel) != expected:
            raise ValueError(
                "Historical warmup panel differs from the frozen two-year research snapshot"
            )
        with duckdb.connect() as db:
            hist = db.execute(
                "SELECT "
                + ",".join(WARM_FIELDS)
                + " FROM read_parquet(?) WHERE date BETWEEN ? AND ?",
                [str(history_panel), baseline_dates[0], baseline_dates[-1]],
            ).df()
        rows.append(hist)
        dependencies["frozen_history"] = source_record(history_panel)
    for d in dates[(dates > WARMUP_ANCHOR) & (dates < pd.Timestamp(day))]:
        frame, record, ts = warmup(
            d.date().isoformat(),
            root,
            (datetime.max.replace(tzinfo=CST) if rehearsal else cutoff),
            set(active.stock_code),
        )
        rows.append(frame)
        dependencies["warmup_captures"].append(record)
        seen.append(ts)
    rows.append(last)
    panel = pd.concat(rows, ignore_index=True, sort=False).sort_values(
        ["date", "stock_code"]
    )
    if panel.duplicated(["date", "stock_code"]).any() or list(
        pd.DatetimeIndex(panel.date.unique())
    ) != list(dates):
        raise ValueError("Panel does not have 61 consecutive XSHG sessions")
    available = max(seen)
    dest.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=dest.parent, prefix=".snapshot-") as folder:
        stage = Path(folder) / "data"
        stage.mkdir()
        write_parquet(panel, stage / "panel.parquet")
        sealed = clock()
        timely = bool(
            receipt["strict_cutoff_ok"]
            and close <= available <= sealed <= cutoff
            and not rehearsal
        )
        if not timely and not rehearsal:
            raise ValueError(
                "Cutoff passed while building the signal; no live snapshot published"
            )
        report = {
            "date": day,
            "kind": "signal",
            "available_at": available.isoformat(),
            "ingested_at": sealed.isoformat(),
            "strict_cutoff_ok": timely,
            "complete": True,
            "rehearsal": rehearsal,
            "sessions": len(dates),
            "from": dates[0].date().isoformat(),
            "through": day,
            "active_member_count": len(active),
            "member_industry_missing": int(active.industry.isna().sum()),
            "source_inputs": dependencies,
            "warmup_rule": "Frozen daily history through 2026-11-19, then the earliest full-universe timely capture (or earliest full-universe retrospective capture) known by this decision. A missing day or newly added member may be fetched as historical features only. Prior captures supply only price, volume, traded amount, status and reference return. The current capture is passed explicitly.",
        }
        report["files"] = {"panel.parquet": digest(stage / "panel.parquet")}
        (stage / "manifest.json").write_text(json.dumps(report, indent=2) + "\n")
        if not rehearsal and clock() > cutoff:
            raise ValueError("Cutoff passed before publishing the live snapshot")
        try:
            os.rename(stage, dest)
        except OSError:
            if not (dest / "manifest.json").is_file():
                raise
            previous = manifest(dest, "signal", day)
            if not rehearsal and not previous["strict_cutoff_ok"]:
                raise ValueError("Conflicting unfinished live snapshot")
    return dest


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("date", type=date.fromisoformat)
    for name in ("root", "market", "universe", "history_panel"):
        p.add_argument(name, type=Path)
    p.add_argument("--rehearsal", action="store_true")
    a = p.parse_args()
    print(
        build_snapshot(
            a.date, a.root, a.market, a.universe, a.history_panel, rehearsal=a.rehearsal
        )
    )
