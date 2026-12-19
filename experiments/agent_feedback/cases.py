"""Historical, already-seen receipts. No live forecasts, fills or P&L."""

import json
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

from experiments.legacy_pilot.risk_expectations import forward_dcf

ROOT = Path(__file__).resolve().parents[2]
DAILY = "research/hypotheses/daily/2026-12-19.json"
DCF = "research/six-studies/02/receipt.json"
SHANGHAI = timezone(timedelta(hours=8))
# Company index display days transcribed from new[0].trigger, not PDF signature days.
INDEX_DAYS = {"hjun": date(2026, 6, 17), "hc": date(2026, 12, 18)}
SHORT_NAMES = {"电能计量箱": "计量箱", "一二次融合成套环网箱": "环网箱"}


def _summary(lots, stated):
    eligible = [lot for lot in lots if lot["estimate"] is not None]
    amount = sum(x["amount"] for x in eligible)
    errors = [abs(x["estimate"] - x["amount"]) for x in eligible]
    return {
        "matched": len(lots),
        "missing_fee": sum(x["fee"] is None for x in lots),
        "outside_band": sum(x["fee"] is not None and x["estimate"] is None for x in lots),
        "eligible": len(eligible),
        "lot_coverage": len(eligible) / len(lots),
        "stated_wan": float(stated),
        "all_items_wan": float(sum(x["amount"] for x in lots)),
        "eligible_wan": float(amount),
        "estimated_wan": float(sum(x["estimate"] for x in eligible)),
        "amount_coverage": float(amount / stated),
        "max_abs_error_wan": float(max(errors)) if errors else None,
        "within_2pct": sum(error <= Decimal("0.02") * lot["amount"]
                           for error, lot in zip(errors, eligible)),
        "public_leads": sum(x["public_days"] > 0 for x in eligible),
        "observed_leads": sum(x["observed_days"] > 0 for x in eligible),
        "all_public_leads": sum(x["public_days"] > 0 for x in lots),
        "all_observed_leads": sum(x["observed_days"] > 0 for x in lots),
    }


def _haixing(daily):
    card = daily["new"][0]
    audit = card["audit"]
    rule = audit["rule"]
    low, high = Decimal(rule["fee_min_wan"]), Decimal(rule["fee_max_wan"])
    if (card["id"] != "SC-HAIXING-20261219"
            or rule["amount_formula"] != "(代理费万元 - 4.9) / 0.004"):
        raise ValueError("unexpected fee study or formula")
    batches, all_lots = {}, []
    total = Decimal(0)
    for key, index_day in INDEX_DAYS.items():
        batch = audit[key]
        lots = []
        for doc in batch["results"]:
            public = date.fromisoformat(max(doc["pub_time"], doc["upd_time"])[:10])
            checked = datetime.fromisoformat(doc["checked_at"])
            if doc.get("pdf"):
                checked = max(checked, datetime.fromisoformat(doc["pdf"]["checked_at"]))
            if checked > datetime.fromisoformat(daily["cutoff"]):
                raise ValueError("document after the daily cutoff")
            observed = max(public, checked.astimezone(SHANGHAI).date())
            for item, number, _, amount, fee, winner, *_ in doc["lots"]:
                fee = Decimal(fee) if fee is not None else None
                estimate = None
                if fee is not None and low <= fee <= high:
                    estimate = (fee - Decimal("4.9")) / Decimal("0.004")
                lots.append({
                    "identity": (winner, item, number), "amount": Decimal(amount),
                    "fee": fee, "estimate": estimate, "checked": checked,
                    "public_days": (index_day - public).days,
                    "observed_days": (index_day - observed).days,
                })
        # Check the provided pairings, without claiming independent discovery.
        if len({x["identity"] for x in lots}) != len(lots):
            raise ValueError(f"duplicate lots in {key}")
        matched = 0
        for category, amounts in batch["amounts_wan"].items():
            suffix = SHORT_NAMES.get(category, category)
            actual = Counter(x["amount"] for x in lots if x["identity"][1].endswith(suffix))
            if actual != Counter(Decimal(str(x)) for x in amounts):
                raise ValueError(f"unmatched amounts in {key} {category}")
            matched += len(amounts)
        if matched != len(lots):
            raise ValueError(f"unmatched lot in {key}")
        stated = Decimal(batch["stated_wan"])
        batches[key] = {
            "company_index_day": index_day.isoformat(),
            "last_public_lead_days": min(x["public_days"] for x in lots),
            "first_complete_check": min(x["checked"] for x in lots).isoformat(),
            "last_complete_check": max(x["checked"] for x in lots).isoformat(),
            **_summary(lots, stated),
        }
        total += stated
        all_lots.extend(lots)
    return {
        "source": DAILY, "cutoff": daily["cutoff"], "sealed_at": daily["sealed_at"],
        "rule": rule, "unit": "万元",
        "clock": "上海自然日。公开取发布和更新较晚日末，实际需页面及附件取齐，严格早于公司索引日才计领先。",
        "batches": batches, "total": _summary(all_lots, total),
    }


def _tunnel(receipt):
    solver = receipt["growth_solver"]
    model = solver["assumptions"]
    years = len(model["operating_margins"])
    target = solver["target_enterprise_value"]
    test_margin = 0.07
    terminal_cases = {
        "reported": receipt["reported_margin"],
        "prior": receipt["same_report_prior_margin"],
        "same_as_explicit": test_margin,
    }
    grid = []
    for row in receipt["margin_grid"]:
        growth, rate = row["growth"], row["discount_rate"]

        def value(explicit, terminal):
            return forward_dcf(growth, {
                **model, "discount_rate": rate, "operating_margins": [explicit] * years,
                "terminal_margin": terminal,
            })

        # EV = fixed reinvestment PV + a * explicit margin + b * terminal margin.
        zero, unit = value(0, 0), value(1, 1)
        fixed = zero["enterprise_value"]
        a, b = unit["explicit_present_value"] - fixed, unit["terminal_present_value"]
        uniform = (target - fixed) / (a + b)
        grid.append({
            "growth": growth, "discount_rate": rate,
            "uniform_required": uniform, "terminal_share": value(uniform, uniform)["terminal_value_share"],
            "year_one_per_pp_yuan": (unit["cash_flows"][0]["present_value"]
                                     - zero["cash_flows"][0]["present_value"]) / 100,
            "explicit_per_pp_yuan": a / 100, "terminal_per_pp_yuan": b / 100,
            "terminal_required_at_test": (target - fixed - a * test_margin) / b,
            "scenarios": {
                name: {
                    "terminal_margin": margin,
                    "explicit_required": (target - fixed - b * margin) / a,
                    "ev_at_test_yuan": value(test_margin, margin)["enterprise_value"],
                }
                for name, margin in terminal_cases.items()
            },
        })
    disclosures = json.loads((ROOT / "configs/market-data/pilot-disclosures.json").read_bytes())
    (report,) = [r for r in disclosures if r["source"] == receipt["original_historical_sources"]["Q3"][0]]
    available = date.fromisoformat(report["published"]) + timedelta(days=1)
    return {
        "source": DCF, "signal": receipt["signal"], "published": report["published"],
        "available_day": available.isoformat(), "ingested_at": report["ingested_at"],
        "historical": receipt["historical"],
        "unit": "经营企业价值为元，利率和利润率为小数，每 pp 表示利润率提高 1 个百分点。",
        "original_model": model, "original_growth_status": solver["status"],
        "target_ev_yuan": target, "test_explicit_margin": test_margin, "grid": grid,
    }


def run():
    return {
        "haixing": _haixing(json.loads((ROOT / DAILY).read_bytes())),
        "tunnel_dcf": _tunnel(json.loads((ROOT / DCF).read_bytes())),
    }
