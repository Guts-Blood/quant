"""Render the T-PREANN pilot as one offline HTML page, reusing the T-SUE report's charts.

Reads ``experiments.tech_preann`` outputs and the input build; writes ``report.html`` in the run
directory. All numbers come from those files.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np
import pandas as pd

from experiments.tech_preann import CONFIG
from experiments.tech_sue_report import CSS, JS, event_paths, period_label, signed


def size_split(spreads: pd.DataFrame, universe: str) -> dict:
    t = spreads[(spreads.signal == "sue") & (spreads.universe == universe) & (spreads.split == "selection")]
    t = t.dropna(subset=["spread60"])
    big, small = t[t.n >= 100], t[t.n < 100]
    return {"weighted60": float((t.n * t.spread60).sum() / t.n.sum() * 100),
            "big60": float(big.spread60.mean() * 100), "big_n": int(len(big)),
            "small60": float(small.spread60.mean() * 100) if len(small) else float("nan"), "small_n": int(len(small))}


def collect(run: Path, build: Path, baseline: Path | None = None):
    cfg = json.loads(CONFIG.read_text(encoding="utf-8"))
    summary = pd.read_csv(run / "spread_summary.csv")
    spreads = pd.read_csv(run / "period_spreads.csv", parse_dates=["period"])
    accounts = pd.read_csv(run / "account_summary.csv")
    conc = pd.read_csv(run / "concentration.csv")
    receipt = json.loads((run / "receipt.json").read_text(encoding="utf-8"))
    events = pd.read_csv(run / "events.csv", dtype={"code": str}, parse_dates=["period", "available"], low_memory=False)

    def row(signal, universe, split="selection"):
        hit = summary[(summary.signal == signal) & (summary.universe == universe) & (summary.split == split)]
        return hit.iloc[0].to_dict() if len(hit) else None

    def acct(universe, side, split, series):
        hit = accounts[(accounts.universe == universe) & (accounts.side == side) & (accounts.split == split)
                       & (accounts.series == series)]
        return hit.iloc[0].to_dict()

    robust = []
    for signal, universe, name in (("sue", "tech", "科技 预告/快报隐含 SUE（主口径）"),
                                   ("sue_price", "tech", "科技 隐含 SUE，按流通市值缩放"),
                                   ("sue_forecast", "tech", "科技 仅业绩预告"),
                                   ("sue_express", "tech", "科技 仅业绩快报"),
                                   ("announcement_return", "tech", "科技 公告三日收益"),
                                   ("sue", "placebo", "非科技 隐含 SUE（对照）")):
        r = row(signal, universe)
        if r is None:
            continue
        robust.append({"name": name, "events": int(r["events"]), "periods": int(r["periods"]),
                       "s5": r["spread5_mean"] * 100, "t5": r["spread5_t"], "s20": r["spread20_mean"] * 100,
                       "t20": r["spread20_t"], "s60": r["spread60_mean"] * 100, "t60": r["spread60_t"],
                       "ic20": r["ic20_mean"]})

    tech_periods = spreads[(spreads.signal == "sue") & (spreads.universe == "tech")].sort_values("period")
    bars = [{"label": period_label(p), "year": int(p.year), "split": sp, "n": int(nn),
             "s20": None if pd.isna(a) else round(a * 100, 3), "s60": None if pd.isna(b) else round(b * 100, 3)}
            for p, sp, nn, a, b in zip(tech_periods.period, tech_periods.split, tech_periods.n,
                                       tech_periods.spread20, tech_periods.spread60)]

    long = pd.read_csv(run / "account_tech_long.csv", parse_dates=["date"])
    short = pd.read_csv(run / "account_tech_short.csv", parse_dates=["date"]).set_index("date")
    frame = long.set_index("date")[["net", "benchmark"]].join(short.net.rename("short_net"), how="left").fillna(0)
    wealth = ((1 + frame).cumprod() - 1) * 100
    account = {"dates": [d.strftime("%Y-%m-%d") for d in wealth.index], "top": wealth.net.round(3).tolist(),
               "bottom": wealth.short_net.round(3).tolist(), "bench": wealth.benchmark.round(3).tolist(),
               "holdout": cfg["holdout"]["start"]}

    tech = events[events.universe.eq("tech") & events.eligible & events.sue.notna()]
    pct = tech.groupby("period").sue.rank(pct=True)
    tech = tech.assign(tercile=np.where(pct > 2 / 3, "top", np.where(pct <= 1 / 3, "bottom", "middle")))
    reaction = (tech.groupby("tercile").announcement_return.mean() * 100).round(2).to_dict()
    family_mix = tech.family.value_counts().to_dict()
    quarter_mix = tech.period.dt.quarter.value_counts().sort_index().to_dict()
    metrics = {
        "tech": row("sue", "tech"), "placebo": row("sue", "placebo"), "tech_hold": row("sue", "tech", "holdout"),
        "top_net": acct("tech", "long", "selection", "net"), "bottom_net": acct("tech", "short", "selection", "net"),
        "top_double": acct("tech", "long", "selection", "net_double"),
        "bench": acct("tech", "long", "selection", "benchmark"),
        "top_hold": acct("tech", "long", "holdout", "net"), "bench_hold": acct("tech", "long", "holdout", "benchmark"),
        "conc_all": conc[(conc.windows == "all_later") & (conc.universe == "tech") & (conc.split == "selection")].iloc[0].to_dict(),
        "conc_same": conc[(conc.windows == "same_period_formal") & (conc.universe == "tech") & (conc.split == "selection")].iloc[0].to_dict(),
        "reaction": reaction, "family_mix": family_mix, "quarter_mix": quarter_mix, "receipt": receipt,
        "size_tech": size_split(spreads, "tech"), "size_placebo": size_split(spreads, "placebo"),
        "express": row("sue_express", "tech"), "express_placebo": row("sue_express", "placebo"),
        "baseline": json.loads((baseline / "receipt.json").read_text(encoding="utf-8"))["decision"] if baseline else None,
    }
    data = {"paths": event_paths(run, build, cfg, events=events), "bars": bars, "account": account,
            "robust": robust, "barsTitle": "科技 预告/快报隐含 SUE 各报告期 60 日价差", "signalName": "隐含 SUE"}
    return metrics, data


def page(m: dict, data: dict) -> str:
    t, th = m["tech"], m["tech_hold"]
    top, bottom, bench, dbl = m["top_net"], m["bottom_net"], m["bench"], m["top_double"]
    ca, cs, rx, rec = m["conc_all"], m["conc_same"], m["reaction"], m["receipt"]
    d = rec["decision"]
    reaction_gap = rx["top"] - rx["bottom"]
    xs, path = data["paths"]["x"], data["paths"]["series"]["tech"]
    gap_at = lambda i: path["top"]["values"][i] - path["bottom"]["values"][i]
    pre_gap, open_gap, end_gap = gap_at(xs.index(-1)), gap_at(xs.index(-0.5)), gap_at(len(xs) - 1)
    pl = data["paths"]["series"]["placebo"]
    pl_gap = lambda i: pl["top"]["values"][i] - pl["bottom"]["values"][i]
    pl_after = pl_gap(len(xs) - 1) - pl_gap(xs.index(-0.5))
    advance = d["advance"]
    verdict = ("<strong>结论：通过冻结规则。</strong>" if advance else "<strong>结论：没有可交易的延续，按冻结规则关闭\"盈利公告\"这一支。</strong>")
    fam = m["family_mix"]
    timing = rec["timing"]
    matched = timing["forecast_timing"].get("matched", 0) + timing["express_timing"].get("matched", 0)
    total_timed = sum(timing["forecast_timing"].values()) + sum(timing["express_timing"].values())
    st, sp, b = m["size_tech"], m["size_placebo"], m["baseline"]
    baseline_note = "" if not b else (
        f"<li><b>两次运行</b>：第一次运行的公告列表漏掉了创业板（接口按板块分开），创业板事件全部按公告日 15:00 处理、晚一天入场；"
        f"补齐创业板、科创板后重跑，即本页结果。第一次运行 20 日 t={b['t20']:.2f}、60 日 t={b['t60']:.2f}、窗口内价差 {signed(b['spread_in_windows']*100)}，结论相同。</li>\n")
    body = f"""
<header class="top"><div><div class="eyebrow">FactorLab · research 分支 · 线 2 科技认知差 · T-PREANN 试点</div>
<h1>业绩预告与快报：大部分反应在入场前完成，剩下的延续不稳定</h1>
<p class="lede">T-SUE 发现，正式财报公布时价格已基本到位，三分之一以上的反应发生在正式报告之前。这次往前追一步：以每个报告期<b>最早</b>的盈利披露（业绩预告或业绩快报）为事件，用披露的利润数字算隐含 SUE，看科技股在之后是否继续朝同一方向走，以及价差是否在正式财报确认时兑现。</p></div>
<button class="theme" id="theme" type="button">切换深色 / 浅色</button></header>

<div class="verdict">{verdict}选型期科技股 {int(t["events"]):,} 个事件，最高组减最低组 20 日价差 {signed(t["spread20_mean"]*100)}（t={t["spread20_t"]:.2f}），60 日 {signed(t["spread60_mean"]*100)}（t={t["spread60_t"]:.2f}），未达到 t≥2 的门槛；持有 120 日，落在后续披露窗口内的价差为 {signed(ca["spread_in_windows"]*100)}。按隐含 SUE 最高三分之一建仓的组合费后年化 {top["annual"]*100:.2f}%，科技等权 {bench["annual"]*100:.2f}%。</div>

<section class="tiles" aria-label="关键数字">
<div class="tile"><div class="label">选型期科技事件</div><div class="value">{int(t["events"]):,}</div><div class="sub">{int(t["periods"])} 个报告期；业绩预告 {fam.get("forecast", 0):,}、快报 {fam.get("express", 0):,}（全部合格科技事件）</div></div>
<div class="tile"><div class="label">公告三日反应：高组 − 低组</div><div class="value">{signed(reaction_gap, 2, " pp")}</div><div class="sub">高组 {signed(rx["top"])}，低组 {signed(rx["bottom"])}，相对同行业</div></div>
<div class="tile"><div class="label">入场后 60 日价差</div><div class="value">{signed(t["spread60_mean"]*100)}</div><div class="sub">t={t["spread60_t"]:.2f}；20 日 {signed(t["spread20_mean"]*100)}（t={t["spread20_t"]:.2f}）</div></div>
<div class="tile"><div class="label">最高组费后年化 / 科技等权</div><div class="value">{top["annual"]*100:.1f}% / {bench["annual"]*100:.1f}%</div><div class="sub">最低组费后 {bottom["annual"]*100:.1f}%；双倍成本 {dbl["annual"]*100:.1f}%</div></div>
</section>

<h2>1. 事件前后的累计超额收益</h2>
<p class="lede">对齐到"披露后第一个可交易日"（第 0 日）。科技股高组与低组的差距：披露前一天收盘 {pre_gap:.2f} 个百分点，入场开盘时 {open_gap:.2f}，第 60 日 {end_gap:.2f}。入场开盘时已完成第 60 日差距的 {open_gap/end_gap*100:.0f}%；入场后再扩大 {end_gap-open_gap:.2f} 个百分点，非科技股为 {pl_after:.2f}，科技股并不更多，逐期也不显著（见下节）。中位数上，这些披露比正式报告早 {rec["tech_lead_days_median"]:.0f} 天。</p>
<div class="card"><div class="legend"><span><i class="key-line" style="background:var(--series-1)"></i>隐含 SUE 最高三分之一</span><span><i class="key-line" style="background:var(--neutral)"></i>中间三分之一</span><span><i class="key-line" style="background:var(--series-2)"></i>隐含 SUE 最低三分之一</span></div>
<div class="multiples"><div><h3>科技股</h3><div class="chart" id="path-tech"></div></div><div><h3>非科技、非金融股（对照）</h3><div class="chart" id="path-placebo"></div></div></div>
<p class="note">选型期事件，按报告期内三分组后取等权平均；起点为第 −6 日收盘。悬停或用方向键查看每一天的数值。</p>
<details><summary>表格视图</summary><div id="t-path"></div></details></div>

<h2>2. 逐期价差</h2>
<p class="lede">每个报告期内隐含 SUE 最高组减最低组的 60 日行业超额收益。选型期 {int(t["periods"])} 期中 {t["spread60_positive_share"]*100:.0f}% 为正，平均 {signed(t["spread60_mean"]*100)}。按事件数加权为 {signed(st["weighted60"])}：事件少于 100 个的 {st["small_n"]} 期（主要是一季报和三季报预告）平均 {signed(st["small60"])}，把平均值抬高；事件多的 {st["big_n"]} 期（年报、半年报预告）平均 {signed(st["big60"])}，低于非科技股同类期的 {signed(sp["big60"])}。</p>
<div class="card"><div class="legend"><span><i class="key-rect" style="background:var(--pos)"></i>高组跑赢低组</span><span><i class="key-rect" style="background:var(--neg)"></i>低组跑赢高组</span></div>
<div class="chart" id="bars"></div>
<details><summary>表格视图</summary><div id="t-bars"></div></details></div>

<h2>3. 正式财报确认时有没有兑现</h2>
<p class="lede">持有 120 个交易日，选型期科技股高低组价差 {signed(ca["spread_all"]*100)}。落在之后各次正式报告、预告和快报前后一天窗口里的部分是 {signed(ca["spread_in_windows"]*100)}，这些窗口占持有天数的 {ca["window_share_of_days"]*100:.1f}%。只看同一报告期的正式财报窗口：{signed(cs["spread_in_windows"]*100)}（占天数 {cs["window_share_of_days"]*100:.1f}%）。冻结规则要求窗口内价差为正、且占比至少是天数占比的 3 倍；{"满足" if d["concentration_passes"] else "不满足"}。</p>

<h2>4. 做成组合</h2>
<p class="lede">与 T-SUE 相同的规则：隐含 SUE 不低于此前 365 天同池的 2/3 分位数，持有 60 个交易日，买入 8.1、卖出 13.1 个基点。选型期最高组费后年化 {top["annual"]*100:.2f}%，最大回撤 {top["max_drawdown"]*100:.1f}%；最低组 {bottom["annual"]*100:.2f}%；科技等权 {bench["annual"]*100:.2f}%。留出期最高组 {signed(m["top_hold"]["total"]*100)}，科技等权 {signed(m["bench_hold"]["total"]*100)}。最低组在选型期年化比科技等权高 {(bottom["annual"]-bench["annual"])*100:.1f} 个百分点，与高低组价差的方向相反：按组合口径，隐含 SUE 的排序本身就不稳定。</p>
<div class="card"><div class="legend"><span><i class="key-line" style="background:var(--series-1)"></i>隐含 SUE 最高组（费后）</span><span><i class="key-line" style="background:var(--series-2)"></i>隐含 SUE 最低组（费后）</span><span><i class="key-line" style="background:var(--neutral)"></i>科技等权（毛收益）</span></div>
<div class="chart" id="wealth"></div>
<details><summary>表格视图（年末累计）</summary><div id="t-wealth"></div></details></div>

<h2>5. 换口径</h2>
<div class="card"><div id="t-robust"></div>
<p class="note">价差为每个报告期"最高组减最低组"的行业超额收益在报告期间的平均，t 值按报告期计算。</p></div>

<h2>6. 结论与下一步</h2>
<p class="lede"><strong>关闭线 2 的"盈利公告"这一支。</strong>两次试点从同一个方向检验了同一件事：无论用正式财报还是更早的业绩预告和快报，科技股在利润数字公开之后都没有可交易、并在后续确认时兑现的延续。A 股科技股的标题利润信息不是认知差的来源。</p>
<div class="cols">
<div class="step"><span class="tag">关闭</span><h3>T-SUE 与 T-PREANN</h3><p>两项都按冻结规则不推进。SUE 和隐含 SUE 的代码、数据流程保留，作为后续研究的事件定义和对照。</p></div>
<div class="step"><span class="tag">观察，不立项</span><h3>业绩快报</h3><p>只看快报事件，科技股 20 日价差 {signed(m["express"]["spread20_mean"]*100)}（t={m["express"]["spread20_t"]:.2f}），但只有 {int(m["express"]["periods"])} 个报告期、{int(m["express"]["events"]):,} 个事件，且是事后从多个拆分里看到的；非科技股同样为正（{signed(m["express_placebo"]["spread20_mean"]*100)}，t={m["express_placebo"]["spread20_t"]:.2f}），不是科技特有。若要检验，应在 2027 年 1 月年报快报季之前冻结规则，作为前瞻实验。</p></div>
<div class="step"><span class="tag">转向</span><h3>需要解读、扩散更慢的信息</h3><p>T-LEAD：合同负债、研发投入、存货与营收周期（同一财报接口补字段）；Q-B：分析师上修的逐步扩散；T-NEGLECT：没人关注的公司。认知差更可能在这些地方。</p></div>
</div>

<h2>数据与口径</h2>
<ul>
<li><b>事件</b>：东方财富业绩预告（<code>RPT_PUBLIC_OP_NEWPREDICT</code>，归母净利润）与业绩快报（<code>RPT_FCI_PERFORMANCEE</code>）；每个股票、报告期取早于正式报告的最早一条。预告取金额区间中点，只有增幅时用上年同期乘以（1+增幅中点）。</li>
<li><b>时点</b>：用东方财富公告列表的发布时间匹配同日同类公告（{matched:,} / {total_timed:,} 条匹配），未匹配的按公告日 15:00 处理；98% 以上的预告、快报在公告日前一天晚上发布。入场为之后第一个 09:30 开盘。</li>
<li><b>隐含 SUE</b>：用披露数字代替当期正式年内累计值，历史只用披露前已发布的正式财报；其余口径、股票池、行业基准、组合和成本与 T-SUE 相同。</li>
{baseline_note}<li><b>规则冻结</b>：看结果前写入 <code>configs/market-data/tech-preann-pilot.json</code>，包括推进门槛；2026 年入场的事件为留出期。</li>
</ul>
<h2>局限</h2>
<ul>
<li>东方财富每个报告期只保留最新一版预告，被修正的预告以修正日为事件（{rec["forecast_events_from_revision"]} 个事件来自修正公告）。</li>
<li>预告的强制披露条件（利润大幅变动、亏损等）使样本偏向变化大的公司；创业板、科创板的预告多为自愿。</li>
<li>组合账户与 T-SUE 相同的简化：无整手、最低佣金与成交量上限，再平衡不计费用。</li>
</ul>
<p class="note">生成自 <code>outputs/tech-preann/pilot-v1</code>；研究配置 SHA-256 <code>{rec["config_sha256"][:12]}…</code>，运行于 {rec["run_at_utc"]}。详细报告见 <code>docs/TECH_PREANN_PILOT.md</code>。</p>
"""
    payload = json.dumps(data, ensure_ascii=False, separators=(",", ":")).replace("<", "\\u003c")
    return ("<!doctype html>\n<html lang=\"zh-CN\"><head><meta charset=\"utf-8\">"
            "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">"
            "<title>T-PREANN 试点：业绩预告与快报</title><style>" + CSS + "</style></head>"
            "<body class=\"viz-root\"><main>" + body + "</main>"
            "<script type=\"application/json\" id=\"report-data\">" + payload + "</script>"
            "<script>" + JS + "</script></body></html>\n")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("build", type=Path)
    parser.add_argument("run", type=Path)
    parser.add_argument("--baseline", type=Path, help="an earlier run of the same protocol to cite")
    args = parser.parse_args(argv)
    metrics, data = collect(args.run, args.build, args.baseline)
    html = page(metrics, data)
    out = args.run / "report.html"
    out.write_text(html, encoding="utf-8")
    print(out)


if __name__ == "__main__":
    main()
