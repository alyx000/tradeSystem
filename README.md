
### 运行入口与推送设置（2026-12-12）

使用 `scripts/project-python`。盘后主报告、涨停溢价回填、严重异动反馈、关注池日报、两融与指数联动、板块相关性、宏观快讯、盘前简报均暂停钉钉自动推送，继续原有采集和本地归档。观察池异动提醒暂停，核心关注的到价提醒保留。手动补跑遵守相同偏好。两日及每周交易复盘仅在本地交付，账本明细不外发。相关配置优先于下方历史说明。

工作日 09:15、09:20、09:21、09:24 的竞价采样与正常交易时段分开。十分钟时槽保留封开板与题材扩散证据，盘后按事实日核对。盘中指数监控沿用各自的行情源、时段和回执。手动回验不补发历史。

2026-12-12 [盘面跟踪与个人复盘](docs/market-followup.md)由独立工作日 21:55 任务生成，保留分笔、ETF 期权链与热榜，复盘②核对竞价、题材变化及首封前后的跟随。另有题材阶段、竞价基准、筹码迁移、调研交叉及后1/3/5日回看。持仓理由、交易分组与卖出后回看只存本机私人页，无推送。

2026-12-05 现行盘中任务新增工作日 09:15、09:20、09:21、09:24 竞价采样。常规十分钟槽保存逐次封开板来源和前夜题材扩散，20:00 核对当日事件并回放点名股票的分钟量价。见[技术课三项盘面采集](docs/course-market-collection.md)。

2026-11-29 新增[创业板指历史成分股与权重](docs/chinext-weights.md)。工作日盘后归档两份国证原表并逐月补采历史，可按日期查完整权重、当日成员和老师点名股票的已披露权重。

2026-11-08 新增[我的手写复盘](data/handwritten-review/index.html)独立档案：按日保留原文、前日锚点验证、固定对象反馈、次日具体条件及原文待核项。经 `python3 scripts/tools/handwritten_review.py import --date YYYY-MM-DD --source-file SOURCE.txt --supplement-file SUPPLEMENT.md --input-by USER` 入档，`build --input-by USER` 重建阅读器。原文与事后整理分离，不覆盖旧档；后续每日复盘按[执行规范](.agents/skills/daily-review/references/handwritten-review.md)补实三处闭环，行情未核验不报通过。

2026-11-28 盘中异动采样采用本机 `com.alyx.tradesystem.intraday-events` 单一定时入口。每个 SSE 开放日 09:32—11:22、13:02—14:52 每 10 分钟采样。同批多股的钉钉标题列出上冲和回落各几只。同股紧邻上一批已接收的提醒反向时，正文并列两段区间涨跌及现价相对第一段起点的位置。区间方向与当日涨跌相反时写明距昨收的幅度。重报保留入选原因，并在可核验时列出上次已接收的同向提醒时间及两次提醒价的变化。关键位按股票／指数及点位合并，当日 `key-levels-summary.md` 留存确认时间、方向、个股首次穿越区间成交额及相对前五个交易日同时段的倍数，并按已接收的个股提醒回看下一批表现。见[盘中异动说明](docs/intraday-events.md)。

交易日 14:40 尾盘强势股 `tail-scan daily` 用 OpenAI Responses API（`OPENAI_API_KEY`）调用 `gpt-6.3-astra`，推理强度 `high`。最多 8 场同时比较，失败对局由 Antigravity CLI 在剩余时间内兜底，备用进程最多同时运行 2 个。按原配对顺序统计胜场，报告列出两路有效场次。整批 180 秒，预算耗尽或无效场次超过一半时按粗分展示。`--no-llm` 关闭两路，单用 `--dry-run` 仍会调用模型。

交易日 09:35、09:40 开盘复核和 14:50 尾盘扫描推送断板反包 PK 至钉钉。三个时点统一使用 `astra-duels-v2`。通过 OpenAI Responses API（`OPENAI_API_KEY`）调用 `gpt-6.3-astra`，推理强度为 `high`。Astra 结合截至当时的分时量价、均价承接与剔除本股的申万二级行业快照直接裁决每场胜负。程序核验全部对局后按总胜场和同胜组内胜场排名，仍相同则并列。候选或对局未核全不出局部排名，核验为零时发零候选简报。09:40 对照 09:35 名次。Astra 逐股判断并自由撰写精简正文，程序核对数字、名次、判断和缺口，定稿未通过或余量不足时回退本地核验稿。详见 [盘中复核](docs/board-break-intraday.md)。

2026-11-17 断板反包排名：全部候选参加PK，取消加权Top12截断；保留1200秒超时与无效场熔断。按总胜场、同胜场组完整直接交手胜场排序，仍同则并列；加权分仅供参考，不参与准入或破平，未完成PK不生成排名。板块缺口按同日行业核验，保守范围可证明优势时程序执行板块优先；一价占比下限已确定居多时参与比较。详见 `docs/board-break-rebreak.md`；手动重跑不推送。

# 交易系统 - A股/港股短线交易分析

盘中普通价位可直接登记、续期、下线，无需发布；逐条查看当日是否触发、发送及行情缺口，见[盘中价位规则与检查回执](docs/intraday-price-rules.md)。

2026-11-16 断板反包PK固定口径：近期涨幅只按正向辨识度看待，不奖励涨得少、不仅因涨得多扣分；反包后再断板为中性形态，结合前段高度，不以当前首板或再次断板标签天然判弱。辨识度与当日表现冲突须解释独立证据；版本`recognition-neutral-branch-v1`，报告保留版本及最长120字理由。见`docs/board-break-rebreak.md`。

2026-11-16 断板反包盘后增加独立“连板≥2→断板→反包首板→再断板”分支，严格四个相邻开放日，原分支不变。报告和复盘保留昨日1板与前段高度，六项同日成功来源回执必备；缺源独立降级，不伪报空榜。详见 `docs/board-break-rebreak.md`。


2026-11-10 盘后新增[连板股票池数量与成交额](docs/consecutive-pool.md)，复盘③自动展示最近20个交易日趋势与逐日股票明细；数量和成交额缺口分别保留。

2026-11-10 十点环境观察（出处 teacher_notes#1178）：既有指数成交额监控在10:01～10:05的已完成10:00半小时槽位复用原请求K线，逐指数记录高开、10点低于开盘、同窗成交量及成交额同比。近似平量±5%为工程观察定义，非课程给定阈值；四指数分别展示，不合并成全市场结论。只新增每次尝试JSON的`opening_environment`证据与中文解读，不入pending、不新增取数/调度/推送/业务写入，不改变三账本契约。缺源独立降级，金额已检查后环境缺口不单独重试，无记录不代表未命中；详见`docs/opening-environment.md`。

2026-11-30 指数分时放量：上证指数、深证成指、创业板指、科创50监控固定已完成5/15分钟成交额，严格上一交易日同窗增加≥50%推钉钉，规则标识`index-volume-growth-50pct-5m-15m`。旧30%回执可按原规则核验成交额分母，历史命中和发送账本按版本隔离，未命中静默。东方财富原生5分钟金额（元）、15分钟同一交易时段三根合计；缺日历/行情/零基数不补0。复用180秒任务，独立第三账本`index-volume-state.json`，收盘后1～5分钟窗口内重试、过期不补发；切换guard保护三账本，不改原价格规则。见`docs/index-volume-monitor.md`。

2026-11-04 中字头赚钱效应：既有20:00 post复用全市场行情和事实日名称快照，统计简称以“中”开头的非ST/退市/B股；强势前三与上涨容量前三作为[判断]核心观察，同值并列、缺源暂停排名。随原盘后信封保存并在正式复盘④来源重算展示；不自动写人工最票/关注池/计划、不新增调度或推送。见 `docs/zhong-prefix-effect.md`。

2026-11-03 课程证据三期：盘后同批保存当日题材启动证据；固定前日题材涨停样本计算次日反馈；趋势日报复用已有行情/因子展示单板回撤、低开、一价和MA穿线。正式复盘②/⑤来源重算，缺失不补0，不改变选股、池状态或计划。main保持既有90自然日日线窗口及在池对象复权取数，未入池候选若缺因子则独立降级，不为新卡新增请求。见 `docs/theme-launch.md` 与 `docs/limit-pullback-evidence.md`。

基于「三位一体」+「四维度短线交易法」体系的交易分析系统。

## 全市场行情和课程扫描校验

全市场日线和每日指标（`daily`、`daily_basic`）按事实日分页至空页，只合并字段完全相同的重复记录。错日、同码冲突、翻页无进展或超时均报来源异常。2025 年起非空快照不足 5,000 个代码，或整批恰好满页且有重复时，换页长从头核验一次。第二批必须包含第一批的全部记录且内容一致，仍不足或恰好满页则拒收。数量下限只识别明显截断，个股仍逐只核验。回验和正式归档分开，保留原发送回执。

大阴线扫描复用 `data/reports/course-models/.cache/yin-day-v1/` 中已核验的历史行情。只有当日盘后带保存身份的扫描才写入，按日期轮换 96 个文件，最多复用 35 天。日线、每日指标、复权因子和涨停榜同时通过才保存，回读复核日期、摘要、证券范围和价格。盘中只读目标日前的历史，实时行情仍取指定分钟。未保存的预览和跨日手工回看不读写缓存。

仅在涨停榜出现 −100% 占位行、同日日线和每日指标均无该股、同日有唯一全天停牌记录时隔离该行，其他冲突保留缺口。历史接口遇连接故障或临时服务错误时同日同接口最多重取一次，单次扫描最多重取 12 次。归档 `history_audit` 记录复用、重取、失败和停牌隔离，`source_errors` 保留完整缺口，不改变钉钉发送次数。

0811 梯量与二波、0823 平台首破只在长窗缺末日时尝试核对。上一开放日同一证券的开高低收、成交量和复权因子必须与长窗一致，当日昨收须等于前收且因子不变。通过后用当日 `daily` 和 `adj_factor` 验证末根，记录 `close_source`。不覆盖已有坏行，不压缩停牌或其他缺日。0811 记录连续尾段最近缺失日，0823 分列缺失日期和无效日期。

仅本地回放时，在仓库根目录使用以下命令，日期替换为已结束的开放日。回放不调用付费模型，不发送消息，不替代定时名单。退出码 2 时请查覆盖和缺口。

```sh
scripts/project-python -B scripts/tools/course_0811.py --date 2026-12-11 --no-push
scripts/project-python -B scripts/tools/course_0823.py --date 2026-12-11
```

## 本地量化回测

[每周存储维护](docs/storage-maintenance.md)保留最近 10 个已结束交易日的原始文件。macOS 透明压缩较早的宽幅震荡、堆量、盘中异动、复盘证据、研报、快讯及老师笔记录入快照中的指定文件。历史回测沿用原路径和哈希。复盘临时副本、开发环境、应用缓存、日志及四周容量趋势见 `data/runs/storage-maintenance/latest.md`。巡检不会自动删除副本或清空外部缓存。

本机看板 `data/reports/backtest/dashboard.html` 直达最新标准成绩。历史日期、回测实验、环境专题和模型接入从顶部进入。参见[固定看板](docs/backtest/scorecard.md#固定看板)与[新增选股模型](docs/backtest/strategy-guide.md)。

[本地量化回测](docs/backtest/README.md)用 `backtest list|inspect|scorecard|signals|run|optimize|compare`。从[统一信号历史库](docs/backtest/signals.md)读名单，23:20 原任务先导入再计分。手工生成须 `--input-by USER --no-push`，CLI 和工作台不发送、不补采、不写业务表。仅主项目 23:20 原任务收尾可按开放日发一条[钉钉摘要](docs/backtest/scorecard.md#钉钉日报)，明细留在本机看板。

[每日成绩单与环境研究](docs/backtest/scorecard.md)按原始名单和收盘复算分开跟踪胜率、收益、回撤、连续负反馈及市场环境差异。独立成绩单使用项目标准环境。[样本与限制](docs/backtest/score-validation.md)按日期和覆盖口径说明。

每日成绩单使用项目标准环境。额外的组合研究依赖单独安装。先用 `scripts/project-python -B scripts/main.py backtest list --json` 查看策略，再按开放日与本地覆盖选择实验区间。每次生成独立清单、Parquet、HTML 和 Markdown。

## 最常用 5 个命令

```bash
make bootstrap   # 首次安装依赖 + hooks
make doctor      # 检查本机环境是否齐全
make check       # 前后端全量检查
make dev         # 一键启动前后端开发服务
make today-close # 跑今天的收盘后主流程
```

更完整的命令表见下方 [Quick Commands](#quick-commands)、[commands.md](/Users/alyx/tradeSystem/docs/commands.md) 和 [commands.json](/Users/alyx/tradeSystem/docs/commands.json)。

成交榜现支持[容量趋势观察](docs/capacity-trend.md)：随 `volume-watch daily` 保存前20只股票的前复权MA20位置、方向及近5根有效K线涨跌；每日复盘②板块区只读同日快照，缺失显式展示。

容量趋势现可按申万二级汇总，并沿完整交易日历展示历史变化、同股同分类对照与换榜/改类数量；两市成交额独立对照，旧快照缺口不补零。日报和复盘默认展示近10个开放日。

昨日涨停股现支持[次日反馈](docs/strong-stock-feedback.md)：记录复权前高是否触及、开收盘表现和K线阴阳，随盘后信封保存并在正式复盘展示，缺失与真实空样本分别标注。
每日高频入口优先看 [commands.md#每日高频](/Users/alyx/tradeSystem/docs/commands.md)。

盘后 `make today-close` 复用交易日20:00调度，同批采集次新股赚钱效应：上市一年（365天）/半年（183天）/90天，另列剔除上市前5交易日与沪深子组，保存上涨率、等权涨跌均值/中位、±5%尾部、开收盘表现和全市场对照；完整成分、来源与缺口保存在同日 `post-market.yaml.raw_data.ipo_effect` 及 `daily_market` 信封。

## 按角色上手

### 开发者

- `make bootstrap`
- `make doctor`
- `make check`
- `make check-agents` 只读核对 [AI 协作入口](AGENTS.md)、技能索引、规则及链接。需要对照运行目录时见[巡检说明](.agents/ai-workflow-audit.md)。
- `make dev`

### 日常使用

- `make today-open`
- `make today-close`
- `make today-watchlist`
- 需要导出到 Obsidian 时手动运行 `make today-obsidian`。

#### 复盘日期与信号覆盖

- 板块节奏按所选事实日回看。5 日区间收益用同一板块指数在完整交易日窗口的收盘价计算；上榜日涨幅合计与上榜天数另列。缺榜和缺行情分别标明覆盖。
- 择时页区分当时留存的跌停计数与盘后已核验的非 ST 跌停数。[上证日均线](docs/shanghai-index-ma.md)使用对应 SSE 开放日，按窗口标注缺口。历史持仓使用所选日的名单、收盘和盈亏；板块资金流向按来源顺序展示，按源单位换算为亿元；小于 0.01 亿元的非零金额保留有效位，同单位字段冲突时显示缺口。
- 盘后港股指数现货按事实日展示点位。如果仅能取得 3033.HK，其收盘以独立 ETF 行和港元展示。旧档能识别代理但缺行情日期证据时标记未核验。
- 查看个股提醒最后一次成功计算及所用行情时间，可在项目根目录运行 `python3 .worktrees/intraday-monitor-runtime/scripts/main.py intraday-monitor status`。盘中行业前后五按相对涨跌幅排名；断板反包区分上涨家数占全体的百分比和上涨家数相对下跌家数的倍数。开盘啦 ETF 摘要对照同口径披露的连续天数、申赎金额及价格区间变化。
- 市场概览和复盘情绪图以页面所选日期为趋势终点。行业和概念的跌幅榜读取当日归档的跌幅前五，旧档缺榜时显示缺口。
- 形态扫描同时给出候选总数、可判定数、未判定原因与命中数。区间因子冲突时先查同日归档，仍有分歧再按[整段日线核验规则](docs/capacity-trend.md)处理，无法证实的保留缺口。
- 完整盘后归档可包含后来取得的次日溢价、晋级和人气股反馈。`GET /api/post-market/{date}?as_of=YYYY-MM-DD` 可按观察日截断这三项。返回的 `t1_feedback_dates` 列出原交易日与反馈日。盘后文件和数据库的三项反馈可用 `db reconcile` 对账。
- 四指数盘中监控按每个五分钟时段的最后一份回执统计实时覆盖。回看日期区间可用 `python3 .worktrees/intraday-monitor-runtime/scripts/tools/index_bar_archive.py --coverage --start-date 2026-11-23 --date 2026-11-27`。当日最票定时任务的补采与发布条件见[每日最票就绪检查](docs/daily-leaders-readiness.md)。

### 维护者

- `make db-init`
- `make db-sync`
- `make db-reconcile`
- `make today-ingest-inspect`
- `make ingest-health`

## 目录结构

```
tradeSystem/
├── CLAUDE.md                 # AI协作规则 & 交易体系完整说明
├── README.md                 # 本文件
├── docs/                     # 交易体系理论文档（PDF课件等）
├── templates/                # 模板文件
│   ├── daily-review.yaml     # 八步复盘法模板
│   └── trade-log.yaml        # 交易记录模板
├── config/                   # 配置文件
│   ├── sectors.yaml          # 板块定义与分类
│   ├── styles.yaml           # 风格化指标定义
│   └── calendar.yaml         # 投资日历/财报季
├── daily/                    # 每日复盘数据（YAML 归档）
│   └── YYYY-MM-DD/
├── tracking/                 # 持续跟踪数据
│   ├── main-theme.yaml       # 主线板块跟踪
│   ├── emotion-cycle.yaml    # 情绪周期跟踪
│   └── watchlist.yaml        # 关注票池
├── data/                     # 运行时数据（.gitignore）
│   ├── trade.db              # SQLite 数据库（主存储）
│   └── attachments/          # 附件（图片等）
├── scripts/                  # Python 业务脚本
│   ├── main.py               # CLI 入口（pre / post / db / ingest / plan / knowledge）
│   ├── db/                   # 数据库模块（schema / queries / 迁移 / 双写）
│   ├── ingest/               # 接口注册表与采集元数据
│   ├── services/             # ingest / planning / knowledge 服务层
│   ├── api/                  # FastAPI 后端
│   │   ├── main.py           # 应用入口
│   │   ├── deps.py           # 依赖注入
│   │   └── routes/           # review / search / crud / planning
│   ├── collectors/           # 数据采集器
│   ├── providers/            # 数据源提供者
│   └── tests/                # 单元测试
└── web/                      # React 前端（Vite + Tailwind CSS）
    └── src/
        ├── pages/            # 页面组件
        ├── lib/              # API 客户端 + 类型定义
        └── __tests__/        # 前端测试
```

## 协作规范

### 协作原则

- **你做判断，AI做记录和整理**
- AI 不做具体买卖建议
- 所有主观定性（情绪周期、板块节奏）由你决定
- AI 负责数据一致性检查、历史对比、模式匹配

### Git 协作规范

```bash
# 每日复盘提交
git add daily/2026-03-28/
git commit -m "复盘: 2026-03-28 [简要描述]"

# 更新跟踪数据
git add tracking/
git commit -m "跟踪更新: 2026-03-28"

# 配置变更
git add config/
git commit -m "配置: [变更说明]"
```

## Quality Gates

统一入口：

- `bash check.sh`
- `bash check.sh --web`
- `bash check.sh --scripts`
- `make check`
- `make check-web`
- `make check-scripts`

### Web

- Local check: `cd web && npm run check`
- Local hook: `.githooks/pre-push`
- CI workflow: [web-check.yml](/Users/alyx/tradeSystem/.github/workflows/web-check.yml)

### Scripts

- Local check: `bash scripts/check.sh`
- Local hook: `.githooks/pre-push`
- CI workflow: [scripts-check.yml](/Users/alyx/tradeSystem/.github/workflows/scripts-check.yml)

首次克隆后启用本地 hook：

```bash
git config core.hooksPath .githooks
chmod +x .githooks/pre-push

# 或者
make hooks-install
```

首次拉起环境可直接执行：

```bash
make bootstrap
make doctor
```

## Quick Commands

### 高频摘要

- 首次安装：`make bootstrap`、`make doctor`、`make hooks-install`
- 每日流程：`make today-open`、`make today-close`、`make today-ingest-inspect`、`make today-ingest-health`
- 开发启动：`make dev`、`make dev-api`、`make dev-web`
- 核心页面：`make market-open DATE=YYYY-MM-DD`、`make review-open DATE=YYYY-MM-DD`、`make plan-open DATE=YYYY-MM-DD`、`make commands-open`
- 查询与运维：`make holdings`、`make holdings-refresh DATE=YYYY-MM-DD`、`make watchlist`、`make notes-search KEYWORD=主线`、`make db-sync`
- 采集与计划：`make ingest-run-post`、`make ingest-inspect DATE=YYYY-MM-DD`、`make ingest-health DAYS=7`、`make ingest-reconcile`、`make plan-draft`、`make plan-diagnose PLAN_ID=plan_xxx`

完整命令表请直接查看 [commands.md](/Users/alyx/tradeSystem/docs/commands.md)、[commands.json](/Users/alyx/tradeSystem/docs/commands.json) 或执行 `make help`。
若命令入口继续增加，优先更新 [Makefile](/Users/alyx/tradeSystem/Makefile) 并运行 `make commands-doc`，README 只保留高频摘要。`make check` 现在会自动执行 `make commands-check`。

### 月线模式观察池

`monthly-pattern` 只使用已完成月的前复权月线，并按公告日 as-of 校验当时已经公开的财务数据，维护“基本面月线趋势 / 题材月线进攻 / 月线再加速”三个只读观察策略。每个完成月先用股票基础资料 `L/D/P` 全状态按 `list_date/delist_date` 还原历史 as-of 外部宇宙，覆盖达标后才写 `monthly_pattern_bar_manifests` certified 收据并允许扫描；历史行业映射没有 as-of 能力时，题材策略 fail-closed，不用当前行业结果回填历史：

```bash
python3 scripts/main.py monthly-pattern daily --input-by codex --dry-run
python3 scripts/main.py monthly-pattern daily --input-by codex --no-push
python3 scripts/main.py monthly-pattern pool --status active
python3 scripts/main.py monthly-pattern backfill --start-month 2024-01 --end-month 2026-06 --input-by codex --dry-run
```

默认 `daily` 落库、生成 `data/reports/monthly-pattern/YYYY-MM-DD.md` 并推钉钉；`--no-push` 保留落库与报告但不推送；`--dry-run` 在内存副本运行，不落库、不落报告、不推送。财务同公告日修订按内容哈希追加保存，来源不能证明修订独立公开日时，只允许从本机首次观测日起用于 as-of。基本面策略的 `fundamental_verified` 必须在后续严格下一完成月仍满足条件才进入 `active`；`active` 转弱进入 `risk`，`risk` 仅在完成月技术严格重新转强且对应财务/主线资格恢复后回到 `active`。最近两个严格相邻完成月均收于月 MA5 下方后进入 episode 终态 `exited`，后续重新命中另开新 episode。事实与状态落五表：`monthly_pattern_bars`、`monthly_pattern_bar_manifests`、`monthly_pattern_financial_snapshots`、`monthly_pattern_runs`、`monthly_pattern_pool`。`daily` / `backfill` 必须显式带 `--input-by`；扫描日若早于现有 run 或 pool episode 的状态水位会直接拒绝，历史更正须从可信检查点重建后缀，不能在 live pool 上把未来状态回灌旧月份。生产模板每月 2 日 23:10 只运行一次，休眠错过可接受。该观察池不写 `TradeDraft`、`TradePlan` 或关注池，也不提供具体买卖建议。

## 盘后采集核验

在 Web 的「采集」页查看[运行健康和单项补采](docs/operations-health.md)，区分实时调度、所选日盘后步骤及原始回包核验。

运行 `make ingest-health DATE=YYYY-MM-DD DAYS=7` 可只读对照 SSE 日历、当前默认盘后接口和原始回包的日期、来源、哈希与行数。按上海时间 20:00 起算应跑任务，窗口覆盖按接口和开放日计算，失败率仍按运行次数统计。无运行时失败率为 null，日历不全或库未初始化标未核验。历史窗口按当前清单诊断，不代表当时已经部署了每个接口。工作台的逐日缺口列出漏跑、待披露和失败项。

当日行情与停牌回执由盘后任务共享。仅同日有明确全天停牌证据且无交易的证券可解释行情缺口，统计分母只计有效样本。北交所两融明细若融资偿还额为 -1，保留异常原值、对应字段置空，整批标 partial 并暂停排名。已核验的完整旧回包受保护。

申万行业 60 分钟窗口不完整时，尝试同一指数连续 30 个开放日的 240 根半小时线，逐日按上下午各两组聚合并在复盘重算。权限不足时停止重复请求。同花顺概念缺少同口径来源时保留缺口，多周期无有效样本显示未计算。历史报告不会自动改写。

## 快速开始

### 1. 安装依赖

后端使用 Python 3.12，同一份直接依赖清单供采集、手工 CLI 和 CI 使用。Mac 需先装好 `python3.12`。安装命令会新建虚拟环境，校验依赖版本、关键模块及绘图后，再原子切换到新环境。已有任务可以用原环境运行到结束。

```bash
make bootstrap-python
make doctor

# 从仓库根目录调用 CLI
./scripts/project-python scripts/main.py --help

# 激活后可直接运行文中其余 python3 示例
source .runtime/python/current/bin/activate

# React 前端依赖
cd web && npm install && cd ..
```

可用 `make bootstrap-python PYTHON_BASE=/path/to/python3.12` 指定基础解释器。使用离线包时执行 `PIP_NO_INDEX=1 PIP_FIND_LINKS=/path/to/wheels make bootstrap-python`。安装失败可在解决缺包后重试。后端全量验证用 `make check-scripts`。

### 2. 初始化数据库

首次使用需初始化 SQLite 数据库并导入历史 YAML 数据：

```bash
cd scripts && python3 main.py db init && cd ..
```

### 3. 本地开发启动

需要同时运行后端和前端两个服务：

```bash
# 一键启动
make dev

# 终端 1 — FastAPI 后端（端口 8000）
make dev-api

# 终端 2 — React 前端（端口 5173）
make dev-web
```

打开浏览器访问 **[http://localhost:5173](http://localhost:5173)** 即可使用。


| 地址                                                                   | 说明                                       |
| -------------------------------------------------------------------- | ---------------------------------------- |
| [http://localhost:5173](http://localhost:5173)                       | Web 前端（仪表盘、市场看板、复盘工作台、计划工作台、资料工作台、查询中心等） |
| [http://localhost:8000/docs](http://localhost:8000/docs)             | FastAPI 自动生成的 API 文档                     |
| [http://localhost:8000/api/health](http://localhost:8000/api/health) | 健康检查                                     |


> 前端已配置代理，`/api/`* 请求自动转发到后端，无需手动处理跨域。
> 两个服务都支持热重载——修改代码后自动生效，无需重启。

当前新增的工作台页面：

- `计划工作台`：围绕 `TradeDraft / TradePlan / PlanReview`
- `资料工作台`：围绕 `knowledge_assets -> observation -> draft`
- `计划工作台` 现已支持直接编辑 `observation`、`draft`、`plan`，并可结构化维护 `watch_items`、`fact_checks`、`judgement_checks`、`trigger_conditions`、`invalidations`
- `计划工作台` 现已支持对 `watch_items` 和 `fact_checks` 做显式排序与优先级维护：可上移/下移，并可直接编辑 `priority`
- JSON 兜底仍保留，但已折叠为“高级 JSON 编辑”；默认应优先使用结构化表单维护计划内容

### 4. 常用 CLI 命令

```bash
cd /path/to/tradeSystem

# 高频 make 入口
make today-open
make today-close
make market-open DATE=YYYY-MM-DD
make review-open DATE=YYYY-MM-DD
make commands-open
make plan-open DATE=YYYY-MM-DD
make today-ingest-inspect
make today-ingest-health
make ingest-health DATE=YYYY-MM-DD DAYS=7
make ingest-reconcile STALE_MINUTES=5
make holdings-refresh DATE=YYYY-MM-DD

# 底层 CLI（调试/无 make 环境）
cd scripts

# 盘前简报
python3 main.py pre --date YYYY-MM-DD

# 盘后报告（含晚间任务）；成功后会把当日 post-market 同步进 SQLite daily_market
python3 main.py post --date YYYY-MM-DD

# 采集底座
python3 main.py ingest list-interfaces
python3 main.py ingest run --stage post_core --date YYYY-MM-DD
python3 main.py ingest inspect --date YYYY-MM-DD --json
python3 main.py ingest reconcile --stale-minutes 5 --json

# 持仓以 SQLite 为唯一来源：若曾只用 tracking/holdings.yaml、DB 尚无 active 行，
# 请先执行一次导入再跑盘前/盘后：python3 main.py db holdings-import-yaml [--file path]
# 安全回填 SQLite 持仓现价与技术快照（不改 daily 归档）
python3 main.py db holdings-refresh --date YYYY-MM-DD --json

# 交易计划
python3 main.py plan draft --date YYYY-MM-DD
python3 main.py plan show-draft --date YYYY-MM-DD
python3 main.py plan confirm --date YYYY-MM-DD --draft-id draft_xxx
python3 main.py plan diagnose --date YYYY-MM-DD --plan-id plan_xxx --json
python3 main.py plan review --date YYYY-MM-DD --plan-id plan_xxx

`plan diagnose` 当前优先读取 `market_fact_snapshots`，并已支持从 `daily_market` 补充判断市场成交额环比、板块涨跌幅与板块涨停家数。
API 侧 `/api/plans/{plan_id}/diagnostics` 已复用同一诊断逻辑；可用时会自动启用 provider fallback，不可用时退回快照/DB 诊断。

# 资料提炼
python3 main.py knowledge add-note --title "老师观点" --content "机器人回流，关注 002594.SZ"
python3 main.py knowledge list
python3 main.py knowledge draft-from-asset --asset-id asset_xxx --date YYYY-MM-DD

# 数据库操作
python3 main.py db init              # 初始化 + 导入历史
python3 main.py db sync              # 重试失败的写入
python3 main.py db reconcile         # YAML ↔ DB 对账
python3 main.py db add-note ...      # 添加老师观点
python3 main.py db query-notes ...   # 查询老师观点
python3 main.py db watchlist-add ... # 添加关注票
```

完整 `make` 目标清单见 [commands.md](/Users/alyx/tradeSystem/docs/commands.md)；如需机器可读版本，使用 [commands.json](/Users/alyx/tradeSystem/docs/commands.json)。

复盘工作台对应的 API / Web 入口：

```bash
# 打开 Web 复盘页
open http://localhost:5173/review/YYYY-MM-DD

# 拉取复盘预填充
curl http://localhost:8000/api/review/YYYY-MM-DD/prefill

# 打开市场看板
open http://localhost:5173/market/YYYY-MM-DD

# 打开其他工作台
open http://localhost:5173/
open http://localhost:5173/search
open http://localhost:5173/commands
open http://localhost:5173/plans/YYYY-MM-DD
open http://localhost:5173/knowledge
open http://localhost:5173/ingest
open http://localhost:5173/teachers
open http://localhost:5173/holdings
open http://localhost:5173/watchlist
open http://localhost:5173/calendar
open http://localhost:5173/industry

# 拉取市场摘要与盘后信封
curl http://localhost:8000/api/market/YYYY-MM-DD
curl http://localhost:8000/api/post-market/YYYY-MM-DD
```

### 5. 运行测试

```bash
# Python 后端测试（从仓库根目录执行）
python3 -m pytest scripts/tests/ -v

# React 前端测试
cd web && npx vitest run
```

### 6. 计划 / 资料 API

当前最小可用接口：

- `GET /api/ingest/interfaces`
- `GET /api/ingest/inspect?date=YYYY-MM-DD`
- `GET /api/ingest/runs?date=YYYY-MM-DD`
- `GET /api/ingest/errors?date=YYYY-MM-DD`
- `POST /api/ingest/run`
- `POST /api/ingest/run-interface`
- `GET /api/ingest/retry`
- `POST /api/knowledge/assets`
- `GET /api/knowledge/assets`
- `POST /api/knowledge/assets/{asset_id}/draft`
- `POST /api/plans/drafts`
- `GET /api/plans/drafts/{draft_id}`
- `POST /api/plans/{draft_id}/confirm`
- `GET /api/plans/{plan_id}`
- `GET /api/plans/{plan_id}/diagnostics`
- `POST /api/plans/{plan_id}/review`

### 7. 每日复盘（手动方式）

```bash
mkdir -p daily/$(date +%Y-%m-%d)
cp templates/daily-review.yaml daily/$(date +%Y-%m-%d)/review.yaml
cp templates/trade-log.yaml daily/$(date +%Y-%m-%d)/trades.yaml
```

也可以通过 Web 前端的「八步复盘工作台」页面直接填写。

## 盘后六组形态复核

[盘后形态复核](docs/shape-pilot.md)覆盖二波、宽幅震荡、堆量与缩量、串阳首阴、断板反包观察、均线突破后首次回踩。从 2026-12-14 起试行最多 20 个上交所开放日。工作日 22:45 原扫描结束后调用 GPT-6.3 Astra 复核匿名量价。六组合计每月最多预留和使用 40 美元，其他任务独立计费。只在本机 `data/reports/shape-pilot/index.html` 对照原名单、模型判断和证据，不推送。用 `scripts/project-python -B scripts/tools/shape_pilot.py summary` 只读查费用和覆盖。

## VPS / 定时任务（生产）

仓库根目录下，推荐 **两个定时点**（上海时区，工作日）：


| 时间       | 频率      | 命令                                          | 说明                                                             |
| -------- | ------- | ------------------------------------------- | -------------------------------------------------------------- |
| 07:00    | 工作日     | `python3 scripts/main.py pre`               | 盘前简报                                                           |
| **07:10**| **工作日** | `python3 scripts/main.py recommend daily`   | **行业推荐日报**（含当日 3 个自然日，按老师覆盖排序，带前期对照与产业资料） |
| 20:00    | 工作日     | `bash scripts/sync_data.sh`                 | `git pull` → `main.py post`（含晚间任务）→ 提交并推送 `daily/`、`tracking/` |
| **20:00**| **周日**  | `python3 scripts/main.py recommend weekly`  | **行业推荐周报**（含当日 7 个自然日，最多展示 8 个方向） |


也可在 `scripts/` 下长期运行 `python3 main.py schedule`，由 APScheduler 执行上述四个时刻（`post` 已内含原 `evening` 流程，无需再配 18:00）。

行业推荐首屏列出每个方向的署名老师人数、样本总人数、笔记篇数，以及前一等长窗口的覆盖。同人数时先看有来源的同名同期产业资料，再比较各老师最近一次提及的平均日期。模型从笔记原句中选取最多两条，正文附日期和编号。

**行业推荐定时推送** 需额外环境变量（不入 git）：

```bash
export DINGTALK_WEBHOOK_TOKEN=<钉钉自定义机器人 access_token>
export DINGTALK_WEBHOOK_SECRET=<钉钉加签 secret>
# 可选：覆盖 LLM 行为
export ANTIGRAVITY_BIN=/Users/alyx/.local/bin/agy    # 默认值
export LLM_TIMEOUT_SECONDS=90                  # 默认 90s，硬上限 180s
export LLM_MODEL=<model-name>                  # 可选，留空走 Antigravity 默认模型
```

纯文本 AI 分析也支持 OpenAI 官方 API：在本机 `scripts/.env` 配置 `LLM_PROVIDER=openai`、`OPENAI_API_KEY` 和明确的 `LLM_MODEL`。接入范围、验证与回滚见 [OpenAI API 接入](docs/openai-api.md)；慧博本地 PDF 读取保留 Antigravity 通道。

手动入口（CLI / Makefile）：

```bash
make recommend-daily-dry        # 干跑预览，不推钉钉
make recommend-daily            # 真推送
make recommend-weekly-dry
make recommend-weekly

# 自定义窗口
python3 scripts/main.py recommend daily --lookback-days 5
python3 scripts/main.py recommend weekly --lookback-days 14
```

**环境**：复制 `scripts/.env.example` 为 `scripts/.env`，填入 `TUSHARE_TOKEN`、Discord Webhook 等；Obsidian 导出目录可用环境变量 `**OBSIDIAN_DIR`**（未设置时见 `scripts/generators/obsidian_export.py` 默认路径）。采集（`pre`/`post`/`evening`/`watchlist`/`check` 等）会临时清除 `HTTP_PROXY`/`HTTPS_PROXY`，避免 Tushare 误走本机代理；推送阶段恢复环境，Discord 等仍可走代理。若采集也必须走代理，设置 `**TRADESYSTEM_USE_HTTP_PROXY=1`**。Vault 一般在仓库外，不由 `sync_data.sh` 提交。

**一次性**：若需板块节奏分析有足够历史，可在 VPS 上按需执行 `python3 scripts/backfill_sectors.py`（参数见脚本说明）。

---

## 📢 推送渠道配置

系统支持多渠道并行推送：Discord、企业微信。

### 1. Discord Webhook

**获取 Webhook URL**：

1. Discord 频道设置 → 集成 → Webhooks → 新建 Webhook
2. 复制 Webhook URL

**配置**：

```bash
# scripts/.env
DISCORD_WEBHOOK_PRE=https://discord.com/api/webhooks/xxx
DISCORD_WEBHOOK_POST=https://discord.com/api/webhooks/xxx
DISCORD_WEBHOOK_ALERT=https://discord.com/api/webhooks/xxx
```

```yaml
# scripts/config.yaml
push:
  discord:
    enabled: true
    channels:
      pre_market: "盘前简报"
      post_market: "盘后报告"
      alerts: "交易告警"
```

### 2. 企业微信机器人

**获取 Webhook URL**：

1. 企业微信 → 工作台 → 机器人 → 添加
2. 复制 Webhook 地址

**配置**：

```bash
# scripts/.env
WECHAT_WEBHOOK=https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=xxx
```

```yaml
# scripts/config.yaml
push:
  wechat:
    enabled: true
```

### 多渠道并行

可同时启用多个渠道，系统会自动向所有启用的渠道推送：

```yaml
push:
  discord:
    enabled: true
  wechat:
    enabled: false
```

## 核心概念速查


| 概念   | 说明                    |
| ---- | --------------------- |
| 三位一体 | 大势 + 板块 + 个股，综合判断     |
| 最票   | 个股在板块中某属性下的第一名        |
| 情绪周期 | 启动→发酵→高潮→分歧→衰退→启动     |
| 重点因子 | 当下最影响走势的因子（动态变化）      |
| 风格化  | 当前市场审美偏好（大/小盘、趋势/连板等） |
| 诚意反包 | 在人们不相信中走出的反包才有价值      |
| 首阴价值 | 大势+板块初期→有价值；充分演绎→没价值  |
| 节点   | 情绪/板块/大盘的关键转折点        |


## 体系来源

- 三位一体教程
- 四维度短线交易法体系课（第1-26节）

## Web Quality Gate

Frontend changes are blocked locally and in CI.

- Local check: `cd web && npm run check`
- Local git hook: repo uses `.githooks/pre-push`
- CI check: `.github/workflows/web-check.yml`

To enable the local hook on a fresh clone:

```bash
git config core.hooksPath .githooks
chmod +x .githooks/pre-push
```


- 历史天量：`python3 scripts/main.py volume-record daily --date YYYY-MM-DD --input-by USER [--metric both|volume|amount] [--no-push] [--dry-run] [--json]`，默认成交量/成交额分别核验上市以来严格新高，随20:00盘后既有调度归档并推钉钉；简洁名单、倍数与双创结果，一句缺口提示，详细诊断留本地。`volume-record push --date YYYY-MM-DD --input-by USER`只补发归档、相同内容去重。完整契约见`.agents/skills/market-tasks/SKILL.md`历史天量章节；只写`data/reports/volume-record/`报告/基线/回执，不写业务库或池计划。

2026-11-02 强势股反馈历史分组：来源日首板/连板与常规10/20/30cm独立分组，未知单列；只读完整SSE日历锁定近5/10/20日，complete/empty按股票日合并，缺日不凑窗、不补零。日报摘要与正式复盘20日明细/图表共享口径，历史不补采不补写。见 docs/strong-stock-feedback.md。

- 板块核心联动观察：只读前5开放日最新已保存复盘最票身份、同日容量趋势与昨日涨停反馈，区分多角色同日弱项、已见弱项待核验及新增涨停样本；未知身份/缺行情不补位，不认定接力或退潮。随既有盘后报告与正式复盘②展示，不新增采集/业务写入/调度。见 [口径](docs/sector-core-linkage.md)。

- 一波延续／二波重启证据卡：情绪核心日报及正式复盘③展示前复权形态、MA20、成交量与5日板块容量背景，保留人工定性，不改变候选与排序。详见 [口径](docs/wave-evidence.md)。
- 每日≥5%／≤-5%个股广度：既有盘后任务保存全市场与申万二级数量/占比，正式复盘②显示5/10/20开放日历史，波段证据卡只读引用。详见 [口径](docs/market-strength.md)。

- 连续跌停数量：现有交易日20:00盘后采集保存非ST连续≥2日的来源范围内数量、ST已核验数量及逐股证据；严格日历防止跨缺口累计，覆盖不足不报全市场总数。见[口径与缺口](docs/consecutive-limit-down.md)。

2026-11-28 盘中异动采样由本机 launchd 在 SSE 开放日每 10 分钟运行。同批多股的标题列出上冲和回落各几只。同股紧邻上一批已接收的提醒反向时，正文并列两段区间涨跌及现价相对第一段起点的位置。个股提醒在区间方向与当日涨跌相反时写明距昨收的幅度。同向重报保留触发原因，附上可核验的上次同向已接收提醒时间与价差。上一交易日晚手写复盘的个股与宽基关键位、个股区间成交额及提醒下一批表现汇总到本地。见[盘中异动说明](docs/intraday-events.md)。

## 同花顺自选

独立 CLI 可在本机扫码登录，按需拉取同花顺账号的全局自选和各分组成员。会话只保存在本机的 `tmp/ths-watchlist/`，与交易系统关注池分开。首次在其他环境安装时，先创建专用 Python 3.12 环境并安装固定版本。

```bash
uv venv --python 3.12 .runtime/python/ths-watchlist
uv pip install --python .runtime/python/ths-watchlist/bin/python 'https://files.pythonhosted.org/packages/e4/54/53227fca0b82e93e6292e0703ab412e517c87c632f744e82977738da23f3/thsdk-2.0.2.tar.gz#sha256=12b950a81df0ddc80f577dca3aed11660e8f0c5ef59b5ef4a21846ae3915f40a' pandas==2.3.3
```

```bash
scripts/project-python scripts/tools/ths_watchlist.py check
scripts/project-python scripts/tools/ths_watchlist.py login --input-by USER
scripts/project-python scripts/tools/ths_watchlist.py list
```

`list --json` 同时返回拉取时间、全局自选、分组和每组成员。证券以同花顺完整代码显示。登录超时或失效时，在本机终端重新运行 `login`。

- `remove-from-group --group-id ID --code THSCODE --input-by USER` 预览从指定组移出一只证券。
- `remove-global --code THSCODE --input-by USER` 预览从全局自选删除一只证券，列出该证券当前所在分组。
- 核对预览后，用相同参数加 `--confirm` 和预览返回的确认值执行。名单变化时重新预览。CLI 写后回读并显示该证券是否仍在全局自选及哪些分组。
- `test-removals --code THSCODE --input-by USER` 先核对测试标的在所有名单中均不存在。加 `--apply` 才会临时加入该标的、建立专用临时分组、验证两种删除、清理并比对正式名单。若实测中止，按终端的测试代码和分组名回查。

本机用测试证券验证过两种删除。移出临时组后，全局自选仍保留该证券。从全局删除后，临时组仍保留该证券。测试数据随后已清理，正式名单前后一致。

### 公募新基金募集数据

已提供来源明细自动归档入口，保存新成立基金列表、原始响应和每日变化，失败保留上次有效数据。当前不提供未经 A/C 核实的市场认购总额。使用方法和覆盖边界见 [公募募集自动采集](docs/fund-subscription-collection.md)。

- `python3 scripts/main.py volume-record daily --date YYYY-MM-DD --input-by USER [--dry-run] [--json]`：上市以来原始成交量（手）严格创新高；沪深北剔ST/退市/B股及上市首日，历史日线分段并按完成月对账，缺口保持partial/source_failed。随既有20:00盘后任务末尾执行，本地保存 `data/reports/volume-record/` 完整名单、原纪录及倍数和基线，不推送、不写业务库/池/计划；抽样 `--codes` 仅dry-run。先用最近最多60个开放日的已核验较高或持平成交量排除非候选，逐票保留反例；剩余个股仍核验上市以来全部历史，首次认证后按需增量。

### 选股风险过滤

[本机过滤依据](data/reports/selection-risk/index.html)可按代码、事件和标题检索。上市公司、控股股东或实控人曾被立案、证券监管调查或涉及严重违规的，按可核公告长期过滤。另查退市风险提示、警示撤销、ST 和退市整理，并读取每日开盘啦「避雷啦」已核名单与增量。详见[范围、时点和缺口](docs/selection-risk.md)。不回写历史信号、持仓、人工关注池或交易计划。

## 涨停次日放量大阴线突破

**涨停次日放量大阴线突破**。大阴线出现在涨停后的首个交易日，突破发生在这根大阴线之后。程序自动列出「收盘价尚未突破大阴线最高价」的股票，与个人关注池分开。默认要求前一交易日收盘涨停（1 至 3 板），次日收阴，实体跌幅至少 3%，量能至少为涨停日的 2 倍（优先比较同口径换手率），总市值不超过 200 亿元。随后最多跟踪 40 个交易日，等待收盘价首次超过这根阴线的复权最高价（含上影线）。当日还须收阳且涨幅严格大于 5%（默认）。首次站上若不满足这两个条件，此后再站上也不入选。仅盘中越过或收盘恰好等于高点不消耗资格。09:35 和 14:00 达标时标为「盘中突破大阴线最高价（待收盘确认）」。20:15 按日线确认后标为「收盘首次突破大阴线最高价」，再跟踪回踩。新出现的合格大阴线重新起算，次日反包变体独立判断。回测沿用同一口径，既有归档保留原结果。

- `scripts/project-python scripts/tools/course_models.py yin-break --date YYYY-MM-DD` 盘后核验涨停后放量大阴线、标准突破、次日反包及回踩。`--mode live` 只观察上海当日交易时段的有效报价。仅显式 `--save --input-by USER` 写本地报告。
- `scripts/project-python scripts/tools/course_models.py backtest yin-break --days 5 --end-date YYYY-MM-DD` 按信号日收盘统计后续表现。三日和五日极值各自要求窗口完整。无日线且有同日停牌记录时单列，未核实的样本保留缺口。

盘后提醒的量能、涨停、成交额与总市值口径见[突破提醒](docs/shape-review.md)。
