"""From the repo root, run python -m experiments.six_studies.sensitivity."""

import hashlib
import json
from pathlib import Path

from experiments.legacy_pilot.risk_expectations import (
    equity_to_operating_ev,
    forward_dcf,
    reverse_dcf,
)


def sha(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()


def main():
    src = Path(__file__).resolve().parents[2]
    here = src / "research/six-studies/02"
    c = src / "configs/market-data/pilot-dcf.json"
    f = src / "configs/market-data/pilot-disclosures.json"
    p = here / "protocol.json"
    cfg, inputs, spec = (json.loads(path.read_bytes()) for path in [c, f, p])
    (row,) = [
        a
        for a in inputs
        if a["symbol"] == cfg["symbol"] and a["period_end"] == cfg["period_end"]
    ]
    assert (
        row["symbol"] == spec["symbol"]
        and row["published"] < cfg["signal_date"] == spec["as_of"][:10]
    )
    facts = {
        k: val for k, basis, unit, val, label in row["facts"] if basis != "quarter"
    }

    def total(group):
        return sum(facts[k] for k in cfg[group])

    ev_bridge = equity_to_operating_ev(
        market_cap=facts["shares"] * spec["share_price"],
        debt=total("debt_fields"),
        cash=facts["cash_equivalents"],
        minority_interests=facts["minority_interests"],
        nonoperating_assets=total("nonoperating_fields"),
    )
    ev = ev_bridge["operating_enterprise_value"]
    margin = 1 - total("core_expenses") / facts["revenue"]
    base = {
        key: cfg[key]
        for key in [
            "tax_rate",
            "sales_to_capital",
            "discount_rate",
            "terminal_growth",
            "terminal_roic",
        ]
    }
    base["base_revenue"] = facts["revenue"] * 4 / 3

    def model(m=margin, w=cfg["discount_rate"]):
        return dict(
            base,
            discount_rate=w,
            operating_margins=[m] * cfg["years"],
            terminal_margin=m,
        )

    def required(g, w):
        # Both NOPAT and terminal FCFF are linear in a single common margin.
        fixed = forward_dcf(g, model(0, w))["enterprise_value"]
        slope = forward_dcf(g, model(1, w))["enterprise_value"] - fixed
        m = (ev - fixed) / slope
        result = forward_dcf(g, model(m, w))
        assert abs(result["enterprise_value"] - ev) < 0.01
        return {
            "growth": g,
            "discount_rate": w,
            "required_margin": m,
            "terminal_share": result["terminal_value_share"],
            "gap_pp": 100 * (m - margin),
            "residual_yuan": result["enterprise_value"] - ev,
        }

    grid = [required(g, w) for g in spec["cagr"] for w in spec["discount"]]
    values = [forward_dcf(g, model())["enterprise_value"] for g in spec["cagr"]]
    assert round(ev / 1e8, 2) == 343.76 and [
        round(v / 1e8, 2) for v in values[::2]
    ] == [
        212.43,
        196.73,
    ]

    # Manual transcription from Q3 2023 pp. 8-9, 2023 annual report pp. 90-91.
    # Order is revenue, cost, business taxes, selling, administration and R&D. Unit CNY.
    def ratio(r, *items):
        return 1 - sum(items) / r

    prior = ratio(
        43020536161.95,
        37783301157.28,
        80317030.50,
        14211798.16,
        1186321529.39,
        1243448609.56,
    )
    subsequent = ratio(
        74193254649.88,
        66565149325.92,
        168340455.72,
        7291602.06,
        1874407784.32,
        2976855160.48,
    )
    pdf = {
        "Q3": [
            row["source"],
            "a71756eb781d048420c982a2c929b6153e3ee208a2f75181ef4df78aaff459c1",
        ],
        "annual": [
            "https://static.cninfo.com.cn/finalpage/2024-04-20/1219698446.PDF",
            "dac4697df7ccc63ab968e22116d055778d8acf56f16f9617883deb665c31b9fd",
        ],
    }
    for label, (url, expected) in pdf.items():
        path = here / (label + ".pdf")
        if path.exists():
            assert sha(path) == expected
    out = {
        "source": "research@004f2fc",
        "historical": True,
        "price_context": "docs/EXECUTION_PILOT.md, historical price",
        "original_historical_sources": pdf,
        "signal": spec["as_of"],
        "ev_bridge": ev_bridge,
        "annualized_revenue": base["base_revenue"],
        "same_report_prior_margin": prior,
        "reported_margin": margin,
        "ex_post_annual_margin": subsequent,
        "ex_post_annual_revenue": 74193254649.88,
        "revenue_scale_error": base["base_revenue"] / 74193254649.88 - 1,
        "baseline_ev_yuan": values,
        "growth_solver": reverse_dcf(ev, model()),
        "margin_grid": grid,
        "source_hashes": {
            str(q.relative_to(src)): sha(q)
            for q in [c, f, src / "experiments/legacy_pilot/risk_expectations.py"]
        },
        "protocol_sha256": sha(p),
        "program_sha256": sha(Path(__file__)),
    }
    print(json.dumps(out, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
