# 盘后复盘 HTML 报告模板与硬校验契约

配合 [多 Agent 复盘流程](../multi-agent-review.md) 使用。默认产物为只读单文件 `data/reports/复盘_YYYY-MM-DD.html`（不写工作台或交易计划层）；回归样例须用 `--output` 写非 canonical 路径，禁止覆盖原报告。15 类视觉面板、休市 `R/F/C` 日期契约与身份回执来源见 [visuals.md](visuals.md)。

## 模板文件清单

- `review_style.css` — 报告样式 **v2「纸面档案阅读器」**：米纸底色、粘性顶栏/导航、阅读进度、表格横向滚动、折叠证据、回到顶部及宽/窄屏与暗色模式样式。
- `review_visuals.css` / `review_visuals.js` — `attach_visuals` 自动内嵌的 15 类证据图表静态脚本。
- `review_reading.css` / `review_reading.js` — `attach_visuals` 自动内嵌的阅读增强层（⓪跨日验证汇总、⑧按验证时点分组、缺口影响卡、模板完整性标记与手机端 `≤700px` 七类宽趋势图转单指标纵排小图）。
- `build_index_intraday_manifest.py` — 六指数 15/30/60m 结构 sidecar 官方生成器（只读 pytdx）。
- `build_capacity_manifest.py` — 容量中军排名 sidecar 官方生成器（只读镜像，1～3 个申万二级方向）。
- `build_new_high_structure_manifest.py` — 滚动 60/120/250 日新高 sidecar 官方生成器（只读近 251 开放日）。
- `assemble_report.py` — 正式组装与校验脚本：加载 sidecar 与只读盘后/情绪/外汇/反馈/事件/模板来源，自动注入程序化模块，并执行结构、Claim、证据、预算与静态安全硬门。

## Body Chunk 骨架（7 块 / 15 锚点）

每块为纯 HTML 片段（不含 `<html>` / `<head>` / `<body>`），15 个锚点按精确顺序各出现一次：

| chunk | 固定锚点 | 内容归属 |
| --- | --- | --- |
| `head` | `tldr`, `factor` | 首屏（`.reading-verdict` 一句总判断 + 6 KPI 卡 + `.reading-focus` 三栏）+ 🧩三位一体重点因子 |
| `s0` | `s0` | ⓪前日对照判分 |
| `s1` | `s1` | ①大势（境内大盘 + 大类资产 + 外汇掉期 + 增量资金） |
| `s2` | `s2` | ②板块 |
| `s456` | `s3`, `s4`, `s5`, `s6` | ③情绪 + ④风格 + ⑤龙头 + ⑥节点 |
| `s7t` | `s7`, `teachers`, `industry`, `cognition` | ⑦持仓 + 🎓老师观点 + 📰行业信息 + 🧠认知对照 |
| `s8ops` | `s8`, `ops` | ⑧次日计划 + 🔧数据缺口 + footer |

> 「仓位环境与纪律参考（影子）」和独立「次日推演」已从正式生成链路、导航与锚点契约移除；旧 17-anchor 报告仅保留只读兼容校验。

## 组装与硬校验

### 官方命令

正式组装前必须由 helper 原子生成三份 sidecar（默认读取同 scratchpad 目录；改路径时传 `--*-manifest` 仅改路径、不跳过门禁）：

```bash
scripts/project-python .agents/skills/daily-review/references/html-report-template/build_index_intraday_manifest.py \
  <R> --trade-db <db> --output <tmp>/index_intraday_<R>.json

scripts/project-python .agents/skills/daily-review/references/html-report-template/build_capacity_manifest.py \
  <R> --as-of <F> --direction <申万二级1> [--direction <申万二级2>] [--direction <申万二级3>] \
  --output <tmp>/capacity_<R>.json

scripts/project-python .agents/skills/daily-review/references/html-report-template/build_new_high_structure_manifest.py \
  <R> --as-of <F> --output <tmp>/new_high_<R>.json

scripts/project-python .agents/skills/daily-review/references/html-report-template/assemble_report.py \
  <tmp> <R> [--output data/reports/复盘_<R>_preview.html]
```

组装器默认只读 `data/reports/emotion-leader/<F>.json`、`daily/` 盘后归档、`data/reports/shock-feedback/<F>.md`、`data/reports/board-break/<F>.md`、`data/reports/trend-leader/<F>.review.json`、`tracking/calendar_auto.yaml` 及 `--trade-db`。回归测试可用对应路径参数隔离读取。

### 通用硬门（全页）

- **首屏阅读层次（`tldr`）**：主会话依次组织 `.reading-verdict`（一句总判断）、数字卡（比例卡标明分子/分母及样本范围，「全部日线」与「剔 ST 等市场基准」分开命名）与 `.reading-focus` 三栏（今日关键变化 ≤3、最重要反证 1、明日核验 ≤3；只引用正文已核验内容并带章节跳转，不凭排序自动生成判断）。
- **阅读增强层（`review_reading.js/.css`）**：自动内嵌，仅投影本页原证据。⓪各来源表独立汇总（待定义/待核验不算未满足，复合状态保留原文）；⑧按验证时点分组保留 ID/条件/原表跳转；缺口区映射「缺口—影响—章节证据」卡并保留全部原说明；模板摘要区分完整/部分整理/待验证/待填写/缺少资料。
- **重点因子（`factor`）**：`<section class="blk" id="factor" data-factor-mode="formal|rule_only|shadow|no_data">` 必须默认可见。有分析时须恰有 1 个可见 judgment Claim、1～3 个可见 `<li>`（各自带可见 `[事实]/[判断]`）、1 个可见 `data-factor-role="status"` 及唯一折叠 `data-evidence-kind="factor-detail"`（含 `market_node / sector_rhythm / style_regime / leader_signal`）；`no_data` 仅含标题与 `<p data-factor-role="no-data">[事实] 本日无可判数据</p>`（或 `[事实] 本日无新增`）。`data-factor-role="status"` 由 `assemble_report.py` 按精确模板校验，仅接受以下对应文案：
  - `formal`：`[事实] 状态：正式 factor-score 已完成`
  - `rule_only`：`[事实] 状态：rule_only 结果，仅作只读引用`
  - `shadow`：以下四句之一——`[事实] 状态：本日未运行正式 factor-score；本日仅影子口径，不写库`、`[事实] 状态：本日尚未评分；本日仅影子口径，不写库`、`[事实] 状态：正式 factor-score 完成条件未满足；本日仅影子口径，不写库`、`[事实] 状态：正式 factor-score 停在 YYYY-MM-DD（或 MMDD）；本日仅影子口径，不写库`
- **Claim 与折叠证据**：owner 唯一 `id="claim-*"`，跨节短引 `data-claim-ref="claim-*"` 每个 owner 最多 1 次；证据使用默认收起的 `<details class="evidence" data-as-of="YYYY-MM-DD" data-items="N">`（summary 后须有非空内容）。
- **静态安全**：零外部依赖；报告正文禁止 `script/style/form/iframe/object/embed`、事件属性、`javascript:` URL、CDN、远程资源、`fetch`/XHR/WebSocket（普通来源超链接允许）。
- **手写复盘闭环（流程要求）**：按 [handwritten-review.md](../handwritten-review.md) 在 ⓪ 回收昨日条件 ID、在 ②／③／⑤ 保留固定对象反馈、在 ⑧ 明确次日条件；长表折叠，不新增导航锚点。

---

## 分节硬门与组装器自动注入

### ①大势（`s1`）

#### 大势、大类资产与外汇掉期硬门

- 唯一默认可见 `<p data-big-picture="verdict" data-as-of="<F>" data-reviewed-through="<R>">`，带 `[判断]` 且同时覆盖「大势 / 大类资产 / 外汇 / 掉期」四组语义。
- **三块日期对齐**：`data-big-picture="verdict"`、`data-cross-asset-context` 与 `data-rmb-fx-observation` 三者**均必须**携带一致的 `data-as-of="<F>"` 且 `data-reviewed-through="<R>"`（休市日 `F` 为最近事实日、`R` 为报告日），两张证据表还须带 `data-source-status="complete|partial|failed"`，任一缺失日期属性均会被组装器拒绝落盘。
- 折叠层唯一 `data-cross-asset-context="v1|missing-data"`：`v1` 每行带 `data-asset-class="global-equity|china-risk|commodity|volatility|rates"`、唯一 `data-instrument`、`data-source`、`data-status`、`data-date-kind`、本地时间与可见 `data-primary-value`。`complete` 须覆盖五类且均有真实来源日；任一 `fetch-only` 整表标 `partial`（至少保留三类并写「源交易日缺失」且入 `ops`）。全缺用 `<p data-cross-asset-context="missing-data" data-as-of="<F>" data-reviewed-through="<R>" data-source-status="partial|failed">[事实] 大类资产数据不完整，本日无法判定</p>`。
- 组装器另从 `raw_data.cross_asset_quotes` 自动插入 `data-post-asset-quotes="v1"`（布伦特 CFD、DXY、XAU/USD、单位及源时间，缺项入 `ops`），保留原 WTI 与 COMEX 黄金表。
- 折叠层唯一 `data-rmb-fx-observation="v1|missing-data"`：固定 `spot`（`computed_bid_ask_mid`，满足 `bid ≤ mid ≤ ask`、`mid=(bid+ask)/2`）与 `c-swap-1y`（`c_swap_fixing`、`data-tenor="1Y"`、`data-quote-source="报价数据"`、有限 Pips 与正全价）两行，仅认中国货币网对应域名；单腿缺失时整表标 `data-source-status="partial"`，保留另一腿完整事实，并把缺失腿写成 `data-status="missing" data-price-kind="missing"` 且入 `ops`；两腿全缺用 `<p data-rmb-fx-observation="missing-data" data-as-of="<F>" data-reviewed-through="<R>" data-source-status="partial|failed">[事实] 人民币即期与1Y C-Swap数据不完整，本日无法判定</p>`。

```html
<p data-big-picture="verdict" data-as-of="2026-07-24"
   data-reviewed-through="2026-07-26">[判断] 大势需结合大类资产、外汇与掉期共同确认。</p>
<details class="evidence" data-as-of="2026-07-24" data-items="3">
  <summary>大势完整证据（3 项）</summary>
  <div class="evidence-body">
    <table data-cross-asset-context="v1" data-as-of="2026-07-24"
           data-reviewed-through="2026-07-26" data-source-status="complete">…</table>
    <table data-rmb-fx-observation="v1" data-as-of="2026-07-24"
           data-reviewed-through="2026-07-26" data-source-status="complete">…</table>
  </div>
</details>
```
- 组装器自动生成唯一 `data-rmb-fx-chart="v1|missing-data"`（静态 SVG 共轴水平图 + 共同有效基准日变化率视图 + 掉期点 Pips 图）：优先读 `daily/` 原始外汇归档，以历史复盘补充无归档日；8～15 个有效观测日成图，三序列独立更新；报价实线圆点、交易虚线方点，来源切换虚线带 `data-source-transition="true"`，真实缺值断线、不补零插值。按已核实 CFETS/上海清算所 2026 年假日表跳过已知无观测假日（未核实年份保留工作日缺口）。
  - 历史掉期补缺：`scripts/project-python scripts/tools/fx_history.py --date YYYY-MM-DD --input-by USER` 保存 `FxCSwapHisory` 原文、SHA 与抓取时点至 `data/reports/fx-history/`；组装器仅补缺失的 1Y 全价/掉期点（盘后有效事实优先，冲突或未来日拒用，补采时点在证据中披露；不替代即期买卖中值）。

#### 六指数 15/30/60 分钟结构硬门

- 组装器必读 `index-intraday-structure-v1` sidecar（`report_date=R`、`as_of=F`，6 指数 × 3 周期 = 18 行，末根为 `F 15:00`），自动注入唯一 `data-index-intraday-structure="v1|missing-data"`：默认可见仅 1 句 MA5 跨周期传导结论，18 行明细进折叠表；部分失败保留有效行并登记 `ops`，禁止用日线或其他指数补位。

#### 增量资金、指数缺口与日线分析

- **增量资金**：主会话按 [incremental-capital.md](../incremental-capital.md) 生成唯一默认可见 `data-incremental-capital="verdict|missing-data"` 及折叠证据表，组装器校验结构（旧素材缺模块时自动注入「无法识别」及 `ops` 缺口）。
- **指数缺口修复**：组装器从既有 `market-timing` 日线附加存证只读重算近 60 开放日新形成缺口、盘中/收盘回补与 MA20（仅存既有 `fractal_json` 可选块，缺源不补零、旧档未计算，详见 [review-volume-gap.md](../../../../../docs/review-volume-gap.md)）。
- **日线 MA5/MA10 与指数动能（流程必查）**：第 1 路按 [index-analysis.md](../index-analysis.md) 与 [日线 MA 死叉检查](../multi-agent-review.md#日线-ma5--ma10-死叉风险第1路固定检查) 产出综合摘要及折叠明细（暂非组装器自动注入硬门）。

---

### ②板块（`s2`）

#### 板块集中度与主升主跌辨识度硬门

- 默认可见正文唯一 `<p data-sector-concentration="verdict">`（1 句带 `[事实]/[判断]` 裁决）。
- 折叠证据三选一且全页唯一：非空 `table[data-sector-concentration="v1"]`、`none`（`[事实] 本日无可用板块集中度数据`）或 `missing-data`（`[事实] 板块集中度数据不完整，本日无法判定`）。
- 主升 `data-rising-recognition` 与主跌 `data-falling-recognition` 为成对独立必交模块，各自三选一（`v1` / `none` / `missing-data`），禁止缺侧或混表，任一 `missing-data` 须在 `ops` 可见。

#### 板块趋势标签硬门

- 默认可见唯一 `<p data-sector-labels="verdict" data-as-of="<F>">`，同时报半年线上/年线上 `[事实]` 与近期价量共振/年线+共振 `[判断]` 命中数（部分覆盖或不可判须在本句显式披露）。
- 折叠证据三选一（只读 `sector_crowding_daily` 现算），三者均须带 `data-as-of="<F>"`、`data-half-year-window="144"`、`data-year-window="233"`、`data-resonance-lookback="10"`、`data-resonance-breakout-window="20"` 与 `data-source-status`：
  - `table[data-sector-labels="v1"]`（只列三标签命中并集，每行至少一项为 `true`）或 `p[data-sector-labels="none"]`（`[事实] 本日半年线、年线与近期价量共振标签均无命中板块`）：**必须**携带 9 个非负整数汇总属性——`data-total-l2`、`data-missing-l2-count`、`data-half-year-count`、`data-year-count`、`data-resonance-count`、`data-year-resonance-count`、`data-half-year-insufficient-count`、`data-year-insufficient-count`、`data-resonance-insufficient-count`；仅当缺失与三类数据不足数均为 0 时允许 `complete`，有缺口但存在已确认命中时用 `partial` 并在摘要和 `section#ops` 写明「板块趋势标签数据不完整」。
  - `v1` 每行须带唯一申万 `.SI` 代码及 `data-above-half-year-ma`、`data-above-year-ma`、`data-recent-resonance` 三个布尔值（与四项汇总数对账）；半年线/年线命中在可见单元格标 `[事实]`，近期共振命中标 `[判断]` 并带不晚于来源日的 `data-last-resonance-date`。
  - 来源全缺用 `p[data-sector-labels="missing-data" data-source-status="partial|failed"]`（`[事实] 板块趋势标签数据不完整，本日无法判定`），同步登记 `section#ops`，不得把数据不足伪装成 `none` / `false`。可执行测试样例见 `scripts/tests/test_daily_review_html_report.py`。

#### ②组装器自动注入模块（chunk 禁止手写）

- **题材启动（`data-theme-launch`）**：只读 `raw_data.theme_launch` 复算前 10 题材 10/20/30cm 身位与量价（详见 [theme-launch.md](../../../../../docs/theme-launch.md)）。
- **同题材次日反馈（`data-theme-feedback`）**：由 `theme_feedback.render_html` 自动生成全部有来源题材四列对比表（`题材｜昨天涨停｜今天上涨｜其中再涨停` + 固定分母细横条）及板块量能对照，分板型/量能/逐股证据默认折叠；来源签名同时绑定 `theme_feedback` 与 `theme_launch`（规范见 [theme-feedback-display.md](../theme-feedback-display.md) 与 [review-volume-gap.md](../../../../../docs/review-volume-gap.md)）。
- **行业增量（`raw_data.sector_increment`）**：同日盘后只读消费（休市按完整日历取 `F` 并标 `R/F`；逐字对账后的全行业折叠表按实际行文计附加证据预算，详见 [sector-increment-and-trend-evidence.md](../../../../../docs/sector-increment-and-trend-evidence.md)）。
- **活跃板块调整风险（`data-sector-adjustment-risk`）**：读取同日 `raw_data.sector_adjustment_risk`（缺键或受控补采恢复时读 `data/reports/sector-adjustment-risk/<F>.json`，不跨日回退），日线预警与 60 分钟确认分层，28 板块最多 29 行单列预算；休市共用 `services.review_calendar`（详见 [sector-adjustment-risk.md](../../../../../docs/sector-adjustment-risk.md)）。
- **盘面跟踪摘要（`data-market-followup`）**：读取 [market-followup.md](../../../../../docs/market-followup.md) 同事实日回执与来源，自动追加竞价、题材变化及首封前后对照（附历史基准、题材阶段与可判定数），不得从私人分析页取数或由 chunk 手写注入。
- **板块涨跌明细（折叠）**：`data-review-evidence="sector-breadth"` 保留成员、上涨/平盘/下跌、无行情、涨停及来源明细，不生成独立大图。
- **板块推演模板**：组装器只读注入 11 项填空原文、思维导图与 `review_template_answers_<R>.html`（详见 [template-content.md](template-content.md)）。

---

### ③情绪（`s3`）

#### 情绪核心、变化卡与 20 日趋势（组装器自动注入，chunk 禁止手写）

- **`data-emotion-leader="v2|none|missing-data"`**：只读同日 `emotion-leader` JSON（旧归档 `v1` 兼容），共用 `services/emotion_leader/tracking.py` 与 `suspensions.py`（仅同日核验的 `tushare:suspend_d` 全天停牌可解释目标日行情缺失，停牌不补零）。当期核心与历史核心退潮反馈分区（各前 12 只；人工确认含确认日起 5 交易日 `age 0..4` 有效，近 10 交易日涨停 `age 0..9`、有效人工确认或已核验当日生命周期新高进当期；按数据可判/最高板/人工优先权/最近涨停日/最大涨幅/创新高/绝对涨跌幅排序，不设正涨幅门槛；缺日历或行情单列待核验）。仅 `ok` 真空池用 `none`。
- **`data-emotion-change="v1|missing-data"`**：只读同日与严格 T-1 的 `emotion-leader` JSON 及盘后 YAML，固定五段卡「阶段结论—止跌信号—新周期确认—代表个股—数据状态」；严格 T-1 或任一源缺失须降级为 `partial/missing-data/未计算` 并入 `ops`，不得借更早日期或补零。
- **`data-emotion-height-chart="v1|missing-data"`**：汇总最近最多 20 份情绪日报中 `current_height`（当日非 ST 二板及以上最高连板，独立于 20 日突破事件窗完整性）；至少 2 有效日成图，确认无符合项记 0，缺日/损坏断线标 `partial`。
- **反馈与连板池 20 日趋势**：
  - `data-board-feedback-trend` / `data-core-feedback-trend`（`scripts/services/review_feedback_trends.py`，近 20 开放日断板统计与活跃核心四指标小图；完整点实线、有值 `partial` 空心点虚线、缺值断线；来源表每图单留最多 21 行预算）。
  - `data-top20-feedback-trend`（只读随 20:00 `post` 产出的 `data/reports/top20-feedback/` 近 20 开放日固定样本次日表现；手工补历史用 `scripts/tools/top20_feedback.py`）。
  - 连板股票池 20 日趋势（只读 `raw_data.consecutive_pool`，非 ST 连续 ≥2 板数量与日线成交额分开覆盖、缺失断线，详见 [consecutive-pool.md](../../../../../docs/consecutive-pool.md)）。
- **市场连续跌停股票（流程必查）**：第 3 路核验写入 `s3`（默认摘要 + 折叠完整名单：名称/代码、连续天数、起始日、来源），真实无名单与 `partial/source_failed/not_computed` 分开表达，见 [consecutive-limit-down.md](../consecutive-limit-down.md)。

#### 异动监管与断板股反馈硬门

- 两模块全页唯一且位于 `section#s3` 折叠 `details.evidence` 内，`data-as-of` 等于事实日（可执行夹具见 `scripts/tests/test_daily_review_html_report.py`）：
  - **异动监管反馈**：
    - `table[data-shock-feedback="v1"]`（读取 `data/reports/shock-feedback/<F>.md`）：带 `data-source-status="ok|partial"`、`data-lookback-start`、`data-lookback-end`、正整数 `data-event-count` 与 `data-displayed-count`（`displayed ≤ event`，`ok` 时相等，行数 = `displayed + 1`）；可见表头须含「触发日 / 代码 / T+1 / T+3 / T+5 / T+10」，可见摘要须含「事件 N 例」与「可判 M 例」；逐行带唯一 `data-code` + `data-trigger-date`。
    - 真实空窗：`<p data-shock-feedback="none" data-source-status="empty">[事实] 异动监管反馈回看窗口内无事件</p>`。
    - 缺失/无有效明细：`<p data-shock-feedback="missing-data" data-source-status="partial|source_failed">[事实] 异动监管反馈数据不完整，本日无法判定</p>`。
  - **断板股次日反馈**：
    - `table[data-board-break-feedback="v1"]`（读取 `post-market.yaml.raw_data.board_break_feedback`）：带 `data-source-status="ok|partial"`、严格递增的 `data-connected-date / data-break-date / data-outcome-date`、`data-connected-count / data-break-candidate-count / data-break-count / data-sample-count / data-feedback-coverage-pct`（满足 `sample ≤ break ≤ candidate ≤ connected`，覆盖率按 `round(sample/break*100, 1)` 对账）；可见表头须含「代码 / 连板 / 断板日涨幅 / 反馈开盘 / 反馈收盘 / 结果」，可见摘要须含「断板 N 只」「反馈样本 M 只」「覆盖 X.X%」；逐行带 `data-code / data-previous-height / data-break-change-pct / data-feedback-open-pct / data-feedback-close-pct / data-outcome`。
    - 完整无样本：`<p data-board-break-feedback="none" data-source-status="ok" data-empty-reason="no_connected_candidates|no_board_breaks" data-sample-count="0" ...>[事实] 本日无断板股次日反馈样本</p>`。
    - 缺失/无有效明细：`<p data-board-break-feedback="missing-data" data-source-status="partial|source_failed">[事实] 断板股次日反馈数据不完整，本日无法判定</p>`。
  - 任一 `partial` 或 `missing-data` 必须在 `section#ops` 可见写出「异动监管反馈数据不完整」或「断板股次日反馈数据不完整」，禁止用 `none` 或 `0` 掩盖失败。

#### 断板反包候选榜硬门（`data-board-break-ranking`）

- 正式组装器只读同日 `data/reports/board-break/<F>.md` 自动注入默认折叠的唯一 `data-board-break-ranking="v1|none|missing-data"`（chunk 禁止手写；回归可传 `--board-break-report`）。
- **现行格式**：全员 PK 排名（10 列：PK 名次 + 加权分参考 + 入选分支，含「反包后再断板」分支与 `v2/v3` PK 附加证据覆盖收据；按逐场胜负重算总胜场/同胜场组内直接交手及并列；PK 未完赛/熔断不退回加权榜，显示「PK未计算」）。旧 10/11 列双榜格式保持只读兼容；不明身份 1 板拒用；加权分/PK 标 `[判断]`，不搬入交易动作或参考价位；缺失/错日/损坏用 `missing-data + source_failed` 并入 `ops`（详见 [board-break-rebreak.md](../../../../../docs/board-break-rebreak.md)）。

---

### ④风格（`s4`）

- **`p[data-style-board-break-feedback="v1|none|missing-data"]`**（默认可见，`[事实]`）：与 `s3` 断板反馈同源同态；`v1` 须带 `data-as-of / data-source-status / data-sample-count / data-feedback-coverage-pct / data-open-mean-pct / data-open-median-pct / data-open-up-rate / data-close-mean-pct / data-close-median-pct / data-close-up-rate / data-relimit-count / data-limit-down-count` 并在正文可见展示，由组装器从 `s3` 逐行属性重算对账（禁止复制逐股明细；`partial` 未核验计数用 `unavailable` /「未计算」）。完整无样本用 `none + ok + data-sample-count="0"`（`[事实] 本日无断板股次日赚钱效应样本`）；缺失用 `missing-data + partial|source_failed`（`[事实] 断板股次日赚钱效应数据不完整，本日无法判定`）。
- **`div[data-style-market-effect="v1|missing-data"]`**（组装器自动注入，chunk 禁手写）：从近最多 5 份可用盘后 YAML 重算非 ST 10/20/30cm 总数/首板/连板/最高高度及北交所 `.BJ` 序列（严格等于 30cm）；内嵌唯一 `data-style-shock-feedback="v1|none|missing-data"`（`[判断]`，与 `s3` 事件数对账）。
- **`div[data-style-low-price-effect="v1|missing-data"]`**（组装器自动注入，chunk 禁手写）：读 `raw_data.low_price_effect`（休市共用 `services.review_calendar` 取 `F` 并核对日期属性），默认以图展示 ≤10 元样本数、涨跌中位、上涨率及相对全市场中位差，另含近 20 交易日趋势（≤5 元、5–10 元、全市场三组）；完整统计及两档拆分在折叠层，剔 ST/退市/B 股并标有效样本。
- **中字头赚钱效应**：由组装器从同日盘后信封只读重算展示（简称以「中」开头的非 ST/退市/B 股，标明筛选口径与有效样本，详见 [zhong-prefix-effect.md](../../../../../docs/zhong-prefix-effect.md)）。
- **机构席位（`data-institution-flow="v1"`）**：以全部机构席位为主表（净买 Top 3 + 净卖 Top 3，缺分项标「买卖分项未留存」，单日/多日不直加）；单向席位为精简辅助表（只买/只卖合一表单日 Top 6、多日 Top 3；申万二级/题材合一表各 Top 3，多标签不求和）。

---

### ⑤龙头（`s5`）

#### 容量中军元数据硬门

- 组装器必读 `build_capacity_manifest.py` 生成的 `capacity-health-v1` sidecar（默认 `<tmp>/capacity_<R>.json`），逐 `ts_code` 核对名称、方向、`tier`、全市场排名、方向排名、Top50 天数与成交额。
- `section#s5` 无条件三选一且全页唯一：非空 `table[data-capacity-health="v1"]`（含 `data-as-of`、`data-source-status="complete"`、`data-universe-count`、`data-rank-source="daily.amount"`，每行带 `data-code / data-direction / data-tier / data-market-rank / data-direction-rank / data-top50-days`，重算 `core: ≤30 ∧ ≤2`、`candidate: 31..50 ∧ ≤2`）、`none`（`[事实] 本日无可确认容量中军`）或 `missing-data`（`[事实] 容量排名数据不完整，本日无法判定`，并入 `ops`）。普通趋势池/辨识度表禁带此属性，禁用「旧池中军」。

#### 历史新高结构硬门

- 组装器必读 `build_new_high_structure_manifest.py` 生成的 `rolling-new-high-structure-v1` sidecar（默认 `<tmp>/new_high_<R>.json`，251 开放日覆盖均 ≥90%）。
- 默认可见唯一 `p[data-new-high-structure="verdict"]`；折叠证据三选一：`table[data-new-high-structure="v1"]`（带 `data-as-of`、`data-prev-as-of`、`data-market-count ≥ 4000`、`data-basis="rolling-adjusted-high"` 与 6 组非负计数且满足 `60 ≥ 120 ≥ 250`，对账行业 Top3/CR3、名单延续率与最多 5 代表票）、`none`（`[事实] 本日无符合 60/120/250 日滚动新高口径的个股`）或 `missing-data`（`[事实] 滚动新高结构数据不完整，本日无法判定`，并入 `ops`）。

#### 趋势主升研究证据与龙头模板

- **`data-trend-review-evidence="<F>"`**（组装器自动注入，chunk 禁手写）：只读 `data/reports/trend-leader/<F>.review.json` 并校验同日 Markdown SHA256，展示放量后回踩、涨停回撤证据与最多 12 只股东户数/已披露业绩（缺/错日/SHA 失配分别标 `missing-data` / `source_failed` / `partial` 并入 `ops`）。
- **龙头接力模板**：组装器只读注入 5 项填空原文、思维导图与 `review_template_answers_<R>.html`（见 [template-content.md](template-content.md)）。

---

### ⑥节点（`s6`）与老师章节（`teachers`）

#### 未来七日事件窗硬门

- **宏观事件窗（`data-event-window`）**：正式 CLI 只读 `tracking/calendar_auto.yaml` 与 `trade_calendar` 更新 ⑥ 事件窗（不联网/写库）。默认可见唯一 `p[data-event-window="verdict"]`；折叠证据三选一（`table[data-event-window="v1"]` / `none` / `missing-data`），固定带 `data-window-start`（R+1）、`data-window-end`（R+7）、`data-as-of` 与 `data-source-status`。仅抓取日等于报告日且覆盖完整 7 自然日为 `complete`（跨日补抓保留历史 `missing-data` 并另附 `data-event-window-supplement`）；每日最多展示 3 条计划 + 其余计数，标北京时间与 `交易/休市` 状态。
- **股指期货交割提醒（`data-index-futures-delivery`）**：组装器经 `scripts/services/index_futures_delivery.py` 只读 `--trade-db` 的 SSE 日历自动注入（chunk 禁手写），覆盖 IF/IH/IC/IM 到期月第三个星期五顺延规则；交割前 5 交易日至当日用 `v1` 并在速览短引，其余用 `none`，日历缺口用 `missing-data` 入 `ops`；日期标 `[判断]` 且 `data-date-basis="rule-derived"`、`data-notice-verified="false"`，不受宏观每日 3 条裁剪。
- **情绪高度节点联动（`data-emotion-node`）**：组装器由同日 `emotion-leader` JSON 的 `height_breakthrough` 自动注入（chunk 禁手写）：目标日非 ST 最高连板严格超此前 20 开放日最高值时用 `v1`（高度对比 `[事实]`、启动日标 `[判断] 情绪节点日候选`），未突破用 `none`，窗口或启动日缺口用 `missing-data`。三模块独立互不替代。

#### 老师核心锚点与指数关键点位（`teachers`）

- 第 9 路读原文、主会话准备 `teacher_anchors_<R>.html`；组装器核对所选库 `note_id`、归档日与引文后，在老师章节生成默认可见的按老师/按指数分组摘要（保留条件与待验证状态，不把分歧合为共识），两张完整表与来源原文默认折叠。详见 [teacher-anchors.md](teacher-anchors.md)。

---

### 内容预算与迭代要点

| 区域 | 非空白字符 | 表格 | 表格行 |
| --- | ---: | ---: | ---: |
| `tldr` | ≤ 500 | 计入正文 | 计入正文 |
| 默认可见正文 | 目标 ≤ 6,000；硬上限 10,500 | ≤ 12 | ≤ 80 |
| `details.evidence` 折叠层 | ≤ 40,000 | ≤ 60 | ≤ 400 |

- 超过任一硬上限时组装器指出责任章节并非零退出，不自动截断或机械搬迁。
- 逐节迭代后重跑校验；用户新增证据就地织入唯一归属章节再重建。
- 全程 `[事实]` / `[判断]` 分标；量能用镜像综指口径 `000001.SH + 399106.SZ` 自算；北向资金禁用。
