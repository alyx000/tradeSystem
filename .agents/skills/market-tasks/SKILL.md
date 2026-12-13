---
name: market-tasks
description: 手动触发或自动定时执行盘前/盘后行情采集任务、微信公众号白名单归档、行业推荐推送、研报速读，并将结果摘要推送回 channel
version: "1.14"
---

### 运行入口与推送设置（2026-12-12）

使用 `scripts/project-python`。盘后主报告、涨停溢价回填、严重异动反馈、关注池日报、两融与指数联动、板块相关性、宏观快讯、盘前简报均暂停钉钉自动推送，继续原有采集和本地归档。观察池异动提醒暂停，核心关注的到价提醒保留。手动补跑遵守相同偏好。两日及每周交易复盘仅在本地交付，账本明细不外发。相关配置优先于下方历史说明。

工作日 09:15、09:20、09:21、09:24 的竞价采样与正常交易时段分开。十分钟时槽保留封开板与题材扩散证据，盘后按事实日核对。盘中指数监控沿用各自的行情源、时段和回执。手动回验不补发历史。

2026-12-12 盘后健康核验使用 `make ingest-health`，区分未执行、空回包、待披露与来源失败。复盘使用事实日回执。每日最票先按市场证据评选，老师观点单独对照。统一入口保留 `bottom-rebreak`、`shock-feedback`、`dram-price`，盘中监控保留规则管理与逐时段证据。东财数据源同时支持指数行情、指数分钟线和机构调研。

2026-12-12 独立工作日 21:55 [盘面跟踪](../../../docs/market-followup.md)仅落本地。最近开放日补采用 `scripts/project-python scripts/tools/market_followup.py daily --date YYYY-MM-DD --input-by USER`，历史只用 `build`，无推送。候选形态、竞价和前排变化是研究标签，回看必须分开有效和到期样本。历史不足不补零。持仓与交易分析只限本机 private.html。

2026-11-08 推送偏好：关闭20:00盘后／晚间任务的「关注池日报」钉钉自动推送，`cmd_evening` 对该报告排除 `dingtalk`。关注池采集、到价提醒与其他渠道保持原行为；独立手工 `watchlist` 入口保留。Agent 不得借手工入口恢复发送，除非用户明确要求。

2026-09-15 推送偏好：关闭「盘后数据报告」「涨停板次日溢价率回填」「严重异动反馈观察」「宏观快讯速读」四类钉钉自动推送，采集、计算与本地归档照常。`cmd_post` 主报告及 `cmd_evening` 溢价回填仅排除 dingtalk 渠道；`shock_feedback.run_for_post` 固定 `push=False`（含失败报告）；宏观快讯定时 runner 固定带 `--no-push`。其他报告、告警与其他渠道不变；手工 CLI 的显式推送能力保留，但 Agent 补跑上述报告须使用不推送模式，除非用户重新明确要求发送。此条优先于下文旧的自动推送说明。

2026-11-17 断板反包排名：全部候选参加PK，取消加权Top12截断；保留1200秒超时与无效场熔断。按总胜场、同胜场组完整直接交手胜场排序，仍同则并列；加权分仅供参考，不参与准入或破平，未完成PK不生成排名。板块缺口按同日行业核验，保守范围可证明优势时程序执行板块优先；一价占比下限已确定居多时参与比较。详见 `docs/board-break-rebreak.md`；手动重跑不推送。



2026-11-16 断板反包PK固定口径：近期涨幅只按正向辨识度看待，不奖励涨得少、不仅因涨得多扣分；反包后再断板为中性形态，结合前段高度，不以当前首板或再次断板标签天然判弱。辨识度与当日表现冲突须解释独立证据；版本`recognition-neutral-branch-v1`，报告保留版本及最长120字理由。见`docs/board-break-rebreak.md`。

2026-11-16 断板反包盘后增加独立“连板≥2→断板→反包首板→再断板”分支，严格四个相邻开放日，原分支不变。报告和复盘保留昨日1板与前段高度，六项同日成功来源回执必备；缺源独立降级，不伪报空榜。详见 `docs/board-break-rebreak.md`。



2026-09-21：`trend-leader daily` 同批附加股东户数／已披露业绩证据卡，标题显示“股票名称（代码）”；按代码覆盖最多12只、回看800自然日，仅引用观察日前已公告事实，保留未覆盖与 `partial/source_failed`。不改变池准入／退出，不新增调度或推送开关。见 [证据卡口径](/Users/alyx/tradeSystem/docs/trend-leader-research-evidence.md)。


2026-09-16：既有20:00盘后采集同批生成 `raw_data.sector_adjustment_risk`，行业＋概念活跃榜、日线MACD预警及可得的60分钟确认，复盘HTML②自动消费。模块自身无推送／新业务表／状态机；单独补采仅运行 `python3 scripts/tools/sector_adjustment_risk.py --date YYYY-MM-DD --input-by codex_automation`，输出本地JSON/HTML。不得为此补跑整个post。见 [说明](/Users/alyx/tradeSystem/docs/sector-adjustment-risk.md)。

# Skill: 市场数据任务（盘前 / 盘后采集）

盘中普通固定价位无需改代码：用 `intraday-monitor rule add|extend|disable --input-by USER`，可先加 `--dry-run --json`。用 `status --all` 读取规则 ID、当日检查/缺口/发送及有效期。见[价位登记与检查](../../../docs/intraday-price-rules.md)。

2026-11-16 每日最票保留工作日21:00；`propose --push`必须通过当日数据就绪检查，定时入口增加`--wait-ready --input-by launchd`，未就绪每5分钟重试至23:00、超时不推送，仍发精简稿。见 `docs/daily-leaders-readiness.md`。


2026-11-04 中字头赚钱效应：既有20:00 post复用全市场行情和事实日名称快照，统计简称以“中”开头的非ST/退市/B股；强势前三与上涨容量前三作为[判断]核心观察，同值并列、缺源暂停排名。随原盘后信封保存并在正式复盘④来源重算展示；不自动写人工最票/关注池/计划、不新增调度或推送。见 `docs/zhong-prefix-effect.md`。

2026-09-20：既有20:00盘后链新增全量沪深A股 `raw_data.sector_increment`（含ST剔B股，采集时申万二级快照），展示增额/份额变化/市场净增额贡献；净增额过小不算贡献，缺口保留partial/source_failed，复盘HTML②同日只读消费。`trend-leader daily`附加前复权放量启动后回踩观察及最多12只股东户数/已披露业绩证据卡，不改变池准入/退出；只认观察日前公告。无新调度/业务表/推送开关。详见 [口径与验证](/Users/alyx/tradeSystem/docs/sector-increment-and-trend-evidence.md)。

## 使用场景

当用户说：

- 「帮我跑一下盘前采集」
- 「执行今天的盘后任务」
- 「补跑 2026-04-01 的盘后」
- 「打开市场看板 / 看盘后信封」
- 「行业推荐定时推送」/「最近值得看的行业」
- 「今天的研报速读」/「最近哪些股票被首次覆盖 / 评级上调」/「美股机构评级有什么变动」
- 「宏观快讯速读」/「今天有什么宏观新闻」/「查一下 macro-flash 归档」
- 「采集公众号老师观点」/「检查 WeRSS」/「查看公众号确认候选」
- 「价值投资条件监控」/「银行回撤到几档了」/「卖出阶梯 / 稀缺周线怎么样」（命中 `value-watch`，读 [references/market-observability.md](references/market-observability.md)）
- 「板块标签」/「哪些板块在半年线或年线上」/「最近哪些板块价量共振」（命中 `sector-crowding`，读 [references/market-observability.md](references/market-observability.md)）

时激活此 skill。

## 优先入口

优先使用仓库根目录：

```bash
make market-open DATE=YYYY-MM-DD
make market-json DATE=YYYY-MM-DD
make market-envelope DATE=YYYY-MM-DD
make today-open
make today-close
make today-pre DATE=YYYY-MM-DD
make today-post DATE=YYYY-MM-DD
make wechat-teacher-should-run PHASE=post-market DATE=YYYY-MM-DD
make wechat-teacher-doctor
make wechat-teacher-show DATE=YYYY-MM-DD
```

需要底层命令时在 `scripts/` 目录运行：

```bash
python3 main.py pre --date YYYY-MM-DD
python3 main.py post --date YYYY-MM-DD
```

## 本地回测

- [选股信号历史库](../../../docs/backtest/signals.md)用 `backtest signals --date YYYY-MM-DD --json` 只读查询，或打开 `data/reports/backtest/signals.html`。23:20 收尾以 `--sync-signals` 先导入再读库计分，核对 `signal_history` 和批次覆盖。原档、复算、复核和事件分开。

- 优先给[本机看板](../../../docs/backtest/scorecard.md#固定看板)的稳定入口 `data/reports/backtest/dashboard.html`。核对事实日、标准批次、校验异常及 `view_errors`。新模型按[接入步骤](../../../docs/backtest/strategy-guide.md)明确注册，验证名单、时点、历史覆盖和实际运行版本。主项目 23:20 原任务收尾生成成绩并按开放日发送一条钉钉摘要，核对同日档案和送达回执。CLI、工作台和手动回放禁推，禁止补发或另建时钟。

- 先 `backtest list --json`，用 `backtest inspect --strategy board-break --start YYYY-MM-DD --end YYYY-MM-DD --json` 核实覆盖，日期按上海时间。主项目的实验、优化和成绩单直接读库，核对 `signal_source=signals.sqlite3`，缺档留缺。目录的 `standard_scorecard` 区分日更与补充策略。详见[本地回测](../../../docs/backtest/README.md)。
- `backtest run`、`backtest optimize` 显式带 `--input-by USER --no-push`，仅写独立实验包。`backtest list --runs` 查记录，`backtest compare --runs ID1 ID2` 校验后并列。固定禁止推送、联网补采及重问历史 AI。
- `board-break` 优先。本地 `daily-leaders` 候选稿、`trend-leader` 当日启动、`emotion-leader` 新增二连板以原档为准，含盘后策略选 `--cohort all` 和次日窗口。部分覆盖须显式选择并注明。人工入口 `/backtest` 复用同一协议，仅本机访问，不经业务写入。
- 分列独立信号反馈、实际约束模拟、历史留出。先核对输入版本、同榜分母、时点、未平仓及未到期样本。实验参数不得转写交易计划。

## 跨资产盘后快照

`main.py post` 在工作日 20:00 的主采集阶段同步抓取全球权益（美股三指数、日经、韩国综指）、中国风险映射（金龙代理、A50）、黄金/原油/铜、VIX 与中美债券收益率，并与人民币在岸即期、USD/CNY 1Y C-Swap 一起写入 `daily/<T>/post-market.yaml.raw_data`。这是多 Agent 复盘自 2026-07-27 起的默认跨资产来源；盘前同类取数只服务早间简报和旧归档兼容。

来源日期语义保持严格分离：A50、黄金、原油、铜优先读取不晚于目标日的日期化日线并保存真实 `as_of`，避免北京时间晚间把下一期货交易日快照并入当日复盘；A50 先取东财期货日期化日线并做有限重试，失败后仅在盘后目标日场景取 Tushare `index_global/XIN9` 且明确标注为 `index_proxy` 的富时中国 A50 指数日期化代理（不得冒充期指），商品在东财失败时再取新浪日期化日线；日期化历史源均失败才降级实时快照，仅保存 `_fetched_at` 并按 `fetch-only` 使用，禁止把目标日或抓取日冒充市场交易日。单个外部源失败只在对应块写 `source_failed`，不阻断 A 股盘后主链。

同批追加独立的 `raw_data.cross_asset_quotes`。新浪布伦特原油 CFD、美元指数 DXY、现货黄金 XAU/USD 参考报价分别保留源代码、北京时间及抓取时间，并随原盘后信封写入 YAML 与 `daily_market`。北京时间 20:00 起取数，只接受目标日且抓取前 30 分钟内的报价，逐项记录缺口。原 WTI、COMEX 黄金仍走各自的商品期货链路。

## 次新股赚钱效应盘后统计

`main.py post` 复用已启用的交易日20:00盘后调度，在 `post-market.yaml.raw_data.ipo_effect` 与既有 `daily_market` 保存统计、完整次新成分和来源收据，盘后 Markdown 展示同日统计。不新增独立任务、业务表或计划/关注池写入。

- 上市日龄按目标日减上市日的自然日差计算，分1～365天、1～183天、1～90天，均含边界；沪深北A股剔除ST/退市/B股和上市首日，各组嵌套不能相加。另列一年内剔除上市前5个开放日、一年内仅沪深两组。
- 统计等权涨跌均值/中位、上涨率、≥5%与≤-5%占比、开盘至收盘表现及中位相对全市场差（pp）。开收盘统计不代表可实现交易收益，不自动输出强弱评级或买卖建议。
- `get_market_daily_quotes` + `get_stock_universe_as_of` + 本批完整 `get_stock_st` 为事实来源；日历只读SSE且最近21自然日完整、目标日为开放日、上海当日16:00后才取数；非交易日/未收盘为 `skipped`，日历未知失败关闭。
- 全市场有效日线≥4000、有效率及目标日宇宙行情覆盖≥98%，代码唯一且行情100%匹配证券身份，日线日期必须精确匹配。身份/上市日期/ST硬源失败=`source_failed`；部分行情/开盘价缺口=`partial`，逐组保存应有/有效样本及缺失代码，停牌未确认不当作空集，不补0。
- 仅增加未来标准盘后采集；不直接改写历史归档，不用当前证券简称声称已恢复历史简称快照。

## 低价股赚钱效应盘后统计

`main.py post` 随工作日 20:00 的标准盘后任务，同批计算并保存 `post-market.yaml.raw_data.low_price_effect`，不新增独立 launchd、APScheduler 或业务表。现有 `daily_market` 的 raw data 双写会保留该块，盘后 Markdown 同时展示独立章节。

- **低价口径**：当日未复权收盘价 `<=10` 元，另拆 `<=5` 元与 `5～10` 元；样本为当日有有效日线的沪深北 A 股，剔除 ST/退市及沪深 B 股。
- **赚钱效应指标**：个股等权的日涨跌中位/均值、上涨率、`>=5%` 强势率、`<=-5%` 明显回撤率、基于当日真实涨跌停名单的涨跌停率、成交额占全市场比例，以及低价股涨跌中位相对全市场的差值。全部为 `[事实·计算]`，不输出强弱评级、价格目标或买卖建议。
- **硬源与覆盖**：`get_market_daily_quotes(date)` 必须日期匹配、代码唯一、有效行至少 4000 且有效率至少 98%；ST 名单为空/失败会令整块 `source_failed`。涨跌停或成交额辅助字段缺失时为 `partial`，保留仍可验证的核心统计；`source_failed` 不得写成低价股样本为 0。
- **复盘 HTML 消费**：多 Agent 每日复盘的正式组装器只读报告日该块，在④风格区自动注入 `data-style-low-price-effect`，展示 `<=10` 元总体及 `<=5` 元 / `5～10` 元分档；`partial` 保留核心值并把缺项标“未计算”，`source_failed`/缺块进入 `ops`，不得回退旧日或补 0。
- **回补边界**：分类使用目标日原始收盘价，不做复权。单日完整盘后重跑仍可用 `main.py post --date`；只补本指标或生成趋势时必须走下列标准命令，不得直接手改 YAML/SQLite。`backfill` 精确读取本地 `trade_calendar`，只调用 ST、涨停、跌停、全市场日线四个日期键控接口，原子更新既有盘后信封并复用 `daily_market` 双写；已有 `complete` 默认幂等跳过，`--refetch` 的新结果若降级则保留旧事实。命令不触发持仓、关注池、监管派生或任何推送。

```bash
# 补采截至目标日的最近 10 个交易日，并生成 CSV/JSON/PNG
python3 scripts/main.py low-price-effect backfill --end-date YYYY-MM-DD --days 10 --input-by USER --json

# 只读最终归档重新画图；partial/source_failed 断线，不补 0、不插值
python3 scripts/main.py low-price-effect trend --end-date YYYY-MM-DD --days 10 --json
```

趋势产物默认落 `data/reports/low-price-effect/`；主图对比低价股与全市场涨跌中位，辅图展示低价股上涨家数占比和成交额占比。补采后优先对账目标日 YAML 与 `daily_market.raw_data`；本地 API 未启动时可直接按最终文件和 SQLite 核验，不以 localhost 失败否定已完成双写。


## 监管异动盘后采集（regulatory）

`stk_alert` / `stk_shock` / `stk_high_shock` 统一通过 Tushare 的 range 接口按日期区间采集，并全部注册到 `post_extended`。盘后原始事实层采集完成后，再派生 `regulatory_anomaly_overview` 总览快照；该派生任务属于 `cmd_post` 的辅助任务，失败只记录 `failed` 与错误，不阻断其余盘后流程。

```bash
# 手工采集会写原始事实层与派生快照，必须显式记录请求者
python3 main.py regulatory --date YYYY-MM-DD --input-by USER

# 仅查旧兼容表，不采集、不写入，因此无需 --input-by
python3 main.py regulatory --query --date YYYY-MM-DD --type 1 --json
```

数据边界：

- 原始接口返回空结果时启用 `preserve_nonempty_on_empty` 保护，避免瞬时空窗覆盖同目标日已经存在的非空事实。
- 总览整体状态为 `complete` / `partial` / `failed`；各来源状态为 `success` / `empty` / `partial` / `failed` / `stale` / `late`，来源失败、陈旧或迟到不能伪装成“无异动”。
- 监管公告、监控区间和已确认记录属于 `[事实]`；基于行情计算的偏离值、阈值比较和理论触发价属于 `[计算]`，不得混写成监管事实或交易建议。偏离值按交易所/板块规则计算：沪市主板为区间个股收益率减区间上证指数收益率，深市主板/创业板/科创板为每日“个股涨跌幅－对应指数涨跌幅”累加；上市后前 5 个无涨跌幅限制交易日不计入，已确认严重异常波动后的下一开放日起重新起算。重置后若行情缺日则标 `partial`，不凭日线缺口猜测复牌日。
- `trigger_candidates.today` 用今日以前的 9/29 个有效日和今日指数实际涨跌幅计算今日理论触发涨幅/价格/涨跌停可达性；`next_day` 用包含今日的 9/29 个有效日并假设次日指数涨跌幅为 0 计算，二者都遵守重置边界。
- 旧只读接口 `GET /api/regulatory-monitor?date=...` 保留兼容；新总览接口为 `GET /api/regulatory-monitor/overview?date=...`。这里仅声明 API 契约，不代表任何前端页面已经完成改造。

## 微信公众号白名单采集（wechat-teacher-feed）

固定白名单为安静拆主线、股痴流沙河、爱在冰川，数据源是只绑定 loopback 的本机 WeRSS，不使用微信 Mac 客户端。`post-market` 仅在 run_date 本身为开放日运行；`pre-trading-eve` 仅在 run_date 的下一自然日为开放日运行；日历表/日期缺失返回 blocked，不做工作日猜测。

```bash
python3 main.py wechat-teacher-feed should-run --phase post-market --date YYYY-MM-DD --json
python3 main.py wechat-teacher-feed doctor --json
python3 main.py wechat-teacher-feed collect --phase post-market --date YYYY-MM-DD \
  --input-by codex_automation --json
python3 main.py wechat-teacher-feed show --date YYYY-MM-DD --json
```

`collect` 只写 `data/runs/wechat-teacher-feed/` 的原文、index 与 manifest，不写 `teacher_notes`、计划层或关注池。`--dry-run` 不写文件且不触发刷新；`--cached-only` 只恢复 journal、重查 pending 并读缓存。WeRSS v1.5.2 无可验证的刷新终态，因此 `refresh_unverified`/`recent_or_inflight` 不能称为 `empty`。真正录入必须切换到 [`record-notes`](../record-notes/SKILL.md) 的结构化确认流程。

## 行业推荐定时推送

日报覆盖含报告日在内的最近 3 个上海自然日，周报覆盖 7 日。两者都与紧邻的前一等长窗口对照，按生成时已录入的笔记和产业资料统计。

- **行业关注榜**按有板块标签的署名老师人数排序，每位老师在同一方向只计一次。同人数时优先列出有同名、注明来源的同期产业资料的方向，再比较各老师最近一次提及的平均日期。匿名提及仅计篇数，完全同档共享名次，达到展示上限时标记余下并列数。
- **两期对照**列出提及人数和各期有标签的署名老师总数。人数、占比同向才标注扩大或收窄，前期无署名样本或任一期标签不完整时省去变化判断。首位方向列出最多两位老师的笔记编号。
- **产业资料和老师观点**附标注日期、记录编号。同名资料列在对应方向下，另摘最多两条其他记录。模型只能选择候选原句编号，最多两条，每位老师一条。模型不可用或选句无效时使用本地笔记原文。

定时入口（已挂 APScheduler）：

- 日报：工作日 07:10（与盘前 07:00 错峰 10 分钟）
- 周报：每周日 20:00（独占周日，与盘后 mon-fri 20:00 不冲突）

手动入口（CLI 优先用 `make`）：

```bash
# 仅打印不推送
make recommend-daily-dry      # 等价 python3 main.py recommend daily --dry-run
make recommend-weekly-dry     # 等价 python3 main.py recommend weekly --dry-run

# 真推送（需先 export DINGTALK_WEBHOOK_TOKEN / DINGTALK_WEBHOOK_SECRET）
make recommend-daily
make recommend-weekly

# 自定义窗口（直接调底层）
python3 main.py recommend daily  --lookback-days 5
python3 main.py recommend weekly --lookback-days 14
```

环境变量：

| 变量 | 默认 | 说明 |
|---|---|---|
| `DINGTALK_WEBHOOK_TOKEN` | — | 钉钉机器人 webhook access_token（必填，不入 git） |
| `DINGTALK_WEBHOOK_SECRET` | — | 钉钉机器人加签 secret（必填，不入 git） |
| `ANTIGRAVITY_BIN` | `agy` | Antigravity CLI 可执行路径 |
| `LLM_TIMEOUT_SECONDS` | `90` | LLM 调用超时（硬上限 180s） |
| `LLM_MODEL` | 空 | 指定模型，留空走 Antigravity 默认 |

## 宏观快讯速读（macro-flash）

金十快讯 API 直采（service 级，不进 provider registry）→ 按 `scripts/config.yaml` 的 `macro_flash.keywords`（货币政策/财政债券/贸易外交/产业监管/海外宏观五类，`important` 条目强制入选）筛宏观/政策类快讯 → 归档 `data/runs/macro-flash/YYYY-MM-DD/`（`manifest.json` 为唯一 run receipt + `flash_raw.json` 全量原文 + `digest.md` 速读正文）→ 推钉钉（18KB 预算整块截断，同 `tail_scan/renderer.py`）。**只归档不入库**：入库须用户阅读速读后走 [`record-notes`](../record-notes/SKILL.md) 确认再执行 `db add-macro`，本命令不直接写 `macro_info`。

```bash
python3 main.py macro-flash run    [--date YYYY-MM-DD] [--lookback-hours N] [--dry-run|--no-push|--repush] [--force-refresh]
python3 main.py macro-flash show   [--date YYYY-MM-DD] [--json]
python3 main.py macro-flash doctor [--json]
```

CLI 优先用 `make`：

```bash
make macro-flash-dry            # 等价 python3 main.py macro-flash run --dry-run（不写不推）
make macro-flash                # 真采集 + 归档 + 推送
make macro-flash-show           # 只读展示当日归档
make macro-flash-doctor         # live 探测金十可达性
```

调度：独立 launchd `com.alyx.tradesystem.macro-flash`（交易日盘后 20:00 回溯 24h + 周日 22:00 回溯 54h 覆盖周末，供进周日复盘），不进 `main.py schedule`；节假日照常归档，无交易日门禁。窗口时间语义 Asia/Shanghai。

失败语义：`source_failed`（源不可达）/ `partial_window_truncated`（推送预算截断）/ `pagination_stalled`（翻页停滞）/ `schema_drift`（字段漂移）/ `push_failed`（归档成功但推送失败，`--repush` 补推）/ `run_error`（编排层意外异常）各有独立退出码；同日已 `complete` 归档默认幂等跳过（`--force-refresh` 覆盖重采）；`show` 仅在归档状态为 `complete` 且 `digest.md` sha256 与 manifest 记录一致时展示正文，否则只给状态与错误提示。

## 盘前早报（morning-brief）

每交易日 08:00 生成早报并推钉钉（launchd `com.alyx.tradesystem.morning-brief`）：

1. **隔夜行情**：标普/纳指/道指 + 纳斯达克中国金龙（PGJ 代理）+ 黄金/原油/铜（registry `get_global_index` / `get_us_tickers_overnight` / `get_commodity`，逐标的失败隔离标缺）；
2. **海外/国内要闻**：复用 `macro_flash.collector` 金十采集器，窗口=上一交易日 20:00 → 今 08:00（接 macro-flash 盘后档之后不重叠），按 `scripts/config.yaml` 的 `morning_brief.keywords` 双主题词表归组，未命中但金十标 `important` 的归「其他要闻」兜底；每主题 15 条/其他 5 条。

```bash
make morning-brief-daily        # 等价 python3 main.py morning-brief daily（落报告+推送）
make morning-brief-daily-dry    # 等价 --dry-run（仅打印，不落不推）
python3 main.py morning-brief daily [--date YYYY-MM-DD] [--dry-run|--no-push]
```

报告落 `data/reports/morning-brief/YYYY-MM-DD.md`（原子写），推送体 18KB 预算整块截断（复用 macro-flash formatter）。三档=裸[落报告+推]/`--no-push`[落报告不推]/`--dry-run`[仅打印不落不推，豁免非交易日守卫]。`--date` 补跑窗口终点固定取该日 08:00（金十仅近期可回翻）。

失败语义：金十失败=`source_failed`（落失败报告+推告警+非零退出）；金十窗口不完整（截断/停滞/漂移）、任一隔夜标的失败=`partial`（正常推送，缺口在报告头 `> ⚠️` 显式列出）。非交易日守卫复用 `utils.trade_date.is_non_trading_day`。全部为转述事实层，无 LLM 生成段；不写 SQLite 业务表/计划层/关注池，不构成买卖建议。

## 宏观事件日历同步（prefetch-calendar）

每天 06:30 的 per-task launchd 模板 `com.alyx.tradesystem.calendar-sync` 在 07:00 盘前任务前拉取未来 14 个自然日：

```bash
python3 main.py prefetch-calendar --days 14 --input-by manual --json
python3 main.py prefetch-calendar --from 2026-07-29 --days 14 --input-by manual --json
```

流程是 provider 取数 → 原子更新 `tracking/calendar_auto.yaml` → 按 `(date,event)` 幂等同步 `calendar_events`。自动来源允许刷新，人工同名事件不覆盖；所有写入必须显式 `--input-by`。未来 7 日覆盖不足返回 `status=partial` 且非零退出，不能把一次 API 成功伪装成完整事件窗。launchd 模板只随仓库提供，安装/首次真实同步属于业务数据写入，须经用户确认。

## 成交额板块集中度监控（volume-watch）

每交易日 21:00 自动跑（launchd `com.alyx.tradesystem.volume-watch`），也可手动：

```bash
make volume-watch-daily        # = python3 main.py volume-watch daily --input-by USER（采集+落库+渲染+钉钉推送）
make volume-watch-daily-dry    # = ... --dry-run（仅打印,不落库不推送,预览用）
make volume-watch-trend        # = python3 main.py volume-watch trend（只读打印最近 30 日趋势）
# 历史回补（落库但不重推历史日报到钉钉）：三档裸/--no-push[落库+打印不推]/--dry-run[不落库]
python3 main.py volume-watch daily --input-by USER --date 2026-07-07 --no-push --refetch

# 指定日期 / 窗口（直接调底层）
python3 main.py volume-watch daily --input-by USER --date 2026-05-29 --dry-run
python3 main.py volume-watch trend --date 2026-05-29 --days 10

# 回填历史：--refetch 强制重拉，绕过 daily_market 陈旧缓存（如换算 fix 前采集的旧数据）
#   批量回填时建议 env -u DINGTALK_* 屏蔽推送，只落库不刷屏：
for d in 2026-05-27 2026-05-28 2026-05-29; do
  env -u DINGTALK_WEBHOOK_TOKEN -u DINGTALK_WEBHOOK_SECRET \
    python3 main.py volume-watch daily --input-by USER --date "$d" --refetch
done
```

- `daily`：read-through 读 `daily_market.top_volume_stocks`（缺则重拉）→ 申万二级打标（三级降级：申万成分命中 → `stock_basic` 兜 name → 「未分类」）→ 聚合 → 落 `daily_volume_concentration` → 渲染（含 **Top20 个股明细表**：名称(代码)/申万二级行业/成交额/带符号涨跌，成交额降序）→ 钉钉。非交易日无数据自动跳过（不写库不推送）。
- `--refetch`：跳过 read-through，强制走 provider 重拉 top20。用于**回填历史**——库里 `top_volume_stocks` 可能是某次换算 fix（如 `/1e4`→`/1e5`）之前采集的陈旧值，read-through 命中即用会灌坏数据；`--refetch` 用当前（已修复）provider 代码重取。
- `trend`：只读最近 N 日（默认 30），输出板块轮动 / 头部量级环比 / 个股连续在榜；不采集、不落库、不推送。
- **报告结构 v2**（全事实层，守红线，钉钉手机端友好）：头部摘要(合计/占两市 + 涨跌分布红/绿/平+均值+最强弱) → CR3 行(环比 pp + 窗口分位 + 连升/连降) → 板块集中度(**列表非表格**——钉钉手机端不渲染 markdown 表格) → 📈 板块区间涨幅排名(成交额前50,5/10/20 日三档) → 🔥 板块热度趋势(各行业占 Top20 比重 vs 前期,🔴升温/🟢降温,A股红涨绿跌) → 💰 头部资金(量级 vs 近期均值放/缩量 + 新陈代谢核心/今日新进 + 今日新进资金流向行业) → 🔄 异动个股(今日新进带行业+涨跌 / 退出,替代逐只罗列 Top20) → 📌 连续在榜(streak≥2,Top8)。不足 2 交易日出兜底文案、不渲染跨日块。
- **📈 区间涨幅排名（成交额前50，独立于上方 Top20 集中度）—— 申万板块榜 + 同花顺题材榜双维度**：独立取**成交额前50**个股 → `get_stock_daily_range` 算 5/10/20 日区间涨幅(`(close[-1]/close[-1-N]-1)*100`，历史不足/末根非榜单日/NaN→None) → 出两份榜：
  - **申万板块榜**：按申万二级单标签分组，剔「未分类」，`build_sector_gain_ranking`。
  - **同花顺题材榜**：复用共享 `concept_tags.build_stock_concept_map`(`get_ths_member` 反查 + 容器概念≤300 过滤)给每票打 `concepts`，**多标签**(一票进它每个概念)、概念在 universe 内成员 ≥2 才出，`build_concept_gain_ranking`。
  - 两份均**组按组内涨幅最大个股降序、平手比次大**(向量字典序降序)，5/10/20 各一份独立榜。原始集(含 industry + concepts + gains)落 `daily_volume_concentration.gain_universe_json`(v34 增列 + ALTER 兜底；concepts 为 JSON 增键无新列)。题材取数健康状态另落 `source_json.gain_concept`：`complete` / `healthy_sparse` / `source_failed` / `fallback_preserved`；例如热概念 Top15 与成交额前50只有 4/50 交集但链路成功时是 `healthy_sparse`，不得写成“概念标签缺失”。纯函数被 Markdown 与 API 共用。健壮性：gains/概念取数失败各自 fail-closed(不拖垮主日报)，降级重跑按覆盖判据保留库内既有榜单不抹(coverage-aware 幂等)。全客观区间涨幅(属 [事实])，守红线不出价位目标/不给买卖建议。经只读 API `GET /api/market/sector-gain-ranking/{date}`(`rankings`+`concept_rankings`) 在八步复盘「2.板块」(`SectorGainRanking` 组件，申万/题材维度切换 + 三档周期 Tab)展示。慧博/同花顺概念依赖 `TUSHARE_TOKEN` 积分(`ths_member`)。
- 行业口径=**申万二级**（联动 `get_sector_rankings`）；「未分类」（次新等）不计入前3行业集中度，报告标 `industry_coverage`。
- 依赖 env：`TUSHARE_TOKEN`（`scripts/.env`，`index_member_all` 需积分）、`DINGTALK_WEBHOOK_TOKEN/SECRET`（`~/.config/tradeSystem.env`，daily 推送）。

## 价值投资条件监控（value-watch）

工作日 21:45 per-task launchd（`com.alyx.tradesystem.value-watch`，接 market-timing 21:40 之后），不进 `schedule`/APScheduler。命中 `value-watch`（价值投资条件 / 红利回撤 / 卖出阶梯 / 稀缺周线）时**只读 [references/market-observability.md](references/market-observability.md) 的「价值投资条件监控（value-watch）」小节**获取三层口径、事件账本与守红线契约，再执行：

```bash
make value-watch-daily        # = python3 main.py value-watch daily（采集+落库+事件推送）
make value-watch-daily-dry    # = ... --dry-run（全内存,不落库不推送不写账本）
make value-watch-report       # = python3 main.py value-watch report（只读已落库快照）

python3 main.py value-watch daily --date 2026-07-18 --no-push   # 历史补采:落库+打印候选,不推送
```

要点速记：事件**首发才推钉钉**（`sent_events` 账本去重），历史 `--date` 落库不推；`report` 只读快照不采集；认知出处 `teacher_notes#391`，全标 `[判断]` 守红线（非操作指令、不构成投资建议、不写计划层不入关注池）。依赖 env：`TUSHARE_TOKEN`（`pro.sw_daily` 直连）+ 钉钉凭据（推送时）。

## 前复权历史新高统计（new-high）

生产入口随 `main.py post` / `cmd_post` 在工作日 20:00 执行，复用 `today-post` 单一调度，不挂独立 launchd、不进 APScheduler，也不自动推送。任务统计 A 股全市场创前复权历史新高个股数，按申万二级行业分组；生产入口只写历史水位表 `stock_adjusted_high_watermark`、每日快照表 `daily_new_high_stats`，以及仓库根 `data/reports/new-high/` 的目标日 MD/JSON。报告每个行业默认只展示 Top10，完整明细保留在 SQLite/JSON，方便后续 CLI/API/Web 读取。

```bash
make new-high-daily          # = python3 main.py new-high daily（落库 + 本地 MD/JSON，不推送）
make new-high-daily-dry      # = ... --dry-run（只打印，不落库不落报告不推送）
make new-high-trend          # = python3 main.py new-high trend（只读最近 30 日）
make new-high-backfill       # = python3 main.py new-high backfill（默认近 5 年建立水位）

python3 main.py new-high daily --date 2026-07-08
python3 main.py new-high daily --date 2026-07-08 --dry-run
python3 main.py new-high daily --date 2026-07-08 --push
python3 main.py new-high trend --date 2026-07-08 --days 30 --json
python3 main.py new-high backfill --start-date 2021-07-08 --end-date 2026-07-08
```

- **口径**：当日 `high * adj_factor` 严格大于该股票截至昨日历史最大 `high * adj_factor`，计为创前复权历史新高；首日新股/首次出现股票只初始化水位，不计新高。
- **回填用途**：`backfill` 不是为了推送历史报告，而是为了先建立“截至昨日”的历史前复权高点基准；空库直接跑持久化 `daily` 会返回 `baseline_missing`，`--dry-run` 也只会在内存中把首次出现股票视为初始化，均不能宣称完整全历史口径。
- **生产门禁与补缺**：仅当 schema 完整、`daily_new_high_stats` 与 `stock_adjusted_high_watermark` 的尾日基线都存在且相等，并且基线尾日后至目标日的每个自然日都在完整 `trade_calendar` 中时才运行；按开放日升序补缺。申万行业源必须成功且非空；每个候选日必须同时满足：行情/复权代码无重复、有效行情与复权 join 100%、有效行情数≥4000、行情唯一代码/复权宇宙覆盖率≥95%、行情代码/申万二级覆盖率≥99%、相邻 canonical 日市场数比率在 98%～102%；否则返回 `source_failed` 或 `coverage_failed`，两表均不推进。
- **事务、不可变与续跑**：canonical 日只允许追加，已有日期直接 `already_complete`；每个交易日的两表写入处于同一事务，`BEGIN IMMEDIATE` 后二次查重并复核 stats/watermark 尾日 CAS。采集期间尾日变化则不写、重新规划下一开放日；成功前缀保留，失败日停止，下一次从失败日续跑。watermark 另有 `last_seen_date` 不回退的防御门。
- **报告与隔离**：生产成功仅写目标日 MD/JSON，不自动推钉钉；两份内容先完成序列化，再各自通过同目录临时文件 + 原子替换落盘。`already_complete` 保留与 canonical 记录一致的有效文件，自动修复缺失、空白、非法 JSON、日期/计数错位或正文不一致的文件。new-high 失败日志保留成功前缀、失败日、失败源与错误摘要，且不影响 `cmd_post` 主流程及后续 margin 任务。
- **手工运行语义**：持久化 `daily` 复用与生产相同的连续补缺协调器，不允许跨开放日跳写；`backfill` 强制刷新范围内各年份交易日历以修复已有年份缺口，休市日不调用行情源，已有 canonical 日期只跳过，新后缀按开放日升序追加；若请求范围跳过当前尾日后的任一开放日则 `historical_gap` 且不写入，开放日来源失败也立即停止。当前 schema 没有逐日全量水位快照，因此不支持用当前/未来水位原地重算历史日；任意历史更正必须从目标日前可信 checkpoint 重建整个后缀。`daily` 默认落库并写 `data/reports/new-high/YYYY-MM-DD.{md,json}`，显式 `--push` 才推钉钉，`--dry-run` 不落库、不落报告、不推送；`trend` 只读，`backfill` 永不推送。
- **守红线**：全 [事实] 统计，不出价位目标、不做买卖建议、不写交易计划层、不入关注池。
- **依赖 env**：`TUSHARE_TOKEN`（全市场 `daily` + `adj_factor` + 申万行业映射）；钉钉 env 仅在显式 `--push` 时需要。

## 板块相关性监控（sector-correlation）

- 同日同值涨跌幅重复行折叠且审计计数；同日冲突序列剔除并展示 partial 缺口。`daily --no-push --input-by USER` 落库并打印、不推送，`--dry-run` 不落库不推送；请求者写入快照 meta。

每交易日 21:15 自动跑（launchd `com.alyx.tradesystem.sector-correlation`，错开 volume-watch 21:00），也可手动：

```bash
python3 main.py sector-correlation daily --date 2026-05-29 --dry-run   # 预览,不落库不推送
python3 main.py sector-correlation matrix --date 2026-05-29            # 打印完整矩阵(不推送)
python3 main.py sector-correlation trend --date 2026-05-29 --days 20   # 只读漂移趋势
```

- **数据源 Tushare 主源**（镜像 `tushare.xyz`，区间拉取）：指数 `index_daily`(`pct_chg`)、申万二级 `sw_daily`(`pct_change`/`amount`)、同花顺概念 `ths_daily`(`pct_change`/`turnover_rate`，**无成交额列**)。akshare/eastmoney 降为 fallback（实测当前不通）。
- **多日活跃选板块（固定配额）**：行业按**多日平均成交额** Top-`--top-industries`(默认15)、概念按**多日平均换手率** Top-`--top-concepts`(默认10)，各排各的；逐日快照取近 `--activity-days`(默认10) 天。概念名撞行业名自动加 `(概念)` 后缀防丢数据。
- **多窗 5/20/60**：原始日涨跌幅 Pearson（联动）+ **剔除上证后的残差超额相关**（真跷跷板，逆向以此为准）+ 板块对 4 指数（上证/创业板/沪深300/科创50）的相关与 β。日报头条出**近5日联动榜**（短期共振）+ **结构联动榜 60 日**；反向榜双窗对照取 **5日/60日**（两窗都显著=稳定跷跷板，仅 5 日显著=近期偶然，5 个点相关噪声大需结合 60 日）。20 日窗仍入库 / matrix。
- 行业口径=申万二级（同 volume-watch）；概念=同花顺，名撞行业时自动加 `(概念)` 后缀防丢数据。
- `daily`：采集→落 `sector_correlation_daily`（一天一行 JSON 列）→ 渲染→钉钉；`matrix`：读当天(缓存命中纯只读免初始化 Tushare，`--refetch` 强制现算)打印完整矩阵不推送；`trend`：只读最近 N 日漂移。无指数/有效板块<5/各窗有效列<5 → 跳过(不落库不推送)。
- **守红线**：报告标注"相关为同期统计共现，非因果、非买卖建议"；窗口/样本天数显式展示。
- 依赖 env 同 volume-watch（`TUSHARE_TOKEN` + 钉钉）。详见 [`sector-projection-analysis`](../sector-projection-analysis/SKILL.md) 的定性推演可调取本定量证据。

## 两融余额与指数联动性（margin-index-correlation）

**随 `main.py post` 盘后采集一并执行**（折进 `cmd_post` 末尾，由 `today-post` launchd 工作日 20:00 触发；不单独挂 launchd、不进 schedule/APScheduler）。注意：两融由交易所盘后发布、20:00 多未发全 → `get_margin_series` 回退到 T-1 完整日，报告标注「两融为 T-1」（联动按 5/20/60 窗，差一天影响极小）。失败隔离不影响主盘后流程。也可手动：

```bash
python3 main.py margin-index-correlation daily --date 2026-06-19 --dry-run    # 内存跑,不落库不推送
python3 main.py margin-index-correlation daily --no-push                       # 落库但仅打印
python3 main.py margin-index-correlation daily --divergence-windows 5,20 --divergence-gap 0.5 --max-lag 3
python3 main.py margin-index-correlation signals --date 2026-06-19 --days 30    # 只读最近趋势
python3 main.py margin-index-correlation signals --json                         # 原始记录 JSON
```

- **数据源**：`get_margin_series(start,end)` 取两融**区间序列**——Tushare `pro.margin` 主源（沪深北三市合计+分项，复用 `get_margin_data` 完整性逻辑只保留应到交易所齐全的完整日）/ akshare 交易所官网降级（仅沪深，无北交所，新到旧迭代封顶 `max_days` 防 Tushare 宕机时上百次串行请求）；指数复用 sector 的 `fetch_index_series`（`index_daily` 的 `pct_chg`）。
- **核心口径（锁死）**：两融余额是**水位**，必须先 `margin_returns` 转**日变化率(%)** 再与指数 `pct_chg` 同口径做 Pearson——漏做 pct_change 直接拿绝对余额算相关=伪高相关。
- **四维**：① **背离预警**（头条）：近 5/20 日**复利累计**口径，指数涨两融降 / 指数跌两融升；以**指数交易日脊柱锁窗**，两融缺窗内交易日标「日期缺口」不评估（防稀疏日当连续日伪造预警）。② **余额水位+趋势**：绝对值/日环比/近20日分位/连增连降/偏离MA20。③ **领先/滞后**：lagged corr，`lag>0`=两融滞后指数、`lag<0`=两融领先。④ **同步相关**：5/20/60 窗 Pearson（复用 sector `align_panel`/`raw_correlation`）。
- **对照**：total两融 × 多宽基（上证/创业板/沪深300/科创50）+ 沪市两融 × 上证 + 深市两融 × 深成（满足「上证为主 + 多宽基 + 沪深各自对照」）。
- `daily`：采集→落 `margin_index_correlation_daily`（一天一行 JSON 列）→渲染→钉钉；三档=裸[落库+推]/`--no-push`[落库+打印]/`--dry-run`[内存不落不推]；**非交易日守卫仅 persist 时生效**（dry-run 豁免）。两融盘后发布滞后时取最近完整日，`meta.stale` 标记 + 报告提示「两融为 T-1」。
- **守红线**：全标 `[判断]`，不出价位、不给买卖建议、不写计划层；脚注声明不构成投资建议。
- **复盘网站**：经只读 API `GET /api/market/margin-index-correlation/{date}`（`web_payload.build_daily_payload` 读 `margin_index_correlation_daily`，无记录 `available:false`）在八步复盘「1.大盘」`MarginIndexCorrelation.tsx` 组件渲染四维（背离头条 + 余额水位表 + 领先滞后 + 同步相关多窗表，stale 时提示两融为 T-1）。
- 依赖 env 同 volume-watch（`TUSHARE_TOKEN` + 钉钉）。

## 趋势主升漏斗扫描（trend-leader）

每交易日 21:30 自动跑（launchd `com.alyx.tradesystem.trend-leader`，排在 volume-watch 21:00 + sector-correlation 21:15 之后，确保主线池 `daily_volume_concentration` 已落库），也可手动：

```bash
# 日报：涨停∩主线→检测→入池/退池→渲染→钉钉
python3 main.py trend-leader daily
python3 main.py trend-leader daily --date 2026-06-12 --dry-run    # 内存副本跑：不落池、不推送（历史校准用）
python3 main.py trend-leader daily --no-push                       # 落池+原子落报告，但不推送（软上线/排障）
python3 main.py trend-leader daily --sectors '["半导体","玻璃玻纤"]' --top-k 8  # 手工主线直接保留 ∪ 自动稳定 Top-K（top-k 须正整数）
python3 main.py trend-leader daily --main-line hybrid --top-concepts 8           # 默认：稳定申万二级 ∪ LLM 过滤概念分支
python3 main.py trend-leader daily --main-line hybrid --no-llm                   # 人工禁用 LLM，明确使用机械 l2+concept
python3 main.py trend-leader daily --main-line l2                                # 仅稳定申万二级主线
python3 main.py trend-leader daily --main-line l2+concept --top-concepts 8       # 机械 ∪ 同花顺概念分支（不经 LLM）

# 只读看池（在池天数 / 信号标记 / 退出原因）
python3 main.py trend-leader pool --status active
python3 main.py trend-leader pool --status exited --json
```

- **漏斗**：候选 = 当日涨停（`get_limit_up_list`）∪ 双创(20cm)涨幅≥15% 加速（`get_market_daily_changes`）→ 映射申万二级（`get_stock_sw_industry_map`）→ ∩ 主线池 → 拉区间 OHLCV（`get_stock_daily_range`）→ 检测器判定 → 入池/维护/退池（落 `trend_leader_pool` 状态机）。
- **board-aware 加速（GAP A，对齐鞠磊「主板涨停 / 20cm 涨15%+」）**：主板加速=涨停≈9.8%，双创(300/301/688/689)加速=15%（不必全 20% 涨停）；候选源因此并入双创 15-19.9% 的首次加速票，入池表「触发」列区分`涨停`/`双创15%加速`，「首次加速日」为 board-aware 口径。
- **自动申万主线稳定门**：以目标日有效集中度快照为基准，向前读取最近最多 3 个有效 `daily_volume_concentration` 快照，每个快照只取 Top-K。空 `sector_summary` 或全部为 `UNCLASSIFIED`/未分类的记录无效，不占窗口；有 2～3 个有效快照时板块须至少命中 2 次，只有 1 个时命中 1 次，没有有效快照时自动申万主线为空。结果只保留目标有效快照 Top-K 内的稳定板块并沿用其排名；目标日记录无效时回退最近有效来源日。`--sectors` 手工板块按输入顺序直接保留，不受持续性门槛影响。
- **主线口径 `--main-line`（GAP B，对齐鞠磊「主线或其分支」）**：默认 `hybrid`=稳定申万二级主线 ∪ 同花顺概念资金净流入 Top-M，并用 LLM 只过滤概念分支；LLM 不允许新增概念/个股/事实，不否决稳定申万主线，不给买卖建议。LLM 异常、超时、非法输出或命中红线时关闭概念分支，状态标为 `fallback_l2`，不再机械放行概念。只有人工显式 `hybrid --no-llm` 或 `l2+concept` 才使用机械概念分支；`l2`=仅稳定申万二级主线。概念分支 = 同花顺概念（CPO/PCB/液冷服务器…），**非申万一级**（一级太宽混杂已被全月验证否定）。trend-leader 先按 `get_concept_moneyflow_ths` 排序，再只查资金流前排有限窗口的 `get_ths_member` 成员（默认 `max(40, Top-M*5)`，provider 进程内缓存重复概念），避免历史回放全量扫同花顺概念。个股命中`二级∈主线` **或** `概念∩主线概念` 即入候选；经概念分支入池的票在报告标「申万二级·分支:概念名」。**成员数闸 `CONCEPT_MAX_MEMBERS=300`**：净流入排序前先剔容器概念（融资融券/深股通/华为概念等几千成员的资格类标签，聚合净流入霸榜但非窄分支）。降级可观测：`source_errors` 含 `concept_flow`/`ths_member`/`concept_coverage`/`mainline_llm`；报告同时展示实际有效快照数、当前命中门槛、目标/回退/缺失来源状态及 LLM 状态。
- **历史池边界**：稳定门和 LLM fail-closed 只作用于本次及后续扫描，不回溯清理 `trend_leader_pool` 既有记录；历史池仍由原趋势破坏退出规则维护。
- **入池门槛**：首次加速（board-aware，近 60 日除今日外无同级加速）+ 主线缓涨（不含贴MA5——加速日必远离 MA5，贴MA5 是入池后回踩信号）。**退出只在客观趋势破坏**（收盘跌破 MA10 / 连续 2 日跌破 MA5 且跌幅扩大）；远离 MA5 只打「乖离过大」标记，不退池。
- **三档运行**：裸 `daily`（落池 + 原子落 `data/reports/trend-leader/YYYY-MM-DD.md` + 推）/ `--no-push`（落池+落报告但不推）/ `--dry-run`（内存副本跑，不落池、不落报告、不推送，历史校准安全）。本地报告先于推送写入，推送故障不再造成“只有 launchd 日志、没有落盘报告”。
- **池内唯一身份=裸代码**：Tushare `600552.SH` 与 AkShare `600552` 归一，避免重复 active 行。同日重跑/推送失败重试：已 active 票归 `refreshed`，报告仍合并展示在「今日新入池」不丢。
- **守红线**：盘后只读观察清单，全部标 `[判断]`、不出价位、不给买卖建议、不写交易计划层；临盘买点用户自行判断。信号 label 中性化（缩量回踩/贴MA5/乖离过大），渲染层零业务决策。
- 依赖 env 同 volume-watch（`TUSHARE_TOKEN` + 钉钉）。架构归位见 [`tradesystem-blueprint`](../../../docs/architecture/tradesystem-blueprint.md)「派生信号层」+「盘后只读监控族」。

## 完成月月线模式观察池（monthly-pattern）

每月 2 日 23:10 由 per-task launchd 模板 `com.alyx.tradesystem.monthly-pattern` 单次触发，避免同一完成月被工作日重复刷新和推送；休眠错过可接受，不做开机补跑。不进 `main.py schedule` / APScheduler。该调度模板只在仓库提供，部署需人工安装。

```bash
# 增量扫描：默认落库 + 原子落报告 + 推钉钉
python3 main.py monthly-pattern daily --input-by codex
python3 main.py monthly-pattern daily --date 2026-06-30 --input-by codex --no-push
python3 main.py monthly-pattern daily --input-by codex --dry-run
python3 main.py monthly-pattern daily --months 60 --no-financial --input-by codex --dry-run

# 只读看池
python3 main.py monthly-pattern pool --status active
python3 main.py monthly-pattern pool --strategy monthly_reacceleration --json

# 只读影子监控：默认只打印，不写库、不改池、不推送
python3 main.py monthly-pattern monitor
python3 main.py monthly-pattern monitor --date 2026-07-24 --json
python3 main.py monthly-pattern monitor --max-seeds 20 --save-report

# 日频自动监控：每天落本地快照，只在完整基线之间发生状态变化时推送
python3 main.py monthly-pattern monitor-daily
python3 main.py monthly-pattern monitor-daily --dry-run
python3 main.py monthly-pattern monitor-daily --date 2026-07-24 --no-push --json

# 按完成月正序回放
python3 main.py monthly-pattern backfill --start-month 2024-01 --end-month 2026-06 --input-by codex
python3 main.py monthly-pattern backfill --start-month 2024-01 --end-month 2026-06 --input-by codex --dry-run
python3 main.py monthly-pattern facts-backfill --date 2026-07-24 --months 48 --input-by codex --dry-run
# 用户确认上条收据后，才可把完全相同的哈希用于真实派生事实写入：
python3 main.py monthly-pattern facts-backfill --date 2026-07-24 --months 48 --input-by codex --expect-receipt-hash <dry-run-receipt-hash>
```

- **完成月与覆盖边界**：只有交易日历确认的该月最后开放日不晚于扫描日时，才把该月纳入；不把仍有后续开放日的月 K 当确认信号。全市场月线来自 `get_market_monthly_quotes`，与 `adj_factor` 合并后统一前复权；历史窗口至少 35 个完成月，默认 48。每月覆盖分母必须来自外部股票基础资料 `L/D/P` 全状态，并按 `list_date/delist_date` 还原该月 as-of 应有宇宙；行情与复权覆盖通过门禁后写 `monthly_pattern_bar_manifests` 的 certified 收据，缓存复用和扫描都必须同时验证该收据，不能只凭已有月线行数猜测完整。供应商因证券代码迁移同时返回新旧影子代码时，仅在同交易所、完整且语义有效的月线九字段与复权因子一致、且唯一对应到宇宙内 canonical code 时抑制重复，并把字段值、因子与映射写入版本化 manifest 收据；缓存复用会校验九字段收据摘要，并把持久化的 OHLC/成交量/成交额六字段与复权因子逐项对照 canonical bar，schema、摘要、计数或持久化事实任一损坏均按 cache miss 重采。同一 code 在窗口内不得兼任 alias 与 canonical，缺字段、跨市场、角色反转、链式映射或歧义仍 fail-closed。本层不拼接分段行情，也不迁移旧池 episode。
- **三策略**：`fundamental_monthly_trend`（基本面月线趋势）、`theme_monthly_attack`（题材月线进攻）、`monthly_reacceleration`（月线再加速）。检测证据保留月 K、均线、均量线与 MACD 事实值；策略命中只是观察信号，不等于买卖建议。
- **财务 as-of**：`get_financial_snapshots(as_of_date, report_periods)` 只选 `ann_date <= scan_date` 且合并报表口径的已公开快照；同一报告期、同一公告日的修订不能覆盖旧值，而要按内容哈希追加保存。来源若不能证明修订的独立公开日，该版本的 `version_visible_date` 只能取本机首次观测日，此前历史 as-of 不可见。批次必须同时覆盖“最近法定已到期报告期”（1～4 月=上年三季报、5～8 月=当年一季报、9～10 月=当年中报、11～12 月=当年三季报）和最近法定年报，三组件各自覆盖不足即整批 fail-closed；service 显式请求必需期及同比期，不依赖 provider 默认最近五期。年报通过硬门后才可标 `fundamental_verified`，中报只作 `pre_screen`，不能冒充年报验证。`--no-financial` 或财务源缺失时保守停在 `technical_candidate`，报告显式标 partial/降级，不把缺数写成不达标。
- **主线边界**：题材策略的主线只引用最近有效 `daily_volume_concentration` 中申万二级成交额稳定前排，属于 `[判断]` 代理，不宣称行业基本面事实，也不调用 LLM 扩写主线。历史回放若行业归属源不支持 as-of，`theme_monthly_attack` 必须 fail-closed，不能用当前申万行业映射穿越历史。
- **日报重点漏斗与评分**：日报先保留全量技术候选计数，再只让已有 `fundamental_verified` / `active` 且财务证据为 verified 的股票进入 100 分综合评分；同股多策略先去重，技术共振 30、主线板块 25、基本面质量 20、行业内估值 10、分行业合同负债/研发投入 10、数据完整度 5。估值只读目标日前最近一批成功 `raw_interface_payloads.daily_basic`，最多允许陈旧 7 天且市场覆盖不少于 90%；金融行业优先 PB，其他行业优先正 PE(TTM)，缺失时依次回退 PS(TTM)/PB，只在同申万二级+同指标且样本不少于 5 的组内计算分位。合同负债与研发投入按行业适用性给分，`不适用` / 缺失只标资料边界，不按基本面失败处理。报告按申万二级聚合展示综合分降序 Top10，并从无 risk、行业明确、数据完整度至少 4 分的股票中给全局 Top3；综合评分只改变报告重点层，不写回池状态、不生成计划或买卖建议。
- **状态机**：`fundamental_monthly_trend` 的首次财务核验先落 `fundamental_verified`，只有后续严格下一完成月仍满足技术与财务条件才可转 `active`，不能同月直升；题材与二次启动在对应资格门满足时可直接进入 `active`。`active` 出现资格失配或技术转弱进入 `risk`；`risk` 仅在完成月技术出现严格 `reentry`、且基本面/题材所需资格已恢复时可回 `active`。从未进入过 `active` 的基本面 episode 若在 `fundamental_verified` 阶段转 `risk`，恢复时只能回 `fundamental_verified` 并重置确认月，仍须下一严格完成月复核。最近两个严格相邻完成月均收于月 MA5 下方后转 `exited`；`exited` 是 episode 终态，后续重新命中另开新 episode。同一股票+策略只有一个未退出 episode，历史 episode 保留；状态只用于观察，不直接生成交易动作。
- **原始五表 + 派生两表**：`monthly_pattern_bars`（完成月原始 OHLCV + 复权因子）、`monthly_pattern_bar_manifests`（通过外部 as-of 宇宙覆盖门禁的 certified 月线收据）、`monthly_pattern_financial_snapshots`（公告日 as-of、按内容版本追加的财务事实）、`monthly_pattern_runs`（complete/partial/failed 运行回执）、`monthly_pattern_pool`（策略 episode 与状态）；`monthly_pattern_derived_month_facts` 独立保存经日线+复权因子认证的 `certified_bar` 或有证据的 `certified_no_trade`，`monthly_pattern_derived_fact_runs` 追加保存手工回补收据。派生层只覆盖计算视图，不覆盖原始月线五表。
- **三档运行**：裸 `daily`（落库 + `data/reports/monthly-pattern/YYYY-MM-DD.md` + 推钉钉）/ `--no-push`（落库、落报告、不推送）/ `--dry-run`（SQLite 内存副本，不落库、不落报告、不推送）。`backfill` 不推送；`pool` 只读；所有会执行扫描的 `daily` / `backfill` 命令必须显式带 `--input-by`。任何扫描日早于现有 run 或 pool episode 的状态水位时都 fail-closed，禁止在 live pool 上直接历史回放；历史更正须从可信检查点重建后缀，不能把未来状态带入旧月份。
- **派生事实回补确认流**：`facts-backfill --date ... --input-by ... --dry-run` 仅在 SQLite 内存副本规划当前真正 blocked 的缺最新月、最近 20 根已有月 K 跨度内的全部内部缺口和最近 6 月形态不可认证项；同票已知的缺口与形态异常在同一收据合并，不抓已由其他硬门排除的 `shape_short_circuited_not_matched`，也不抓确定性的 `insufficient_history`。选股宇宙为 A 股，stock_basic certified 总分母仍先逐项验收，但沪深 B 股代码 `200/201/900` 单列 `excluded_b_share_universe`，不得伪装成 A 股月线缺口；五个 A 股主分类与种子数必须生产时守恒，否则监控直接 blocked。同票合并为一次日线和一次复权因子区间请求；日线原生 `vol=手`、`amount=千元` 必须分别换算为月线事实的 `股`、`元` 后再做有界舍入交叉验证，已有 raw 的月末复权因子也必须与日线锚因子一致；同日冲突、因子缺失/非法、超出舍入界的月线冲突均保留 unresolved。整月无日线、通过 as-of 宇宙覆盖门的全市场月线源也无该票且该票在册时，只能记 `certified_no_trade`，不得伪造平盘月 K；证据哈希必须绑定该月全市场月线与历史宇宙的完整排序行摘要，不能只绑定计数。dry-run 以严格只读连接复制真实库到内存，partial 也生成内存预览；排序收据的 `receipt_hash` 绑定 raw/manifest/既有派生事实水位，真实写入必须重算得到相同 `--expect-receipt-hash`，且 unresolved、截断与事实漂移均为 0，并在 `BEGIN IMMEDIATE` 锁内再次复核。确认通过后只在同一事务内执行派生两表专用 schema ensure，表、索引与防改触发器均按 SQL 指纹验签；禁止调用全库 migrate，DDL、运行收据和事实行共同提交或回滚。确认范围是派生事实与输入水位，`monitor_preview` 仅为信息性预览、不进入写入确认哈希。该命令仅手工审计回补，不挂 launchd、不推送、不写 pool/watchlist/TradeDraft/TradePlan。
- **日频影子监控 `monitor`**：只读取目标月之前连续的 certified 完成月事实，并在计算视图中优先采用验签通过的 `certified_bar`，绝不覆盖 raw 表；有 raw 月线时 raw 自动压过旧 `certified_no_trade`。最新完成月为回踩月，其前紧邻连续阳月 `>=5`，月 `MA5>MA10>MA20` 且 `low<=MA5<=close` 才形成月线种子，回踩月收阴只作偏好证据。最新完成月的 `get_stock_universe_as_of` 必须与 certified manifest 的 `universe_count` 精确一致，再用于区分已合法退出的历史代码与本应存在的股票；后者必须实际覆盖本轮全局最新完成月，即使整个 48 月窗口都没有 bar 也要计缺失，不能拿旧后缀冒充当月种子。验签通过的 `certified_no_trade` 只计 `evidenced_not_applicable`，不合成价格、不进候选，也不再冒充 unresolved。仅对种子逐票拉截至目标日的 `get_stock_daily_range` + `get_stock_adj_factor_range`，以目标日为统一前复权锚；在同一 T 日坐标下，以前四个连续自然月月末收盘 + 当前月 T 日收盘计算动态 MA5，`current_close >= dynamic_ma5` 才保留在当前观察清单。目标月只作 `as-of` 当前资格硬门，不参与新增完成月种子；目标日收盘低于动态 MA5 的历史种子移出主清单，单列 `waiting_monthly_reclaim` 等待后续日频重算，且不得因日/周 MACD 已共振而晋级。随后计算日线与严格 as-of 周线 MACD(12/26/9)，把 `DIF/DEA` 双线零轴上与 `DIF>=DEA` 分开，并识别种子月后首次零轴重回；5/13 均量线只标“现有系统辅助口径”，不冒充本次转写已确认参数，也不作为状态硬门。未显式传日期时按上海时间 15:30 收盘安全线选择最近已完成开放日；目标日 ST 身份独立读取 `get_stock_st`，成功空表或非法代码同样 fail-closed，简称失败只影响展示，不得让可选申万行业源变成技术硬门。显式历史日不使用当前行业映射；最近已完成开放日可展示当前申万快照，但主线稳定前排始终只作 `[判断]` 优先级、不是硬剔除。关键月线收据、最新月 as-of 宇宙、目标日 ST 身份、目标日日线或复权因子缺失时标 `blocked/partial`，不得伪装成正常空候选。`monitor` 使用 SQLite `mode=ro`，默认只打印，`--save-report` 才落 `data/reports/monthly-pattern-monitor/`；不写原始五表、派生两表或观察池，不要求 `--input-by`、不推钉钉、不挂 launchd，供手工 walk-forward 与现况核验。
- **每日自动层 `monitor-daily`**：复用上述只读计算，但禁止 `max_seeds` 截断；独立 launchd `com.alyx.tradesystem.monthly-pattern-monitor` 每 15 分钟轻量 tick，runner 只在上海工作日 19:10（含）至 19:25（不含）执行一次重任务，避免 Mac 本机时区变化造成漂移；不进 `main.py schedule` / APScheduler。默认运行必须满足“未显式传 `--date` 且最近已收盘开放日=上海自然日今天”，周末、节假日和盘中安全跳过；初始化、交易日历或只读库故障仍落 `blocked` 健康收据，其中日历未确认时只写本地并保留 pending，绝不越过交易日推送闸门。显式历史 `--date` 默认只预览、不落文件且永不推送；只有同时带 `--no-push` 才保存并推进基线。完整 JSON latest 快照落 `data/runs/monthly-pattern-monitor/snapshots/YYYY-MM-DD.json`，Markdown latest 报告落 `data/reports/monthly-pattern-monitor/YYYY-MM-DD.md`，每次实际写入另在 `data/runs/monthly-pattern-monitor/attempts/YYYY-MM-DD/` 原子追加不可覆盖的 `planned` / `delivery` / `final` JSON，保留完整事件与发送结果；`state.json` 只作完整基线、pending outbox 和 sent/suppressed 去重水位，不是业务池。只有同一 `seed_month_end` 的 `complete -> complete` 才比较股票状态；`partial/blocked` 只报运行健康且不推进股票基线，健康指纹包含所有导致 partial 的缺口股票身份与原因（含 `insufficient_history`）；首个完整快照只初始化基线，完成月翻页只报 rollover 并重建基线，禁止批量伪造进出事件；同日状态哈希重跑幂等，名称/行业/主线标签及数值证据变化不触发状态事件。动态 MA5 收复/失守、日/周 MACD 双线零上与零上运行、日线重回和日周共振等变化才进入通知候选；通知发送前先原子落 pending，钉钉成功后才记 sent，失败下次按事件流 at-least-once 重试（即使随后状态反转，未送达的历史变化仍保留）。`--no-push` 会保存快照并明确抑制本轮新通知，`--dry-run` 不写文件、不推送。全程 SQLite `mode=ro`，不写原始五表、派生两表、`monthly_pattern_pool`、关注池、TradeDraft 或 TradePlan。
- **完成月种子三态短路**：最近 20 个完成月的连续性与合法 close 仍优先 fail-closed；最近 6 个月形态窗中，声明为有效的 OHLC 结构同样优先 fail-closed。因月内复权无法认证而出现的 `price_shape_valid=False` 只把对应形态硬门记为未知，但其 open/high/low 仍须存在、有限且为正；若均线排列、`close>=MA5`、已知阴月或已知 `low` 等任一可信硬门已明确失败，整票直接归 `not_matched`，并计 `shape_short_circuited_not_matched`；只有没有已知失败且最终结论确实依赖未知形态时，才计 `blocked_price_shape`。三态短路不得把原 blocked 股票直接变成 matched。
- **动态硬门三态 fail-closed**：`support_held=True` 才进入 `candidates`；`False` 进入 `waiting_monthly_reclaim`；月份不足、证据缺失或旧结构无法得出布尔结论时进入 `indeterminate_current_month_ma5`，运行至少为 `partial`，不得把未知项展示在动态 MA5 门内。
- **跨月边界**：`waiting_monthly_reclaim` 是无状态、同一目标月内的日频计算结果；自动层只把完整快照保存为通知基线，月度翻页即整体替换基线，绝不把旧等待项持久化成跨月业务 episode。课程提到“下个月跌破后再等收回”，但没有给等待 episode 的保留/失效期限，不得擅自扩成永久池。
- **守红线**：只维护派生观察池，不写 `TradeDraft` / `TradePlan` / 关注池，不出目标价，不给具体买卖建议。技术事实、财务事实与主线 `[判断]` 在报告中分层展示。
- 依赖 env：`scripts/.env` 中 `TUSHARE_TOKEN`；默认推送另需 `~/.config/tradeSystem.env` 中 `DINGTALK_WEBHOOK_TOKEN` / `DINGTALK_WEBHOOK_SECRET`。

## 串阳首阴股票池（string-yang）

每交易日 21:50 自动跑（launchd `com.alyx.tradesystem.string-yang`，排在 volume-watch 21:00、sector-correlation 21:15、trend-leader 21:30、market-timing 21:40 之后），也可手动：

```bash
make string-yang-daily       # = python3 main.py string-yang daily（落 MD + 钉钉）
make string-yang-daily-dry   # = python3 main.py string-yang daily --dry-run（仅打印）

python3 main.py string-yang daily --date 2026-06-12 --dry-run
python3 main.py string-yang daily --top-k 8 --no-push
python3 main.py string-yang daily --top-concepts 10 --teacher-lookback-days 10 --no-push
python3 main.py string-yang daily --no-llm --dry-run
```

- **只推确认票**：只输出“今日已经出现第一根阴线”的票；连续五阳但尚未出阴线的预备池不输出。
- **主线口径**：默认把 `daily_volume_concentration` 当日 Top-K 申万二级（默认 5）、同花顺概念资金分支 Top-N（默认 8，`get_concept_moneyflow_ths` + `get_ths_member`，成员数≤300 剔容器概念）、近 N 日老师观点（默认 7 天，`teacher_notes`）交给 LLM；LLM 只裁决主线申万二级/概念分支，不选股、不生成买卖建议；失败或无有效裁决降级成交额 Top-K。`--no-llm` 强制只用成交额 Top-K。
- **筛选口径**：个股所属申万二级 ∈ 主线 或 个股同花顺概念 ∩ 主线概念 → 拉区间 OHLCV（`get_stock_daily_range`）→ 排除 ST/退市风险 → 昨日以前连续 ≥5 根阳线 → 串阳段无涨停且最大单日涨幅 ≤7% → 最近 20 个交易日无涨停 → 首阴收盘价 / MA60 ≤ 1.08 → 今日 `close < open` 第一根阴线且今日成交额 > 前5个交易日最大成交额。概念分支票在报告标「申万二级·分支:概念名」。
- **排序口径**：按今日成交额 / 前5日最大成交额优先，其次今日成交额；报告同时展示今日额 / 昨日成交额。
- **三档运行**：裸 `daily`（写 `data/reports/string-yang/YYYY-MM-DD.md` + 推钉钉）/ `--no-push`（落报告不推送）/ `--dry-run`（仅打印，不落报告不推送）。非交易日守卫仅在非 dry-run 时生效。
- **守红线**：全标 `[判断]`，不出价位、不给买卖建议、不写交易计划层、不自动入关注池。
- 依赖 env 同 volume-watch（`TUSHARE_TOKEN` + 钉钉），LLM 额外依赖 `ANTIGRAVITY_BIN`/`AGY_BIN`、可选 `LLM_MODEL`、`LLM_TIMEOUT_SECONDS`（默认 180）。

## 形态篇选股形态观察清单（pattern-scan）

出处：`teacher_notes#444` 鞠磊《形态篇（第一节技术课程）· 牛市板块内选股形态标准》，认知 `cog_3b32e660`。

每交易日 22:45 自动跑（launchd `com.alyx.tradesystem.pattern-scan`，排在 daily-leaders 21:00 之后；本任务以两个 worker 有界并发处理股票，单票仍保持“行情成功后才取复权因子”的原调用语义，并按输入顺序消费结果，避免全市场突发并发；单独占窗口避开 string-yang 21:50 / earnings-digest 22:00），也可手动：

```bash
python3 main.py pattern-scan daily
python3 main.py pattern-scan daily --date 2026-07-24 --dry-run   # 只打印，不落盘不推送（历史校准）
python3 main.py pattern-scan daily --no-push                      # 落报告不推送
python3 main.py pattern-scan daily --top-k 8 --top-concepts 6
```

- **板块优先**：默认读取同日 `data/reports/string-yang/YYYY-MM-DD.md`，沿用串阳首阴的 LLM 裁决及报告中标注的降级状态。候选取裁决的申万二级或同花顺概念成分，概念成分按扫描时可取的快照核对。报告缺失、日期不符或没有可扫描范围时标记 `source_failed`。串阳首阴报告附可识别的主线数据缺口，形态篇一并继承。显式传入 `--top-k` 或 `--top-concepts` 时，仅按归档顺序限制已入选范围。
- **四条件共振**（`utils.pattern`，缺一不可）：
  1. **均线多头排列**：MA5 > MA10 > MA20 > MA30 > MA55 严格递减。严格大于是设计选择（与 `ma_position` 的「站上」同口径），恰好相等不算排列。
  2. **MACD 零轴上方**：金叉**或零上运行**（课程原话「不管是金叉还是运行，都要在零轴上方」），判定字段是 `zero_axis_bullish` = DIF 与 DEA 同时 > 0 且 DIF >= DEA。只看 DIF 会把「DIF 刚翻正、DEA 仍在零下」的纠结段误判成零上，与课程「零下金叉难成主升浪」相悖。
  3. **量能节奏**：近 20 交易日内，放量阳线（当日 `vol` 同时站上 5 日与 13 日**均量线**）占阳线 ≥50%（课程说「大部分」不是「每根」），且完整「放量阳→缩量阴」≥1 组。放量阴线是节奏翻转，会打断待成组的放量阳。**注意口径**：用 `vol` 不是 `amount`、窗口 5/13 不是 `ma-breakout` 的成交额 5/10，两套故意不复用。
  4. **尚未加速**：近 20 交易日无涨停 / 双创 15%+（复用 `trend_leader.detectors.accel_threshold`，加速口径全项目单一真源）。前三条成立但已加速的票单列 `already_accelerated`，与「形态本就不干净」区分。
- **前复权强制**：算的是 MA55 与 120 根 MACD，跨除权必错（`utils.qfq` 有实证：1.9% 分红即可翻转 MA233 结论）。走 `apply_qfq(keys=OHLC_PRICE_KEYS)` **含 open**——判 K 线阴阳要 close 与 open 同坐标系，只复权 close 会让除权日的阳线被判成阴线。因子取不到即整票剔除（计 `qfq_failed`），绝不退回未复权硬算。
- **样本不足 ≠ 不满足**：任一条件样本不足计 `insufficient_history`，不折叠进 `ma_not_aligned` 等——两者在筛选语义上是不同结论，折叠会让次新股被误报为形态破坏。
- **失败与空池区分**：全宇宙取数失败 → `status=source_failed`，落失败报告 + 推告警 + 非零退出，报告显式写「不代表已完成筛选后的空池」。
- **排序**：今日成交额降序（`[事实]`），报告显式声明「非形态强弱排名」。
- **口径诊断**：报告附「多头排列断点分布」（哪一对均线断得最多，按计数降序）。五线严格递减是最强的门——2026-07-24 实测 883 只里 842 只栽在这里，命中仅 1 只。该分布**纯观测、不参与筛选**，用途是等真实分布积累够了再决定课程「基本上要多头排列」该怎么放宽，避免拍脑袋改阈值。
- **三档运行**：裸 `daily`（写 `data/reports/pattern-scan/YYYY-MM-DD.md` + 推钉钉）/ `--no-push`（落报告不推送）/ `--dry-run`（仅打印）。非交易日守卫仅在非 dry-run 时生效。
- **守红线**：全标 `[判断]`，不出价位、不给买卖建议、不写交易计划层、不入关注池，不写库（无池无状态）。报告显式声明「形态成立只说明资金进场且空间未透支，不等于应当买入」。课程举例个股（甘李、蓝思、水晶光电等）只作认知实例的历史验证样本，不进任何推送。
- 依赖 `TUSHARE_TOKEN`；推送依赖钉钉配置。主线裁决读取同日串阳首阴归档。

## 断板反包盘中复核

标准入口为 `python3 scripts/main.py board-break tail|open-review-5m|open-review --input-by USER [--push|--no-push] [--json]`。北京时间 09:35、09:40 分别用五根、十根闭合分钟，交接按严格上一 SSE 开放日正式尾盘清单及 SHA256 核验。钉钉按阶段归档和去重。09:35 文案先列候选核验结果、正式观察和缺口，逐股简列名次及判断。见 [盘中断板反包](../../../docs/board-break-intraday.md)。

## 断板反包盘后扫描（board-break）

每交易日 21:20 自动跑（launchd `com.alyx.tradesystem.board-break`，排在 volume-watch 21:00 + sector-correlation 21:15 之后、trend-leader 21:30 之前），也可手动：

```bash
python3 main.py board-break daily
python3 main.py board-break daily --date 2026-06-12 --dry-run   # 只打印，不落盘不推送（历史校准）
python3 main.py board-break daily --no-push                      # 落盘但不推送
python3 main.py board-break daily --no-llm                       # 跳过 LLM 两两 PK，只出加权分排序
```

- **候选筛选（[事实]）**：昨日连板数≥2 只当日断板——断板日涨幅 ≤6%（用户既定 6% 参考位机械换算，非价格预测）且未跌停；仅 10cm 主板参与，剔除 ST。
- **八维度加权打分（[判断]，附依据明细）**：主线板块（volume-watch 当日 Top-K 归属）/ 增持回购 / 定增 / 减持（**250 日分位翻极性**——低位减持记正分、高位减持记负分、中位不计分）/ 其他重大公告（利好/利空）/ 业绩（预告快报方向）/ 近10日涨幅过高 / MACD 零轴上下；单维度取数失败只降级该维度（`missing`/`source_failed`），不中断整批。
- **LLM 两两 PK 循环赛（`--no-llm` 关闭）**：只喂 [事实] 卡（不含加权分），按加权分先截断强池再 `itertools.combinations` 循环赛；单场超时不重试记无效场，其它失败重试 1 次；无效场占比超阈值 → 熔断（`status="melted"`）；PK 理由段经红线过滤后渲染。
- **输出**：双排序（加权分排名 + PK 胜场排名，PK 未跑/熔断显 `—`）+ 每票八维度依据明细 + 脚注（剔除统计/数据完整性/PK 熔断状态）；MD 落盘 `data/reports/board-break/` + 钉钉。
- **三档运行**：裸 `daily`（落盘+推）/ `--no-push`（落盘+仅打印）/ `--dry-run`（只打印，不落盘不推送）。
- **核心源失败**：不产出正常候选清单，落 `source_failed` 失败报告 + 推告警 + 非零退出（launchd 场景可观测）。
- **无池无状态**：不落库、不建观察池；隔日盘中是否突破 6% 交易由用户自行判断，本清单不跟踪。
- 依赖 env 同 volume-watch（`TUSHARE_TOKEN` + 钉钉）；PK 依赖 Antigravity CLI（同 research-digest/cognition-digest 家族，独立 runner），可调 env 见上文表格：`ANTIGRAVITY_BIN`/`AGY_BIN`、`LLM_MODEL`、`LLM_TIMEOUT_SECONDS`（launchd 下建议 180+，见 `launchd-deploy.md`）；红线过滤复用 `services.recommend.formatter.REDLINE_KEYWORDS`。

## 情绪核心生命周期监控（emotion-leader）

- **核心跟踪排序**：当期核心与历史核心退潮反馈（含修复）分区，各前12只；人工确认含确认日起5个交易日有效（age 0..4），最近10个交易日内涨停（age 0..9）、有效人工确认或已刷新核验的当日生命周期新高进入当期。组内先比较数据可判、历史最高板，再比较有效人工优先权、最近涨停日（缺失用启动日）、最大涨幅、创新高和当日绝对涨跌幅；不设正涨幅门槛。日历按逐自然日完整的 trade_calendar 验证，不用行情样本数计龄；缺日历/行情/确认日期单列待核验，不判为退潮。人工到期也适用超过20交易日且回撤≤−30%的归档规则，无涨停记录者从最后确认日计龄；归档缓存保留真实 metric_as_of，不作为今日反馈。

支持手工全量校准与日常增量运行：

```bash
python3 main.py emotion-leader daily --date 2026-08-11 --dry-run
python3 main.py emotion-leader daily --date 2026-08-11 --no-push --input-by codex
python3 main.py emotion-leader daily --date 2026-08-11 --json
python3 main.py emotion-leader daily --date 2026-08-11 --full-refresh --no-push
```

- **发现与晋级**：只读 `daily_market.raw_data` 逐日涨停事实，剔除 ST；二连板进入候选，三连板或当日非 ST 连板高度前二自动晋级。允许停牌造成日期间隔，但连板高度必须逐级递增；回看窗截断时只能按已覆盖开放日保守推断启动日。复盘第 5 步已确认且仍活跃的「连板核心/前排活跃/弹性前排」从 `leader_tracking` 合并为人工核心，不反向写库。
- **打开高度与节点联动**：固定比较目标日非 ST 二板及以上的最高连板数与此前 **20 个开放日**的最高连板数；只有目标日严格创新高才记 `height_breakthrough.status=triggered`，并输出该高度全部核心及其生命周期 `launch_date`。高度对比是 `[事实]`，将这些启动日列为「情绪节点日候选」是 `[判断]`；它不替代事件日历或市场/板块结构确认。20 日窗口、目标日涨停事实或启动日对账任一不完整时必须为 `missing_data`，不得写成未触发。
- **生命周期统计**：启动日为本轮连板第一板，基准为启动日前一交易日收盘；区间 OHLC 全部使用 `utils.qfq.apply_qfq(keys=OHLC_PRICE_KEYS)` 前复权，输出最大涨幅、区间涨幅、距峰值、峰值日、最高连板数和当日状态。因子缺失、错位或目标日行情陈旧时单票 fail-closed 为 `partial`，不退回未复权硬算。
- **波段与归档**：波段标签属于 `[判断]`——收盘自运行峰值回撤不少于 10% 后，重新触及前高才确认下一波；仅自低点反弹不少于 10% 时标候选。非人工核心最后涨停超过 20 个交易日且距峰值不高于 -30% 时只从活跃展示归档，不删除事实。
- **状态与输出**：目标日涨跌停事实不完整为 `source_failed`；历史开放日缺口、申万行业失败或单票行情/复权失败为 `partial`；失败/缺失不得写成空池。裸 `daily` 原子落 `data/reports/emotion-leader/YYYY-MM-DD.{md,json}` 并推钉钉，`--no-push` 落报告不推，`--dry-run`/`--json` 不落不推。
- **增量刷新**：默认读取目标日前最近一份同回看口径的有效 JSON，只刷新上期活跃、本期新晋级、当日重新涨停或第 5 步人工确认标的；上期已归档且未重新触发者只复用旧指标并记录 `metric_as_of/cache_note`，不混入当天活跃统计或来源错误。缓存损坏、口径变化或不存在时自动回退全量；`--full-refresh` 可强制全量校准。
- **只读边界**：不写 SQLite、持仓、关注池、TradeDraft 或 TradePlan；数值标 `[事实]`、波段标 `[判断]`，不出价位、不给买卖建议。

## 盘中实时阈值监控（intraday-monitor）

2026-11-25 新增工商银行A股（601398.SH）`icbc-below-8-88-20261125-1201`：11月25日至12月1日（含，5个SSE开放日），12月2日起停用。沿用每3分钟检查新浪新鲜实时价及钉钉；严格低于8.88元提醒，等于不触发。每日首次已跌破提醒，持续命中去重、恢复至8.88元或以上后再次跌破可重推；其他监控和调度不变。

2026-11-25 新增通达信平均股价（880003.TDX）`avg-price-below-20-40-20261125-26`：仅11月25、26日（2个SSE开放日），11月27日起停用。沿用每3分钟检查新鲜1分钟K线最新收盘价，严格低于20.40元才发钉钉，等于不触发；每日首次已跌破提醒、持续在阈值下去重、恢复至20.40元或以上后再次跌破可重推。提示保留分钟价三位精度；旧26元±1%规则仍独立运行到11月27日，其他规则及调度不变。

2026-11-23 安图生物（603658.SH）新增独立动态前复权五个月均线监控：`antu-bio-near-monthly-ma5-20261123-1218`，11月23日至12月18日（20个SSE开放日），12月19日起停用；盘中每3分钟，最新价进入均线±1%（含边界）时钉钉提醒，持续命中去重、离开后重新进入可再提醒。按完整SSE日历取前4个已完成自然月最后开放日的前复权收盘价，与本月最新价一起平均；Tushare日线/因子须齐全，按新浪实时昨收锚定当前价格坐标，缺日历、数据或新鲜行情时不触发。本月不另计已发生的日收盘；原五周线和39.44元规则不变。

2026-11-17盘中新增顺钠股份（000533.SZ）涨停炸板提醒：`shunna-board-break-20261117`，仅11月17日一个开放日有效，18日起停用。沿用每3分钟新浪行情和钉钉；日内最高价触及按当日昨收和板型计算的涨停价、且最新价严格低于该价时提醒，持续炸板去重，观察到回封后再炸可重推。缺失、陈旧或矛盾行情不告警；其他监控、调度不变。

2026-11-15 提前下线汇顶科技（603160.SH）突破60.90元、昭衍新药（603127.SH）跌破动态前复权MA5、钧达股份（002865.SZ）突破42.15元三条盘中规则。上述规则退出默认监控及真实测试入口，不再为这些规则抓取行情或推送；历史定义、原有效期和正式账本保留，其他规则及每3分钟调度不变。

2026-11-12收盘后新增恒玄科技（688608.SH）触及或跌破动态前复权MA20：`bestechnic-touch-ma20-20261113-16`，仅11月13日和16日两个开放日有效，11月17日起停用。以前19个开放日的Tushare日线和复权因子、按新浪昨收锚定，加当日最新价计算；到达或低于均线（含等于）才提醒。沿用盘中每3分钟及钉钉，首次已命中可提醒，持续去重，回到线上后再触及可重推；缺失或陈旧行情不生成新告警。其他监控和调度不变。

2026-11-12开盘前新增科创50（000688.SH）跌破动态20日均线：`star50-below-ma20-20261112-1209`，11月12日至12月9日首尾包含，共20个开放日，12月10日起停用。前19个开放日的Tushare指数原始收盘点位加新浪当日最新点位求平均，不做股票复权；严格低于才提醒，等于不触发。沿用盘中每3分钟检查和钉钉，当日首次已在线下可提醒、持续去重、恢复后再跌破可重推；历史、日历或新鲜行情缺失不生成新告警。既有科创50动态5日均线规则不变，两条规则独立判断。

2026-11-11新增日出东方（603366.SH）涨停炸板提醒：`richu-board-break-20261111-12`，11月11日、12日两个开放日有效，13日起停用。沿用每3分钟新浪行情与钉钉；按当日昨收和板型计算涨停价，日内最高价等于涨停价且最新价严格低于才提醒。无需采样正好看到涨停，持续炸板去重，观察到回封后再炸可重推；收盘快照可首次识别，不重复确认；缺失、陈旧或不一致行情不生成新告警。其他规则、调度不变。

2026-11-10收盘后新增昭衍新药A股（603127.SH）严格跌破动态前复权MA5：`joinn-below-ma5-20261111-17`，11月11～17日含首尾5个开放日（11、12、13、16、17日），11月18日起停用。用前4个开放日Tushare日线与复权因子、按新浪昨收锚定，再加当日最新价计算；严格低于才提醒，等于不触发。每3分钟检查，首次新鲜行情已在线下可提醒、持续去重、恢复后再跌破可重推；缺数据不生成新告警。沿用钉钉与三账本，不改其他规则或调度，不发送真实测试消息。

2026-11-10收盘后新增登康口腔（001328.SZ）触及或跌破动态前复权MA20：`dengkang-touch-ma20-20261111-24`，11月11～24日含首尾10个开放日，11月25日起停用。用前19个开放日Tushare日线及复权因子、按新浪昨收锚定，再加当日最新价计算；股价到达或低于均线时提醒（含等于，不设附近带）。每3分钟检查，首次已命中提醒、持续去重、回到线上后再触发可重推；缺历史、日历或新鲜行情不告警。沿用钉钉与三账本，不改其他规则或调度，不发送真实测试消息。

2026-11-10追加创业板指（399006.SZ）跌破动态5日均线：`chinext-below-ma5-20261110-16`，11月10～16日含首尾5个开放日（10、11、12、13、16日），11月17日起停用。沿用科创50动态MA5口径：前4个开放日Tushare指数原始收盘点位加新浪当日最新点位除以5，不做股票复权；严格低于才提醒，等于不触发。每3分钟检查，首次新鲜行情已在线下提醒，持续命中去重、恢复后再跌破可重推，缺数据不告警。其他规则及调度不变，保留三账本，不发送真实测试消息。

2026-11-10盘中规则调整（优先于此前瑞芯微有效期说明）：瑞芯微603893.SH的`rockchip-below-209-47-20261109-13`已移出默认监控及真实测试选择，历史定义和账本保留；顺灏股份10.41元规则不变。新增科创50（000688.SH）`star50-below-ma5-20261110-1207`，2026-11-10～12-07含首尾20个开放日，12月8日起停用。新浪最新点位严格低于动态MA5时提醒，MA5=(Tushare前4个开放日指数原始收盘点位之和+当日最新点位)/5，不复权，等于不触发。复用盘中每3分钟、每日首次已在线下提醒、持续去重、恢复后再跌破可重推及钉钉；缺日历、历史或新鲜行情不告警。现有15/30分钟指数成交额监控不变，切换保留三份状态账本，不发送真实测试消息。

2026-11-08追加顺灏股份（002565.SZ）严格突破10.41元监控：`shunhao-breakout-10-41-20261109-13`，2026-11-09～11-13首尾包含，共5个开放交易日，11月14日起停用。新浪实时价格严格>10.41元，等于不触发；盘中每3分钟、每个交易日首次已在线上提醒、持续命中去重、回落至相等或线下后再突破可重推。与瑞芯微209.47元跌破规则独立，不改通用服务、行情源、调度或其他规则；沿用日历/新鲜度/到期pending保护，保留三账本历史和SHA，不写业务库/池/计划、不发送真实测试消息。

2026-11-08新增瑞芯微（603893.SH）跌破209.47元监控：`rockchip-below-209-47-20261109-13`，从下一开放日2026-11-09至11-13首尾包含，共5个交易日，11月14日起停用。新浪实时价格严格<209.47元，等于不触发；沿用盘中每3分钟检查与钉钉，每个交易日首次新鲜行情已在线下提醒，当日持续在线下去重、恢复至相等或线上后再跌破可重推。新规则独立身份，不覆盖瑞芯微已到期的203.90/219.02元历史规则；不改通用服务、行情源、调度或其他监控，不写SQLite/持仓/关注池/计划。沿用交易日历、新鲜度与到期pending保护，部署核对三份账本SHA；不发送真实测试消息，不把模拟测试当成盘中送达验证。

2026-11-30 指数分时放量：上证指数、深证成指、创业板指、科创50监控固定已完成5/15分钟成交额，严格上一交易日同窗增加≥50%推钉钉，规则标识`index-volume-growth-50pct-5m-15m`。旧30%回执可按原规则核验成交额分母，历史命中和发送账本按版本隔离，未命中静默。东方财富原生5分钟金额（元）、15分钟同一交易时段三根合计；缺日历/行情/零基数不补0。复用180秒任务，独立第三账本`index-volume-state.json`，收盘后1～5分钟窗口内重试、过期不补发；切换guard保护三账本，不改原价格规则。见`docs/index-volume-monitor.md`。

指数成交额分项仅在固定窗口收盘后1～5分钟运行，09:48评估09:30～09:45，10:03同时评估09:45～10:00及09:30～10:00；11:33/15:03保留收盘发布延迟，原价格时段守卫不变。使用独立pending/sent、当前窗口失败重试、过期不补发，不沿用下面价格/横截面的同日重试期限；来源失败不伪装无命中。Agent执行check显式带--input-by，真实测试仍需单独授权。

长春燃气均线附近监控：`changchun-gas-near-ma20-20260914-22`，新浪实时 `600333.SH` 价格进入动态前复权 MA20 的 ±1% 区间（含边界）时提醒。MA20=(前19个已收盘开放日的前复权收盘价之和+当日最新价)/20，历史数据按实时昨收锚定到当前价格坐标；同日缓存复用历史、每次最新价更新均线，样本日期或昨收锚变化重新取数，日历/日线/因子/实时行情缺证据 fail-closed。有效期为 2026-09-14～09-22 的7个交易日（14、15、16、17、18、21、22日），盘中每3分钟检查；首次已在区间内提醒、持续在区间内去重、离开后再次进入提醒，9月23日起停止此规则。复用现有 pending/sent 状态与钉钉，不写持仓、关注池或计划层。

长春燃气 MA5 重新站上监控：`changchun-gas-reclaim-ma5-20260914-22`，与上述 MA20 规则独立并存；动态前复权 MA5=(前4个已收盘开放日收盘价之和+当日最新价)/5，沿用相同复权锚与缺源守卫。仅同日观测从价格≤MA5转为价格>MA5时推钉钉，相等不触发；每天首次有效采样只建基线，已在线上或隔夜跳空站上不补报，持续在线上去重，回落至不高于均线后再上穿可重推。有效期2026-09-14～09-22（7个交易日），沿用盘中每3分钟检查，9月23日起停止。

福龙马临时突破监控：`fulongma-breakout-14-36-20260916-24`，新浪实时 `603686.SH >14.36元`（严格大于，等于不触发）；有效期2026-09-16～09-24首尾包含，共7个开放交易日（16、17、18、21、22、23、24日），9月25日起停止。沿用盘中每3分钟、首次已突破提醒、同日持续命中去重、回落至阈值或下方后再次突破提醒；复用原有日历/新鲜度守卫与钉钉，其他监控不变。 2026-09-16将阈值从14.15调整为14.36，使用新规则身份避免继承旧命中状态；旧规则退出默认监控，原有效期不延期。

2026-09-16：有研硅（688432.SH）旧46.14元监控已按用户要求下线，`youyan-silicon-breakout-46-14-20260916-30` 从 `DEFAULT_RULES` 移除，不再为该规则取数、告警或提供 `e2e-test` 选择。历史规则定义与状态仅供审计，监控能力与其他规则保留。

欣旺达7个交易日临时监控：`sunwoda-breakout-19-94-20260917-28`，新浪实时 `300207.SZ >19.94元`，严格大于、等于不触发。有效期2026-09-17～09-28首尾包含，共7个开放交易日（17、18、21、22、23、24、28日），周末与中秋休市不计入，9月29日起停止该规则取数与推送。沿用盘中每3分钟、首次已突破提醒、同日持续命中去重、回落至阈值或下方后再次突破提醒，复用日历/新鲜度守卫与钉钉；其他监控、历史状态不变，不写持仓、关注池或计划层。

双星新材一个月临时监控：`shuangxing-materials-breakout-12-98-20260917-1016`，新浪实时 `002585.SZ >12.98元`，严格大于、等于不触发。用户于9月16日收盘后新增，按下一交易日9月17日起至2026年10月16日（首尾包含，30自然日）有效，10月17日起停止该规则取数与推送；交易日盘中每3分钟检查，首次已突破提醒、同日持续命中去重、回落至阈值或下方后再次突破提醒。复用日历/新鲜度门禁、pending/sent状态和钉钉，福龙马14.36与有研硅旧46.14元规则下线状态不变，不写持仓、关注池或计划层。

2026-09-17大金重工阈值替换：旧35.95元规则退出默认监控与真实测试入口，历史定义及状态仅供审计。新规则 `dajin-heavy-breakout-41-96-20260917-28` 监控新浪实时 `002487.SZ >41.96元`（严格大于，等于不触发），使用独立规则标识避免继承旧命中状态。有效期重新设为2026-09-17～09-28首尾包含的7个交易日（17、18、21、22、23、24、28日），周末及中秋休市不计入，9月29日起停止此规则取数与推送。沿用盘中每3分钟、首次已突破提醒、同日持续命中去重、回落至阈值或下方后再次突破提醒；其他监控不变。

飞龙股份10个交易日临时监控：`feilong-breakout-57-16-20260917-1008`，新浪实时 `002536.SZ >57.16元`（严格大于，等于不触发）。有效期2026-09-17～10-08首尾包含，共10个开放交易日（9月17、18、21、22、23、24、28、29、30日和10月8日），周末、中秋及国庆休市不计入，10月9日起停止该规则取数与推送。沿用盘中每3分钟、首次已突破提醒、同日持续命中去重、回落至阈值或下方后再次突破提醒，复用日历/新鲜度守卫与钉钉；其他监控及历史状态不变。

飞龙股份3个交易日均线上穿监控：`feilong-reclaim-ma5-20260921-23`，新浪实时 `002536.SZ` 从不高于动态前复权MA5变为严格高于时提醒，等于不触发；MA5=(前4个已收盘开放日的前复权收盘价之和+当日最新价)/5，Tushare日线及复权因子按实时昨收锚定当前价格坐标。有效期2026-09-21～09-23首尾包含，共3个交易日，9月24日起停止该均线规则的历史取数与推送。每日首次有效采样只建基线，已在线上或隔夜跳空不补报；持续在线上去重，回落至不高于均线后再次上穿可重推。原57.16元突破监控继续独立运行至10月8日，同股行情复用；沿用盘中每3分钟、日历/新鲜度/历史覆盖守卫及钉钉，缺证据不建基线、不发提醒，不改历史状态和其他监控。

2026-09-23：科翔股份（300903.SZ）108.30元监控已按用户要求提前下线，`kexiang-below-108-30-20260922-1008` 从 `DEFAULT_RULES` 移除，不再为该规则取数、告警或提供真实 `e2e-test` 选择。原有效期9月22日至10月8日仅作历史审计，规则定义与历史状态保留，不再表示启用；监控能力、每3分钟调度及其他标的保持不变。

中材科技3个交易日临时监控：`zhongcai-tech-below-59-00-20260924-29`，新浪实时 `002080.SZ <59.00元`（严格小于，等于不触发）。9月24日开盘前新增，有效期2026-09-24～09-29首尾包含，覆盖9月24、28、29日三个开放日，中秋及周末休市不计入；9月30日起停止该规则取数与推送。沿用盘中每3分钟、首次已跌破提醒、同日持续命中去重、回升至阈值或上方后再次跌破提醒，复用日历/新鲜度守卫与钉钉；科翔股份保持下线，其他监控及历史状态不变。

气派科技7个交易日临时监控：`chipower-reach-37-11-20260929-1014`，新浪实时 `688216.SH <=37.11元`（等于也触发）。9月29日开盘前新增，有效期2026-09-29～10-14首尾包含，覆盖9月29、30日和10月8、9、12、13、14日七个开放日，国庆及周末休市不计入；10月15日起停止该规则取数与推送。沿用盘中每3分钟、首次已到线或线下提醒、同日持续命中去重、回升至严格高于37.11元后再次跌至该价或以下提醒，复用日历/新鲜度守卫与钉钉；其他规则与历史状态不变。

瑞芯微3个交易日临时监控：`rockchip-below-203-90-20260929-1008` 与 `rockchip-above-219-02-20260929-1008`，新浪实时 `603893.SH <203.90元` 或 `>219.02元`（两条独立规则，严格比较，等于不触发）。9月29日开盘前新增，有效期2026-09-29～10-08首尾包含，覆盖9月29、30日和10月8日三个开放日，国庆休市不计入；10月9日起停止该规则取数与推送。沿用盘中每3分钟、首次已命中提醒、同日持续命中去重、退出各自命中区间后再次进入提醒，复用日历/新鲜度守卫与钉钉；气派科技等其他规则及历史状态不变。

先导基电3个交易日临时监控：`xiandao-breakout-49-72-20260929-1008`，新浪实时 `600641.SH >49.72元`（严格大于，等于不触发）。9月29日盘中新增，启用后开始观察，不追补此前行情；有效期2026-09-29～10-08首尾包含，覆盖9月29、30日和10月8日三个开放日，国庆休市不计入；10月9日起停止该规则取数与推送。沿用盘中每3分钟、首次已突破提醒、同日持续命中去重、回落至阈值或以下后再次突破提醒，复用日历/新鲜度守卫与钉钉；瑞芯微等其他规则与历史状态不变。

圣邦股份10个交易日临时监控：`sgmicro-breakout-103-41-20261009-22`，新浪实时 `300661.SZ >103.41元`（严格大于，等于不触发）。10月8日收盘后新增，从下一开放日10月9日起计满10天；有效期2026-10-09～10-22首尾包含，覆盖10月9、12、13、14、15、16、19、20、21、22日，周末不计入；10月23日起停止该规则取数与推送。沿用盘中每3分钟、首次已突破提醒、同日持续命中去重、回落至阈值或以下后再次突破提醒，复用日历/新鲜度守卫与钉钉；其他规则与历史状态不变。

指数压力位7个交易日监控（2026-10-12盘前按用户截图新增）：新浪实时上证指数 `000001.SH >3870点` / `>3930点` 两档独立提醒、创业板指 `399006.SZ >3140点`、科创200 `000699.SH >1400点`、中证1000 `000852.SH >7340点`，全部严格大于，等于不触发。规则分别为 `sse-composite-breakout-3870-20261012-20`、`sse-composite-breakout-3930-20261012-20`、`chinext-breakout-3140-20261012-20`、`star200-breakout-1400-20261012-20`、`csi1000-breakout-7340-20261012-20`；有效期2026-10-12～10-20首尾包含，覆盖10月12、13、14、15、16、19、20日，周末不计入，10月21日起停止这五条规则取数与推送。沿用盘中每3分钟、首次新鲜行情已突破提醒、同日持续命中去重、回落至压力位或以下后再次突破提醒；同一上证行情复用，不改变既有3955点站上规则。截图仅提供用户指定阈值，不据此预测价格或发送推广信息。

方盛制药延长7个交易日（2026-10-12新增）：原 `fangsheng-reach-11-11-20260921-1012` 与历史状态保持，10月12日仍按原规则执行；新增接续规则 `fangsheng-reach-11-11-20261013-21`，新浪实时 `603998.SH >=11.11元`（保持达到或高于，等于也触发）。新增有效期2026-10-13～10-21首尾包含，覆盖10月13、14、15、16、19、20、21日，10月22日起停止该标的当前两条规则取数与推送；新旧窗口无重叠、无空档，沿用盘中每3分钟、首次命中提醒、同日去重与回落后再达标提醒；不重置今天去重记录、不更改旧定义或历史账本，其他规则不变。

伊利股份跌破27.31元（2026-10-13新增）：默认规则 `yili-below-27-31-20261013-26`，新浪实时 `600887.SH <27.31元`，严格跌破、等于不触发；有效期2026-10-13～10-26首尾包含，覆盖10月13、14、15、16、19、20、21、22、23、26日共10个交易日，周末不计，10月27日起停止该规则取数与推送。沿用盘中每3分钟、首次已跌破提醒、同日持续命中去重，恢复到27.31元或以上后再次跌破可重推；正式状态与历史账本不重置，其他规则不变。

旋极信息与有研新材3个交易日监控（2026-10-14盘前新增）：默认规则 `xuanji-breakout-3-76-20261014-16` 监控新浪实时旋极信息 `300324.SZ >3.76元`；`grinm-materials-below-42-40-20261014-16` 监控有研新材 `600206.SH <42.40元`，分别为严格突破/跌破，等于各自阈值不触发。有效期2026-10-14～10-16首尾包含，覆盖10月14、15、16日共3个开放交易日，10月17日起停止两条规则取数与推送。沿用盘中每3分钟与钉钉，首次新鲜行情已命中提醒、同日持续命中去重，恢复至各自未命中区间后再命中可重推；两条独立状态，同批行情复用，缺日历或陈旧行情不误报，正式状态、历史账本及其他规则不变。有研新材600206与有研硅688432是不同标的，不恢复已退役规则。

2026-10-14气派科技（688216.SH）37.11元监控按用户要求下线：`chipower-reach-37-11-20260929-1014` 从 `DEFAULT_RULES` 与真实 `e2e-test` 选择中移除，不再为该规则取数或推送。原定义、9月29日至10月14日的历史窗口及状态保留供审计，不再表示当前启用；不得重置正式账本。发布前检查两份状态的 pending 安全性，旧规则待发送事件不得随其他监控误推；其他监控和每3分钟检查能力保留。

襄阳轴承7个交易日突破监控（2026-10-14盘前新增）：默认规则 `xiangyang-bearing-breakout-11-97-20261014-22`，新浪实时 `000678.SZ >11.97元`，严格突破、等于不触发。有效期2026-10-14～10-22首尾包含，覆盖10月14、15、16、19、20、21、22日共7个开放交易日，周末不计，10月23日起停止该规则取数与推送。沿用盘中每3分钟及钉钉，首次新鲜行情已突破提醒、同日持续命中去重、回落至阈值或以下后再次突破可重推；复用日历/新鲜度守卫、缺证据不误报，其他规则及正式状态、历史账本不变，气派科技保持下线。

2026-10-25伊利股份与方盛制药各延长10个交易日：伊利原 `yili-below-27-31-20261013-26` 保留至10月26日，新增 `yili-below-27-31-20261027-1109`，新浪实时 `600887.SH <27.31元`（等于不触发），追加窗口2026-10-27～11-09首尾包含，开放日为10月27、28、29、30日及11月2、3、4、5、6、9日，11月10日起停用。已到期方盛不追补10月22、23日空档，新增 `fangsheng-reach-11-11-20261026-1106` 从下一开放日10月26日恢复，新浪实时 `603998.SH >=11.11元`（等于触发），窗口2026-10-26～11-06首尾包含，开放日为10月26、27、28、29、30日及11月2、3、4、5、6日，11月7日起停用。两条各10个交易日、周末不计；各自新旧窗口不重叠，原定义与历史账本不改、不重置正式状态。沿用盘中每3分钟与钉钉，首次新鲜行情已命中提醒、同日持续命中去重、恢复后再命中可重推，缺日历或陈旧行情不误报；其他监控与退役状态不变。

2026-10-26新增云汉芯城5个交易日监控：`yunhan-below-105-49-20261026-30` 使用新浪实时 `301563.SZ <105.49元`，严格跌破，等于不触发；窗口2026-10-26～10-30首尾包含，覆盖10月26、27、28、29、30日，10月31日起不再为该规则取数或推送。沿用盘中每3分钟、首次新鲜行情已跌破提醒、同日持续跌破去重、恢复至监控线或以上后再跌破可重推、日历及行情新鲜度fail-closed守卫与钉钉；独立规则身份，原监控及历史账本不改、不重置正式状态，不发送真实测试消息。

2026-10-26收盘后新增科创50跌破1257点监控：独立规则 `star50-below-1257-20261027-1109` 使用新浪实时 `000688.SH <1257点`，严格低于、等于不触发。从下一开放日2026-10-27起计满10个交易日，至2026-11-09首尾包含，开放日为10月27、28、29、30日及11月2、3、4、5、6、9日；11月10日起停止该规则取数与推送。沿用盘中每3分钟与钉钉，首次新鲜行情已跌破提醒、同日持续命中去重、恢复到1257或以上后再跌破可重推；缺日历或陈旧行情fail-closed。历史科创50的1572/1582/1700规则不恢复，不继承旧命中与待发送状态，其他监控及正式历史账本不改、不重置；不发送真实测试消息。

2026-10-30盘前新增中证2000跌破2585.35点监控：`csi2000-below-2585-35-20261030-1109` 使用 `932000.CSI <2585.35点`，严格小于，等于不触发；有效期2026-10-30～11-09首尾包含，共7个开放日（10月30日及11月2、3、4、5、6、9日），11月10日起停止该规则取数与推送。新增 `EastmoneyProvider` 经 `setup_providers` 注册为 `eastmoney`，沿用既有 `providers.eastmoney.enabled/priority`（缺省启用、类默认优先级5）；仅接受显式注册的 `932000.CSI`，请求东方财富HTTPS `api/qt/stock/get` 的 `secid=2.932000`、`fltt=2`，不使用ETF或其他指数代理。代码与名称严格核验，点位不二次缩放，量由手转股、额为元，`f86`行情时间戳转换为上海时区，绝不以抓取时间代替；请求8秒超时、最多2次，使用不继承环境代理的独立会话。缺身份/量价/时间、非有限数、过期或未来行情均fail-closed，不把失败报成未触发。沿用每3分钟、首次已跌破提醒、持续命中去重、恢复后再跌破可重推、pending/sent及钉钉；不改变新浪股票源优先顺序，不重置两份正式账本，不发送真实测试消息。数据源解析、生产注册及规则/服务集成测试分别见 `test_eastmoney_provider.py`、`test_intraday_monitor_csi2000.py`。

有研硅7个交易日新阈值监控：`youyan-silicon-breakout-57-96-20260922-1008`，新浪实时 `688432.SH >57.96元`（严格大于，等于不触发）。9月21日收盘后新增，从下一交易日起计满7天：有效期2026-09-22～10-08首尾包含（9月22、23、24、28、29、30日和10月8日），周末、中秋及国庆休市不计入，10月9日起停止该规则取数与推送。沿用盘中每3分钟、首次已突破提醒、同日持续命中去重、回落至阈值或下方后再次突破提醒，复用日历/新鲜度守卫与钉钉；旧46.14元规则仍不在默认监控或真实E2E选择中，历史定义与状态保留，其他监控不变。

南华生物单日断板监控：`nanhua-bio-board-break-20260923`，新浪实时 `000504.SZ`，仅2026-09-23一个交易日有效，9月24日起停止该规则取数与推送。复用 `threshold_mode=daily_up_limit`：依据实时昨收及证券板型计算当日涨停价（分位四舍五入，不写死价位），最新价严格低于该线时提醒，等于不触发；首次未封板提醒，持续未封板去重，回封后再开板可重推。盘中仅标注“当前未封涨停，最终是否断板以收盘为准”；收盘仍未封板另发一次断板确认，必须取得不早于15:00的终态行情，可由既有15:01～15:05补采窗口完成。沿用盘中每3分钟、日历/新鲜度守卫及钉钉；昨收或终态行情缺失不误报，其他监控和历史状态不变，已下线的金健米业/红四方/京粮控股不恢复。

新增临时规则 `medicilon-below-87-65-20260907-1006`：新浪实时 `688202.SH` 美迪西最新价格严格 `<87.65元`，有效期为 2026-09-07 至 2026-10-06（首尾包含，共 30 个自然日，交易日盘中执行）。等于不触发；首次观察已在线下会提醒，同日持续命中去重，恢复到线上或等于阈值后再次跌破可重推；10月7日起不再抓取或推送该规则。其余规则、交易日历、新鲜度、独立状态与调度边界不变。

2026-09-20方盛制药监控续期：旧规则 `fangsheng-reach-11-11-20260903-16` 已到期并退出默认监控与真实测试入口，历史定义和状态保留供审计。新规则 `fangsheng-reach-11-11-20260921-1012` 从下一交易日2026-09-21重新计满10个交易日，至2026-10-12（首尾包含；9月21、22、23、24、28、29、30日及10月8、9、12日），不追补9月17、18日。仍监控新浪实时 `603998.SH >=11.11元`，等于触发；首次已命中提醒、同日持续命中去重、回落线下再触达提醒。10月13日起停止该规则取数与推送；使用独立规则标识，不修改旧命中记录，沿用盘中每3分钟及现有钉钉、日历、新鲜度守卫，其他监控不变。

新增三条两周临时规则：`haoxiangni-breakout-11-24-20260909-22`（新浪实时 `002582.SZ` 好想你严格 `>11.24元`）、`pinwo-foods-breakout-25-89-20260909-22`（`300892.SZ` 品渥食品严格 `>25.89元`）、`liangpin-store-breakout-10-17-20260909-22`（`603719.SH` 良品铺子严格 `>10.17元`）。三条有效期均为 2026-09-09 至 2026-09-22（首尾包含，共 14 个自然日，交易日盘中执行）；等于不触发，首次观察已在线上提醒，同日持续命中去重，回落到阈值或下方后再次突破可重推；9月23日起不再抓取或推送对应规则。

独立 launchd `com.alyx.tradesystem.intraday-monitor` 每 3 分钟做一次无时区 tick，并额外固定在本机 09:59 补扫一次（runner 仍以 Asia/Shanghai 二次门禁），runner 在上海交易时段 `09:30-11:30 / 13:00-15:00` 做常规检查；Python 对 11:30/15:00 结束分钟保留不足 1 分钟的进程启动宽限，另允许 `15:01-15:05` 补取不早于 15:00 的终态行情。长期规则包括：新浪实时 `000001.SH` 上证指数从 3955 点下方站上 3955 点（`>=3955`），以及同花顺官方实时 `883421.THS` 同花顺全A（沪深）相对昨收的单日涨跌幅严格 `<-4.00%`；等于 -4.00% 不触发。横截面规则在 `09:30 <= quote_time < 10:00` 批量扫描最新价达到交易所正式涨停价且当日累计成交额 `>=100亿元` 的 A 股，同股当日只推一次。临时规则包括：2026-08-31 的 `300285.SZ` 国瓷材料严格跌破 67.22 元，以及 2026-08-31～09-02 的 `688361.SH` 中科飞测严格跌破前 5 个已收盘交易日的前复权 MA5。历史科创50/凯莱英临时规则保留审计，金健米业、红四方、京粮控股三条断板规则保持下线。

```bash
python3 main.py intraday-monitor check             # 正式检查；命中时写 pending 并推钉钉
python3 main.py intraday-monitor check --dry-run   # 只预览，不写状态、不推送
python3 main.py intraday-monitor check --json      # 输出结构化运行回执
python3 main.py intraday-monitor e2e-test --rule-id RULE_ID --input-by USER --confirm-real-push --json  # 仅在用户授权后做一次真实链路测试
```

- **当前规则**：`sse-composite-reclaim-3955` 使用 `direction=above`、`inclusive=True`、`emit_on_initial_match=False`、动作“站上”。必须先观察到 `<3955`，随后 `>=3955` 才推送；启动或当日首次检查已在线上不补发，持续在线上不重复，跌回下方后再次站上可重推。
- **同花顺全A（沪深）单日跌幅规则**：`ths-all-a-hushen-daily-drop-over-4pct` 使用 `883421.THS`、`value_mode=daily_pct_change`、`direction=below`、`inclusive=False`。比较值固定由同一份实时回包中的“最新点位 / 昨收 - 1”计算并规范到 8 位小数，不信任外部涨跌幅展示字段；严格小于 -4.00% 才触发，等于不触发。数据源为同花顺官方 `realhead_v6`，必须同时提供最新点位、昨收与 `updateTime`；日期非当天、更新时间超过 10 分钟、昨收非正或 JSONP 布局漂移均 fail-closed。首次已跌超 4% 会提醒，持续命中去重，恢复到 -4% 或上方后再次跌破可重推。规则长期有效，直至用户下线。
- **10点前百亿成交涨停板**：`limit-up-amount-100b-before-1000` 使用当前上市 A 股清单与新浪批量实时行情，累计成交额按元换算为亿元并以 `>=100` 命中；这里的可证事实是“最新成交价达到正式涨停价”，不把未采集盘口队列伪装成“封单仍在”。涨停价复用 `utils.price_limit.compute_limit_prices`，覆盖沪深主板 10%/ST 5%、双创 20%、北交所 30% 与交易所分币舍入，基金、沪深上市后前五开放日及北交所上市首日无涨跌幅限制股票不误报。新浪部分响应或行情时间不可判时标 `partial`，已确认命中仍进账本推送，缺失不得伪装完整空池。独立状态 `data/runs/intraday-monitor/market-scan-state.json` 以“规则+股票+交易日”去重；同一 tick 多票合并一条钉钉，失败 pending 可在 10:00 后继续重试且不再抓行情，跨日过期。
- **科创50两交易日临时规则**：`star50-breakout-1700-20260821-24` 使用 `direction=above`、`inclusive=False`、`emit_on_initial_match=True`、动作“突破”。8 月 21 日或 24 日首次检查若已严格高于 1700 点即推送；等于 1700 点不触发，持续高于去重，回到 1700 点或下方后再次突破可重推。规则自然日期窗口为 8 月 21～24 日，周末由交易日历门禁在 provider 前阻断，8 月 25 日起不再请求科创50行情。
- **凯莱英两交易日临时规则**：`kailaiying-breakout-172-26-20260821-24` 使用 `002821.SZ`、`direction=above`、`inclusive=False`、`emit_on_initial_match=True`、动作“突破”。8 月 21 日或 24 日首次检查若已严格高于 172.26 元即推送；等于 172.26 元不触发，持续高于去重，回到 172.26 元或下方后再次突破可重推。规则自然日期窗口为 8 月 21～24 日，周末在 provider 前阻断，8 月 25 日起不再请求。
- **一日临时规则**：`litong-electronics-below-123-92-20260811` 使用 `direction=below`、`inclusive=False`、`emit_on_initial_match=True`，`valid_from=valid_until=2026-08-11`。当日首次观察若已严格低于 123.92 元即推送；等于 123.92 元不触发，持续低于去重，恢复到阈值或上方后再次跌破可重推。8 月 11 日之前和之后都在行情请求前自动排除。
- **国瓷材料一日临时规则**：`guoci-materials-below-67-22-20260831` 使用 `300285.SZ`、`direction=below`、`inclusive=False`、`emit_on_initial_match=True`，仅在 2026-08-31 生效。最新价严格低于 67.22 元即推送；等于不触发，持续低于去重，恢复后再次跌破可重推；生效日前后均在行情请求前排除。
- **中科飞测三交易日 MA5 临时规则**：`zhongke-feice-below-previous-ma5-20260831-0902` 使用 `688361.SH`，在 2026-08-31～09-02 生效。阈值是目标日之前最近 5 个、经本地只读交易日历确认的已收盘开放日收盘价简单平均；历史收盘价与复权因子必须逐日完整对齐，先统一前复权到最近样本日，再用新浪实时 `pre_close` 锚到当日盘口坐标，防止今天恰为除权日时误报。盘中最新原始价严格低于该 MA5 才触发，等于不触发；同一交易日阈值写入规则状态缓存，避免每 3 分钟重复拉取不可变历史。日历、日线、复权因子、实时前收盘、样本数量或日期任一缺失均 fail-closed 为 `partial/source_failed`，不得推送伪信号。
- **已下线规则**：金健米业、红四方、京粮控股三条生产规则，以及旧科创50跌破1572/收复1582规则，均不在 `DEFAULT_RULES`。正式状态文件不删除，历史状态只作审计保留；退役规则的 pending 会按既有过期机制丢弃，不补发旧提醒。新增的科创50与凯莱英规则均使用独立 rule id，不继承旧状态。
- **扩展方式**：单标的阈值由 `MonitorRule` 配置，`value_mode=price|daily_pct_change` 区分价格/点位与单日涨跌幅比较值；横截面扫描由 `MarketScanRule` 配置。抓取、匹配、pending/sent 账本、推送与调度彼此分层。新增同类横截面条件不修改 launchd 或单标的状态机。`threshold_mode=daily_up_limit` 与横截面涨停判断均复用 `utils.price_limit.compute_limit_prices`；`threshold_mode=previous_close_ma` 复用只读交易日历与 `utils.qfq.apply_qfq`，动态均线缺证据时失败关闭。
- **可靠性**：行情日期必须为上海当日，行情时间最多陈旧 10 分钟；旧行情/缺行情 fail-closed。事件先原子写对应状态文件 pending，再推钉钉；发送失败保留到同一交易日下一 tick 重试，成功后才记 sent。切换 runtime 前 transition guard 同时核对两个状态文件，未知 pending 会机械阻断回滚。
- **真实链路测试**：CLI `e2e-test` 可用 `--rule-id` 选择任一当前生效的注册生产规则（默认上证 3955），并必须带 `--input-by` 与一次性显式确认 `--confirm-real-push`；缺少确认时在 provider 初始化、日历、行情与推送之前返回 `authorization_required`，已过期规则同样在 provider 前返回 `inactive_rule`。必须经用户单独授权后，才可在交易时段以新鲜真实行情和仅本次测试线验收。测试不读写正式状态；只有退出码 0、`status=complete`、`pushed=true` 才能报告成功。
- **边界**：监控线是用户给定条件，只标 `[事实]`，不构成买卖建议，不写 SQLite、TradeDraft、TradePlan、持仓或关注池。Mac 休眠期间 launchd 不触发；需要强保障时须配盘中唤醒或迁 VPS。

## 全市场盘中半小时扫描（intraday-summary）

独立 launchd `com.alyx.tradesystem.intraday-summary` 每分钟轻量 tick，只在上海目标槽位后的 5 分钟内进入命令；Python 再用只读 `trade_calendar` 确认交易日。09:30 与 13:00 仅保存开盘/午后基线，10:00、10:30、11:00、11:30、13:30、14:00、14:30、15:00 生成最近半小时盘面摘要并推钉钉。

```bash
python3 main.py intraday-summary run              # 当前槽位：保存快照/报告并推送
python3 main.py intraday-summary run --dry-run    # 只计算打印，不写文件、不推送
python3 main.py intraday-summary run --no-push    # 保存快照/报告，不推送
python3 main.py intraday-summary run --json       # 结构化运行回执
```

- **两点快照口径**：每个槽位用当前上市 A 股清单批量取新浪实时行情；全市场有效股票不少于 4000 且覆盖至少 95%，行情日期必须为上海当日、陈旧不超过 10 分钟。半小时涨跌用两点最新价差分，区间成交额用新浪累计成交额差分；上午收盘和午后开盘不跨午休比较。
- **摘要内容**：默认精简版依次显示一句结论、核心变化和板块持续性。对照同日相邻完整槽位的报告汇总值，不跨午休。钉钉以短列表展示，并附个股波动榜上行、下行各五只。指数、行业和个股的完整明细留在本地可折叠 HTML，缺口仍直接显示。见 `docs/intraday-summary-report.md`。
- **失败与缺口**：交易日历缺失、实时源失败、全市场覆盖不足均 fail-closed，不生成正常摘要；缺少上一槽位基线时仍推当前快照，但明确标 `partial` 与“最近半小时未计算”；申万映射或宽基缺失只降级对应段，不把缺口写成 0 或完整空值。
- **落盘与送达**：滚动快照与 outbox 落 `data/runs/intraday-summary/state.json`，精简正文及完整事实 Markdown/HTML 落 `data/reports/intraday-summary/YYYY-MM-DD/HHMM.md/.html`；两份报告落盘后才将摘要进入 pending，钉钉成功后才记 sent，失败在同槽位 5 分钟窗口内重试，同一槽位已送达后不重复抓取或推送。跨日旧 pending 过期。
- **只读边界**：不写 SQLite、持仓、关注池、TradeDraft 或 TradePlan，不预测后续方向、不构成买卖建议。Mac 休眠或错过槽位 5 分钟窗口时不补发陈旧摘要；需要强保障时须配置盘中唤醒或迁 VPS。

## 盘中尾盘强势股扫描（tail-scan）

工作日 14:40 per-task launchd（`com.alyx.tradesystem.tail-scan`），不进 `schedule`/APScheduler；休眠期间不触发（需盘中 mac 唤醒）。也可手动执行：

```bash
scripts/project-python scripts/main.py tail-scan daily
scripts/project-python scripts/main.py tail-scan daily --dry-run --no-llm  # 实时预览，不调用模型、不落盘、不推送
scripts/project-python scripts/main.py tail-scan daily --no-push                      # 落盘但不推送
scripts/project-python scripts/main.py tail-scan daily --no-llm                       # 跳过 LLM 两两 PK
scripts/project-python scripts/main.py tail-scan daily --min-pct 7 --min-amount 20    # 显式指定筛选阈值（同默认值）
```

- **候选筛选（[事实]）**：全市场实时快照（`get_realtime_quotes`，sina 分片源单点脆弱，14:40 单次触发失败自动重试一次，仍失败落 `source_failed`）→ 涨幅 > `--min-pct`（默认 7%）∩ 非ST ∩ 成交额 > `--min-amount`（默认 20 亿）∩ 未涨停；涨停按实时价是否触及板块制度、前收盘价及交易所分币舍入后的正式涨停价判定，在构建事实卡与 PK 前直接剔除。上市后前 5 个开放日属无涨跌幅限制日，不套用常规理论涨停价；上市日或所需交易日历无法确认时落 `source_failed`，不猜测。
- **四维事实卡（[事实]，单维度取数失败只降级该维度不中断整批）**：逻辑（T-1 主线申万二级 Top-K + 同花顺概念资金流 T-1 Top-M + 老师观点命中）/ 三位一体（候选池内涨幅名次 + 指数背景）/ 节奏（近5日涨幅、是否站上均线、连涨天数、半日成交额追平昨日全日节奏的首次放量加速代理 `first_surge`）/ 节点（距前高距离、是否突破前高）。
- **两层概念上下文（每票同时展示）**：`get_stock_concept_memberships` 按候选代码反查同花顺 `type=N` 的扫描时当前快照，归属概念复用共享成员数 `<=300` 过滤；这是当前公开静态归属，**不是历史 as-of 快照**，完整过滤后列表只供报告和产业证据匹配，报告最多展示 5 个并标总数，不进入粗分或 PK。T-1 热概念严格取上一交易日资金流，按净流入排序后先用 `company_num<=300` 剔除容器，再向后补足 Top8；逐票命中按热榜顺序，报告最多展示 2 个。兼容字段 `concept_names` / `concept_status` / `in_hot_concept` 仍只表示 T-1 热命中并维持原粗分语义；`stock_concept_*` 表示当前归属。状态不得混淆：归属 `missing` 是成功反查但无可用窄概念，`source_failed` 是归属源失败；热概念 `source_failed` 是资金流失败或为空，`coverage_failed` 是宽度数据不足以安全过滤，`member_failed` 是单票归属失败，只有 `concept_status=ok` 且命中列表为空才是确定未命中。
- **产业逻辑增强（每票展示）**：`[事实·主营]` 由 Tushare `stock_company` 主源、AkShare `stock_zyjs_ths` 补缺，摘要优先级为 `main_business` > `introduction` > `business_scope`；这是扫描时取得的当前公开静态资料，**不是历史 as-of 快照**。`[判断·产业链位置]` 只基于申万二级、主营摘要与产品做受控归纳，不引入模型自由发挥。
- **近30自然日催化（只读本地证据）**：`teacher_notes` 仅按标准股票代码精确命中，慧博摘要仅按股票名称精确命中，`industry_info` 基于申万二级、主营摘要、产品或已验证概念标签做受控匹配；证据分别保留 `[事实]`、`[老师观点]`、`[研报观点]`、`[来源陈述]` 边界标签。任一来源失败只降级主营或催化对应维度，不中断整批筛选与报告。
- **粗权重分**：仅用于 PK 强池截断（`PK_POOL_MAX=12`）与排序破平，**不进 PK prompt**；PK 只喂边界受控字段（产业链位置显式保留程序 `[判断]`，近期催化保留事实/观点/来源标签）。
- **LLM 两两 PK**：至少两只候选才调用 OpenAI Responses API，固定 `gpt-6.3-astra`、`reasoning.effort=high`。校验回包模型、胜者和理由。最多 8 场并发，单场 API 最多 60 秒。失败或裁决无效时在剩余预算内由 Antigravity CLI 兜底一次，备用进程并发上限 2，排队也计时。启动、鉴权、限流或配置错误后，尚未发起请求的对局直接用 CLI，保留在途请求的有效结果。按原配对顺序计分，迟到结果不计。报告列有效场次、两路各自判定数并标出备用对局。整批共用 180 秒，超时或无效场率超过 50% 时仅列粗分排序。`--no-llm` 同时关闭两路。
- **输出**：候选清单按 PK 名次 / 粗分排序，排序标 `[判断]`，每票显示 `[事实·主营]`、`[判断·产业链位置]` 与近期催化分层标签；数据时效声明区分实时快照、T-1 逻辑/板块、当前公开静态主营和近30自然日催化。本地 MD 在 `data/reports/tail-scan/` 保留全量；钉钉正文超长时限制为 ≤18000 UTF-8 bytes、最多前12个完整候选块，并附完整报告路径，绝不从候选块中间截断。
- **三档运行**：裸 `daily`（落盘+推）/ `--no-push`（落盘+仅打印）/ `--dry-run`（只打印，不落盘不推送）。
- **核心源失败**：不产出正常候选清单，落 `source_failed` 失败报告 + 推告警 + 非零退出（launchd 场景可观测，镜像 board-break）。
- **无池无状态**：不落库、不建观察池、不写交易计划层。
- 行情与钉钉配置沿用原任务。API 使用 `OPENAI_API_KEY`，备用 CLI 使用本机登录态及 `ANTIGRAVITY_BIN` / `AGY_BIN`，按 `utils.llm_cli` 解析备用模型。两路都受 `LLM_TIMEOUT_SECONDS` 上限约束。`--dry-run` 仍可能产生调用费用，离线核验模型逻辑用隔离测试。

## 4日均线二波观察池（ma-breakout）

每个交易日 14:50 自动跑一次尾盘实时快照（launchd `com.alyx.tradesystem.ma-breakout`）；不再运行 21:35 收盘版。macOS 休眠错过可接受，补触发若不在上海 14:45～15:00 会安全跳过。也可在该时间窗内手动：

```bash
python3 main.py ma-breakout daily
python3 main.py ma-breakout daily --date 2026-06-12 --dry-run  # 日期必须是上海当日
python3 main.py ma-breakout daily --windows 5,10 --leader-lookback-days 60 --top-n 30 --no-push
python3 main.py ma-breakout daily --json
```

- **口径**：用于二波，不找当前才冒出来的强票，也不找太久远的老龙头。先从 `leader_tracking`（复盘第 5 步人工确认最票/龙头）取目标日前近端历史龙头宇宙，默认近 60 自然日（可用 `--leader-lookback-days` 调整；若首次出现较早但最近仍被跟踪，也保留）。`trend_leader_pool` 自动趋势主升观察池只说明曾经强势，不作为默认历史龙头来源。历史 9 个完成交易日用 `get_market_daily_quotes`，目标日只对历史龙头批量取 `get_realtime_quotes`：实时价临时代替今日收盘价，累计成交额从新浪“元”换算为 Tushare 日线“千元”后合成今日临时 bar，保持原 MA4 与成交额 MA5/MA10 检测器量纲。MA4 重新拐头向上 = 今日 MA4 > 昨日 MA4，且昨日 MA4 < 前日 MA4 < 前两日 MA4；截至快照累计成交额同时突破两条均额线；快照时涨停的股票剔除。
- **时效与失败语义**：实时行情日期必须等于上海当日，最多陈旧 10 分钟、最多超前 2 分钟；全批失败重试 1 次，缺票再按缺失代码补取 1 次。全部不可判为 `source_failed`；部分股票缺失/陈旧为 `partial` 并保留 `source_errors`，不得写成完整空池。尾盘结果是 `[判断·实时快照]`，尚未收盘确认。
- **输出**：按快照累计成交额降序渲染尾盘只读观察清单，表格展示历史龙头依据与首次出现日期；Markdown/JSON 报告落 `data/reports/ma-breakout/YYYY-MM-DD.{md,json}`；不出价位、不做买卖建议、不写交易计划层/关注池。
- **运行语义**：无状态、不落库；裸 `daily` 落盘、打印并推钉钉；`--no-push` 落盘并打印但不推送；`--dry-run` 仅打印、不落盘不推送；`--json` 输出结构化结果且不落盘不推送。目标日期不是上海当日、当前不在 14:45～15:00、或当日不是交易日时，均跳过且不落盘不推送；不再回退到上一完成交易日，也不再运行晚间确认版。
- **依赖 env**：`TUSHARE_TOKEN` + 钉钉 `DINGTALK_WEBHOOK_TOKEN/SECRET`。

## 每日最票候选确认稿（daily-leaders）

2026-11-16 每日最票确认稿默认精简：每票保留板块、属性、简短要点、风险和证据缺口；备选仅列名称和板块，完整证据留在同日 JSON。CLI 展示、Markdown 归档与既有推送一致，选股与人工确认逻辑不变。见 `docs/daily-leaders-compact.md`。

工作日 21:00 自动跑（launchd `com.alyx.tradesystem.daily-leaders`，使用届时可用资料），生成复盘第 5 步「龙头 / 最票」候选确认稿并推送钉钉 Markdown，也可手动：

```bash
python3 main.py daily-leaders propose --push
python3 main.py daily-leaders propose --date 2026-07-03 --no-llm --max-candidates 15
python3 main.py daily-leaders show --date 2026-07-03
python3 main.py daily-leaders confirm --date 2026-07-03 --input-by codex
```

- **口径**：汇总当日复盘预填候选、当日行情强度、资金流、老师观点与认知证据；历史最票仅作身份与曾入选对照，不独立产生候选，不继承历史属性或排序加分；“是否曾入选”按股票身份匹配，与当前行业归类解耦，合法代码优先；无代码旧记录仅按历史与当日行情/预填均无冲突的名称回退。资金流旧简称经历史补码后须重新刷新当日行情，按当日名称和申万二级展示。旧票须重新命中当日复盘预填、涨幅强度或资金流领涨，并通过现有成交额门。先过滤成交额低于 20 亿或缺少可验证成交额的个股；个股优先按当前申万二级成分映射归板块（历史回放需注意这是扫描时当前快照），概念/资金流原板块只保留为 `source_sector` 辅助证据，未命中申万二级时统一标为「未分类」，不得把概念伪装成行业。股票身份按合法代码优先、规范名称兜底，重复名称 token 会折叠，代码/名称歧义时 fail-closed 不猜。最票属性固定为「趋势中军 / 连板核心 / 前排活跃 / 弹性前排」，`10cm / 20cm / 30cm` 作为独立板型事实；同一板块同一属性只留综合排序最好的 1 只，同一股票全局只出现一次。
- **收敛与降级**：LLM 仅复核确定性预收敛后的最多 30 只候选；只有完整覆盖全部池内候选、没有池外股票且字段通过严格校验时才算复核成功，部分覆盖、池外 key、非法角色/排名或不安全文本均整体降级。程序最终硬约束不超过 15 只。`--max-candidates` 默认 15，只接受 `1..15` 的更小上限；LLM timeout / 非法输出 / `--no-llm` 时仍按同一板块属性规则确定性兜底，不得退回 30 条原始候选。确定性兜底「趋势中军」仅指同板块候选的成交额容量领先，未验证趋势形态，报告须明确说明；新稿以 `candidate_policy.history_context_only=true` 标记，旧稿不冒充新口径。全部标注事实/判断边界，不出价位、不给买卖建议。
- **备选隔离（2026-10-13）**：LLM 判为「备选」的条目仅存入 `backup_candidates` 观察区，不授予最票属性、不占可确认名额，也不因名单不足而用容量兜底重新入选；「剔除」不进入确认名单。显式备选/剔除状态优先于旧 `leader_role`/`attribute_type`，不因缺失或失败的 LLM 状态而失效；新稿标记 `candidate_policy.backups_observation_only=true`，分别统计备选与剔除数。旧稿展示隔离降级项并提示重新生成，`confirm` 在事务前拒绝含降级状态的主名单及空主名单；观察区不随「全部录入」写入。未带降级状态的正常模型失败/`--no-llm` 兜底口径不变。
- **确认写入护栏**：`confirm` 复用提案层的 Unicode 空白压缩板块键，并在开启事务前重新校验最多 15 只、股票规范身份全局唯一、同板块同属性唯一；旧确认稿若不满足新约束会显式拒绝，不做静默裁剪。展示内股票代码支持有/无空白及 `.SH/.SZ/.BJ` 后缀；六位代码后的非法后缀、展示代码与显式 `stock_code` 冲突均 fail-closed。合法 `stock_code` 以裸 6 位代码写入第 5 步并由 `leader_tracking` 优先作为身份；仅旧 payload 缺失代码时回退展示名称。同股、同规范板块属性的旧名称型 tracking 行仅在全库及同批名称代码映射唯一时于同一事务内迁移或与既有代码行合并，避免历史误归与分叉。
- **确认流**：v1 是钉钉 Markdown 草稿 + Codex/CLI 确认；用户确认后再执行 `confirm` 写入复盘第 5 步并同步 `leader_tracking`。钉钉按钮 callback / 直接写回属于 v2，不要当成已实现能力。
- **调度**：`daily-leaders propose --push` 是 per-task launchd，工作日 21:00，使用届时可用资料生成精简确认稿；不进 `main.py schedule`/APScheduler。

## 研报速读（research-digest）

每天 22:00 由 Codex 自动化「每日慧博研报速读（Computer Use）」触发一次；自动化先通过 Computer Use 读取慧博终端当前 `HotReport` URL，再按预筛候选在慧博终端下载 PDF 到本地目录，最后显式传给 JS workflow 读取这些本地 PDF。workflow 仍会先按 **A 股交易日** 或 **A 股交易日前一天** 判断是否继续执行；其它日期只记录 skip，也可手动：

```bash
make research-digest-dry       # = python3 main.py research-digest daily --dry-run（仅打印,不调 Antigravity/不落盘/不推送）
make research-digest           # = python3 main.py research-digest daily（采集+渲染+落盘+钉钉）

# 指定 A股交易日 / 关美股叙事（直接调底层）
python3 main.py research-digest daily --date 2026-05-29 --dry-run
python3 main.py research-digest daily --no-llm

# 慧博深读增强（默认 desktop_terminal，可显式关闭）
python3 main.py research-digest daily --huibo-mode desktop_terminal --huibo-window-days 5 --huibo-reader-cap 20 --huibo-reader-concurrency 4 --huibo-recommend-cap 2
python3 main.py research-digest daily --huibo-mode off --dry-run
python3 main.py research-digest daily --huibo-cleanup-only --dry-run

# 研报覆盖·申万一级行业趋势（机构定价视角：覆盖热度流向哪些板块；只读渲染，复盘「2.板块」可引用）
python3 main.py research-digest trend                    # 近5有效日 vs 前5有效日 占比Δpp + 每行业 streak_up 连续上行有效日数
python3 main.py research-digest trend --backfill 30      # 先回补最近30个交易日缺失日（逐日 cninfo，失败跳过）
python3 main.py research-digest trend --recent-n 10 --top 15 --json

# 慧博深读生产 workflow（Codex 自动化使用：Computer Use 先取得当前 HotReport URL，并在慧博终端下载候选 PDF）
HUIBO_HOT_REPORT_URL='<Computer Use 取得的当前 URL>' HUIBO_REPORT_PDF_DIR='/Users/alyx/tradeSystem/data/reports/huibo/downloaded/2026-06-06' HUIBO_REFRESH_URL_FROM_APP=0 HUIBO_ALLOW_DIRECT_PDF_DOWNLOAD=0 node scripts/workflows/research-digest-workflow.mjs daily --date 2026-06-06 --reader-cap 20 --reader-concurrency 20 --reader-max-attempts 2 --preflight --publish --include-base-digest
node scripts/workflows/research-digest-workflow.mjs daily --date 2026-06-06 --retry-failed --reader-max-attempts 4
node scripts/workflows/research-digest-workflow.mjs daily --date 2026-06-06 --llm-input-dir /private/tmp/huibo-llm-input --resume
```

- **A股段** ← 巨潮 cninfo `get_research_report_list`（provider registry，主源 akshare `stock_rank_forecast_cninfo`）：取评级 + **评级变化 / 前次评级 / 目标价区间**；按机构聚合去重，`_cn_score` 排序——**鞠磊框架（teacher_notes#91）「首次覆盖」权重最高**（首次覆盖 +3.0 > 调高/上调 +1.5 > 调低 -1.0），signal 标签含 `首次覆盖 / 评级上调 / 多家覆盖`。
- **美股段** ← yfinance `get_us_rating_changes`（registry，新增 capability）：**只取方向变动** `init/up/down/reinit`（剔除 maintain/reiterate），按精选股票池（`RESEARCH_DIGEST_US_TICKERS` 或内置龙头池）逐 ticker 拉 `upgrades_downgrades`，美东窗口过滤（默认近 5 日）。源时效稀疏，**窗口内无变动 → 显式标注「无符合条件」，不冒充**（429/全失败也降级成空段，日志可区分、MD 暂不区分，留 v2）。
- **慧博深读增强** ← 默认 `--huibo-mode desktop_terminal`，通过 Codex 自动化的 Computer Use 前置步骤读取慧博终端当前 `HotReport` URL；URL 源只用于调用页面背后的 `/redian/HotReport/GetList` 拿候选列表，HTML 表格解析只做回退。PDF 必须来自**慧博终端实际下载/导出的本地文件**：候选 `PDF路径`、payload `pdfs/report_pdfs`，或 `HUIBO_REPORT_PDF_DIR` 指向的终端下载归档目录；生产约定目录为 `data/reports/huibo/downloaded/YYYY-MM-DD/`，该目录只放本轮经终端 UI 下载、标题校验与 sha256 去重后的候选 PDF，便于后续跨日去重和整合处理；生产自动化会逐篇打开候选并确认当前预览标题与 `candidate.title` 一致后再下载，下载前后用本地文件快照/sha256 去重，重复下载同一篇只记 `duplicate_current_report`、不计入下一候选；下载后复制为 `{report_id}.pdf`（`report_id` 优先使用慧博稳定字段 `DId/DocName`，不受 `abc/def/keyy/xyz` token 变化影响），并可额外保留安全化标题文件名兜底。运行 JS workflow 时建议使用绝对 `HUIBO_REPORT_PDF_DIR`；workflow 内也会把该目录按仓库根转成绝对路径再传给 helper，避免 helper 在 `scripts/` cwd 下误读。正式生产保持 `HUIBO_ALLOW_DIRECT_PDF_DOWNLOAD=0`；只有排障 404/token 时才临时显式设置为 `1`。如果无法通过 Computer Use 读到当前 URL 或下载 PDF，自动化必须失败并说明原因，不使用旧 `HUIBO_HOT_REPORT_URL`、不发布空慧博深读。可选 `HUIBO_REPORT_TEXT_DIR` 补充本地预览文本；后续如有官方 API 切 `--huibo-mode official_api` + `HUIBO_API_BASE_URL`/`HUIBO_API_TOKEN`，不改后续 reader/aggregator/ranker。预筛保留深度/专题/首次覆盖/行业策略/产业链/系列/跟踪，降权周报/日报/早报/晨会/点评/简评；首次覆盖/首次评级、`重点关注/重点跟踪/重点推荐/核心推荐/首推/建议关注` 等提示词加权；同主题限流防单一热点占满候选池。Antigravity 分工固定为**每篇一个 `report_reader`**，reader 优先通过 Antigravity CLI `@PDF路径` 读取 raw PDF，reader 默认并发数 `--huibo-reader-concurrency 4`（`HUIBO_READER_CONCURRENCY` 可覆盖；需要一篇 PDF 一个 Antigravity 同时读时可设为 reader cap），`report_text` 只是首页/核心观点/目录预筛摘录和兜底；没有 raw PDF 的候选只记录缺失状态，不派 reader、不进入最终推荐；用户已授权本项目把慧博 raw PDF 交给外部 Antigravity 阅读，默认启用，需关闭时设置 `HUIBO_ALLOW_EXTERNAL_PDF_LLM=0`；再由独立 `industry_aggregator` / `trend_aggregator` / `ranker` 在所有 reader JSON 收齐后执行，只读 reader JSON 和历史 summary JSON，聚合 agent 不接收原文/PDF。
- **慧博 JS workflow** ← `scripts/workflows/research-digest-workflow.mjs` 是慧博深读生产执行入口，调度由 Codex 自动化负责，JS 负责编排和可观测性，Python helper 复用既有采集/预筛/本地 PDF 归档/聚合/渲染/发布能力。阶段固定为 `collect → prescreen → download → read → finalize → cleanup`，带 `--preflight` 或 `HUIBO_ANTIGRAVITY_PREFLIGHT=1` 时在采集前追加 Antigravity 健康探针，带 `--publish` 时追加 `publish`；run 目录默认 `data/runs/research-digest/YYYY-MM-DD/`，包含 `state.json`、`events.jsonl`、`candidates.json`、`prescreened.json`、`downloaded.json`、`reader/*.json`、`summary.json`、`report.md`、`run_report.md`，发布后还有 `published.json`。每次启动都会生成 `invocation_id` 写入 `state.json.currentInvocation` 与当次 `events.jsonl`，便于 resume/retry 分组；`workflow_summary` 会汇总 `llm_status`、reader 成功/失败/跳过数、`ranker_status` 与基础段合并状态，`run_report.md` 额外列阶段耗时和每篇报告状态。`--resume` 会跳过已完成阶段和已完成 reader JSON；正式 Codex 自动化不带 `--resume`，避免沿用旧 run 状态；`--retry-failed` 只重跑失败 reader，并刷新 finalize/publish。reader 并发由 `--reader-concurrency` 控制，可设为 reader cap 以实现一篇 PDF 一个 Antigravity 同时读。正式 raw PDF 仍归档/去重在 `--raw-dir`（默认 `data/reports/huibo/raw`），read 阶段会把单篇 PDF 复制到 LLM 临时输入目录后再传 `@PDF`；`HUIBO_LLM_INPUT_DIR` / `--llm-input-dir` 表示临时输入 base 目录，workflow 实际使用其中的 `YYYY-MM-DD/` 子目录并写入 marker，cleanup 只删除带 marker 的本次子目录。`state.json` 同时记录 `pdfPath` 与 `llmPdfPath`，resume 时如临时副本缺失会从 raw 重新复制。reader 失败会在同一次 read 阶段自动重试，`--reader-max-attempts` 默认 2（累计尝试次数，`HUIBO_READER_MAX_ATTEMPTS` 可覆盖）；如果失败项已经达到上限，后续继续重试需显式提高上限，如 `--retry-failed --reader-max-attempts 4`。Antigravity 的 `quota_exhausted` / `auth_required` / `startup_failed` 会标记为全局不可用并停止后续 LLM 调用，未启动 reader 记为 `skipped_llm_unavailable`，finalize/publish 仍产出报告且在 `summary.json.meta`、`published.json` 与正文标明 Antigravity 不可用和 ranker fallback；`timeout` / `parse_failed` 仅按单篇失败处理。finalize 会对 reader JSON 做质量审计，命中目标价/买入卖出/仓位等红线的报告标 `quality_failed` 并退出推荐池；本地 fallback 推荐会在 `ranking_explanation` 写明 read_score、prescreen_score、质量扣分和命中原因。JS workflow 默认直接 `spawn` Antigravity CLI；`--publish` 会把 `report.md` 同步到 `data/reports/research-digest/YYYY-MM-DD.md` 并推钉钉；发布时按最近交易日重新采集 A股/美股基础段并合并慧博深读段，若基础段渲染失败则只发布慧博正文并在 `published.json` 写 `base_digest_error` / `base_digest_duration_ms`。
- **Top3** ← `ranker.pick_top3`：A股 / 美股各软保证 ≥1，某侧空则全给另一侧（不编造）；美股侧 `init`（首次覆盖）优先。
- **LLM 叙事（受控）**：仅对**已拉到的真实条目**补 `theme/one_liner` 两软字段（Antigravity，独立 `build_antigravity_runner`，超时/缺失/解析失败自动降级纯结构化）。**A股默认不叙事**（`cn_narrate=False`），美股默认叙事；事实为主键，LLM 不得新增/改 ticker/code/firm（三级 fallback 防幻觉）。
- **守红线**：红线只扫 LLM 生成的 `theme/one_liner`（含中英目标价/买入等关键词 + `neutralize_rating` 把"买入/Buy"中性化为"偏多档"）；**用户/源侧事实层（评级原文、目标价区间）不扫**——红线约束 AI 生成、不约束取数。
- **行业覆盖趋势（trend）** ← 数据底座 = `raw_interface_payloads.research_report_list`（随 `cmd_post` post_extended 每日落库，`enabled_by_default=True` + `preserve_nonempty_on_empty=True`[非空 payload 不被瞬时空窗抹掉；真空日首写 `empty` 与迟到回填 `empty`→非空 均不受影响]；历史缺口 `--backfill N` 手动回补：幂等完成态=**非空 success**（`empty` 日每轮重采——cninfo 迟到回填是常态，empty 不是最终态，重采安全性由 preserve 守卫保证）、按返回 `status` 计数[provider 失败不抛异常]、日历缺口显式告警）。口径：**占比（share of voice）而非绝对篇数**（cninfo 月末批量脉冲免疫）+ **有效日窗口**（cninfo 存在合法真空日，`status='empty'` 不进分母；空日判定读 `raw_interface_payloads.status/row_count`，有效日不足 2×recent-n 自动扩容重读一次并告警）。输出全 [事实] 计数，趋势解读由消费方标 [判断]，不构成买卖建议。**定位边界（2026-07-06 严格时序实测，单期样本）**：覆盖 Δpp 与后 1~2 日板块涨跌 Spearman≈0（+0.09/−0.10）、与同窗口行情也≈0（+0.01）——本指标是**卖方研究议程日历**（如中报季食品饮料覆盖脉冲），与短期板块轮动正交，**不得当短线方向先验**；「覆盖上行×行情未动=关注积累 / 覆盖上行×行情大涨=拥挤确认」属周~月尺度假设，待数据积累一个月后按 10/20 日 horizon 重测。
- **慧博本地存储清理**：raw 目录默认 `data/reports/huibo/raw`（`HUIBO_RAW_DIR` 可覆盖，保存/复制原始 PDF）保留 30 天，summary 目录默认 `data/reports/huibo/summaries`（`HUIBO_SUMMARY_DIR` 可覆盖）保留 180 天；正式任务结束后自动清理，`--huibo-cleanup-only` 只清理，配合 `--dry-run` 只展示将清理对象、不删除。
- 依赖 env：`DINGTALK_WEBHOOK_TOKEN/SECRET`（`~/.config/tradeSystem.env`，推送）、可选 `ANTIGRAVITY_BIN`/`LLM_MODEL`/`LLM_TIMEOUT_SECONDS`（默认 180，launchd 下 LLM 启动慢；`LLM_MODEL` 不设时由 Antigravity CLI 使用默认/自动模型）、`RESEARCH_DIGEST_US_TICKERS`（美股池，不设走内置）、慧博可选 `HUIBO_MODE`/`HUIBO_HOT_REPORT_JSON`/`HUIBO_HOT_REPORT_URL`/`HUIBO_REPORT_TEXT_DIR`/`HUIBO_REPORT_PDF_DIR`（慧博终端下载目录）/`HUIBO_READER_CONCURRENCY`/`HUIBO_ALLOW_EXTERNAL_PDF_LLM`/`HUIBO_ALLOW_DIRECT_PDF_DOWNLOAD`（默认关闭，仅兼容旧 URL 下载）/`HUIBO_API_BASE_URL`/`HUIBO_API_TOKEN`。A股 cninfo 免 key、yfinance 免 key；`--dry-run` 对齐现有语义，不调 Antigravity。

## 业绩预告/快报速报（earnings-digest）

全市场业绩预告（`forecast_vip`）+ 业绩快报（`express_vip`）每日采集存档 + 推送，**工作日 + 周日 22:00** 自动跑（launchd `com.alyx.tradesystem.earnings-digest`，周日档供周日复盘；周六不跑——周六公告由周日 3 日回看窗口覆盖；**不进 `main.py schedule` APScheduler**），也可手动：

```bash
make earnings-digest-dry       # = python3 main.py earnings-digest daily --dry-run（仅打印；采集落库照常，不落盘 MD/不推送）
make earnings-digest           # = python3 main.py earnings-digest daily（采集存档+缺口验证+落盘+钉钉）

# 指定日期 / 手动补采（直接调底层）
python3 main.py earnings-digest daily --date 2026-06-12 --dry-run
python3 main.py earnings-digest daily --lookback-days 7    # 连续漏跑后扩窗补采
```

要点：

- **采集层零筛选**：8 类预告 type + 修正公告 + 快报全量整行落 `raw_interface_payloads`（接口 `earnings_forecast` / `earnings_express`），筛选只发生在渲染层 Top 榜。
- **水位线增量**：只推 `ann_date` 晚于上次 success 采集日的新公告（周日推过的周末公告周一不重复；empty/failed 不推进水位线防镜像迟到公告丢失）。
- **次日缺口验证（着重段）**：「次日」=预告后的下一交易日；**开盘跳空 ≥2% 触发**（env `EARNINGS_DIGEST_GAP_THRESHOLD_PCT` 可调，保留「缺口」身份）；**市场投票方向取「次日收盘涨跌」符号**（收盘价才是市场对预告投出的真实一票，开盘脉冲常盘中回补/反转——高开低走的票按开盘会被误标超预期确认，按收盘正确翻为⚠️利好不及预期）输出 2×2 标签（✅超预期确认 / ⚠️利好不及预期 / 💡利空出尽 / ❌暴雷确认；收盘恰平昨收＝缺口完全回补→➖中性标签保留可见）；行渲染并列「跳空X% → 收盘Y%」；严格缺口 / 一字板按**开盘**口径标注；缺口段按 |收盘涨跌| 降序截断；交易日行情故障会渲染可见警示，不静默装空日。
- **五段渲染**：① 持仓/关注命中（不筛）② 缺口验证（截 30 条+尾注）③ 申万行业 Top5 ④ 分类计数 ⑤ 净利中值 ≥5000 万 Top 榜（env `EARNINGS_DIGEST_MIN_PROFIT_WAN` 可调；forecast/express 分开排名）。快报附「vs 此前预告区间」位置标签（90 天历史存档回看）。①⑤ 命中/Top 候选票附「vs 一致预期」列（口径三：券商全年预测中值×历史 H1 占比折算隐含中报预期，±10% 判超/符/低，标 `[判断·H1占比折算]`；亏损/无覆盖显示暂无；`--no-consensus` 关闭，每股 2 次外网调用）。
- **空窗口日不推送**（淡季静音）；MD 落 `data/reports/earnings-digest/YYYY-MM-DD.md`。
- 依赖 env：`TUSHARE_TOKEN` + 钉钉两变量；红线口径：预告数字属事实层取数（非 AI 生成），不做关键词过滤。

## 交易认知沉淀定时推送（cognition-digest）

按窗口对 `cognition-evolution` 沉淀下来的交易认知做**只读**汇总推送钉钉，三个独立周期各挂自己的 per-task launchd（**不进 `main.py schedule` APScheduler**）：

- **recent3d**（`com.alyx.tradesystem.cognition-digest-recent3d`）：每天 18:30，近 3 日窗口。
- **weekly**（`com.alyx.tradesystem.cognition-digest-weekly`）：每周日 20:00，近 7 日窗口。
- **monthly**（`com.alyx.tradesystem.cognition-digest-monthly`）：每月 1 号 09:00，近 30 日窗口。

手动入口（在 `scripts/` 目录运行）：

```bash
# 仅打印不推送（预览）
python3 main.py cognition-digest recent3d --dry-run
python3 main.py cognition-digest weekly --dry-run
python3 main.py cognition-digest monthly --dry-run

# 真推送（需先 export DINGTALK_WEBHOOK_TOKEN / DINGTALK_WEBHOOK_SECRET）
python3 main.py cognition-digest recent3d

# 指定锚点日期 / 关 LLM 叙事走模板兜底
python3 main.py cognition-digest weekly --date 2026-05-29 --dry-run
python3 main.py cognition-digest monthly --no-llm
```

- **取数**：只读认知三表（`trading_cognitions` / `cognition_instances`），按日历日窗口（非交易日）算**热度**（窗口内实例数）+ **共识**（不同老师数，按 name 归并防重复计数）+ **新增**（`created_at` 落窗口），排序后取各窗口 Top-N。`total_instances` / `teacher_names` 只数非弃用认知的窗口实例。
- **Antigravity 建议（受控）**：对汇总结果补「体系 / 方向」两类建议，复用 `build_antigravity_runner` + `REDLINE_KEYWORDS` 红线护栏（structural L1 校验 + 非字符串 bullet 丢弃 + 关键词中性化）；`--no-llm` 或 Antigravity 不可用 / 命中红线 → 整段模板兜底。
- **只读边界**：用 SQLite `mode=ro` URI 连接，**不 migrate / 不 commit / 不改 schema / 不写 user_version**；与 `cognition-evolution` skill 的**手动写入闭环**严格区分（本命令永不写库）。
- **空窗口**：窗口内无活跃认知 → 跳过推送（对齐钉钉减负），`--dry-run` 仍打印。
- 依赖 env：`DINGTALK_WEBHOOK_TOKEN/SECRET`（推送）、可选 `ANTIGRAVITY_BIN`/`LLM_MODEL`/`LLM_TIMEOUT_SECONDS`（默认 180）。

## 核心流程

1. 先确认任务类型、日期和是否属于历史补跑。
2. 手动补跑前先提醒覆盖影响，确认后再执行。
3. 运行后提取关键信息：
   - 文件输出
   - 推送状态
   - 关键市场摘要
4. 若失败属于 ingest 层问题，再切到 ingest 诊断。

## 禁止事项

- 不要在未提醒风险的情况下直接补跑历史日期。
- 不要直接手改 `daily/` 或 DB 伪造结果。
- 不要把 provider 降级误报为任务失败。
- 不要把复盘、计划问题混入采集执行本身。

## 最小验证

- `make market-json DATE=YYYY-MM-DD` 或 `make market-envelope DATE=YYYY-MM-DD` 能读取产物。
- 若执行了 `pre` / `post`，确认 `daily/YYYY-MM-DD/` 下对应文件存在。
- 若任务失败，明确记录失败点并建议切换 [`ingest-inspector/SKILL.md`](../ingest-inspector/SKILL.md)。

## 切换条件

- 若用户要继续做复盘，切到 [`daily-review/SKILL.md`](../daily-review/SKILL.md)。
- 若问题落在单接口、重试或健康检查，切到 [`ingest-inspector/SKILL.md`](../ingest-inspector/SKILL.md)。
- 若任务本身命令 / 文档 / 调度逻辑漂移，切到 [`repo-maintenance-workflows/SKILL.md`](../repo-maintenance-workflows/SKILL.md)。

## 结果汇报格式

1. 已执行的任务、日期与模式
2. 关键市场摘要与产物路径
3. 验证结果
4. 剩余风险或后续建议

### 大盘择时微盘股来源（2026-09-13）

`market-timing daily` 默认六指数中的微盘股改用通达信 `880823.TDX`，`avg_price` 仍为通达信880003。取数、历史身份与失败边界见 [market-observability.md](references/market-observability.md)；最近800根日线按调用方请求窗口截取，历史中证2000不重新命名。


## 历史天量双口径采集与钉钉报告

- 默认随既有交易日20:00 `main.py post` 同批运行，失败隔离，无新增调度。`volume-record daily --date YYYY-MM-DD --input-by USER [--metric both|volume|amount] [--no-push] [--dry-run] [--json]` 默认双口径采集、先归档再推钉钉；`--no-push`只落本地，`--dry-run`不落盘不推送，`--codes`抽样仅dry-run。用户明确启用的是本报告，不改变其它报告的推送偏好。
- 沪深北A股剔ST/退市/B股与上市首日；成交量（手）、成交额（千元，直接取amount）分别严格超过上市以来此前最高值，持平不计；原始量额不复权，分别输出名单/原纪录日期和值/倍数/缺口，另列已核验双创交集。历史目标以当日身份为准，不以未来退市简称回删；行业/名称为采集时快照。
- 只读完整SSE当月日历，开放日且上海16:00后取数；行情身份唯一/日期一致，数量≥4000、覆盖≥98%。两口径独立校验，缺数不相互污染。近期最多60开放日的同口径较高或持平事实仅能排除，剩余仍需上市以来全历史认证；反例逐票归档，缺源回原认证路径。
- 历史日线按5000自然日分段，首日覆盖上市；完全相同重复行折叠并审计，冲突失败。完成月按日/月总量对账：固定Tushare镜像monthly为股/元，daily为手/千元，分别除100/1000，容忍最多1手/1千元舍入差；单位不符失败。整月缺口不能凭空证明停牌，当月缺日必须有全天停牌证明。
- 成交量保留`data/reports/volume-record/YYYY-MM-DD.json/.md`及baseline；成交额在`amount/`，默认总报告在`dual/`。基线目录/版本/最高值字段分离，SHA校验；认证前缀与补齐后缀共同证明完整历史，追溯修订需独立重建。partial/source_failed保留缺口，不补0；降级不抹旧命中、另存attempt；Markdown先写，JSON最后作为完成收据，归档失败不报完成。
- `volume-record push --date YYYY-MM-DD --input-by USER [--metric both|volume|amount] [--json]`只推已归档报告、不重采；核验日期/版本/SHA及complete或partial状态。自动推送核对本次采集SHA，归档失败/降级保护旧报告/skipped不发送旧结果。
- 钉钉仅列完整命中名单、当日量额（万手/亿元）、原纪录倍数和双创名单；部分完成仅一句提示，不逐股推缺口/程序错误/覆盖统计。完整原纪录日期、来源与诊断保留本地。超长消息分片不截断名单；成功回执在`dingtalk/`，相同内容去重、失败续推跳过成功片；初始化/发送必须确认成功，不输出凭据。
- `daily --json`分开输出`collection`与`delivery`；partial/source_failed或推送失败非零退出。不写业务SQLite、关注池、持仓、认知或计划层。
- 验证：`python3 -m pytest scripts/tests/test_volume_record.py scripts/tests/test_volume_record_notification.py scripts/tests/test_non_trading_day.py scripts/tests/test_cli_smoke.py -q`、`make check-scripts`、`make commands-check`。

## 七天横盘不创新低两两 PK（no-new-low）

2026-10-29 七天横盘不创新低故障修复：Tushare 镜像客户端固定向根地址按请求体接口名路由，兼容 SDK 1.4.25 追加接口路径的变化；HTTP/协议错误不得降成空表，初始化须返回有效目标日历。证券宇宙、日线和复权接口失败保留来源错误（隐藏上游账户链接），不再被 `rows:0` 覆盖；真实空结果仍接受原数量/覆盖硬门。手工补跑使用 `no-new-low daily --date YYYY-MM-DD --no-push --input-by USER`，定时入口请求者默认 `launchd`，报告记录 `input_by`。

- **名单展示（2026-09-10）**：全量合格名单在 Markdown / 可搜索 HTML 按板块展示（板块内代码顺序仅供查找），极窄横盘前 12 只及 PK 单列附表；钉钉明确标记摘要，名次不代表综合质量。 HTML 支持名称、代码、板块搜索；筛选门槛及 PK 选池算法不变。

来源为 `teacher_notes#548` 的“七天不创新低”底部反击观察。这里把“横住”固定为可审计硬门：每只股票取截至目标日最近 8 根有效 K 线，首根作基准，后续连续 7 根 K 线的前复权最低价均不得低于基准最低价；并且 8 根 K 线总振幅 `<=12%`、所有收盘相对锚点收盘的最大偏离 `<=8%`、期末净漂移 `<=±5%`。停牌日不占 K 线根数，相等不算创新低。仅满足低点不破、但已经台阶式上涨或大幅冲高回落的股票必须剔除。

```bash
python3 main.py no-new-low daily
python3 main.py no-new-low daily --date 2026-08-04 --dry-run --no-llm
python3 main.py no-new-low daily --no-push
```

- **事实源与硬门**：一次批量读取最近 20 个完成交易日的全市场日线与复权因子，逐日检查唯一代码、有效行数、行情/因子联结率和目标日宇宙覆盖；瞬时失败最多尝试 2 次。硬源失败落 `source_failed` 报告并推告警，非零退出，绝不把未完成采集写成候选 0。
- **候选边界**：证券身份按目标日 as-of 宇宙校验，剔除 ST、退市和沪深 B 股；全量候选写入 JSON，Markdown 展示事实排序前列。筛选与数值均为前复权 `[事实]`，不写数据库、持仓、关注池、认知或计划层。
- **板块展示**：每只候选列出申万二级行业，口径为扫描时的当前成分快照（并非目标日历史 as-of），仅用于 Markdown/钉钉表格和完整 JSON 展示，绝不参与机械筛选、强池预截断或 LLM PK 输入。映射缺失标“未分类”；来源可用但候选覆盖不全标 `partial`，来源失败标 `source_failed` 并显示错误，但不推翻已通过行情硬门的核心扫描结果。
- **两两 PK**：先按总振幅更窄、最大收盘偏离更小、期末净漂移更小、量能更平稳筛出最多 12 只，T 日成交额只作最后破平；使用 `itertools.combinations` 完成最多 66 场循环赛。模型只接收事实卡，不接收股票代码排序或先验分，且明确禁止把区间上涨、低点大幅抬高或“相对强度”当作优势；先按胜场，再按同胜场组直接交手胜场，最后按相同的横盘事实破平。事实完全相同则共享名次，股票代码只维持序列稳定，不制造业务排名。超时、无效输出或 runner 失败达到门槛时熔断，报告明确显示 PK 未形成有效排名；`--no-llm` 可只看机械筛选事实。
- **输出与调度**：正常运行先原子落 `data/reports/no-new-low/YYYY-MM-DD.md/.json/.html`，再推送钉钉；推送失败非零退出但保留本地报告。`--no-push` 只落盘，`--dry-run` 只打印。工作日 23:20 独立 launchd 调度，任务内交易日守卫 fail-closed，不进 `schedule`/APScheduler。
- **红线**：报告是盘后形态观察与相对事实比较，不给具体买卖建议、价格目标或胜率判断。

发布审查补充：日历窗口逐自然日核验完整性；行情与复权代码在数值过滤前独立查重；模型返回非法 winner 类型按无效对局处理，不得打断报告归档。

2026-11-02平均股价临近26元监控：`avg-price-near-26-20261102-27` 使用通达信独立身份 `880003.TDX`，固定26元±1%（25.74～26.26元，含边界），不是均线或同花顺全A；有效期2026-11-02～11-27首尾包含，共20个开放日，11月28日起停用。沿用盘中每3分钟、首次已在区间内提醒、持续在区间内去重、离开后再进入可重推及钉钉。`TdxProvider.get_realtime_quotes` 仅接受该身份，显式请求 `get_index_bars(8,1,'880003',0,2)`，验证两根升序唯一、交易时段原始日期时间及有限正数OHLC；采用最新1分钟K线close而非逐笔价，pytdx已还原价格、不再缩放，不将分钟量额冒充当日累计量额，不伪造昨收或以抓取时间代替行情时间。保留原日/周线能力与有限节点fallback；服务仍严格执行当日/10分钟新鲜度与未来时间守卫，缺源为source_failed（其他来源正常时partial）、不产生该规则基线或告警，不把失败解释为未临近。不改现有其他规则与两份状态账本，不写业务库、持仓、关注池或计划，不发送真实测试消息；模拟测试不代表真实源或钉钉送达已验证。

平均股价发布审查补充：分钟节点验收与监控服务共享 `utils.realtime_quote` 的同一当日/10分钟/未来2分钟策略；陈旧或超前首节点必须关闭并继续尝试后续节点，全部失败不出快照。盘中单socket操作超时不超过1秒、节点尝试软预算5秒（已在途握手可能略跨预算，不是强制杀进程硬期限），日/周线原策略不变；统一入口先跑10:00即关闭的横截面扫描，避免新增慢源吞掉09:59补扫。原`guards`导出保持兼容；未取得真实分钟回包前，不猜测09:30/09:31或午休开盘标签并增加相邻分钟硬门，该契约风险与真实源/推送验收仍须如实说明。

2026-11-02收盘后新增安图生物（603658.SH）临近五周均线监控：`antu-bio-near-weekly-ma5-20261103-30`，有效期2026-11-03～11-30首尾包含，下一开放日起计满20个交易日，12月1日起停用。`threshold_mode=intraday_ma`扩展`threshold_period=week`（旧规则默认day不变）：动态五周均线=(前4个已完成交易周的前复权收盘价+本周最新价)/5，价格进入均线±1%（含边界）时推钉钉，盘中每3分钟，首次已在区间内提醒、持续在区间内去重、离开后再进入可重推。`weekly_history_dates`只读完整SSE日历按ISO周锁定周内最后开放日，节假日短周不写死周五、整周休市跳过、本周不冒充完成周；日线及因子从最早样本周起覆盖至严格上一开放日，100%日期对齐后统一前复权，并以实时昨收锚定当前价格坐标，不把周五价误当周中昨收。周末样本同周可缓存但跨日/跨周/昨收锚变化须重验，最新价每次刷新均线；日历/历史价/因子/实时行情缺失或陈旧均fail-closed，不用未复权或残缺样本硬算。仅新增该规则与通用周取样能力，保留其他规则、日均线语义和两份历史账本，不写业务库、持仓、关注池或计划，不发送真实测试消息。

2026-11-02收盘后新增通达信研究行业银行（881385.TDX）跌破五周均线监控：`bank-below-weekly-ma5-20261103-16`，下一开放日2026-11-03至11-16首尾包含，共10个交易日，11月17日起停用。盘中每3分钟检查，最新1分钟K线close严格低于动态五周均线时推钉钉，等于不触发；首次新鲜行情已在线下提醒、当日持续在线下去重、恢复后再跌破可重推；下一交易日首次新鲜行情仍在线下可再次提醒。均线=(前4个已完成ISO交易周最后开放日的指数收盘点位+本周最新分钟价)/5，复用完整SSE日历及跨日/周刷新；`threshold_history_mode=index`只取同一指数日线，不调用股票复权因子、不按昨收重缩放、不替换为同花顺881155、通达信880471或申万801780。旧规则默认stock_qfq不变，告警注明指数原始点位。TdxProvider白名单新增881385.TDX分钟及日线，支持与880003.TDX同批请求、单指数失败隔离；分钟保留原始行情时间、同日/10分钟/未来2分钟守卫，800根日线深度与完整目标区间校验，银行日线采用与分钟相同的5秒节点软预算和单socket最多1秒超时（在途操作非硬期限）。缺源/缺周末样本/陈旧行情fail-closed，不报未跌破或成功，不写业务库/持仓/关注池/计划，保留两份正式状态账本。真实只读取数与计算核对不代表盘中钉钉端到端送达验证。

2026-11-03收盘后新增泛亚微透（688386.SH）临近46.56元监控：`fanya-micro-near-46-56-20261104-10`，从下一开放日2026-11-04至11-10首尾包含，共5个交易日，11月11日起停用。沿用固定价格附近口径46.56元±1%（46.0944～47.0256元，含边界），不是均线，也不要求只从上方接近。新浪实时取数，盘中每3分钟检查、触发推钉钉；每个交易日首次新鲜行情已在区间内提醒，当日持续在区间内去重，离开后再进入可重推。复用现有当日/10分钟/未来2分钟新鲜度与只读交易日历守卫，缺源/陈旧不建立该规则基线、不伪装为未临近；失败pending同交易日重试，到期不补发。仅追加规则、导出、默认注册、CLI说明及隔离测试，不改通用服务、其他规则或调度，不写SQLite/持仓/关注池/计划，部署保留两份状态账本；只读真实行情核对不等于盘中钉钉端到端验证，不发送真实测试消息。

2026-11-04开盘前新增汇顶科技（603160.SH）突破60.90元监控：`goodix-breakout-60-90-20261104-17`，2026-11-04至11-17首尾包含，共10个交易日，11月18日起停用。新浪实时价格严格高于60.90元才触发，等于不触发；沿用盘中每3分钟检查和钉钉，每个交易日首次新鲜行情已在线上提醒，当日持续在线上去重，回落至线下或相等后再次突破可重推。复用现有只读交易日历、当日/10分钟/未来2分钟新鲜度门，缺源或陈旧不建立该规则基线、不伪装为未突破；失败pending同交易日重试、到期不补发。仅追加规则、导出、默认注册、CLI说明及隔离测试，不改通用服务/行情源/其他规则/调度，不写SQLite、持仓、关注池或计划；部署保留两份正式状态账本。真实证券身份核对不等于盘中钉钉送达验证，不发送真实测试消息。

2026-11-04收盘后监控调整（优先于此前泛亚有效期说明）：泛亚微透688386.SH的`fanya-micro-near-46-56-20261104-10`已移出DEFAULT_RULES，生产不再取数或触发该规则；保留历史常量/导出/显式隔离回归及正式历史状态，不重写账本，下线前守卫须确认没有该规则待发送事件；既有服务在下次有效检查会将已停用规则pending标过期、不补发。新增钧达股份A股002865.SZ的`junda-breakout-42-15-20261105-18`：严格>42.15元，2026-11-05～11-18含首尾共10个交易日、11月19日起停用。新增安图生物603658.SH的`antu-bio-breakout-39-44-20261105-1202`：严格>39.44元，2026-11-05～12-02含首尾共20个交易日、12月3日起停用；不替换或延长原动态五周均线附近规则，两规则独立身份/状态，同股合批取价。两条新价格规则均新浪实时、盘中每3分钟检查及钉钉；等于不触发，每个交易日首次已在线上提醒、当日持续在线上去重、回落至线下或相等后再突破可重推。复用现有完整交易日历、当日/10分钟/未来2分钟新鲜度及失败重试/到期保护，不改服务/行情源/调度/其它规则定义，不写SQLite/持仓/关注池/计划；部署保留两份正式状态账本，不发送真实测试消息。

2026-11-04收盘后追加春立医疗A股（688236.SH）突破14.04元监控：`chunli-medical-breakout-14-04-20261105-18`，从下一开放日2026-11-05至11-18首尾包含，共10个交易日，11月19日起停用。新浪实时价格严格>14.04元，等于不触发；沿用盘中每3分钟检查及钉钉，每个交易日首次新鲜行情已在线上提醒、当日持续在线上去重、回落至相等或线下后再突破可重推。复用既有只读交易日历、新鲜度、失败重试及到期保护，不改服务/行情源/调度、不发送真实测试消息。泛亚下线、钧达及安图新价格规则和安图原五周均线规则保持；其它规则定义、正式两份账本、SQLite、持仓、关注池和计划不改。参数化测试同表追加春立，覆盖10开放日、严格边界、缺源/陈旧、去重/重入、失败重试和过期待发取消；不以模拟测试冒充实盘送达。

## 低位换手再突破观察（bottom-rebreak）

形态来源是用户提供的义翘神州课程片段，不属于 `teacher_notes#444` 的四条件 `pattern-scan`。原文强调严格时序：低位放量换手并脱离低点 → 缩量挖坑 → 原先空头发散的均线收敛 → 一阳穿多线 → 1～3 个交易日内收盘再次突破，MACD 同时在零轴上转强。

```bash
python3 main.py bottom-rebreak daily
python3 main.py bottom-rebreak daily --date 2026-08-04 --dry-run
python3 main.py bottom-rebreak daily --min-pct 2 --min-amount 1 --no-push
```

- **独立语义**：不要求成熟多头排列，也不因确认日达到涨停/双创 15%+ 而剔除；不得并入 `pattern-scan`。
- **粗筛与验证**：先按目标日期精确只读本地 40 个完成交易日的 `raw_interface_payloads.daily_basic + adj_factor`，核对 payload `row_count`；40 日逐日以目标日市场宇宙做覆盖基准，最近 4 日再与独立行情交叉验签，覆盖均须 ≥95%。整日事实缺口只在内存用日期锁定的全市场收盘/复权补齐，不回写数据库；逐票两个源同日缺失按停牌日跳过，单边缺失或样本不足则保守直送完整验证，不能静默漏票。默认只用最终规则必要条件的宽松上界“量比≥1、MA5/10/20/30离散≤5%、穿至少2线”降请求量；`--min-pct/--min-amount` 默认 0（关闭），显式调高属于性能截断，会降低召回。短名单以两个 worker 逐票取 430 自然日 OHLCV 与复权因子，保持“行情成功后才取因子”，全 OHLC 前复权，因子缺失 fail-closed；从任务起点计算总预算 10 分钟，超时保留已完成部分并标 `partial`，收据必须把短名单数与“逐票处理已返回数（不含预算超时项）”分开，行情/复权不可判另列。2026-08-04 首版口径实跑曾从全市场 5529 只降为 126 只、耗时 2分44秒；这是单日校准事实，不代表泛化验证。
- **状态**：`ready`（一阳穿至少三线）、`waiting`、`touched`（只盘中越过）、`breakout_unconfirmed`（收盘突破，但量能或 MACD 未同步确认）、`confirmed`（1～3 日内收盘严格越过且 MACD 零轴上、量能确认）；第 4 日未确认标过期。板块当日上涨占比只作辅助事实，不改变技术阶段。
- **身份与辅助源**：证券基础宇宙/名称用于 ST 排除和覆盖分母，是硬事实源；申万板块只作辅助，失败时降级为“未分类”，不得阻断技术扫描。
- **瞬时失败**：最近 4 日全市场行情与证券基础宇宙两个全局硬源各最多尝试 2 次（即重试 1 次），收据记录行情逐日重试次数与证券宇宙重试次数；达到上限仍失败才 `source_failed`，不得绕过覆盖门。
- **只读边界**：只接受上海 15:30 安全线后的已收盘交易日；不写 SQLite、持仓/关注池或计划层；财务并非原文硬条件，缺失不得打掉技术候选。`source_failed` / `partial` 与正常空池严格分开。
- **三档运行**：裸 `daily` 原子落 `data/reports/bottom-rebreak/YYYY-MM-DD.md` 并推钉钉；`--no-push` 只落报告；`--dry-run` 仅打印。`partial` 与 `source_failed` 都使用告警语义并非零退出，partial 空结果不得写成“全市场无命中”。
- 仓库提供工作日 20:45 的独立 launchd 模板（安排在 20:00 post 之后、早于 21:00 volume-watch）。它不假定 post 必然已完成：依赖事实未就绪时必须 `source_failed`、非零退出并告警，不得伪装成空池；按失败报告人工重跑。首次安装/加载须经用户确认，不进 `schedule`/APScheduler。

## 严重异动后续反馈观察（shock-feedback）

2026-09-15 推送偏好：关闭「盘后数据报告」「涨停板次日溢价率回填」「严重异动反馈观察」「宏观快讯速读」四类钉钉自动推送，采集、计算与本地归档照常。`cmd_post` 主报告及 `cmd_evening` 溢价回填仅排除 dingtalk 渠道；`shock_feedback.run_for_post` 固定 `push=False`（含失败报告）；宏观快讯定时 runner 固定带 `--no-push`。其他报告、告警与其他渠道不变；手工 CLI 的显式推送能力保留，但 Agent 补跑上述报告须使用不推送模式，除非用户重新明确要求发送。此条优先于下文旧的自动推送说明。

回答「最近触发严重异常波动的票，后来走成什么样」。事件源是交易所严重异常波动公告，由 `cmd_post` 的 `post_extended` 每日落进 `raw_interface_payloads.stk_high_shock`——**本命令只读本地事实，不触发采集**。

```bash
python3 main.py shock-feedback daily
python3 main.py shock-feedback daily --date 2026-08-14 --dry-run
python3 main.py shock-feedback daily --lookback-days 90 --no-push
python3 main.py shock-feedback daily --reason "连续10个交易日内收盘价格跌幅偏离值累计达-50%"
```

- **事件口径**：去重键是 `(code, 触发日)` 而非 `code`——同股在窗口内二次触发是两个独立事件（如万邦医药 2026-07-13 与 2026-08-13），按 code 折叠会丢掉后一次反馈。默认 `--reason` 只取「连续10个交易日内收盘价格涨幅偏离值累计达100%」；同一接口下还有跌幅类（-50% / -70%）与「N 次同向异动」类，语义完全不同，混在一张表里会把涨出来的和跌出来的样本平均掉，需要时显式切换。
- **窗口**：按**触发日**回看 60 自然日（`--lookback-days`），≈40 个交易日，既覆盖「刚触发还没走完」的增量，也让最早那批走满 T+10 后仍在统计里。payload 的 `biz_date` 不作窗口过滤——同一事件会被后续多天回溯采集重复带回，按采集日裁窗口会漏事件。
- **反馈计算**：以触发日收盘为基准（**前复权**，`utils.qfq.apply_qfq`；因子对不齐标 `qfq_failed` 不可判，绝不退回未复权硬算）算 T+1/T+3/T+5/T+10 收盘收益。**T+N 按实际 bar 序列推进，停牌日不占位**：停牌 3 天后复牌那根是 T+1 而非 T+4（严重异动常伴随核查停牌，蓝盾光电 2026-07-24～08-07 停牌即此形态）。样本不足标 `—`，不用最后一根冒充。
- **两套极值口径不可混用**：逐票表的「至今最高 / 至今最低收盘」是触发日到最新交易日的**全区间**极值，观察窗越长越极端，**逐票之间不可横向比较**；跨样本统计一律用截断到 `T+1~T+10` 的 `window_*` 值，且只计入走满 T+10 的样本。2026-08-14 真跑实测：混用会把回撤中位从 -12% 拉到 -48%。
- **状态四态**：`ok` / `partial`（部分票不可判，**或**目标日事件源有缺口，缺口逐条列出且不计入统计）/ `empty`（窗口内确实无个股触发，采集健康，**不是失败**）/ `source_failed`（窗口内无任何采集记录，或有事件但全票取数失败 → 落失败报告 + 推告警 + 非零退出，报告显式声明「不代表窗口内无个股触发」且事件数渲染成「未知」而非 0）。
- **两道源门缺一不可**：`has_source` 判「窗口内采集跑过没有」，其 `status` **必须含 `'empty'`**——`ingest_service._store_payload` 写的是 `"success" if rows else "empty"`，「采集成功但当天无个股触发」落的正是 `empty`（真实库 125 行，而 `'partial'` 从未被写入），只认 `success` 会把一整段安静窗口误判成采集中断、每晚推假告警。`has_fresh_source` 判「目标日当天采集跑过没有」——窗口内留着前几天的 payload 时，即使目标日 `post` 整个失败，事件集仍能从历史 payload 拼出，报告会以 `ok` 呈现而当日新触发的票静默缺席，故目标日无采集证据一律降级 `partial` 并显式列缺口。
- **瞬时失败与「零行」分开**：行情与复权因子各重试 1 次，但**只重试调用失败，不重试「成功但零行」**——退市/长期停牌的票区间内本就没有 bar（标 `no_bars`），那是数据本身没有，不是数据源坏了；混为一谈会在窗口内恰好全是这类票时得出假的 `source_failed`。
- **推送预算**：钉钉正文按 `PUSH_BODY_MAX_BYTES = 18_000` 截断（与 `macro-flash` / `tail-scan` / `monthly-pattern` 同预算），本地报告始终全量。`--lookback-days 180` 或换成样本更多的 reason 时逐票表会撑破钉钉 20000 字节上限导致整条拒收。
- **红线**：逐票数值标 `[事实]`（前复权算术），汇总规律标 `[判断]`；不出价位、不给买卖建议、不预测方向、不写计划层、不入关注池。无池无状态，**不写业务表**（池/计划层/持仓/关注池）——非 dry-run 路径复用共享非交易日守卫，该守卫在本年日历未覆盖时会补写 `trade_calendar` 缓存（幂等，覆盖已齐即 no-op），与 `pattern-scan` / `bottom-rebreak` / `string-yang` / `trend-leader` 同一约定。
- **三档运行**：裸 `daily` 原子落 `data/reports/shock-feedback/YYYY-MM-DD.md` 并推钉钉；`--no-push` 只落报告；`--dry-run` 仅打印。非交易日守卫（`--dry-run` 豁免）。
- **调度：随 `main.py post` 盘后采集一并执行，不单独挂 launchd。** 折在 `cmd_post` 末尾（`margin-index-correlation` 之后），必须排在 `post_extended` 之后——事件源 `stk_high_shock` 就在那一步落库，同批运行天然满足 `has_fresh_source` 的目标日新鲜度要求，比靠独立定时点排在 post 之后的隐式约定可靠。复用 cmd_post 已初始化的 registry，但**本地非交易日守卫必须保留**：`cmd_post` 的守卫整段包在 `try/except Exception: pass` 里，且 `is_trade_day` 在 DB/provider 不能证明时会退化成 weekday 近似——库锁、日历 provider 失败或日历缺失时守卫被静默跳过。撤掉独立 launchd 后这是唯一生产调度路径，少这层兜底就会在法定假日落报告并推钉钉；代价只是一次 `trade_calendar_year_covered` 命中查询（覆盖已齐时 `ensure_trade_calendar` 是幂等 no-op），`margin-index-correlation` 同样保留这层冗余兜底。失败隔离：`run_for_post` **绝不抛 `SystemExit`**——它继承 `BaseException`，会绕过 `cmd_post` 的 `except Exception` 直接终止整个盘后流程，一个只读观察任务不该有能力打掉盘后采集。手工补跑或历史校准走 CLI `--date`。

## 公募新基金募集来源自动采集

使用 `python3 scripts/tools/fund_subscription.py collect --input-by codex_automation`，由当前 Codex 任务每日跟进执行；不挂入 post/schedule，不推钉钉。来源参数固定 isbuy=0；保存代码级列表，市场覆盖 partial，不合并未核实 A/C、不汇总募集金额。公告/月报先发现再通过 `archive-evidence --url ... --title ... --input-by codex_automation` 归档，下载成功不代表内容核实。失败退出 2，读取本次 latest_attempt 与旧 latest_success 时要区分日期。参见 [完整说明](../../../docs/fund-subscription-collection.md)。

### 大盘择时微盘股来源（2026-09-13）

`market-timing daily` 默认六指数中的微盘股改用通达信 `880823.TDX`，`avg_price` 仍为通达信880003。取数、历史身份与失败边界见 [market-observability.md](references/market-observability.md)；最近800根日线支持当前740自然日回看，历史中证2000不重新命名。

2026-09-13 调度合并：Top20 次日反馈已并入 `main.py post` 的20:00盘后同批流程，复用 registry、严格日历和收盘闸门，只采当日并重画20日趋势；失败隔离。独立20:40 Codex自动化停用；手工 `scripts/tools/top20_feedback.py` 仍可补历史。共用编排 `services/top20_feedback_report.py`。
