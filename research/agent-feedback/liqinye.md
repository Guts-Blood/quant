# Liqin Ye 团队的预测环境经得起哪些检验？

[主报告](README.md) · [论文选读](papers.md) · [外部样本复算回执](external.json) · [复算命令](experiments.md)

[个人主页](https://liqinye.github.io/)对应的仓库是静态站点。本次按[主页源文件中的作品与链接](https://github.com/liqinye/liqinye.github.io/blob/c9e52a6f9e9469aa21d8b44f92015ccc7f0bbb67/_data/publications.yml)找到四个与金融环境直接相关的项目，逐项检查公开实现和数据。作者在[12 月 17 日的消息](https://github.com/liqinye/liqinye.github.io/blob/c9e52a6f9e9469aa21d8b44f92015ccc7f0bbb67/_data/news.yml#L4-L7)中称 Forecast-Dojo、AlphaBet 获 ICLR 2027 接收，单独按作者披露列出，未独立核验录用，均不计入 ICLR 2026。EPSBench 按预印本审读。本文未重训模型、复刻全部新闻索引或复现受授权限制的基准。

| 项目 | 最可信的贡献 | 我们会采用什么 | 尚不足以支持什么 |
|---|---|---|---|
| [Forecast-Dojo](https://github.com/Forecast-Dojo/Forecast-Dojo/blob/877f377593978eedec7476c83221fac79c78f8c4/README.md) | 将同一事件拆成多次有日期的研究任务，能重放检索 | 固定材料、动作日志、跨日期重放 | 公开实现没有通过严格的事前信息检验 |
| [AlphaBet](https://github.com/AlphaBet-Agent/AlphaBet/blob/ccb45df3ed11117538f8e23f8bc7694f7754b1d2/README.md) | 交叉交换证据与读者，检验概率奖励受训练归一化的影响 | 两项都可立即借用 | 多时点得分提升尚未证明跨期决策、实时领先或盈利 |
| [EPSBench](https://github.com/JadeXu16/epsbench/blob/bbf988108b59e240b7f045867ffdca54515e5b25/README.md) | 将经营假设编译为可重算的利润表 | 采用有类型的计算图和逐字段来源 | 预测区间可靠、加入财报必有增量、所有模型共用同一标签仍缺证据 |
| [LiveMacroEval](https://github.com/LiveMacroEval/LiveMacroEval/blob/ef52f2ce115ad3c8020ae591b04e60ec5a08ed2c/README.md) | 用高频日志、首发口径和发布时钟研究即时预测 | 保留首发值和每次预测的时点 | 公开代码下至少一组历史筛选依赖未来数据 |

## 1　Forecast-Dojo 的时间边界在哪里失效

**做对的部分。** [评测说明](https://github.com/Forecast-Dojo/Forecast-Dojo/blob/877f377593978eedec7476c83221fac79c78f8c4/README.md#L27-L85)给出 1,568 个已结算事件、6,122 个时点和约 1,880 万篇新闻。按时间留出 230 个事件、797 个预测时点，每时点四次采样。工具组在 12 个模型上均降低 Brier，最佳模型 0.546，市场 0.498。这些是作者的多类别平方误差和，越低越好，不能直接和本仓库单一二元概率的分数比较。[检索器先过滤日期](https://github.com/Forecast-Dojo/Forecast-Dojo/blob/877f377593978eedec7476c83221fac79c78f8c4/src/environment/tool.py#L607-L684)，[取正文再验日期](https://github.com/Forecast-Dojo/Forecast-Dojo/blob/877f377593978eedec7476c83221fac79c78f8c4/src/environment/tool.py#L837-L864)，[评测按事件聚类](https://github.com/Forecast-Dojo/Forecast-Dojo/blob/877f377593978eedec7476c83221fac79c78f8c4/src/evaluation/metrics.py#L178-L201)。这些设计都值得保留。

**关键的时间边界问题在题面。** [采集](https://github.com/Forecast-Dojo/Forecast-Dojo/blob/877f377593978eedec7476c83221fac79c78f8c4/src/data/collect_events.py#L348-L352)分别保存预设期限 `endDate` 和实际关盘时间 `closedTime`。[构造题目](https://github.com/Forecast-Dojo/Forecast-Dojo/blob/877f377593978eedec7476c83221fac79c78f8c4/src/data/build_dataset.py#L87-L100)明确取后者，[渲染](https://github.com/Forecast-Dojo/Forecast-Dojo/blob/877f377593978eedec7476c83221fac79c78f8c4/src/environment/env.py#L348-L376)将它转成每步可见的 `Resolves`，[评测入口](https://github.com/Forecast-Dojo/Forecast-Dojo/blob/877f377593978eedec7476c83221fac79c78f8c4/src/evaluation/run.py#L228-L234)调用该函数。AlphaBet 的[数据构建](https://github.com/AlphaBet-Agent/AlphaBet/blob/ccb45df3ed11117538f8e23f8bc7694f7754b1d2/src/data/build_dataset.py#L99-L113)、[题面](https://github.com/AlphaBet-Agent/AlphaBet/blob/ccb45df3ed11117538f8e23f8bc7694f7754b1d2/src/environment/env.py#L375-L407)与[评测入口](https://github.com/AlphaBet-Agent/AlphaBet/blob/ccb45df3ed11117538f8e23f8bc7694f7754b1d2/src/evaluation/run.py#L504-L509)延续了这条路径。若事件一发生就提前关盘，未来日期本身就可能透露结果。再严格的新闻过滤也管不到这个字段。

**只给日期的事后探针。** 仅读项目站点的[题库](https://github.com/Forecast-Dojo/forecast-dojo.github.io/blob/a3eb08e9e08434b58b7302b2726df1e9d6691cc6/public/data/manifest.json)，保留标题末尾为英文 `by Month Day[, Year]?` 的二元事件。未写年份就用从首次提问日起下一个同月同日。若实际关盘日早于标题期限则猜 YES，其余猜 NO。主单位为事件。

| 样本 | 提早关盘，YES / NO | 其他，YES / NO | 日期规则猜对 | 全猜 NO 猜对 |
|---|---|---|---|---|
| 训练切片 | 53 / 0 | 10 / 112 | 165 / 175 | 112 / 175 |
| 评估切片 | 5 / 1 | 0 / 8 | **13 / 14** | **9 / 14** |

例如[题 240053](https://github.com/Forecast-Dojo/forecast-dojo.github.io/blob/a3eb08e9e08434b58b7302b2726df1e9d6691cc6/public/data/questions/chunk-003.json)在 3 月 2 日问 MicroStrategy 会否在 3 月 31 日之前宣布持有至少 74 万枚 BTC，关盘日是 3 月 16 日，结果为 YES。唯一错例为 VIX 题 250156，提前关盘却是 NO。评估切片只是 40 道二元题中的 14 道，跨多个领域，60 个时点共享 14 个答案。规则是读过数据后选的。结果说明这条信息通道可以被利用，**无法据此估计模型利用程度，更不能把 13/14 当可部署预测成绩**。

[金融主类的汇总表](https://github.com/Forecast-Dojo/forecast-dojo.github.io/blob/a3eb08e9e08434b58b7302b2726df1e9d6691cc6/public/data/analysis-summary.json)实际覆盖 19 个事件、75 个时点，其中 9 个标题涉及季度业绩。36 个模型与运行模式组合中只有 2 个在该切片的 Info-α 点估计为正，约 0.0226 和 0.0018。该量比较对最终结果给出的对数概率，和可成交收益不同。样本小且存在多重比较，不能从最好的配置推断稳定领先。

**如何改判。** 同一模型、事件、工具预算和随机种子下，先只把实际关盘日替换为事前可核合同期限或隐藏，再将[依赖整条路径挑选的日期](https://github.com/Forecast-Dojo/Forecast-Dojo/blob/877f377593978eedec7476c83221fac79c78f8c4/src/data/forecast_dates.py#L185-L219)改为事前固定日历。分别报告提前关盘与未提前组，按事件等权并聚类。第一次差值测字段影响，第二次检验样本日历。两项都通过后仍需检查模型预训练记忆和[新闻版本](https://github.com/Forecast-Dojo/Forecast-Dojo/blob/877f377593978eedec7476c83221fac79c78f8c4/src/corpus/dates.py#L172-L214)。

## 2　AlphaBet 最值得复用的是哪两个实验

[作者结果表](https://github.com/AlphaBet-Agent/AlphaBet/blob/ccb45df3ed11117538f8e23f8bc7694f7754b1d2/README.md#L44-L95)中，GLM-4.5-Air 从 0.731 降到单日期 0.668、多日期带笔记 0.630、无笔记 0.626。FutureX 上无笔记从 0.612 降至 0.528，提供了跨基准旁证。无笔记的点估计略好，当前数字不能证明记忆有益。Dojo 最强版本列名为 **−Info-α**，值为 +0.399。按[代码](https://github.com/AlphaBet-Agent/AlphaBet/blob/ccb45df3ed11117538f8e23f8bc7694f7754b1d2/src/environment/reward.py#L182-L190)换回原符号为 −0.399，有市场基准的样本上平均对数分仍落后市场。

**实验一，交换证据。** [作者表](https://github.com/AlphaBet-Agent/AlphaBet/blob/ccb45df3ed11117538f8e23f8bc7694f7754b1d2/README.md#L97-L109)冻结检索结果，让读者在没有工具时答题。这比只看端到端提升更有解释力。

| 读者 | 基座找的证据 | AlphaBet 找的证据 | 换证据后 Brier 降幅 |
|---|---|---|---|
| 基座 | 0.702 | 0.686 | 0.016 |
| AlphaBet | 0.642 | 0.628 | 0.014 |
| 同证据换读者的降幅 | 0.060 | 0.058 | |

两行平均，换证据改善 0.015。两列平均，换读者改善 0.059。这个受控比较里，读者差异更大。冻结材料也改变了交互条件，不能把两数当作完整流程 0.105 的归因。读者可能使用记忆，材料长度和提示也可能有贡献。下一轮要等长度、等预算、打乱证据并加只给题面的对照。

**实验二，概率激励。** 作者[博客](https://github.com/liqinye/liqinye.github.io/blob/c9e52a6f9e9469aa21d8b44f92015ccc7f0bbb67/blog/to-std-or-not-to-std.html#L325-L345)指出，多个回答共享一个随机结局时，按组内标准差缩放会改变不同结局的权重。[训练实现](https://github.com/AlphaBet-Agent/AlphaBet/blob/ccb45df3ed11117538f8e23f8bc7694f7754b1d2/src/training/grpo_group_normalizer.py#L49-L58)可关闭这一步。[对应消融](https://github.com/AlphaBet-Agent/AlphaBet/blob/ccb45df3ed11117538f8e23f8bc7694f7754b1d2/README.md#L113-L129)中，Brier 奖励下标准化组 0.715，只减均值组 0.668。它和最佳模型 0.626 属于不同比较。

我们另做[有限组精确枚举](../../experiments/agent_feedback/controls.py)。真实概率 0.6，每次等可能报告 0.6 或 0.9。两者期望向量 Brier 分别为 0.48、0.66。每组 16 个回答共用一个结局，枚举二项计数后，对「选择 0.9 的概率」的 logit，未裁剪策略上升梯度只减均值为 **−0.04219**，再除样本标准差为 **+0.09363**。方向反转。这个局部反例能推翻“归一化无影响”，无法预言整套训练一定失稳。

**还缺跨期决策证据。** [逐步记录得分](https://github.com/AlphaBet-Agent/AlphaBet/blob/ccb45df3ed11117538f8e23f8bc7694f7754b1d2/src/training/generate_with_forecast.py#L401-L441)可训练多日期预测。若今天多花 1 元留证、只在明天减少 3 元损失，单看当天评分就无法奖励这一步。应紧接着比较全轨迹损失、固定计划和打乱回执。另须对齐失败口径，[AlphaBet 汇总](https://github.com/AlphaBet-Agent/AlphaBet/blob/ccb45df3ed11117538f8e23f8bc7694f7754b1d2/src/evaluation/metrics.py#L29-L53)排除不可解析项，[Dojo](https://github.com/Forecast-Dojo/Forecast-Dojo/blob/877f377593978eedec7476c83221fac79c78f8c4/src/evaluation/metrics.py#L52-L73)对不可用答复有均匀回退。两种榜单值不应直接相减。作者也[说明](https://github.com/AlphaBet-Agent/AlphaBet/blob/ccb45df3ed11117538f8e23f8bc7694f7754b1d2/README.md#L137-L149)公开训练集与论文子集不同，完整语料和索引需要另建。

## 3　EPSBench 复原了公式，能否复原结论

[计算器](https://github.com/JadeXu16/epsbench/blob/bbf988108b59e240b7f045867ffdca54515e5b25/stage_2_shared/calculator.py#L67-L110)将经营变量放进有向无环图，检查依赖再算利润表。[已有历史复原表](https://github.com/JadeXu16/epsbench/blob/bbf988108b59e240b7f045867ffdca54515e5b25/stage_1_schema_building/schema_verification_149.csv)中 149 个公司季来自 86 家公司，146 个绝对误差不超过一美分。这支持算式复原能力。未公开的分析师共识数据限制了对照复现。

按公开[预测表](https://github.com/JadeXu16/epsbench/blob/bbf988108b59e240b7f045867ffdca54515e5b25/data/scores.csv)、[真值](https://github.com/JadeXu16/epsbench/blob/bbf988108b59e240b7f045867ffdca54515e5b25/data/ground_truth.csv#L101)、[价格](https://github.com/JadeXu16/epsbench/blob/bbf988108b59e240b7f045867ffdca54515e5b25/data/prices.csv)和[题单](https://github.com/JadeXu16/epsbench/blob/bbf988108b59e240b7f045867ffdca54515e5b25/data/instances.csv)交叉复算，PDE 为预测 EPS 绝对误差除以收盘价。

- **真值一致性。** 6,258 行中 6,249 行有点预测，按统一真值重算后 3 行差异超过 10⁻⁸，均为 GPT-5.4 同一配置的 NFLX 2026Q1。[该记录](https://github.com/JadeXu16/epsbench/blob/bbf988108b59e240b7f045867ffdca54515e5b25/stage_4_experiments/gpt-5.4__opencode__default__full/s1/records/NFLX/2026Q1/t-1.record.json#L11)为 1.23，统一表为 12.3。[汇总脚本](https://github.com/JadeXu16/epsbench/blob/bbf988108b59e240b7f045867ffdca54515e5b25/stage_3_eval/main_tables.py#L28-L41)允许各自取记录中的真值。应先对账拆股与每股口径，不能仅凭十倍差断定谁对。
- **价格时钟。** CRWD 2026Q4、LULU 2025Q4 两个价格日晚于题目截止日。后者甚至晚于业绩公布。此价格用于误差分母，尚未证明进入模型输入。
- **区间与信息增量。** GPT-5.5 默认 OpenCode 全材料组按题取三次中位数，再跨题取中位数，PDE 为 0.1305%。标称 80% 区间仅覆盖 274/447 次（61.3%，同题重复）。只给新闻相对全材料的逐题差中位数为 −0.00015 个百分点，74/149 题变差，与[作者消融表](https://github.com/JadeXu16/epsbench/blob/bbf988108b59e240b7f045867ffdca54515e5b25/stage_3_eval/output_ablation.md#L1-L18)一致。不能由两个总体中位数相差就断言加入财报有稳定增量。

**问题对结论影响有多大？** 我们把上述三个公司季一起剔除做事后敏感性分析，保留全样本为主结果。比较同一 GPT-5.5 配置的全材料组，每题只计一次。

| 对照 | 全材料组误差更小的题数 | 去掉三题后 | 去掉三题后，对照减全材料的配对差中位数 |
|---|---:|---:|---:|
| 复制上季度 EPS | 110/149 | 107/146 | +0.08143 个百分点 |
| 复制上年同期 EPS | 117/149 | 114/146 | +0.08403 个百分点 |
| 只给新闻 | 74/149 | 73/146 | +0.00005 个百分点 |

相对两个朴素基线的优势经得起这次剔除。相对新闻组正好各赢一半。这个区分直接影响研究预算，下一步要找出财报在哪类企业上能提供新闻没有的信息。若先用这批数据选企业类型，就必须另找新财季验证。

建议采用计算图。裁决时只允许一个独立的公司、财季、首发版本和拆股基准键。所有读者通过同一键取真值，任何冲突先中断比较。

## 4　LiveMacroEval 的事前筛选能否重放

项目采集宏观即时预测，保留[首发结果与时间](https://github.com/LiveMacroEval/LiveMacroEval/blob/ef52f2ce115ad3c8020ae591b04e60ec5a08ed2c/Results/ground_truth/data/field_releases_live.csv#L20)。但[公开评分脚本](https://github.com/LiveMacroEval/LiveMacroEval/blob/ef52f2ce115ad3c8020ae591b04e60ec5a08ed2c/Results/market_surprise_capture_score/step_15_4_live_scoring/build_live_scoring_bloomberg.py#L1742-L1770)先对模型的变量和目标月做[全期十倍中位数筛选](https://github.com/LiveMacroEval/LiveMacroEval/blob/ef52f2ce115ad3c8020ae591b04e60ec5a08ed2c/Results/market_surprise_capture_score/step_15_4_live_scoring/build_live_scoring_bloomberg.py#L327-L350)，再按时点取值。

用[公开 GPT-5 搜索日志](https://github.com/LiveMacroEval/LiveMacroEval/blob/ef52f2ce115ad3c8020ae591b04e60ec5a08ed2c/Results/data_from_serverA_serverB/final_analysis_data/model_gpt-5-search-api/2025-11_demand_sectoral_activity.csv)复查美国 2025 年 11 月成屋销售。该指标于 2025 年 12 月 19 日美东 10 时发布。公布前有 310 条，公布时及之后另有 972 条，其中 779 条恰为首发数换算后的 4,130 千套。

| 中位数参照集 | 非零绝对值中位数 | 仍保留的公布前记录 |
|---|---|---|
| 仅公布前 | 450,000 | 153 / 310 |
| 全期 | 4,130 | 110 / 310 |

两套筛选对 **263/310** 条旧记录给出不同去留。按[逐日中位数口径](https://github.com/LiveMacroEval/LiveMacroEval/blob/ef52f2ce115ad3c8020ae591b04e60ec5a08ed2c/Results/market_surprise_capture_score/step_15_4_live_scoring/build_live_scoring_bloomberg.py#L850-L884)进一步检查，12 月 18 日当晚可见的记录做过滤，当天没有幸存值。用全期过滤则留下 9 条，中位数 4,100。原始输出混有 4.1、4,100 与 4,100,000 等量级，单位混乱使两种筛选都不够可靠。该例证明评分输入依赖未来数据，无法据此指控模型提前看到答案，也未复算整张市场榜单。

## 5　对我们的最低验收要求

把一批记录截到时点 t，另复制一份，只改 t 之后的答案、真实关盘日、价格、新闻版本和披露记录。两次运行在 t 及以前的入组名单、提问日历、题面、检索结果、清洗去留和已锁定预测应逐项一致。若不一致，定位第一个不同的中间结果后停止评分。对于宏观数据，先强制单位与数量级，保留原始值和失败原因。对跨模型比较，先对齐唯一真值和全量提交键，再运行证据交换。
