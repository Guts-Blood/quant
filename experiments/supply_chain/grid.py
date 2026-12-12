"""炬华科技国网计量采购回放。Python 3 标准库可复算。原件日期及哈希见 research/six-studies/03/sources.csv。"""

from decimal import ROUND_HALF_UP
from decimal import Decimal as D

# 中标总额(万元)、A 级单相数量(只)和分项金额(万元)、B 级三相数量与分项金额。
awards = {
    "AN202404151630224478": (
        "16142.299165",
        580000,
        "10865.402000",
        55000,
        "2672.574300",
    ),
    "AN202409031639714918": (
        "12049.347318",
        210000,
        "3757.882800",
        99000,
        "4595.904360",
    ),
    "AN202506051685309669": (
        "19743.343672",
        500000,
        "7681.175000",
        165000,
        "6450.011750",
    ),
    "AN202509241749721919": (
        "14191.970015",
        320000,
        "4319.764000",
        75000,
        "2544.189350",
    ),
}
# 计量与采集系统分部营收、营业成本，元。年报及半年报按披露期列示。
reports = {
    "AN202408271639494446": ("815680432.46", "393790414.49"),
    "AN202504201659435897": ("1641424178.43", "801808572.06"),
    "AN202508271735395324": ("709517412.96", "397209487.03"),
    "AN202604271821628789": ("1457336779.04", "807096347.01"),
    "AN202608250006748971": ("565364020.20", "308618030.96"),
}


def h2(year, first_half):
    return tuple(x - y for x, y in zip(year, first_half))


def margin(period):
    return 1 - period[1] / period[0]


def main():
    rows = [tuple(map(D, row)) for row in awards.values()]
    for i, (total, qa, a, qb, b) in enumerate(rows):
        print(list(awards)[i], f"A {10000 * a / qa:.2f} 元，B {10000 * b / qb:.2f} 元")
        if i >= 2:
            prev, n_a, p_a, n_b, p_b = rows[i - 2]
            price = (a / qa * n_a + b / qb * n_b) / (p_a + p_b) - 1
            print(f"总额同比 {total / prev - 1:+.2%}，固定组合单价同比 {price:+.2%}")
    # 海兴电力预中标，2024 和 2025 各自第二批 A 级单相表。
    print(
        f"海兴 A 级预中标价格 {D('3773.05') * 10000 / 210000:.2f} → {(D('4233.12') * 10000 / 320000).quantize(D('0.01'), rounding=ROUND_HALF_UP):.2f} 元"
    )
    first24, fy24, first25, fy25, first26 = [
        tuple(map(D, row)) for row in reports.values()
    ]
    for name, base, after in [
        ("2025H2", h2(fy24, first24), h2(fy25, first25)),
        ("2026H1", first25, first26),
    ]:
        print(
            f"{name} 收入同比 {after[0] / base[0] - 1:+.2%}，毛利率 {margin(base):.2%} → {margin(after):.2%}，同比 {(margin(after) - margin(base)) * 100:+.2f} 个百分点"
        )


if __name__ == "__main__":
    main()
