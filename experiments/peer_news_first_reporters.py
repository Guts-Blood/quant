"""Check whether positive-guidance leaders were also the first reporters of any observed kind."""

import argparse
from pathlib import Path

import pandas as pd

from .peer_news_execution import release_clocks
from .tech_sue_data import build_industries


def compare(targets, notices, sectors):
    # Same baseline-eligible positive cohorts as the expanded peer study, including ties.
    positive = targets.loc[targets.all_up & targets.industry_history.notna()]
    rows = []
    for (quarter, industry), cohort in positive.groupby(["quarter", "l2"]):
        period = pd.Period(quarter, freq="Q").end_time.normalize()
        snapshot = sectors.loc[sectors.snapshot_date.lt(period), "snapshot_date"].max()
        codes = sectors.loc[sectors.snapshot_date.eq(snapshot) & sectors.l2.eq(industry), "code"]
        ordered = notices.loc[notices.period.eq(period) & notices.code.isin(codes)]
        dates = ordered.available.dt.normalize().sort_values()
        if len(dates) < 2:
            raise ValueError(f"Missing disclosure dates for {quarter}, {industry}")
        cutoff = dates.iloc[1]
        earliest = set(ordered.loc[ordered.available.dt.normalize().le(cutoff), "code"])
        if cohort.lead_codes.nunique() != 1:
            raise ValueError(f"Inconsistent leaders for {quarter}, {industry}")
        leaders = set(cohort.lead_codes.iloc[0].split("/"))
        scored = cohort.dropna(subset=["actual", "blend"])
        rows.append({
            "quarter": quarter,
            "industry": industry,
            "second_report_date": cutoff.date(),
            "first_reporters": "/".join(sorted(earliest)),
            "guidance_leaders": "/".join(sorted(leaders)),
            "exact_match": earliest == leaders,
            "scored_targets": len(scored),
            "baseline_absolute_error_sum": (scored.actual - scored.industry_history).abs().sum(),
            "peer_absolute_error_sum": (scored.actual - scored.blend).abs().sum(),
        })
    return pd.DataFrame(rows)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("targets", type=Path)
    parser.add_argument("cache", type=Path)
    parser.add_argument("industry_zip", type=Path)
    parser.add_argument("output_csv", type=Path)
    args = parser.parse_args()
    targets = pd.read_csv(args.targets, dtype={"code": str, "lead_codes": str})
    notices = release_clocks(args.cache).reset_index()
    checked = compare(targets, notices, build_industries(args.industry_zip))
    args.output_csv.parent.mkdir(exist_ok=True, parents=True)
    checked.to_csv(args.output_csv, index=False)


if __name__ == "__main__":
    main()
