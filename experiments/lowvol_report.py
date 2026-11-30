"""Render the V-LOWVOL stage-1 outputs as one self-contained HTML report.

Inputs: the two_year_lowvol output folder, optionally a two_year_rankings output folder run
on the same panel (to compare against the published research numbers), and the panel receipt.
"""

from __future__ import annotations

import argparse
import html
import json
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]

# Published two-year results (docs/TWO_YEAR_RESEARCH.md), research panel, strict mode.
PUBLISHED = {
    "industry_value": {"label": "行业内 E/P（固定行业席位）", "net_return": 0.2809, "max_drawdown": -0.1851},
    "value": {"label": "全池 E/P", "net_return": 0.1786, "max_drawdown": -0.1539},
    "lowvol": {"label": "全池 20 日低波", "net_return": -0.0419, "max_drawdown": -0.2102},
    "value_lowvol": {"label": "全池 E/P 与低波等权", "net_return": 0.2458, "max_drawdown": -0.1196},
    "matched_mean": {"label": "五组匹配同业平均", "net_return": 0.0982, "max_drawdown": None},
    "H00905": {"label": "中证 500 全收益 H00905", "net_return": 0.0834, "max_drawdown": None},
}
MEASURES = {"vol20": "20 日总波动", "vol60": "60 日总波动", "beta60": "60 日 beta",
            "downside60": "60 日下行波动", "idio60": "60 日特质波动", "max20": "20 日 MAX"}
LABELS = {"future_volatility": "未来 20 日波动", "future_drawdown": "未来 20 日最大回撤",
          "future_return_5": "未来 5 日收益", "future_return_20": "未来 20 日收益"}
PERIODS = {"selection": "选型期", "holdout": "留出期", "all": "全期"}


def arm_label(arm):
    if arm == "ep":
        return "行业内 E/P"
    kind, _, key = arm.partition("_")
    name = MEASURES.get(key, key)
    return {"risk": f"仅 {name}", "blend": f"E/P + {name} 混合",
            "filter": f"E/P，剔除 {name} 最高 25%"}.get(kind, arm)


def pct(value, digits=2, sign=True):
    if value is None or (isinstance(value, float) and not np.isfinite(value)):
        return "—"
    if abs(value) < 0.5 * 10 ** -(digits + 2):
        value = 0.0
    text = f"{value * 100:+.{digits}f}%" if sign else f"{value * 100:.{digits}f}%"
    return text.replace("-", "−")


def num(value, digits=2):
    if value is None or (isinstance(value, float) and not np.isfinite(value)):
        return "—"
    return f"{value:+.{digits}f}".replace("-", "−")


def filters_sel(frame):
    return [a for a in frame.index if a.startswith("filter_")]


def table(headers, rows, numeric_from=1):
    head = "".join(f"<th{' class=n' if i >= numeric_from else ''}>{html.escape(h)}</th>"
                   for i, h in enumerate(headers))
    body = "".join("<tr>" + "".join(
        f"<td{' class=n' if i >= numeric_from else ''}>{cell}</td>" for i, cell in enumerate(row))
        + "</tr>" for row in rows)
    return f"<div class=tablewrap><table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table></div>"


def validation_rows(rankings):
    if rankings is None:
        return None
    summary = pd.read_csv(rankings / "summary.csv").set_index("arm")
    periods = pd.read_csv(rankings / "periods.csv")
    total = periods[periods.frequency.eq("all")].set_index("arm")
    rows = []
    for arm, ref in PUBLISHED.items():
        if arm in summary.index:
            got, dd = summary.at[arm, "net_return"], summary.at[arm, "max_drawdown"]
        elif arm in total.index:
            got, dd = total.at[arm, "net_return"], None
        else:
            continue
        rows.append([html.escape(ref["label"]), pct(ref["net_return"]), pct(got),
                     pct(got - ref["net_return"]), pct(ref["max_drawdown"]),
                     pct(dd) if dd is not None else "—"])
    return rows


def chart_payload(out, selection):
    daily = pd.read_csv(out / "daily.csv.gz", parse_dates=["date"])
    nav = daily.pivot(index="date", columns="arm", values="nav").sort_index()
    summary = pd.read_csv(out / "summary.csv")
    sel = summary[summary.period.eq("selection")].set_index("arm")
    incumbent, chosen = selection["incumbent"], selection["chosen"]
    candidates = [c["arm"] for c in selection["checks"]]
    best = max(candidates, key=lambda a: sel.at[a, "sharpe"]) if candidates else None
    allp = summary[summary.period.eq("all")].set_index("arm")
    hindsight = max(candidates, key=lambda a: allp.at[a, "sharpe"]) if candidates else None
    shown = ["ep", incumbent]
    for extra in (chosen if chosen != incumbent else best, hindsight):
        if extra and extra not in shown:
            shown.append(extra)
    run = json.loads((out / "run.json").read_text())
    capital = run["config"]["initial_cash"]
    series = [{"key": arm, "name": arm_label(arm), "values": nav[arm].round(2).tolist()}
              for arm in shown]
    bench_key = next((k for k in run["inputs"] if k.endswith("benchmark.parquet")), None)
    bench_path = ROOT / bench_key if bench_key else None
    if len(series) < 4 and bench_path and bench_path.exists():
        import duckdb

        with duckdb.connect() as db:
            levels = db.read_parquet(str(bench_path)).df()
        levels = levels.assign(date=pd.to_datetime(levels.date)).set_index("date")["return"]
        index_nav = capital * (1 + levels.reindex(nav.index)).cumprod()
        series.append({"key": "H00905", "name": "中证 500 全收益 H00905",
                       "values": index_nav.round(2).tolist()})
    short = {"ep": "E/P", incumbent: "在位", chosen: "规则选中", hindsight: "事后最佳", "H00905": "H00905"}
    for item in series:
        item["short"] = short.get(item["key"], item["key"])
    scatter = [{"arm": arm, "name": arm_label(arm),
                "group": "incumbent" if arm == incumbent else arm.split("_")[0],
                "x": float(sel.at[arm, "max_drawdown"]), "y": float(sel.at[arm, "sharpe"]),
                "r": float(sel.at[arm, "net_return"]), "chosen": arm == chosen}
               for arm in [incumbent, *candidates]]
    ic = json.loads((out / "risk-ic.json").read_text())["estimates"]
    whiskers = {label: [{"measure": MEASURES[m], "key": m, **{
        p: ic[m][label].get(p) for p in ("selection", "holdout")}} for m in MEASURES if m in ic]
        for label in ("future_volatility", "future_drawdown")}
    return {
        "dates": [d.strftime("%Y-%m-%d") for d in nav.index],
        "capital": capital,
        "split": run["protocol"]["selection_end"],
        "series": series,
        "scatter": scatter,
        "whiskers": whiskers,
        "roles": {arm: ("规则选中" if arm == chosen and chosen != incumbent else
                        "在位口径" if arm == incumbent else "基线" if arm == "ep" else
                        "事后全期夏普最高（不能据此采用）" if arm == hindsight else
                        "选型期夏普最高的候选") for arm in shown},
    }


def build(out, rankings, receipt_path, target):
    selection = json.loads((out / "selection.json").read_text())
    run = json.loads((out / "run.json").read_text())
    summary = pd.read_csv(out / "summary.csv")
    coverage = pd.read_csv(out / "measure-coverage.csv")
    ic = json.loads((out / "risk-ic.json").read_text())["estimates"]
    receipt = json.loads(receipt_path.read_text()) if receipt_path else None
    payload = chart_payload(out, selection)
    incumbent, chosen = selection["incumbent"], selection["chosen"]
    hold = selection["holdout_after_choice"]
    sel = summary[summary.period.eq("selection")].set_index("arm")
    allp = summary[summary.period.eq("all")].set_index("arm")
    qualified = [c for c in selection["checks"] if c["qualified"]]

    tol = json.loads((out / "run.json").read_text())["protocol"]["selection_rule"]["net_return_tolerance"]
    reversed_checks = []
    if chosen != incumbent:
        c, b = hold[chosen], hold[incumbent]
        if not c["max_drawdown"] > b["max_drawdown"]:
            reversed_checks.append(f"回撤 {pct(c['max_drawdown'])}，深于在位的 {pct(b['max_drawdown'])}")
        if not c["sharpe"] > b["sharpe"]:
            reversed_checks.append(f"夏普 {num(c['sharpe'])}，低于在位的 {num(b['sharpe'])}")
        if not c["net_return"] >= b["net_return"] - tol:
            reversed_checks.append(f"收益 {pct(c['net_return'])}，比在位的 {pct(b['net_return'])} 低出容差")
    if chosen == incumbent:
        verdict = (f"选型期没有候选同时满足三条规则，保留现有口径 "
                   f"<b>{html.escape(arm_label(incumbent))}</b>。")
    elif reversed_checks:
        verdict = (f"冻结规则在选型期从 {len(qualified)} 个合格候选中选出 "
                   f"<b>{html.escape(arm_label(chosen))}</b>，但留出期结论反转："
                   + "；".join(reversed_checks) + "。按台账推进条件，<b>不替换 20 日口径</b>。")
    else:
        verdict = (f"选型期有 {len(qualified)} 个候选合格，按夏普选中 "
                   f"<b>{html.escape(arm_label(chosen))}</b>，留出期仍优于在位口径，替换 "
                   f"{html.escape(arm_label(incumbent))}。")

    ic_all = {m: ic[m]["future_volatility"]["all"]["mean"] for m in MEASURES if m in ic}
    dd_all = {m: ic[m]["future_drawdown"]["all"]["mean"] for m in MEASURES if m in ic}
    top_ic, low_ic = max(ic_all, key=ic_all.get), min(ic_all, key=ic_all.get)
    lows = [ic[m][l][p].get("lower_95") for m in ic_all for l in ("future_volatility", "future_drawdown")
            for p in ("selection", "holdout")]
    hold_all = summary[summary.period.eq("holdout")].set_index("arm")
    filters = [a for a in hold_all.index if a.startswith("filter_")]
    hind = max((c["arm"] for c in selection["checks"]), key=lambda a: allp.at[a, "sharpe"])
    findings = [
        f"<b>六个指标都能排对未来风险。</b>与未来 20 日波动的行业内相关均值在 "
        f"{min(ic_all.values()):.2f}–{max(ic_all.values()):.2f}，与未来回撤在 "
        f"{min(dd_all.values()):.2f}–{max(dd_all.values()):.2f}，选型期和留出期的 95% 区间下限都在 "
        f"{min(v for v in lows if v is not None):.2f} 以上。最好的是{MEASURES[top_ic]}，最弱的是{MEASURES[low_ic]}。",
        f"<b>风险排得准，组合却没有因此更抗跌。</b>过滤式组合在选型期与行业内 E/P 几乎同步"
        f"（E/P {pct(sel.at['ep', 'net_return'])}，过滤式 {pct(sel.loc[filters_sel(sel), 'net_return'].min())}"
        f" 至 {pct(sel.loc[filters_sel(sel), 'net_return'].max())}），留出期回撤 "
        f"{pct(hold_all.loc[filters, 'max_drawdown'].min())} 至 {pct(hold_all.loc[filters, 'max_drawdown'].max())}，"
        f"与 E/P 的 {pct(hold_all.at['ep', 'max_drawdown'])} 相当。剔除各行业风险最高的四分之一，很少改变 E/P 最便宜的那几只。",
        f"<b>在位口径本身偏弱。</b>行业内 E/P 与 20 日低波各半的组合全期 {pct(allp.at[incumbent, 'net_return'])}，"
        f"低于 E/P 单独的 {pct(allp.at['ep', 'net_return'])}，单边换手 {allp.at[incumbent, 'half_turnover']:.0f} 倍，"
        f"是 E/P 的 {allp.at[incumbent, 'half_turnover'] / allp.at['ep', 'half_turnover']:.1f} 倍。"
        "以它为门槛，几乎所有过滤式组合都能在选型期合格，规则因此选中了一个与 E/P 差别很小的组合。",
        f"<b>事后看最好的是 {html.escape(arm_label(hind))}。</b>全期 {pct(allp.at[hind, 'net_return'])}、"
        f"回撤 {pct(allp.at[hind, 'max_drawdown'])}、夏普 {num(allp.at[hind, 'sharpe'])}，"
        f"留出期 {pct(hold_all.at[hind, 'net_return'])}、回撤 {pct(hold_all.at[hind, 'max_drawdown'])}。"
        f"它在选型期回撤 {pct(sel.at[hind, 'max_drawdown'])}，比在位口径深，未通过规则；"
        "这是看过留出期后的观察，只能作为新假设另行登记，用未使用过的时段检验。",
    ]
    findings_html = "".join(f"<li>{f}</li>" for f in findings)

    tiles = []
    for arm in dict.fromkeys([chosen, incumbent, "ep"]):
        s, h = sel.loc[arm], hold.get(arm, {})
        role = "规则选中（留出期反转）" if arm == chosen and chosen != incumbent and reversed_checks else (
            "规则选中" if arm == chosen and chosen != incumbent else
            "在位（现有口径）" if arm == incumbent else "基线")
        tiles.append(f"""<div class=tile><div class=role>{role}</div>
          <div class=tname>{html.escape(arm_label(arm))}</div>
          <dl><dt>选型期收益</dt><dd>{pct(s.net_return)}</dd>
          <dt>选型期回撤</dt><dd>{pct(s.max_drawdown)}</dd>
          <dt>选型期夏普</dt><dd>{num(s.sharpe)}</dd>
          <dt>留出期收益</dt><dd>{pct(h.get('net_return'))}</dd>
          <dt>留出期回撤</dt><dd>{pct(h.get('max_drawdown'))}</dd>
          <dt>留出期夏普</dt><dd>{num(h.get('sharpe'))}</dd></dl></div>""")

    check_rows = [[html.escape(arm_label(c["arm"])), pct(c["net_return"]), pct(c["max_drawdown"]),
                   num(c["sharpe"]),
                   *("✓" if c[k] else "✗" for k in ("shallower_drawdown", "higher_sharpe",
                                                      "return_within_tolerance")),
                   "<b>合格</b>" if c["qualified"] else "—"]
                  for c in sorted(selection["checks"], key=lambda c: -(c["sharpe"] or -9))]
    base = selection["incumbent_selection_metrics"]
    check_rows.insert(0, [f"<i>{html.escape(arm_label(incumbent))}（在位）</i>",
                          pct(base["net_return"]), pct(base["max_drawdown"]), num(base["sharpe"]),
                          "", "", "", "基准"])

    order = ["ep"] + [f"{k}_{m}" for m in MEASURES for k in ("blend", "filter", "risk")]
    metric_rows = []
    for arm in [a for a in order if a in allp.index]:
        row = [html.escape(arm_label(arm))]
        for period in ("selection", "holdout", "all"):
            r = summary[(summary.period == period) & (summary.arm == arm)].iloc[0]
            row += [pct(r.net_return), pct(r.max_drawdown), num(r.sharpe)]
        r = allp.loc[arm]
        row += [pct(r.loss_share, 1, False), f"{r.half_turnover:.1f}",
                pct(r.fixed_path_double_cost_return), html.escape(str(r.top_industry)),
                pct(r.net_return_ex_top_industry)]
        metric_rows.append(row)

    ic_rows = []
    for m, name in MEASURES.items():
        if m not in ic:
            continue
        row = [name]
        for label in LABELS:
            for period in ("selection", "holdout"):
                e = ic[m][label][period]
                lo, hi = e.get("lower_95"), e.get("upper_95")
                ci = f"<span class=ci>[{num(lo, 3)}, {num(hi, 3)}]</span>" if lo is not None else ""
                row.append(f"{num(e.get('mean'), 3)} {ci}")
        ic_rows.append(row)

    val_rows = validation_rows(rankings)
    validation_html = ""
    if val_rows:
        validation_html = table(["组合", "研究版（已发布）", "本次公开数据", "差额", "研究版回撤",
                                 "本次回撤"], val_rows)

    cov = coverage.copy()
    cov["date"] = pd.to_datetime(cov.date)
    cov = cov[cov.date >= pd.Timestamp(run["start"]) - pd.Timedelta(days=3)]
    coverage_line = (f"评价期每日合格股票 {int(cov.eligible.min())}–{int(cov.eligible.max())} 只，"
                     f"六个指标齐全的共同样本 {int(cov.common_pool.min())}–{int(cov.common_pool.max())} 只"
                     f"（均值 {cov.common_pool.mean():.0f}）。")
    data_note = ""
    if receipt:
        q = receipt["quality"]
        bench = "一致" if receipt["benchmark"]["matches_research_digest"] else "不一致"
        data_note = (f"<li>行情、估值、分红与申万行业来自公开数据（Hugging Face ashare-market-base、东方财富），"
                     f"中证 500 每日成分来自 BaoStock；H00905 收盘点位与研究版指纹<b>{bench}</b>。</li>"
                     f"<li>{q['member_sessions']:,} 个成分证券日中，无行情 {q['member_sessions_without_bar']:,} 个，"
                     f"缺收益 {q['member_sessions_missing_return']:,} 个（其中无法解释的跳变 "
                     f"{q['member_unexplained_jumps']} 个），缺 PE {q['member_missing_pe']:,} 个，缺行业 "
                     f"{q['member_missing_industry']} 个。</li>")

    gen = html.escape(run["outputs"].get("summary.csv", "")[:12])
    data_json = json.dumps(payload, ensure_ascii=False).replace("<", "\\u003c")
    page = TEMPLATE.format(
        verdict=verdict, tiles="".join(tiles), start=run["start"], end=run["end"],
        split=run["protocol"]["selection_end"], mode=html.escape(run["mode"]),
        checks=table(["候选", "选型期收益", "选型期回撤", "选型期夏普", "回撤更浅", "夏普更高",
                      "收益降幅 ≤ 2pp", "结论"], check_rows),
        metrics=table(["组合", "选型期收益", "回撤", "夏普", "留出期收益", "回撤", "夏普", "全期收益",
                       "回撤", "夏普", "亏损股票占比", "单边换手（倍）", "2 倍成本收益", "最大贡献行业",
                       "去该行业后收益"], metric_rows),
        ic=table(["指标"] + [f"{LABELS[l]} · {PERIODS[p]}" for l in LABELS
                             for p in ("selection", "holdout")], ic_rows),
        validation=validation_html or "<p class=muted>未提供同面板的原回放结果。</p>",
        coverage=coverage_line, data_note=data_note, findings=findings_html,
        data=data_json, fingerprint=gen,
    )
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(page, encoding="utf-8")
    return target


TEMPLATE = """<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>V-LOWVOL 第一阶段回测报告</title>
<style>
.viz-root {{ color-scheme: light; --page:#f9f9f7; --surface:#fcfcfb; --ink:#0b0b0b; --ink2:#52514e;
  --muted:#898781; --grid:#e1e0d9; --axis:#c3c2b7; --ring:rgba(11,11,11,.10);
  --s1:#2a78d6; --s2:#eb6834; --s3:#1baf7a; --s4:#eda100; --warn:#fab219; --good:#006300; --bad:#d03b3b; }}
@media (prefers-color-scheme: dark) {{ :root:where(:not([data-theme="light"])) .viz-root {{
  color-scheme: dark; --page:#0d0d0d; --surface:#1a1a19; --ink:#f0efec; --ink2:#c3c2b7;
  --muted:#898781; --grid:#2c2c2a; --axis:#383835; --ring:rgba(255,255,255,.10);
  --s1:#3987e5; --s2:#d95926; --s3:#199e70; --s4:#c98500; --good:#0ca30c; --bad:#e66767; }} }}
* {{ box-sizing:border-box; }}
body {{ margin:0; }}
.viz-root {{ background:var(--page); color:var(--ink); font:15px/1.6 system-ui,-apple-system,"Segoe UI","PingFang SC",sans-serif; min-height:100vh; }}
main {{ max-width:1080px; margin:0 auto; padding:32px 20px 64px; }}
h1 {{ font-size:28px; margin:0 0 4px; letter-spacing:-.02em; }}
h2 {{ font-size:19px; margin:40px 0 8px; }}
p, li {{ color:var(--ink2); }}
.muted {{ color:var(--muted); }}
.banner {{ border:1px solid var(--ring); border-left:4px solid var(--warn); background:var(--surface); padding:12px 16px; border-radius:6px; margin:16px 0; }}
.banner b {{ color:var(--ink); }}
.verdict {{ font-size:17px; color:var(--ink); margin:20px 0 12px; }}
.tiles {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(240px,1fr)); gap:12px; }}
.tile {{ background:var(--surface); border:1px solid var(--ring); border-radius:8px; padding:14px 16px; }}
.role {{ font-size:12px; color:var(--muted); }} .tname {{ font-weight:650; margin:2px 0 8px; }}
dl {{ display:grid; grid-template-columns:auto auto; gap:2px 12px; margin:0; font-size:14px; }}
dt {{ color:var(--ink2); }} dd {{ margin:0; text-align:right; font-variant-numeric:tabular-nums; color:var(--ink); }}
.card {{ background:var(--surface); border:1px solid var(--ring); border-radius:8px; padding:16px; margin:12px 0; }}
.legend {{ display:flex; flex-wrap:wrap; gap:6px 18px; font-size:13px; color:var(--ink2); margin-bottom:6px; }}
.legend i {{ display:inline-block; width:14px; height:3px; border-radius:2px; vertical-align:middle; margin-right:6px; }}
.legend i.dot {{ width:9px; height:9px; border-radius:50%; }}
svg {{ width:100%; height:auto; display:block; overflow:visible; }}
svg text {{ fill:var(--muted); font-size:11px; }}
svg .lbl {{ fill:var(--ink2); font-size:12px; }}
.tip {{ position:fixed; pointer-events:none; background:var(--surface); color:var(--ink); border:1px solid var(--ring); border-radius:6px; padding:8px 10px; font-size:13px; box-shadow:0 4px 16px rgba(0,0,0,.12); display:none; z-index:9; }}
.tip .row {{ display:flex; gap:10px; justify-content:space-between; }} .tip .k {{ color:var(--ink2); }}
.tip i {{ display:inline-block; width:8px; height:8px; border-radius:50%; margin-right:6px; }}
.tablewrap {{ overflow-x:auto; }}
table {{ border-collapse:collapse; width:100%; font-size:13px; background:var(--surface); }}
th, td {{ border-bottom:1px solid var(--grid); padding:6px 8px; text-align:left; white-space:nowrap; }}
th {{ color:var(--ink2); font-weight:600; position:sticky; top:0; background:var(--surface); }}
td.n, th.n {{ text-align:right; font-variant-numeric:tabular-nums; }}
.ci {{ color:var(--muted); font-size:12px; }}
.grid2 {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(420px,1fr)); gap:12px; }}
footer {{ margin-top:48px; font-size:12px; color:var(--muted); }}
</style></head>
<body><div class="viz-root"><main>
<h1>V-LOWVOL 第一阶段回测报告</h1>
<p class=muted>哪种风险指标最适合与行业内 E/P 搭配 · 评价期 {start} 至 {end} · 选型期截至 {split} · 撮合模式 {mode}</p>
<div class=banner><b>这是公开数据的近似复现，不是研究版两年面板。</b>研究版面板依赖 Drive 上的父快照，本机无法取得；本次用公开行情、BaoStock 成分和 CSI 官方指数重建了同口径面板。下方「数据校验」把原两年回放在同一公开面板上重跑，与已发布数字对照，用来判断近似程度。结论在研究版面板上复跑前只作参考。</div>

<p class=verdict>{verdict}</p>
<div class=tiles>{tiles}</div>
<h2>主要发现</h2>
<ul>{findings}</ul>

<h2>净值与回撤</h2>
<p>每组 10 万元起始，信号在收盘生成、次日开盘成交，费用与滑点按冻结规则扣除。竖线左侧为选型期。</p>
<div class=card><div class=legend id=navLegend></div><div id=nav></div></div>
<div class=card><div class=legend id=ddLegend></div><div id=dd></div></div>

<h2>选型期：回撤与夏普</h2>
<p>每个点是一个候选组合在选型期的表现。越靠右回撤越浅，越靠上夏普越高；要替换在位口径，候选必须落在在位点的右上方，且收益降幅不超过 2 个百分点。</p>
<div class=card><div class=legend id=scLegend></div><div id=scatter></div></div>
{checks}

<h2>风险预测能力</h2>
<p>每个信号日在行业内把安全分数与未来结果转成百分位后求相关，再取均值；横线为 20 日分块重抽的 95% 区间。正值表示指标把未来更稳的股票排在前面。</p>
<div class=grid2>
<div class=card><b>预测未来 20 日波动</b><div class=legend id=w1Legend></div><div id=w1></div></div>
<div class=card><b>预测未来 20 日最大回撤</b><div class=legend id=w2Legend></div><div id=w2></div></div>
</div>
{ic}

<h2>全部组合</h2>
<p>「仅某指标」组合只按风险排序，用于诊断；亏损股票占比是期内持有过的股票中合计净损益为负的比例；2 倍成本收益按实际成交路径把费用加倍近似；去掉最大贡献行业的收益按原持仓静态扣除，资金不重新配置。</p>
{metrics}

<h2>数据校验</h2>
<p>{coverage}</p>
{validation}
<ul>{data_note}
<li>公开面板与研究版的已知差异：交易所昨收以除权参考价代替；现金红利发放日与送转股上市日按除权日处理；市值为流通市值近似；成分按 BaoStock 每周名单而非逐条核对的官方调整；按 reference_proxy 模式撮合。</li>
<li>研究版复跑命令见 docs/LOWVOL_STAGE1.md；冻结协议见 configs/market-data/lowvol-two-year.json。</li></ul>

<footer>由 experiments/lowvol_report.py 生成 · summary.csv 指纹 {fingerprint}</footer>
</main><div class=tip id=tip></div></div>
<script type="application/json" id="payload">{data}</script>
<script>
"use strict";
const D = JSON.parse(document.getElementById("payload").textContent);
const css = (v) => getComputedStyle(document.querySelector(".viz-root")).getPropertyValue(v).trim();
const COLORS = ["--s1", "--s2", "--s3", "--s4"];
const NS = "http://www.w3.org/2000/svg";
const tip = document.getElementById("tip");
const P = (v, d = 2) => v == null ? "—" : (v * 100 >= 0 ? "+" : "−") + Math.abs(v * 100).toFixed(d) + "%";
const N = (v, d = 2) => v == null ? "—" : (v >= 0 ? "+" : "−") + Math.abs(v).toFixed(d);
function el(tag, attrs, parent) {{ const e = document.createElementNS(NS, tag); for (const k in attrs) e.setAttribute(k, attrs[k]); if (parent) parent.append(e); return e; }}
function showTip(evt, rows) {{ tip.innerHTML = rows; tip.style.display = "block";
  const x = Math.min(evt.clientX + 14, innerWidth - tip.offsetWidth - 8); tip.style.left = x + "px"; tip.style.top = (evt.clientY + 14) + "px"; }}
function hideTip() {{ tip.style.display = "none"; }}
function legend(id, items, dot) {{ const box = document.getElementById(id);
  box.innerHTML = items.map(([n, c]) => `<span><i class="${{dot ? "dot" : ""}}" style="background:${{css(c)}}"></i>${{n}}</span>`).join(""); }}
function ticks(lo, hi, n) {{ const step0 = (hi - lo) / n, mag = Math.pow(10, Math.floor(Math.log10(step0)));
  const step = [1, 2, 2.5, 5, 10].map(m => m * mag).find(s => s >= step0); const out = [];
  for (let v = Math.ceil(lo / step) * step; v <= hi + 1e-12; v += step) out.push(+v.toFixed(10)); return out; }}

function lineChart(id, series, fmt, opts = {{}}) {{
  const W = 960, H = 300, m = {{l: 56, r: 150, t: 10, b: 28}}; const host = document.getElementById(id);
  const svg = el("svg", {{viewBox: `0 0 ${{W}} ${{H}}`, role: "img"}}, host);
  const n = D.dates.length, all = series.flatMap(s => s.values).filter(v => v != null);
  let lo = Math.min(...all), hi = Math.max(...all); if (opts.zero) hi = Math.max(hi, 0);
  const pad = (hi - lo) * 0.06; lo -= pad; hi += pad;
  const x = i => m.l + i / (n - 1) * (W - m.l - m.r), y = v => m.t + (hi - v) / (hi - lo) * (H - m.t - m.b);
  for (const t of ticks(lo, hi, 4)) {{ el("line", {{x1: m.l, x2: W - m.r, y1: y(t), y2: y(t), stroke: css("--grid"), "stroke-width": 1}}, svg);
    el("text", {{x: m.l - 8, y: y(t) + 4, "text-anchor": "end"}}, svg).textContent = fmt(t); }}
  let last = ""; D.dates.forEach((d, i) => {{ const q = d.slice(0, 7); if (/-(01|04|07|10)$/.test(q) && q !== last) {{ last = q;
    el("text", {{x: x(i), y: H - 8, "text-anchor": "middle"}}, svg).textContent = q; }} }});
  const si = D.dates.findIndex(d => d > D.split);
  if (si > 0) {{ el("line", {{x1: x(si), x2: x(si), y1: m.t, y2: H - m.b, stroke: css("--axis"), "stroke-dasharray": "4 4"}}, svg);
    el("text", {{x: x(si) + 6, y: m.t + 12}}, svg).textContent = "留出期 →"; }}
  if (opts.base != null) el("line", {{x1: m.l, x2: W - m.r, y1: y(opts.base), y2: y(opts.base), stroke: css("--axis"), "stroke-width": 1}}, svg);
  const ends = [];
  series.forEach((s, k) => {{ const c = css(COLORS[k]); let dpath = "";
    s.values.forEach((v, i) => {{ if (v != null) dpath += (dpath ? "L" : "M") + x(i).toFixed(1) + "," + y(v).toFixed(1); }});
    el("path", {{d: dpath, fill: "none", stroke: c, "stroke-width": 2, "stroke-linejoin": "round"}}, svg);
    ends.push({{y: y(s.values[n - 1]), text: s.short || s.name, v: s.values[n - 1], k}}); }});
  ends.sort((a, b) => a.y - b.y); for (let i = 1; i < ends.length; i++) ends[i].y = Math.max(ends[i].y, ends[i - 1].y + 14);
  for (const e of ends) {{ el("circle", {{cx: W - m.r, cy: y(e.v), r: 3, fill: css(COLORS[e.k])}}, svg);
    el("text", {{x: W - m.r + 8, y: e.y + 4, class: "lbl"}}, svg).textContent = e.text + " " + fmt(e.v); }}
  const cross = el("line", {{y1: m.t, y2: H - m.b, stroke: css("--axis"), visibility: "hidden"}}, svg);
  const dots = series.map((s, k) => el("circle", {{r: 4, fill: css(COLORS[k]), stroke: css("--surface"), "stroke-width": 2, visibility: "hidden"}}, svg));
  const hit = el("rect", {{x: m.l, y: m.t, width: W - m.l - m.r, height: H - m.t - m.b, fill: "transparent"}}, svg);
  hit.addEventListener("mousemove", evt => {{ const r = svg.getBoundingClientRect(), px = (evt.clientX - r.left) / r.width * W;
    const i = Math.max(0, Math.min(n - 1, Math.round((px - m.l) / (W - m.l - m.r) * (n - 1))));
    cross.setAttribute("x1", x(i)); cross.setAttribute("x2", x(i)); cross.setAttribute("visibility", "visible");
    series.forEach((s, k) => {{ const v = s.values[i]; dots[k].setAttribute("cx", x(i)); dots[k].setAttribute("cy", y(v)); dots[k].setAttribute("visibility", v == null ? "hidden" : "visible"); }});
    showTip(evt, `<b>${{D.dates[i]}}</b>` + series.map((s, k) => `<div class=row><span class=k><i style="background:${{css(COLORS[k])}}"></i>${{s.name}}</span><span>${{fmt(s.values[i])}}</span></div>`).join("")); }});
  hit.addEventListener("mouseleave", () => {{ hideTip(); cross.setAttribute("visibility", "hidden"); dots.forEach(d => d.setAttribute("visibility", "hidden")); }});
}}

function scatter(id) {{
  const W = 960, H = 340, m = {{l: 56, r: 30, t: 14, b: 40}}, svg = el("svg", {{viewBox: `0 0 ${{W}} ${{H}}`}}, document.getElementById(id));
  const pts = D.scatter, xs = pts.map(p => p.x), ys = pts.map(p => p.y);
  let x0 = Math.min(...xs), x1 = Math.max(...xs), y0 = Math.min(...ys), y1 = Math.max(...ys);
  const px = (x1 - x0) * .12 || .01, py = (y1 - y0) * .12 || .1; x0 -= px; x1 += px; y0 -= py; y1 += py;
  const x = v => m.l + (v - x0) / (x1 - x0) * (W - m.l - m.r), y = v => m.t + (y1 - v) / (y1 - y0) * (H - m.t - m.b);
  for (const t of ticks(y0, y1, 4)) {{ el("line", {{x1: m.l, x2: W - m.r, y1: y(t), y2: y(t), stroke: css("--grid")}}, svg);
    el("text", {{x: m.l - 8, y: y(t) + 4, "text-anchor": "end"}}, svg).textContent = t.toFixed(2); }}
  for (const t of ticks(x0, x1, 5)) el("text", {{x: x(t), y: H - 18, "text-anchor": "middle"}}, svg).textContent = P(t, 1);
  el("text", {{x: (W + m.l) / 2, y: H - 2, "text-anchor": "middle"}}, svg).textContent = "选型期最大回撤（越右越浅）";
  const inc = pts.find(p => p.group === "incumbent");
  el("line", {{x1: x(inc.x), x2: x(inc.x), y1: m.t, y2: H - m.b, stroke: css("--axis"), "stroke-dasharray": "4 4"}}, svg);
  el("line", {{x1: m.l, x2: W - m.r, y1: y(inc.y), y2: y(inc.y), stroke: css("--axis"), "stroke-dasharray": "4 4"}}, svg);
  const color = {{blend: "--s1", filter: "--s2", incumbent: "--s3"}};
  for (const p of pts) {{ const c = el("circle", {{cx: x(p.x), cy: y(p.y), r: p.group === "incumbent" || p.chosen ? 7 : 5.5, fill: css(color[p.group]), stroke: css("--surface"), "stroke-width": 2}}, svg);
    if (p.group === "incumbent" || p.chosen) {{ const right = x(p.x) > W * 0.6;
      el("text", {{x: x(p.x) + (right ? -10 : 10), y: y(p.y) - 10, class: "lbl", "text-anchor": right ? "end" : "start"}}, svg).textContent = p.group === "incumbent" ? "在位：" + p.name : "规则选中：" + p.name; }}
    const hit = el("circle", {{cx: x(p.x), cy: y(p.y), r: 14, fill: "transparent"}}, svg);
    hit.addEventListener("mousemove", evt => showTip(evt, `<b>${{p.name}}</b><div class=row><span class=k>收益</span><span>${{P(p.r)}}</span></div><div class=row><span class=k>最大回撤</span><span>${{P(p.x)}}</span></div><div class=row><span class=k>夏普</span><span>${{N(p.y)}}</span></div>`));
    hit.addEventListener("mouseleave", hideTip); }}
}}

function whisker(id, rows) {{
  const W = 520, rowH = 34, m = {{l: 108, r: 20, t: 8, b: 26}}, H = m.t + m.b + rows.length * rowH;
  const svg = el("svg", {{viewBox: `0 0 ${{W}} ${{H}}`}}, document.getElementById(id));
  const vals = rows.flatMap(r => ["selection", "holdout"].flatMap(p => [r[p]?.lower_95, r[p]?.upper_95, r[p]?.mean])).filter(v => v != null);
  let lo = Math.min(0, ...vals), hi = Math.max(0, ...vals); const pad = (hi - lo) * .08; lo -= pad; hi += pad;
  const x = v => m.l + (v - lo) / (hi - lo) * (W - m.l - m.r);
  for (const t of ticks(lo, hi, 4)) {{ el("line", {{x1: x(t), x2: x(t), y1: m.t, y2: H - m.b, stroke: css("--grid")}}, svg);
    el("text", {{x: x(t), y: H - 8, "text-anchor": "middle"}}, svg).textContent = t.toFixed(2); }}
  el("line", {{x1: x(0), x2: x(0), y1: m.t, y2: H - m.b, stroke: css("--axis"), "stroke-width": 1.5}}, svg);
  rows.forEach((r, i) => {{ const cy = m.t + i * rowH + rowH / 2;
    el("text", {{x: m.l - 10, y: cy + 4, "text-anchor": "end", class: "lbl"}}, svg).textContent = r.measure;
    ["selection", "holdout"].forEach((p, k) => {{ const e = r[p]; if (!e || e.mean == null) return; const yy = cy + (k ? 6 : -6), c = css(COLORS[k]);
      if (e.lower_95 != null) el("line", {{x1: x(e.lower_95), x2: x(e.upper_95), y1: yy, y2: yy, stroke: c, "stroke-width": 2, "stroke-linecap": "round"}}, svg);
      el("circle", {{cx: x(e.mean), cy: yy, r: 4.5, fill: c, stroke: css("--surface"), "stroke-width": 2}}, svg);
      const hit = el("rect", {{x: m.l, y: yy - 7, width: W - m.l - m.r, height: 14, fill: "transparent"}}, svg);
      hit.addEventListener("mousemove", evt => showTip(evt, `<b>${{r.measure}} · ${{p === "selection" ? "选型期" : "留出期"}}</b><div class=row><span class=k>均值</span><span>${{N(e.mean, 3)}}</span></div><div class=row><span class=k>95% 区间</span><span>${{N(e.lower_95, 3)}} 至 ${{N(e.upper_95, 3)}}</span></div><div class=row><span class=k>信号日</span><span>${{e.n}}</span></div>`));
      hit.addEventListener("mouseleave", hideTip); }}); }});
}}

const navSeries = D.series.map(s => ({{...s, name: D.roles[s.key] ? s.name + "（" + D.roles[s.key] + "）" : s.name}}));
const nav = navSeries.map((s, k) => [s.name, COLORS[k]]);
legend("navLegend", nav); lineChart("nav", navSeries, v => (v / 1e4).toFixed(1) + " 万", {{base: D.capital}});
const ddSeries = navSeries.map(s => {{ let peak = D.capital; return {{...s, values: s.values.map(v => {{ peak = Math.max(peak, v); return v / peak - 1; }})}}; }});
legend("ddLegend", nav.map(([n, c]) => [n + " · 回撤", c])); lineChart("dd", ddSeries, v => P(v, 1), {{zero: true, base: 0}});
legend("scLegend", [["E/P + 指标混合", "--s1"], ["E/P，剔除风险最高 25%", "--s2"], ["在位口径", "--s3"]], true); scatter("scatter");
legend("w1Legend", [["选型期", "--s1"], ["留出期", "--s2"]], true); whisker("w1", D.whiskers.future_volatility);
legend("w2Legend", [["选型期", "--s1"], ["留出期", "--s2"]], true); whisker("w2", D.whiskers.future_drawdown);
</script></body></html>
"""


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("results", type=Path, help="two_year_lowvol output folder")
    parser.add_argument("report", type=Path, help="HTML file to write")
    parser.add_argument("--rankings", type=Path, help="two_year_rankings output on the same panel")
    parser.add_argument("--panel-receipt", type=Path, help="receipt.json of the panel build")
    args = parser.parse_args()
    print(build(args.results, args.rankings, args.panel_receipt, args.report))
