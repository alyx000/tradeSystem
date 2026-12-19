---
name: repo-maintenance-workflows
description: 用于 tradeSystem 专项排障、跨模块只读巡检和 teacher_notes v40 受控迁移。排查 CLI、API、Web 行为不一致，命令签名、业务写入或调度异常。普通开发、常规审查、文档与索引同步无需加载本技能。
---

# 仓库维护

先按 [AGENTS.md](../../../AGENTS.md) 核对任务授权、执行入口和写入限制。诊断、对照和巡检默认只读。保留已有改动，不用真实写入、重跑任务或外发消息复现问题。

## 按问题选择入口

- 命令报错、不同入口结果不一致、保存或调度异常，按[维护检查清单](references/maintenance-checklist.md)追踪同一输入下的差异。仓库巡检另查清单中的三条业务流程。
- 老师库首次启用来源字段、v39 → v40 迁移或唯一索引修复，先读[受控迁移流程](references/teacher-notes-v40-migration.md)。只有明确授权后才能备份和迁移。
- 采集失败、接口健康或受限补采先用 [ingest-inspector](../ingest-inspector/SKILL.md)。资料分流先用 [knowledge-to-plan](../knowledge-to-plan/SKILL.md)，计划流转用 [plan-workbench](../plan-workbench/SKILL.md)。发现数据源、服务或状态流转缺陷再回到这里。
- 每日代码巡检按[只读检查说明](../../ai-workflow-audit.md)对照已核实的远端主线快照与运行目录。此项只报告，不改任务、不自动同步。原巡检授权内的其他代码缺陷仍按原流程处理。

## 结论与修复

列出复现条件、证据位置、影响和未核实项。用户已明确授权修复时，按范围修改并用隔离测试复验原问题和相关入口。报告验证结果及剩余风险，检查工作区和运行数据有无意外变化。

业务写入须走标准 CLI，显式传 `--input-by`。禁止直写 SQLite、YAML 或手拼业务 JSON，正式 `TradePlan` 须人工明确确认。

开发验证、开发后审查和索引同步分别按[开发流程](../../rules/dev-workflow.md)、[审查规则](../../rules/post-dev-review.md)和[同步规则](../../rules/skills-sync.md)执行。
