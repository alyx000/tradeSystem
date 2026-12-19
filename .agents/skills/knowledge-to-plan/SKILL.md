---
name: knowledge-to-plan
description: 核实课程笔记、老师观点、新闻或资料的来源，经授权生成观察与计划草稿。
---

# 资料转计划草稿

1. 只要求提炼线索时在对话中整理。确认要生成草稿后，按[来源分流](references/source-routing.md)核对资料、交易日和已有记录。
2. 原始老师观点使用 `teacher_notes`，新增时先按 [record-notes](../record-notes/SKILL.md) 展示总结并取得确认。普通资料查 `knowledge_assets`。不要双写，不创建 `teacher_note` 或 `course_note` 类型的普通资产。
3. 从仓库根目录用 `scripts/project-python scripts/main.py`，按来源选择 `knowledge draft-from-asset` 或 `knowledge draft-from-teacher-note`，显式带 `--input-by`。当入口不支持审计时保留对话整理稿，不绕过写入要求。
4. 回读 `MarketObservation` 的来源与 `TradeDraft` 的 ID、日期和关联关系，说明未核实项。出错先查是否已部分写入。跨入口差异转[仓库维护](../repo-maintenance-workflows/SKILL.md)。

生成草稿不等于确认、入池或回写。用户明确要求后才按[计划工作台](../plan-workbench/SKILL.md)处理，正式计划须逐版人工确认。
