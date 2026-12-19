# 实验入口

从仓库根目录运行 `python -m experiments.<模块>`。研究环境安装 `python -m pip install -e ".[market,legacy,research]"`。正式行情、原始 PDF、历史快照与 E/P 账本需要另外恢复。复现前先按[对应任务](../docs/README.md)核对时点与依赖。

| 方向 | 当前实现 | 旧入口与边界 |
|---|---|---|
| CF | [cash_flow](cash_flow/) 下的 filings、actions、panel、replay、attribution、diagnostics、figure | `cash_value_*` 继续兼容。旧脚本可能写入已发布目录，复算应使用隔离工作区，回放可用 `--out outputs/replay`。 |
| FCST | [forecasting](forecasting/) 负责预测、裁决、评分 | [历史基线](six_studies/forecast.py)只读指定的 Git 提交。独立预测流程见[登记说明](../research/forecasts/README.md)。 |
| FCST | [agent_feedback](agent_feedback/) 离线核查查询顺序、外部项目和合成对照 | [复算命令](../research/agent-feedback/experiments.md)只读已公开的研究材料，不登记概率。 |
| EXP | [expectations.pilot](expectations/pilot.py) | `pilot_dcf` 继续兼容。保留会对自身源码计算哈希的 [shortlist_dcf](shortlist_dcf.py)。 |
| SC | [supply_chain.grid](supply_chain/grid.py) | `six_studies.grid` 保持可用。复算的是供应商披露历史，只能核验给定价格与金额。 |
| TECH | [technology](technology/) 下的 sue、preann 及对应的报告脚本 | `tech_sue`、`tech_preann` 与原报告命令继续兼容。两个数据构建脚本保留冻结配置指向的原路径。 |
| TAIL | [six_studies.tails](six_studies/tails.py) | 用 `--out outputs/tails` 写独立诊断，不改旧组合。 |

[研究工作台](research_workbench.py)读取原台账与已封存日报。[生成器](build_research_html.py)同步研究首页、离线工作台与六个方向。新实验按方向组织，通用评分归入 [factorlab.evaluation](../src/factorlab/evaluation/)。旧广义试点、市场快照、交易与前瞻脚本仍按既有协议运行。

## 只读核验

```sh
python -m experiments.build_research_html --check
python -m experiments.research_workbench --direction SC
python -m experiments.six_studies.coverage
python -m experiments.supply_chain.grid
python -m experiments.forecasting --help
```

完整先导复算见[六项研究记录](../research/six-studies/repo-review.md)。其中仿真用例需要下载数据，预测基线需要本地有完整的历史提交。
