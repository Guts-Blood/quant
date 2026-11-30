"""Render the tech SUE pilot as one offline HTML page with interactive charts.

Reads the study outputs written by ``experiments.tech_sue`` plus the input build (for the
event-time return paths) and writes ``report.html`` into the run directory. All numbers in the
page come from those files; nothing is fetched at view time.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np
import pandas as pd

from experiments.tech_sue import CONFIG, assign_terciles, dense, load_panel

PERIOD_NAMES = {3: "一季报", 6: "半年报", 9: "三季报", 12: "年报"}


def period_label(stamp: pd.Timestamp) -> str:
    return f"{stamp.year} {PERIOD_NAMES[stamp.month]}"


def event_paths(run: Path, build: Path, cfg: dict, pre: int = 5, post: int = 60, events: pd.DataFrame | None = None):
    sessions, rows, _ = load_panel(build, cfg)
    codes = pd.Index(sorted(rows.code.unique()))
    n = len(sessions)
    excess = dense(rows, codes, n, "excess")
    excess_oc = dense(rows, codes, n, "excess_oc")
    if events is None:
        events = pd.read_csv(run / "events.csv", dtype={"code": str}, parse_dates=["period"], low_memory=False)
    sample = assign_terciles(events, "sue", cfg)
    sample = sample[sample.split.eq("selection")]
    offsets = np.arange(-pre, post + 1)
    x = [-(pre + 1)] + list(range(-pre, 0)) + [-0.5] + list(range(0, post + 1))
    paths = {}
    for (universe, tercile), group in sample.groupby(["universe", "tercile"]):
        r = codes.get_indexer(group.code)
        s = group.entry_sue.to_numpy()
        keep = (r >= 0) & (s - pre >= 0) & (s + post < n)
        r, s = r[keep], s[keep]
        block = excess[r[:, None], s[:, None] + offsets[None, :]]
        gap = block[:, pre] - excess_oc[r, s]
        cum = np.cumsum(np.nan_to_num(block), axis=1)
        opened = cum[:, pre - 1] + np.nan_to_num(gap)
        mean = [0.0] + list(cum[:, :pre].mean(axis=0)) + [opened.mean()] + list(cum[:, pre:].mean(axis=0))
        paths.setdefault(universe, {})[tercile] = {"values": [round(v * 100, 4) for v in mean], "events": int(len(r))}
    return {"x": x, "series": paths}


def reaction(run: Path):
    events = pd.read_csv(run / "events.csv", dtype={"code": str}, low_memory=False)
    s = events[events.universe.isin(["tech", "placebo"]) & events.eligible & events.sue.notna()].copy()
    pct = s.groupby(["universe", "period"]).sue.rank(pct=True)
    s["tercile"] = np.where(pct > 2 / 3, "top", np.where(pct <= 1 / 3, "bottom", "middle"))
    table = s.groupby(["universe", "tercile"]).announcement_return.mean() * 100
    return {u: {t: round(float(table[(u, t)]), 2) for t in ("top", "middle", "bottom")} for u in ("tech", "placebo")}


def collect(run: Path, build: Path):
    cfg = json.loads(CONFIG.read_text(encoding="utf-8"))
    summary = pd.read_csv(run / "spread_summary.csv")
    spreads = pd.read_csv(run / "period_spreads.csv", parse_dates=["period"])
    accounts = pd.read_csv(run / "account_summary.csv")
    conc = pd.read_csv(run / "concentration.csv")
    counts = pd.read_csv(run / "universe_counts.csv")

    def row(signal, universe, split="selection"):
        hit = summary[(summary.signal == signal) & (summary.universe == universe) & (summary.split == split)]
        return hit.iloc[0].to_dict()

    def acct(universe, side, split, series):
        hit = accounts[(accounts.universe == universe) & (accounts.side == side) & (accounts.split == split)
                       & (accounts.series == series)]
        return hit.iloc[0].to_dict()

    robust = []
    for signal, universe, name in (("sue", "tech", "科技 SUE（主口径）"), ("sue_price", "tech", "科技 SUE，按流通市值缩放"),
                                   ("sue_unrevised", "tech", "科技 SUE，剔除疑似修订"),
                                   ("announcement_return", "tech", "科技 公告三日收益"),
                                   ("sue", "placebo", "非科技 SUE（对照）")):
        r = row(signal, universe)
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
    account_series = {"dates": [d.strftime("%Y-%m-%d") for d in wealth.index],
                      "top": wealth.net.round(3).tolist(), "bottom": wealth.short_net.round(3).tolist(),
                      "bench": wealth.benchmark.round(3).tolist(), "holdout": cfg["holdout"]["start"]}

    months = sorted(counts.month.unique())
    last_day = pd.Timestamp(wealth.index.max())
    # The data's final month is partial unless its last session is the month's last business day.
    partial = (last_day + pd.offsets.BDay(1)).month == last_day.month
    latest = counts[counts.month == (months[-2] if partial else months[-1])]
    first = counts[counts.month == "2021-12"]
    q1 = tech_periods[(tech_periods.period.dt.month == 3) & (tech_periods.split == "selection")]
    placebo_periods = spreads[(spreads.signal == "sue") & (spreads.universe == "placebo")]
    q1p = placebo_periods[(placebo_periods.period.dt.month == 3) & (placebo_periods.split == "selection")]
    c = conc[(conc.universe == "tech") & (conc.split == "selection")].iloc[0]
    metrics = {
        "tech": row("sue", "tech"), "placebo": row("sue", "placebo"), "tech_hold": row("sue", "tech", "holdout"),
        "top_net": acct("tech", "long", "selection", "net"), "top_double": acct("tech", "long", "selection", "net_double"),
        "bottom_net": acct("tech", "short", "selection", "net"), "bench": acct("tech", "long", "selection", "benchmark"),
        "top_hold": acct("tech", "long", "holdout", "net"), "bench_hold": acct("tech", "long", "holdout", "benchmark"),
        "conc": c.to_dict(), "reaction": reaction(run),
        "listed": int(latest.listed.sum()), "eligible": int(latest.eligible.sum()), "month": latest.month.iloc[0],
        "listed0": int(first.listed.sum()), "eligible0": int(first.eligible.sum()),
        "q1_tech": [round(v * 100, 2) for v in q1.spread60], "q1_placebo": [round(v * 100, 2) for v in q1p.spread60],
        "receipt": json.loads((run / "receipt.json").read_text(encoding="utf-8")),
    }
    data = {"paths": event_paths(run, build, cfg), "bars": bars, "account": account_series, "robust": robust}
    return metrics, data


def signed(value: float, digits: int = 2, unit: str = "%") -> str:
    sign = "+" if value > 0 else "−" if value < 0 else ""
    return f"{sign}{abs(value):.{digits}f}{unit}"


CSS = r"""
.viz-root{color-scheme:light;--page:#f9f9f7;--surface-1:#fcfcfb;--text-primary:#0b0b0b;--text-secondary:#52514e;
--muted:#898781;--grid:#e1e0d9;--axis:#c3c2b7;--border:rgba(11,11,11,.10);--series-1:#2a78d6;--series-2:#eb6834;
--neutral:#52514e;--pos:#2a78d6;--neg:#e34948;--band:rgba(11,11,11,.045);--accent-wash:rgba(42,120,214,.08)}
@media (prefers-color-scheme:dark){:root:where(:not([data-theme="light"])) .viz-root{color-scheme:dark;--page:#0d0d0d;
--surface-1:#1a1a19;--text-primary:#f0efec;--text-secondary:#c3c2b7;--muted:#898781;--grid:#2c2c2a;--axis:#383835;
--border:rgba(255,255,255,.10);--series-1:#3987e5;--series-2:#d95926;--neutral:#c3c2b7;--pos:#3987e5;--neg:#e66767;
--band:rgba(255,255,255,.05);--accent-wash:rgba(57,135,229,.12)}}
:root[data-theme="dark"] .viz-root{color-scheme:dark;--page:#0d0d0d;--surface-1:#1a1a19;--text-primary:#f0efec;
--text-secondary:#c3c2b7;--muted:#898781;--grid:#2c2c2a;--axis:#383835;--border:rgba(255,255,255,.10);--series-1:#3987e5;
--series-2:#d95926;--neutral:#c3c2b7;--pos:#3987e5;--neg:#e66767;--band:rgba(255,255,255,.05);--accent-wash:rgba(57,135,229,.12)}
*{box-sizing:border-box}html,body{margin:0}
.viz-root{background:var(--page);color:var(--text-primary);font:15px/1.65 system-ui,-apple-system,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif;min-height:100vh}
main{max-width:1060px;margin:0 auto;padding:28px 24px 64px}
header.top{display:flex;justify-content:space-between;align-items:flex-start;gap:16px;margin-bottom:8px}
.eyebrow{color:var(--text-secondary);font-size:13px;letter-spacing:.02em}
h1{font-size:28px;line-height:1.3;margin:4px 0 6px;font-weight:650;letter-spacing:-.01em}
h2{font-size:19px;margin:44px 0 6px;font-weight:650}
h3{font-size:15px;margin:0 0 4px;font-weight:650}
p{margin:6px 0}.lede{color:var(--text-secondary);max-width:820px}
.theme{border:1px solid var(--border);background:var(--surface-1);color:var(--text-secondary);border-radius:6px;padding:4px 10px;font:inherit;font-size:13px;cursor:pointer}
.verdict{background:var(--surface-1);border:1px solid var(--border);border-left:3px solid var(--series-1);border-radius:8px;padding:16px 18px;margin:18px 0 8px}
.verdict strong{font-weight:650}
.tiles{display:grid;grid-template-columns:repeat(4,1fr);gap:12px;margin:18px 0}
.tile{background:var(--surface-1);border:1px solid var(--border);border-radius:8px;padding:14px 16px}
.tile .label{color:var(--text-secondary);font-size:13px}
.tile .value{font-size:26px;font-weight:650;margin:2px 0}
.tile .sub{color:var(--muted);font-size:12.5px;line-height:1.5}
.card{background:var(--surface-1);border:1px solid var(--border);border-radius:10px;padding:18px 18px 12px;margin:14px 0}
.card .caption{color:var(--text-secondary);font-size:13.5px;margin:2px 0 8px}
.legend{display:flex;flex-wrap:wrap;gap:16px;font-size:12.5px;color:var(--text-secondary);margin:4px 0 6px}
.legend span{display:inline-flex;align-items:center;gap:6px}
.key-line{width:16px;height:2px;border-radius:1px;display:inline-block}
.key-rect{width:10px;height:10px;border-radius:2px;display:inline-block}
.multiples{display:grid;grid-template-columns:1fr 1fr;gap:16px}
.chart{position:relative;width:100%}
.chart svg{display:block;overflow:visible}
.chart text{font-family:inherit}
.tick{fill:var(--muted);font-size:11px;font-variant-numeric:tabular-nums}
.endlabel{font-size:12px;fill:var(--text-secondary)}
.endvalue{font-size:12px;fill:var(--text-primary);font-weight:600}
.bandlabel{fill:var(--muted);font-size:11.5px}
.tooltip{position:absolute;pointer-events:none;background:var(--surface-1);border:1px solid var(--border);border-radius:6px;
box-shadow:0 4px 14px rgba(0,0,0,.10);padding:8px 10px;font-size:12.5px;min-width:150px;opacity:0;transition:opacity .08s;z-index:2}
.tooltip .head{color:var(--text-secondary);margin-bottom:4px}
.tooltip .r{display:flex;align-items:center;gap:8px;white-space:nowrap}
.tooltip .r b{font-weight:650;color:var(--text-primary);font-variant-numeric:tabular-nums;min-width:58px}
.tooltip .r i{font-style:normal;color:var(--text-secondary)}
.overlay{cursor:crosshair}.overlay:focus{outline:none}
.bar-hit{cursor:default}.bar-hit:focus{outline:none}
details{margin:6px 0 2px;font-size:13px;color:var(--text-secondary)}
summary{cursor:pointer;color:var(--text-secondary)}
table{border-collapse:collapse;width:100%;font-size:13px;margin:8px 0}
th,td{border-bottom:1px solid var(--grid);padding:6px 8px;text-align:right;font-variant-numeric:tabular-nums}
th{color:var(--text-secondary);font-weight:600}
th:first-child,td:first-child{text-align:left}
.cols{display:grid;grid-template-columns:repeat(3,1fr);gap:12px;margin:12px 0}
.step{background:var(--surface-1);border:1px solid var(--border);border-radius:8px;padding:14px 16px}
.step .tag{display:inline-block;font-size:12px;color:var(--text-secondary);border:1px solid var(--border);border-radius:10px;padding:0 8px;margin-bottom:6px}
.step p{font-size:14px;color:var(--text-secondary)}
ul{margin:6px 0;padding-left:20px}li{margin:3px 0}
.note{color:var(--muted);font-size:12.5px}
code{font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-size:12.5px}
@media (max-width:760px){.tiles{grid-template-columns:1fr 1fr}.multiples,.cols{grid-template-columns:1fr}}
"""

JS = r"""
"use strict";
const DATA = JSON.parse(document.getElementById("report-data").textContent);
const NS = "http://www.w3.org/2000/svg";
function svgEl(tag, attrs, parent) {
  const e = document.createElementNS(NS, tag);
  for (const k in attrs) e.setAttribute(k, attrs[k]);
  if (parent) parent.appendChild(e);
  return e;
}
function htmlEl(tag, cls, text, parent) {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text !== undefined) e.textContent = text;
  if (parent) parent.appendChild(e);
  return e;
}
function niceTicks(min, max, count) {
  const span = max - min || 1;
  const raw = span / count, mag = Math.pow(10, Math.floor(Math.log10(raw))), norm = raw / mag;
  const step = (norm < 1.5 ? 1 : norm < 3 ? 2 : norm < 7 ? 5 : 10) * mag;
  const out = [];
  for (let v = Math.floor(min / step) * step; v <= Math.ceil(max / step) * step + step / 2; v += step) out.push(+v.toFixed(8));
  return out;
}
function pct(v, d) {
  if (v === null || !isFinite(v)) return "—";
  const s = v > 0 ? "+" : v < 0 ? "−" : "";
  return s + Math.abs(v).toFixed(d === undefined ? 2 : d) + "%";
}
function tooltip(host) {
  const t = htmlEl("div", "tooltip", undefined, host);
  t.setAttribute("role", "status");
  return t;
}
function showTip(host, tip, head, rows, px, py) {
  tip.replaceChildren();
  htmlEl("div", "head", head, tip);
  for (const r of rows) {
    const line = htmlEl("div", "r", undefined, tip);
    if (r.color) { const k = htmlEl("span", r.rect ? "key-rect" : "key-line", undefined, line); k.style.background = r.color; }
    htmlEl("b", "", r.value, line);
    htmlEl("i", "", r.name, line);
  }
  tip.style.opacity = 1;
  const w = tip.offsetWidth, hw = host.clientWidth;
  tip.style.left = Math.min(Math.max(px + 14, 0), hw - w - 4) + "px";
  if (px + 14 + w > hw) tip.style.left = Math.max(px - w - 14, 0) + "px";
  tip.style.top = Math.max(py - 10, 0) + "px";
}
function hideTip(tip) { tip.style.opacity = 0; }

function lineChart(host, cfg) {
  host.replaceChildren();
  const W = Math.max(host.clientWidth, 280), H = cfg.height || 280;
  const m = { t: 22, r: cfg.endLabels ? 104 : 18, b: 30, l: 48 };
  const xs = cfg.x, xmin = xs[0], xmax = xs[xs.length - 1];
  let lo = cfg.yDomain ? cfg.yDomain[0] : 0, hi = cfg.yDomain ? cfg.yDomain[1] : 0;
  if (!cfg.yDomain) for (const s of cfg.series) for (const v of s.values) if (isFinite(v)) { lo = Math.min(lo, v); hi = Math.max(hi, v); }
  const ticks = niceTicks(lo, hi, 5); lo = ticks[0]; hi = ticks[ticks.length - 1];
  const X = (v) => m.l + (v - xmin) / (xmax - xmin) * (W - m.l - m.r);
  const Y = (v) => m.t + (hi - v) / (hi - lo) * (H - m.t - m.b);
  const svg = svgEl("svg", { viewBox: "0 0 " + W + " " + H, width: W, height: H, role: "img", "aria-label": cfg.title }, host);
  for (const b of cfg.bands || []) {
    svgEl("rect", { x: X(b.from), y: m.t, width: X(b.to) - X(b.from), height: H - m.t - m.b, fill: "var(--band)" }, svg);
    const t = svgEl("text", { x: X(b.from) + 6, y: m.t - 7, class: "bandlabel" }, svg); t.textContent = b.label;
  }
  for (const t of ticks) {
    svgEl("line", { x1: m.l, x2: W - m.r, y1: Y(t), y2: Y(t), stroke: t === 0 ? "var(--axis)" : "var(--grid)", "stroke-width": 1 }, svg);
    const lab = svgEl("text", { x: m.l - 8, y: Y(t) + 4, "text-anchor": "end", class: "tick" }, svg);
    lab.textContent = cfg.yFormat(t);
  }
  for (const k of cfg.xTicks) {
    const lab = svgEl("text", { x: X(k.x), y: H - m.b + 18, "text-anchor": "middle", class: "tick" }, svg);
    lab.textContent = k.label;
  }
  for (const mk of cfg.markers || []) {
    svgEl("line", { x1: X(mk.x), x2: X(mk.x), y1: m.t, y2: H - m.b, stroke: "var(--axis)", "stroke-width": 1 }, svg);
    const t = svgEl("text", { x: X(mk.x) + 5, y: m.t - 7, class: "bandlabel" }, svg); t.textContent = mk.label;
  }
  for (const s of cfg.series) {
    let d = "";
    s.values.forEach((v, i) => { if (isFinite(v)) d += (d ? "L" : "M") + X(xs[i]).toFixed(1) + " " + Y(v).toFixed(1); });
    svgEl("path", { d: d, fill: "none", stroke: s.color, "stroke-width": 2, "stroke-linejoin": "round", "stroke-linecap": "round" }, svg);
  }
  if (cfg.endLabels) {
    const ends = cfg.series.map((s) => ({ s: s, v: s.values[s.values.length - 1] }));
    ends.sort((a, b) => b.v - a.v);
    let last = -Infinity;
    for (const e of ends) {
      let y = Y(e.v); if (y - last < 30) y = last + 30; last = y;
      svgEl("circle", { cx: X(xmax), cy: Y(e.v), r: 4, fill: e.s.color, stroke: "var(--surface-1)", "stroke-width": 2 }, svg);
      const v = svgEl("text", { x: X(xmax) + 10, y: y + 1, class: "endvalue" }, svg); v.textContent = cfg.valueFormat(e.v);
      const n = svgEl("text", { x: X(xmax) + 10, y: y + 15, class: "endlabel" }, svg); n.textContent = e.s.short || e.s.name;
    }
  }
  const tip = tooltip(host);
  const cross = svgEl("line", { y1: m.t, y2: H - m.b, stroke: "var(--muted)", "stroke-width": 1, opacity: 0 }, svg);
  const dots = cfg.series.map((s) => svgEl("circle", { r: 4, fill: s.color, stroke: "var(--surface-1)", "stroke-width": 2, opacity: 0 }, svg));
  const overlay = svgEl("rect", { x: m.l, y: m.t, width: W - m.l - m.r, height: H - m.t - m.b, fill: "transparent", class: "overlay", tabindex: 0 }, svg);
  let current = xs.length - 1;
  function show(i) {
    current = i;
    const x = X(xs[i]);
    cross.setAttribute("x1", x); cross.setAttribute("x2", x); cross.setAttribute("opacity", 1);
    cfg.series.forEach((s, k) => {
      const v = s.values[i];
      if (isFinite(v)) { dots[k].setAttribute("cx", x); dots[k].setAttribute("cy", Y(v)); dots[k].setAttribute("opacity", 1); }
      else dots[k].setAttribute("opacity", 0);
    });
    const rows = cfg.series.map((s) => ({ color: s.color, value: cfg.valueFormat(s.values[i]), name: s.name }));
    const ys = cfg.series.map((s) => Y(s.values[i])).filter(isFinite);
    showTip(host, tip, cfg.xLabel(xs[i], i), rows, x, Math.min.apply(null, ys));
  }
  function nearest(px) {
    let best = 0, dist = Infinity;
    xs.forEach((v, i) => { const d = Math.abs(X(v) - px); if (d < dist) { dist = d; best = i; } });
    return best;
  }
  overlay.addEventListener("pointermove", (ev) => {
    const box = svg.getBoundingClientRect();
    show(nearest((ev.clientX - box.left) * W / box.width));
  });
  overlay.addEventListener("pointerleave", () => { hideTip(tip); cross.setAttribute("opacity", 0); dots.forEach((d) => d.setAttribute("opacity", 0)); });
  overlay.addEventListener("focus", () => show(current));
  overlay.addEventListener("blur", () => { hideTip(tip); cross.setAttribute("opacity", 0); dots.forEach((d) => d.setAttribute("opacity", 0)); });
  overlay.addEventListener("keydown", (ev) => {
    if (ev.key === "ArrowLeft") { show(Math.max(current - 1, 0)); ev.preventDefault(); }
    if (ev.key === "ArrowRight") { show(Math.min(current + 1, xs.length - 1)); ev.preventDefault(); }
  });
}

function barPath(x, y0, y1, w) {
  const r = Math.min(4, Math.abs(y1 - y0), w / 2);
  if (Math.abs(y1 - y0) < 0.5) return "";
  if (y1 < y0) return "M" + x + " " + y0 + "V" + (y1 + r) + "Q" + x + " " + y1 + " " + (x + r) + " " + y1 + "H" + (x + w - r) + "Q" + (x + w) + " " + y1 + " " + (x + w) + " " + (y1 + r) + "V" + y0 + "Z";
  return "M" + x + " " + y0 + "V" + (y1 - r) + "Q" + x + " " + y1 + " " + (x + r) + " " + y1 + "H" + (x + w - r) + "Q" + (x + w) + " " + y1 + " " + (x + w) + " " + (y1 - r) + "V" + y0 + "Z";
}
function barChart(host, cfg) {
  host.replaceChildren();
  const W = Math.max(host.clientWidth, 280), H = cfg.height || 260;
  const m = { t: 22, r: 12, b: 30, l: 48 };
  const items = cfg.items, n = items.length;
  const vals = items.map((d) => d[cfg.key]).filter((v) => v !== null);
  const ticks = niceTicks(Math.min(0, ...vals), Math.max(0, ...vals), 5);
  const lo = ticks[0], hi = ticks[ticks.length - 1];
  const slot = (W - m.l - m.r) / n, bw = Math.min(24, slot * 0.62);
  const X = (i) => m.l + i * slot;
  const Y = (v) => m.t + (hi - v) / (hi - lo) * (H - m.t - m.b);
  const svg = svgEl("svg", { viewBox: "0 0 " + W + " " + H, width: W, height: H, role: "img", "aria-label": cfg.title }, host);
  const first = items.findIndex((d) => d.split === "holdout");
  if (first >= 0) {
    svgEl("rect", { x: X(first), y: m.t, width: W - m.r - X(first), height: H - m.t - m.b, fill: "var(--band)" }, svg);
    const t = svgEl("text", { x: X(first) + 6, y: m.t - 7, class: "bandlabel" }, svg); t.textContent = "留出期";
  }
  for (const t of ticks) {
    svgEl("line", { x1: m.l, x2: W - m.r, y1: Y(t), y2: Y(t), stroke: t === 0 ? "var(--axis)" : "var(--grid)", "stroke-width": 1 }, svg);
    const lab = svgEl("text", { x: m.l - 8, y: Y(t) + 4, "text-anchor": "end", class: "tick" }, svg); lab.textContent = pct(t, 0);
  }
  let year = null;
  items.forEach((d, i) => {
    if (d.year !== year) {
      year = d.year;
      const lab = svgEl("text", { x: X(i) + slot / 2, y: H - m.b + 18, "text-anchor": "middle", class: "tick" }, svg); lab.textContent = String(year);
    }
  });
  const tip = tooltip(host);
  items.forEach((d, i) => {
    const v = d[cfg.key];
    const x = X(i) + (slot - bw) / 2;
    if (v !== null) {
      const p = barPath(x, Y(0), Y(v), bw);
      if (p) svgEl("path", { d: p, fill: v >= 0 ? "var(--pos)" : "var(--neg)" }, svg);
    }
    const hit = svgEl("rect", { x: X(i), y: m.t, width: slot, height: H - m.t - m.b, fill: "transparent", class: "bar-hit", tabindex: 0 }, svg);
    const rows = [
      { color: v === null ? null : v >= 0 ? "var(--pos)" : "var(--neg)", rect: true, value: v === null ? "未满 60 日" : pct(v), name: cfg.name },
      { value: String(d.n), name: "个事件" },
    ];
    const on = () => { hit.setAttribute("fill", "var(--accent-wash)"); showTip(host, tip, d.label + (d.split === "holdout" ? "（留出期）" : ""), rows, X(i) + slot / 2, v === null ? Y(0) : Math.min(Y(v), Y(0))); };
    const off = () => { hit.setAttribute("fill", "transparent"); hideTip(tip); };
    hit.addEventListener("pointerenter", on); hit.addEventListener("pointerleave", off);
    hit.addEventListener("focus", on); hit.addEventListener("blur", off);
  });
}

function table(host, head, rows) {
  const t = htmlEl("table", "", undefined, host);
  const tr = htmlEl("tr", "", undefined, htmlEl("thead", "", undefined, t));
  for (const h of head) htmlEl("th", "", h, tr);
  const body = htmlEl("tbody", "", undefined, t);
  for (const r of rows) { const row = htmlEl("tr", "", undefined, body); for (const c of r) htmlEl("td", "", c, row); }
}

function render() {
  const P = DATA.paths, x = P.x;
  const all = [];
  for (const u in P.series) for (const t in P.series[u]) all.push(...P.series[u][t].values);
  const dom = [Math.min(...all), Math.max(...all)];
  const xLabel = (v) => v === -0.5 ? "第 0 日开盘（入场）" : v === x[0] ? "第 " + v + " 日收盘（起点）" : "第 " + v + " 日收盘";
  const N = DATA.signalName || "SUE";
  const tiers = [["top", N + " 最高三分之一", "最高组", "var(--series-1)"], ["middle", "中间三分之一", "中间组", "var(--neutral)"], ["bottom", N + " 最低三分之一", "最低组", "var(--series-2)"]];
  for (const [u, id, title] of [["tech", "path-tech", "科技股"], ["placebo", "path-placebo", "非科技、非金融股"]]) {
    lineChart(document.getElementById(id), {
      title: title + "：公告前后累计行业超额收益", x: x, height: 290, endLabels: true, yDomain: dom,
      series: tiers.map(([k, name, short, color]) => ({ name: name, short: short, color: color, values: P.series[u][k].values })),
      yFormat: (v) => pct(v, 0), valueFormat: (v) => pct(v), xLabel: xLabel,
      xTicks: [-5, 0, 10, 20, 30, 40, 50, 60].map((v) => ({ x: v, label: v === 0 ? "0" : String(v) })),
      markers: [{ x: -0.5, label: "开盘入场" }],
    });
  }
  barChart(document.getElementById("bars"), { title: DATA.barsTitle || "科技 SUE 各报告期 60 日价差", items: DATA.bars, key: "s60", name: "60 日价差（高组减低组）", height: 260 });
  const A = DATA.account, idx = A.dates.map((_, i) => i);
  const yearTicks = []; let yr = null;
  A.dates.forEach((d, i) => { const y = d.slice(0, 4); if (y !== yr) { yr = y; if (i > 15) yearTicks.push({ x: i, label: y }); } });
  const hold = A.dates.findIndex((d) => d >= A.holdout);
  lineChart(document.getElementById("wealth"), {
    title: "科技组合累计收益", x: idx, height: 300, endLabels: true,
    series: [
      { name: (DATA.signalName || "SUE") + " 最高组（费后）", short: "最高组费后", color: "var(--series-1)", values: A.top },
      { name: (DATA.signalName || "SUE") + " 最低组（费后）", short: "最低组费后", color: "var(--series-2)", values: A.bottom },
      { name: "科技等权（毛收益）", short: "科技等权", color: "var(--neutral)", values: A.bench },
    ],
    yFormat: (v) => pct(v, 0), valueFormat: (v) => pct(v, 1), xLabel: (v, i) => A.dates[i],
    xTicks: yearTicks, bands: hold > 0 ? [{ from: hold, to: idx.length - 1, label: "留出期" }] : [],
  });
}

function tables() {
  const P = DATA.paths, pick = [0, 1, 5, 6, 7, 8, 12, 27, 67];
  table(document.getElementById("t-path"), ["日", "科技 高", "科技 中", "科技 低", "非科技 高", "非科技 中", "非科技 低"],
    pick.map((i) => [P.x[i] === -0.5 ? "0 开盘" : String(P.x[i]),
      ...["tech", "placebo"].flatMap((u) => ["top", "middle", "bottom"].map((t) => pct(P.series[u][t].values[i])))]));
  table(document.getElementById("t-bars"), ["报告期", "样本", "事件", "20 日价差", "60 日价差"],
    DATA.bars.map((d) => [d.label, d.split === "holdout" ? "留出" : "选型", String(d.n), pct(d.s20), pct(d.s60)]));
  const A = DATA.account, rows = [];
  let yr = null;
  A.dates.forEach((d, i) => { const y = d.slice(0, 4); const next = A.dates[i + 1]; if (!next || next.slice(0, 4) !== y) rows.push([d, pct(A.top[i], 1), pct(A.bottom[i], 1), pct(A.bench[i], 1)]); });
  table(document.getElementById("t-wealth"), ["年末", "最高组费后", "最低组费后", "科技等权"], rows);
  table(document.getElementById("t-robust"), ["口径（选型期）", "事件", "5 日", "20 日", "60 日", "20 日 IC"],
    DATA.robust.map((r) => [r.name, r.events.toLocaleString(), pct(r.s5) + "（t=" + r.t5.toFixed(2) + "）",
      pct(r.s20) + "（t=" + r.t20.toFixed(2) + "）", pct(r.s60) + "（t=" + r.t60.toFixed(2) + "）", r.ic20.toFixed(3)]));
}
document.getElementById("theme").addEventListener("click", () => {
  const root = document.documentElement;
  const dark = root.dataset.theme ? root.dataset.theme === "dark" : matchMedia("(prefers-color-scheme: dark)").matches;
  root.dataset.theme = dark ? "light" : "dark";
  render();
});
render(); tables();
let timer; addEventListener("resize", () => { clearTimeout(timer); timer = setTimeout(render, 120); });
"""


def page(m: dict, data: dict) -> str:
    t, pl, th = m["tech"], m["placebo"], m["tech_hold"]
    top, bottom, bench, dbl = m["top_net"], m["bottom_net"], m["bench"], m["top_double"]
    c, rx = m["conc"], m["reaction"]
    gap_vs_bench = (top["annual"] - bench["annual"]) * 100
    reaction_gap = rx["tech"]["top"] - rx["tech"]["bottom"]
    rec = m["receipt"]
    q1t = "、".join(signed(v) for v in m["q1_tech"])
    q1p = "、".join(signed(v) for v in m["q1_placebo"])
    xs, tech_path = data["paths"]["x"], data["paths"]["series"]["tech"]
    gap_at = lambda i: tech_path["top"]["values"][i] - tech_path["bottom"]["values"][i]
    pre_gap, open_gap, end_gap = gap_at(xs.index(-1)), gap_at(xs.index(-0.5)), gap_at(len(xs) - 1)
    body = f"""
<header class="top"><div><div class="eyebrow">FactorLab · research 分支 · 线 2 科技认知差 · T-SUE 试点</div>
<h1>科技股的盈利超预期，市场三天内就消化了</h1>
<p class="lede">这次检验的是：沪深科技股（申万电子、计算机、通信、传媒）发布定期报告后，如果单季利润大幅好于或差于自身历史，股价会不会在之后几周继续朝同一方向走（盈利公告后漂移）。如果会，说明市场对财报信息反应不足，存在可以交易的"认知差"。</p></div>
<button class="theme" id="theme" type="button">切换深色 / 浅色</button></header>

<div class="verdict"><strong>结论：不会。</strong>财报公布前后三天，高超预期组已经比低超预期组多涨 {reaction_gap:.2f} 个百分点；能开盘买入之后，60 日内两组几乎不再拉开（{signed(t["spread60_mean"]*100)}，t={t["spread60_t"]:.2f}）。按超预期最高三分之一建仓的组合费后年化 {top["annual"]*100:.2f}%，比科技等权低 {abs(gap_vs_bench):.2f} 个百分点。按事先冻结的规则，这个规格不推进。</div>

<section class="tiles" aria-label="关键数字">
<div class="tile"><div class="label">选型期科技事件</div><div class="value">{int(t["events"]):,}</div><div class="sub">{int(t["periods"])} 个报告期，2021 下半年至 2025 年；2026 年 {int(th["events"]):,} 个事件留作检验</div></div>
<div class="tile"><div class="label">公告三日反应：高组 − 低组</div><div class="value">{signed(reaction_gap, 2, " pp")}</div><div class="sub">高组 {signed(rx["tech"]["top"])}，低组 {signed(rx["tech"]["bottom"])}，相对同行业</div></div>
<div class="tile"><div class="label">入场后 60 日价差</div><div class="value">{signed(t["spread60_mean"]*100)}</div><div class="sub">t={t["spread60_t"]:.2f}；20 日 {signed(t["spread20_mean"]*100)}，5 日 {signed(t["spread5_mean"]*100)}</div></div>
<div class="tile"><div class="label">最高组费后年化 / 科技等权</div><div class="value">{top["annual"]*100:.1f}% / {bench["annual"]*100:.1f}%</div><div class="sub">最低组费后 {bottom["annual"]*100:.1f}%；双倍成本 {dbl["annual"]*100:.1f}%</div></div>
</section>

<h2>1. 价格在开盘入场前就跳到位了</h2>
<p class="lede">把每个事件对齐到"发布后第一个可交易日"（第 0 日），画出相对同一申万一级行业的累计超额收益。第 0 日开盘那一点之前的涨跌，包括夜里发布后第二天的开盘跳空，都是买不到的；之后几乎是平的。非科技股的形状一样，没有看到科技股特有的反应不足。</p>
<p class="lede">科技股高组与低组的差距：发布前一天收盘已有 {pre_gap:.2f} 个百分点，入场开盘时 {open_gap:.2f}，第 60 日 {end_gap:.2f}。超过三分之一的反应发生在正式报告发布之前，说明信息往往更早流出（业绩预告、快报或其他渠道），这也是下一步先测预告和快报的原因。</p>
<div class="card"><div class="legend"><span><i class="key-line" style="background:var(--series-1)"></i>SUE 最高三分之一</span><span><i class="key-line" style="background:var(--neutral)"></i>中间三分之一</span><span><i class="key-line" style="background:var(--series-2)"></i>SUE 最低三分之一</span></div>
<div class="multiples"><div><h3>科技股</h3><div class="chart" id="path-tech"></div></div><div><h3>非科技、非金融股（对照）</h3><div class="chart" id="path-placebo"></div></div></div>
<p class="note">选型期事件，按报告期内三分组后取等权平均；起点为第 −6 日收盘。悬停或用方向键查看每一天的数值。</p>
<details><summary>表格视图</summary><div id="t-path"></div></details></div>

<h2>2. 逐期看，价差方向不稳定</h2>
<p class="lede">每个报告期内，SUE 最高组减最低组的 60 日行业超额收益。选型期 {int(t["periods"])} 期中 {t["spread60_positive_share"]*100:.0f}% 为正，但正负幅度相互抵消，平均 {signed(t["spread60_mean"]*100)}。留出期的正值主要来自 2026 年一季报一期。</p>
<div class="card"><div class="legend"><span><i class="key-rect" style="background:var(--pos)"></i>高组跑赢低组</span><span><i class="key-rect" style="background:var(--neg)"></i>低组跑赢高组</span></div>
<div class="chart" id="bars"></div>
<details><summary>表格视图</summary><div id="t-bars"></div></details></div>

<h2>3. 后续财报披露时也没有兑现</h2>
<p class="lede">线 2 的假设是：如果真有认知差，价差应该在下一次信息确认时兑现。持有 120 个交易日，选型期科技股的高低组价差为 {signed(c["spread_all"]*100)}，其中落在之后各次定期报告前后一天窗口里的部分是 {signed(c["spread_in_windows"]*100)}；这些窗口只占持有天数的 {c["window_share_of_days"]*100:.1f}%。价差没有在披露窗口集中，不支持"认知差"的解释。</p>

<h2>4. 做成组合：跑不赢科技等权</h2>
<p class="lede">入场条件：SUE 不低于此前 365 天同池 SUE 的 2/3 分位数；持有 60 个交易日，活跃持仓等权，买入 8.1、卖出 13.1 个基点。选型期最高组费后年化 {top["annual"]*100:.2f}%，最大回撤 {top["max_drawdown"]*100:.1f}%；科技等权 {bench["annual"]*100:.2f}%。最高组与最低组只差 {(top["annual"]-bottom["annual"])*100:.2f} 个百分点。留出期最高组 {signed(m["top_hold"]["total"]*100)}，科技等权 {signed(m["bench_hold"]["total"]*100)}，样本只有 218 个交易日。</p>
<div class="card"><div class="legend"><span><i class="key-line" style="background:var(--series-1)"></i>SUE 最高组（费后）</span><span><i class="key-line" style="background:var(--series-2)"></i>SUE 最低组（费后）</span><span><i class="key-line" style="background:var(--neutral)"></i>科技等权（毛收益）</span></div>
<div class="chart" id="wealth"></div>
<details><summary>表格视图（年末累计）</summary><div id="t-wealth"></div></details></div>

<h2>5. 换口径，结论不变</h2>
<div class="card"><div id="t-robust"></div>
<p class="note">价差为每个报告期"最高组减最低组"的行业超额收益在报告期间的平均，t 值按报告期计算。疑似修订：公布同比与存储值相差 1 个百分点以上，占 {rec["revision_flag_share"]*100:.1f}%。</p></div>

<h2>6. 这个方向还要继续吗？</h2>
<p class="lede"><strong>继续线 2，但换掉要测的东西。</strong>这次说明的是：<em>定期报告里的标题利润</em>在 A 股科技股上很快被定价，散户多、关注度高的科技板块并不缺这类信息。认知差如果存在，更可能藏在需要解读、扩散更慢的信息里，而不是财报的利润数字本身。</p>
<div class="cols">
<div class="step"><span class="tag">停止</span><h3>按正式财报 SUE 做多</h3><p>选型期价差不显著、不在披露窗口兑现、组合跑输等权。阶段记为「已回测」，SUE 留作事件定义和对照。</p></div>
<div class="step"><span class="tag">先做，约 1–2 天</span><h3>业绩预告与快报的首次披露</h3><p>年报、半年报的信息常在预告里先出来，正式报告时已经旧了。同一条数据管线换成预告和快报事件，是对"盈利信息认知差"最后一次便宜的检验。<b>停止条件</b>：20 日或 60 日价差 t 值不到 2，或不集中在后续披露窗口，就关闭"盈利公告"这一支。</p></div>
<div class="step"><span class="tag">然后，需要补数据</span><h3>更难被快速定价的信息</h3><p>T-LEAD：合同负债、研发投入、存货与营收周期（同一财报接口补字段即可）；Q-B：分析师上修的逐步扩散；T-NEGLECT：被忽视的公司。这些更贴近"认知差"的本意。</p></div>
</div>
<p class="note">另有一个事后看到的现象，不作为交易依据：4 月下旬随年报一起披露的一季报，选型期 4 年的 60 日价差全部为正（科技 {q1t}；非科技 {q1p}），是全市场现象。若要检验，应在 2027 年 4 月前单独登记规则，作为前瞻实验。</p>

<h2>数据与口径</h2>
<ul>
<li><b>行情</b>：Hugging Face <code>CryUshio/ashare-market-base</code> 固定修订，沪深 A 股不复权日线，2021-05-17 至 2026-11-27；用东方财富已实施分红送转按除权参考价计算复权收益。本机没有 Drive 快照，与两年价值研究不是同一份数据。</li>
<li><b>财报</b>：东方财富业绩报表 <code>RPT_LICO_FN_CPD</code>，归母净利润与发布时间；约 90% 的发布时间在公告日前一天晚上。入场为发布后第一个 09:30 开盘。</li>
<li><b>SUE</b>：单季归母净利润减去年同季，除以此前最多 8 个、至少 4 个同比差额的标准差；当期不进入自己的分母。</li>
<li><b>股票池</b>：{m["month"]} 末科技股 {m["listed"]:,} 只上市、{m["eligible"]:,} 只满足非 ST、上市满 250 日、20 日日均成交额 ≥3,000 万元（2021-12 末为 {m["listed0"]:,} / {m["eligible0"]:,}）。超额收益相对同一申万一级行业合格股票等权。</li>
<li><b>规则冻结</b>：看结果前写入 <code>configs/market-data/tech-sue-pilot.json</code>；没有做参数选择，2026 年入场的事件作为留出期单独报告。</li>
</ul>
<h2>局限</h2>
<ul>
<li>没有中证 500 历史成分，未按成分内外分层；组合账户为简化版，无整手、最低佣金与成交量上限，再平衡不计费用。</li>
<li>东方财富每期只保留一个值，修订可能覆盖首次披露值；业绩预告、快报未作为事件；预期模型是时间序列，没有分析师一致预期。</li>
<li>越过涨跌幅且无已知公司行动的 859 个证券日记为缺失，其中 841 个是 ST 股（研究已排除 ST）。</li>
</ul>
<p class="note">生成自 <code>outputs/tech-sue/pilot-v1</code>；研究配置 SHA-256 <code>{rec["config_sha256"][:12]}…</code>，构建回执 SHA-256 <code>{rec["build_receipt_sha256"][:12]}…</code>，运行于 {rec["run_at_utc"]}。详细报告见 <code>docs/TECH_SUE_PILOT.md</code>。</p>
"""
    payload = json.dumps(data, ensure_ascii=False, separators=(",", ":")).replace("<", "\\u003c")
    return ("<!doctype html>\n<html lang=\"zh-CN\"><head><meta charset=\"utf-8\">"
            "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">"
            "<title>T-SUE 试点：科技股盈利超预期</title><style>" + CSS + "</style></head>"
            "<body class=\"viz-root\"><main>" + body + "</main>"
            "<script type=\"application/json\" id=\"report-data\">" + payload + "</script>"
            "<script>" + JS + "</script></body></html>\n")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("build", type=Path)
    parser.add_argument("run", type=Path)
    args = parser.parse_args(argv)
    metrics, data = collect(args.run, args.build)
    out = args.run / "report.html"
    out.write_text(page(metrics, data), encoding="utf-8")
    print(out)


if __name__ == "__main__":
    main()
