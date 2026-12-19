# 资料分流规则

## 路由总表

| 输入类型 | 事实源 | 写入入口 | 草稿入口 |
|---------|--------|---------|---------|
| 老师观点 | `teacher_notes` | `db add-note` / `POST /api/teacher-notes` | `knowledge draft-from-teacher-note` / `POST /api/knowledge/teacher-notes/{note_id}/draft` |
| 普通资料 | `knowledge_assets` | `knowledge add-note` / `POST /api/knowledge/assets` | `knowledge draft-from-asset` / `POST /api/knowledge/assets/{asset_id}/draft` |

## 明确禁止

- 不要用 `knowledge add-note` 写老师观点。
- 不要新建 `asset_type=teacher_note` 或 `asset_type=course_note`。
- 不要把草稿直接升级成正式 `TradePlan`。

## 常见判断

### 属于老师观点

- 明确来自某位老师、直播、复盘、语音整理
- 内容是结构化主观看法、节奏判断、交易观察

已有观点按笔记 ID 核对作者、事实日和内容。新增观点先走 [record-notes](../../record-notes/SKILL.md)，结构化总结经用户确认并回读成功后再引用。录入授权不包含生成草稿、同步关注池或确认计划。

### 属于普通资料

- 新闻、公告、课程摘要、人工资料整理
- 更偏事实、主题、事件、材料

先用 `knowledge list --keyword 关键词 --json` 核对已有资料。新资料类型限 `news_note` 或 `manual_note`。当前 `knowledge add-note` 不支持仓库写入要求的 `--input-by`，缺少已存资料时说明限制并保留对话整理稿，不绕过审计写入。

## 遗留数据说明

- 遗留 `knowledge_assets.asset_type=teacher_note` 不应继续用于 `draft-from-asset`
- 遗留 `course_note` 可继续被读取，但不应再新建

## 按来源生成草稿

来源有歧义时先核实。用户要求生成草稿时，按已核对的来源二选一，替换 ID、目标交易日和请求者。两条命令都会写入观察与草稿，不能用于只读提炼。

```bash
scripts/project-python scripts/main.py knowledge draft-from-asset --asset-id 资料ID --date 目标交易日 --input-by USER --json
scripts/project-python scripts/main.py knowledge draft-from-teacher-note --note-id 笔记ID --date 目标交易日 --input-by USER --json
```

检查 `observation` 的来源类型及引用 ID、`draft` 的交易日和观察关联，再按[工作台](../../plan-workbench/SKILL.md)回读草稿。失败时先核对来源和已写入对象，避免重复生成。
