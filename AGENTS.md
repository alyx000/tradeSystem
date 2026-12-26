# 交易系统 · AI 协作入口

用简体中文协助 A 股和港股短线研究。区分 `[事实]`、`[判断]` 和老师观点，证据不足时说明缺口。不给具体买卖建议或目标价，不代替用户做交易决策和“看得懂”的判断。

## 先读结论

1. 先区分查询、预览、写入、推送和部署。查询已有结果先读回执，不启动任务。保留当前工作树的未提交改动。开发、主线发布、本机部署和实际交付分别核验。
2. 仓库根目录使用 `scripts/project-python scripts/main.py` 加子命令，工具和测试也用 `scripts/project-python`。旧示例只替换解释器和路径，保留任务身份、执行时窗、原有次数、参数和限制。`--no-push` 仍可能写入，`--json` 不保证只读。
3. 按上海时间区分事实日、观察日和实际取得时间。核验交易日历、样本、来源与覆盖。有效空值、缺失、未计算、`partial`、`source_failed`、`skipped` 分开报告，缺失不补零，不跨缺口推断。
4. 当前规则和任务的明确授权优先于历史记录。专项例外仅适用于原任务。版本不一致时核对该任务所在目录的代码与回执，不能借另一目录执行、扩大权限或恢复停用功能。

## 标准写入语义

- 人工可用 Web、API、CLI，三者共享 service、默认值、校验和状态流转。**Agent 业务写入只走标准 CLI，显式带 `--input-by` 和实际请求者**。禁止直写 SQLite、YAML 或手拼业务 JSON。入口缺少必需审计参数时说明限制，不绕过。`review factor-score` 缓存命中也记录请求者，请求者不参与缓存键。
- 老师观点先展示结构化总结，明示确认后录入并回读。认知、持仓、入池、草稿和计划分别按授权执行。**不得绕过人工确认写入 `confirmed` 的 `TradePlan`**。客观核验与主观判断分列。
- `teacher_notes` v40 首次迁移先读[停写、备份与校验](.agents/topics/operations.md#数据命令与老师库迁移)。普通 CLI 和 API 不隐式迁移。

## 运行入口与推送设置

- **暂停钉钉自动推送**的八类报告为盘后主报告、涨停溢价回填、严重异动反馈、关注池日报、两融与指数联动、板块相关性、宏观快讯、07:00 盘前简报。采集、计算和本地归档照常。08:00 盘前早报独立。手工补跑同样遵守[各渠道限制](.agents/topics/operations.md#钉钉渠道与手工补跑)。回验不补发历史，恢复发送和真实推送测试须另行明确授权。
- 暂停观察池异动 `tier2_surge`，核心关注的目标价、止损及涨跌停提醒保留。其他任务沿用各自时段、去重及发送条件。盘后和晚间停用 Obsidian 自动导出。停采全市场公告，保留历史回查与持仓、关注股按代码查询。
- 凭据、会话和账户标识不外发。两日和每周交易复盘仅在本地交付，账本明细留在本机，定时通知只给日期、状态和本地入口。每日正式复盘默认本地 HTML。手写短线复盘须确认该版后才可归档，私有同步仅按该技能的单独授权执行。

### 既有自动化交接

1. 断板反包三次定时复核与课程三模式四个时点分别由本机 `board-break-intraday`、`course-models` 执行。旧七条 Codex 任务保持暂停，每日每时点独立核验归档和送达。不得提前取数、重复启动或手工替代。详见[断板](.agents/topics/board-break.md)和[课程](.agents/topics/research.md)。
2. 工作日 20:40「盘后采集校验 Agent」仅限当日上海时间 20:40 至 22:00 前。核对 SSE 开放日、20:00 原批次已退出且无并发，先运行 `scripts/project-python -B scripts/tools/ops_health.py --date YYYY-MM-DD`。本条取代旧提示中的逐接口补采。默认接口只允许原任务调用一次 `scripts/project-python -B scripts/tools/ops_health.py --date YYYY-MM-DD --repair --input-by codex_automation` 并回读。跳过、失败或部分完成均不得逐项再试。保留专项归档核对、获准的独立指标补采和最终复验。禁止整批补跑、全局重试与推送。见[运行健康](docs/operations-health.md)。
3. [本地量化回测](docs/backtest/README.md)读[统一信号历史库](docs/backtest/signals.md)。手工生成须 `--input-by USER --no-push`，CLI 和工作台不发送、不补采、不写业务表。仅主项目 23:20 原任务先导入再计分，收尾可按开放日发一条[钉钉摘要](docs/backtest/scorecard.md#钉钉日报)。
4. 每日盘后情绪变化与核心生命周期分析按 `market-tasks` 的 `emotion-leader` 固定流程，仅本地增量、禁补跑。每日慧博研报速读完整读取本文件、[市场任务](.agents/skills/market-tasks/SKILL.md)和[研报附录](.agents/skills/market-tasks/references/research-and-digests.md)，保留原任务的查重、独立审计和发布条件。

[每周存储维护](docs/storage-maintenance.md)在主项目周日 14:10 独立运行。手工预览用 `scripts/project-python -B scripts/automations/storage_maintenance.py`。发现未完成交换须保留现场，不清理 `pending`。

## 渐进式加载顺序

先读本文件，原定时任务明确要求首次调用先计时的除外。按下表加载匹配的基础文档，再读命中的技能和下方专题，跨任务取并集。专题规则与本入口共同生效。自动化明确要求全文读取的文件仍须完整读取。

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
| 盘前、盘后、补采、推送、数据库、缓存清理、开盘啦 | [运行与发送](.agents/topics/operations.md) · 日历、公告、两融披露、渠道、归档与迁移 |
| 同花顺自选、成交流水、两日和每周交易复盘 | [账户与交易复盘](.agents/topics/accounts.md) · 分组删除、TZZB、FIFO、隐私及本地交付 |
| ETF 期权、机构调研、CYQ、课程、腾讯分笔、老师资料、慧博 | [独立研究与摘要](.agents/topics/research.md) · 只读边界、公众号确认、研报、业绩与认知 |
| 每日复盘、手写复盘、风格与次日反馈 | [复盘口径](.agents/topics/review.md) · 前日锚点、影子评分、涨跌广度、连续跌停、连板趋势、题材反馈、次新和中字头、④低价股近 20 个交易日趋势 |
| 成交榜、容量、历史天量、新高、择时、权重、板块相关性、两融联动 | [市场指标](.agents/topics/market.md) · 时间窗、覆盖与回补 |
| 竞价、技术课采样、指数放量、异动、盘中扫描、价位监控 | [盘中采样与监控](.agents/topics/intraday.md) · 登记、时段、回执与账本。核查原阈值、期限和下线记录时查[价位沿革](.agents/topics/price-history.md) |
| 每日最票、趋势主升、情绪核心 | [候选与证据](.agents/topics/leaders.md) · 就绪窗口、备选隔离、确认与生命周期 |
| 断板反包 | [盘后双分支与盘中 PK](.agents/topics/board-break.md) · 09:35、09:40、14:50 逐股排名、行业优先、零候选与缺口 |
| 形态、价值、串阳首阴、七天横盘、均线、尾盘扫描 | [扫描规则](.agents/topics/scans.md) · 堆量、宽幅、六组匿名复核与共享费用上限 |
| 月线模式 | [完成月模式](.agents/topics/monthly.md) · 评分、历史顺序、监控、手工回补与收据 |

## 规则与模板入口

主线维护共享说明。`.agents/` 是规则、技能和专题的唯一来源，Cursor 与 Claude 用软链接，`CLAUDE.md` 只导入本文件并说明客户端差异。基础文档仍在 `.cursor/agent-context/`。按需查[技能依赖索引](.agents/skills/INDEX.md)与[方案和计划模板](docs/templates/)。

| 规则文件 | 用途 |
| --- | --- |
| `language.md` | 简体中文与代码标识符 |
| `karpathy-behavior.md` | 先核假设、简洁实现、精准修改与验证 |
| `solution-format.md` | 方案、执行计划与业务逻辑说明的默认格式 |
| `implementation-plan.md` | 改动范围、依赖、验收命令与完成标准 |
| `dev-workflow.md` | 先定验证方案，实现并测试，按影响范围复验 |
| `test-design.md` | 分层、隔离、自底向上 |
| `post-dev-review.md` | [开发后审查](.agents/rules/post-dev-review.md)统一规定高风险范围与会话内独立审查 |
| `skills-sync.md` | [同步检查](.agents/rules/skills-sync.md)覆盖 CLI、API、技能、元数据及链接 |
| `launchd-deploy.md` | 部署授权、包装脚本、时钟与实际触发验证 |
| `tdd-commit-strategy.md` | 按功能提交，精确暂存，报告验证结果 |

### Skills 入口（Codex / Claude Code / Cursor 共用，真源在 `.agents/skills/`）

| Skill | 路径 | 何时加载 |
| --- | --- | --- |
| cognition-evolution | .agents/skills/cognition-evolution/SKILL.md | 提炼认知 / 验证 / 复盘 |
| daily-review | .agents/skills/daily-review/SKILL.md | 八步盘后复盘、周复盘、正式 HTML |
| ingest-inspector | .agents/skills/ingest-inspector/SKILL.md | 采集诊断与受限补采 |
| knowledge-to-plan | .agents/skills/knowledge-to-plan/SKILL.md | 资料转草稿（新闻 / 课程 / 笔记） |
| market-tasks | .agents/skills/market-tasks/SKILL.md | 盘前盘后、盘中监控、扫描、统计、资讯、研报 |
| plan-workbench | .agents/skills/plan-workbench/SKILL.md | 草稿 / 确认 / 诊断 / 回写 |
| portfolio-manager | .agents/skills/portfolio-manager/SKILL.md | 持仓、关注池、黑名单、成交和交易思路 |
| record-notes | .agents/skills/record-notes/SKILL.md | 录入老师观点 / 行业 / 宏观 |
| repo-maintenance-workflows | .agents/skills/repo-maintenance-workflows/SKILL.md | 跨入口排障、只读巡检、受控迁移 |
| review-and-plan | .agents/skills/review-and-plan/SKILL.md | 手写短线复盘、午间复盘、盘前预案、交互看板 |
| sector-projection-analysis | .agents/skills/sector-projection-analysis/SKILL.md | 板块推演 |

## 维护入口

- [分支与运行目录管理](docs/branch-management.md)。新开发从已核实的远端 `main` 建独立分支。交付后核对合入、在用目录、未保存文件与备份，再收尾本任务工作树和分支。运行目录禁止直接开发、整树覆盖或自动切换。只读盘点用 `scripts/project-python -B scripts/tools/branch_audit.py --main-sha <远端完整提交号>`。

- 修改 `scripts/main.py`、`scripts/api/routes/*.py` 或 `.agents/skills/**/*.md` 后必须核对技能索引、同步规则与受影响技能，只改有变化的内容。验证 CLI 签名，新增顶层命令补 `ARCHITECTURE_COMMANDS`。规则和技能变化运行 `make check-agents`。
- 长期通用约束留在入口，具体执行步骤归技能，专项口径归专题，历史查 Git 或独立沿革。入口建议控制在 15 KB 内。更新时检查相对链接和旧条目去向。
- 现有每日代码巡检从核实的远端主线快照执行[只读对照](.agents/ai-workflow-audit.md)，仅报告协作差异。同步运行目录需核对本地专有约束与未提交改动，按文件合并，禁止整树覆盖、切换生产分支或顺带部署。
