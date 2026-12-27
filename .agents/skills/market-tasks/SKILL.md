---
name: market-tasks
description: 查看或执行交易系统的盘前盘后任务、盘中监控、市场统计、选股扫描、情绪核心跟踪、公众号与研报摘要。单接口失败、运行健康和受限补采交给 ingest-inspector。
metadata:
  version: "1.15"
---

# 市场任务

先读[仓库现行规则](../../../AGENTS.md)，按用户目标和命令定位下方一个主题，只读相应附录中的相关小节。跨任务时按实际依赖补读。自动化明确要求全文读取的文件仍须完整读取。

## 执行前

1. 区分查看归档、预览、正式执行、历史补跑、明确发送。查看已有结果优先读快照和回执，不启动采集。
2. 按上海时间核对事实日、交易日历、采样窗口、最新批次和并发。按各任务自身日历执行，留意交易日前夜、周末快讯及自然日窗口。
3. 从仓库根目录用 `scripts/project-python scripts/main.py` 加子命令。独立 Python 工具也用 `scripts/project-python`。按需查 `--help` 和[命令索引](../../../docs/commands.md)。
4. 写入用标准入口，显式带 `--input-by` 和实际请求者。手工用 `USER`，已有自动化沿用各自身份。缺少所需参数时先核对专用入口，不能伪造审计字段或手改 SQLite、YAML、JSON。
5. 核对模式的真实副作用。`--no-push` 仍可能落库、改池或覆盖报告，`--json` 仅在部分命令中代表预览。先确认历史覆盖影响和授权，手动回验不补发历史。
6. 已有调度继续使用原 runner。不要并行启动第二份任务、恢复旧 `schedule` 或另建定时器。自动化只执行其授权步骤，不顺带执行同一附录的其他任务。

项目以当前目录可用的命令和已部署版本为准。若入口、选项或所需能力在该版本缺失，保留未核验状态，不换工作树执行，不用旧流程替代。

## 发送与写入边界

- 暂停钉钉的报告清单以 `AGENTS.md` 顶部为准。保留采集、计算和本地归档。手工补跑也遵守，不能用可发送的默认命令、旧示例或报错重推绕过。
- 盘后主报告、涨停溢价回填、严重异动反馈和关注池日报沿用现行禁推设置。观察池异动暂停，核心关注到价提醒保留。盘后、晚间不自动导出 Obsidian。
- 两融与指数联动、板块相关性、宏观快讯补跑使用对应的 `--no-push`。区分 07:00 盘前简报和独立的 `morning-brief`。两日与每周交易复盘仅本地交付。
- 其他任务沿用各自的发送条件、渠道和去重规则。真实链路测试须单独授权。不得在报告中披露凭据、完整慧博 URL 或账户明细。
- 原始采集、研究候选、人工确认、入池和计划分开。只读分析不触发业务写入。区分 `[事实]`、`[判断]`，不给买卖建议、目标价或仓位结论。

## 盘前、盘后与归档

读[基础任务](references/base-market-runs.md)。按需查下列条目。

| 用户目标 | 入口或关键词 |
| --- | --- |
| 看市场看板、盘后摘要或信封 | `market-open`、`market-json`、`market-envelope` |
| 盘前采集、盘后整批、晚间、关注池 | `pre`、`post`、`evening`、`watchlist` |
| 核对自动调度、手动导出 | `schedule`、`obsidian` |
| 海外资产、次新股、低价股、中字头 | 跨资产快照、`ipo_effect`、`low-price-effect`、`zhong_prefix_effect` |
| 行业增量、调整风险、Top20 次日反馈 | `sector_increment`、`sector_adjustment_risk`、`top20_feedback` |
| 监管异动、盘面跟踪、公募募集 | `regulatory`、`market_followup`、`fund_subscription` |

## 盘中与提醒

读[盘中监控](references/intraday-monitor.md)。竞价、连续竞价、收盘补取和盘后回放分开核对。

| 用户目标 | 入口或关键词 |
| --- | --- |
| 固定价位新增、续期、停用、查回执、补齐跨年交易日历 | `intraday-monitor rule`、`status --all`、`intraday-monitor sync-calendar` |
| 均线、涨跌幅、封开板、百亿涨停 | `intraday-monitor check`、新鲜度、去重账本 |
| 四指数成交额放量、十点环境 | `index-volume`、`opening_environment` |
| 竞价、十分钟采样、异动与关键位 | 技术课采集、`intraday-events` |
| 半小时盘面、板块持续性 | `intraday-summary` |
| 尾盘强势股、断板反包开盘复核 | 转[股票扫描](references/stock-scanners.md)的 `tail-scan`、`board-break` |

## 市场统计与联动

手动对照已确认计划、跨资产共振、指定股票趋势形态和历史相似日时，使用[个人交易看板](../../../docs/trade-dashboard.md)。仅本机离线核验，检查覆盖与缺口，不接真实账本，不调整评分或自动化。

读[市场统计](references/market-observability.md)，按命令搜索对应小节。

| 用户目标 | 入口或关键词 |
| --- | --- |
| 成交额集中度、容量与区间涨幅 | `volume-watch` |
| 前复权历史新高、历史天量 | `new-high`、`volume-record` |
| 板块相关性、拥挤度、均线标签和价量共振 | `sector-correlation`、`sector-crowding` |
| 两融联动、指数择时、微盘股 | `margin-index-correlation`、`market-timing` |
| 银行和红利低波回撤、卖出阶梯、稀缺周线、DRAM 报价 | `value-watch`、`dram-price` |

## 本地回测

- [选股信号历史库](../../../docs/backtest/signals.md)用 `backtest signals --date YYYY-MM-DD --json` 只读查询，或打开 `data/reports/backtest/signals.html`。23:20 收尾以 `--sync-signals` 先导入再读库计分，核对 `signal_history` 和批次覆盖。原档、复算、复核和事件分开。
- 手动核验[周线回撤](../../../docs/backtest/README.md#周线回撤单日复算)用 `backtest weekly-dip --date YYYY-MM-DD --no-push --json`，只读现有本地数据。已收周和未收周分列，核对覆盖和选股风险缺口，不写库、不补采、不推送。

- 优先给[本机看板](../../../docs/backtest/scorecard.md#固定看板)的稳定入口 `data/reports/backtest/dashboard.html`。核对事实日、标准批次、校验异常及 `view_errors`。新模型按[接入步骤](../../../docs/backtest/strategy-guide.md)明确注册，验证名单、时点、历史覆盖和实际运行版本。主项目 23:20 原任务收尾生成成绩并按开放日发送一条钉钉摘要，核对同日档案和送达回执。CLI、工作台和手动回放禁推，禁止补发或另建时钟。

- 先 `backtest list --json`，用 `backtest inspect --strategy board-break --start YYYY-MM-DD --end YYYY-MM-DD --json` 核实覆盖，日期按上海时间。主项目的实验、优化和成绩单直接读库，核对 `signal_source=signals.sqlite3`，缺档留缺。目录的 `standard_scorecard` 区分日更与补充策略。详见[本地回测](../../../docs/backtest/README.md)。
- `backtest run`、`backtest optimize` 显式带 `--input-by USER --no-push`，仅写独立实验包。`backtest list --runs` 查记录，`backtest compare --runs ID1 ID2` 校验后并列。固定禁止推送、联网补采及重问历史 AI。
- `board-break` 优先。本地 `daily-leaders` 候选稿、`trend-leader` 当日启动、`emotion-leader` 新增二连板以原档为准，含盘后策略选 `--cohort all` 和次日窗口。部分覆盖须显式选择并注明。人工入口 `/backtest` 复用同一协议，仅本机访问，不经业务写入。
- 分列独立信号反馈、实际约束模拟、历史留出。先核对输入版本、同榜分母、时点、未平仓及未到期样本。实验参数不得转写交易计划。

## 个股扫描与情绪核心

读[股票扫描](references/stock-scanners.md)。核对筛选范围、可判定数、未判定数、命中数和各自原因。

| 用户目标 | 入口或关键词 |
| --- | --- |
| 趋势主升、月线观察与历史验证 | `trend-leader`、`monthly-pattern` |
| 串阳首阴、形态篇、均线二波 | `string-yang`、`pattern-scan`、`ma-breakout` |
| 低位分型、突破后缩量首阴与二阴 | `julei_fractal.py`，先查两组正式日档和发送回执 |
| 断板反包盘后 PK、尾盘、开盘复核 | `board-break daily`、`tail`、`open-review-5m`、`open-review` |
| 情绪变化、核心生命周期、负反馈修复 | `emotion-leader`，另见下方固定流程 |
| 尾盘强势股、每日最票候选与确认 | `tail-scan`、`daily-leaders` |
| 七天横盘、低位换手再突破、严重异动反馈 | `no-new-low`、`bottom-rebreak`、`shock-feedback` |

### 每日盘后情绪变化与核心生命周期分析

1. 必读股票扫描附录中 `emotion-leader` 小节。上海当日经只读日历核实为非开放日时回复“非交易日，已跳过”，不扫描、不写报告、不推送。日历缺失单列。
2. 开放日运行 `scripts/project-python scripts/main.py emotion-leader daily --date YYYY-MM-DD --no-push --max-rows 12 --input-by codex_automation`。默认增量，自然回退全量，日常不加 `--full-refresh`。
3. 核实 `data/reports/emotion-leader/YYYY-MM-DD.md` 和同名 JSON。按[本机核对](../../../docs/automation-local-checks.md)使用 emotion 的只读摘要，保留原五段解读。计算缓存与比较基线分开，比较只认严格上一开放日同口径 JSON，缺失写“无可比基线”。
4. 只读当日 `daily/YYYY-MM-DD/post-market.yaml` 的 `raw_data.board_break_feedback`。不得补跑、推送或另写业务数据，唯一产物是上述标准报告。
5. 按原自动化核对市场、梯队晋级、生命周期、前 12 核心反馈、20 开放日高度突破、负反馈修复及断板股弱转强。分开判断止跌和新周期，按原阶段标签、五段格式和本地链接交付。

## 资讯与摘要

- [资讯采集](references/ingestion-and-feeds.md)涵盖公众号 WeRSS 白名单 `wechat-teacher-feed`、行业推荐 `recommend`、宏观快讯 `macro-flash`、盘前早报 `morning-brief` 和事件日历 `prefetch-calendar`。
- [研报与摘要](references/research-and-digests.md)涵盖慧博深读、首次覆盖、评级变化和行业趋势 `research-digest`、业绩预告快报 `earnings-digest`、交易认知汇总 `cognition-digest`。

### 每日慧博研报速读（Computer Use）

完整读取 `AGENTS.md`、本文件和[研报速读附录](references/research-and-digests.md)。先 `should-run`，跳过即结束。只用本轮终端地址采集。下载前查重，复用已核实的 Google Drive 原件，仅新篇经终端逐篇核题下载。PDF 只归档到用户指定的私人云盘目录，云端核实后清理本地副本。独立审计通过后才可正式阅读与发布，部分发布须用户当次明确允许。禁止旧 runner、直连下载和 `--resume`。核对本轮云盘归档、清理、Reader、发布回执和配图，不重复推送。其他摘要命令不属于此自动化。

## 验收与交接

1. 核对日期、来源、样本分母、原始回包和报告。盘前盘后检查 `daily/YYYY-MM-DD/` 及对应摘要或信封。区分归档成功、送达成功与跳过，退出码不能代替回读。
2. 区分未执行、待披露、有效空值、降级、`partial`、`source_failed` 和未计算。缺口不补零，备源有效时说明范围。保留原批次失败和修复后覆盖。
3. 接口失败、卡住、健康检查和补采转 [ingest-inspector](../ingest-inspector/SKILL.md)。既有 20:40 校验任务按[运行健康](../../../docs/operations-health.md)先核批次与并发，限时一次受限补采并复验，禁止整批补跑、逐项再试或推送。
4. 观点录入转 [record-notes](../record-notes/SKILL.md)，正式复盘转 [daily-review](../daily-review/SKILL.md)，命令、代码或调度异常转[仓库维护](../repo-maintenance-workflows/SKILL.md)。
5. 报告任务、事实日、模式、关键结果、本地产物、覆盖缺口与实际送达状态。专项自动化有固定交付格式时按其要求。
