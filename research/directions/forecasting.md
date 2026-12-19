# FCST ｜ AI 预测与校准

[路线图](../ROADMAP.md) · [核心结论 F007](../FINDINGS.md) · [先导报告](../six-studies/06/README.md)

## 读附注能否改善同一道题的概率预测？

FCST-001 拟判断首发年报中经营现金流净额是否大于合并净利润且利润为正。A 给历史数字与最新三季报数字，B 另给同截止时点附注。同模型、同提示，分开会话。

**对照与改判**　与按上年状态分组的概率对照。首报配对 Brier 越低越好。拒答、晚到、泄漏、未触发及缺失分别计数。裁决前隐藏预测，更新版另报。

**研究入口**　[12 月 13 日核验](../rounds/2026-12-13/README.md) · [预测登记与评分](../forecasts/README.md) · [候选草案](../six-studies/06/candidates.csv) · [历史基线](../six-studies/06/receipt.json)

## 哪一次查证值得付出时间？

[FCST-002 研究报告](../agent-feedback/README.md)比较查证顺序，区分信息获取、概率判断和执行结果。[已看历史的复算](../agent-feedback/experiments.md)只为设计下一次实验。前瞻检验应保留全量分母并记录耗时、超时和拒答，不改变 FCST-001 的首报评分。

[FCST-003 日报回放](../hypotheses/pilot/README.md)用实际封存时刻分开公告、市场反应和收到日报后仍可观察的变化。分歧可以帮助查错，机械跟随另一套规则反而多错两家。[隔离对照](../hypotheses/daily/trial.md)按同一原件和实际耗时检验信息增量，保持原预测任务独立。

运行 `python -m experiments.research_workbench --direction FCST` 看关联旧编号和历史阶段。优先级以路线图为准。独立预测或盲裁只接收限定材料。
