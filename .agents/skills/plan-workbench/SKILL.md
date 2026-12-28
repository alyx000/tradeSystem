---
name: plan-workbench
description: 从新闻、课程摘要、老师笔记或已保存复盘提炼观察、生成交易计划草稿，查看草稿、确认正式计划、诊断条件或回写计划复盘。仅录入老师观点时用 record-notes。
metadata:
  version: "0.4"
---

# 交易计划工作台

先区分提炼线索、生成草稿、确认计划和回写结果。只讨论线索时在对话中整理，不落库。打开工作台用 `make knowledge-open` 或 `make plan-open DATE=YYYY-MM-DD`。

## 选择草稿来源

从仓库根目录运行 `scripts/project-python scripts/main.py`，下表列出后续参数。写入时显式传实际请求者。除复盘来源外，`--date` 使用目标交易日。

| 输入 | 处理方式 |
| --- | --- |
| 新闻、公告、课程摘要、老师笔记 | 先读[资料转草稿](../knowledge-to-plan/SKILL.md)和[资料分流规则](../knowledge-to-plan/references/source-routing.md)，按 `asset_id` 或 `note_id` 选择草稿命令。新老师观点先走 [record-notes](../record-notes/SKILL.md) 确认录入。 |
| 已保存的复盘 | `plan draft --from-review --date 复盘日 --trade-date 目标交易日 --input-by USER --json`。复盘缺失时报告缺口。 |
| 手动创建最小草稿 | `plan draft --date 目标交易日 --input-by USER --json`。只在明确需要空白起点时用，不能替代缺失来源。 |

以上生成命令会同时写入 `MarketObservation` 和 `TradeDraft`。核对返回状态、来源、观察 ID 和草稿 ID，再用 `plan show-draft --draft-id 草稿ID --json` 回读。按日查询用 `plan show-draft --date 目标交易日 --json`。只要求草稿时到此为止。

## 确认、诊断与回写

人工 Web 保存和确认时将展示版本的 `draft_version` 作为 `expected_version` 交给 API，冲突返回 409。未传版本的旧调用无法识别展示后发生的改动。Agent 只用下列 CLI 流程。

1. **确认**。展示草稿 ID、目标日、观察对象、理由、触发与失效条件。仅将已确认的客观条件列入 `fact_checks`，主观判断留在 `judgement_checks`。同日已有正式计划会被退回草稿状态，须说明替换影响。保留展示时回读的 `draft_version`。用户明确确认该版本后才执行 `plan confirm --draft-id 草稿ID --date 目标交易日 --expected-version 已核对的版本 --input-by USER --json`。版本或交易日不符返回 `conflict` 时停止，重新展示变更并等用户确认，不得换用新版本自动重试。大盘偏向仅支持主升、震荡、分歧、退潮、混沌。遇到该字段的 `validation_error` 应告知用户核对原草稿，不替用户选择或改写。成功后回读并核对计划 ID、日期、来源草稿和 `confirmed` 状态。
2. **诊断**。用 `plan diagnose --plan-id 计划ID --date 目标交易日 --json` 核对事实快照和检查结果。证据不足保留 `missing_data`，采集异常转 [ingest-inspector](../ingest-inspector/SKILL.md)。
3. **回写**。`plan review --plan-id 计划ID --date 目标交易日 --input-by USER --json` 会写入摘要“待补充”并把计划标为 `reviewed`。仅在用户明确要求这种占位回写时执行，核对返回的 `PlanReview` 和计划状态。需要写入实际结果时说明 CLI 限制，不能把占位记录当成完整复盘。

汇报实际动作、来源和日期、回读结果、未决条件与待确认项。遇到 CLI、API 或工作台语义不一致时转 [仓库维护](../repo-maintenance-workflows/SKILL.md)，不手改数据库或计划 JSON。
