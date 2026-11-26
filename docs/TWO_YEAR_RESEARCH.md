# 中证 500 两年因子验证

2024-11-20 至 2026-11-19 共 485 个交易日。首个信号取 2024-11-19 收盘。E/P（正盈利收益率）通过了本轮同行业对照，建议冻结规格，开始跟踪未来新信号。盈利质量的收益增量依赖公用事业与财报可用口径，建议保留研究权重。

## 主要结果

| 历史组合 | 两年累计费后收益 | 最大回撤 |
|---|---:|---:|
| 行业内 E/P，首日固定十个行业名额 | +28.09% | −18.51% |
| 同行业、相近市值和流动性的五组对照 | 平均 +9.82% | 各组 −19.40% 至 −27.98% |
| 全池 E/P | +17.86% | −15.39% |
| 全池 20 日低波 | −4.19% | −21.02% |
| 全池 E/P 与低波排名等权 | +24.58% | −11.96% |
| 中证 500 全收益指数 H00905 | +8.34% | — |

主比较预先固定十个行业各一个席位。每只高 E/P 股票在同行业按总市值与近 20 日平均成交额的截面百分位匹配最近的五个同业，组成五个有各自账本的对照。原始数据来自历史供应商版本。每组从 10 万元开始，收盘生成信号，下一交易日开盘交易，按 100 股整手、前一日成交量 1% 容量、滑点、最低佣金、过户费与卖出印花税模拟。指数首日收益包含前收至开盘，组合从开盘开始建仓。改用首个收盘至期末同一计量起点，行业内 E/P 为 +26.76%，指数为 +7.34%。[选股规则](../configs/market-data/ranking-two-year.json) · [费用与持仓参数](../configs/market-data/value-lowvol-iv30.json)

E/P 比匹配均值多赚 18.27 个百分点。前一年多赚 11.75 个百分点，后一年 E/P 自身亏损 3.80%，对照亏损 9.53%。9 个日历季度中 6 个领先，两端为不完整季度。十个行业无银行或煤炭席位。非银金融贡献最多，按已实现交易去掉该行业损益，剩余行业合计仍领先 7.54 个百分点。把本金升至 30 万、50 万元重新撮合，差额分别为 18.84、17.96 个百分点，50 万元时实际股票仓位差缩小至 0.90 个百分点。

在全部合格股票中检验行业内部排序，5 日和 20 日平均 Rank IC 分别为 0.037、0.056。用 20 个交易日为块做 5,000 次配对重抽，行业内 E/P 相对五个等初始资本对照组合的日均对数收益差为 +3.17 基点，95% 区间为 −2.37 至 +8.72 基点。配对组共享股票及行情，两年只有一条市场路径。前瞻检验应沿用同一比较规则并单列各行业贡献。

## 盈利质量

在相同非金融样本上比较 E/P 与「2 份 E/P 排名、1 份质量排名」。质量分数是过去四季经营现金流减同期合并净利润，除以期初、期末平均总资产。能覆盖两年的版本允许使用距期末不超过 550 天的财报，已用信号中位账龄为 439 天。若要求最新一期且账龄不超过 190 天，485 个信号日仅 148 日有分数，143 日有至少 10 只。

| 两年可评分共同样本 | E/P | E/P 加质量 | 费后增量 |
|---|---:|---:|---:|
| 直接在全体候选中选股 | +11.72% | +49.76% | +38.03 个百分点 |
| 固定行业名额，在各行业最便宜三分之一中选股 | +26.12% | +32.09% | +5.96 个百分点 |

以上差额按未四舍五入的净值计算。限制行业与估值后，10 万元组合的增量为 5,964.98 元，其中公用事业贡献 7,995.10 元。按原持仓扣除该行业损益后，差额变为 −2.03 个百分点。高质量组相对低质量组的未来 5 日平均收益差为 +0.036%，20 日为 −0.051%，两个分块区间均覆盖零。近期财报覆盖不足与行业集中是暂缓提高权重的直接原因。[两年质量覆盖、版本审计及分组检验](QUALITY_TWO_YEAR.md)

试点另取回 30 家公司共 91 份公告，核验合并报表和修订，20 家可在历史试点按一致口径计算。隧道股份 2023Q3 追溯并表，无法直接把旧报表拼成可比分数；其 2022 年度同份年报分数为 0.54692%。南玻 A 的 2023Q3 分数为 0.4541%。[逐项计算和原公告页码](QUALITY_FILING_PILOT.md)

## 样本与回放核对

- 已校验 485 × 500 个成分证券日的行情、E/P、行业及总市值。纳入预热期时共有 557 日。中航电测换码跨日持仓连续；德邦股份缺失 PE 的成员日以当时已披露利润及当日市值重建。
- 用三次各 50 对正式调样公告修正了 33 个交易日的月末生效偏差，共替换 1,650 个成分证券日。申万行业按历史变动记录，行业归档截至 2026-10-22，之后沿用最后已知分类；截在 10-23 收盘时主组合领先 15.87 个百分点。
- 42 个估值、低波及敏感性组合共 20,370 个组合日对账到分，包括实际持仓涉及的 227 个现金分红证券日及 2 个送转证券日。使用税前每股分配。机构持仓或个人持有期的股息税差异需另行建模。
- 财报供应商的历史版本会被覆盖。每个输入只从其公告日、更新日两者较晚者的次日使用。交叉核对 24 家公司 219 个供应商字段，有 40 个与选定原公告值的差异超过原披露精度。两年结果属于历史重建，读数应结合公告原件试点判断。

## 复现

使用项目的市场依赖，复核公告附件还需 Poppler 的 pdftotext，以及 Python 的 xlrd 与 openpyxl。先按研究说明恢复父快照。行情源固定为 Git 仓库 yangyangzhao0211/ashare-daily 的提交 0025c1e4f94b3603f1ba763d06ee1462595cc3f6。把行情仓库的本地路径传给报价脚本。[父快照说明](MARKET_RESEARCH.md) · [行情上游版本](https://github.com/yangyangzhao0211/ashare-daily/tree/0025c1e4f94b3603f1ba763d06ee1462595cc3f6)

```bash
parent=datasets/market/2026-11-25-v1
source=datasets/two_year
python -m experiments.two_year_quotes /path/to/ashare-daily "$parent" "$source"
python -m experiments.two_year_membership "$parent" "$source"
python -m experiments.two_year_sectors "$parent" "$source"
python -m experiments.deppon_valuation "$parent" "$source"
python -m experiments.two_year_actions "$parent" "$source"
python -m experiments.two_year_panel "$parent" "$source"
python -m experiments.two_year_statements "$parent" "$source"
python -m experiments.two_year_rankings "$source/panel.parquet" "$source/benchmark.parquet" outputs/replay-two-year/rankings --mode strict
python -m experiments.two_year_sensitivity "$source/panel.parquet" "$source/benchmark.parquet" outputs/replay-two-year/rankings outputs/replay-two-year/sensitivity
python -m experiments.two_year_inference "$source/panel.parquet" outputs/replay-two-year/rankings
python -m experiments.two_year_quality "$source" outputs/replay-two-year/quality
```

本次回放的输入输出指纹见[版本回执](../configs/market-data/two-year-research-receipt.json)。原始响应缓存保存在 datasets/two_year；供应商此后更新同一历史记录时，用当次缓存和指纹复验。主运行明细在 outputs/two-year-final，质量明细在 outputs/two-year-quality。
