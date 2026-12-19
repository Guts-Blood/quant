# 从金融顶会论文到 Agent 的反馈实验

[主报告](README.md) · [研究首页](../README.md)

## ICLR 2026 的金融研究分布

从 [PaperLens 的 OpenReview 快照](https://github.com/Flecart/iclr-2026/blob/main/iclr2026_papers.json)中检索 5,353 条主会口头或海报记录，覆盖标题、摘要、关键词与简述。下列是按研究问题划分的选读，未计入工作坊。**筛选时先拿掉模型名称，看还剩下什么能被数据推翻的金融判断。** 对研究型 Agent，优先考虑能区分信息增量、决策质量和交易结果的工作。

- **信息与预测**　[FinSearchComp](https://openreview.net/forum?id=8AJbbbe2ni)检验能否找到并理解资料。EDINET-Bench 和 Prophet Arena 更进一步，能分别用后续报表和事件结局裁决预测。
- **交易与配置**　[AlphaBench](https://openreview.net/forum?id=d97Q8r7ZKZ)、[AlphaSAGE](https://openreview.net/forum?id=zRKF4ln2VE)、[AlphaAgentEvo](https://openreview.net/forum?id=lNmZrawUMu)研究因子评测与搜索。[Trade in Minutes!](https://openreview.net/forum?id=ROEwZAxqyS)和 [STABLE](https://openreview.net/forum?id=VltZQpfarw)分别研究交易决策和组合权重。两者适合做策略对照，收益排名本身难以区分信息、风险暴露和执行的贡献。可锁定同一条预测，交给等权、固定风险和两篇论文的决策规则分别执行，再交换信号来源检验贡献。
- **环境与互动**　[CTBench](https://openreview.net/forum?id=RzT2sombPD)研究合成行情的用途，[InvestESG 研究](https://openreview.net/forum?id=Etu7q4KcZ7)考察投资者如何影响企业行为。Infinite Horizon Markov Economies 则给出了检验参与者有无动机偏离当前策略的理论依据。

图谱按摘要归类。下文 ICML 论文均核对了 [PMLR 第 306 卷](https://github.com/mlresearch/v306)定稿，其余逐篇注明版本。每条后半段是拟议的检验，尚待验证。

## 先问增量信息与反馈时点能否改善预测

### 01　[EDINET-Bench](https://openreview.net/forum?id=Dxns0cj15A) · ICLR 2026

仅核摘要、[结果表原图](https://github.com/Mondrian-He/awesome-iclr-2026-artist/blob/main/iclr_results/3917_EDINET-Bench_Evaluating_LLMs_on_Complex_Financial_Tasks_using_Japanese_Financial_Statements/tables/d53f8c4df1aae025f9e66d2fa06d68b2f1355675f0c450e5922d56506245672a.jpg)和[标签代码第 73–124 行](https://github.com/SakanaAI/edinet2dataset/blob/main/scripts/earnings_forecast/prepare_dataset.py#L73-L124)。用日本年报预测下一年归母利润是否增长，在摘要和三张报表上加入文本后，GPT-5 的 AUC 从 0.62 到 0.65，Claude 3.5 Sonnet 从 0.55 到 0.52。AUC 衡量排序。改做现金兑现预测时，固定公司、模型和截止时点，只增减附注。若同题配对的 Brier 误差（概率与实际结果之差的平方均值）不降，就不能说概率更准。

### 02　[Prophet Arena](https://openreview.net/forum?id=VpiHkMSPqI) · ICLR 2026

仅核摘要与作者海报。[图 1](https://github.com/listar2000/prophet-arena-iclr-poster/blob/725ddf1de1fbeace66b496dd861348206de162d4/project/images/data_source_comparison.pdf)中只给市场数据，Brier 为 0.1731，加外部来源后为 0.1688。差值 0.0043 是点估计。[图 2](https://github.com/listar2000/prophet-arena-iclr-poster/blob/725ddf1de1fbeace66b496dd861348206de162d4/project/images/time_bins_brier_score.pdf)中临近结算时市场反超多种模型。固定同一批事件，比较各时点误差并按事件聚类。若优势反转消失，就应怀疑题目构成，暂缓判断谁更早读懂新闻。

### 03　[The Label Horizon Paradox](https://proceedings.mlr.press/v306/song26l.html) · ICML 2026

第 4 页图 2、定理 3.2。固定考核终点，训练标签延长会同时积累信号和噪声。预测次日收盘收益时，较短标签表现更好。午间起算 30 分钟时，训练期限与目标期限接近反而占优。推导依赖线性估计和因子方向稳定等条件。固定年度回款目标与样本量，对比用验收和用最终回款训练的模型。若只改善验收预测，就停止用它替代回款反馈。

### 04　[Error Propagation in Dynamic Programming](https://proceedings.mlr.press/v306/della-vecchia26a.html) · ICML 2026

第 7 页定理 1、推论 1 式（30）区分回归、抽样和跨期误差。美式期权例子中，正利率会折减后期误差对初始估值误差上界的贡献。查证过程没有相同的折现保证。可以保留作者分阶段归因的办法，逐个替换资料提取、裁决与汇总环节的错误。若修正提取后最终误判数不降，优先改进提取的理由就弱了。

## 再问预测优势能否改变决策

### 05　[When do prophets profit in prediction markets?](https://openreview.net/forum?id=jx8WQWUych) · NeurIPS 2026

核对 [arXiv 第三版](https://arxiv.org/pdf/2607.06166v3)的[全文镜像](https://github.com/tobias-weiss-ai-xr/marketing-research/blob/25f5d36cdc7a77c8f3061ff6f79c646640747e8a/knowledgebase/full_texts/ai-marketing/when-do-prophets-profit-in-prediction-markets.md#L304-L318)第 6 页定理 1 及附录 C.2。对由严格适当评分规则推导出的头寸，期望利润等于评分优势加预测与市价的分歧项，再扣流动性损失。盈利不能反推预测更准。持有至结算要预测终局，持续调仓则需检查下一步报价。冻结预测，改变下单规模，记录未成交与滑点。若优势在实际规模下消失，只保留预测结论。普通股票缺少二元合约的结算结构，不能照搬公式。

### 06　[Probability Pricing](https://edavila.github.io/research/davila_parlatore_walther_probability_pricing.pdf) · [AFA 2026](https://github.com/sglebkin/site/blob/d47255b5207f10c80f335f2e44bef54b27d22f16/CV.tex#L426-L432)

作者 2025 年 10 月稿第 9–10 页命题 1。概率分布的微小变化可转成等价现金流，再按状态价格估值。让 Agent 分开记录「验收概率上调」与「验收后可收金额上调」。固定市价，改变条件回款额与贴现假设。若反推的验收门槛跨过独立预测，低估判断就依赖情景。命题讨论边际支付意愿，无法直接识别市场信念。

### 07　[On the Recovery of Demand Elasticities in Dynamic Settings](https://papers.ssrn.com/sol3/papers.cfm?abstract_id=6497439) · WFA 2026

仅核[会议讨论人幻灯片第 5–7 页](https://github.com/eloualiche/www/blob/main/docs/discussions/discussion_2026_wfa_dkls.pdf)与[作者 2026 年 10 月讲稿第 23–24、31–33 页](https://dejanirsilva.github.io/recovery/uf/#/32)。预期转售价格也随冲击变化。作者讲稿中，冲击当期的流量与价格响应之比为 0.36，动态模型中个股需求对下周预期回报的敏感度为 4.84。两者不能直接相除。检验公告影响时分列当日跳价、后续反转和盈利修正。若无法排除同期现金流冲击，或价格响应矩阵秩不足，就只报相关性。

## 最后检查市场互动与风险约束

### 08　[Infinite Horizon Markov Economies](https://openreview.net/forum?id=S0jIiiMtf4) · ICLR 2026

[作者存档的会议全文](https://github.com/Sadie-Zhao/Infinite-Horizon-Markov-Economies-More-Experiments/blob/main/paper_extracted.txt)第 9 页定理 3.1、3.2，第 10 页图 1。在假设 6 下，递归 Radner 均衡可表述为马尔可夫伪博弈的均衡。在额外的参数化假设下，有限步求解只保证进入近似满足必要条件的点的邻域。冻结其他人策略，允许单方在预算内偏离。若仍有稳定增益，价格曲线再像历史也不能认定达到均衡。

### 09　[MarketSim](https://proceedings.mlr.press/v306/piao26b.html) · ICML 2026

表 S4 中噪声交易者有 12,000 个，语言模型经理只有 10 个。第 9 页、图 S29e 显示加入 200 个动量交易者后仿真波动增大。固定新闻、总资金和参与者数量，只替换策略类型。若效应消失，原结果不能单独归因于追涨行为。即便保留，也只说明模拟器内的机制。

### 10　[Adversarially Robust Control of Conditional Value-at-Risk](https://proceedings.mlr.press/v306/chen26ds.html) · ICML 2026

第 4 页定理 2.2 在有界损失等条件下，给出全历史经验条件风险价值（CVaR）的上界。样本有 T 期时，容许超出目标的幅度按 1/√T 缩小。第 8 页图 3 的 180 日滚动值只作诊断。让 Agent 逐日按实际成交仓位记账，分报全程和压力窗口。若全程达标但压力期反复越限，就撤回短期保护主张，这与原定理相容。
