# AI 协作规范

先读[共享入口](../../AGENTS.md)。按任务核对[开发验证](../../.agents/rules/dev-workflow.md)、[阶段计划](../../.agents/rules/implementation-plan.md)、[独立审查](../../.agents/rules/post-dev-review.md)与[同步检查](../../.agents/rules/skills-sync.md)。各项规则仅在对应文件维护。客户端差异见 [CLAUDE.md](../../CLAUDE.md)。

业务技能在 `.agents/skills/` 维护，按[依赖索引](../../.agents/skills/INDEX.md)查对应 CLI 或 API。方案、计划和接口说明按[输出格式](../../.agents/rules/solution-format.md)和[模板](../../docs/templates/)组织。

## Agent 入口与协作语义

系统区分 **人工入口** 与 **Agent 标准入口**：

- **人工入口**：Web / API / CLI 都可用
- **Agent 标准入口**：统一通过 CLI 写入
- **统一语义层**：CLI / API / Web 必须共享同一 service、同一默认值、同一校验与状态流转

当前及后续标准命令组：

- `scripts/project-python scripts/main.py db ...`
- `scripts/project-python scripts/main.py ingest ...`
- `scripts/project-python scripts/main.py plan ...`
- `scripts/project-python scripts/main.py knowledge ...`

当前已落地的最小闭环：

- `ingest run / run-interface / inspect / retry` 已接入真实 service，并会写 `ingest_runs`、`raw_interface_payloads`、`market_fact_snapshots`
- `plan draft / show-draft / confirm / diagnose / review` 已接入真实 service，并会写 `MarketObservation / TradeDraft / TradePlan / PlanReview`
- `knowledge add-note / list / draft-from-asset` 已接入真实 service：面向 `knowledge_assets`（**禁止**新建 `teacher_note` / `course_note`；API 422 / CLI validation_error），`draft-from-asset` 会生成 `knowledge_asset` observation 与 `TradeDraft`
- `knowledge draft-from-teacher-note` 与 `db add-note` 共用 `teacher_notes` 作为老师观点唯一事实源，生成 `MarketObservation(source_type=teacher_note)` 与 `TradeDraft`，不向 `knowledge_assets` 双写

约束：

- Agent 不允许直接写 SQLite、YAML 或手工拼接 JSON 文件，除非通过标准命令
- 所有 agent 写入命令必须显式带 `--input-by`
- Agent 可触发 `MarketObservation` / `TradeDraft`，但不得绕过确认直接写 `confirmed` 的 `TradePlan`
- **老师观点 `db add-note`（Agent）**：写入前必须先输出**结构化总结**（含 `title`、`core-view`、至少 2 条 `key-points`、**每次**提炼「跟踪个股」映射 `--stocks` 等，长文用 `--raw-content-file`/stdin 保留原文），经**用户明示确认**后再执行 CLI；**关注池**：默认只记笔记与候选输出，**仅当**用户对「是否入池」单独确认后，再使用 `--sync-watchlist-from-stocks` 或 `db watchlist-sync-from-note --note-id NOTE_ID --input-by USER`；细则见 [`.agents/skills/record-notes/SKILL.md`](../../.agents/skills/record-notes/SKILL.md) 与 [`references/ingestion-rules.md`](../../.agents/skills/record-notes/references/ingestion-rules.md)
- **`db holdings-add` / `db watchlist-add`（Agent）**：CLI 同时需要 `--code` 与 `--name`。若用户**只提供代码**或**只提供证券简称**，须先用 Provider（如 `get_stock_basic_batch` / `get_stock_basic_list`）查询补全并经用户确认，**禁止**编造；多候选时由用户选定唯一代码。细则见 [`.agents/skills/portfolio-manager/SKILL.md`](../../.agents/skills/portfolio-manager/SKILL.md) 中「证券代码与简称」。
- 变更后按同步规则核对受影响入口和索引，内容有变化才更新。
