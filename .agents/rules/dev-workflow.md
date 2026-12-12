---
description: 开发工作流规范：每次开发须含单元测试与验证，通过后才算完成
alwaysApply: true
---

# 开发工作流规范

每次开发任务必须遵循以下流程，**验证测试通过后才算开发完成**。

## 单元测试覆盖（强制）

除纯配置/文案类改动外，**每次开发任务须配套完善的单元测试**：

- **范围**：本次改动涉及的纯函数、采集/生成逻辑、工具函数（如 `utils/`）、Registry 降级行为等，用 **mock 隔离外网与密钥**，避免依赖真实 Tushare/AkShare/推送。
- **位置**：优先放在 [`scripts/tests/`](scripts/tests/)（与现有 `test_sector_rhythm.py` 一致）；与仓库根集成的可放在 [`tests/`](tests/)。[`scripts/tests/conftest.py`](scripts/tests/conftest.py) 已排除 `test_pushers.py`（手动联调脚本，请直接 `scripts/project-python scripts/tests/test_pushers.py`）。
- **交付**：新增或修改的测试须与业务代码在同一 PR/提交周期内完成；**不得**只用手跑 `main.py` 代替单测。
- **执行**：开发完成后运行 `scripts/project-python -m pytest scripts/tests/ -v`（**可从仓库根目录执行**；`scripts/tests/conftest.py` 已注入 `scripts/` 到 `sys.path`），并视改动运行根目录 [`tests/`](tests/) 下用例；**全部通过**才算完成。

## 必须执行的三阶段

### 1. 开发前：设计验证方案

若已输出**实施计划**（见 [`implementation-plan.md`](implementation-plan.md)），计划中须已包含与本节一致的验证命令与完成标准；未单独写计划时，仍须在本任务中明确验证方式。

在开始写代码之前，明确说明将用什么方式验证本次改动：
- 运行哪个命令（**含**将新增/更新的 pytest 用例路径）
- 期望看到什么输出
- 哪些 Warning/Error 是不可接受的

### 2. 开发中：按计划实现
- 完成所有代码改动
- **同步编写或更新单元测试**（见上文「单元测试覆盖」）
- 运行 `ReadLints` 检查 lint 错误，有则修复

### 3. 开发后：执行验证并报告结果
- 运行之前设计的验证命令（**含 pytest**）
- 逐项对照期望输出汇报：✅ 通过 / ❌ 失败
- 失败项必须修复后重新验证，直到全部通过
- **检查文档是否需要同步更新**（见下方「文档同步原则」）
- 最终向用户呈现验证报告

优先使用仓库统一入口：

- 全量检查：`make check`
- 前端检查：`make check-web`
- 后端检查：`make check-scripts`

只有在需要更细粒度定位时，才退回单独的 `pytest` / `npm` / `uvicorn` 原生命令。

## 文档同步原则（每次变更后必查）

每次完成代码改动后，逐一确认以下三个文档是否需要更新：

| 文档 | 需要更新的典型场景 |
|------|-----------------|
| `AGENTS.md` | 新增/变更了 AI Agent 可调用的命令、接口、工作流程、目录结构 |
| `CLAUDE.md` | 新增/变更了整体架构、数据存储方式、AI 协作规范、项目目录结构 |
| `README.md` | 新增/变更了安装步骤、启动命令、目录结构、对外可见的功能说明 |

**判断标准**：如果一个新用户或新 Agent 只读该文档，能否准确了解当前系统的行为？若不能，则需要更新。

**不需要更新的情况**：纯内部重构（函数改名、性能优化）、测试代码、不影响外部接口的变更。

## 此项目的验证命令参考

| 改动范围 | 验证命令 |
|----------|----------|
| 任意逻辑改动（默认） | 仓库根目录：`make check`；如仅后端改动可用 `make check-scripts` |
| 盘前流程 | `make check-scripts` **+** `make pre DATE=<近期交易日>` |
| 盘后流程 | `make check-scripts` **+** `make post DATE=<近期交易日>` |
| provider 新方法 | pytest（mock 数据源）**+** 可选：临时脚本真机抽检 |
| 报告生成器 | pytest 断言 Markdown/YAML 片段 **+** 可选：`ReportGenerator().generate_pre_market(...)` mock 调用 |

## 验证报告格式（每次必须输出）

```
验证结果：
- [✅/❌] 单元测试：pytest …（通过用例数 / 失败说明）
- [✅/❌] 功能A：<实际输出摘要>
- [✅/❌] 功能B：<实际输出摘要>
- 遗留问题：<已知限制，如数据源不支持某字段>
```
