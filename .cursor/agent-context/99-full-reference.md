# AGENTS 拆分对照归档

本文件记录 `AGENTS.md` 拆分后的对照关系与保留策略，便于检索、对照与回滚。
日常协作优先从轻入口 `AGENTS.md` 开始，并按需加载 `00` 到 `30` 号主题文档。

## 对照关系

| 原 AGENTS 章节 | 新位置 |
|---------------|--------|
| 项目概述 / 核心交易体系 / 版面运用 | `00-core-trading-framework.md` |
| AI 协作规则 / Cursor Skills / Agent 入口与协作语义 | `10-agent-collaboration.md` |
| 领域分层 / 计划模型 / 数据存储 / 采集 / Web / 数据质量 | `20-architecture-and-data.md` |
| AI 辅助职责 / 推送 / 禁止事项 / 目录结构 / 修改规范 / 命令速查 | `30-runtime-and-ops.md` |

## 历史对照

用 `git log -- AGENTS.md CLAUDE.md .agents .cursor/agent-context` 查看变更，`git show <提交>:<路径>` 只读对照。历史示例和过期触发条件仅供核验，不直接拼接回当前入口。
