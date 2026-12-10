"""Plot the three follow-up portfolios from their published daily ledgers."""

from pathlib import Path

import matplotlib.dates as mdates
import matplotlib.pyplot as plt
import pandas as pd
from matplotlib import font_manager


DATA = Path(__file__).resolve().parents[1] / "research/broad-pilots"
CAPITAL = 1_000_000


def main():
    fonts = {font.name for font in font_manager.fontManager.ttflist}
    candidates = ["Noto Sans CJK SC", "Noto Sans CJK JP", "Microsoft YaHei", "PingFang SC"]
    plt.rcParams["font.sans-serif"] = [f for f in candidates if f in fonts] + ["DejaVu Sans"]
    plt.rcParams["axes.unicode_minus"] = False

    earnings_path = next(DATA.glob("01-deep-nav.csv*"))
    earnings = pd.read_csv(earnings_path, parse_dates=["date"])
    earnings = earnings.loc[earnings.era.eq("independent") & earnings.cost_multiplier.eq(1)]
    earnings = earnings.pivot(index="date", columns="arm", values="nav")
    selections = pd.read_csv(DATA / "01-deep-selections.csv", parse_dates=["signal"])
    first_signal = selections.loc[selections.era.eq("independent"), "signal"].min()
    earnings.loc[first_signal] = CAPITAL
    cash = pd.read_csv(DATA / "03-deep-daily.csv", parse_dates=["date"])
    cash = cash.loc[cash.horizon.eq(60) & cash.cost_multiple.eq(1)]
    cash = cash.pivot(index="date", columns="arm", values="nav")
    delay = pd.read_csv(DATA / "06-deep-nav.csv", index_col=0, parse_dates=True)
    panels = [
        ("01   三年正常盈利与普通盈利收益率", "较早检验期 · 半年调仓", earnings,
         ("normalized_top", "三年正常盈利"), ("ttm_top", "最近十二个月盈利")),
        ("03   利润的现金兑现", "每年 5 月末选股 · 持有 60 个交易日", cash,
         ("persistent", "连续两年兑现"), ("one_year", "仅最近一年兑现")),
        ("06   弱行业中的反应速度", "每 5 个交易日选股 · 持有 5 个交易日", delay,
         ("weak_all_cost1_fast_nav", "反应快"), ("weak_all_cost1_slow_nav", "反应慢")),
    ]
    fig, axes = plt.subplots(3, 1, figsize=(10, 9.8))
    fig.subplots_adjust(left=0.08, right=0.97, top=0.85, bottom=0.065, hspace=0.76)
    fig.text(0.08, 0.965, "三个方向的费后账户净值", fontsize=21, weight="bold", color="#162f45")
    fig.text(0.08, 0.932, "各账户起始资金 100 万元，净值基准为 1。横轴为各项研究实际覆盖日期。",
             fontsize=11, color="#46596a")
    for ax, (title, context, ledger, left, right) in zip(axes, panels):
        ax.set_title(title, loc="left", pad=12, fontsize=13, weight="bold", color="#162f45")
        ax.set_title(context, loc="right", pad=12, fontsize=9, color="#46596a")
        ax.axhline(1, lw=0.7, color="#748491")
        for (col, label), color in zip([left, right], ["#087269", "#a94c29"]):
            nav = ledger[col].sort_index().dropna().div(CAPITAL)
            ax.plot(nav.index, nav, color=color, lw=1.35,
                    label=f"{label}  {nav.iat[-1] - 1:+.2%}")
        ax.set_ylabel("净值", fontsize=9)
        ax.xaxis.set_major_locator(mdates.YearLocator())
        ax.xaxis.set_major_formatter(mdates.DateFormatter("%Y"))
        ax.tick_params(colors="#46596a", labelsize=9)
        ax.margins(x=0)
        ax.grid(axis="y", color="#e2e7eb", lw=0.7)
        for side in ("top", "right"):
            ax.spines[side].set_visible(False)
        for side in ("left", "bottom"):
            ax.spines[side].set_color("#bac6cc")
        ax.legend(loc="upper left", bbox_to_anchor=(0, -0.16), ncol=2,
                  borderaxespad=0, frameon=False, fontsize=9)
    target = DATA / "figures/fee-adjusted-nav.png"
    target.parent.mkdir(exist_ok=True)
    fig.savefig(target, dpi=155, facecolor="white", bbox_inches="tight", pad_inches=0.20)
    plt.close(fig)


if __name__ == "__main__":
    main()
