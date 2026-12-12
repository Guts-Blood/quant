# 成对概率预测的登记、盲裁和评分

[研究首页](../README.md) · [管理者阅读的方向页](../directions/forecasting.md) · [合成用例](../../tests/test_forecasting.py)

此处只存事前协议、实际提交和核验结果。先导研究的[114 家候选名单](../six-studies/06/candidates.csv)仍为草案。原日报的文字判断按原约定核验，不转换成事前概率。

## 角色与时钟

1. 管理者在信息截止前确定事件、财政年度、样本、基线、触发条件、来源版本、缺失规则、模型和共同提示。使用带时区的 ISO 时间，满足 `registered_at ≤ cutoff < lock < resolve_by`。只有日期的原件按来源地当日结束处理。首发与重述各存一版。
2. 预测者在全新隔离的上下文中只收到题目、共同提示、数字包和本组允许的材料。A 只看数字，B 另看附注。禁止查看协议中的基线、仓库结论、其他预测、后续结果和外部检索。每组输入包均需人工检查内容与原件。工具只校验申报的时间、版本和指纹，无法强制模型隔离或证明原件真实性。
3. 管理者在 `[cutoff, lock)` 提交，拒答留原因。程序记录实际 UTC 时间，按批次互斥写入。首报固定，修订递增版本并单独评分。超时提交会被拒绝，另存失败回执。不得改时钟补录。
4. 裁决者只收题目、条件、期限与原件。锁定后先登记 0 或 1，再由管理者读取预测。每个对象只写一次终局结果。无披露在到期前保持 pending。未触发、泄漏、逾期与资料缺失分列。

## 管理命令

在仓库根目录运行。只想演练时运行最后一条测试，在临时目录中复现完整过程。下面五条业务命令仅在实际批次准备就绪后执行，路径是草稿位置示例。

```sh
python -m experiments.forecasting register outputs/protocol.json
python -m experiments.forecasting predict outputs/arm-a.json
python -m experiments.forecasting predict outputs/arm-b.json
python -m experiments.forecasting resolve outputs/answers.json
python -m experiments.forecasting score BATCH-ID
python -m unittest discover -s tests -p test_forecasting.py -v
```

默认根目录为 `research/forecasts/`。可在子命令前用 `--root outputs/rehearsal` 将演练完全隔离。原件保存在 `datasets/`，用来源、页码、版本和 SHA-256 对应到输入包。不要将原始财报提交到 Git。每个阶段检查回执并提交。封存后依靠 Git 历史追溯，数据修正另登记新版批次。

| 操作 | 输入 JSON 必填字段 | 保存或读取 |
|---|---|---|
| register | `batch, study, question, trigger, cutoff, lock, resolve_by, model, prompt_sha256, baseline_rule, missing_rule, baseline`。baseline 是公司代码到事前概率的映射，保留前导零。 | `protocols/<batch>.json`，程序补登记时间。 |
| predict | `batch, arm, model, prompt_sha256, rows`。每行 `subject, version, probability, numbers`，B 另有 `notes`。版本从 1 连续递增，拒答用 null 和 reason。 | `batches/<batch>/`，每份回执绑定协议摘要，按内容哈希命名。 |
| resolve | `batch, rows`。每行 `subject, status`。observed 要求整数 outcome 和 source_record。leaked、not_triggered 要求 reason 与 source_record，missing 要求 reason。 | `resolutions/<batch>/`。到期后才可记 missing，逾期 observed 列为 late。 |
| score | 批次编号 | 只读重放，输出 JSON。正式复核后可将有日期的结果留在 `scorecards/`。 |

`numbers`、`notes` 和 `source_record` 均为含 `source, sha256, public_at, available_at, captured_at` 的对象。source 记录可定位的原件清单与版本。输入包登记各来源对应时钟的最大值。两组数字包完全一致。实际结果在锁定前已披露的记 leaked。未交、拒答和缺失单独统计，不按预测错误计分。

主比较固定 `first`，`latest` 仅作更新诊断。Brier 为同一组已观察且双方都有概率的公司上平均平方误差，越低越好。`A_minus_B` 和 `baseline_minus_B` 均大于零才继续验证。无配对时分数为 null。每年单独登记批次，跨批次报告覆盖和选择偏差，不能把公司数当作独立年度数。
