"""Append-only JSON receipts. One protocol, arm submissions and independent resolutions."""

import hashlib
import json
import re
from datetime import UTC, datetime

from factorlab.evaluation.forecast import paired_brier, probability

from ..hypothesis_daily import encoded, read, write


def clock(value):
    t = datetime.fromisoformat(value)
    if t.tzinfo is None:
        raise ValueError("timezone required")
    return t


def digest(value):
    data = json.dumps(
        value,
        sort_keys=True,
        ensure_ascii=False,
        allow_nan=False,
        separators=(",", ":"),
    )
    return hashlib.sha256(data.encode()).hexdigest()


def identifier(value):
    if not re.fullmatch(r"[A-Z0-9][A-Z0-9_-]{0,63}", value):
        raise ValueError("invalid identifier")
    return value


def fingerprint(value):
    if not re.fullmatch("[0-9a-f]{64}", value):
        raise ValueError("invalid SHA-256")


def text_fields(row, *fields):
    if any(not isinstance(row.get(k), str) or not row[k].strip() for k in fields):
        raise ValueError(f"missing text in {fields}")


def validate_protocol(protocol):
    identifier(protocol["batch"])
    identifier(protocol["study"])
    text_fields(
        protocol, "question", "trigger", "model", "baseline_rule", "missing_rule"
    )
    fingerprint(protocol["prompt_sha256"])
    registered = clock(protocol["registered_at"])
    cutoff, lock, deadline = (
        clock(protocol[k]) for k in ("cutoff", "lock", "resolve_by")
    )
    if not (registered <= cutoff < lock < deadline):
        raise ValueError("invalid registration or window")
    if not isinstance(protocol["baseline"], dict) or not protocol["baseline"]:
        raise ValueError("empty cohort")
    for subject, p in protocol["baseline"].items():
        identifier(subject)
        probability(p)


def register(root, draft):
    protocol = dict(draft, registered_at=datetime.now(UTC).isoformat())
    validate_protocol(protocol)
    dest = root / "protocols" / (protocol["batch"] + ".json")
    write(dest, encoded(protocol), exclusive=True)
    return dest


def evidence(row, limit):
    text_fields(row, "source")
    fingerprint(row["sha256"])
    public, available, captured = (
        clock(row[k]) for k in ("public_at", "available_at", "captured_at")
    )
    if not (public <= available <= limit and public <= captured <= limit):
        raise ValueError("evidence not available or not captured by cutoff")
    return public


def validate_submission(protocol, report):
    stamp = clock(report["sealed_at"])
    cutoff = clock(protocol["cutoff"])
    if (
        not max(clock(protocol["registered_at"]), cutoff)
        <= stamp
        < clock(protocol["lock"])
    ):
        raise ValueError("outside prediction window")
    if report["arm"] not in {"A", "B"}:
        raise ValueError("unknown arm")
    if (
        report["model"] != protocol["model"]
        or report["prompt_sha256"] != protocol["prompt_sha256"]
    ):
        raise ValueError("model or prompt changed")
    for row in report["rows"]:
        if row["probability"] is None:
            text_fields(row, "reason")
        else:
            probability(row["probability"])
        evidence(row["numbers"], cutoff)
        if report["arm"] == "B":
            evidence(row["notes"], cutoff)
        elif "notes" in row:
            raise ValueError("notes in arm A")


def validate_resolution(protocol, report):
    stamp = clock(report["sealed_at"])
    if stamp < clock(protocol["lock"]):
        raise ValueError("resolution before lock")
    for row in report["rows"]:
        state = row["status"]
        if state not in {"observed", "not_triggered", "missing", "leaked"}:
            raise ValueError("unknown resolution")
        if state == "observed":
            public = evidence(row["source_record"], stamp)
            if public < clock(protocol["lock"]):
                raise ValueError("target disclosed before lock, mark leaked")
            if type(row["outcome"]) is not int or row["outcome"] not in (0, 1):
                raise ValueError("expected a binary outcome")
        else:
            if "outcome" in row:
                raise ValueError("cannot score unresolved records")
            text_fields(row, "reason")
            if state != "missing":
                evidence(row["source_record"], stamp)
            elif stamp < clock(protocol["resolve_by"]):
                raise ValueError("missing is terminal only at the deadline")


def replay(protocol, reports):
    validate_protocol(protocol)
    expected = digest(protocol)
    outcomes, common, notes = {}, {}, {}
    versions = {"A": {}, "B": {}}
    last = {}
    for report in reports:
        if (
            report["protocol_sha256"] != expected
            or report["batch"] != protocol["batch"]
        ):
            raise ValueError("protocol changed")
        rows = report["rows"]
        if not rows or len({r["subject"] for r in rows}) != len(rows):
            raise ValueError("empty or duplicate rows")
        if any(r["subject"] not in protocol["baseline"] for r in rows):
            raise ValueError("unknown subject")
        if report["kind"] == "resolve":
            validate_resolution(protocol, report)
            for row in rows:
                key = row["subject"]
                if key in outcomes:
                    raise ValueError("duplicate resolution")
                outcomes[key] = row
                if (
                    clock(report["sealed_at"]) > clock(protocol["resolve_by"])
                    and row["status"] == "observed"
                ):
                    outcomes[key] = {"status": "late"}
        elif report["kind"] == "predict":
            validate_submission(protocol, report)
            arm = report["arm"]
            for row in rows:
                key = row["subject"]
                if common.setdefault(key, row["numbers"]) != row["numbers"]:
                    raise ValueError("unequal numeric inputs")
                if arm == "B" and notes.setdefault(key, row["notes"]) != row["notes"]:
                    raise ValueError("notes changed")
                series = versions[arm].setdefault(key, [])
                stamp = clock(report["sealed_at"])
                if (
                    type(row["version"]) is not int
                    or row["version"] != len(series) + 1
                    or (series and stamp <= last[arm, key])
                ):
                    raise ValueError("out-of-order forecast version")
                last[arm, key] = stamp
                series.append(row["probability"])
        else:
            raise ValueError("unknown receipt kind")
    result = {"batch": protocol["batch"], "protocol_sha256": expected}
    for label, index in [("first", 0), ("latest", -1)]:
        values = {
            a: {k: ps[index] for k, ps in group.items()}
            for a, group in versions.items()
        }
        result[label] = paired_brier(protocol["baseline"], values, outcomes)
    return result


def load(root, batch):
    protocol = read(root / "protocols" / (identifier(batch) + ".json"))
    if protocol["batch"] != batch:
        raise ValueError("batch mismatch")
    reports = []
    for folder, kind in [("batches", "predict"), ("resolutions", "resolve")]:
        for path in sorted((root / folder / batch).glob("*.json")):
            report = read(path)
            if report["kind"] != kind or path.stem != digest(report):
                raise ValueError(f"altered receipt {path.name}")
            reports.append(report)
    reports.sort(key=lambda x: clock(x["sealed_at"]))
    return protocol, reports


def append(root, kind, draft):
    """Serialize writers for a batch so concurrent first reports cannot both win."""
    lock = root / "protocols" / (identifier(draft["batch"]) + ".lock")
    lock.touch(exist_ok=False)
    try:
        return _append(root, kind, draft)
    finally:
        lock.unlink()


def _append(root, kind, draft):
    protocol, reports = load(root, draft["batch"])
    report = dict(
        draft,
        kind=kind,
        sealed_at=datetime.now(UTC).isoformat(),
        protocol_sha256=digest(protocol),
    )
    replay(protocol, [*reports, report])
    folder = "batches" if kind == "predict" else "resolutions"
    dest = root / folder / protocol["batch"] / (digest(report) + ".json")
    write(dest, encoded(report), exclusive=True)
    return dest
