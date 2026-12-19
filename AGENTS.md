# 交易系统 · AI 协作入口

## 先读结论

1. 这是一个 A股/港股短线交易分析系统，AI 负责复盘、分析、整理与执行辅助，**不替代交易决策**。
2. Agent 写入统一走 CLI 标准入口，**禁止直接写 SQLite、YAML 或手工拼 JSON**。
3. 所有写入命令必须显式带 `--input-by`；`review factor-score` 也必须记录评分请求者，但该审计字段不参与 cache key。Agent **不得绕过确认直接写 `confirmed` 的 `TradePlan`**。
4. 所有 AI 输出使用简体中文；涉及技术方案、执行计划、业务逻辑解析时，默认遵循 `.agents/rules/solution-format.md`。
5. 修改 `scripts/main.py`、`scripts/api/routes/*.py`、`.agents/skills/**/*.md` 后，必须同步更新 `.agents/skills/INDEX.md` 与 `.agents/rules/skills-sync.md`。

## 红线

- 不做具体买卖建议
- 不预测具体价格目标
- 不在没有数据支撑时做主观判断
- 不将 `[判断]` 伪装成 `[事实]`
- 不替代用户的“看得懂”判断

按事实日核对交易日历、样本和来源。缺失、未计算、`partial`、`source_failed`、`skipped` 分开说明，不补零，不跨缺口推断。区分原交易日、观察日与实际取得时间。

## 标准写入语义

系统区分 **人工入口** 与 **Agent 标准入口**：

- **人工入口**：Web / API / CLI 都可用
- **Agent 标准入口**：统一通过 CLI 写入
- **统一语义层**：CLI / API / Web 必须共享同一 service、同一默认值、同一校验与状态流转

涉及 `teacher_notes` v40 首次迁移，先读[停写、备份与校验](.agents/topics/operations.md#数据命令与老师库迁移)。普通 CLI / API 不隐式迁移。老师观点录入、人工确认、草稿与正式计划分别遵循各自的授权范围。

## 运行入口与推送设置

使用 `scripts/project-python`。盘后主报告、涨停溢价回填、严重异动反馈、关注池日报、两融与指数联动、板块相关性、宏观快讯、盘前简报均暂停钉钉自动推送，继续原有采集和本地归档。观察池异动提醒暂停，核心关注的到价提醒保留。手动补跑遵守相同偏好。两日及每周交易复盘仅在本地交付，账本明细不外发。相关配置优先于下方历史说明。

- 旧例中的 `python3` 统一换用 `scripts/project-python`，在仓库根目录运行 `scripts/project-python scripts/main.py` 加子命令。安装、核验与完整检查见[运行环境](.agents/topics/operations.md#运行环境)。
- 暂停的八类报告继续采集、计算和归档。07:00 盘前简报与 08:00 盘前早报分开。补跑先查[各渠道限制](.agents/topics/operations.md#钉钉渠道与手工补跑)，未经明确授权不得恢复发送。盘后和晚间停用 Obsidian 自动导出。
- `tier2_surge` 暂停，核心关注的目标价、止损及涨跌停提醒保留。其他任务沿用各自时段、发送与去重规则。手动回验不补发历史，真实推送测试须另行授权。
- 停采全市场公告，保留历史回查及持仓、关注股按代码查询。两日和每周交易复盘的定时通知仅给日期、状态和本地入口，账户标识和明细留在本机。

工作日 20:40 的既有「盘后采集校验 Agent」核对原批次、确认无并发后，先用 `scripts/project-python -B scripts/tools/ops_health.py --date YYYY-MM-DD` 查看运行健康。原任务的默认盘后接口定向补采统一调用一次 `scripts/project-python -B scripts/tools/ops_health.py --date YYYY-MM-DD --repair --input-by codex_automation`，以回读结果验收。跳过、失败或部分完成的接口不得再次逐项重试。保留原有专项归档检查、允许的独立指标补采、最终复验及禁推送边界。仅限当日上海时间 20:40 至 22:00 前，禁止补跑整批。见[运行健康](docs/operations-health.md)。

[本地量化回测](docs/backtest/README.md)用 `backtest list|inspect|scorecard|signals|run|optimize|compare`。从[统一信号历史库](docs/backtest/signals.md)读名单，23:20 原任务先导入再计分。手工生成须 `--input-by USER --no-push`，CLI 和工作台不发送、不补采、不写业务表。仅主项目 23:20 原任务收尾可按开放日发一条[钉钉摘要](docs/backtest/scorecard.md#钉钉日报)，明细留在本机看板。

## 渐进式加载顺序

[每周存储维护](docs/storage-maintenance.md)在主项目周日 14:10 独立运行。手工预览用 `scripts/project-python -B scripts/automations/storage_maintenance.py`。发现未完成交换须保留现场，不清理 `pending`。

任意任务先读本文件。按下表加载匹配的基础文档，再读命中的技能和下方专题，跨任务取并集。专题规则与本入口共同生效。旧示例中的发送默认值、旧审查流程和过期监控不得覆盖现行约束。

| 任务类型 | 必读文件 | 按需补读 |
| --- | --- | --- |
| 任意任务 | `AGENTS.md` | 无 |
| 盘前/盘后/复盘/主线/情绪判断 | [00-core-trading-framework.md](.cursor/agent-context/00-core-trading-framework.md) | [20-architecture-and-data.md](.cursor/agent-context/20-architecture-and-data.md) |
| CLI / API / DB / 计划流转 / Agent 写入 | [10-agent-collaboration.md](.cursor/agent-context/10-agent-collaboration.md) | [20-architecture-and-data.md](.cursor/agent-context/20-architecture-and-data.md) |
| 架构、数据模型、事实层 / 草稿 / 计划状态流 | [20-architecture-and-data.md](.cursor/agent-context/20-architecture-and-data.md) | [10-agent-collaboration.md](.cursor/agent-context/10-agent-collaboration.md) |
| 命令执行、环境、推送、目录结构、文件修改规范 | [30-runtime-and-ops.md](.cursor/agent-context/30-runtime-and-ops.md) | [10-agent-collaboration.md](.cursor/agent-context/10-agent-collaboration.md) |
| 需要拆分对照或回滚老版本 | [99-full-reference.md](.cursor/agent-context/99-full-reference.md) | `00` 到 `30` 号主题文档 |

## 主题索引

执行前读取与任务相关的章节。复盘引用某项指标时，一并核对指标专题。链接指向当前工作树，专题内的命令以仓库根目录为起点。

| 任务 | 执行前核对 |
| --- | --- |
| 盘前、盘后、补采、推送、数据库 | [运行与发送](.agents/topics/operations.md) · 日历、公告、两融披露、渠道、归档与迁移 |
| 同花顺自选、成交流水、两日和每周交易复盘 | [账户与交易复盘](.agents/topics/accounts.md) · 分组删除、TZZB、FIFO、隐私及本地交付 |
| ETF 期权、机构调研、CYQ、课程模型、腾讯分笔、老师资料 | [独立研究与摘要](.agents/topics/research.md) · 只读边界、公众号确认、研报、业绩与认知 |
| 每日复盘、手写复盘、风格与次日反馈 | [复盘口径](.agents/topics/review.md) · 前日锚点、影子评分、涨跌广度、连续跌停、连板趋势、题材反馈、次新和中字头。④须嵌入低价股近 20 个交易日趋势，缺口断线 |
| 成交榜、容量、历史天量、新高、择时、权重、板块相关性、两融联动 | [市场指标](.agents/topics/market.md) · 时间窗、覆盖与回补 |
| 竞价、技术课采样、指数放量、异动、盘中扫描、价位监控 | [盘中采样与监控](.agents/topics/intraday.md) · 登记、时段、回执与账本。核查原阈值、期限和下线记录时查[价位沿革](.agents/topics/price-history.md) |
| 每日最票、趋势主升、情绪核心 | [候选与证据](.agents/topics/leaders.md) · 就绪窗口、备选隔离、确认与生命周期 |
| 断板反包 | [盘后双分支与盘中 PK](.agents/topics/board-break.md) · 09:35、09:40、14:50 逐股排名、行业优先、零候选与缺口 |
| 形态、价值、串阳首阴、七天横盘、均线、尾盘扫描 | [扫描规则](.agents/topics/scans.md) · 22:45 六组匿名复核共用每月 40 美元上限，仅本地对照 |
| 月线模式 | [完成月模式](.agents/topics/monthly.md) · 评分、历史顺序、监控、手工回补与收据 |

## 规则与模板入口

共享技能、规则和专题只在 `.agents/` 维护。`.cursor/skills`、`.cursor/rules/*.mdc`、`.claude/skills`、`.claude/rules/*.md` 是链接。基础文档 `agent-context` 仍在 `.cursor/agent-context/`，原定 v2 迁入 `.agents/agent-context/` 的工作尚未进行。

开发后审查以 [现行审查规则](.agents/rules/post-dev-review.md) 为准，覆盖旧协作上下文中的双路并行要求。后端默认使用 `scripts/project-python`。只读核对公募候选、调度时钟、MCP 和解释器时，见[离线巡检](.agents/ai-workflow-audit.md)。

### AI 协作规则（真源 `.agents/rules/`）

| 规则文件 | 作用 |
| --- | --- |
| `language.md` | 所有 AI 输出使用简体中文，代码标识符保持英文 |
| `karpathy-behavior.md` | 行为基线：先校验假设、简洁优先、精准修改、目标驱动验证，减少 Agent 常见失误 |
| `dev-workflow.md` | 开发三阶段流程：设计验证方案 → 实现（含单测）→ 执行验证并报告 |
| `implementation-plan.md` | 实施计划必须含范围、分层测试、验收命令与完成标准；不强制固定多 Agent 分组 |
| `solution-format.md` | 技术方案 / 执行计划 / 业务逻辑解析默认使用结构化章节、表格与纯 Mermaid 图表输出 |
| `test-design.md` | 分层测试设计：金字塔原则、隔离原则、自底向上执行 |
| `post-dev-review.md` | Codex MCP 轻量只读审查（2026-11-21精简）：仅高风险改动触发单路 Codex MCP 只读审查（不可用时退回 1 名会话内审查者），最多两轮；常规/UI 改动免强制审查 |
| `skills-sync.md` | CLI / API / Skills 变更后同步 `INDEX.md`、跑 `test_cli_smoke`、检查受影响 SKILL.md；新增顶层 subparser 必加 `ARCHITECTURE_COMMANDS` 参数化 |
| `launchd-deploy.md` | macOS launchd 定时任务部署规范：包装脚本必须 set PATH + source env；安装后必须 launchctl start 真触发验证；LLM 任务超时建议 180s+ |
| `tdd-commit-strategy.md` | TDD 实施完成后按功能层次切 commit（不每个 R/G 一个、不全 squash）；commit message 标 What/Why/TDD 轮数；`git add` 用具体路径不用 `-A` |

### Skills 入口（Codex / Claude Code / Cursor 共用，真源在 `.agents/skills/`）

| Skill | 路径 | 何时加载 |
| --- | --- | --- |
| cognition-evolution | .agents/skills/cognition-evolution/SKILL.md | 提炼认知 / 验证 / 复盘 |
| daily-review | .agents/skills/daily-review/SKILL.md | 八步盘后复盘 |
| ingest-inspector | .agents/skills/ingest-inspector/SKILL.md | 采集诊断与重试 |
| knowledge-to-plan | .agents/skills/knowledge-to-plan/SKILL.md | 资料转草稿（新闻 / 课程 / 笔记） |
| market-tasks | .agents/skills/market-tasks/SKILL.md | 盘前 / 盘后采集任务 |
| plan-workbench | .agents/skills/plan-workbench/SKILL.md | 草稿 / 确认 / 诊断 / 回写 |
| portfolio-manager | .agents/skills/portfolio-manager/SKILL.md | 持仓 / 关注池 / 黑名单 |
| record-notes | .agents/skills/record-notes/SKILL.md | 录入老师观点 / 行业 / 宏观 |
| repo-maintenance-workflows | .agents/skills/repo-maintenance-workflows/SKILL.md | 仓库诊断 / Review / 只读巡检 / CLI、API 对齐 / 索引同步 |
| review-and-plan | .agents/skills/review-and-plan/SKILL.md | 短线复盘（支持指定日期与归档）、双线异动与盘前预案 |
| sector-projection-analysis | .agents/skills/sector-projection-analysis/SKILL.md | 板块推演 |

CLI / API 依赖对照见 `.agents/skills/INDEX.md`（唯一真源）。Codex CLI / Claude Code 在执行任务前按关键词命中读对应 SKILL.md，再调用 CLI。

### 模板入口

- [technical-design.md](docs/templates/technical-design.md)
- [execution-plan.md](docs/templates/execution-plan.md)
- [api-contract.md](docs/templates/api-contract.md)

## 维护入口

新增或修改规则时，长期通用约束留在这里，具体参数、历史变更和临时监控更新到对应专题。同步两份入口时检查 `CLAUDE.md` 的导入与专属说明，共享规则只维护一份。修改后核对链接、技能清单和旧条目的去向。入口建议控制在 15 KB 内。
