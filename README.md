# A 股日频因子研究 · FactorLab

用普通 Python 在本地计算因子、检查预测能力，再按明确的成交规则回测组合。内置短期反转、动量、低波动和盈利收益率。每次实验生成一份可离线打开的 HTML 报告，以及逐日因子、持仓、委托和净值 CSV。

## 第一次运行

在仓库根目录使用 Python 3.11+。以下 PowerShell 命令创建项目专用环境，两个配置都使用仓库附带的虚构样本。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e .
.\.venv\Scripts\python.exe -m factorlab run configs/reversal.toml
.\.venv\Scripts\python.exe -m factorlab scan configs/momentum_grid.toml
```

打开命令打印的 `report.html`。单次实验展示各时段的 Rank IC、分组收益、因子覆盖率和费后净值。扫描示例比较两种动量窗口与两种持仓数量的四个组合，仅使用训练期和验证期。

## 中证 500 行业低 PE 目标名单

这条策略从中证 500 的历史成分股中选股。研究起点按各申万一级行业合格股票数分配十个名额，随后固定为公用事业、医药生物、国防军工、基础化工、有色金属、机械设备、电力设备、电子、计算机、非银金融各一席。每席占**本策略资金的 10%**，可与其他策略单独记账。

- 启用当天及此后每月首个交易日收盘选股，下一交易日开盘使用名单。各行业按正的滚动市盈率（TTM PE）从低到高排，非正或缺失 PE 排末尾，同分按股票代码升序。上期目标股票仍在本行业前两名时优先保留。
- 每个信号日都检查资格。股票须为当日成分股、可交易且非 ST，近 61 个交易日均有可交易的原始收盘价，近 20 日平均成交额至少 3000 万元，并有完整的近 20 日复权收益率、已知行业和正市值。若股票失去资格，或当时已知它将在下一交易日移出指数，该席转现金，到下次月度选股再补。排名只使用 PE。
- 名单逐日给出目标权重和信号日原始收盘价。原回测每天按本策略前收净值和前收股价换算目标股数，向下取整到 100 股，在下一交易日开盘模拟成交。实盘下单时以该仓位的实际持仓、可用资金和成交回报为准。

在已安装 FactorLab 的环境中，按[策略配置](configs/market-data/industry-pe-monthly.toml)将实际数据放入 `datasets/industry-pe/`。用下面的命令生成指定收盘日对应的下一交易日目标，日期为调用示例。

```bash
python -m factorlab industry-pe configs/market-data/industry-pe-monthly.toml --as-of 2026-12-03 --out outputs/industry-pe-20261203.json
```

默认从研究首个信号日 `2024-11-19` 连续还原名单。新开独立仓位可加 `--start YYYY-MM-DD` 指定首次选股日，以后每天沿用同一起点，以便还原留任和空席。首个信号日需要至少 61 个交易日的行情（含当日）。输出包含信号截止时点、适用交易日、是否月度选股、十个行业席位、现金权重以及配置和输入文件的指纹。

| 本地输入 | 需要准备的内容 |
| --- | --- |
| `calendar.csv` | 一列 `date`，按沪深交易日递增，至少覆盖到下一个开盘日。 |
| `panel.csv` | 一行一股一日，含 `date,symbol,adj_close,close,amount,is_st,tradable,pe_ttm,industry,market_cap,available_at,ingested_at`。可另给复权日收益率 `return`，缺列时从相邻交易日复权收盘价推导。覆盖历史成分的当日记录及入选所需历史，停牌用显式状态记录。成交额以元计，行业使用上列申万一级行业名称，PE、行业和市值使用当时已知的版本。 |
| `membership.csv` | 起始成分及历次纳入、移出事件，含 `symbol,effective_date,available_at,ingested_at,is_member,source_id`。代码格式与行情一致。 |

默认使用 `observed` 模式，上海时间 16:00 截止。行情与成分事件使用带时区的可用时间和实际采集时间。次日只需交易日历及当时已知的成分变更。历史重建可在单独配置中使用 `public`，其输出带有历史重建标记。完整字段约定见[研究指南](docs/RESEARCH.md)。

## 目录

点击仓库结构图可放大，查看各模块的职责、数据流向和运行产物。

[![FactorLab 仓库结构与运行流程](docs/architecture.svg)](docs/architecture.svg)

| 路径 | 内容 |
| --- | --- |
| `src/factorlab/data/`、`universe.py` | 输入校验、交易日历、历史股票池、财务数据版本和来源 |
| `src/factorlab/factors/`、`transforms.py` | 因子公式、去极值、标准化、行业及市值中性化、分数组合 |
| `src/factorlab/labels.py`、`evaluation/` | 未来收益标签、Rank IC、分组差、跨期稳定性、因子相关性 |
| `src/factorlab/portfolio.py`、`backtest/` | 从分数生成目标权重，模拟成交、持仓、费用和净值 |
| `src/factorlab/experiments/`、`reporting.py` | 运行配置、参数扫描、结果清单和 HTML 报告 |
| `configs/`、`tests/fixtures/` | 可以直接运行的配置和离线样本 |
| `experiments/legacy_pilot/` | 旧年份试点的协议、数据适配、回放和审计 |
| `datasets/`、`outputs/` | 自备数据和生成结果，本地保存，由 Git 忽略 |

## 研究约定

日频信号使用收盘后可得的数据，订单按前一交易日净值与原始收盘价确定数量，下一交易日开盘执行。开盘容量依据前一日成交量估算。输出中分别记录费用、拒单原因、应收股息和每日持仓。分组差用于评价因子预测能力，可执行策略收益以组合净值为准。

维护新因子时，在 `factors/` 写纯函数，在 `CATALOG` 登记输入列和研究假设，再用配置选择窗口和组合规则。数据时间约定、财报修订接口及实验产物说明见[研究指南](docs/RESEARCH.md)。原有两个盘中窗口的示例见[窗口回放说明](docs/BACKTEST.md)。

完整离线检查可运行 `python -m unittest discover -s tests -v`。若要生成较长的虚构样本与一套可修改的 JSON 配置，执行 `python -m factorlab demo --out outputs/demo-new`，使用尚未存在的目录。

真实行情快照的恢复、DuckDB 查询库及交易回放验收见[回测数据说明](docs/MARKET_DATA.md)。
