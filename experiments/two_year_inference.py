"""Secondary within-industry rank diagnostics and paired time-block uncertainty."""
import argparse
import json
from pathlib import Path

import numpy as np
import pandas as pd

from .two_year_rankings import EXECUTION, PROTOCOL, CONTROLS, prepare, read_frame


def block_means(series, block=20, draws=5000):
    """Circular resampling keeps adjacent trading days together."""
    values = np.asarray(series, dtype=float)
    if len(values) < block or not np.isfinite(values).all():
        raise ValueError("Need finite, complete trading-day observations")
    rng = np.random.default_rng(20261126)
    starts = rng.integers(len(values), size=(draws, int(np.ceil(len(values) / block))))
    indices = (starts[:, :, None] + np.arange(block)) % len(values)
    means = values[indices.reshape(draws, -1)[:, :len(values)]].mean(axis=1)
    return dict(n=int(len(values)), mean=float(values.mean()),
                lower_95=float(np.quantile(means, .025)), upper_95=float(np.quantile(means, .975)))


def run(panel_path, results):
    cfg = json.loads(EXECUTION.read_text())
    spec = json.loads(PROTOCOL.read_text())
    start, end = map(pd.Timestamp, [spec["evaluation_start"], spec["evaluation_end"]])
    dates, frame, score, _ = prepare(read_frame(panel_path), start, end, cfg)
    # Mark-to-market labels using exchange ex-rights references. Endpoints must have opens.
    tradable = frame.tradable.eq(True)
    opening = frame.open.where(tradable).unstack()
    reference = frame.preclose.where(frame.preclose.gt(0)).unstack()
    open_gap = opening.div(reference)
    log_return = np.log1p(frame.adj_return.unstack())
    diagnostics = []
    estimates = {}
    for horizon in (5, 20):
        # At t close the label spans open(t+1) to open(t+1+horizon).
        between = log_return.rolling(horizon, min_periods=horizon).sum().shift(-horizon)
        forward = np.exp(between) * open_gap.shift(-horizon-1) / open_gap.shift(-1) - 1
        sample = score[["value", "industry"]].join(forward.stack().rename("label")).dropna()
        first_signal = dates[dates.get_loc(start)-1]
        sample = sample.loc[first_signal:]
        groups = sample.groupby(["date", "industry"])
        ranks = groups[["value", "label"]].rank(pct=True)
        ranks -= ranks.groupby([sample.index.get_level_values("date"), sample.industry]).transform("mean")
        # Pool within-sector rank products with one observation per eligible stock.
        sums = pd.DataFrame({"cross":ranks.value*ranks.label, "x2":ranks.value**2,
                             "y2":ranks.label**2}).groupby(level="date").sum()
        ic = (sums.cross / np.sqrt(sums.x2 * sums.y2)).dropna()
        diagnostics.append(pd.DataFrame({"industry_rank_ic":ic, "labels":sample.groupby(level="date").size(),
                                         "horizon":horizon}).rename_axis("signal_date").reset_index())
        estimates[f"industry_rank_ic_{horizon}"] = block_means(ic)
    pd.concat(diagnostics, ignore_index=True).to_csv(results / "ranking-ic-by-date.csv", index=False)
    nav = pd.read_csv(results / "daily.csv.gz").pivot(index="date", columns="arm", values="nav")
    # Composite control owns equal INITIAL capital in each of the five frozen books.
    relative_log = np.log(nav.industry_value / nav[list(CONTROLS)].mean(axis=1))
    changes = relative_log.diff()
    changes.iloc[0] = relative_log.iloc[0]  # identical initial NAVs
    estimates["average_daily_log_return_difference"] = block_means(changes)
    estimates["bootstrap"] = {"block_sessions":20, "draws":5000, "seed":20261126}
    (results / "uncertainty.json").write_text(json.dumps(estimates, indent=2)+"\n")
    return estimates


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("panel", type=Path)
    parser.add_argument("results", type=Path)
    args = parser.parse_args()
    print(json.dumps(run(args.panel, args.results), indent=2))
