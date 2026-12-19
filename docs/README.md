# 方法与工程入口

研究决策见[研究首页](../research/README.md)。设计实验、运行回测或解释结果前读[运行约定](../README.md#研究约定)，按任务叠加下表适用行。只用可核实的回执报告覆盖。

| 任务 | 必读资料 | 开始前确认 |
|---|---|---|
| 日报与按时点回放 | [采集和封存](../research/hypotheses/daily/README.md)、[隔离对照](../research/hypotheses/daily/trial.md)、[历史复算](../research/hypotheses/pilot/README.md) | 核对公开与采集时钟、原件版本、实绩首发和复核窗口。回放不得写入历史。 |
| 日频因子、扫描 | [日频指南](RESEARCH.md)及本次配置，如[反转](../configs/reversal.toml)、[动量](../configs/momentum_grid.toml) | public 看当时已公开可用版本，observed 还要求已采集。还原股票池、标签与留出期，前收定数量，次日开盘撮合。 |
| 11 点和 14 点窗口 | [窗口回放](BACKTEST.md) | 委托 known_at 早于目标窗口，检查五分钟线结束、T+1、价带、容量、费用与拒单。 |
| 真实行情、恢复、更新 | [行情校验](MARKET_DATA.md)、[研究版本](MARKET_RESEARCH.md)、[快照清单](../configs/market-data/) | 校验 SHA-256 和行情、历史成分、执行表的共同覆盖。执行试点另读[验收命令](EXECUTION_PILOT.md)。 |
| 中证 500 对照、IV30、反向 DCF | [因子实验](FACTOR_EXPERIMENTS.md)、[当时的数据依赖](DATA_INFRA_ROADMAP.md)、[冻结规格](../configs/market-data/value-lowvol-iv30.json) | 核对共同样本、费用和基准。历史计划不代表最新覆盖。没有共同可调仓日则列有效日数、缺口，费后结果留空。 |
| E/P 前瞻 | [运行协议](EP_FORWARD.md)、[登记配置](../configs/market-data/ep-forward.json) | 只读查询 `python -m experiments.research_workbench --ep-status`，缺账本先报告。 |
| 旧试点 | [入口](../experiments/legacy_pilot/README.md)、[历史截面](../experiments/legacy_pilot/protocol.md)、[风险协议](../experiments/legacy_pilot/risk_expectations_protocol_v1.json) | 保留年份、抽样、费用和成交假设。已用于开发的样本标为历史回放。 |

日频查 `manifest.json`，盘中查 `result.json`，行情基线及仓位对照查 `run.json`。用同窗口的订单、持仓与净值对账。研究前先写[假设卡](../research/assumption-verification.md)。

## 日常操作

在仓库根目录运行。入口与旧命令映射见[实验目录](../experiments/README.md)。工作台的浏览器关注和笔记仅随本地浏览器或下载副本保存。

```sh
python -m experiments.research_workbench --search B-03-EP
python -m experiments.hypothesis_daily track
python -m experiments.research_workbench --evidence NIST-PQC --as-of 2024-08-13 --clock public
python -m experiments.build_research_html
python -m unittest discover -s tests -v
```

[历史证据](../research/evidence.md) · [六项先导复算](../research/six-studies/repo-review.md) · [假设与时点](../research/hypotheses/README.md)
