# Skills 依赖索引

按命令或 API 路径搜索，找到负责的 Skill，再读对应任务的附录。索引记录入口和依赖，参数、业务判断和验收以对应流程及实现为准。维护方法见[同步规则](../rules/skills-sync.md)。

## 统一入口约定

- 先读 [AGENTS.md](../../AGENTS.md) 的授权、推送、调度与隐私要求。保留现有 runner 和任务身份。手工回验不补发历史，真实推送测试须单独授权。
- 在仓库根目录用 `scripts/project-python scripts/main.py` 加下表命令。表中省略参数，先查 `--help`。常用 Make 入口见[命令索引](../../docs/commands.md)。独立 Python 脚本也用 `scripts/project-python`。
- Agent 业务写入走标准 CLI，显式传 `--input-by` 和实际请求者，按任务要求确认、回读。API 表供查询和比对实现。不得直写 SQLite、YAML 或手拼业务 JSON。
- 分清预览、采集、入库、入池和发送。`--no-push` 仍可能写入，`--json` 不保证只读。按事实日核对样本和回执，区分空值、未计算、`missing_data`、`partial`、`source_failed`，缺失不补零。

## Skill 入口

| Skill | 负责范围 |
| --- | --- |
| [market-tasks](market-tasks/SKILL.md) | 盘前盘后、监控、市场统计、扫描、资讯、研报 |
| [ingest-inspector](ingest-inspector/SKILL.md) | 采集记录、运行健康、接口诊断、受限补采 |
| [daily-review](daily-review/SKILL.md) | 每日与每周复盘、八步分析、正式 HTML |
| [review-and-plan](review-and-plan/SKILL.md) | 短线复盘（支持指定日期与归档）、双线异动速查、午间复盘、盘前完整预案与默认同步交付交互式 HTML 作战看板 |
| [sector-projection-analysis](sector-projection-analysis/SKILL.md) | 板块推演、龙头识别 |
| [record-notes](record-notes/SKILL.md) | 老师观点、行业、宏观录入 |
| [cognition-evolution](cognition-evolution/SKILL.md) | 认知、验证实例、周期复盘 |
| [portfolio-manager](portfolio-manager/SKILL.md) | 持仓、关注池、黑名单、交易思路和成交流水 |
| [knowledge-to-plan](knowledge-to-plan/SKILL.md) | 资料来源核对、老师笔记与普通资料分流、授权后转草稿 |
| [plan-workbench](plan-workbench/SKILL.md) | 资料与复盘转草稿、正式计划、诊断和回写 |
| [repo-maintenance-workflows](repo-maintenance-workflows/SKILL.md) | 跨入口排障、写入与调度异常、只读巡检、受控迁移 |

## CLI 命令依赖表

### 资料、认知与交易

| Skill | CLI 子命令 | 核对要点 |
| --- | --- | --- |
| `record-notes` / `plan-workbench` | `db add-note` | 老师观点先结构化确认，保留来源和长原文，写入 `teacher_notes` 后回查 |
| `record-notes` | `db update-note`、`db delete-note` | 核对原记录和授权，删除须 `--yes` |
| `record-notes` | `db add-industry`、`db update-industry`、`db delete-industry`、`db add-macro` | 行业与宏观资料分流 |
| `record-notes` / `portfolio-manager` | `db stock-resolve`、`db watchlist-sync-from-note` | 核实名称和代码，入池须另行确认 |
| `cognition-evolution` | `knowledge cognition-add`、`knowledge cognition-list`、`knowledge cognition-show`、`knowledge cognition-refine`、`knowledge cognition-deprecate` | 新观点回查后可只读提取候选，落库另行确认 |
| `cognition-evolution` | `knowledge instance-add`、`knowledge instance-batch-add`、`knowledge instance-list`、`knowledge instance-pending`、`knowledge instance-validate`、`knowledge validate` | 实例与验证，最后一项为验证别名 |
| `cognition-evolution` | `knowledge review-generate`、`knowledge review-list`、`knowledge review-show`、`knowledge review-confirm` | 周期复盘及确认 |
| `portfolio-manager` | `db holdings-add`、`db holdings-remove`、`db holdings-list`、`db holdings-refresh`、`db holdings-import-yaml` | 核对证券身份、账户与建仓周期 |
| `portfolio-manager` | `db watchlist-add`、`db watchlist-update`、`db watchlist-remove`、`db watchlist-list`、`db blacklist-add` | 系统关注池与同花顺自选独立 |
| `portfolio-manager` | `db thesis-open`、`db thesis-fill`、`db thesis-list`、`db thesis-suggest`、`db thesis-review`、`db thesis-close`、`db thesis-reopen` | 主观思路及生命周期，`thesis-fill` 当前只供人工 |
| `portfolio-manager` | `db add-trade`、`executions import`、`executions list`、`executions audit-export`、`executions repair-reconcile` | 复盘交易记录与券商成交流水分开，导入先预演，`repair-reconcile` 仅限 Agent 在隔离副本预演，应用修复及 `audit-export` 仅供人工。`tzzb-json` 查账户绑定、去重和清算费用 |

### 复盘、计划与采集

| Skill | CLI 子命令 | 核对要点 |
| --- | --- | --- |
| `daily-review` / `sector-projection-analysis` | `db query-notes`、`review factor-score`、`review factor-metrics` | 双层影子评分，缓存命中也记录请求者，指标默认 20 个开放日 |
| `daily-review` | `db db-search`、`db add-calendar` | 检索与日历录入 |
| `daily-review` | `review factor-confirm`、`review factor-evaluate` | 人工决定与严格 T+1 回验，评分链路不写草稿或计划 |
| `knowledge-to-plan` | `knowledge add-note`、`knowledge list`、`knowledge draft-from-asset`、`knowledge draft-from-teacher-note` | 按[来源分流](knowledge-to-plan/references/source-routing.md)，不双写。`add-note` 不支持 `--input-by`，Agent 仅引用已存普通资料 |
| `plan-workbench` | `plan draft`、`plan show-draft`、`plan confirm` | 复盘转草稿用 `--from-review`，`confirmed` 的 `TradePlan` 须人工明确确认 |
| `plan-workbench` | `plan diagnose`、`plan review` | 分列 `fact_checks` 与 `judgement_checks`，缺快照保留缺口 |
| `ingest-inspector` | `ingest list-interfaces`、`ingest inspect`、`ingest health`、`ingest retry` | 查接口、运行状态和健康，`ingest retry` 只返回分组摘要 |
| `ingest-inspector` | `ingest run`、`ingest run-interface`、`ingest reconcile` | 分清批次、单项采集和过期记录处理，20:40 校验另见下文 |
| `repo-maintenance-workflows` | `check`、`db init`、`db sync`、`db reconcile` | 数据源连通性和数据库管理，按权限使用 |
| `repo-maintenance-workflows` | `db backup`、`db migrate` | v39 → v40 先停写，核验 `0600` 备份与当前源库快照 SHA，显式 `--require-backup` |

### 市场命令

按末列查下方同名附录。

| Skill | CLI 子命令 | 附录与核对要点 |
| --- | --- | --- |
| `market-tasks` | `backtest list`、`backtest inspect`、`backtest run`、`backtest optimize`、`backtest compare`、`backtest scorecard`、`backtest signals` | [历史库](../../docs/backtest/signals.md)用 `--sync-signals` 先导入后计分。核对 `signal_history` 与 `signal_source`，实验、优化与计分共用读库入口。[本地量化回测](../../docs/backtest/README.md)。`run`、`optimize` 和 `scorecard` 均需 `--input-by`。CLI 只读历史、禁推，独立归档。仅主项目 23:20 原任务收尾另发钉钉摘要，按开放日去重，缺证不补零。核对[固定看板与模型接入](../../docs/backtest/scorecard.md#固定看板)、CLI 与 HTTP 的报告目录 |
| `market-tasks` | `pre`、`post`、`evening`、`watchlist`、`obsidian`、`schedule` | 基础任务。`post` 含晚间任务，勿重复运行或恢复旧调度 |
| `market-tasks` | `regulatory`、`low-price-effect backfill`、`low-price-effect trend` | 基础任务。监管查询用 `--query`，区分历史补采和只读趋势 |
| `market-tasks` | `intraday-monitor status`、`intraday-monitor check`、`intraday-monitor e2e-test` | 盘中监控。查回执用 `status --all`，真实测试须另行授权并传 `--confirm-real-push` |
| `market-tasks` | `intraday-monitor rule add`、`intraday-monitor rule extend`、`intraday-monitor rule disable`、`intraday-monitor sync-calendar`、`intraday-summary run` | 盘中监控。规则与年历补齐先加 `--dry-run`，不手改登记簿 |
| `market-tasks` | `volume-watch daily`、`volume-watch trend`、`volume-watch repair-capacity` | 市场统计。日报与容量修复记录请求者 |
| `market-tasks` | `new-high daily`、`new-high trend`、`new-high backfill`、`volume-record daily`、`volume-record push` | 市场统计。区分新高、天量、历史回填和发送 |
| `market-tasks` | `sector-correlation daily`、`sector-correlation matrix`、`sector-correlation trend` | 市场统计。手工补跑日报用 `--no-push --input-by USER` |
| `market-tasks` | `sector-crowding daily`、`sector-crowding report`、`sector-crowding trend`、`sector-crowding backfill` | 市场统计。核对申万二级、有效期与可比覆盖 |
| `market-tasks` | `backtest weekly-dip` | [周线回撤单日复算](../../docs/backtest/README.md#周线回撤单日复算)只读已有数据，已收周和未收周分列，不导入、不计分、不推送 |
| `market-tasks` | `market-timing daily`、`market-timing signals`、`margin-index-correlation daily`、`margin-index-correlation signals` | 市场统计。两融联动补跑用 `--no-push` |
| `market-tasks` | `value-watch daily`、`value-watch report`、`dram-price run`、`dram-price show` | 市场统计。区分观察、报价与归档 |
| `market-tasks` | `trend-leader daily`、`trend-leader pool`、`string-yang daily`、`pattern-scan daily`、`ma-breakout daily` | 股票扫描。区分技术命中、验证和入池 |
| `market-tasks` | `scripts/tools/julei_fractal.py` | [低位分型](../../docs/julei-fractal.md)按首阴、二阴核对归档、钉钉与 1/3/5/10 日统计。手工只读 |
| `market-tasks` | `monthly-pattern daily`、`monthly-pattern pool`、`monthly-pattern backfill`、`monthly-pattern facts-backfill` | 股票扫描。历史正序回放与事实修复分开。事实修复先只读预演，收据哈希一致且无未决项、截断或漂移才写入 |
| `market-tasks` | `monthly-pattern monitor`、`monthly-pattern monitor-daily` | 股票扫描。手工观察与定时编排分开 |
| `market-tasks` | `board-break daily`、`board-break tail`、`board-break open-review-5m`、`board-break open-review`、`board-break minute-check` | 股票扫描。先核定时交接、正式父批次和回执 |
| `market-tasks` | `emotion-leader daily`、`tail-scan daily` | 股票扫描。情绪基线用严格上一开放日，`tail_scan.concept_context` 用 `get_stock_concept_memberships` 区分当前归属与 T-1 热概念，完整归属不参与 PK。14:40 尾盘 PK 由 `board_break_intraday.astra_api` 调用 `gpt-6.3-astra` high，最多 8 场并发，Antigravity CLI 兜底最多 2 路 |
| `market-tasks` / `daily-review` | `daily-leaders propose`、`daily-leaders show`、`daily-leaders confirm` | 股票扫描。候选、备选和人工确认分开 |
| `market-tasks` | `no-new-low daily`、`bottom-rebreak daily`、`shock-feedback daily` | 股票扫描。真实空榜与来源失败分开 |
| `market-tasks` / `record-notes` | `wechat-teacher-feed should-run`、`wechat-teacher-feed doctor`、`wechat-teacher-feed collect`、`wechat-teacher-feed show` | 资讯采集。白名单采集不授权录入 |
| `market-tasks` | `recommend daily`、`recommend weekly`、`prefetch-calendar` | 资讯采集。行业推荐与事件日历 |
| `market-tasks` | `macro-flash run`、`macro-flash show`、`macro-flash doctor`、`morning-brief daily` | 资讯采集。快讯补跑用 `--no-push`，08:00 早报与 07:00 简报独立 |
| `market-tasks` | `research-digest daily`、`earnings-digest daily` | 研报与摘要。慧博生产流程另见专项附录 |
| `market-tasks` / `daily-review` | `research-digest trend` | 研报与摘要。按披露日期核对研报覆盖 |
| `market-tasks` | `cognition-digest recent3d`、`cognition-digest weekly`、`cognition-digest monthly` | 研报与摘要。交易认知汇总 |

## 独立工具与自动化

以下是核对入口。执行前读原任务的授权和步骤，不据此新增调度、重跑批次或外发。

| 流程 | 入口与边界 |
| --- | --- |
| 运行健康 | `make ingest-health` 查采集健康。`scripts/tools/ops_health.py` 和 `GET /api/ingest/operations` 查[运行健康](../../docs/operations-health.md)。仅既有 20:40 任务按 `AGENTS.md` 核实当日原批次已退出且无并发，先只读，再在授权窗口内对默认接口统一 `--repair` 一次。跳过、失败或部分完成不再逐项重试，保留专项检查和回读，禁止整批补跑及推送 |
| 定时系统检查 | `scripts/tools/system_health.py` 核对[盘前与收尾](../../docs/operations-health.md#盘前与收尾检查)。先读当天本机回执，不代跑、不补发。 |
| 盘后与复盘 | `scripts/tools/market_followup.py`、`scripts/tools/sector_adjustment_risk.py`、`scripts/tools/consecutive_pool_backfill.py`。专项补采与正式 HTML 只读重算分开 |
| 个人交易看板 | [手动离线核验](../../docs/trade-dashboard.md)用 `scripts/tools/trade_dashboard.py`，核对盘前计划、跨资产共振与指定股票趋势形态。仅本机，禁接账本、禁推送 |
| 盘中 | `scripts/tools/intraday_events.py`、`scripts/automations/board_break_tail_wait.py`。断板盘中三次复核共用本机 `board-break-intraday`，分阶段查[交接与回执](../topics/board-break.md) |
| 独立研究 | 默认只读。下列独立研究和课程模型均不接入 20:00 主任务，不写业务表、不推送，`--save --input-by USER` 仅本地归档 |
| ETF 期权与机构调研 | `scripts/tools/etf_options.py`（`snapshot`、`show`）查 `get_etf_option_chain`。`scripts/tools/institution_survey.py`（`scan`、`detail`、`show`）查 `get_institution_surveys` |
| 筹码与分笔 | `scripts/tools/chip_distribution.py`（`calc`、`show`）查前复权与缺因子保护。`scripts/tools/stock_ticks.py`（`fetch`、`show`）用 `get_stock_ticks` 查最近交易日沪深 A 股与 ETF，不回补历史 |
| 中美利率与美元周期 | `scripts/tools/macro_cycle_card.py`（`snapshot`、`show`）只读输出 DXY 分位、中美国债与同日利差、M1-M2 剪刀差/通胀、黄金铜油及本地申万 L1 传导对照，支持 `--save --input-by USER` 本地原子归档 |
| 课程定时 | 本机 `course-models` 独立执行四个时点，定时发送、覆盖和交接见[课程专题](../topics/research.md#课程与形态定时交接)。不与手工入口或旧 Codex 任务并跑。 |
| 课程模型 | `scripts/tools/course_models.py` 的 `macd-cyq` 查涨停日，`macd-cyq-intraday` 核对次日 09:35 或 14:00。另有 `amp-20cm`、`yin-break`、`backtest`、`show`、`yearly-validate`。年度验证指定 `--output` 时须带 `--input-by`。按事实日与时槽核对，盘后日线单列，缺源保留缺口。历史单日 MACD+CYQ 扫描遇到同日因子冲突时，仅在全窗相对倍数为 1、逐日价格和冲突日归档均核验通过后纳入事后评估。保留绝对因子冲突，不用于盘中父池或回测。 |
| 定时观察 | `scripts/tools/volume_buildup_recent.py`、`scripts/tools/tgb_wide_range_prepare.py`、`scripts/tools/tgb_wide_range_notify.py`。按 `data/reports/volume-buildup/recurring-contract.md` 和 `data/reports/tgb-wide-range/recurring-contract.md` 各自最新授权验收 |
| 慧博 | `scripts/workflows/huibo_helper.py` 和 `node scripts/workflows/research-digest-workflow.mjs daily --drive-folder-id …`。先 `should-run`，按研报附录核验下载前跨日查重、Google Drive 归档、独立审计、阅读、临时 PDF 清理、发布与配图，禁用旧流程和 `--resume` |
| 复盘 HTML | `scripts/tools/handwritten_review.py`（`import`、`build`、`amend`，修订核验预期 SHA）、`scripts/tools/weekly_handwritten_audit.py`、[正式组装器](daily-review/references/html-report-template/assemble_report.py)；短线复盘、盘前预案与午间复盘另配只读采集 `.agents/skills/review-and-plan/scripts/collect_review_plan.py`（`post`、`pre`、`midday`，支持指定日期与防未来数据截断；`post`/`pre` 额外只读复用 `services/macro_cycle_card` 输出中美利率与美元周期背景锚并支持 `--no-macro-cycle`）、归档前校验 `lint_review_doc.py`、确认录入后 Drive 备份脚本 `sync_review_gdrive.py`（核验未共享私有目录与零账户 ID，原地同步 `YYYY-MM-DD.md` 与 `index.html`，配合 Notion MCP 同步零账本手机端次日观察锚数据库）及 Google Calendar 时间锚幂等同步脚本 `sync_review_gcalendar.py`（硬拦截共享日历与零账本金额，按 `[ts-anchor:...]` 同步 09:10 Notion 入口、未来高优事件、出监与停牌截止日）。手写原文与事后整理分存 |
| 账本 | `scripts/automations/tzzb_executions_sync.py` 及[定时入口](../../deploy/launchd/tzzb-executions-sync-runner.sh)静默同步。两日与每周交易复盘仅本地交付，不外发账户及账本明细 |

## API 端点依赖表

按业务域列出 [FastAPI 路由](../../scripts/api/routes/)和[应用入口](../../scripts/api/main.py)中的方法与路径。Skill 列用于定位受影响的流程，含 Web 共用接口。路径参数沿用路由原名，示例中的认知和复盘 `{id}` 分别对应 `{cognition_id}` 与 `{review_id}`。查询参数和请求体见对应路由。写方法的存在不授予 Agent 调用权限。

### 复盘、评分与行情

| Skill | API 端点 | 方法 |
| --- | --- | --- |
| `market-tasks` | `/api/backtest/strategies` | GET，含 `signal_source` 与 `standard_scorecard` |
| `market-tasks` | `/api/backtest/runs` | GET/POST |
| `market-tasks` | `/api/backtest/runs/{run_id}`、`/api/backtest/runs/{run_id}/report` | GET |
| `market-tasks` | `/api/backtest/scorecards`、`/api/backtest/scorecards/{score_id}`、`/api/backtest/scorecards/{score_id}/report` | GET |
| `market-tasks` | `/api/backtest/compare` | GET |
| `daily-review` | `/api/review/{date}` | GET/PUT |
| `daily-review` / `sector-projection-analysis` | `/api/review/{date}/prefill` | GET |
| `daily-review` / `plan-workbench` | `/api/review/{date}/to-draft` | POST |
| `daily-review` / `sector-projection-analysis` | `/api/review-factors/{date}/score` | POST |
| `daily-review` | `/api/review-factors/{date}/evaluation` | GET/PUT |
| `daily-review` / `sector-projection-analysis` | `/api/review-factors/metrics` | GET |
| `market-tasks` | `/api/market/research-coverage` | GET |
| `market-tasks` | `/api/market/history` | GET |
| `market-tasks` | `/api/market/concentration/history` | GET |
| `market-tasks` | `/api/market/sector-gain-ranking/{date}` | GET |
| `market-tasks` / `sector-projection-analysis` | `/api/market/sector-labels/{date}` | GET |
| `market-tasks` | `/api/market/margin-index-correlation/{date}` | GET |
| `market-tasks` | `/api/market/timing/history` | GET |
| `market-tasks` | `/api/market/timing/{date}` | GET |
| `market-tasks` / `daily-review` / `sector-projection-analysis` | `/api/market/{date}` | GET |
| `market-tasks` | `/api/post-market/{date}` | GET |
| `market-tasks` / `sector-projection-analysis` | `/api/main-themes` | GET |
| `market-tasks` | `/api/trend-leaders` | GET |
| `market-tasks` | `/api/regulatory-monitor/overview` | GET |
| `market-tasks` | `/api/regulatory-monitor` | GET |
| `daily-review` | `/api/style-factors/series` | GET |
| `daily-review` | `/api/calendar` | GET/POST |
| `daily-review` | `/api/calendar/range` | GET |
| `daily-review` | `/api/calendar/{cid}` | PUT/DELETE |

### 资料、计划、认知与检索

| Skill | API 端点 | 方法 |
| --- | --- | --- |
| `record-notes` | `/api/teachers` | GET |
| `record-notes` | `/api/teachers/{teacher_id}/timeline` | GET |
| `record-notes` / `plan-workbench` | `/api/teacher-notes` | GET/POST |
| `record-notes` | `/api/teacher-notes/{note_id}` | GET/PUT/DELETE |
| `record-notes` | `/api/industry` | GET/POST |
| `record-notes` | `/api/industry/{iid}` | PUT/DELETE |
| `record-notes` | `/api/macro` | GET/POST |
| `record-notes` | `/api/macro/{mid}` | PUT/DELETE |
| `plan-workbench` | `/api/knowledge/assets` | GET/POST |
| `plan-workbench` | `/api/knowledge/assets/{asset_id}/draft` | POST |
| `plan-workbench` | `/api/knowledge/assets/{asset_id}` | DELETE |
| `plan-workbench` | `/api/knowledge/teacher-notes/{note_id}/draft` | POST |
| `plan-workbench` | `/api/plans/drafts` | GET/POST |
| `plan-workbench` | `/api/plans/observations` | GET |
| `plan-workbench` | `/api/plans/observations/{observation_id}` | PUT |
| `plan-workbench` | `/api/plans/drafts/{draft_id}` | GET/PUT |
| `plan-workbench` | `/api/plans/{draft_id}/confirm` | POST |
| `plan-workbench` | `/api/plans/{plan_id}` | GET/PUT |
| `plan-workbench` | `/api/plans` | GET |
| `plan-workbench` | `/api/plans/{plan_id}/diagnostics` | GET |
| `plan-workbench` | `/api/plans/{plan_id}/review` | POST |
| `cognition-evolution` | `/api/cognition/cognitions` | GET |
| `cognition-evolution` | `/api/cognition/cognitions/{cognition_id}` | GET |
| `cognition-evolution` | `/api/cognition/instances` | GET |
| `cognition-evolution` | `/api/cognition/reviews` | GET |
| `cognition-evolution` | `/api/cognition/reviews/{review_id}` | GET |
| `record-notes` | `/api/search/unified` | GET |
| `record-notes` | `/api/search/export` | GET |
| `record-notes` | `/api/stock/{code}/mentions` | GET |

### 持仓、交易、采集与维护

| Skill | API 端点 | 方法 |
| --- | --- | --- |
| `portfolio-manager` | `/api/holdings` | GET/POST |
| `portfolio-manager` | `/api/holdings/signals` | GET |
| `portfolio-manager` | `/api/holdings/tasks` | GET |
| `portfolio-manager` | `/api/holdings/tasks/{task_id}` | PUT |
| `portfolio-manager` | `/api/holdings/{hid}` | GET/PUT/DELETE |
| `portfolio-manager` | `/api/watchlist` | GET/POST |
| `portfolio-manager` | `/api/watchlist/{wid}` | GET/PUT/DELETE |
| `portfolio-manager` | `/api/blacklist` | GET/POST |
| `portfolio-manager` | `/api/blacklist/{bid}` | DELETE |
| `portfolio-manager` | `/api/trades` | GET/POST |
| `portfolio-manager` | `/api/trades/{tid}` | GET/PUT/DELETE |
| `ingest-inspector` | `/api/ingest/interfaces` | GET |
| `ingest-inspector` | `/api/ingest/inspect` | GET |
| `ingest-inspector` | `/api/ingest/runs` | GET |
| `ingest-inspector` | `/api/ingest/errors` | GET |
| `ingest-inspector` | `/api/ingest/run` | POST |
| `ingest-inspector` | `/api/ingest/run-interface` | POST |
| `ingest-inspector` | `/api/ingest/retry` | GET |
| `ingest-inspector` | `/api/ingest/health` | GET |
| `ingest-inspector` | `/api/ingest/health/dashboard` | GET |
| `ingest-inspector` | `/api/ingest/reconcile` | POST |
| `ingest-inspector` | `/api/ingest/retry-run` | POST |
| `ingest-inspector` | `/api/ingest/operations` | GET |
| `repo-maintenance-workflows` | `/api/meta/commands` | GET |
| `repo-maintenance-workflows` | `/api/health` | GET |

## Skill 参考附录（非 CLI/API）

### 市场任务

| 附录 | 使用场景 |
| --- | --- |
| [基础任务](market-tasks/references/base-market-runs.md) | 看板、盘前盘后、信封、监管、盘面跟踪、公募募集 |
| [盘中监控](market-tasks/references/intraday-monitor.md) | 竞价、价位、指数放量、异动与半小时扫描 |
| [市场统计](market-tasks/references/market-observability.md) | 成交额、天量、新高、板块、两融、择时与报价 |
| [股票扫描](market-tasks/references/stock-scanners.md) | 选股、情绪、断板、观察池和最票 |
| [资讯采集](market-tasks/references/ingestion-and-feeds.md) | 公众号、行业推荐、宏观、早报和日历 |
| [研报与摘要](market-tasks/references/research-and-digests.md) | 慧博正式流程、研报趋势、业绩与认知摘要 |

### 复盘与模板

- 先核对[复盘日期与信号覆盖](../../README.md#复盘日期与信号覆盖)。每日分析读[八步提问](daily-review/references/eight-step-prompt-templates.md)、[手写复盘](daily-review/references/handwritten-review.md)、[指数分析](daily-review/references/index-analysis.md)、[增量资金](daily-review/references/incremental-capital.md)、[连续跌停](daily-review/references/consecutive-limit-down.md)及[题材反馈](daily-review/references/theme-feedback-display.md)对应章节。
- 正式 HTML 按[事实与展示核验](daily-review/references/report-evidence.md)、[多路复盘](daily-review/references/multi-agent-review.md)、[组装与验收](daily-review/references/html-report-template/README.md)、[内容规范](daily-review/references/html-report-template/template-content.md)、[老师锚点](daily-review/references/html-report-template/teacher-anchors.md)、[图表规范](daily-review/references/html-report-template/visuals.md)执行。核对来源、覆盖、桌面与手机展示。
- 每日短线复盘、盘前预案与午间复盘（支持指定日期）读 [review-and-plan](review-and-plan/SKILL.md)、[短线复盘永久模板与排版规范](review-and-plan/references/review-template-rules.md)、[盘前预案规范](review-and-plan/references/premarket-plan-rules.md)、[午间复盘规范](review-and-plan/references/midday-review-rules.md)与[交互式 HTML 看板规范](review-and-plan/references/html-dashboard-rules.md)。午间研究只读，独立的私有快照仅由获准任务同步。盘后落盘经 `lint_review_doc.py` 校验后再走 `handwritten_review.py`。
- 手写短线复盘确认录入并在本机构建成功后，按 [review-and-plan](review-and-plan/SKILL.md) 自动通过标准 CLI `daily-leaders confirm --input-by USER` 写入用户确认的当日最票，并核验私有 Drive 归档（`sync_review_gdrive.py`）、零账本 Notion 观察卡和幂等私有日历时间锚（`sync_review_gcalendar.py`）。不延伸到正式日报、两日或每周账本。
- [周度综合复盘](daily-review/references/weekly-review.md)与交易账本复盘分开。仅按授权执行 [Sites 交付](daily-review/references/sites-delivery.md)。

### 其他流程

- 资料与计划按[录入规则](record-notes/references/ingestion-rules.md)、[认知候选](cognition-evolution/references/cognition-candidate-rules.md)、[来源分流](knowledge-to-plan/references/source-routing.md)分别核对。
- 板块推演读[方法](sector-projection-analysis/references/methodology.md)与[龙头识别](sector-projection-analysis/references/leader-identification.md)。
- 专项排障或巡检读[维护检查清单](repo-maintenance-workflows/references/maintenance-checklist.md)。老师库首次启用来源字段另读[v40 受控迁移](repo-maintenance-workflows/references/teacher-notes-v40-migration.md)。

### 专题说明

| 场景 | 口径与验收 |
| --- | --- |
| 盘中 | [价位规则](../../docs/intraday-price-rules.md)、[放量](../../docs/index-volume-monitor.md)、[十点环境](../../docs/opening-environment.md)、[异动](../../docs/intraday-events.md)、[技术课采集](../../docs/course-market-collection.md) |
| 选股与交接 | [断板盘后](../../docs/board-break-rebreak.md)、[盘中复核](../../docs/board-break-intraday.md)、[最票就绪](../../docs/daily-leaders-readiness.md)、[精简稿](../../docs/daily-leaders-compact.md)、[堆量](../../docs/volume-buildup.md)、[宽幅震荡](../../docs/tgb-wide-range.md) |
| 盘后证据 | [盘面跟踪](../../docs/market-followup.md)、[两融披露](../topics/operations.md#公告与两融披露)、[市场广度](../../docs/market-strength.md)、[连板池](../../docs/consecutive-pool.md)、[连续跌停](../../docs/consecutive-limit-down.md)、[中字头](../../docs/zhong-prefix-effect.md)、[强势股反馈](../../docs/strong-stock-feedback.md) |
| 板块与复盘 | [题材启动](../../docs/theme-launch.md)、[量能与缺口](../../docs/review-volume-gap.md)、[增量与趋势](../../docs/sector-increment-and-trend-evidence.md)、[调整风险](../../docs/sector-adjustment-risk.md)、[核心联动仅查旧档](../../docs/sector-core-linkage.md) |
| 走势与研究 | [容量趋势](../../docs/capacity-trend.md)、[波段证据](../../docs/wave-evidence.md)、[涨停回撤](../../docs/limit-pullback-evidence.md)、[主升研究](../../docs/trend-leader-research-evidence.md) |

仓库维护的[本地存储巡检](../../docs/storage-maintenance.md)使用 `scripts/project-python -B scripts/automations/storage_maintenance.py` 预览。主项目手工仅记录巡检用 `--inspect-only --input-by USER`，执行压缩用 `--apply --input-by USER`，周日定时入口保持 `--apply --input-by launchd`。

## 自动化检查

`make check-agents` 只读核对规则、引用与可选的运行目录，见[巡检说明](../ai-workflow-audit.md)。按[同步规则](../rules/skills-sync.md)核对真实命令、路由、受影响的 Skill 与链接。`make commands-check` 校验 Make 命令索引，`scripts/project-python -B -m pytest scripts/tests/test_cli_smoke.py scripts/tests/test_agent_symlinks.py scripts/tests/test_check_agents.py scripts/tests/test_doc_hygiene.py` 校验命令样例、软链接拓扑、协作入口与文档卫生门禁（禁补丁堆叠、禁本机绝对路径、入口体积上限、复盘图形面板与 JS 注册表一致）。后端改动另跑 `make check-scripts`，命令索引确需更新且获授权后才跑 `make commands-doc`。

## 变更流程

入口变化直接更新对应行。专项细节写入所属附录或专题文档，临时监控查登记簿和回执，旧记录用 `git log -- .agents/skills/INDEX.md` 回查。
