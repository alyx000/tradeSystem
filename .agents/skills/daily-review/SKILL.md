---
name: daily-review
description: 每日八步复盘、正式本地 HTML 与周度综合复盘，支持表单预填和三位一体评分。
---

# 每日复盘（八步复盘法）

## 先选交付方式

- **每日正式复盘及修订默认交付本地 HTML**。按[复盘口径](../../topics/review.md)核实事实日，生成前完整读取[正式复盘证据](references/report-evidence.md)、[九路复盘流程](references/multi-agent-review.md)、[组装与验收](references/html-report-template/README.md)和[图形规范](references/html-report-template/visuals.md)。先给结论、股票与数字，缺口简述，长证据折叠。保留 15 个图形面板，不恢复封板时间轴、板块核心联动或独立板块广度图。不自动写表单、计划或发布 Sites（仅明确要求时见 [Sites 按需发布](references/sites-delivery.md)）。
- ⓪回收严格前一开放日锚点，②③⑤跟踪固定对象，⑧明确次日验证条件。①含[增量资金推断](references/incremental-capital.md)与[指数分析](references/index-analysis.md)，②按[题材反馈](references/theme-feedback-display.md)使用同一批前日样本，③列[连续跌停股票](references/consecutive-limit-down.md)，④保留近 20 个开放日低价股趋势（缺口断线），老师原话和判断分列见[老师锚点](references/html-report-template/teacher-anchors.md)。
- 单独的[手写短线复盘与盘前预案](../review-and-plan/SKILL.md)按该技能确认具体版本后归档。引用已归档手写稿按[跨日闭环](references/handwritten-review.md)。周度综合复盘按[周报](references/weekly-review.md)，两日与每周交易账本另按[账户专题](../../topics/accounts.md)。
- 仅要求表单预填、分步讨论或评分时，按下文单 Agent 工作台流程执行。只读查询不触发采集、评分、归档、推送或写库；Agent 业务写入只走标准 CLI 并显式带 `--input-by`，复盘表单正文保存由用户在 Web 复盘工作台提交。

## 使用场景

当用户说「开始今天的复盘」「帮我复盘」「打开复盘工作台」「看一下今天的复盘预填充」「做三位一体因子评分 / 看 20 日影子指标」时激活本技能。

## 优先入口

优先使用仓库根目录：

```bash
make review-open DATE=YYYY-MM-DD
make review-prefill DATE=YYYY-MM-DD
make notes-search KEYWORD=主线 FROM=YYYY-MM-DD TO=YYYY-MM-DD
make db-search KEYWORD=情绪 FROM=YYYY-MM-DD TO=YYYY-MM-DD
scripts/project-python scripts/main.py review factor-score --date YYYY-MM-DD --input-by USER [--json]
scripts/project-python scripts/main.py review factor-metrics [--days 20] [--json]
```

以下 API 供只读查询及开发对照；写接口供人工工作台使用，Agent 不绕过标准 CLI 直接提交：

- `GET /api/review/{date}/prefill` / `GET /api/review/{date}` / `PUT /api/review/{date}`
- `POST /api/review/{date}/to-draft`
- `POST /api/review-factors/{date}/score`
- `GET /api/review-factors/{date}/evaluation` / `PUT /api/review-factors/{date}/evaluation`
- `GET /api/review-factors/metrics?days=20`

## 核心流程（单 Agent 工作台）

1. 先确认复盘日期。
2. 拉取预填充数据，先展示客观事实，再引导用户填写主观判断（分步话术见 [附录话术模板](references/eight-step-prompt-templates.md)）。
   - `projection_candidates.facts` 同时返回 `emotion_leader` / `capacity_leader`，兼容字段 `lead_stock` 默认跟随 `capacity_leader`；资金流源字段股仅作参考，不当成板块龙头结论。老师笔记自由文本 `sectors` 匹配不到已知板块时不直接升格。
   - 预填充返回 `cognitions_by_step`（按八步聚合的 `status=active` 底层认知，每步最多 5 条），用法见下文「认知联动」。
3. 输出第 0 节「前日对照判分」（见下文「前日对照判分」）：前日观察打分 vs 当日实际、前日老师方向性观点判分；不适用时写「本日不适用」，不静默省略。
4. 按八步复盘法汇总：
   - ① 大盘分析
   - ② 板块梳理（机构定价视角可引用 `scripts/project-python scripts/main.py research-digest trend` 的申万一级研报覆盖占比 `[事实]` 计数，解读标 `[判断]`。**定位=机构议程背景，禁止当短线方向先验引用**；`streak_up` 连续上行仅作机构关注度提升的中期观察信号 `[判断]`，数据不足时跳过）
   - ③ 情绪周期
   - ④ 风格化赚钱效应
   - ⑤ 龙头 / 最票识别：Agent 读取 `step5_leaders` + 历史最票 `leader_tracking` + 前 4 步上下文 + [最票方法论](../sector-projection-analysis/references/leader-identification.md) 输出结构化推荐并标 `[判断]`，由用户拍板。工作日 21:00 原任务按[就绪检查](../../../docs/daily-leaders-readiness.md)运行 `daily-leaders propose --push --wait-ready --input-by launchd` 生成精简确认稿（完整口径与备选隔离见 [stock-scanners.md](../market-tasks/references/stock-scanners.md#每日最票候选确认稿daily-leaders)）；用户确认后再由 Agent 执行 `scripts/project-python scripts/main.py daily-leaders confirm --date YYYY-MM-DD --input-by USER` 写入第 5 步并同步 `leader_tracking`。
   - ⑥ 节点判断
   - ⑦ 持仓检视
   - ⑧ 次日计划
5. 保存前先输出结构化复盘摘要供用户确认；复盘表单正文由用户在 Web 复盘工作台提交保存，标准 CLI 写入经用户确认并显式传 `--input-by` 后执行与回读。
6. 若处于三位一体 20 日影子期，保存后按下文标准 CLI 执行评分与专属人工确认；系统建议不能代替用户确认。
7. 需将复盘衔接至次日计划时，按[计划工作台](../plan-workbench/SKILL.md)运行 `plan draft --from-review` 并传 `--input-by`（只生成 observation / draft，不确认正式计划）；转换只读 `step1_market` 与 `step2_sectors`，忽略 `step8_plan` 及其兼容镜像，**不得把 factor 评分、确认或回验结果补进 `TradeDraft`**。

## 三位一体因子影子评分（20 个有效交易日）

这是复盘内的**影子观察层**，不是交易计划生成器：

1. **证据卡与血缘**：`factor-score` 从第 1～6 步与 `prefill` 生成四张固定证据卡：`market_node / sector_rhythm / style_regime / leader_signal`。`style_regime` 独立客观来源族为指数相对强弱、10/20/30cm 板型混合、已实现溢价；`leader_signal` 为剔除 ST 的连板梯队、晋级实现与前高标回验。`promotion_realization` 保证 `promotion.trade_date` 与评分日一致；`prior_core_feedback` 来源日必须等于 `trade_calendar` 严格上一开放日。日期血缘优先读显式 `popularity_provenance`（非法或错位直接拒绝，仅历史缺键时兼容 fallback 至同一 `style_factors.promotion.prev_date / trade_date`）。规则门、证据质量、封顶与总分由程序控制，不喂给 LLM；主观 context 不抬高客观门槛。
2. **双层 LLM 与降级**：第 1 层 LLM 给四因子相对重要度，程序重算选主因子；仅主因子成立且存在候选时传入第 2 层，对确定性排序中的最多 6 个 `candidate_tier=core` 板块评分（`watch/context` 不升格；Step 5 最票仅作 `[判断]` context）。每行引用至少一条正向证据与一个 T+1 check；分数仅表示相对重要度，**不是概率、胜率或买卖建议，不得进入 `TradeDraft` / `TradePlan`**。因子层失败不展示数字分，只允许规则降级或“不确定”；板块层失败保留已成立主因子并回退确定性 `core` 排序（`sector_failed` 可命中缓存，重跑须显式传 `--retry-of-run-id` 追加子 run）。
3. **人工三选一确认**：用户选择 `accepted`、`overridden`（必填 `override_reason`）或 `undetermined`。

```bash
scripts/project-python scripts/main.py review factor-score --date YYYY-MM-DD --input-by USER [--steps-file steps.json] [--no-llm] [--retry-of-run-id RUN_ID] [--json]
scripts/project-python scripts/main.py review factor-confirm --date YYYY-MM-DD --run-id RUN_ID --decision-file decision.json --input-by USER [--json]
```

- 不带 `--no-llm` 时必须显式配置非空 `LLM_MODEL`；`--no-llm` 只跑规则门并产出 `rule_only` 影子建议。
- `decision.json` 示例：`{"status":"accepted"}` / `{"status":"overridden","primary_factor":"style_regime","supporting_factors":["market_node"],"override_reason":"..."}` / `{"status":"undetermined","override_reason":"..."}`。
- **审计与一致性**：`factor-score` 与 `POST /api/review-factors/{date}/score` 均强制非空 `--input-by` / `input_by`（Web 传 `web`），缓存命中同样追加记录请求者，请求者不进入 cache key。评分、确认与回验仅接受完整日历开放日；确认时同事务重建证据摘要，不一致则拒绝；CLI `factor-confirm` 读取已保存复盘步骤。确认只写 `step8_plan.factor_decision` 并镜像 `key_factor / secondary_factors`；后续改写第 1～6 步须同步清除旧决定及兼容镜像。

### 严格 T+1 与 20 日指标

- 来源日与回验日均须为完整日历开放日，且回验日必须是来源日的**严格下一交易日**。程序按主因子对比来源证据快照与次日客观事实（不可比返回 `missing_data`），人工再确认 `hit / partial / miss / missing_data / not_applicable`。

```bash
scripts/project-python scripts/main.py review factor-evaluate --date T_PLUS_1 --source-date SOURCE_DATE [--run-id RUN_ID] --outcome hit|partial|miss|missing_data|not_applicable --input-by USER [--note TEXT] [--json]
scripts/project-python scripts/main.py review factor-metrics [--days 20] [--json]
```

- 20 日影子指标仅统计开放日；存在 retry 时优先采用人工决定引用的 canonical run，无确认时取最新可缓存有效 run。Web/API 因子人工确认走 `PUT /api/review/{date}` 的 `step8_plan.factor_decision`（须带 `score_run_id / status / input_by`）。

## 复盘工作台字段契约（供表单整理与 API 对照）

复盘工作台为结构化表单，整理与人工保存按页面字段组织：

- `step1_market.notes`（开头放第 0 节「前日验证」段）
- `step2_sectors.selection_summary / projections / next_day_focus / notes`
- `step3_emotion.phase / transition.reason / notes`
- `step4_style.preference / effects / notes`
- `step5_leaders.top_leaders / transition / notes`
- `step6_nodes.market_node / sector_node / style_node / overall`
- `step7_positions.positions[].action_plan`（建仓周期复盘可另调 `db thesis-review --id N --executed-as-planned {0,1,2} --input-by USER`）
- `step8_plan.key_factor / watch_directions / risks / discipline / summary`
- `step8_plan.factor_decision`（`score_run_id / status / primary_factor / supporting_factors / override_reason / confirmed_at / input_by`）

`PUT /api/review/{date}` 对摘要式字段仅作轻量兜底；`step5_leaders` 代码后缀非法或与显式 `stock_code` 冲突时返回 422 并同事务回滚。

## 前日对照判分（T-1 验证）

每次复盘在进入八步前产出第 0 节「前日对照判分」，保存时并入 `step1_market.notes` 开头（不适用时显式写「本日不适用」）：

- **0a. 前日观察打分 vs 当日实际**：若存在 `data/reports/观察股打分_<T-1>.md` 或 T-1 观察优先级排序，用当日真实行情（只读）对照高/中/低分组平均涨跌与各维度方向一致性，标出反向失效维度。结论标 `[判断]`；单日反向不否定框架，同一维度连续 ≥3 个交易日同向失效才升级修订。
- **0b. 老师观点判分**：提取 T-1 `teacher_notes` 中次日可验证的方向性观点（中长线标 `pending`），用当日事实逐条判 `✓ 命中 / ✗ 落空 / ◐ 部分 / pending` 并记录当日市况标签。原文标「老师观点」，判分结论标 `[判断]`。
- **边界**：只对照「观点 vs 事实」，不评价老师个人、不推导跟随/回避建议；可复用模式切到 [`cognition-evolution`](../cognition-evolution/SKILL.md)，本技能不写认知库。

## 认知联动（`cognitions_by_step`）

`GET /api/review/{date}/prefill` 返回按八步聚合的 `status=active` 底层认知快照（每步最多 5 条，按 `confidence DESC, instance_count DESC, updated_at DESC, cognition_id ASC` 排序）。

- 进入每步之前先扫 `cognitions_by_step.<step_key>`：非空时用 1–2 句自然语言挂到当前步骤引导中；与当日事实冲突时显式指出并询问用户；为空时不编造也不绕行查全集。
- **步骤 → category 映射**（对齐后端 `_STEP_CATEGORY_MAP`）：
  - `step1_market`: `structure`, `macro`, `cycle`
  - `step2_sectors`: `structure`, `signal`
  - `step3_emotion`: `sentiment`
  - `step4_style`: `structure`, `signal`
  - `step5_leaders`: `execution`
  - `step6_nodes`: `cycle`, `position`
  - `step7_positions`: `sizing`, `position`, `execution`, `fundamental`
  - `step8_plan`: `execution`, `synthesis`, `valuation`
- **边界（引用 ≠ 验证）**：复盘对话中禁止调用 `knowledge instance-add / validate / cognition-refine` 等认知写操作，相关需求切到 [`cognition-evolution`](../cognition-evolution/SKILL.md)。

## 禁止事项

- 不要替用户臆造主观判断，不要把 `[判断]` 写成 `[事实]`。
- 不要绕过标准 CLI 直接调用 `PUT /api/review/{date}` 写库，不要在用户未确认前执行任何 CLI 写入，不要把复盘工作台误当成 `TradePlan` 确认流程。
- 不要把 factor 系统建议自动视为用户决定，不得把 factor 评分/确认/回验写入 `TradeDraft` / `TradePlan` 或交易池。
- 不要在用户否定最票推荐后反复质疑——以用户拍板为准。
- 不要在复盘对话中写认知库，也不要把 `cognitions_by_step` 认知内容当成客观事实。

## 最小验证

- 工作台模式：`make review-prefill DATE=YYYY-MM-DD` 返回数据；人工保存后回读 `GET /api/review/{date}` 并抽查 `/review/{date}` 页面可见性（若提示本地草稿冲突先向用户确认）。
- HTML 模式：按 [multi-agent-review.md](references/multi-agent-review.md)、[html-report-template/README.md](references/html-report-template/README.md) 与 [visuals.md](references/html-report-template/visuals.md) 完成结构、sidecar、15 面板与浏览器验收。
- 数据缺失时保留证据并切到 [`ingest-inspector`](../ingest-inspector/SKILL.md) 排查，不借生成复盘补跑。

## 切换条件

- 缺少当日行情或盘后数据 → [`market-tasks`](../market-tasks/SKILL.md) 或 [`ingest-inspector`](../ingest-inspector/SKILL.md)
- 生成或确认次日计划 → [`plan-workbench`](../plan-workbench/SKILL.md)
- 先录入老师观点 → [`record-notes`](../record-notes/SKILL.md)
- 新增 / 验证 / 修订认知 → [`cognition-evolution`](../cognition-evolution/SKILL.md)
- API / Web / CLI 语义漂移或保存异常 → [`repo-maintenance-workflows`](../repo-maintenance-workflows/SKILL.md)

## 结果汇报格式

1. 已读取 / 已保存（或已生成 HTML）的对象与日期
2. 客观事实摘要与用户主观结论
3. 验证结果（含缺口与覆盖状态）
4. 剩余风险或待补充项
