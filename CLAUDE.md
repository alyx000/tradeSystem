# 交易系统 · Claude 协作入口

@AGENTS.md

先完整读取[共享入口](AGENTS.md)，再按其中的任务索引加载对应技能、基础文档和专题。若客户端没有展开上面的导入，执行前手动读取同目录的 `AGENTS.md`。共享入口的红线、确认要求、补采时窗与推送限制同样适用于 Claude。

> **Rules 激活差**：Cursor 通过 `alwaysApply` / `globs` 自动注入；Claude Code 不解析这两个字段，全量加载 `.claude/rules/*.md`。`skills-sync.md` 在 Cursor 仅命中 `globs` 时触发，在 Claude Code 视为常驻提示。

修改共享规则时只更新共享入口或对应专题。Claude 专属的加载差异保留在这里。
