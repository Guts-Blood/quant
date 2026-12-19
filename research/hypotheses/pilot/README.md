# FCST-003 ｜ 日报能否更早发现值得查的问题？

[研究首页](../../README.md) · [日报原件](../daily/README.md) · [样本与版本](protocol.json) · [离线复算](replay.py) · [下载复算材料](https://github.com/Guts-Blood/quant/tree/research/research/hypotheses/pilot)

**有分歧时优先核查，调高业绩预测则要有更直接的证据。** 104 家公司中，两个参照同时反对前三季判断的 14 家，集中了 18 个错误中的 7 个。但照着参照全改，又会改错 7 家。类似地，同业财报虽然早到约三周，机械照搬它的超预期幅度却使预测更差。

以下用已看过的历史做探索。只有第一节原卡属于当时的判断。外补材料于上海时间 2026-12-20 查找，历史可见不代表当时已采集。没有补写历史日报、登记预测或测算交易收益。

## 为什么这样改日报

| 公开样例或产品说明 | 借鉴的做法 | 如何在日报验证 |
|---|---|---|
| [Reuters 晨报](https://podcasts.apple.com/us/podcast/nvidias-moment-of-truth/id1854858291?i=1000768719583)与[次晨 Bloomberg Daybreak](https://omny.fm/shows/bloomberg-daybreak/nvidia-earnings-lead-to-share-slump-spacex-ipo-details) | 先写财报要跨过的门槛，再看结果与大客户自研的反例 | 预期提前封存，证据更新时保留原判断 |
| [FactSet StreetAccount](https://www.factset.com/podcasts)和[Nasdaq 盘前财报预告](https://www.nasdaq.com/articles/pre-market-earnings-report-august-10-2026-b-kspi-axsm-camt-rdnt-crc-insw-mndy-ceco-nesr) | 盘前查日历和预期，盘后看实际与市场广度 | 用公司原文确认日程，分离价格跳空与发报后窗口 |
| [LSEG StarMine](https://www.lseg.com/en/data-analytics/products/starmine-financial-modelling)与[Quartr](https://quartr.com/automations) | 关注预期修订，同一次披露随文件到齐而更新 | 保留旧版，不用后来电话会或重述覆盖首报 |
| [TrendForce 现货日评](https://www.trendforce.com/presscenter/analysis?page=1)与[SemiAnalysis 供给模型](https://semianalysis.com/accelerator-hbm-model/) | 分开询价、成交、产品规格和实际出货 | 检验措辞相对报价是否有增量，逐环核对量价 |
| [Axioma 风险监测](https://www.simcorp.com/resources/market-commentary/equity-risk-monitors)与[QuantConnect 时间模型](https://www.quantconnect.com/docs/v2/writing-algorithms/key-concepts/time-modeling/timeslices) | 分离共同市场影响，尊重数据的可用时刻 | 先与同窗 QQQ 比较，暂不做风格归因或收益预测 |

公开样例只说明可借鉴的观察方法。产品说明不能证明投资机构实际采用率或预测效果。仓库使用公开来源和自有回执，没有接入付费终端。

## 八期原件能验证什么

按 [2026 年 12 月 19 日的仓库版本](https://github.com/Guts-Blood/quant/tree/1073f56986ae90faa482d6be0e1213204f0e9e9c/research/hypotheses/daily) 核对各期首版。表中为上海时间，候选是事后挑选的四家公司的**正式财报**。按[发行方发稿时间](protocol.json)定位首个未截止的期次。8-K 接收只是近似时点，不代表那一刻已公开或已被系统采集。四家名称及代码均未在八期 Markdown 中检出，不能据此推断其他渠道未覆盖。没有把这四家公司当成事先冻结的股票池。

| 日报 | 截止 | 新卡 / 复核 | 能在当期核查的内容 |
|---|---|---:|---|
| [12-10](../daily/2026-12-10.md) | 14:11:56 | 3 / 2 | 博通 05:15 发稿。相对事前营收预期高 1.67% |
| [12-11](../daily/2026-12-11.md) | 09:14:11 | 0 / 3 | 两指数有共同起点，尚无第五个后续收盘 |
| [12-14](../daily/2026-12-14.md) | 09:24:43 | 3 / 3 | 甲骨文已有预期，正式季报仍待公布 |
| [12-15](../daily/2026-12-15.md) | 09:19:26 | 1 / 5 | 甲骨文 05:05 发稿，营收高 3.66% |
| [12-16](../daily/2026-12-16.md) | 09:32:25 | 1 / 6 | 捷普在当晚 20:30 才发稿，不能用在早报 |
| [12-17](../daily/2026-12-17.md) | 09:13:07 | 1 / 4 | 捷普营收高 13.74%。黄金触发条件未满足 |
| [12-18](../daily/2026-12-18.md) | 08:47:28 | 1 / 4 | 美光 05:01 发稿，见下方重建。指数方向可结算 |
| [12-19](../daily/2026-12-19.md) | 08:45:54 | 2 / 4 | 海兴回溯可核中标信息，不能把事后采集算成实时领先 |

共 12 张新卡、31 次复核、217 条逐期证据记录。各期证据的登记公开时间均不晚于截止，快照采集完成时间均晚于截止但早于封存。实际采集时点与公开时点分开。原卡中仅两项结项，六张科技新卡均未到终局。

- **中证 500 相对沪深 300**按 12 月 10 日共同收盘至 17 日第五个后续收盘，领先 **0.223 个百分点**。首个后续收盘落后 0.459 个百分点。固定窗口决定了如何评分。
- **黄金**的 GLD 在 12 月 16 日收于 335.09 美元，虽低于 346.94，十年实际利率只有 2.81%，未触发 2.86% 条件。不能算命中。

### 12 月 18 日 08:47 的一段日报重建

> **美光的 NAND 收入增长靠价格，出货量仍降。** 截至 12 月 3 日的财季，[总营收](https://www.sec.gov/Archives/edgar/data/723125/000072312526000042/a2027q1ex991-pressrelease.htm) 636.13 亿美元，比[公司原指引](https://www.sec.gov/Archives/edgar/data/723125/000072312526000018/a2026q4ex991-pressrelease.htm)上限多 6.13 亿。比 [12 月 15 日版预期](https://www.nasdaq.com/articles/unveiling-micron-mu-q1-outlook-wall-street-estimates-key-metrics) 621.3 亿高 2.39%，换成[次日版](https://www.nasdaq.com/articles/micron-best-high-growth-memory-chip-stock-q1-earnings-approach) 623.9 亿只高 1.96%。若以 2% 提醒，两个版本会给出相反答案。
>
> [08:12 发布的电话会摘要](https://www.nasdaq.com/articles/micron-technology-q1-earnings-call-highlights)显示，NAND 收入环比增 18%，均价涨两成出头，出货位元数下降低个位数百分比。DRAM 收入增 17%，量价均升。**保留 DRAM 需求跟踪，暂不因 NAND 收入增长上调设备需求。** 下季先核 NAND 位元出货能否转正，再看均价和产品组合。若仍只涨价，继续查供给约束。公司下季总营收指引为 665–695 亿美元。

**事后核对。** [10-Q](https://www.sec.gov/Archives/edgar/data/723125/000072312526000044/mu-20261203.htm)可核量价方向。但[接收时间](https://www.sec.gov/Archives/edgar/data/723125/000072312526000044/0000723125-26-000044-index.html)为美东 17 日 19:07，申报日为美东 18 日，按 [SEC 分发说明](https://www.sec.gov/search-filings/edgar-search-assistance/accessing-edgar-data)不足以证明上海 08:47 已可读。上文仅用当时可见的业绩稿和摘要。2% 仅演示版本敏感性。四家公司都超预期，无法检验单凭看多能否区分公司。

## 价格反应与日报之后还剩什么

以发稿后首个美股常规开盘定位反应日，跳空和全天涨跌都从前收算起。再找到发稿后首个未截止的日报，用其封存后的首个美股常规开盘到同日收盘衡量余下变化。日期为 2026 年 12 月美国交易日，差值为个股减同窗 [QQQ](https://api.nasdaq.com/api/quote/QQQ/historical?assetclass=etf&fromdate=2026-12-08&todate=2026-12-18&limit=20) 的百分点。

| 发稿原件 | 反应日 | 跳空 | 全天 | 全天差值 | 日报后首日 | 日内 | QQQ 日内 | 日内差值 |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| [AVGO](https://www.nasdaq.com/press-release/broadcom-inc-announces-fourth-quarter-and-fiscal-year-2026-financial-results-and) | 10 日 | +2.38% | +1.99% | +5.21 | 10 日 | −0.39% | −2.18% | +1.79 |
| [CIEN](https://www.nasdaq.com/press-release/ciena-reports-fiscal-fourth-quarter-2026-and-year-end-financial-results-2026-12-10) | 10 日 | −6.53% | −11.61% | −8.38 | 11 日 | +4.70% | +1.09% | +3.61 |
| [ORCL](https://www.nasdaq.com/press-release/oracle-announces-strong-q2-results-beating-revenue-guidance-nearly-1-billion-2026-12) | 15 日 | +4.49% | +9.86% | +10.69 | 15 日 | +5.13% | −1.69% | +6.83 |
| [JBL](https://www.nasdaq.com/press-release/jabil-posts-first-quarter-results-2026-12-16) | 16 日 | +20.85% | +20.99% | +19.01 | 17 日 | +5.84% | +2.57% | +3.27 |
| [MU](https://www.globenewswire.com/news-release/2026/12/17/3424043/14450/en/micron-technology-inc-reports-record-results-for-the-first-quarter-of-fiscal-2027.html) | 18 日 | −7.20% | −6.22% | −7.79 | 18 日 | +1.06% | +1.96% | −0.89 |

**捷普首日的 +20.99% 已在早报前发生。** 换到日报后的首个开盘，才有可比较的 +5.84% 日内变动。美光虽然营收超预期，日报后日内仍落后基准。另加的 CIEN 同样在上海晚间发稿，首日下跌后次日反弹。它缺同口径事前预期，单列价格观察，不计入前述四家预期比较。

[派生涨跌幅](reaction.csv)只保留两个区间的变动。全天涨跌按跳空和日内涨跌连乘复算，差值在四舍五入前计算。五项事后选例未分离其他消息、股息或风格影响，未假定看报时间、成交价与费用，不能当作实盘收益。

## 三组对照

### AMD 早三周披露，能改进英伟达预测吗？

在 [56 份 8-K 附件](quarters.csv)中，各取前五期计算四次历史偏差，再按公开先后配对 23 期。英伟达目标期为 FY22Q1–FY27Q3，AMD 对应 FY21Q1–FY26Q3。以每份 8-K 接收后的第一个上海 08:30 近似读报时间，未证实各附件当时的公开、分发或采集时间。两家财季结束日不同，采用合并营收，未拆 GPU。AMD 更新距英伟达正式财报 14–29 个日历日，中位 22 日，初报可能更早。

定义每季偏差为实际营收除以原指引中点再减 1。各自取此前已披露四季偏差的均值。先把英伟达原指引中点乘以「1 ＋ 自身均值」，再加上「英伟达原指引中点 × 传导权重 ×（AMD 本季偏差 − AMD 历史均值）」。逐季绝对误差除以实绩，等权平均，越低越好。

| 样本 | 公司原中点 | 原上沿 | 自身校正 | 再传导 25% | 50% | 100% |
|---|---:|---:|---:|---:|---:|---:|
| 23 期 | 6.53% | 5.06% | **4.55%** | 4.74% | 5.09% | 5.90% |
| 前 8 期 | 5.18% | 4.44% | 4.94% | 5.57% | 6.32% | 8.05% |
| 后 15 期 | 7.25% | 5.39% | 4.34% | 4.30% | 4.43% | 4.75% |

全额传导只改善 7/23 期。剔除 AMD 2022 财年四个目标季后仍由 3.78% 升至 4.07%。若不先校正，直接乘 AMD 实绩与原指引之比，看起来反而从 6.53% 改善到 6.10%。自身偏差改用中位数得 4.12%，属于探索。公司指引与市场预期须分列。

- [2022 年 11 月 AMD](https://www.sec.gov/Archives/edgar/data/2488/000000248822000168/q32022991.htm) 后，全额传导把英伟达预测从 57.94 降到 43.38 亿美元，[实绩](https://www.sec.gov/Archives/edgar/data/1045810/000104581022000163/q3fy23pr.htm)为 59.31 亿。AMD 的[初报](https://www.sec.gov/Archives/edgar/data/2488/000000248822000163/q322earnings_prelimxfina.htm)已提示短缺主要在客户端。
- [2023 年 10 月 AMD](https://www.sec.gov/Archives/edgar/data/2488/000000248823000192/q32023991.htm) 后，预测从 173.92 升至 181.94 亿美元，[实绩](https://www.sec.gov/Archives/edgar/data/1045810/000104581023000225/q3fy24pr.htm)为 181.20 亿。遇到共同需求变化仍值得调查。

### DRAM 日评里的弱词是否比报价多提供信息？

[TrendForce 公开摘要](https://www.trendforce.com/presscenter/analysis?page=1) 2026-07-01 至 12-17 共 117 条，去重后 116 日。DDR4 8G (1G×8) 3200 有 108 个完整报价，休市 1 次，摘要不完整 7 次。要求前、当、后相邻工作日均有报价，周一至五计，判断日与次日同季度。仅有发布日期，按台北日末代理。82 个窗口互相重叠，实际下跌 28 次，持平算未跌。

| 预测次日报价 | 正确次数 | 报跌 | 误报 | 漏跌 |
|---|---:|---:|---:|---:|
| 恒不跌 | 54 | 0 | 0 | 28 |
| 当日摘要报价前含弱词 | 39 | 63 | 39 | 4 |
| 当天报价下跌 | 68 | 30 | 8 | 6 |
| 两者都出现 | 66 | 26 | 7 | 9 |

弱词按完整英文词匹配 weak、sluggish、wait-and-see、quiet、poor。加过滤少 1 个误报却多漏 3 次。单看报价的报跌命中从三季度 1/6 到四季度 21/24，受行情阶段影响。若延迟一个工作日再看下一段变化，70 个窗口中单看报价与加过滤均对 60 次。只能评价这一词表和相邻现货报价。

### 现金流哪几家先查？

取 [2025 年 5 月末 FY24 年报可靠的 113 家](../../cash-value/filings.csv)，按上海 2025-11-01 零点前公告的合并报表判断「全年经营现金净流入大于净利润，且净利润为正」。沿用上年达标状态、直接看前三季、按两项金额分别加上去年第四季度增量，三法对照。去年第四季度按 FY24 原年报减 2025 三季报的上年同期列。仅用 FY25 年报当期数及[退池补查](../../rounds/2026-12-13/followup.csv)评分。

[逐股三季报](cash.csv)中 81 份与原日报指纹一致，另补 32 份。再核 113 份上年三季报，9 家现金或利润与次年比较列不一致，保留作敏感性检查。其余 104 家三法分别答对 76、86、84 家。全 113 家分别为 83、94、91 家。

| 以直接看前三季为基准 | 入选 / 104 | 其中基准错 | 等量随机抽查预计找到 |
|---|---:|---:|---:|
| 与上年判断冲突 | 28 | 9 | 4.85 |
| 与季节法冲突 | 18 | 8 | 3.12 |
| 同时与两者冲突 | 14 | 7 | 2.42 |

三行有重叠。随机期望按抽查数乘 18/104，假设每家核查成本相同。[金风科技](https://pdf.dfcfw.com/pdf/H2_AN202603271820806828_1.pdf)由前三季不达标转全年达标，[航发控制](https://pdf.dfcfw.com/pdf/H2_AN202603261820774695_1.pdf)却保持达标。双重分歧适合安排查证顺序，未证明查证后能纠正多少错误。只观察一个年度，不替代 FCST-001 的独立预测。

## 复算和取数

在仓库根目录用 Python 3.11 以上标准库执行下列命令，仅输出到终端。

```sh
python research/hypotheses/pilot/replay.py
```

[版本清单](protocol.json)固定原日报首次提交、文件指纹与窗口。脚本离线校验本地输入，不能离线证明外部网页的历史可见性。外部链接和抓取指纹供复核，动态页面可能改版。

- [events.csv](events.csv) 含事前 Zacks 公开稿和对应公司季报，单位十亿美元。Nasdaq 结构化时钟按与页面美东标注对照推算 UTC，取较晚修改时刻做边界。两版美光算同一事件。
- [quarters.csv](quarters.csv) 金额为百万美元，width 指区间半宽。SEC 接收时间取 [AMD](https://data.sec.gov/submissions/CIK0000002488.json)、[英伟达](https://data.sec.gov/submissions/CIK0001045810.json)和[早期档案](https://data.sec.gov/submissions/CIK0001045810-submissions-001.json)。
- [dram.csv](dram.csv) 仅含公开列表的日期、页码与页面指纹、可用状态及派生标记。down 为与前一工作日比较的跌价标记，缺任一端留空。weak 为是否命中词表。列表页码会移动，按日期定位。
- [cash.csv](cash.csv) 以人民币元记录 2025 三季报当期及比较列（prior），另列 2024 原三季报（old）。含巨潮 PDF、页码、指纹及本次复查时间，公告日取链接日期的上海日末。年报来自仓库原表。
