# 交易系统 - A股/港股短线交易分析

基于「三位一体」+「四维度短线交易法」体系的交易分析系统。

## 最常用 5 个命令

```bash
make bootstrap   # 首次安装依赖 + hooks
make doctor      # 检查本机环境是否齐全
make check       # 前后端全量检查
make dev         # 一键启动前后端开发服务
make today-close # 跑今天的收盘后主流程
```

更完整的命令表见 [Quick Commands](#quick-commands)、[commands.md](docs/commands.md) 和 [commands.json](docs/commands.json)。高频入口优先看 [commands.md](docs/commands.md#每日高频)。`make check-agents` 只读核对 [AI 协作入口](AGENTS.md)、技能索引、规则及链接，详见 [巡检说明](.agents/ai-workflow-audit.md)。

## 运行入口与推送偏好

- **统一解释器**：仓库根目录用 `scripts/project-python scripts/main.py` 加子命令；工具、测试和定时脚本同样使用 `scripts/project-python`。
- **暂停钉钉自动推送**：盘后主报告、涨停溢价回填、严重异动反馈、关注池日报、两融与指数联动、板块相关性、宏观快讯、07:00 盘前简报均暂停钉钉自动推送，采集、入库与本地归档照常；手工补跑遵守相同偏好（除非明确授权）。08:00 `morning-brief` 独立运行。
- **提醒与交付边界**：观察池异动提醒暂停，保留行情和核心关注的到价、止损、涨跌停提醒。盘后与晚间停用 Obsidian 自动导出（需要时手动 `make today-obsidian`）。两日及每周交易复盘仅在本地交付，账户与账本明细不外发。手动回验不补发历史。

完整 Agent 协作约束、自动化时窗与写入护栏见 [AGENTS.md](AGENTS.md) 与 [Skills 依赖索引](.agents/skills/INDEX.md)。

[宏观快讯](.agents/skills/market-tasks/references/ingestion-and-feeds.md#宏观快讯速读macro-flash)只做本地归档。归档分别记录采集、命中和计划展示数量，保留窗口内全部已取得快讯的分类证据。实际发送状态单独见 `push_status`。

## 按角色上手

### 开发者

先按[分支与运行目录管理](docs/branch-management.md)核验主线和工作树，再查[架构蓝图](docs/architecture/tradesystem-blueprint.md)。开发、发布与本机部署分别验收。

- `make bootstrap`
- `make doctor`
- `make check`
- `make check-agents`
- `make dev`

### 日常使用

- `make today-open`
- `make today-close`
- `make today-watchlist`
- 需要导出到 Obsidian 时手动运行 `make today-obsidian`。

### 维护者

- `make db-init`
- `make db-sync`
- `make db-reconcile`
- `make today-ingest-inspect`
- `make ingest-health`

## 专题能力与说明索引

具体口径、覆盖边界、失败语义与验收规则均沉淀在各自专题文档（单一真源），本表仅作入口索引：

| 领域 | 专题文档 | 说明 |
| --- | --- | --- |
| 盘中监控 | [盘中价位规则](docs/intraday-price-rules.md)、[指数分时放量](docs/index-volume-monitor.md)、[十点环境观察](docs/opening-environment.md)、[盘中异动](docs/intraday-events.md)、[盘中半小时扫描](docs/intraday-summary-report.md)、[技术课盘面采集](docs/course-market-collection.md) | 价位登记簿/回执、四指数 5/15 分钟放量、10 分钟异动、09:15–09:24 竞价与常规时槽 |
| 断板与最票 | [断板反包盘后](docs/board-break-rebreak.md)、[断板盘中复核](docs/board-break-intraday.md)、[每日最票就绪检查](docs/daily-leaders-readiness.md)、[每日最票精简稿](docs/daily-leaders-compact.md) | 双分支全候选 PK、09:35/09:40/14:50 交接、21:00 就绪检查 |
| 盘后统计与广度 | [盘面跟踪与个人复盘](docs/market-followup.md)、[创业板指历史权重](docs/chinext-weights.md)、[连板股票池](docs/consecutive-pool.md)、[连续跌停](docs/consecutive-limit-down.md)、[市场广度（±5%）](docs/market-strength.md)、[中字头赚钱效应](docs/zhong-prefix-effect.md)、[两融明细披露](.agents/topics/operations.md#公告与两融披露)、[上证日均线](docs/shanghai-index-ma.md) | 20:00 盘后主链及 21:55 盘面跟踪产物；次新股、低价股与历史天量明细见 [market-tasks](.agents/skills/market-tasks/SKILL.md) |
| 板块、趋势与反馈 | [容量趋势](docs/capacity-trend.md)、[强势股次日反馈](docs/strong-stock-feedback.md)、[题材启动与反馈](docs/theme-launch.md)、[涨停回撤证据](docs/limit-pullback-evidence.md)、[波段证据卡](docs/wave-evidence.md)、[量能与缺口](docs/review-volume-gap.md)、[板块调整风险](docs/sector-adjustment-risk.md) | 盘后只读统计与正式复盘消费；「板块核心联动」已停用，仅保留[旧档口径](docs/sector-core-linkage.md)供历史核验 |
| 回测、选股与风控 | [本地量化回测](docs/backtest/README.md)、[每日成绩单](docs/backtest/scorecard.md)、[统一信号历史库](docs/backtest/signals.md)、[盘后六组形态复核](docs/shape-pilot.md)、[选股风险过滤](docs/selection-risk.md)、[大阴线突破提醒](docs/shape-review.md)、[过大阴突破跨日跟踪](docs/yin-break-tracker.md) | 独立回测与成绩看板、六组匿名复核、立案/退市/避雷风险过滤、涨停次日放量大阴线突破与五线跨日跟踪 |
| 手写复盘、运维与存储 | [手写复盘规范](.agents/skills/daily-review/references/handwritten-review.md)、[运行健康](docs/operations-health.md)、[存储维护](docs/storage-maintenance.md)、[公募新基金募集](docs/fund-subscription-collection.md)、[OpenAI API 接入](docs/openai-api.md) | `data/handwritten-review/index.html`、`ops_health.py`、每周透明压缩与容量巡检、公募募集归档、纯文本 LLM 切换 |
| 课程模型与独立研究 | [独立研究与摘要](.agents/topics/research.md) | 期权、调研、筹码、分笔、课程模型、公众号与慧博研报只读边界 |

### 复盘日期与信号覆盖

- 板块节奏按所选事实日回看。5 日区间收益用同一板块指数在完整交易日窗口的收盘价计算；上榜日涨幅合计与上榜天数另列；缺榜和缺行情分别标明覆盖。
- 择时页区分当时留存的跌停计数与盘后已核验的非 ST 跌停数。[上证日均线](docs/shanghai-index-ma.md)使用对应 SSE 开放日，按窗口标注缺口。历史持仓使用所选日的名单、收盘和盈亏；板块资金流向按来源顺序展示并换算为亿元，小于 0.01 亿元的非零金额保留有效位，同单位字段冲突时显示缺口。
- 盘后港股指数现货按事实日展示点位；若仅取得 3033.HK，其收盘以独立 ETF 行和港元展示。旧档缺行情日期证据时标未核验。
- 查看个股提醒最后一次成功计算及所用行情时间，运行 `scripts/project-python scripts/main.py intraday-monitor status --all --json`。盘中行业前后五按相对涨跌幅排名；断板反包区分上涨家数占比和涨跌家数比。开盘啦 ETF 摘要对照同口径披露的连续天数、申赎金额及价格区间变化。
- 市场概览和复盘情绪图以页面所选日期为趋势终点。行业和概念跌幅榜读取当日归档的跌幅前五，旧档缺榜时显示缺口。
- 形态扫描同时给出候选总数、可判定数、未判定原因与命中数。区间因子冲突时先查同日归档，仍有分歧再按[整段日线核验规则](docs/capacity-trend.md)处理，无法证实的保留缺口。
- 完整盘后归档可包含后来取得的次日溢价、晋级和人气股反馈。`GET /api/post-market/{date}?as_of=YYYY-MM-DD` 可按观察日截断这三项，返回的 `t1_feedback_dates` 列出原交易日与反馈日；盘后文件与数据库的三项反馈可用 `db reconcile` 对账。
- 四指数盘中监控按每个五分钟时段的最后一份回执统计实时覆盖，可用 `scripts/project-python scripts/tools/index_bar_archive.py --coverage --start-date YYYY-MM-DD --date YYYY-MM-DD` 回看。每日最票补采与发布条件见 [每日最票就绪检查](docs/daily-leaders-readiness.md)。

### 盘后采集核验与行情校验

- 在 Web 的「采集」页查看[运行健康和单项补采](docs/operations-health.md)。手动执行和重试会向已配置的数据源取数并写入归档。运行 `make ingest-health DATE=YYYY-MM-DD DAYS=7` 只读对照 SSE 日历、当前默认盘后接口和原始回包的日期、来源、哈希与行数（按上海时间 20:00 起算应跑任务，无运行时失败率为 `null`，日历不全或库未初始化标未核验）。
- 全市场 `daily` / `daily_basic` 按事实日分页至空页，仅合并字段完全相同的重复记录；错日、同码冲突、翻页无进展或 2025 年起非空快照不足 5,000 代码 / 恰好满页且有重复时换页长复验，仍异常则拒收。仅同日有明确全天停牌证据且无交易的证券可解释行情缺口，统计分母只计有效样本。
- 北交所两融明细若融资偿还额为 `-1`，保留异常原值、对应字段置空，整批标 `partial` 并暂停排名；已核验的完整旧回包受保护。
- 申万行业 60 分钟窗口不完整时，尝试同一指数连续 30 个开放日的 240 根半小时线逐日聚合并在复盘重算，权限不足时停止重复请求；同花顺概念缺同口径来源保留缺口，多周期无有效样本显示未计算。历史报告不自动改写。

## 本地量化回测与形态复核

- [低位分型 K 线](docs/julei-fractal.md)随工作日 22:45 形态入口独立检查。首阴和二阴分组推送、分组计分，二阴再逐日跟踪十个交易日。

- **本地量化回测**：使用 `scripts/project-python -B scripts/main.py backtest list|inspect|scorecard|signals|run|optimize|compare`。23:20 原任务从[统一信号历史库](docs/backtest/signals.md)导入名单并计分，仅主项目 23:20 原任务收尾按开放日发一条[钉钉摘要](docs/backtest/scorecard.md#钉钉日报)；手工生成须 `--input-by USER --no-push`，本机看板位于 `data/reports/backtest/dashboard.html`。详见 [回测协议](docs/backtest/README.md)、[成绩单与固定看板](docs/backtest/scorecard.md)、[样本与限制](docs/backtest/score-validation.md) 与 [新增选股模型](docs/backtest/strategy-guide.md)。
- **每周存储维护**：[存储维护](docs/storage-maintenance.md)保留最近 10 个已结束交易日原始文件并对较早快照透明压缩，巡检汇总见 `data/runs/storage-maintenance/latest.md`（不自动删除副本或清空外部缓存）。
- **盘后六组形态复核**：[盘后形态复核](docs/shape-pilot.md)覆盖二波、宽幅震荡、堆量与缩量、串阳首阴、断板反包观察与均线突破后首次回踩（工作日 22:45 匿名量价复核，仅落本机 `data/reports/shape-pilot/index.html`、不推送，月预算上限 40 美元；只读查费用与覆盖用 `scripts/project-python -B scripts/tools/shape_pilot.py summary`）。
- **选股风险过滤**：[本机过滤依据](data/reports/selection-risk/index.html)按可核公告长期过滤立案/证券监管调查/严重违规、退市风险提示、ST 与开盘啦「避雷啦」已核名单，不回写历史信号、持仓、关注池或计划（详见 [范围、时点和缺口](docs/selection-risk.md)）。
- **课程扫描与大阴线突破**：
  - 复权因子整表首次分页遇到完全相同的重复行时，改用每页 4,000 行从头读取一次。新批次须读到空页、证券唯一、覆盖首批全部记录，且与当日上市名单（含停牌）一致。冲突行、无进展的重复页和超时仍报缺口。大阴线扫描在 `history_audit.factor_rechecks` 记录成功复查的日期。
  - 本机盘中定时任务通过 `fetch_slot_quotes` 保留首批有效报价。首批成功但部分股票缺行、时间缺失或仍停留在更早分钟时，在目标分钟第 18 秒起只对这些股票补查一次。距下一分钟不足 12 秒不再发起。整批失败直接报缺口，跨分钟返回、未来报价和同码冲突不计入有效样本。
  - 同花顺成分快照若整批核验失败，注册中心继续尝试已启用的同花顺开放平台。0823 当日扫描只对缺少有效快照的板块尝试该备源，逐板保留来源。历史日仍仅认同日归档。
  - 涨停次日放量大阴线突破（1～3 板涨停次日放量 ≥2 倍阴线实体跌 ≥3%、总市值 ≤200 亿，40 交易日内首次收盘突破大阴线复权最高价且收阳涨 >5%）由 `scripts/project-python scripts/tools/course_models.py yin-break --date YYYY-MM-DD`（盘中 `--mode live`）及 `backtest yin-break --days 5 --end-date YYYY-MM-DD` 核验（显式 `--save --input-by USER` 才写本地报告，缓存复用 `data/reports/course-models/.cache/yin-day-v1/` 并隔离停牌 `-100%` 占位行，口径见 [突破提醒](docs/shape-review.md)）。
  - [过大阴突破跨日跟踪](docs/yin-break-tracker.md)纯本地跟踪课程模式三标准突破与一字板次日反包变体的五条前复权关键位（阴高、阴实、突低、MA5、MA10）与阶段流转，不推送、不写业务库。看板位于 `data/reports/course-models/yin-break-tracker/index.html`，查询用 `scripts/project-python -B scripts/tools/yin_break_tracker.py status`。
  - 0811 梯量与二波、0823 平台首破本地只读回放：`scripts/project-python -B scripts/tools/course_0811.py --date YYYY-MM-DD --no-push` 与 `scripts/project-python -B scripts/tools/course_0823.py --date YYYY-MM-DD`（仅在长窗缺末日时校验末根并记录 `close_source`，退出码 2 查覆盖与缺口）。

## 目录结构

```text
tradeSystem/
├── AGENTS.md                 # AI 协作主入口（规则、推送、自动化边界）
├── CLAUDE.md                 # Claude 入口（导入 @AGENTS.md 与客户端加载差异）
├── README.md                 # 本文件
├── .agents/                  # Skills、规则与专题真源（.cursor / .claude 软链接指向此处）
├── docs/                     # 专题口径、命令索引与体系文档
├── templates/                # 模板文件（daily-review.yaml / trade-log.yaml）
├── config/                   # 静态配置（sectors / styles / calendar）
├── daily/                    # 每日复盘数据（YAML 归档）
├── tracking/                 # 持续跟踪数据（主线 / 情绪 / 关注池）
├── data/                     # 运行时数据（.gitignore，含 SQLite trade.db 与报告）
├── scripts/                  # Python 业务脚本（CLI / DB / Ingest / Services / API / Collectors / Providers / Backtest / Tools / Tests）
└── web/                      # React 前端（Vite + Tailwind CSS）
```

## 快速开始

### 1. 安装依赖

后端使用 Python 3.12（Mac 需先装好 `python3.12`）。安装命令会新建虚拟环境、校验依赖与绘图模块后原子切换。

```bash
make bootstrap-python
make doctor

# 从仓库根目录调用 CLI
./scripts/project-python scripts/main.py --help

# React 前端依赖
cd web && npm install && cd ..
```

可用 `make bootstrap-python PYTHON_BASE=/path/to/python3.12` 指定基础解释器，离线包使用 `PIP_NO_INDEX=1 PIP_FIND_LINKS=/path/to/wheels make bootstrap-python`。

### 2. 初始化数据库与本地开发

```bash
make db-init   # 初始化 SQLite 数据库并导入历史 YAML
make dev       # 一键启动前后端（或分别运行 make dev-api / make dev-web）
```

| 地址 | 说明 |
| --- | --- |
| http://localhost:5173 | Web 前端（仪表盘、市场看板、复盘工作台、计划工作台、资料工作台、采集、回测、查询中心等） |
| http://localhost:8000/docs | FastAPI 自动生成的 API 文档 |
| http://localhost:8000/api/health | 健康检查 |

> 前端已配置 `/api/*` 代理，无需手动处理跨域；前后端均支持热重载。

草稿保存或确认遇到版本冲突时，先复制要保留的输入，再点「重新载入最新草稿」核对。不会自动确认。

计划工作台中，同一份正式计划在「诊断」和「复盘」之间切换时会保留未保存的修改和复盘总结。切换不会自动保存或提交。更换计划、日期或离开页面前，请分别保存计划、提交复盘。

### 3. Quality Gates 与测试

```bash
make check          # 等价于 bash check.sh（前后端全量 + commands-check）
make check-scripts  # 命令索引、协作入口、编译、pytest 和历史回归用例核对
make check-web      # 等价于 bash check.sh --web（cd web && npm run check）
make check-agents   # 只读检查 AI 协作入口、规则、技能与链接
make hooks-install  # 启用本地 .githooks/pre-push
```

每次推送和 PR 都运行 [Web 检查](.github/workflows/web-check.yml) 和 [脚本检查](.github/workflows/scripts-check.yml)。后者在 CI 另跑 Ruff 和 macOS 原生 plist 校验。[历史回归说明](.github/ci-regressions.md)列出复验方法、未覆盖项和测试迁移步骤。

## Quick Commands

### 高频摘要

- 首次安装：`make bootstrap`、`make doctor`、`make hooks-install`
- 每日流程：`make today-open`、`make today-close`、`make today-ingest-inspect`、`make today-ingest-health`
- 开发启动：`make dev`、`make dev-api`、`make dev-web`
- 核心页面：`make market-open DATE=YYYY-MM-DD`、`make review-open DATE=YYYY-MM-DD`、`make plan-open DATE=YYYY-MM-DD`、`make commands-open`
- 查询与运维：`make holdings`、`make holdings-refresh DATE=YYYY-MM-DD`、`make watchlist`、`make notes-search KEYWORD=主线`、`make db-sync`
- 采集与计划：`make ingest-run-post`、`make ingest-inspect DATE=YYYY-MM-DD`、`make ingest-health DAYS=7`、`make ingest-reconcile`、`make plan-draft`、`make plan-diagnose PLAN_ID=plan_xxx`

完整命令清单见 [commands.md](docs/commands.md)、[commands.json](docs/commands.json) 或执行 `make help`。新增命令优先更新 [Makefile](Makefile) 并运行 `make commands-doc`（`make check` 自动执行 `make commands-check`）。

### 底层 CLI 速查

```bash
# 盘前 / 盘后（post 含晚间任务并双写 daily_market）
scripts/project-python scripts/main.py pre --date YYYY-MM-DD
scripts/project-python scripts/main.py post --date YYYY-MM-DD

# 采集底座与数据库
scripts/project-python scripts/main.py ingest list-interfaces
scripts/project-python scripts/main.py ingest run --stage post_core --date YYYY-MM-DD
scripts/project-python scripts/main.py ingest inspect --date YYYY-MM-DD --json
scripts/project-python scripts/main.py ingest reconcile --stale-minutes 5 --json
scripts/project-python scripts/main.py db holdings-refresh --date YYYY-MM-DD --json
scripts/project-python scripts/main.py db sync
scripts/project-python scripts/main.py db reconcile

# 交易计划与资料
scripts/project-python scripts/main.py plan draft --date YYYY-MM-DD
scripts/project-python scripts/main.py plan show-draft --draft-id draft_xxx --json
# 人工确认后将 VERSION 换为已核对的 draft_version。
scripts/project-python scripts/main.py plan confirm --date YYYY-MM-DD --draft-id draft_xxx --expected-version VERSION --input-by USER --json
scripts/project-python scripts/main.py plan diagnose --date YYYY-MM-DD --plan-id plan_xxx --json
scripts/project-python scripts/main.py knowledge list

# 历史天量与月线观察池（完整口径见 .agents/skills/market-tasks/references/）
scripts/project-python scripts/main.py volume-record daily --date YYYY-MM-DD --input-by USER --dry-run --json
scripts/project-python scripts/main.py monthly-pattern daily --input-by USER --dry-run
scripts/project-python scripts/main.py monthly-pattern pool --status active
```

API 路由完整清单见 [Skills 依赖索引](.agents/skills/INDEX.md#api-端点依赖表)。

## 定时任务与环境配置

### 本机生产调度（macOS launchd）

本机生产定时任务以 [deploy/launchd/README.md](deploy/launchd/README.md) 为准。核心盘前/盘后与行业推荐主节点（上海时区）：

| 时间 | 频率 | 本机 launchd 入口 | 说明 |
| --- | --- | --- | --- |
| 07:00 | 工作日 | `deploy/launchd/today-runner.sh pre` | 盘前简报（排除钉钉渠道，采集归档及其他已启用渠道照常） |
| 07:10 | 工作日 | `deploy/launchd/recommend-runner.sh daily` | 行业推荐日报（最近 3 自然日） |
| 08:45 | 交易日 | `deploy/launchd/system-preflight-runner.sh` | [盘前系统健康检查](docs/operations-health.md#盘前与收尾检查)，只读本机证据 |
| 20:00 | 工作日 | `deploy/launchd/today-runner.sh post` | 常规盘后主流程（含晚间任务与双写）+ 炸板明细、竞价、题材扩散与分钟回放等专项步骤 |
| 20:00 | 周日 | `deploy/launchd/recommend-runner.sh weekly` | 行业推荐周报（最近 7 自然日） |
| 23:20 原任务收尾 | 交易日 | `deploy/launchd/no-new-low-runner.sh` | [全系统运行质量检查](docs/operations-health.md#盘前与收尾检查)，复用原时钟 |

### VPS / 远端同步部署（与本机分离）

- VPS 环境若需在盘后自动执行 `git pull` → `main.py post` → 提交并推送 `daily/`、`tracking/`，使用专用脚本 `bash scripts/sync_data.sh`（需已配置 SSH deploy key）。
- **切勿用 `scripts/sync_data.sh` 替代本机 `deploy/launchd/today-runner.sh post`**：前者会触发远端 Git 提交/推送，且不包含本机 runner 中的分钟、竞价、题材扩散等后续专项采集。
- 请勿同时启用 launchd 与 `main.py schedule`（APScheduler），以免重复写文件或重复推送。

### 环境与渠道配置

- **基础环境**：复制 `scripts/.env.example` 为 `scripts/.env`，填入 `TUSHARE_TOKEN` 与推送凭据。采集阶段自动临时清除 `HTTP_PROXY`/`HTTPS_PROXY` 避免 Tushare 误走代理（必须走代理时设 `TRADESYSTEM_USE_HTTP_PROXY=1`）。
- **LLM 配置**：默认走 Antigravity CLI（`ANTIGRAVITY_BIN`、`LLM_TIMEOUT_SECONDS`、`LLM_MODEL`）；纯文本分析也支持 OpenAI 官方 API（`LLM_PROVIDER=openai`、`OPENAI_API_KEY`、`LLM_MODEL`，详见 [OpenAI API 接入](docs/openai-api.md)）。
- **多渠道推送**：钉钉使用 `DINGTALK_WEBHOOK_TOKEN` / `DINGTALK_WEBHOOK_SECRET`；亦支持 Discord、企业微信并行配置（`scripts/config.yaml` 中 `push.*` 段，凭据写入 `scripts/.env`）。
- 钉钉和企业微信仅凭 HTTP 200 和整数 `errcode=0` 确认推送成功。

## 同花顺自选

独立 CLI 可在本机扫码登录，按需拉取同花顺账号的全局自选和各分组成员。会话只保存在本机 `tmp/ths-watchlist/`，与交易系统关注池分开。首次安装使用独立的 Python 3.12 环境。已有旧版 `.runtime/python/ths-watchlist`（2.0.2）也能使用。新版目录存在时只使用 2.0.5，版本校验或登录复验失败会停止。

```bash
uv venv --python 3.12 .runtime/python/ths-watchlist-2.0.5
uv pip install --python .runtime/python/ths-watchlist-2.0.5/bin/python 'https://files.pythonhosted.org/packages/51/ea/455a7ef62d3454b72dfe74115ce849e3b8840fb72acb1beb72bf429a8899/thsdk-2.0.5.tar.gz#sha256=eb544f9ff1705f2cea2cc28b38b4aa2c84b4050e95c6c6272cc82d1b30bada66' pandas==2.3.3
```

```bash
scripts/project-python scripts/tools/ths_watchlist.py check
scripts/project-python scripts/tools/ths_watchlist.py login --input-by USER
scripts/project-python scripts/tools/ths_watchlist.py list --json
```

- 请本人在本机交互终端运行 `login`。程序检查标准输入和输出是否连接终端。新会话先写入独立临时目录，通过独立进程复验后才替换原会话。扫码、权限检查或复验失败时保留原会话。
- `remove-from-group --group-id ID --code THSCODE --input-by USER`：预览从指定分组移出证券。
- `remove-global --code THSCODE --input-by USER`：预览从全局自选删除证券（移出分组与全局删除相互独立）。
- 核对预览后，用相同参数加 `--confirm` 和预览返回的确认值执行；CLI 写后自动回读状态。
- `test-removals --code THSCODE --input-by USER [--apply]`：确认测试标的未在正式名单后，用临时分组端到端验证两类删除并清理。

## 核心概念速查

| 概念 | 说明 |
| --- | --- |
| 三位一体 | 大势 + 板块 + 个股，综合判断 |
| 最票 | 个股在板块中某属性下的第一名 |
| 情绪周期 | 启动 → 发酵 → 高潮 → 分歧 → 衰退 → 启动 |
| 重点因子 | 当下最影响走势的因子（动态变化） |
| 风格化 | 当前市场审美偏好（大/小盘、趋势/连板等） |
| 诚意反包 | 在人们不相信中走出的反包才有价值 |
| 首阴价值 | 大势+板块初期→有价值；充分演绎→没价值 |
| 节点 | 情绪/板块/大盘的关键转折点 |

## 体系来源

- 三位一体教程
- 四维度短线交易法体系课（第 1–26 节）
