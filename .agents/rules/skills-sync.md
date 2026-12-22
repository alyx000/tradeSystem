---
description: 当修改 CLI 或 API 文件时，提醒同步更新 skills 文档
globs: "scripts/db/cli.py, scripts/db/migrate.py, scripts/db/schema.py, scripts/main.py, scripts/cli/backtest.py, scripts/backtest/**/*.py, scripts/automations/scorecard_dingtalk.py, deploy/launchd/scorecard_after_close.py, scripts/cli/low_price_effect.py, scripts/analyzers/ipo_effect.py, scripts/analyzers/low_price_effect.py, scripts/cli/emotion_leader.py, scripts/cli/wechat_teacher_feed.py, scripts/cli/review_factors.py, scripts/cli/tail_scan.py, scripts/cli/daily_leaders.py, scripts/cli/value_watch.py, scripts/cli/sector_crowding.py, scripts/cli/monthly_pattern.py, scripts/services/trinity_factor/*.py, scripts/services/tail_scan/*.py, scripts/services/daily_leaders/*.py, scripts/services/value_watch/*.py, scripts/services/sector_crowding/*.py, scripts/services/monthly_pattern/*.py, scripts/services/low_price_effect_history.py, scripts/services/emotion_leader/*.py, scripts/providers/base.py, scripts/providers/tushare_provider.py, scripts/api/routes/*.py, .agents/skills/**/*.md, .cursor/skills/**/*.md, scripts/cli/bottom_rebreak.py, scripts/cli/dram_price.py, scripts/analyzers/sector_increment.py, scripts/services/trend_leader/observations.py, scripts/services/trend_leader/review_evidence.py, scripts/services/trend_leader/research_evidence.py, scripts/collectors/market.py, scripts/generators/report.py, scripts/services/bottom_rebreak/*.py, scripts/services/dram_price/*.py, scripts/services/board_break/*.py, .agents/skills/daily-review/references/html-report-template/*.py, .agents/skills/review-and-plan/scripts/*.py"
---

# Skills 同步检查规则

## 触发条件

读 [AGENTS.md](../../AGENTS.md)，查[依赖索引](../skills/INDEX.md)。审查遵循[现行规则](post-dev-review.md)。

- 修改 `scripts/main.py`、`scripts/api/routes/*.py`、`.agents/skills/**/*.md` 后，必须检查 `INDEX.md`、本规则及受影响的技能。入口、依赖或归属改变才改索引，同步方法改变才改本规则。仅正文修订可报告核对无差异，禁止追加变更流水。
- `globs` 供编辑器匹配。其他入口和服务改动也按影响核对，包括 `scripts/services/calendar_sync.py`、`scripts/utils/pattern.py`、`scripts/cli/pattern_scan.py`、`scripts/services/pattern_scan/*.py`。
- 索引记命令和路由，示例优先用等价 Make 入口，Python 用 `scripts/project-python`。细节归附录，临时监控查回执，历史查 Git。
- **原地更新与单一真源（防 Prompt 债务）**：
  - 变更规则或展示口径时，**直接原地修改唯一归属文档的对应章节并删除已废止表述**；禁止在文件头尾按日期倒序叠放补丁段落，也禁止留存新旧冲突的补丁覆盖句式。
  - 每份契约只归属一个真源文档，其他入口只写相对链接，不跨文件整段复制；禁止写入本机绝对路径（如 `/Users/...`）链接，也禁止把临时个股监控实例写入入口文档。
  - 文档体积、无补丁堆叠与复盘图形面板一致性由 `scripts/tests/test_doc_hygiene.py` 自动守门。

## 改动影响对照表

| 改动 | 必查位置与内容 |
| --- | --- |
| `scripts/main.py`、`scripts/db/cli.py`、`scripts/cli/` | 增删、改名或实现新模式时更新命令、别名、必填项、默认值、示例和测试 |
| `scripts/api/main.py`、`scripts/api/routes/*.py` | 方法、路径参数、请求和响应。对照 Web、CLI 和服务的校验、状态流转与副作用 |
| `.agents/skills/` | 核对 `SKILL.md`、附录、根技能表和已有 `agents/openai.yaml` 的 `display_name`、`short_description`、`default_prompt` 及 `$skill-name`。`instrument-agent`、`setup-agent-replay` 只装在用户级 |
| `.agents/rules/` | 新增、改名、删除同步 `.claude/rules/<name>.md`、`.cursor/rules/<name>.mdc` 软链接和 `AGENTS.md` 规则表，核对 `CLAUDE.md` 的导入。规则和技能只改 `.agents/` 真源，保留两端技能目录链接 |
| Makefile、命令或运行方式 | 核对 `README.md`、`AGENTS.md`、`CLAUDE.md` 与 `docs/commands.md`、`docs/commands.json`。调度、身份和推送另查[部署](launchd-deploy.md)与[任务](../../deploy/launchd/README.md) |

### 跨流程核对

| 入口或变更 | 同步检查 |
| --- | --- |
| `db add-note`、行业和宏观 | `record-notes`。新建、重复与回查兼查 `cognition-evolution` 和两者 UI。`stock-resolve` 兼查 `portfolio-manager`。认知和入池分别确认 |
| `db backup`、`db migrate`、迁移与 schema | 老师库查[受控迁移](../skills/repo-maintenance-workflows/references/teacher-notes-v40-migration.md)和 `record-notes`，保留停写、权限、快照 SHA、禁隐式迁移与回滚测试 |
| 持仓、池、`executions`、`trade_thesis`、TZZB | `portfolio-manager`。检查表约束、账户、去重、预演前的迁移及隔离、`trade_mode`、`--thesis-id`、同步任务与待办权限 |
| `knowledge`、`plan`、`planning.py`、复盘转草稿 | `knowledge-to-plan`、`plan-workbench` 与[来源分流](../skills/knowledge-to-plan/references/source-routing.md)。认知与实例查 `cognition-evolution`。不双写老师观点，不越过计划确认 |
| `ingest` 与补采 | `ingest-inspector`、[运行健康](../../docs/operations-health.md)、工作台、`ops_health.py`、接口测试和 `AGENTS.md`。20:40 核批次与并发，限时先查后修，默认接口统一一次，专项另验，回读且禁推送 |
| `review.py`、`review_factors.py`、`trinity_factor`、`query-notes` | `daily-review`、`sector-projection-analysis`。双层评分、缓存审计、人工确认、严格 T+1、20 日指标，不写草稿或计划 |
| 正式 HTML、手写和周报 | [复盘流程](../skills/daily-review/references/multi-agent-review.md)、[事实与展示](../skills/daily-review/references/report-evidence.md)、[模板](../skills/daily-review/references/html-report-template/README.md)、[短线复盘与预案](../skills/review-and-plan/SKILL.md)、组装器与测试。核对锚点、跨资产、资金、题材、低价和情绪图的事实日与缺口。手写原文与整理分存，归档前走 `lint_review_doc.py`，私有同步查确认、内容边界与去重 |
| 跨入口排障与仓库巡检 | `repo-maintenance-workflows` 及[检查清单](../skills/repo-maintenance-workflows/references/maintenance-checklist.md)，默认只读。常规文档同步直接按本规则执行 |

### 市场任务与自动化

查[市场任务](../skills/market-tasks/SKILL.md)与[六份附录](../skills/INDEX.md#市场任务)。新增任务同步主入口和索引。核对服务、数据源、归档、报告及测试。

| 变更 | 必读附录及专项检查 |
| --- | --- |
| `pre/post/evening`、采集与报告 | `base-market-runs.md`。监管、两融、次新、低价、盘面跟踪和跨资产核对双写与失败保护，影响复盘时同步模板和 `daily-review` |
| 竞价、异动、扫描 | `intraday-monitor.md`。核对时槽、新鲜度、有效期、三份账本、去重与送达，回验不补发 |
| 成交、板块、择时、价值与报价 | `market-observability.md`。查日历、历史成分、重复行情、覆盖和回填边界 |
| 选股与情绪 | `stock-scanners.md`。查最票确认、月线三态与回填收据、尾盘概念、尾盘 PK 的 Astra high 与 Antigravity CLI 兜底、并发上限、共享时限及分场统计、断板计时器和正式父批次。情绪从主入口进入 `emotion-leader` 小节 |
| 推荐、公众号、快讯、早报、日历 | `ingestion-and-feeds.md`。核对窗口、排序与引用。公众号兼查 `record-notes`，`scripts/utils/llm_cli.py` 或环境变更兼查研报附录 |
| 慧博和摘要 | 查原自动化、`huibo_helper.py`、`--drive-folder-id` 与 `HUIBO_REPORT_PDF_DIR` 临时目录。完整读取 `AGENTS.md`、市场任务主入口及[研报附录](../skills/market-tasks/references/research-and-digests.md)，核对跨日去重、私有云盘 SHA、独立审计、临时 PDF 清理、发布与配图 |
| 独立工具 | 堆量、宽幅各查 `recurring-contract.md` 与短卡测试。期权、调研、筹码、分笔查注册及归档。`scripts/tools/course_models.py` 同步索引和 `scripts/tests/test_course_models.py`，核对事实日、时槽、盘后日线和缺口，不新增调度或推送 |

- `scripts/cli/backtest.py`、`backtest`、`scripts/backtest/`、`/api/backtest/` 与 `web/src/pages/BacktestWorkbench.tsx` — `market-tasks`、[回测协议](../../docs/backtest/README.md)、`test_cli_smoke.py` 及 `scripts/tests/backtest`。核对 JSON 限长、重复键、模式默认值、本次回执、归档版本、时点、本机访问、禁推和禁写业务数据。改动 `backtest scorecard`、`/api/backtest/scorecards`、`/api/backtest/scorecards/{score_id}` 或 `/api/backtest/scorecards/{score_id}/report` 时，同步核对归档全量验签、环境可见性、日期与时槽、名单缺口和页面脚本限制。固定查看入口与策略目录改动须同步检查报告目标、标准成绩选择、派生页失败回执、模型接入说明及 `test_report_home.py`。`backtest signals` 和 `--sync-signals` 同步核对独立研究库、原档与复算、历史版本、T+10、`test_signal_history.py` 和 `test_signal_reader.py` 及 [历史库说明](../../docs/backtest/signals.md)。核对 CLI 和 API 策略目录的 `standard_scorecard`，研究、组合、优化及计分均须验证 `signal_source`、按日回读、缺档与未来反馈隔离。另查主项目晚间入口、同日钉钉摘要、原名单与复算分列、重复发送保护和真实送达状态，手工验证禁推。

调整 [存储维护](../../docs/storage-maintenance.md) 的范围、交易日窗口或周日时钟时，同步维护索引、launchd 模板、运行说明及 `test_storage_maintenance.py`。

## 必须执行的检查清单

1. 对照实际命令、路由、Skill 和附录，查遗漏、重复、归属及链接。固定测试样例不能代替索引核对。
2. `db` 更新 `ALL_SKILL_COMMANDS` 和注册断言。新增顶层命令必补 `ARCHITECTURE_COMMANDS`，覆盖各模式、最简及完整参数，用 `parse_args()` 验证。
3. 按[开发流程](dev-workflow.md)隔离验证写入确认、`--input-by`、`--dry-run`、`--no-push` 和失败语义。文档验证不启动正式任务、不写业务数据、不推送。

## 验证命令

```sh
make check-agents
make commands-check
scripts/project-python -B -m pytest -q scripts/tests/test_cli_smoke.py scripts/tests/test_agent_symlinks.py scripts/tests/test_check_agents.py scripts/tests/test_doc_hygiene.py
git diff --check
```

命令索引确需更新且获授权才跑 `make commands-doc`，随后复查。后端逻辑跑 `make check-scripts`，Web 跑 `make check-web`，跨层跑 `make check`。

## 验证报告

报告索引、规则、Skill、UI、链接和自动化配置的核对结果，列出验证命令、通过数与失败或未验项。
