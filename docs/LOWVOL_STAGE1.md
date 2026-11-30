# V-LOWVOL 第一阶段｜哪种风险指标最适合配 E/P

[研究台账](../research/studies.csv) · [线 1：低波＋价值](../research/value.md) · [冻结协议](../configs/market-data/lowvol-two-year.json) · [回放程序](../experiments/two_year_lowvol.py)

**状态（2026-11-30）：已在公开数据近似面板上运行，规则选中的组合在留出期反转，不替换 20 日口径。** 研究版面板（`datasets/two_year`）上的复跑尚未进行。

## 公开数据近似结果（2026-11-30）

研究版面板依赖 Drive 父快照，作者机器无法取得，本次在公开数据重建的同口径面板上运行（构建方法见文末）。把原两年回放在同一面板上重跑：行业内 E/P +28.09%（已发布 +28.09%）、全池 E/P +17.76%（+17.86%）、全池 20 日低波 −4.48%（−4.19%）、等权 +24.57%（+24.58%），最大回撤全部一致，H00905 点位与研究版指纹一致。五组匹配同业平均为 +14.62%（已发布 +9.82%），差异来自市值改用流通市值近似。

| 组合 | 选型期收益 | 选型期回撤 | 选型期夏普 | 留出期收益 | 留出期回撤 | 留出期夏普 |
|---|---:|---:|---:|---:|---:|---:|
| 行业内 E/P | +40.55% | −7.82% | +1.97 | −8.87% | −18.51% | −0.40 |
| E/P + 20 日总波动混合（在位） | +8.15% | −12.06% | +0.54 | +2.54% | −14.04% | +0.25 |
| E/P，剔除 60 日特质波动最高 25%（规则选中） | +41.85% | −8.09% | +1.97 | −13.12% | −20.70% | −0.67 |
| E/P + 60 日特质波动混合（事后最佳，未通过规则） | +21.51% | −12.59% | +1.15 | +7.32% | −10.92% | +0.55 |

- **风险预测成立。** 六个指标与未来 20 日波动的行业内相关均值 0.37–0.55，与未来 20 日回撤 0.30–0.47，两个时期的 95% 区间都远离零；60 日总波动最好，60 日 beta 最弱。
- **组合层没有得到保护。** 12 个候选中 8 个在选型期合格，规则按夏普选中剔除 60 日特质波动最高 25% 的组合。留出期它的回撤、夏普和收益都差于在位组合，结论反转，不替换。过滤式组合与 E/P 几乎同步，剔除各行业最高风险的四分之一很少改变 E/P 最便宜的几只。
- **在位门槛偏弱。** 行业内 E/P 与 20 日低波各半全期 +10.90%，低于 E/P 单独的 +28.09%，单边换手约为 E/P 的 4.7 倍，规则因此容易被满足。
- **事后观察。** E/P 与 60 日特质波动各半全期 +30.41%、回撤 −12.59%、夏普 0.87，为全部组合最高，但它在选型期回撤比在位组合深 0.5 个百分点，未通过规则。这是看过留出期后的观察，需另行登记，用 2021-05 至 2024-07 这段未用过的行情检验。

报告由 `experiments/lowvol_report.py` 生成，输出在本地 `outputs/public-vol/lowvol-report.html`。

## 要回答的问题

两年回放中，20 日低波单独费后 −4.19%；与全池 E/P 等权后，最大回撤从 −15.39% 降到 −11.96%。线 1 里低波的角色是压低回撤，而不是贡献收益。本阶段比较六种风险指标，看哪一种与行业内 E/P 结合后回撤最浅、夏普最高，同时收益不明显下降。

## 指标

全部由 `factors.CATALOG` 计算，窗口内不允许缺交易日，分数取负，越高越安全。60 日窗口受两年面板 61 个交易日预热期的限制；120、250 日窗口留到第二阶段补数据后再测。

| 编号 | 因子 | 定义 |
|---|---|---|
| vol20 | lowvol | 20 日复权收益样本标准差（现有口径） |
| vol60 | lowvol | 60 日复权收益样本标准差 |
| beta60 | lowbeta | 60 日对 H00905 全收益日收益的回归斜率 |
| downside60 | lowdownside | 60 日内只计负收益的均方根（除以 n） |
| idio60 | lowidio | 60 日对 H00905 单因子回归的残差标准差（自由度 n−2） |
| max20 | lowmax | 20 日内最大 5 个日收益的均值 |

特质波动只对市场回归，不再加入行业收益。组合本来就是在行业内排序，行业共同波动对同行影响相近；加入行业因子还需要去掉自身的行业均值，会让小行业的股票无法计算。

## 组合

所有组合共用历史回放 v1 的股票池、执行与费用规则，并额外要求六个指标齐全；每个信号日在这个共同样本上重算行业内百分位。十个行业席位在评价开始前的收盘按共同样本一次分定，所有组合相同。

| 组合 | 排序 |
|---|---|
| `ep` | 行业内 E/P，基线 |
| `risk_<指标>` | 只按行业内安全百分位，用于诊断 |
| `blend_<指标>` | E/P 与安全百分位各占一半 |
| `filter_<指标>` | 先剔除行业内安全百分位不高于 25% 的股票，再按 E/P 排序 |

共 1 + 6 × 3 = 19 个组合，其中候选为 12 个 `blend` 与 `filter`。`blend_vol20` 是现有口径，作为在位者。

## 选型与留出

- **选型期** 2024-11-20 至 2025-12-31，**留出期** 2026-01-01 至 2026-11-19。
- 候选要在选型期同时满足：最大回撤浅于 `blend_vol20`，夏普高于 `blend_vol20`，费后收益不低于 `blend_vol20` 减 2 个百分点。夏普为日净值收益均值除以标准差乘以 √242，无风险利率取零。
- 多个候选合格时取选型期夏普最高者；都不合格则保留 `blend_vol20`。选择由程序按选型期指标自动完成并写入 `selection.json`，之后才读留出期结果。所有组合的两个时期都保留，不删除落选者。

## 风险预测检验

每个信号日，在行业内把安全分数和未来 20 个交易日的实际波动（取负）、最大回撤分别转成百分位并去均值，再合成一个相关系数。正值表示指标排对了未来风险。按选型期、留出期和全期报告均值，并用 20 日分块、5,000 次重抽给出 95% 区间。未来 5 日、20 日收益（次日开盘到期末开盘）作为次要标签。

## 运行

在已有 `datasets/two_year` 的研究环境中，从仓库根目录运行：

```bash
source=datasets/two_year
python -m experiments.two_year_lowvol "$source/panel.parquet" "$source/benchmark.parquet" outputs/lowvol-two-year --mode strict
```

没有该目录时，先按[数据说明](MARKET_RESEARCH.md)用 rclone 恢复 `2026-11-25-v1`，再按[两年研究的复现步骤](TWO_YEAR_RESEARCH.md)重建面板。

### 公开数据近似面板

`experiments/public_vol_panel.py` 用公开数据重建同口径面板：Hugging Face `CryUshio/ashare-market-base`（修订 `5ca4d8ce`）的日线与估值，东方财富分红明细按除权日定位后的收益与申万行业快照，BaoStock `query_zz500_stocks` 的每日成分，以及 CSI 官网 H00905 点位。已知差异：昨收用除权参考价代替，红利发放日与送转股上市日按除权日处理，市值为流通市值近似，成分按 BaoStock 每周名单；因此按 `reference_proxy` 撮合。`membership` 子命令只需要 `baostock` 包，可在单独环境运行。

```bash
python -m experiments.public_vol_panel stage datasets/public-sue/hf-5ca4d8ce0ba25a395684e3baf250d4a1a603fdb9 datasets/public-sue/build datasets/public-vol/inputs
python -m experiments.public_vol_panel sessions datasets/public-vol/inputs datasets/public-vol/raw/sessions.txt
python experiments/public_vol_panel.py membership datasets/public-vol/raw/sessions.txt datasets/public-vol/raw/zz500.csv
python -m experiments.public_vol_panel build datasets/public-vol/inputs datasets/public-vol/raw/zz500.csv datasets/public-vol/panel
python -m experiments.two_year_rankings datasets/public-vol/panel/panel.parquet datasets/public-vol/panel/benchmark.parquet outputs/public-vol/rankings --mode reference_proxy
python -m experiments.two_year_lowvol datasets/public-vol/panel/panel.parquet datasets/public-vol/panel/benchmark.parquet outputs/public-vol/lowvol --mode reference_proxy
python -m experiments.lowvol_report outputs/public-vol/lowvol outputs/public-vol/lowvol-report.html --rankings outputs/public-vol/rankings --panel-receipt datasets/public-vol/panel/receipt.json
```

## 输出

| 文件 | 内容 |
|---|---|
| `summary.csv` | 每个组合在全期、选型期、留出期的费后收益、相对 H00905 超额、最大回撤、年化波动、夏普、换手、费用、0 倍与 2 倍成本近似、亏损股票占比、去掉最大贡献行业后的收益 |
| `selection.json` | 逐项规则检查、选中的组合，以及选中者、在位者与 `ep` 的留出期结果 |
| `risk-ic.json`、`risk-ic-by-date.csv.gz` | 风险与收益预测的分期均值、区间和逐日序列 |
| `measure-coverage.csv`、`eligibility.csv`、`industry-seats.csv` | 每日合格数、共同样本数、各指标缺失数与行业席位 |
| `daily`、`orders`、`holdings`、`pnl`、`adjustments`（`.csv.gz`） | 逐日账本，与历史回放 v1 同格式 |
| `industry-pnl.csv` | 每个组合的分行业净损益 |
| `run.json` | 协议、执行配置、输入与输出的 SHA-256 |
