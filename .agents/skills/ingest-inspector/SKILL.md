---
name: ingest-inspector
description: 查看接口注册表、运行采集阶段任务、检查失败项和原始事实层状态
version: "0.2"
---

# Skill: 采集诊断与检查

## 使用场景

当用户说：

- 「看一下今天采集哪里失败了」
- 「跑一下 post_core」
- 「单独跑 block_trade」
- 「看看接口注册表」
- 「重试失败的采集」
- 「把卡住的 running 记录收掉」

时激活此 skill。

## 运行健康与受限补采

查询 08:45 盘前健康检查或 23:20 原任务收尾的运行质量，先看[当天本机报告和回执](../../../docs/operations-health.md#盘前与收尾检查)。两次检查只读，缺证据不代跑，不触发补采或发送。

20:40 原任务严格按[协作入口](../../../AGENTS.md#既有自动化交接)和[运行健康](../../../docs/operations-health.md)操作。仅在已核实原批次、开放日、时窗及无并发后，先只读核对，再按授权统一补采一次并回读。不得整批补跑、再次逐项重试、全局重试或推送。

## 优先入口

先只读诊断，按需选一条。

```bash
make ingest-list
make ingest-inspect DATE=YYYY-MM-DD
make ingest-health DATE=YYYY-MM-DD DAYS=7
scripts/project-python scripts/main.py ingest inspect --date YYYY-MM-DD --stage post_extended --interface margin
scripts/project-python scripts/main.py ingest health --date YYYY-MM-DD --days 7 --stage post_extended
```

人工在网页执行单项、阶段或批量重试时，会按需初始化已配置的数据源并真实请求。没有可用配置时返回 503，日期无效返回 422。查看记录或重试摘要不会触发取数。Agent 仍只使用获准的标准 CLI。

独立手工执行需明确授权并核对接口、时窗和并发，不能替代上述定时校验。示例中的 `USER` 替换为实际请求者。

```bash
scripts/project-python scripts/main.py ingest run --stage post_core --date YYYY-MM-DD --input-by USER
scripts/project-python scripts/main.py ingest run-interface --name block_trade --date YYYY-MM-DD --input-by USER
```

`ingest retry` 与 `ingest reconcile` 当前缺少 `--input-by`。Agent 只报告失败记录或陈旧 `running` 的核对结果，不通过 Make 或其他入口绕过审计。

## 核心流程

1. 先用 `inspect` / `health` 确认失败范围、stage、interface 和时间窗口。
2. 再核对是否有已授权、可审计的定向处理入口。
3. 执行后回看 `inspect` / `runs` / `errors`，确认状态变化。 重试摘要保留未解决错误。批量重试仅选择能对应原失败批次、有效业务日和当前阶段的组。单日接口重试须核对回包日期，两融汇总区分请求日与实际披露日。空回包、部分结果、错日或重试期间新增的失败不能算作已恢复。
4. 若问题指向 provider、service 或状态流转缺陷，再切到仓库维护工作流。

## 禁止事项

- 不要直接写 SQLite 修复采集状态。
- 不要把未实现接口伪装为成功。
- 不要跳过 `inspect` 就直接大范围补跑。
- 不要把业务层计划诊断问题误当成采集成功与否。

## 最小验证

- `make ingest-inspect DATE=YYYY-MM-DD` 能返回期望 stage / interface 状态。
- 补跑后，`make ingest-health` 或 `scripts/project-python scripts/main.py ingest inspect ... --json` 能看到状态更新。
- 若执行了 `reconcile`，确认陈旧 `running` 已被处理。

## 切换条件

- 若问题已变成 CLI / API / service 漂移，切到 [`repo-maintenance-workflows/SKILL.md`](../repo-maintenance-workflows/SKILL.md)。
- 若采集失败进一步影响 `plan diagnose`，切到 [`plan-workbench/SKILL.md`](../plan-workbench/SKILL.md)。
- 若用户其实要跑盘前 / 盘后整套日报流程，切到 [`market-tasks/SKILL.md`](../market-tasks/SKILL.md)。

## 结果汇报格式

1. 已检查 / 已执行的 ingest 动作
2. 关键接口、stage 与状态摘要
3. 验证结果
4. 剩余失败项或后续建议
