# FactorLab ｜ 研究决策首页

[投资逻辑](THESIS.md) · [核心结论与反例](FINDINGS.md) · [研究路线图](ROADMAP.md) · [判断变更](CHANGELOG.md) · [离线工作台](workbench.html)

**我们能提前判断企业会赚到多少钱吗？价格里已经包含多少？** 先看经营预测能否超越简单基线，再比较价格隐含条件，最后检查扣除费用后能否兑现。三项分别下结论。

## 本轮判断

现金兑现与未来经营现金流的关系值得继续验证。历史组合收益受少数大涨股影响，暂不据此增加策略权重。下一笔研究投入取决于两项结果，财报附注能否改善同题预测，以及客户采购数据能否领先供应商的披露。[证据与改判条件](FINDINGS.md) · [六项先导研究](six-studies/README.md)

[12 月 20 日 · 日报先查什么？](hypotheses/pilot/README.md)　回看八期原档、五次财报后的价格反应和三组对照。[新版日报流程](hypotheses/daily/README.md) · [独立试跑方案](hypotheses/daily/trial.md)

[12 月 19 日 · 金融 Agent 应该先查什么，何时停止？](agent-feedback/README.md)　用年报核查、采购公告和估值反推检验反馈环境。[顶会选读](agent-feedback/papers.md) · [四个公开项目审计](agent-feedback/liqinye.md)

[12 月 13 日研究进展](rounds/2026-12-13/README.md)　补入 36 个公司年，核对 114 份三季报，复查电表采购价格。

## 当前安排

<!-- agenda -->
| 方向 | 顺序 | 本轮任务 |
|---|---|---|
| [CF · 现金流与企业价值](directions/cash-flow.md) | NOW · 25% | 核对 553 对可比结果的现金归属和资本开支，保留两份单体不可比 |
| [FCST · AI 预测与校准](directions/forecasting.md) | NOW · 25% | 逐项人工核验 114 家候选材料和隔离输入包，按时封存首报 |
| [SC · 产业链领先信息](directions/supply-chain.md) | NOW · 30% | 核对买方全量标包、材料成本与交付节奏 |
| [EXP · 价格隐含预期](directions/implied-expectations.md) | NEXT · 10% | 独立预测封存后再做反向估值 |
| [TECH · 技术与商业化](directions/technology.md) | WATCH · 5% | 跟踪技术验收与付费方 |
| [TAIL · 极端收益与组合](directions/tail-returns.md) | WATCH · 5% | 分期归因，预留新样本 |

**最近复核安排**　2027-01-09 · `TAIL-GLD-BTCFLOW-20261231`，2027-01-11 · `GROWTH-CAPITAL`，2027-01-11 · `MAZDA-CAE-20261210`，2027-01-11 · `NIST-PQC`，2027-01-14 · `TECH-MIG-20261214`
<!-- /agenda -->

## 怎样使用

| 频率 | 你需要看的内容 | 让模型交付什么 |
|---|---|---|
| 每天 | [日报](hypotheses/daily/README.md) | 今天的变化、最强反例和下一步核查。到期必复核，允许零新增。 |
| 每周 | [路线图](ROADMAP.md) | 排出最值得做的三个问题，注明机会成本、对照和停止条件。 |
| 每月 | [核心结论](FINDINGS.md)及[前瞻回执](forecasts/README.md) | 哪些判断胜过基线，哪些失败或尚无法裁决。单列交易成本和实际仓位。 |
| 每季 | [投资逻辑](THESIS.md)和[判断变更](CHANGELOG.md) | 从反方找出最脆弱的三个假设，设计可能推翻它们的实验。 |

**交接给新模型**　“按 [AGENTS](../AGENTS.md) 接手，读当前路线图。只展开本次方向的材料，先找最强反例，最后说明新证据改变了哪个判断。” 独立预测和盲裁另开受限会话。

[研究台账](studies.csv)只含基础登记。运行 `python -m experiments.research_workbench --search ''` 查看合并日报后的全表，运行 `python -m experiments.hypothesis_daily track` 查看实际复核日期。历史计划见[归档索引](archive/README.md)，方法与命令见[研究指南](../docs/README.md)。
