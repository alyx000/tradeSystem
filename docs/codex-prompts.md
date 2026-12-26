# tradeSystem Codex 提示词

只需一句话时用[快捷提示词](../PROMPTS.md)，查命令和审查规则用[速查表](../AGENTS-CODEX-QUICKREF.md)。这里按任务给出可复制的模板，替换尖括号中的内容即可。

## 选择模板

| 现在要做什么 | 从哪里开始 |
| --- | --- |
| 已有报错或可复现的问题 | [定位并修复](#定位并修复) |
| 判断一组改动能否合入 | [只读审查](#只读审查) |
| 核对计划、资料、采集或多入口行为 | [专项案例](#专项案例) |
| 同类问题出现多次，或需要补测试、同步文档 | [批量修复与验证](#批量修复与验证) |
| 定期排查风险，暂不修改 | [每日固定巡检](#每日固定巡检) |

## 通用母版

```text
先读 AGENTS.md，从 <实际入口> 跟到处理数据和状态的服务。
目标是 <预期行为>，当前能用 <步骤或样例> 复现 <现象>。
只改 <允许的文件或目录>，保持 <兼容要求和禁止改动的内容>。
用 <测试命令> 核验 <成功条件和失败边界>。
最后说明根因、改动范围、实际验证结果和未覆盖的风险。
```

执行边界以 [AGENTS.md](../AGENTS.md) 为准。主命令从仓库根目录用 `scripts/project-python scripts/main.py` 启动。Agent 写业务数据走标准 CLI，显式带 `--input-by` 和真实请求者。禁止直写 SQLite、YAML 或手拼业务 JSON。修复代码的授权不延伸到业务数据、计划确认、补跑或推送。

## 定位并修复

```text
先读 AGENTS.md，在 <范围> 复现 <问题>。沿入口、服务和状态变化找出首次偏离预期的位置。
补一个能暴露问题的用例，再做最小修复。验证原场景和相邻正常路径，报告根因、改动与剩余风险。
```

## 只读审查

```text
只读审查 <提交或文件范围>，排除无关的工作区改动。
检查人工确认是否可绕过、事实与判断是否混用、不同入口是否一致，以及双写、回填和失败处理是否会损坏数据。
按严重程度列出文件、行号、触发条件、实际影响及缺少的测试。无确定问题时也写明覆盖范围和未验证项。
```

开发后的审查时机与方式见[审查规则](../.agents/rules/post-dev-review.md)。

## 专项案例

以下模板默认只读。需要修复时，附上允许修改的文件、兼容要求和验收用例。

### 计划确认与诊断

```text
只读核对 MarketObservation → TradeDraft → TradePlan → PlanReview。
检查 plan confirm 和普通编辑入口能否绕过人工确认写入 confirmed，核对 fact_checks 与 judgement_checks 是否分开处理。
用隔离样例检查 plan diagnose 在快照齐全、允许的补充来源可用、证据仍不足三种情况下的结果。
缺证据应保留 missing_data，不支持的检查项标为 unsupported。不要写入真实计划。
```

### 资料分流与跨入口对齐

```text
只读对照 CLI、API 和 Web，追踪 knowledge add-note、draft-from-asset、draft-from-teacher-note 的实际服务调用。
检查普通资料进入 knowledge_assets、老师观点经 db add-note 进入 teacher_notes，生成观察和草稿时保留各自来源。
用相同输入比较默认值、参数校验、错误和状态流转，重点查错写、重复写入及 Web 兼容风险。
```

### 采集与双写

```text
只读追踪 ingest run、run-interface、inspect、retry 对 <接口和事实日> 的处理。
用 run_id 关联 ingest_runs 和 ingest_errors，按接口和日期核对 raw_interface_payloads、适用的 market_fact_snapshots 和归档。
检查 inspect 能否解释空结果、部分完成、来源失败、降级和重试状态。列出证据缺口，不重跑采集。
```

## 批量修复与验证

### 写入审计

```text
先列出 <范围> 中 db、ingest、plan、knowledge 各写入入口如何接收并透传 --input-by。
只修复 <已授权的问题类型>，沿服务查到实际审计字段。用临时库验证请求者、目标表和状态，检查只读入口仍可用。
逐类说明兼容性影响、测试结果和未覆盖的入口。
```

### 补测试

```text
沿用现有测试风格，为 <功能> 补正常路径和 <最可能回归的边界> 的用例。
隔离外部数据源、数据库和消息发送。断言关键输出或状态，说明用例能捕获什么错误、还有哪些未覆盖。
```

### 文档与索引同步

```text
按 AGENTS.md 和 .agents/rules/skills-sync.md 检查 <本次改动>。
核对 Make 目标与 docs/commands.md、docs/commands.json，缺漏时用 make commands-doc 生成并运行 make commands-check。
涉及 scripts/main.py、scripts/api/routes/*.py 或 .agents/skills/**/*.md 时，同步更新 .agents/skills/INDEX.md 和 .agents/rules/skills-sync.md。
分别报告代码、文档与索引变动，附上实际校验结果。
```

按[同步规则](../.agents/rules/skills-sync.md)在仓库根目录验证命令、技能入口和链接。业务逻辑变更还需运行对应模块测试。

```sh
make commands-check
scripts/project-python -B -m pytest -q scripts/tests/test_cli_smoke.py scripts/tests/test_agent_symlinks.py
git diff --check
```

## 每日固定巡检

```text
按 AGENTS.md 只读巡检 <主题或最近改动>。从实际入口追踪 plan、knowledge、ingest，检查跨入口一致性、
人工确认、--input-by、缺失数据、双写、测试和文档索引。区分确定问题、待核风险、可机械修复项与未检查范围。
只列证据和建议，不改文件、不写业务数据、不补跑、不推送。
```

要核对公募归档、调度时钟、MCP 配置或自动化里的解释器写法，使用[离线巡检](../.agents/ai-workflow-audit.md)。逐项查看状态，不能根据总退出码重跑业务任务。

```sh
scripts/project-python -B scripts/check_ai_workflows.py
```
