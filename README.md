# FactorLab ｜ A 股投资研究

[**进入研究决策首页**](research/README.md)　·　[当前路线图](research/ROADMAP.md)　·　[核心结论](research/FINDINGS.md)　·　[模型工作约定](AGENTS.md)

从财报、客户采购和技术采用证据形成经营预测，再对照价格隐含预期与可执行组合。先看[投资逻辑](research/THESIS.md)，需要复现时按[任务指南](docs/README.md)选择材料。离线查看请下载 [workbench.html](research/workbench.html) 后用浏览器打开。

## 第一次运行

在仓库根目录使用 Python 3.11+。以下 PowerShell 命令创建项目专用环境，两个配置都使用仓库附带的虚构样本。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e .
.\.venv\Scripts\python.exe -m factorlab run configs/reversal.toml
.\.venv\Scripts\python.exe -m factorlab scan configs/momentum_grid.toml
```

打开命令打印的 `report.html`。单次实验展示各时段的 Rank IC、分组收益、因子覆盖率和费后净值。扫描示例比较两种动量窗口与两种持仓数量的四个组合，仅使用训练期和验证期。

## 研究环境

在已激活的虚拟环境中安装完整离线测试依赖。Python 3.12 与分支检查环境一致。仅运行上面的虚构样本可保留基础安装。

```sh
python -m pip install -e ".[market,legacy,research]"
python -m pip check
python -m experiments.research_workbench --direction CF
python -m experiments.build_research_html --check
python -m unittest discover -s tests -v
```

[实验目录与兼容命令](experiments/README.md) · [登记预测与盲裁](research/forecasts/README.md)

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

若要生成较长的虚构样本与一套可修改的 JSON 配置，执行 `python -m factorlab demo --out outputs/demo-new`，使用尚未存在的目录。

真实行情快照的恢复、DuckDB 查询库及交易回放验收见[回测数据说明](docs/MARKET_DATA.md)。
