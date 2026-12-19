# 每日研究流程

[最近一期与历史原文](../../workbench.html) · [美光样稿与四组历史回放](../pilot/README.md) · [20 个交易日的独立对照](trial.md)

**先交代今天要改什么判断，或为什么还不能改。** 到期卡必须按原窗口复核。首页限三条，每类至多一条，可以留空。每期仍可新建 0–3 张假设卡，首页条数和新卡数独立。日报面向研究管理者，不能把对照结果交给 FCST-001 的独立预测者或盲裁人。

| 首页位置 | 选入条件 | 读完可以做什么 |
|---|---|---|
| 变化 | 一份新原件改变了旧判断的具体部分 | 指明受影响的公司、期间、经营指标和链条环节 |
| 反例 | 客户、竞争者、行业报价或名单外披露与主线相反 | 说明两者能否比较，还缺哪份独立证据 |
| 核查 | 到期裁决或最能区分两种解释的问题 | 给出下份原件、上海核验时刻、改判条件和今天的动作 |

消息多、股价波动大均不构成立项理由。分歧决定先查谁。技术验证、签约、交付、验收、计费和回款分别取证。收入增长先拆量价和产品结构，不能直接外推到客户需求。经营实绩、下季指引和行情分段表述。写价格时将公告前收至开盘、日报封存后的首个可交易窗口以及同窗基准分开，跳空不能计入收到日报后的收益。

## 1　取回原件，先查到期和反例

从最新的 `origin/research` 开始。每日任务在仓库根目录运行，使用 Python 3.11 以上标准库。同日已封存就用 `show` 回放。以下命令中的 `SNAPSHOT.json` 换成采集命令输出的实际路径。只在忽略的 `outputs/` 下写草稿，别覆盖已有编辑稿。

```sh
python -m experiments.hypothesis_daily collect
python -m experiments.hypothesis_daily inbox SNAPSHOT.json
python -m experiments.hypothesis_daily template SNAPSHOT.json > outputs/editorial.json
```

- 先核到期卡，再读全量日历和旧卡指定的财报、客户采购、技术更新及行情。默认查近 72 小时，跨期中断和失败源回看最多 7 天。周末照查。失败、截断、缺行和无事件要区别记录。
- [来源配置](../../../configs/daily-radar.toml)给出客户、供应商、竞争者与产业角色、公司日程核验原句及美股休市日。每周复查名单和预告。美股按纽约时间取未来五次开盘，包含尚未开盘的当天。Nasdaq 取全表，先看名单内、日期有公司确认或预估变化的事件，再找名单外异常。只有在重新核对发行人预告的日期和时段后才可确认。多期比对保留各期版本。日历预估没有首发时刻，只作线索。
- SEC 公司申报、AWS、NVIDIA、美联储、NIST、OpenAI、TrendForce 存储周报、EIA 能源供需均供发现线索。另查名单外 8-K 的重大协议终止、重大减值和财报可靠性。该页最多 100 条，可能只覆盖数十分钟。查替代协议和金额，再判断是否改变主张。没有命中也不代表全市场没有事件。
- 继续读取[研究回执](../../receipts/publications.csv)、美国财政部实际利率、GLD 美元收盘价和中证 500 与沪深 300 的共同收盘。国内价格用上海 16:00，GLD 用纽约 16:15 作为保守可用时间。腾讯下载失败时两个价格指数一起改查中证指数公司，保留失败原因及原件。
- 先合并转载和重复标题。标为 `lead_only` 的摘要、日历或索引一律不能作为卡片、实绩或预期的引文。在正文中核实后用下列命令补原件，使用它返回的键。SEC 接收和索引更新时间均不能代替公开时刻。日期只到日时取来源当地日末。必须核对修订记录，实质变更才用 `--revision`。

```sh
python -m experiments.hypothesis_daily attach SNAPSHOT.json --url "$URL" --public-at "$PUBLIC_AT" --source "$SOURCE" --title "$TITLE" --fact "$FACT"
```

**时间边界。** 日报按上海日期。扫描开始 `scan_started_at` 固定本轮信息公开上限。新公告晚于该时刻就留到下轮。各份材料有独立的 `captured_at`，补取此前已公开的原件会推进未封存快照的采集截止 `cutoff`。如有硬截止，在采集时用 `collect --deadline 2026-12-22T08:30:00+08:00` 指定当次时刻，超时的采集或补件不能写入。正文只用实际取回并在截止内的版本。原件在 `datasets/hypotheses-daily/raw/` 按 SHA-256 保存。旧日报沿用其原有时间语义。回看补读必须明确标记，不算当时取得。

## 2　填编辑稿

保留模板中的上海日期。填写以下三部分。没有值得选的候选就让 `focus`、`new` 为空，仍记录排查范围和应做的复核。

1. `reviews` 自动列出到期编号，出现实质新证据时也可追加。每项填 `id, status, finding, next, review_on, refs`。沿用原卡方向、观察窗和触发条件。未触发、无资料、预测失败、仍待定分开。资料未出用「待数据」并约下次核验。其余状态有「待证」「支持」「削弱」「推翻」「结项」。最后两种结束跟踪，复核日填 `null`。改判必须有该研究未用过的证据。
2. `new` 每项填 `id, route, title, trigger, claim, measure, control, falsifier, review_on, refs`。入口为「因子」「科技新闻」「宏观事件」。每张卡要有独立的新触发。旧窗口与同一机制沿用原编号。[首期卡片样例](2026-12-10.json)
3. `desk` 负责首页。每个事件用固定 `event_id`、主体 `symbol` 和当地发生日 `occurred_on`。有对应卡时补 `case_id`。同事件后续出现新原件才递增版本。`stage` 可填技术、签约、交付、验收、计费、回款、经营、指引、价格、宏观或研究。实测核查分钟数填 `minutes`，没计时填 `null`。用 `outside` 写明主线外查到什么或缺什么。已审阅却未选用的正反候选分组写进 `skipped` 并说明原因。未选材料的索引自动留在 `inbox`，没有处理记录的候选不能算作已读。

首页的 `check_at` 到期后，`inbox` 提醒，模板在 `desk.followups` 列出核查项。已查明时写 `finding`、附新原件 `refs`、把 `check_at` 留为 `null`。仍缺资料就写原因和下一次带时区的核验时刻。若同一事件已有新版进入当期首页，删掉对应提醒即可。这些提醒不改变旧假设卡的正式裁决窗口。

以下是合成的 `desk` 示例。按实际快照替换编号、引文和时刻。首页把当季实绩与后续要检验的判断分开。

```json
{
  "focus": [{
    "event_id": "EX-FY27Q1", "symbol": "EX", "slot": "反例", "stage": "经营",
    "occurred_on": "2026-12-17", "refs": ["release"],
    "change": "收入增长来自提价，出货量仍降。",
    "prior": "以为收入与销量会同步增长。",
    "counter": "产品组合变化仍可能解释均价上升。",
    "action": "暂缓上调设备需求，先核实位元出货。",
    "next_source": "下一季经营数据表", "check_at": "2027-03-22T12:00:00+08:00",
    "falsifier": "若位元出货与客户验收同时回升，恢复需求扩张判断。",
    "metrics": [{"symbol":"EX","period":"FY27Q1","kpi":"NAND 收入","unit":"百万美元",
                 "actual":100,"ref":"release","released_at":"2026-12-17T16:05:00-05:00"}]
  }],
  "outside": "核查名单外的合同终止披露，原文显示新协议同日生效。",
  "minutes": 12,
  "baselines": [{"symbol":"EX","period":"FY27Q2","kpi":"NAND 收入","unit":"百万美元",
                 "basis":"公司指引","value":105,"ref":"guidance"}],
  "skipped": [{"refs":["notice"],"reason":"替代合同已生效，未见金额变化。"}]
}
```

**如何写预期差。** 在结果前用 `baselines` 逐项登记「共识」「公司指引」「原判断」的带来源数值，区间按事先约定的中点口径，注明上下限和提供者。后续 `metrics` 只填实际和首发时刻。系统按主体、期间、指标、单位匹配首发前最后一次封存的各类基准，显示版本、来源和实绩减基准的原单位差。GAAP 与调整后指标要用不同名称。没有同口径前值就保留缺失，不允许根据当日滚动页面写超预期。原件首次披露时间和指标口径由编辑核对，程序无法代替阅读正文。无数值可比时省略 `metrics`。

## 3　预览、封存与回放

```sh
python -m experiments.hypothesis_daily preview SNAPSHOT.json outputs/editorial.json
python -m experiments.hypothesis_daily publish SNAPSHOT.json outputs/editorial.json
python -m experiments.build_research_html
python -m experiments.hypothesis_daily show --brief
python -m experiments.hypothesis_daily show
python -m experiments.hypothesis_daily track
python -m experiments.research_workbench --evidence GOLD-REAL-20261210
```

`preview` 不写历史。封存使用实际时刻 `sealed_at`，同一天只认第一份。JSON 为事实、版本与决策记录，同名 Markdown 为阅读版。提交当日 JSON、Markdown 及更新后的研究首页和离线工作台至 `research`，核对远端提交，再把首页、到期裁决和必要缺口发给用户。若远端已抢先封存，取回首版后回放。不要上传本地原件、草稿或独立试跑记录。

打开工作台「假设检验」可切换历史日期，也可用 `show --date 2026-12-11`。单独的 [A/B/C 对照](trial.md) 用隔离的管理目录，日常发布不会自动启动它。对照的 A 组使用改版前的来源和旧流程，不能把新版首页或扩源名单先交给 A。先比较漏报、误报、同一原件实际取得时间和每小时有效查证，再决定哪些改动值得长期保留。
