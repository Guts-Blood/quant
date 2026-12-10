"""Plot net account paths and 60-session forward Rank IC from the published ledgers."""

import matplotlib.dates as mdates
import matplotlib.pyplot as plt
import pandas as pd
from matplotlib import font_manager

from .cash_value_panel import CFG, DEST

STYLES = {
    "blend": ("E/P 与现金兑现各半", "#087368", "-"),
    "screen": ("两年兑现后选 E/P", "#a64d28", "-"),
    "ep": ("普通 E/P", "#345dac", "--"),
    "cash_quality": ("单用现金兑现", "#8b6696", ":"),
    "equal_weight": ("同池等权", "#616c77", "--"),
}


def main():
    fonts = {f.name for f in font_manager.fontManager.ttflist}
    plt.rcParams["font.sans-serif"] = [
        f
        for f in [
            "Noto Sans CJK SC",
            "Noto Sans CJK JP",
            "Microsoft YaHei",
            "PingFang SC",
        ]
        if f in fonts
    ] + ["DejaVu Sans"]
    plt.rcParams["axes.unicode_minus"] = False
    nav = pd.read_csv(DEST / "nav.csv.gz", parse_dates=["date"])
    nav = nav.loc[nav.era.eq("quarterly") & nav.cost_multiplier.eq(1)]
    wide = nav.pivot(index="date", columns="arm", values="nav") / CFG["initial_cash"]
    ic = pd.read_csv(DEST / "rank-ic-by-date.csv", parse_dates=["date"])
    ic = ic[ic.horizon.eq(60)].pivot(index="date", columns="factor", values="rank_ic")
    fig, (upper, lower) = plt.subplots(
        2, 1, figsize=(10.2, 7.8), gridspec_kw={"height_ratios": [1.6, 1]}
    )
    fig.subplots_adjust(left=0.09, right=0.975, top=0.85, bottom=0.09, hspace=0.45)
    fig.text(
        0.09,
        0.955,
        "现金兑现能改善价值选股吗？",
        fontsize=21,
        fontweight="bold",
        color="#193344",
    )
    fig.text(
        0.09,
        0.912,
        "历史中证 500 非金融股样本　·　2021 年 5 月至 2026 年 9 月　·　季度调仓",
        fontsize=10,
        color="#46596a",
    )
    for key, (title, col, style) in STYLES.items():
        upper.plot(
            wide.index,
            wide[key],
            color=col,
            ls=style,
            lw=1.65 if key == "blend" else 1.05,
            label=title,
            zorder=4 if key == "blend" else 2,
        )
    upper.axhline(1, color="#a8b2b8", lw=0.7)
    upper.set_title("费后账户净值", loc="left", fontsize=13, fontweight="bold")
    upper.legend(
        loc="upper left", ncol=2, fontsize=9, framealpha=0.88, edgecolor="white"
    )
    for key in ("blend", "ep"):
        title, col, style = STYLES[key]
        lower.plot(
            ic.index,
            ic[key],
            color=col,
            linestyle=style,
            marker="o",
            ms=3.6,
            lw=1.4,
            label=title,
        )
    lower.axhline(0, color="#667685", lw=0.9)
    lower.set_title(
        "每期对随后 60 个交易日收益的 Rank IC",
        loc="left",
        fontsize=13,
        fontweight="bold",
    )
    lower.legend(
        loc="upper left", ncol=2, fontsize=9, frameon=False, bbox_to_anchor=(0, -0.13)
    )
    for ax in (upper, lower):
        ax.axvline(
            pd.Timestamp(CFG["split_first_late_signal"]),
            color="#8d999e",
            ls=":",
            lw=0.9,
        )
        ax.set_xlim(wide.index[0], wide.index[-1])
        ax.xaxis.set_major_locator(mdates.YearLocator())
        ax.xaxis.set_major_formatter(mdates.DateFormatter("%Y"))
        ax.grid(axis="y", color="#e1e7eb", lw=0.7)
        ax.spines[["top", "right"]].set_visible(False)
        ax.spines[["bottom", "left"]].set_color("#c2cbd2")
        ax.tick_params(labelsize=9, colors="#4a5867")
    destination = DEST / "performance-and-ic.png"
    fig.savefig(destination, dpi=155, bbox_inches="tight", pad_inches=0.18)
    plt.close(fig)


if __name__ == "__main__":
    main()
