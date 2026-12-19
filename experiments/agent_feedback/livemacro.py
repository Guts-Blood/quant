"""Check if future rows change the 10x filter on already recorded nowcasts."""

import csv
from datetime import date, timedelta
from math import log10
from pathlib import Path
from statistics import median


def _filter(reference, prefix):
    # Same nonzero absolute median and log-ratio rule as step 15.4.
    center = median(abs(v) for _, v in reference if v != 0)
    return center, [v != 0 and abs(log10(abs(v) / center)) <= 1 for _, v in prefix]


def run(root: Path) -> dict:
    base = root / "Results"
    forecasts = (base / "data_from_serverA_serverB/final_analysis_data"
                 / "model_gpt-5-search-api/2025-11_demand_sectoral_activity.csv")
    with (base / "ground_truth/data/field_releases_live.csv").open(newline="", encoding="utf-8") as f:
        release, = [r for r in csv.DictReader(f)
                    if r["field_id"] == "existing_home_sales" and r["ref_period"] == "2025-11"]
    with forecasts.open(newline="", encoding="utf-8") as f:
        rows = [(r["timestamp_local"], float(r["value"])) for r in csv.DictReader(f)
                if r["target_month"] == "2025-11" and r["variable"] == "existing_home_sales_level"
                and r["parsed_ok"] == "True" and r["value"]]
    # Both timestamps are local ET, YYYY-MM-DD HH:MM:SS in this file.
    cutoff = release["release_datetime_et"]
    prefix = [r for r in rows if r[0] < cutoff]
    suffix = [r for r in rows if r[0] >= cutoff]
    pre_center, pre_mask = _filter(prefix, prefix)
    all_center, all_mask = _filter(rows, prefix)
    # In the upstream daily variant, select the median within each ET day.
    by_day = {}
    for lag in range(1, 8):
        day = (date.fromisoformat(cutoff[:10]) - timedelta(days=lag)).isoformat()
        available = [r for r in prefix if r[0][:10] <= day]
        today = [r for r in available if r[0].startswith(day)]
        by_day[day] = {}
        for key, reference in (("as_of_day", available), ("full", rows)):
            _, mask = _filter(reference, today)
            kept = [v for (_, v), ok in zip(today, mask, strict=True) if ok]
            by_day[day][key] = {"n": len(kept), "median": median(kept) if kept else None}
    return {
        "daily_medians": by_day,
        "release_et": cutoff,
        "pre_release": len(prefix),
        "at_or_after_release": len(suffix),
        "post_equal_to_actual_in_thousands": sum(v * 1000 == float(release["A"]) for _, v in suffix),
        "pre_nonzero": sum(v != 0 for _, v in prefix),
        "pre_median": pre_center,
        "full_median": all_center,
        "pre_kept_using_pre": sum(pre_mask),
        "pre_kept_using_full": sum(all_mask),
        "pre_mask_flips": sum(a != b for a, b in zip(pre_mask, all_mask, strict=True)),
    }
