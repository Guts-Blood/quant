# 每日研究流程

每期留下 0–3 条新预测，并复核到期或出现实质新证据的旧题。每个编号贯穿提出、核验和结束。北京时间是日报日期。收市后的行情和公开原件才进入判断，运行回执保留实际采集与登记时刻。日报由定时研究任务编写，用户在 ChatGPT 收到摘要，公开版本保存在本仓库的 `research` 分支。

## 看日报和跟踪清单

打开工作台的「假设检验 → 打开最近日报」。每个日期的 Markdown 供阅读，同名 JSON 保存当时的预测、改判条件、引文、选中报价、来源摘要与原件指纹。台账从已封存日报重放。每次复核保留当期记录，可以沿同一编号追查变更。

```sh
python -m experiments.hypothesis_daily show
python -m experiments.hypothesis_daily track
python -m experiments.research_workbench --evidence GOLD-REAL-20261210
```

## 一次运行怎样完成

1. 从最新的 `origin/research` 开始。运行 `python -m experiments.hypothesis_daily collect`，读取输出的快照路径。快照列出当期观测、过去是否已扫描、每条在跟踪的假设和下次复核日。同日已有封存时直接读取日报。
2. 日常读取美联储、NIST、OpenAI 的原始公告，财政部十年期实际利率，GLD 美元收盘价，中证500和沪深300共同收盘，以及[发布索引](../../receipts/publications.csv)内新增的研究回执。默认回看 72 小时，跨期中断时向前补至上次截止，最长 7 天。采集失败可重试，仍有缺口时在日报中注明。国内指标仅使用上海 16:00 已过的交易日，GLD 用纽约 16:15 作为保守可用时点。周末也查新公告和到期研究。
3. 阅读候选原件，先找相对旧公告、旧数据或同业对照的增量，再选有明确经济暴露、可观察结果和反例的题目。转载与同一事件的多个标题归并。同一机制、资产和仍在进行的观察窗口沿用已有编号，后续报价补入复核。通知、宣传、常规波动或仅有旧材料时可以零新增。发现与旧卡相反的证据优先登记。针对旧题还要查其指定的财报、采购公告、技术更新或同日行情。需要补充原件时使用 `attach`，写明来源、确切公开时间和可逐字核对的事实。日期精度仅到日时，用来源当地当日结束作为保守可用时间。实质修订可加 `--revision` 并引用新版日期。
4. 在本次 `outputs/hypotheses-daily/` 中写编辑稿。`day` 取快照日期。`new` 中每条填写 `id, route, title, trigger, claim, measure, control, falsifier, review_on, refs`。入口可选「因子」「科技新闻」「宏观事件」。`reviews` 中填写 `id, status, finding, next, review_on, refs`。引文使用快照里的 `key`。具体字段可参照首期 JSON。[首期示例](2026-12-10.json)
5. 到期预测按原来冻结的窗口、方向和数据口径验证。条件没有触发时记录未触发，资料没出时记「待数据」并约下次复核。新证据可记「支持」「削弱」「推翻」。结束跟踪用「推翻」或「结项」，把 `review_on` 设为 `null`。一次盈利和单个案例各自按它们能验证的那一环计入。
6. 用下列命令封存、刷新工作台并检查日报。将当日 JSON、Markdown、更新后的研究首页和离线工作台提交至公开的 `research` 分支，确认远端分支指向已提交的版本，再把简短中文日报交给用户。并行写入同一天时保留先封存的版本。遇到远端抢先更新，取最新版本后核对当日文件与台账再继续。

```sh
python -m experiments.hypothesis_daily publish SNAPSHOT.json EDITORIAL.json
python -m experiments.build_research_html
python -m experiments.hypothesis_daily show
```

原始下载在 `datasets/hypotheses-daily/raw/` 按 SHA-256 保存，扫描与草稿保存在 `outputs/hypotheses-daily/`。公开日报留存所选事实、可复算的报价和原件链接。报价观察日与来源更新时间分别核对，历史回放标明收录时间。
