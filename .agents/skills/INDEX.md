
2026-12-12 [运行健康](../../docs/operations-health.md)由 `GET /api/ingest/operations`、采集工作台与 `scripts/tools/ops_health.py` 共用。调整补采条件须同步 ingest-inspector、AGENTS.md 和接口回归测试。

2026-12-12 盘后健康核验使用 `make ingest-health`，区分未执行、空回包、待披露与来源失败。复盘使用事实日回执。每日最票先按市场证据评选，老师观点单独对照。统一入口保留 `bottom-rebreak`、`shock-feedback`、`dram-price`，盘中监控保留规则管理与逐时段证据。东财数据源同时支持指数行情、指数分钟线和机构调研。

2026-12-12 [盘面跟踪](../../docs/market-followup.md)使用 `scripts/tools/market_followup.py` 与 `services/market_followup`，由独立 launchd 采集，正式复盘②只读重算三项摘录。历史模式回看截至事实日，持仓原始理由、交易归因和卖出后回看仅在独立私人页展示。

2026-12-12 三项只读分析工具接入：ETF 期权情绪（`SinaProvider.get_etf_option_chain` + `services/etf_option_sentiment.py` + `tools/etf_options.py snapshot|show`）、机构扎堆调研（`EastmoneyProvider.get_institution_surveys` + `services/institution_survey.py` + `tools/institution_survey.py scan|detail|show`）、本地筹码分布 CYQ（`utils/cyq.py` + `services/chip_distribution.py` + `tools/chip_distribution.py calc|show`），配套测试 `test_option_survey_cyq.py`。均支持 `--save --input-by` 原子归档与 SHA256 校验，不改 20:00 调度、不写业务库、不推送。

2026-12-12 课程第一期只读模型使用 `scripts/project-python scripts/tools/course_models.py`。用 `macd-cyq` 查涨停日，用 `macd-cyq-intraday` 查次日 09:35 或 14:00，另有 `amp-20cm`、`backtest` 和 `show`。仅显式 `--save --input-by USER` 写入本地报告。历史单日 MACD+CYQ 扫描遇到同日因子冲突时，仅在全窗相对倍数为 1、逐日价格和冲突日归档均核验通过后纳入事后评估。保留绝对因子冲突，不用于盘中父池或回测。

2026-12-12 腾讯 3 秒分笔成交：新增 `providers/tencent_provider.py`（`TencentProvider`，`get_stock_ticks` capability）、`services/stock_ticks.py` 与独立 CLI `scripts/tools/stock_ticks.py fetch|show`（`--save` 须显式 `--input-by`，原子落 `data/reports/stock-ticks/YYYY-MM-DD/<ts_code>.json/.md` 并校验 `ticks_sha256`）及专项测试 `test_tencent_ticks.py`。仅覆盖沪深个股与 ETF 最近交易日约 3 秒 Level-1 分笔，不改 20:00 盘后主任务、不写业务库、不推送。

2026-12-05 工作日 09:15、09:20、09:21、09:24 采竞价；常规盘中采样留存重点股封开板与题材扩散，20:00 按前夜点名名单回放分钟。见[技术课三项盘面采集](../../docs/course-market-collection.md)。

2026-11-08 推送偏好：关闭20:00盘后／晚间任务的「关注池日报」钉钉自动推送，`cmd_evening` 对该报告排除 `dingtalk`。关注池采集、到价提醒与其他渠道保持原行为；独立手工 `watchlist` 入口保留。Agent 不得借手工入口恢复发送，除非用户明确要求。

2026-09-15 推送偏好：关闭「盘后数据报告」「涨停板次日溢价率回填」「严重异动反馈观察」「宏观快讯速读」四类钉钉自动推送，采集、计算与本地归档照常。`cmd_post` 主报告及 `cmd_evening` 溢价回填仅排除 dingtalk 渠道；`shock_feedback.run_for_post` 固定 `push=False`（含失败报告）；宏观快讯定时 runner 固定带 `--no-push`。其他报告、告警与其他渠道不变；手工 CLI 的显式推送能力保留，但 Agent 补跑上述报告须使用不推送模式，除非用户重新明确要求发送。此条优先于下文旧的自动推送说明。

2026-12-06 周度综合复盘手动复盘回验：新增只读预聚合工具 `scripts/project-python scripts/tools/weekly_handwritten_audit.py --start-date YYYY-MM-DD --end-date YYYY-MM-DD [--format json|markdown] [--output PATH]`（服务 `scripts/services/weekly_handwritten_audit.py`），按完整 SSE 日历与 `load_entry_before(archive/P, D 09:30+08:00)` 核验周内事前手动复盘、关联 `trade.db` 复权日线/涨跌停/成交流水/老师观点，输出周复盘 HTML 所需事实包；不写库、不联网、不自动主观打分。规范见[周度综合复盘](daily-review/references/weekly-review.md)，专项 `test_weekly_handwritten_audit.py`。

2026-12-09 同花顺投资账本（TZZB）成交流水自动同步与每日交易复盘提醒：`services/broker_executions` 新增 `tzzb-json`（`tzzb-money-history-v1`）解析与规范化（统一取 `feeTotal` 禁叠 `transferFee+commission`、按 `(biz_date,stock_code,direction,shares,price)` 分配 `TZZB:<seq>` 防等量拆单丢失、支持单笔唯一成交 T+0→T+1 清算费用受控补写、双向跨源 1:1 匹配及跨批次 `broker_code='tzzb:<fund_key>'` 绑定）；新增 `scripts/automations/tzzb_executions_sync.py` 及 `deploy/launchd/com.alyx.tradesystem.tzzb-executions-sync.plist`（工作日 08:35/21:35/22:20 静默同步并写本地 `0600` 待办，默认关闭钉钉推送；提醒由 Antigravity 工作日 21:40 定时自动化会话内触发）。同步 `portfolio-manager/SKILL.md` 与专项测试 `test_tzzb_executions_sync.py`。

盘后 `post` 在已有运行记录上复查上一开放日的逐证券融资融券明细，同时显示观察日与披露事实日。

2026-11-18 连续跌停个股数随既有20:00 `post` 自动采集：严格SSE连续开放日，复用当日及只读历史跌停名单，非ST连续≥2日数量与ST已核验数量分开；缺日不跨越、未知不补0，天数下界不冒充精确起始日。`raw_data.consecutive_limit_down`随原盘后信封双写并在盘后摘要展示；来源范围内数量不代表全市场总数，ST/北交所覆盖未核验显式partial。无新调度/推送，不回写历史。见`docs/consecutive-limit-down.md`。

2026-12-06 大金重工类量价观察改用钉钉短卡。手机最多点名三只，保留当日 A/B 数量、相对同板块量能、连续放量和必要缺口。完整名单及形态跟踪继续归档。仓库入口为 `tools.volume_buildup.deliver_enriched`，使用已核验当日底稿，正文 SHA 去重。见 `docs/volume-buildup.md`。

2026-11-17 大金重工类量价观察：最近5个SSE开放日逐日重算A，允许第三根阴线在最高/最低价均严格上移时通过价格结构，量能/涨停门与B原规则保留。最终名单统一排除北交所及事实日收盘跌停，缺价单列待核验。手机一股一行，旧名单/详细持续性留完整稿；按股票保留全部出现日期及当前状态，历史缺口不补0；`scripts/tools/volume_buildup_recent.py`只读可信归档，`volume_buildup_prepare.py`以SHA守卫接入既有每日交付，不新增调度或业务写入。见 `docs/volume-buildup.md`。

2026-11-17 断板反包排名：全部候选参加PK，取消加权Top12截断；保留1200秒超时与无效场熔断。按总胜场、同胜场组完整直接交手胜场排序，仍同则并列；加权分仅供参考，不参与准入或破平，未完成PK不生成排名。板块缺口按同日行业核验，保守范围可证明优势时程序执行板块优先；一价占比下限已确定居多时参与比较。详见 `docs/board-break-rebreak.md`；手动重跑不推送。

# Skills 依赖索引

盘中普通价位：`intraday-monitor rule add|extend|disable --input-by USER [--dry-run] [--json]`；只读 `intraday-monitor status [--all] [--json]` 逐规则展示实查、缺口和发送。见[使用说明](../../docs/intraday-price-rules.md)。

2026-11-28 板块节奏按报告事实日对齐开放日，分别展示 5/10 日指数区间收益、上榜日涨幅合计与各自覆盖。模型读取同一口径，旧档合计保留原口径标识。盘后和晚间任务停用 Obsidian 自动导出，手工使用 `obsidian` 或 `make today-obsidian`。

盘中断板复核在北京时间 09:35、09:40 分别调用 `board-break open-review-5m`、`board-break open-review`，按严格上一开放日正式尾盘批次交接，独立采集、归档和推送。详见 [盘中断板反包](../../docs/board-break-intraday.md)。10 点前百亿扫描复用当日核验的沪深北股票名单，每轮独立取实时报价，缺行情时列已核验命中并标明覆盖不足。

2026-11-28 择时非 ST 跌停分归档与择时留存；上证日均线用严格开放日；历史持仓及信号使用所选日归档，`holdings_source` 说明预填来源；港股现货与 ETF 代理及其行情日期分开；运行目录 `intraday-monitor status [--all] [--json]` 可查看每条规则最后成功计算时间。盘中行业榜是相对排名，反包广度区分百分比与倍数，ETF 摘要展示可比披露的前后变化。见[使用说明](../../README.md#复盘日期与信号覆盖)。

2026-11-28 行情、成交集中度、研报覆盖和 `/api/main-themes` 支持可选 `to_date`。复盘预填按事实日取情绪阶段。形态扫描报告列出实际可判定数和未判定原因，指数盘中回执可按五分钟时段核对覆盖。每日最票只在原定时发布窗口补采已识别的缺项。见[使用说明](../../README.md#复盘日期与信号覆盖)。

2026-11-25 新增工商银行A股（601398.SH）`icbc-below-8-88-20261125-1201`：11月25日至12月1日（含，5个SSE开放日），12月2日起停用。沿用每3分钟检查新浪新鲜实时价及钉钉；严格低于8.88元提醒，等于不触发。每日首次已跌破提醒，持续命中去重、恢复至8.88元或以上后再次跌破可重推；其他监控和调度不变。

2026-11-25 新增通达信平均股价（880003.TDX）`avg-price-below-20-40-20261125-26`：仅11月25、26日（2个SSE开放日），11月27日起停用。沿用每3分钟检查新鲜1分钟K线最新收盘价，严格低于20.40元才发钉钉，等于不触发；每日首次已跌破提醒、持续在阈值下去重、恢复至20.40元或以上后再次跌破可重推。提示保留分钟价三位精度；旧26元±1%规则仍独立运行到11月27日，其他规则及调度不变。

2026-11-23 安图生物（603658.SH）新增独立动态前复权五个月均线监控：`antu-bio-near-monthly-ma5-20261123-1218`，11月23日至12月18日（20个SSE开放日），12月19日起停用；盘中每3分钟，最新价进入均线±1%（含边界）时钉钉提醒，持续命中去重、离开后重新进入可再提醒。按完整SSE日历取前4个已完成自然月最后开放日的前复权收盘价，与本月最新价一起平均；Tushare日线/因子须齐全，按新浪实时昨收锚定当前价格坐标，缺日历、数据或新鲜行情时不触发。本月不另计已发生的日收盘；原五周线和39.44元规则不变。

2026-11-21 审查规则精简（优先于下方 2026-11-02 旧条）：`post-dev-review.md` 瘦身为 Codex MCP 轻量门禁——仅高风险改动自动触发 Codex MCP（`codex` / `codex-reply`）单路只读审查（不可用时退回 1 名会话内审查者），最多 2 轮；常规/UI 改动免强制审查，用户点名可随时追加。已同步 `implementation-plan.md`、`tdd-commit-strategy.md`、`repo-maintenance-workflows` 及检查清单、AGENTS/CLAUDE。

2026-11-17盘中新增顺钠股份（000533.SZ）涨停炸板提醒：`shunna-board-break-20261117`，仅11月17日一个开放日有效，18日起停用。沿用每3分钟新浪行情和钉钉；日内最高价触及按当日昨收和板型计算的涨停价、且最新价严格低于该价时提醒，持续炸板去重，观察到回封后再炸可重推。缺失、陈旧或矛盾行情不告警；其他监控、调度不变。

2026-11-17 每日复盘阅读优化续：daily-review及模板增加`review_reading.js/.css`，组装器内嵌跨日状态分组、缺口影响卡和手机单指标趋势；原条件/日期/来源和未映射缺口保留。七类趋势仅用本页逐日表，缺失断线，来源差异保留，桌面原图不替换。同步SKILL、README、skills-sync及离线DOM/数值测试，不改采集、评分、业务数据或推送。

2026-11-16 每日复盘阅读优化：daily-review与HTML模板规定首屏“一句判断/三项变化/一项反证/三项次日核验”，唯一归属章节详解；theme_feedback正式渲染器生成全题材简表，量能/逐股证据折叠，部分覆盖与子集核验保留；中字头/低价统计明确市场基准和分母。同步`references/theme-feedback-display.md`与测试，不改采集、业务数据、评分或推送。

2026-11-16 每日最票保留工作日21:00；`propose --push`必须通过当日数据就绪检查，定时入口增加`--wait-ready --input-by launchd`，未就绪每5分钟重试至23:00、超时不推送，仍发精简稿。见 `docs/daily-leaders-readiness.md`。


2026-11-16 宽幅震荡定时任务使用 `scripts/tools/tgb_wide_range_prepare.py` 应用最新前复权收盘不低于 MA30 的过滤。`scripts/tools/tgb_wide_range_notify.py` 在候选增减时发送全量候选、申万二级、退出及筛选规则，采集失败提醒、无变化静默。两个入口均需 `--input-by`，仅写本地任务归档及钉钉回执。见 [宽幅震荡任务说明](../../docs/tgb-wide-range.md)。

2026-11-16 每日最票定时任务改为每个工作日21:00（本机Asia/Shanghai），继续按精简确认稿推送；只调整既有launchd时间，不新增任务、不改其他调度。

2026-11-16 断板反包PK固定口径：近期涨幅只按正向辨识度看待，不奖励涨得少、不仅因涨得多扣分；反包后再断板为中性形态，结合前段高度，不以当前首板或再次断板标签天然判弱。辨识度与当日表现冲突须解释独立证据；版本`recognition-neutral-branch-v1`，报告保留版本及最长120字理由。见`docs/board-break-rebreak.md`。

2026-11-16 断板反包盘后增加独立“连板≥2→断板→反包首板→再断板”分支，严格四个相邻开放日，原分支不变。报告和复盘保留昨日1板与前段高度，六项同日成功来源回执必备；缺源独立降级，不伪报空榜。详见 `docs/board-break-rebreak.md`。

2026-11-16 每日最票确认稿默认精简：每票保留板块、属性、简短要点、风险和证据缺口；备选仅列名称和板块，完整证据留在同日 JSON。CLI 展示、Markdown 归档与既有推送一致，选股与人工确认逻辑不变。见 `docs/daily-leaders-compact.md`。

2026-11-15 提前下线汇顶科技（603160.SH）突破60.90元、昭衍新药（603127.SH）跌破动态前复权MA5、钧达股份（002865.SZ）突破42.15元三条盘中规则。上述规则退出默认监控及真实测试入口，不再为这些规则抓取行情或推送；历史定义、原有效期和正式账本保留，其他规则及每3分钟调度不变。

2026-11-12收盘后新增恒玄科技（688608.SH）触及或跌破动态前复权MA20：`bestechnic-touch-ma20-20261113-16`，仅11月13日和16日两个开放日有效，11月17日起停用。以前19个开放日的Tushare日线和复权因子、按新浪昨收锚定，加当日最新价计算；到达或低于均线（含等于）才提醒。沿用盘中每3分钟及钉钉，首次已命中可提醒，持续去重，回到线上后再触及可重推；缺失或陈旧行情不生成新告警。其他监控和调度不变。

2026-11-12开盘前新增科创50（000688.SH）跌破动态20日均线：`star50-below-ma20-20261112-1209`，11月12日至12月9日首尾包含，共20个开放日，12月10日起停用。前19个开放日的Tushare指数原始收盘点位加新浪当日最新点位求平均，不做股票复权；严格低于才提醒，等于不触发。沿用盘中每3分钟检查和钉钉，当日首次已在线下可提醒、持续去重、恢复后再跌破可重推；历史、日历或新鲜行情缺失不生成新告警。既有科创50动态5日均线规则不变，两条规则独立判断。

2026-11-11新增日出东方（603366.SH）涨停炸板提醒：`richu-board-break-20261111-12`，11月11日、12日两个开放日有效，13日起停用。沿用每3分钟新浪行情与钉钉；按当日昨收和板型计算涨停价，日内最高价等于涨停价且最新价严格低于才提醒。无需采样正好看到涨停，持续炸板去重，观察到回封后再炸可重推；收盘快照可首次识别，不重复确认；缺失、陈旧或不一致行情不生成新告警。其他规则、调度不变。

2026-11-10收盘后新增昭衍新药A股（603127.SH）严格跌破动态前复权MA5：`joinn-below-ma5-20261111-17`，11月11～17日含首尾5个开放日（11、12、13、16、17日），11月18日起停用。用前4个开放日Tushare日线与复权因子、按新浪昨收锚定，再加当日最新价计算；严格低于才提醒，等于不触发。每3分钟检查，首次新鲜行情已在线下可提醒、持续去重、恢复后再跌破可重推；缺数据不生成新告警。沿用钉钉与三账本，不改其他规则或调度，不发送真实测试消息。

2026-11-10 连板池历史补采：`scripts/tools/consecutive_pool_backfill.py --start-date YYYY-MM-DD --end-date YYYY-MM-DD --input-by USER`，仅补对应事实块并标准双写，完整旧档幂等、失败不覆盖，保存备份/来源/哈希/请求者回执，无推送。用户已授权本次补采2026-10-11至2026-11-10。见`docs/consecutive-pool.md`。

2026-11-10 连板股票池：既有20:00 post复用涨停名单和日线，统计非ST连续≥2板数量与合计成交额，随原信封双写。正式复盘③增加20开放日数量/金额趋势，缺失断线、名单与金额覆盖分开，旧档只读重算；不新增调度或推送。见`docs/consecutive-pool.md`。

2026-11-10 十点环境观察（出处 teacher_notes#1178）：既有指数成交额监控在10:01～10:05的已完成10:00半小时槽位复用原请求K线，逐指数记录高开、10点低于开盘、同窗成交量及成交额同比。近似平量±5%为工程观察定义，非课程给定阈值；四指数分别展示，不合并成全市场结论。只新增每次尝试JSON的`opening_environment`证据与中文解读，不入pending、不新增取数/调度/推送/业务写入，不改变三账本契约。缺源独立降级，金额已检查后环境缺口不单独重试，无记录不代表未命中；详见`docs/opening-environment.md`。

2026-11-10收盘后新增登康口腔（001328.SZ）触及或跌破动态前复权MA20：`dengkang-touch-ma20-20261111-24`，11月11～24日含首尾10个开放日，11月25日起停用。用前19个开放日Tushare日线及复权因子、按新浪昨收锚定，再加当日最新价计算；股价到达或低于均线时提醒（含等于，不设附近带）。每3分钟检查，首次已命中提醒、持续去重、回到线上后再触发可重推；缺历史、日历或新鲜行情不告警。沿用钉钉与三账本，不改其他规则或调度，不发送真实测试消息。

2026-11-10追加创业板指（399006.SZ）跌破动态5日均线：`chinext-below-ma5-20261110-16`，11月10～16日含首尾5个开放日（10、11、12、13、16日），11月17日起停用。沿用科创50动态MA5口径：前4个开放日Tushare指数原始收盘点位加新浪当日最新点位除以5，不做股票复权；严格低于才提醒，等于不触发。每3分钟检查，首次新鲜行情已在线下提醒，持续命中去重、恢复后再跌破可重推，缺数据不告警。其他规则及调度不变，保留三账本，不发送真实测试消息。

2026-11-10盘中规则调整（优先于此前瑞芯微有效期说明）：瑞芯微603893.SH的`rockchip-below-209-47-20261109-13`已移出默认监控及真实测试选择，历史定义和账本保留；顺灏股份10.41元规则不变。新增科创50（000688.SH）`star50-below-ma5-20261110-1207`，2026-11-10～12-07含首尾20个开放日，12月8日起停用。新浪最新点位严格低于动态MA5时提醒，MA5=(Tushare前4个开放日指数原始收盘点位之和+当日最新点位)/5，不复权，等于不触发。复用盘中每3分钟、每日首次已在线下提醒、持续去重、恢复后再跌破可重推及钉钉；缺日历、历史或新鲜行情不告警。现有15/30分钟指数成交额监控不变，切换保留三份状态账本，不发送真实测试消息。

2026-11-08追加顺灏股份（002565.SZ）严格突破10.41元监控：`shunhao-breakout-10-41-20261109-13`，2026-11-09～11-13首尾包含，共5个开放交易日，11月14日起停用。新浪实时价格严格>10.41元，等于不触发；盘中每3分钟、每个交易日首次已在线上提醒、持续命中去重、回落至相等或线下后再突破可重推。与瑞芯微209.47元跌破规则独立，不改通用服务、行情源、调度或其他规则；沿用日历/新鲜度/到期pending保护，保留三账本历史和SHA，不写业务库/池/计划、不发送真实测试消息。

2026-11-08新增瑞芯微（603893.SH）跌破209.47元监控：`rockchip-below-209-47-20261109-13`，从下一开放日2026-11-09至11-13首尾包含，共5个交易日，11月14日起停用。新浪实时价格严格<209.47元，等于不触发；沿用盘中每3分钟检查与钉钉，每个交易日首次新鲜行情已在线下提醒，当日持续在线下去重、恢复至相等或线上后再跌破可重推。新规则独立身份，不覆盖瑞芯微已到期的203.90/219.02元历史规则；不改通用服务、行情源、调度或其他监控，不写SQLite/持仓/关注池/计划。沿用交易日历、新鲜度与到期pending保护，部署核对三份账本SHA；不发送真实测试消息，不把模拟测试当成盘中送达验证。

2026-11-30 指数分时放量：上证指数、深证成指、创业板指、科创50监控固定已完成5/15分钟成交额，严格上一交易日同窗增加≥50%推钉钉，规则标识`index-volume-growth-50pct-5m-15m`。旧30%回执可按原规则核验成交额分母，历史命中和发送账本按版本隔离，未命中静默。东方财富原生5分钟金额（元）、15分钟同一交易时段三根合计；缺日历/行情/零基数不补0。复用180秒任务，独立第三账本`index-volume-state.json`，收盘后1～5分钟窗口内重试、过期不补发；切换guard保护三账本，不改原价格规则。见`docs/index-volume-monitor.md`。

2026-11-04 中字头赚钱效应：既有20:00 post复用全市场行情和事实日名称快照，统计简称以“中”开头的非ST/退市/B股；强势前三与上涨容量前三作为[判断]核心观察，同值并列、缺源暂停排名。随原盘后信封保存并在正式复盘④来源重算展示；不自动写人工最票/关注池/计划、不新增调度或推送。见 `docs/zhong-prefix-effect.md`。

2026-11-03 板块延续与量能背景：日报及正式复盘②复用`theme_feedback`与同日`theme_launch`，对照昨日分板型涨停分布、固定样本次日表现和当日成员量能；保留不同分母/成员日期，市场partial不判放缩量，掉榜不判转弱。正文最多3题材、完整证据折叠；双来源重算绑定既有HTML签名，无采集/业务写入/评分变化。见`docs/theme-launch.md`及`test_theme_continuity.py`。

2026-11-03 同步用户已确认偏好：后续仅做会话内独立审查，重点改动两名内部审查者，不再启动外部审查服务或为旧外部审查门请求授权。规则真源 `.agents/rules/post-dev-review.md`。

2026-11-03 课程证据三期：盘后同批保存当日题材启动证据；固定前日题材涨停样本计算次日反馈；趋势日报复用已有行情/因子展示单板回撤、低开、一价和MA穿线。正式复盘②/⑤来源重算，缺失不补0，不改变选股、池状态或计划。main保持既有90自然日日线窗口及在池对象复权取数，未入池候选若缺因子则独立降级，不为新卡新增请求。见 `docs/theme-launch.md` 与 `docs/limit-pullback-evidence.md`。

2026-11-02 每日老师锚点与指数点位（两表默认展开，原文折叠）：同步 daily-review、多 Agent 流程、HTML组装器、只读来源核验和回归测试；缺源不省略，保留日期及条件。[规范](daily-review/references/html-report-template/teacher-anchors.md)。

2026-11-02：复盘图形区分报告日、完整 SSE 日历核验的事实日与成分快照日，覆盖旧“同日报告日”约束。同步 `review_visual_context.py`、`review_chart_market.py`、身份/板块投影、分钟生成器与正式组装器；容量解析保留缺值，风格图独立核验溢价回填日期。更新 daily-review / multi-agent-review / README 及 `test_review_weekend_visuals.py`，用16面板浏览器验收防回归。[日期契约与流程](daily-review/references/html-report-template/visuals.md)。


2026-10-25：每日复盘HTML①新增[增量资金推断](daily-review/references/incremental-capital.md)，综合ETF/融资/机构席位与量价证据；结构硬门、具体候选最低证据要求、缺口兜底、反证与中/低可信度。没有新增CLI、采集、写库或推送。

2026-10-09：复盘 HTML 固定增加用户提供的「板块推演填空」11项与「情绪周期龙头接力」5项，分别位于②板块和⑤龙头；完整原文与两张思维导图内嵌。主会话按既有证据填写带日期、来源锚点、事实/判断标签的答案，缺项不补猜；竞价待验证、用户操作及仓位待填写。正式组装器只读注入，保持7 chunks/15 anchors；不新增采集、推送、业务写入。详见模板 `template-content.md`。

2026-09-21：`trend-leader daily` 同批附加股东户数／已披露业绩证据卡，标题显示“股票名称（代码）”；按代码覆盖最多12只、回看800自然日，仅引用观察日前已公告事实，保留未覆盖与 `partial/source_failed`。不改变池准入／退出，不新增调度或推送开关。见 [证据卡口径](/Users/alyx/tradeSystem/docs/trend-leader-research-evidence.md)。


2026-09-16：活跃板块调整风险——`MarketCollector.collect_post_market` → `raw_data.sector_adjustment_risk` → 正式复盘HTML②；专用补采 `python3 scripts/tools/sector_adjustment_risk.py --date YYYY-MM-DD --input-by codex_automation` 仅写本地报告。服务 `scripts/services/sector_adjustment_risk/`；范围、工程代理、覆盖/分钟缺口及无推送边界见 [说明](/Users/alyx/tradeSystem/docs/sector-adjustment-risk.md)。

2026-09-15 次新股赚钱效应：`market-tasks` 的既有 `main.py post --date` 20:00采集新增 `raw_data.ipo_effect`，由 `analyzers/ipo_effect.py` 只读SSE日历、调用目标日日线及 `get_stock_universe_as_of`、复用本批完整ST名单；保存1～365/183/90自然日、剔除前5开放日和仅沪深对照组的等权日收益、开收盘表现、完整次新成分和覆盖缺口。随盘后Markdown及既有 `daily_market` 信封保存，不新增调度/业务表/CLI；休市及未收盘 skipped，硬源失败 source_failed，部分缺口 partial。详见 market-tasks/SKILL.md。

反馈趋势：正式复盘③自动展示最近20个开放日的断板次日反馈与全部活跃核心反馈；核心四图同纵轴，partial虚线、缺值断线不补零。日报和HTML按同日原始regulatory_suspend记录核验全天停牌，保留真实缺失与证据；daily支持--input-by报告审计。历史失败派生报告在事实齐全后可通过--date/--no-push重算，先保留备份。

本文件只记录每个 skill 依赖的 CLI / API 签名与简要用途；详细行为按需读取对应 `SKILL.md` 或 reference。
**修改 CLI、API、service、workflow、launchd 或 skill 行为契约后，必须按 `.agents/rules/skills-sync.md` 判断是否同步此索引。**

## 统一入口约定

仓库维护的[本地存储巡检](../../docs/storage-maintenance.md)使用 `scripts/project-python -B scripts/automations/storage_maintenance.py` 预览。主项目执行须显式 `--apply --input-by USER`，周日定时入口使用 `--input-by launchd`。

从 2026-04 起，仓库优先使用根目录统一入口：

- 检查优先用 `make check` / `make check-web` / `make check-scripts`
- 开发启动优先用 `make dev` / `make dev-api` / `make dev-web`
- 日常任务优先用 `make today-open` / `make today-close` / `make today-pre` / `make today-post`
- 若 `Makefile` 已提供别名，SKILL.md 中应优先展示 `make` 入口，再保留底层 `python3 main.py ...` 作为兼容说明

本索引中的 CLI 依赖表仍以真实底层子命令为准，因为 `test_cli_smoke.py` 校验的是实际 argparse 签名，而不是 `make` 别名。

2026-09-13：`daily-review` ①大势固定执行[指数趋势、动能与量价](daily-review/references/index-analysis.md)：日线MA方向/交叉、124开放日MACD预热后最后5日变化、同源5日量价、同指数60分钟对照与确认/解除条件；国证2000代理不拼接中证2000日线，缺源单项未计算。由Agent生成流程执行，不新增CLI、自动硬门、评分或业务写入。

## CLI 命令依赖表

| Skill | CLI 子命令 | 说明 |
|-------|-----------|------|
| `cognition-evolution` | `knowledge cognition-* / instance-* / review-* (含 review-list)` | 认知提炼 / 实例验证 / 周期复盘（手动写入闭环）；新建老师观点回查后由 `record-notes` 默认触发只读候选提取与已有认知匹配，任何认知/实例写入仍须再次确认；`instance-add` 支持观点 `[事实]/[判断]` 拆分、因子快照、可证伪假设，`validate` 支持 `feedback_action` 回写交易系统反馈；`review-generate` 聚合 `evolving_views_json`（部分降级项见 SKILL.md） |
| `record-notes` | `db add-note` | 录入老师观点（文字/图片/多附件）；新建并回查成功后默认只读提取 1–4 条强交易认知候选，不自动写认知层；可选 `--sync-watchlist-from-stocks`（用户确认入池后） |
| `record-notes` | `db add-note --source-platform --source-url --source-article-id --published-at --fetched-at --content-sha256 --raw-content-file --input-by` | 经用户确认后录入带来源审计的老师观点；来源包与受控原文必须完整，幂等重复返回已有 ID，不重复附件/关注池副作用 |
| `record-notes` | `db update-note` / `db delete-note` | 修订或删除已有老师观点；删除必须显式 `--yes`，用于经确认后的纠错重写 |
| `record-notes` / `portfolio-manager` | `db stock-resolve` | 通过已配置 Provider 统一做证券简称/代码解析，供 Agent 补码与补名使用 |
| `record-notes` / `portfolio-manager` | `db watchlist-sync-from-note` | 按笔记 `mentioned_stocks` 写入关注池（两步确认后的第二步） |
| `record-notes` | `db add-industry` | 录入行业板块信息（写入须显式 `--input-by`） |
| `record-notes` | `db update-industry` / `db delete-industry` | 修订或删除已有行业板块信息；删除必须显式 `--yes`，用于经确认后的纠错重写 |
| `record-notes` | `db add-macro` | 录入宏观经济信息（写入须显式 `--input-by`） |
| `knowledge-to-plan` | `knowledge add-note` | 写入 `knowledge_assets`（新闻/课程/手动；不含老师观点） |
| `knowledge-to-plan` | `knowledge list` | 列出资料资产（不含 `teacher_note` 类型） |
| `knowledge-to-plan` | `knowledge draft-from-asset` | 从资料生成 `knowledge_asset` observation 和 `TradeDraft` |
| `knowledge-to-plan` | `knowledge draft-from-teacher-note` | 从 `teacher_notes` 生成 observation 和 `TradeDraft` |
| `knowledge-to-plan` | `db add-note` | 老师观点唯一事实源（与 record-notes 共用） |
| `portfolio-manager` | `db holdings-add --input-by [--entry-date YYYY-MM-DD] [--thesis-id]` | 新增持仓，可关联 `trade_thesis`；`--input-by` 必填（写入审计）；`--entry-date` 缺省 None——新建持仓落当日、更新已有持仓保留原值 |
| `portfolio-manager` | `db holdings-remove` | 移除持仓（置 closed） |
| `portfolio-manager` | `db holdings-list` | 列出当前持仓 |
| `portfolio-manager` | `db holdings-refresh` | 回填持仓现价与技术快照（需数据源） |
| `portfolio-manager` | `db holdings-import-yaml --input-by` | 将 `tracking/holdings.yaml` 导入 SQLite；`--input-by` 必填，随每条 upsert 落审计 |
| `portfolio-manager` | `db watchlist-add --code --name --tier --input-by` | 添加到关注池 |
| `portfolio-manager` | `db watchlist-remove --code --input-by` | 从关注池移除 |
| `portfolio-manager` | `db watchlist-update --code --input-by [--tier --status --note]` | 更新关注池标的 |
| `portfolio-manager` | `db watchlist-list` | 列出关注池 |
| `portfolio-manager` | `db watchlist-sync-from-note --note-id --input-by` | 从老师笔记 `mentioned_stocks` 同步关注池 |
| `portfolio-manager` | `db add-trade` | 录入交易记录（单条，复盘维度） |
| `portfolio-manager` | `python main.py executions import --file --input-by [--account] [--dry-run] [--allow-orphan-buy] [--no-auto-close]` | 导入券商成交流水（事实层，幂等去重，含冲突检测与归档；默认严格模式 + auto-close 联动 trade_thesis 中间层；导入后自动标记语义重复流水为 `is_void=1`，不删除原始行） |
| `portfolio-manager` | `python main.py executions list [--from --to --account --limit --json --include-void]` | 列出 `broker_executions` 事实层数据；默认排除 `is_void=1` 作废重复流水，需审计作废行时显式 `--include-void` |
| `portfolio-manager` | `python main.py executions audit-export --from --to [--account --out --include-void]` | 按时间范围导出 markdown 审计报告（总览/各股/余额轨迹/批次）；默认排除作废重复流水 |
| `portfolio-manager` | `python main.py executions repair-reconcile --from --to [--account] [--dry-run\|--apply] [--json]` | 修复历史流水与 thesis/holdings 状态漂移：标记语义重复流水 `is_void=1`、回填既有流水 `thesis_id`，并以券商最新 `balance_after` 修正当前持仓和 open thesis 状态；默认 dry-run，不删除原始流水 |
| `portfolio-manager` | `db thesis-open` | 新建 thesis（严格模式 11 必填:6 主观字段 + 5 元数据 ≡ stock_code/name/account/opened-at/entry-reason/trade-mode/failure-condition/planned-position-pct/sector/market-region/input-by；trade-mode 含 sentiment_relay=情绪接力） |
| `portfolio-manager` | `db thesis-close --id --closed-at --input-by` | 手动关闭一个 open thesis |
| `portfolio-manager` | `db thesis-fill --id [字段...]` | 补/改字段；closed 时主字段冻结,仅允许 notes/plan_id（要改主字段先 thesis-reopen）|
| `portfolio-manager` | `db thesis-list [--status --account --code --from --to --filter --without-review --reopened --json]` | 列表查询；--filter=placeholder/historical-orphan、--without-review、--reopened（>3 标黄）|
| `portfolio-manager` | `db thesis-suggest [--account]` | 三类待补输出:待 open / 待 close / 待 review |
| `portfolio-manager` | `db thesis-review --id --executed-as-planned --input-by [--exit-trigger --lessons --discipline-score]` | upsert thesis_review（增量更新,未传字段保留原值）|
| `portfolio-manager` | `db thesis-reopen --id --reason --reopened-at --input-by` | 重开 closed thesis（reopen_count++ + notes 追加 [reopen DATE] reason）|
| `portfolio-manager` | `db blacklist-add` | 加入黑名单 |
| `daily-review` | `db query-notes` | 搜索老师笔记（用于复盘预填充） |
| `sector-projection-analysis` | `db query-notes` | 搜索老师笔记，补充板块逻辑与老师视角 |
| `daily-review` | `db db-search` | 跨表关键词搜索 |
| `daily-review` / `sector-projection-analysis` | `python main.py review factor-score --date YYYY-MM-DD --input-by USER [--steps-file PATH] [--no-llm] [--retry-of-run-id RUN_ID] [--json]` | 三位一体双层影子评分：第 1 层固定四因子，程序选出主因子后把该因子的受控证据卡传给最多 6 个 `core` 板块做第 2 层评分；`style_regime` 独立客观来源族=指数相对强弱、10/20/30cm 板型混合、已实现溢价、完整 `ok` 的断板次日赚钱效应（`partial/source_failed` 不计入）；`leader_signal` 独立客观来源族=剔 ST 连板梯队、晋级实现、前高标回验，其中 `promotion_realization` 当前只保证 `promotion.trade_date=评分日`，`prior_core_feedback` 来源日必须等于 `trade_calendar` 严格上一开放日（不得以 `prev_market` 最近行情替代），并优先显式 `popularity_provenance`（键存在但非法 / 错位即拒绝且不 fallback），仅 provenance 键缺失的历史数据可用同一 `style_factors.promotion.prev_date / trade_date` 兼容 fallback；来源日期缺失或错位、Step 5 人工最票与自动 leader 名称都不得抬高质量，后两者仅作 `[判断]` context。规则门/证据质量/总分由程序控制，LLM 分仅表示相对重要度，不是概率、胜率或建议。只接受开放交易日；每次请求追加 `daily_review_factor_score_requests`，cache hit 也记录当前 `input_by`，但请求者不参与 cache key、旧 run diagnostics 不改；显式 retry 追加子 run；不生成 `TradeDraft` / `TradePlan` |
| `daily-review` | `python main.py review factor-confirm --date YYYY-MM-DD --run-id RUN_ID --decision-file PATH --input-by USER [--json]` | 人工确认系统建议：`accepted` / `overridden`（必须 `override_reason`，辅助因子最多 2 个）/ `undetermined`；在原子事务内按数据库当前预填与第 1～6 步重建证据摘要，若与 run 不同则必须先保存步骤并重跑评分；写 `daily_reviews.step8_plan.factor_decision` 并镜像 `key_factor / secondary_factors`，保留第 8 步其余字段；后续实际改写第 1～6 步会自动清除旧决定；不写计划层 |
| `daily-review` | `python main.py review factor-evaluate --date T_PLUS_1 --source-date SOURCE_DATE [--run-id RUN_ID] --outcome hit\|partial\|miss\|missing_data\|not_applicable --input-by USER [--note TEXT] [--json]` | 对来源日 run 做严格下一开放交易日 T+1 回验；程序按主因子用来源证据快照与次日客观事实做确定性方向/连续性比较，人工确认后写 evaluation；`missing_data` / `not_applicable` 不进入表现样本分母 |
| `daily-review` / `sector-projection-analysis` | `python main.py review factor-metrics [--days 20] [--json]` | 影子期指标：只统计开放交易日，每日优先人工决定引用的 canonical run（避免失败 retry 覆盖已确认父 run），汇总成功/非法输出/规则降级/覆盖、人工接受与改选、T+1 结果及分组；默认 20 日 |
| `market-tasks` | `backtest list`、`backtest inspect`、`backtest run`、`backtest optimize`、`backtest compare`、`backtest scorecard`、`backtest signals` | [信号历史库](../../docs/backtest/signals.md)用 `--sync-signals` 先导入后计分。核对 `signal_history`、`signal_source` 和批次缺口。[本地量化回测](../../docs/backtest/README.md)。`run`、`optimize` 和 `scorecard` 均需 `--input-by`。CLI 只读历史、禁推，独立归档。仅主项目 23:20 原任务收尾另发钉钉摘要，按开放日去重，缺证不补零。核对[固定看板与模型接入](../../docs/backtest/scorecard.md#固定看板)、CLI 与 HTTP 的报告目录 |
| `market-tasks` | `python main.py pre --date` | 盘前任务采集 |
| `market-tasks` | `python main.py no-new-low daily [--date YYYY-MM-DD] [--dry-run] [--no-push] [--no-llm] [--input-by USER]` | 七天横盘不创新低盘后观察：每票最近 8 根有效 K 线以首根为基准，后续连续 7 根前复权最低价不低于基准，并且总振幅≤12%、收盘相对锚点最大偏离≤8%、期末净漂移≤±5%；停牌日不占根数，相等不算创新低，台阶式上涨/大幅冲高回落不入选。批量读取最近 20 个完成交易日的全市场日线+复权因子，逐日唯一代码/有效行数/联结率/目标日宇宙覆盖硬门，硬源失败 `source_failed` 告警并非零退出；剔 ST、退市及沪深 B 股；全量候选 JSON 与钉钉表格列申万二级当前成分快照，板块仅展示、不参与筛选/强池/PK，缺失或失败显式 `partial/source_failed`；按横盘收敛事实取前 12 只（成交额仅最后破平）进入最多 66 场 LLM 两两循环赛，禁止奖励区间上涨、低点大幅抬高或相对强度，按胜场→同胜场组直接交手胜场→横盘事实排序，完全同证据共享名次且不得按代码制造排名，熔断时不伪造 PK 名次；先原子落 `data/reports/no-new-low/YYYY-MM-DD.md/.json/.html` 再推钉钉，推送失败保留报告且非零退出；三档=裸[落盘+推]/`--no-push`[只落]/`--dry-run`[只打印]，`--no-llm` 关 PK；无池无状态，不写 SQLite/持仓/关注池/认知/计划层，不给买卖建议；工作日 23:20 独立 launchd，不进 `schedule`/APScheduler 全量合格名单在 Markdown / 可搜索 HTML 按板块展示（板块内代码顺序仅供查找），极窄横盘前 12 只及 PK 单列附表；钉钉明确标记摘要，名次不代表综合质量。 |
| `market-tasks` | `python main.py post --date` | 盘后任务采集；20:00 同批沉淀全球权益/中国风险映射/商品/VIX/中美债券与人民币即期/C-Swap 至 `post-market.yaml.raw_data`，供后续复盘优先读取；A50/黄金/原油/铜优先取不晚于目标日的日期化日线（A50 东财期指有限重试→明确标注的 XIN9 指数代理，商品东财→新浪），日期化源均失败才降级为无来源日的 fetch-only 实时快照 |
| `market-tasks` | `python main.py post --date` | 盘后任务采集；20:00 同批沉淀全球权益/中国风险映射/商品/VIX/中美债券与人民币即期/C-Swap 至 `post-market.yaml.raw_data`，供后续复盘优先读取；A50/黄金/原油/铜优先取不晚于目标日的日期化日线（A50 东财期指有限重试→明确标注的 XIN9 指数代理，商品东财→新浪），日期化源均失败才降级为无来源日的 fetch-only 实时快照；同批新增 `low_price_effect`：未复权收盘价≤10元（拆≤5元/5～10元）、剔除 ST/退市/B股，统计涨跌中位/均值、上涨率、±5%尾部、真实涨跌停率、成交额占比及相对全市场中位差，行情/ST硬源失败=`source_failed`、辅助缺口=`partial`，不把来源失败报成0，不写计划层或独立业务表 |
| `market-tasks` | `python3 scripts/main.py low-price-effect backfill --end-date YYYY-MM-DD [--days 10] --input-by USER [--refetch] [--output-dir DIR] [--json]` / `low-price-effect trend --end-date YYYY-MM-DD [--days 10] [--output-dir DIR] [--json]` | 低价股赚钱效应历史专用入口：按本地开放日历只补 ST/涨停/跌停/全市场日线四源，原子更新既有 `post-market.yaml.raw_data.low_price_effect` 并复用 `daily_market` 双写；已有 complete 幂等跳过，强刷降级不覆盖旧事实；默认生成 CSV/JSON/PNG，只有 complete 点连线，partial/source_failed 断线且不补 0；全程不刷新持仓/关注池/监管、不推送 |
| `market-tasks` | `python main.py prefetch-calendar --input-by USER [--days 14] [--from YYYY-MM-DD] [--json]` | 预取宏观事件日历并原子更新 `tracking/calendar_auto.yaml`，再按 `(date,event)` 幂等同步 `calendar_events`；自动来源可刷新，人工同名事件不覆盖；未来 7 日覆盖不足返回 `partial` + 非零退出。仓库提供每天 06:30 的 `com.alyx.tradesystem.calendar-sync` launchd 模板，早于 07:00 盘前任务 |
| `market-tasks` | `python main.py regulatory --date YYYY-MM-DD --input-by USER` / `python main.py regulatory --query --date YYYY-MM-DD [--type 1\|2\|3\|all] [--json]` | 监管异动手工采集/只读查询：写入模式必须显式 `--input-by`，采集 `regulatory_suspend` 与 Tushare range 接口 `stk_alert` / `stk_shock` / `stk_high_shock`，再派生 `regulatory_anomaly_overview`；三个 range 接口统一属于 `post_extended`，原始空结果受 `preserve_nonempty_on_empty` 保护；总览整体区分 `complete/partial/failed`，来源区分 `success/empty/partial/failed/stale/late`，辅助派生失败不阻断 `cmd_post`；监管记录标 `[事实]`，行情偏离与理论触发价标 `[计算]`；沪市主板按区间收益率差、深市主板/创业板/科创板按逐日偏离累加，上市后前 5 个无涨跌幅限制日不计入，确认严重异动后从下一开放日重算，缺日保守标 `partial`，`today/next_day` 分别返回理论触发涨幅、价格和涨跌停可达性 |
| `market-tasks` / `record-notes` | `python main.py wechat-teacher-feed should-run\|doctor\|collect\|show ...` | 本机 WeRSS 微信公众号白名单归档与候选查看；双 phase 严格日历，collect 只落 manifest/原文且须 `--input-by`，确认前不写 teacher_notes、不入池 |
| `market-tasks` | `python main.py macro-flash run\|show\|doctor [--date YYYY-MM-DD] [--lookback-hours N] [--dry-run\|--no-push\|--repush] [--force-refresh] [--json]` | 金十宏观快讯采集速读：关键词筛宏观/政策类，归档 `data/runs/macro-flash/` 的 manifest（唯一 run receipt）+ flash_raw + digest，钉钉推送（18KB 截断）；**只归档不入库**，入库须走 record-notes 确认再 `db add-macro`；独立 launchd（交易日盘后 20:00 / 周日 22:00 回溯 54h），不进 `main.py schedule`；同日 complete 幂等跳过，`show` 仅 complete 且 sha 校验通过才展示正文 |
| `market-tasks` | `python main.py morning-brief daily [--date YYYY-MM-DD] [--dry-run\|--no-push]` | 盘前早报：隔夜行情快照（标普/纳指/道指/金龙[PGJ代理]/黄金/原油/铜，逐标的失败隔离标缺）+ 海外/国内要闻（复用 macro-flash 金十采集器，窗口=上一交易日 20:00→今 08:00，`morning_brief.keywords` 双主题词表 + important「其他要闻」兜底，每主题 15/其他 5 条） → 落 `data/reports/morning-brief/YYYY-MM-DD.md`（原子写）+ 钉钉（18KB 整块截断）；金十失败=`source_failed` 落失败报告+推告警+非零退出，单标的行情失败只降级对应段（`partial` 缺口在报告头显式列出）；非交易日守卫跳过（dry-run 豁免）；三档=裸[落报告+推]/`--no-push`[落报告不推]/`--dry-run`[仅打印]；转述事实层无 LLM 生成段、不写 SQLite 业务表/计划层/关注池；工作日 08:00 per-task launchd，不进 `schedule`/APScheduler |
| `market-tasks` | `python main.py recommend daily [--lookback-days N] [--top-k K] [--dry-run]` | 行业推荐日报（含当日 3 个自然日，按署名老师覆盖、同名有来源资料及提及日期排序，展示前窗对照与原文编号） |
| `market-tasks` | `python main.py recommend weekly [--lookback-days N] [--top-k K] [--dry-run]` | 行业推荐周报（同日报口径，默认 7 个自然日、最多 8 个方向） |
| `market-tasks` | `python main.py volume-watch daily [--date YYYY-MM-DD] [--dry-run] [--no-push] [--refetch]` | 成交额 Top20 板块集中度日报（read-through 采集 + 申万二级打标 + 落库 `daily_volume_concentration` + 钉钉推送；报告含 Top20 个股明细表 + **成交额前50 区间涨幅排名段**[独立取成交额前50 → `get_stock_daily_range` 算 5/10/20 日涨幅 → **申万二级板块榜** + **同花顺概念题材榜**(多标签，复用 `get_ths_member` 反查 + 容器过滤≤300，concepts 落 `gain_universe_json`)，并在 `source_json.gain_concept` 持久化 `complete/healthy_sparse/source_failed/fallback_preserved` 健康状态；4/50 等成功但小交集不得误报成来源缺口；组按组内涨幅最大个股降序/平手比次大，三档独立榜，全 [事实] 守红线不出价位目标]；三档=裸[落库+推]/`--no-push`[落库+打印不推，历史回补避免重推]/`--dry-run`[不落库仅打印]；`--refetch` 强制重拉绕过 `daily_market` 陈旧缓存，回填历史用） |
| `market-tasks` | `python main.py volume-watch trend [--date YYYY-MM-DD] [--days N]` | 只读打印最近 N 日集中度趋势（板块轮动 / 头部量级环比 / 个股留存），不采集不推送 |
| `market-tasks` | `python main.py value-watch daily [--date YYYY-MM-DD] [--dry-run] [--no-push]` | 价值投资条件监控日报（鞠磊红利/稀缺价值框架，认知出处 `teacher_notes#391`）：Tushare `pro.sw_daily` 直连（银行指数 `801780.SI`）+ `get_stock_daily_range`（个股日线）+ `holdings`（active 持仓）+ `trade_calendar` → 三层口径（①红利买入触发=120 交易日滚动高点回撤 episode[进入≥档位、退出须<档位-2pp 迟滞] ②卖出阶梯=active 持仓∩四大行+长电按 `entry_price` 价格涨幅 10/15/20% 首触与 20 档回落 ③稀缺价值=片仔癀周线 MA5/10/20 粘合≤3%且 MA5 向上+周 MACD 上零轴）→ 落 `value_watch_daily` 快照；**事件首发才推钉钉**（`sent_events` 账本去重，enter 需当前仍成立、exit 迟到必补），历史 `--date` 落库不推；三档=裸[落库+推]/`--no-push`[落库+打印候选]/`--dry-run`[全内存不落库不推送不写账本，豁免非交易日守卫]；全标 [判断] 守红线 |
| `market-tasks` | `python main.py value-watch report [--date YYYY-MM-DD]` | 只读渲染已落库 `value_watch_daily` 快照（默认最新一日；不采集、不现算、不推送）；要看“现在的最新状态”用 `daily --dry-run` |
| `market-tasks` | `python main.py new-high daily [--date YYYY-MM-DD] [--top-n 10] [--dry-run] [--push] [--json]` | 前复权历史新高统计日报：全市场 `get_market_daily_quotes` + `get_adj_factor` 计算 `high*adj_factor`，严格突破截至昨日历史水位才计新高；按申万二级聚合，水位落 `stock_adjusted_high_watermark`，每日快照落 `daily_new_high_stats`，MD/JSON 落仓库根 `data/reports/new-high/`。生产随 `main.py post` / `cmd_post` 工作日 20:00 执行，复用 `today-post`，无独立 launchd/APScheduler、不自动推送；仅在 schema 完整、stats/watermark 尾日基线相等且自然日日历完整时按开放日升序补缺；申万源失败/空、重复代码、非 100% 有效 join、有效行情<4000、行情/复权宇宙覆盖<95%、申万二级覆盖<99% 或相邻 canonical 市场数比率超出 98%～102% 均失败且不落库；canonical 日只追加，单日两表同事务，`BEGIN IMMEDIATE` 后二次查重 + 尾日 CAS，尾日变化动态重规划，成功前缀保留、失败日停止并可续跑；目标日报告使用原子替换，`already_complete` 保留有效文件并修复缺失/损坏文件，失败隔离不影响 `cmd_post` / margin。持久化 `daily` 复用连续补缺协调器，`backfill` 强刷范围年度日历、已有日期只跳过且拒绝跳过尾日后开放日；历史更正必须从可信 checkpoint 重建后缀，禁止用未来水位原地重算；`daily` 默认不推送，`--push` 才推钉钉，`--dry-run` 不落库不落报告不推送；报告每行业默认 Top10，完整明细保留 SQLite/JSON；全 [事实] 守红线不出价位目标/不给买卖建议/不写计划层 |
| `market-tasks` | `python main.py new-high trend [--date YYYY-MM-DD] [--days N] [--json]` | 只读查看最近 N 个已统计交易日的新高数量趋势，不采集、不落库、不推送 |
| `market-tasks` | `python main.py new-high backfill [--start-date YYYY-MM-DD] [--end-date YYYY-MM-DD] [--top-n 10] [--dry-run]` | 默认近 5 年按日期正序建立前复权历史高点水位和每日统计；强制刷新范围内各年份交易日历以修复已有年份缺口，休市日不采行情；已有 canonical 日期直接跳过，只允许按开放日连续追加新后缀，请求范围跳过当前尾日后的任一开放日即 `historical_gap` 且不写，开放日来源失败即停，永不推送；空库首日仍需通过有效行情≥4000、重复/有效 join/复权宇宙/申万覆盖门禁。未建立基线时，持久化 `daily` 会要求先 backfill；历史校正需从可信 checkpoint 重建后缀，不支持单日原地重算 |
| `market-tasks` | `python main.py sector-correlation daily [--date] [--windows 5,20,60] [--top-industries 15] [--top-concepts 10] [--activity-days 10] [--indices a,b] [--no-concept] [--dry-run] [--no-push] [--input-by USER]` | 板块相关性日报（Tushare 主源：多日活跃选板块[行业按成交额 / 概念按换手率] + 4 指数 → 多窗 5/20/60 原始相关 + 剔大盘超额相关 + β → 落 `sector_correlation_daily` + 钉钉；报告含近5日联动榜(短期共振)、板块×大盘同向/逆向、结构联动榜(60日)、反向榜双窗对照(5日/60日)；`--dry-run` 仅打印）同日同值涨跌幅重复行折叠且审计计数；同日冲突序列剔除并展示 partial 缺口。`daily --no-push --input-by USER` 落库并打印、不推送，`--dry-run` 不落库不推送；请求者写入快照 meta。 |
| `market-tasks` | `python main.py sector-correlation matrix [--date] [--windows 20,60] [--top-industries N] [--top-concepts N] [--no-concept] [--refetch]` | 打印完整相关矩阵（板块×指数 + 板块×板块 原始/超额，逐窗）；缓存命中纯只读免初始化 Tushare，`--refetch` 强制现算；不推送 |
| `market-tasks` | `python main.py sector-correlation trend [--date] [--days N]` | 只读打印最近 N 日相关性漂移（板块数 / 样本数 / 强逆向对数演变），不采集不推送 |
| `market-tasks` | `python main.py sector-crowding daily [--date] [--dry-run] [--push]` | 板块拥挤度日报（申万 L1 全量 + L2 成交额占全市场比 + 资金流代理 → 落 `sector_crowding_daily`；L2 用 `is_pub` + 可观察行情有效期构造目标日 as-of 宇宙，分类表双读一致且须过 134 总码/120 发布码基线，部分返回 fail-closed；默认不推送，`--push` 才推钉钉；`--dry-run` 不落库不推送并豁免非交易日守卫；派生指标[分位/双高/申万L2每日趋势标签]读取时现算不落库；标签=`close>MA144/MA233` 半年线/年线上[事实] + 最近10个交易快照日内 close/amount 同日双创此前20个交易快照日新高的价量共振[判断]；详见 [market-observability](market-tasks/references/market-observability.md)） |
| `market-tasks` | `python main.py sector-crowding report [--date]` | 只读：交易/斜率拥挤度 + 历史分位 + 双高拥挤 + 半年线/年线上/近期价量共振标签清单（现算，不采集不推送） |
| `market-tasks` | `python main.py sector-crowding trend --sector CODE [--date] [--days 60]` | 只读单板块拥挤度时间序列（建议用申万代码查询） |
| `market-tasks` | `python main.py sector-crowding backfill --start [--end]` | 一次性历史回填（fail-closed：SSE `trade_cal` 独立开放日脊柱须自然日完整；任一码失败、错码/越界/非开放日、可判定有效期内空返回或首端/内部/末端缺日均整体中止；区间前后行情探针 + `is_pub` 识别生效前/退出后的合法空窗，空响应须连续3次稳定；每个历史日保存按可观察边界得到的 as-of L2 宇宙；重跑即重试；单片 ≥2000 行判截断报错；默认 2019-01-01 起） |
| `market-tasks` | `python main.py market-timing daily [--date] [--pivot-index CODE --pivot-date YYYY-MM-DD] [--no-push] [--dry-run]` | 大盘择时观察：6 指数（上证 `000001.SH`/深成 `399001.SZ`/创业板 `399006.SZ`/科创50 `000688.SH`/通达信微盘股 `880823.TDX`（通达信880823；日线完整800根且覆盖窗口起点，不足换节点或显式失败）/平均股价 `avg_price` 通达信880003 经 pytdx 日线）斐波那契时间周期变盘点（双向 swing 拐点起算，命中 5/8/13/21/34/55，多指数同日共振增强）+ 底分型生命周期（none/forming/confirmed/invalid 无状态从 bars 推导）+ 市场级客观上下文（两市成交额近20日地量分位/跌停家数/涨跌家数）→ 落 `market_timing_signal` + MD 观察清单 + 钉钉；全标 [判断] 守红线（不预判方向/不出价位/不给买卖建议）；三档=裸[落库+推]/`--no-push`[落库+打印]/`--dry-run`[内存不落不推]；`--pivot-index`+`--pivot-date` 手工 swing 覆盖须成对+合法+命中窗口（否则 fail-fast 非零退出） |
| `market-tasks` | `python main.py market-timing signals [--date] [--index CODE] [--limit N] [--json]` | 只读看最近择时信号（`--date` 看当日全部指数 / 无 date 看最近 N 行；`--index` 过滤指数；`--json` 输出 JSON），不采集不推送，供周日复盘回看 |
| `market-tasks` | `python main.py margin-index-correlation daily [--date] [--windows 5,20,60] [--divergence-windows 5,20] [--divergence-gap 0.5] [--max-lag 3] [--no-push] [--dry-run]` | 两融余额与指数联动性日报：`get_margin_series` 取两融区间序列（Tushare `pro.margin` 主源 / akshare 交易所官网降级，沪深北三市合计+分项），两融余额转日变化率(%)后与指数 `pct_chg` 同口径做四维分析 → ① 背离预警（指数涨两融降/指数跌两融升，近5/20日复利累计、指数交易日脊柱锁窗防稀疏日伪造）② 余额水位+趋势（绝对值/日环比/近20日分位/连增连降/偏离MA20）③ 领先/滞后（lagged corr，lag>0=两融滞后指数）④ 同步相关（5/20/60 窗 Pearson，复用 sector aggregator）；对照 total两融×多宽基(上证/创业板/沪深300/科创50) + 沪市两融×上证 + 深市两融×深成；落 `margin_index_correlation_daily` + 钉钉；全标 [判断] 守红线（不出价位/不给买卖建议/不写计划层）；三档=裸[落库+推]/`--no-push`[落库+打印]/`--dry-run`[内存不落不推]；非交易日守卫（仅 persist 时） |
| `market-tasks` | `python main.py margin-index-correlation signals [--date] [--days 30] [--json]` | 只读打印最近 N 日两融×指数联动快照（背离命中 + 合计余额趋势），`--json` 输出原始记录；不采集不推送，供周日复盘回看 |
| `market-tasks` | `python main.py research-digest daily [--date YYYY-MM-DD] [--dry-run] [--no-llm] [--huibo-mode desktop_terminal\|official_api\|off] [--huibo-window-days N] [--huibo-reader-cap N] [--huibo-reader-concurrency N] [--huibo-recommend-cap N] [--huibo-raw-retention-days N] [--huibo-summary-retention-days N] [--huibo-cleanup-only]` | 每日研报速读：A股研报评级（巨潮 cninfo `get_research_report_list`）+ 美股机构评级（yfinance `get_us_rating_changes`）+ 可选慧博深读增强（Codex 自动化先用 Computer Use 读取慧博终端当前 HotReport URL→候选 URL 调慧博 `/redian/HotReport/GetList`→预筛 10-20 篇→按候选在慧博终端下载 PDF 并归档到独立目录 `data/reports/huibo/downloaded/YYYY-MM-DD/`，只放经标题校验与 sha256 去重的候选 PDF，再归档 raw PDF；若读不到当前终端 URL 或本地 PDF 为 0 则失败，不回退旧 URL、不发布空慧博深读→Antigravity 每篇独立 reader 通过 `@PDF` 并发深读→所有 reader JSON 收齐后独立聚合/趋势/ranker→最多推荐 2 篇）→ MD 落盘 `data/reports/research-digest/` + 钉钉；`--dry-run` 仅打印不落盘不推送且不调 Antigravity、`--no-llm` 关闭 LLM；慧博 raw PDF 默认保留 30 天、summary 默认保留 180 天，正式任务结束自动清理，`--huibo-cleanup-only --dry-run` 仅预览清理对象；每天 22:00 由 Codex 自动化「每日慧博研报速读（Computer Use）」触发，过滤为 A 股交易日或 A 股交易日前一天；旧 research-digest launchd 已停用 |
| `market-tasks` / `daily-review` | `python main.py research-digest trend [--days N] [--recent-n N] [--top N] [--backfill N] [--json]` | 研报覆盖·申万一级行业趋势：读 `raw_interface_payloads.research_report_list`（随 `cmd_post` post_extended 每日落库，registry `enabled_by_default=True`）→ 近 N 有效日 vs 前 N 有效日覆盖占比 Δpp（份额口径免疫月末批量脉冲；`status='empty'` 合法真空日不进分母）；`--backfill N` 幂等回补最近 N 个交易日中缺失或 `empty` 的日（完成态=非空 success，empty 每轮重采以吃进迟到回填；逐日 cninfo，单日失败跳过不中断）；行业标注复用 `get_stock_sw_industry_map`（失败降级全「未分类」）；每行业附 `streak_up`=连续上行有效日数（滚动 recent_n 窗份额逐窗严格递增的尾部步数，完整窗<2 为 null=数据不足不伪造 0，markdown 表同列展示）；全 [事实] 计数、不构成买卖建议，复盘「2.板块」可引用（机构议程背景，禁作短线方向先验） |
| `market-tasks` | `node scripts/workflows/research-digest-workflow.mjs daily [--date YYYY-MM-DD] [--reader-cap N] [--reader-concurrency N] [--reader-max-attempts N] [--llm-input-dir PATH] [--resume] [--retry-failed] [--preflight] [--no-aggregate-llm] [--publish] [--publish-dry-run] [--include-base-digest]` | 慧博深读 JS workflow：生产执行入口，调度由 Codex 自动化负责；自动化必须先用 Computer Use 获取慧博终端当前 HotReport URL，并把慧博终端逐篇下载、去重后的候选 PDF 放入 `HUIBO_REPORT_PDF_DIR`，生产约定为独立目录 `data/reports/huibo/downloaded/YYYY-MM-DD/`，以 `HUIBO_HOT_REPORT_URL=<当前URL> HUIBO_REPORT_PDF_DIR=<终端下载绝对目录> HUIBO_REFRESH_URL_FROM_APP=0 HUIBO_ALLOW_DIRECT_PDF_DOWNLOAD=0` 运行 workflow。复用 Python helper 做候选/预筛/本地 PDF 归档/聚合/渲染/发布，JS 负责编排、JSONL 阶段日志、`state.json` 断点续跑、`invocation_id` 分组、`run_report.md` 阶段/报告状态总览、Antigravity PDF reader 并发池和失败自动重试（默认累计 2 次）；正式自动化不带 `--resume`，避免沿用旧 run 状态；`HUIBO_REPORT_PDF_DIR` 会按仓库根绝对化再传给 helper，`report_id` 优先使用慧博稳定字段 `DId/DocName`，避免终端 token 变化导致已下载 PDF 无法匹配；`--preflight` 或 `HUIBO_ANTIGRAVITY_PREFLIGHT=1` 先做 Antigravity 健康探针；read 阶段复制单篇 PDF 到 `HUIBO_LLM_INPUT_DIR`/`--llm-input-dir` 指定 base 下的 `YYYY-MM-DD/` 子目录后再传给 Antigravity；Antigravity `quota/auth/startup` 全局不可用时停止后续 LLM，产物与正文显式标记 unavailable/fallback；reader 质量审计会把红线报告标 `quality_failed`，fallback 推荐带 `ranking_explanation`；产物落 `data/runs/research-digest/YYYY-MM-DD/`（state/events/candidates/prescreened/downloaded/reader/summary/report/run_report/published），`--publish` 同步 `report.md` 到 `data/reports/research-digest/YYYY-MM-DD.md` 并推钉钉；发布时合并 A股/美股基础研报段与慧博深读段，基础段失败会落 `base_digest_error` |
| `market-tasks` | `python main.py earnings-digest daily [--date YYYY-MM-DD] [--dry-run] [--lookback-days N] [--no-consensus]` | 业绩预告/快报速报：全市场 `get_earnings_forecast`（tushare `forecast_vip`，净利万元）+ `get_earnings_express`（`express_vip`，金额元）按公告日回看窗口（默认 3 自然日，env `EARNINGS_LOOKBACK_DAYS`/`--lookback-days` 可调）采集落 `raw_interface_payloads`（接口名 `earnings_forecast`/`earnings_express`，水位线只认 success 防迟到公告丢失）→ 水位线增量过滤 → 次日（=下一交易日）缺口验证（`get_market_daily_quotes` 全市场 OHLC+close，开盘跳空 ≥2% 触发[env `EARNINGS_DIGEST_GAP_THRESHOLD_PCT` 可调]，**市场投票方向取收盘涨跌符号**[收盘＝市场真实一票，高开低走自动翻利好不及预期；收平昨收=➖中性]，2×2：超预期确认/利好不及预期/利空出尽/暴雷确认 + 严格缺口/一字板按开盘口径标注，行并列「跳空→收盘」，按 |收盘涨跌| 降序截断）→ 五段渲染（持仓/关注命中、缺口验证、申万行业 Top5、分类计数、净利中值 ≥5000 万过滤 Top 榜[env `EARNINGS_DIGEST_MIN_PROFIT_WAN` 可调]）+ 口径三券商一致预期（命中/Top候选票 report_rc 全年预测×历史H1占比折算隐含中报预期，±10% 判超/符/低，标 [判断·H1占比折算]，`--no-consensus` 关）→ MD 落盘 `data/reports/earnings-digest/` + 钉钉；空窗口日不推送；`--dry-run` 仅打印不落盘不推送（采集落库照常，保「推送=存档同批」）；launchd 工作日+周日 22:00 单源调度，不进 `schedule`/APScheduler |
| `market-tasks` | `python main.py cognition-digest recent3d\|weekly\|monthly [--date YYYY-MM-DD] [--dry-run] [--no-llm]` | 交易认知沉淀只读汇总：只读认知三表（`trading_cognitions`/`cognition_instances`）按窗口算热度+共识+新增 Top-N → Antigravity 体系/方向建议（复用 Antigravity runner + `REDLINE_KEYWORDS` 红线护栏）→ 钉钉推送；只读不写库、不改 schema、不进 `main.py schedule`，由 3 个 per-task launchd（recent3d 日 18:30 / weekly 周日 20:00 / monthly 每月 1 号 09:00）独立调度；`--dry-run` 仅打印、`--no-llm` 走模板兜底关 LLM 叙事 |
| `market-tasks` | `python main.py trend-leader daily [--date YYYY-MM-DD] [--sectors '["半导体",...]'] [--top-k N] [--main-line hybrid\|l2\|l2+concept] [--top-concepts M] [--no-llm] [--dry-run] [--no-push]` | 趋势主升漏斗扫描（盘后只读观察清单，对齐鞠磊）：候选 = 当日涨停（`get_limit_up_list`）∪ 双创(20cm)涨幅≥15% 加速（`get_market_daily_changes`，board-aware「20cm 涨15%+」）；自动申万主线读取截至目标日最近最多 3 个有效 `daily_volume_concentration` 快照的 Top-K（空/全部 UNCLASSIFIED 快照不计；2～3 个快照至少命中 2 次，仅 1 个时命中 1 次），`--sectors` 手工板块直接保留且不受持续性门槛；默认 `hybrid` 再并入同花顺概念净流入 Top-M（`get_concept_moneyflow_ths` 排序 + 有限窗口 `get_ths_member`，默认预取 `max(40, Top-M*5)`，成员数≤300 剔容器概念），由 LLM 只过滤概念分支（不新增事实/不否决稳定申万主线/不做买卖建议；异常、超时、非法输出或红线命中时关闭概念分支并标 `fallback_l2`）；只有 `hybrid --no-llm` 与 `l2+concept` 明确使用机械概念分支，`l2`=纯稳定申万口径 → 拉区间 OHLCV（`get_stock_daily_range`）→ 首次加速（board-aware）+ 缓涨入池、缩量回踩/贴MA5/乖离信号、趋势破坏退池（落 `trend_leader_pool` 状态机）→ 渲染 MD（展示快照数、命中门槛、来源/降级状态和 LLM 状态；全标 [判断]、守红线不出价位/不给买卖建议；概念分支票标「申万二级·分支:概念名」）+ 钉钉；新口径不回溯清理历史池；`--dry-run` 内存副本跑不落池不推送（历史校准）、`--no-push` 落池仅打印 |
| `market-tasks` | `python main.py trend-leader pool [--status active\|exited] [--json]` | 只读看趋势主升观察池（在池天数/信号标记/退出原因），`--json` 结构化输出 |
| `market-tasks` | `python main.py monthly-pattern daily --input-by USER [--date YYYY-MM-DD] [--months N] [--no-financial] [--dry-run] [--no-push]` / `python main.py monthly-pattern backfill --start-month YYYY-MM --end-month YYYY-MM --input-by USER [--months N] [--no-financial] [--dry-run]` | 完成月月线模式观察池：全市场月线 `get_market_monthly_quotes` + `adj_factor` 前复权，只扫描完成月；股票基础资料 `L/D/P` 全状态按 `list_date/delist_date` 还原历史 as-of 外部宇宙，行情与复权覆盖达标后才写 `monthly_pattern_bar_manifests` certified 收据；供应商新旧影子代码重复仅在同交易所、完整且有效的月线九字段+复权一致、唯一对应 canonical code 且窗口内无角色反转/链式映射时抑制并留版本化 manifest 收据，缓存复用校验九字段摘要并把持久化六字段+复权逐项对照 canonical bar，schema/摘要/计数/事实损坏即 cache miss，否则 fail-closed，不拼接分段行情或迁移旧 episode；三策略=`fundamental_monthly_trend` / `theme_monthly_attack` / `monthly_reacceleration`，历史行业无 as-of 时题材策略 fail-closed；财务 `get_financial_snapshots` 严格公告日 as-of，同公告日修订按内容哈希追加且无法证明公开日时从首次观测日起可见，年报可 verified、中报仅 pre_screen，源缺失停在技术候选层；基本面 verified 需后续严格下一完成月仍成立才 active；active 转弱进入 risk，risk 仅在技术严格重新转强且对应财务/主线资格恢复后回 active；最近两个严格相邻完成月均收于月 MA5 下方后进入 episode 终态 exited，后续重新命中另开新 episode；主线仅为申万二级成交额稳定前排 `[判断]`；落 `monthly_pattern_bars` / `monthly_pattern_bar_manifests` / `monthly_pattern_financial_snapshots` / `monthly_pattern_runs` / `monthly_pattern_pool` 五表；裸 daily 落库+报告+推送，`--no-push` 落库报告不推，`--dry-run` 内存副本不落不推；backfill 正序回放不推送，且扫描日早于既有 run/pool 状态水位时 fail-closed，历史更正须从可信检查点重建后缀；写入口必须显式带 `--input-by`；每月 2 日 23:10 per-task launchd 单次调度，休眠错过可接受；不写 TradeDraft/TradePlan/关注池，不给买卖建议 |
| `market-tasks` | `monthly-pattern daily` 日报重点漏斗 | 全量技术候选只保留后台计数；只有 `fundamental_verified` / `active` 且财务证据 verified 的股票进入 100 分综合评分（技术30、主线25、基本面20、行业估值10、分行业合同负债/研发投入10、数据完整度5）。估值采用目标日前最近成功 `daily_basic`（最多 7 天、市场覆盖≥90%），金融行业优先 PB，其他行业优先正 PE(TTM)，缺失回退 PS(TTM)/PB；仅在同申万二级+同指标、样本≥5 的组内算分位。日报按申万二级聚合展示板块内降序 Top10，并在无 risk、行业明确、数据完整度≥4 的股票中给全局 Top3；评分仅改变报告重点层，不改池状态、不写计划层、不提供买卖建议 |
| `market-tasks` | `python main.py monthly-pattern pool [--status technical_candidate\|fundamental_verified\|active\|risk\|exited] [--strategy fundamental_monthly_trend\|theme_monthly_attack\|monthly_reacceleration] [--json]` | 只读查看月线模式观察池及历史 episode，可按状态/策略过滤；不采集、不改状态、不推送 |
| `market-tasks` | `python main.py monthly-pattern monitor [--date YYYY-MM-DD] [--months N] [--max-seeds N] [--json] [--save-report]` | “连续阳月≥5 → 完成月回踩并守住 MA5 → 当前动态 MA5 仍成立 → 日线零轴重回”的只读影子监控：月线只读已有 certified 收据，最新月 `get_stock_universe_as_of` 必须与 manifest `universe_count` 精确对账后才可排除已合法退出代码；其余每票必须覆盖全局最新完成月，整窗无 bar 也计缺失且不得回退；默认按上海 15:30 收盘安全线选择最近已完成开放日；仅为月线种子拉目标日及之前的日线和复权因子，统一到 T 日前复权坐标，以前四个连续自然月月末收盘 + 当前月 T 日收盘计算动态 MA5，`close >= dynamic_ma5` 才进入当前观察清单，失守的历史种子单列 `waiting_monthly_reclaim` 且不得晋级日/周共振，动态 MA5 无法判定的单列 `indeterminate_current_month_ma5` 并把运行标为 `partial`，也不得进入主清单；目标月 as-of 值不用于新增完成月种子。等待桶仅为同一目标月的无状态日频快照，月度翻页后按新完成月重建种子，不持久化没有明确失效期限的旧等待项。随后计算日线与 as-of 周线 MACD；`above_zero` 与 `bullish_on_zero` 分开，5/13 均量线仅为现有系统辅助事实，不作课程硬门；目标日 ST 身份独立取 `get_stock_st` 且空/非法结果 fail-closed，简称和申万行业只作展示/`[判断]` 背景，历史行业无 as-of 时标未知而非穿越；关键源缺失分 `blocked/partial`，不冒充真实空候选。命令使用只读数据库连接，默认只打印，`--save-report` 才落 `data/reports/monthly-pattern-monitor/`；不写月线五表/池/TradeDraft/TradePlan/关注池，不推送、不挂定时、不要求 `--input-by` |
| `market-tasks` | `python main.py monthly-pattern monitor-daily [--date YYYY-MM-DD] [--months N] [--dry-run\|--no-push] [--json]` | `monitor` 的独立每日自动层：生产禁截断，默认仅在“最近已收盘开放日=上海自然日今天”时运行，周末/节假日/盘中安全跳过；初始化、日历或只读库故障仍落 blocked 健康收据，日历未确认时只落本地并保留 pending、不推送。显式历史日期默认仅预览且永不推送，只有同时带 `--no-push` 才保存并推进基线。日期 JSON/Markdown 是 latest 摘要，每次写入另追加不可覆盖的 planned/delivery/final 审计 JSON；只有同一完成月的 `complete -> complete` 才比较股票状态，`partial/blocked` 只产生运行健康事件且不推进股票基线，健康指纹含所有导致 partial 的缺口股票身份/原因，首次完整快照与完成月翻页只建新基线、不制造整批进出事件；动态 5 月线、日/周 MACD 与观察阶段发生变化才进入通知候选，钉钉成功后才记 sent，失败保留 pending 下次按事件流 at-least-once 重试；`--no-push` 保存并明确抑制本轮新通知，`--dry-run` 零写入；独立 launchd 每 15 分钟轻量 tick，runner 只在上海工作日 19:10（含）至 19:25（不含）执行一次，不进 schedule/APScheduler；SQLite 全程 mode=ro，不写月线七表/池/关注池/TradeDraft/TradePlan |
| `market-tasks` | `python main.py monthly-pattern facts-backfill --date YYYY-MM-DD --input-by USER [--months N] --dry-run` / `... --expect-receipt-hash HASH` | 手工审计式月线事实修复：只规划 `monitor` 真正 blocked 的缺最新月、最近20根已有月 K 跨度内全部内部缺口和最近6月复权形态不可认证项，同票已知缺口与形态异常同轮合并；A 股选股宇宙明确排除并单列 `200/201/900` 沪深 B 股，五个主分类及种子数生产守恒。同票一次日线+因子区间请求，按月内日线前复权聚合，把日线手/千元换算为月线股/元后做有界舍入交叉验证，并核对 raw 月末复权因子。整月在册、全市场月线源通过 as-of 覆盖门且两层行情均无记录时才认证 `certified_no_trade`，不伪造月 K；证据哈希绑定该月全市场月线与历史宇宙完整排序行摘要。dry-run 从严格只读连接复制到 SQLite 内存副本，partial 也生成信息性 `monitor_preview`；排序收据哈希绑定 raw/manifest/既有派生事实输入水位，真实写入须重算哈希完全一致且 unresolved/截断/事实漂移均为0，并在 `BEGIN IMMEDIATE` 写锁内再次复核。确认后仅在同一事务运行派生两表专用 schema ensure，表、索引、防改触发器按 SQL 指纹验签，DDL 与事实共同提交或回滚，禁止调用全库 migrate；只追加 `monthly_pattern_derived_month_facts` 与 `monthly_pattern_derived_fact_runs`，不覆盖 raw 五表、不写 pool/关注池/计划层、不推送、不挂定时 |
| `market-tasks` | `python main.py string-yang daily [--date YYYY-MM-DD] [--top-k N] [--top-concepts N] [--teacher-lookback-days N] [--no-llm] [--dry-run] [--no-push]` | 主线板块串阳首阴股票池：主线判断=成交额集中度 Top-K 申万二级 + 同花顺概念资金分支（`get_concept_moneyflow_ths` + `get_ths_member`，成员数≤300 剔容器）+ 近 N 日老师观点（`teacher_notes`）→ LLM 只裁决主线申万二级/概念分支，失败或无有效裁决降级成交额 Top-K；候选=申万二级∈主线 或 概念∩主线概念 → 拉区间 OHLCV（`get_stock_daily_range`）→ 排除 ST/退市风险 → 只筛“昨日以前连续 ≥5 根阳线、串阳段无涨停且最大单日涨幅≤7%、最近20个交易日无涨停、首阴收盘价/MA60≤1.08、今日出现第一根放量阴线[今日成交额>前5个交易日最大成交额]”的确认票；概念分支票标「申万二级·分支:概念名」；按今日成交额/前5日最大成交额排序，渲染 MD `data/reports/string-yang/YYYY-MM-DD.md` + 钉钉；全标 [判断] 守红线（不出价位/不给买卖建议/不写计划层），不输出尚未出阴线的预备池；`--no-llm` 强制降级成交额 Top-K，`--dry-run` 仅打印不落报告不推送，`--no-push` 落报告不推送；工作日 21:50 launchd 单源调度 |
| `market-tasks` | `python main.py pattern-scan daily [--date YYYY-MM-DD] [--top-k N] [--top-concepts N] [--dry-run] [--no-push]` | 形态篇选股形态观察清单（出处 `teacher_notes#444` 鞠磊《形态篇（第一节技术课程）》，认知 `cog_3b32e660`）：板块优先——默认复用同日串阳首阴报告的裁决（申万二级 ∪ 同花顺概念，沿用明确记录的降级状态，缺档或无扫描范围标 `source_failed`）；显式 `--top-k` / `--top-concepts` 仅按归档顺序限制已入选范围→ 板块内全量个股剔 ST → 两个 worker 有界并发逐票拉 300 自然日 OHLCV（`get_stock_daily_range`）+ 复权因子（`get_stock_adj_factor_range`），每票仍保持行情成功后才取因子的原调用语义并按输入顺序消费结果 → **前复权**（`utils.qfq.apply_qfq(keys=OHLC_PRICE_KEYS)`，含 open：判 K 线阴阳须 close/open 同坐标系，否则除权日阳线被判成阴线；因子取不到整票剔除计 `qfq_failed`，绝不退回未复权硬算）→ 四条件共振（`utils.pattern`）：①均线多头排列 MA5/10/20/30/55 严格递减 ②MACD 零轴上方金叉**或零上运行**（DIF 与 DEA 同时>0 且 DIF>=DEA；只看 DIF 会把「DIF 翻正而 DEA 仍零下」的纠结段误判为零上）③近 20 交易日放量阳线（量站上 5/13 日**均量线**，注意是 `vol` 非 `amount`、5/13 非 ma-breakout 的 5/10）占阳线≥50% 且完整「放量阳→缩量阴」≥1 组（放量阴线打断待成组的放量阳）④近 20 交易日未加速（复用 `trend_leader.detectors.accel_threshold`，board-aware 主板涨停/双创15%）→ 按今日成交额降序渲染 MD `data/reports/pattern-scan/YYYY-MM-DD.md` + 钉钉；样本不足与「形态不满足」分开计数不折叠；全宇宙取数失败 → `source_failed`（落失败报告+推告警+非零退出，不得报成「今日无候选」）；全标 [判断] 守红线（不出价位/不给买卖建议/不写计划层/不入关注池），报告显式声明「形态成立不等于应当买入」；三档=裸[落报告+推]/`--no-push`[落报告不推]/`--dry-run`[仅打印]；无池无状态不写库；工作日 22:45 per-task launchd 单源调度（接 daily-leaders 21:00 之后，避开 string-yang 21:50 / earnings-digest 22:00 并发），不进 `schedule`/APScheduler |
| `daily-review` / `market-tasks` | `python main.py daily-leaders propose [--date YYYY-MM-DD] [--push] [--no-llm] [--max-candidates 1..15]` / `python main.py daily-leaders show --date YYYY-MM-DD [--json]` / `python main.py daily-leaders confirm --date YYYY-MM-DD --input-by USER [--leaders-file PATH]` | 每日最票候选确认流：`propose` 汇总当日复盘预填、当日行情强度、资金流、老师观点和认知证据；历史最票仅作身份与曾入选对照，不独立产生候选，不继承历史属性或排序加分；“是否曾入选”按股票身份匹配，与当前行业归类解耦，合法代码优先；无代码旧记录仅按历史与当日行情/预填均无冲突的名称回退。资金流旧简称经历史补码后须重新刷新当日行情，按当日名称和申万二级展示。旧票须重新命中当日复盘预填、涨幅强度或资金流领涨，并通过现有成交额门。先过滤成交额低于 20 亿或缺少可验证成交额的个股；优先用当前申万二级成分映射归板块，未命中时标「未分类」，概念/资金流原板块仅保留为 `source_sector` 辅助证据；股票身份按合法代码优先、规范名称兜底；语义属性固定为「趋势中军/连板核心/前排活跃/弹性前排」，10/20/30cm 独立作板型事实；LLM 只复核确定性预收敛后的最多 30 只，必须完整覆盖且不得夹带池外股票，程序强制同板块同属性只留 1 只、股票全局唯一、最终最多 15 只（`--max-candidates` 默认 15 且仅接受 1..15）；LLM 失败、非法输出或 `--no-llm` 仍按同约束确定性兜底。确定性兜底「趋势中军」仅指同板块候选的成交额容量领先，未验证趋势形态，报告须明确说明；新稿以 `candidate_policy.history_context_only=true` 标记，旧稿不冒充新口径。`--push` 推送钉钉 Markdown 草稿；`show` 只读；`confirm` 必须显式 `--input-by`，复用提案层 Unicode 空白压缩板块键，在事务前再次拒绝超 15、规范股票身份重复或同板块同属性重复，旧稿不合规则显式失败；展示内代码支持紧凑格式与合法交易所后缀，非法后缀或与显式代码冲突直接拒绝；确认后写复盘第 5 步并同步 `leader_tracking`，合法 `stock_code` 规范为裸 6 位且 tracking 优先按代码识别，旧 payload 无代码时才回退展示名；同股同规范板块属性的旧名称型 tracking 行仅在全局及同批名称映射无歧义时于事务内迁移/合并，避免历史身份误归或分叉；不实现钉钉按钮回调，不给买卖建议、不出价位；备选仅存 `backup_candidates` 观察区，不补位、不恢复最票属性；旧稿展示隔离并提示重建，确认前拒绝主名单中的备选/剔除及空名单；显式降级状态不因缺少 LLM 状态而失效 |
| `market-tasks` | `python main.py board-break daily [--date YYYY-MM-DD] [--dry-run] [--no-push] [--no-llm]` | 断板反包盘后扫描（无状态观察清单）：候选 = 昨日连板≥2 只当日断板（跌幅≤6% 且未跌停，10cm 主板剔 ST）→ 八维度加权打分（主线/增减持[减持按 250 日分位翻极性]/定增/公告/业绩/近10日涨幅/MACD，全 [判断] 附依据明细）→ `--no-llm` 未关时再跑 LLM 两两 PK 循环赛（熔断/红线过滤）→ 加权分排序 + PK 排序双榜渲染 MD 落盘 `data/reports/board-break/` + 钉钉；三档=裸[落盘+推]/`--no-push`[落盘+仅打印]/`--dry-run`[只打印不落盘不推送]；核心源失败时状态 `source_failed`，落失败报告 + 推告警 + 非零退出；无池无状态，隔日是否交易归用户判断 |
| `market-tasks` | `python main.py emotion-leader daily [--date YYYY-MM-DD] [--lookback-days N] [--max-rows N] [--full-refresh] [--dry-run] [--no-push] [--json]` | 情绪核心生命周期监控：只读 `daily_market.raw_data` 重建非 ST 连板，二板候选、三板或当日高度前二晋级，并合并复盘第 5 步人工确认核心；以启动日前收盘为基准，用前复权 OHLC 统计最大/区间涨幅、距峰值和最高连板数，波段标签明确为 `[判断]`；当期核心与历史核心退潮反馈（含修复）分区，各前12只；人工确认含确认日起5个交易日有效（age 0..4），最近10个交易日内涨停（age 0..9）、有效人工确认或已刷新核验的当日生命周期新高进入当期。组内先比较数据可判、历史最高板，再比较有效人工优先权、最近涨停日（缺失用启动日）、最大涨幅、创新高和当日绝对涨跌幅；不设正涨幅门槛。日历按逐自然日完整的 trade_calendar 验证，不用行情样本数计龄；缺日历/行情/确认日期单列待核验，不判为退潮。人工到期也适用超过20交易日且回撤≤−30%的归档规则，无涨停记录者从最后确认日计龄；归档缓存保留真实 metric_as_of，不作为今日反馈；固定比较目标日与此前 20 个开放日的非 ST 最高连板数，严格创新高时输出打开高度核心的启动日，前者标 `[事实]`、启动日节点候选标 `[判断]`，窗口/启动日缺口为 `missing_data`；默认由目标日前最近同口径日报增量刷新上期活跃/本期新增/重新触发者，已归档未触发者只缓存保留并标指标日期，`--full-refresh` 强制全量；目标日涨跌停事实不完整=`source_failed`，历史/行业/单票行情复权缺口=`partial`，不把失败报成空池；裸 daily 原子落 `data/reports/emotion-leader/YYYY-MM-DD.{md,json}`+推，`--no-push` 只落，`--dry-run`/`--json` 零写入零推送；不写 SQLite/持仓/关注池/计划层 |
| `daily-review` | `python .agents/skills/daily-review/references/html-report-template/assemble_report.py TMP YYYY-MM-DD [--emotion-history-dir PATH] [--daily-dir PATH] [--shock-feedback-report PATH]` | 每日复盘 HTML 固定按 `trade_calendar.date` 最近最多 20 个开放日对齐情绪日报，注入 `data-emotion-height-chart` 静态 SVG；④另从最近最多 5 份盘后 YAML 逐股重算非 ST 涨停总量、首板/连板、10/20/30cm 和北交所身份，并读取同日严重异动 Markdown 展示 T+1/T+3/T+5/T+10 已实现中位数与正收益样本；同时严格读取报告日 `raw_data.low_price_effect` 注入 `data-style-low-price-effect`，展示 `<=10` 元总体及 `<=5` 元、`5～10` 元分档的等权赚钱效应、成交额占比与相对全市场中位差。来源失败或部分态必须进入 `ops`，不得补 0；chunk 自行注入、日期乱序或总分项不闭合会被组装器硬拒绝 |
| `market-tasks` | `scripts/project-python scripts/main.py tail-scan daily [--date YYYY-MM-DD] [--min-pct 7] [--min-amount 20] [--dry-run] [--no-push] [--no-llm]` | 盘中尾盘强势股扫描（无状态只读观察清单，14:40 单次快照）：全市场实时行情（`get_realtime_quotes`，单点脆弱源失败重试一次仍失败 → `source_failed`）→ 四条件筛选（涨幅>7% ∩ 非ST ∩ 成交额>20亿 ∩ 未涨停，全 [事实]；涨停按实时价是否触及板块制度、前收盘价及交易所分币舍入后的正式涨停价判定，在事实卡/PK前剔除；上市后前5个开放日不套用常规理论涨停价，上市日或所需交易日历无法确认时 `source_failed`）→ 四维事实卡（逻辑：T-1 主线申万二级 Top-K + 同花顺概念资金流 T-1 Top-M + 老师观点命中；三位一体：候选池内涨幅名次 + 指数背景；节奏：近5日涨幅/MA上方/连涨天数/半日放量追平昨日全日节奏代理 `first_surge`；节点：距前高/是否破前高，单维度取数失败只降级该维度不中断整批）+ 产业逻辑增强（每票 `[事实·主营]`：provider capability `get_stock_business_profiles`，Tushare `stock_company` 主源/AkShare `stock_zyjs_ths` 补缺，为扫描时当前公开静态资料、非历史 as-of，摘要优先级=`main_business`>`introduction`>`business_scope`；`[判断·产业链位置]`：仅基于申万二级+主营摘要+产品受控归纳；近30自然日催化：只读 `teacher_notes` 精确代码/慧博精确名称/`industry_info` 基于申万二级/主营摘要/产品/已验证概念标签受控匹配，按 [事实]/[老师观点]/[研报观点]/[来源陈述] 分层，失败仅降级对应维度）→ 粗权重分仅用于 PK 强池截断（`PK_POOL_MAX=12`）与排序破平，**不进 PK prompt**；PK 只喂边界受控字段（产业链位置显式保留程序 [判断]，近期催化保留事实/观点/来源标签）→ `--no-llm` 未关时跑 LLM 两两 PK 循环赛（OpenAI Responses API `gpt-6.3-astra` high，最多 8 场并发，Antigravity CLI 兜底最多 2 路，整批共用 180 秒，超时或无效场率超过 50% 时仅按粗分展示，保留红线过滤）→ 本地 MD 全量落盘，钉钉超长时限制为 ≤18000 UTF-8 bytes、最多前12个完整候选块并附完整报告路径；三档=裸[落盘+推]/`--no-push`[落盘+仅打印]/`--dry-run`[只打印不落盘不推送]；核心源失败落失败报告 + 推告警 + 非零退出；无池无状态，不写交易计划/关注池 |
| `market-tasks` | `python main.py intraday-monitor check [--dry-run] [--json]` / `intraday-monitor e2e-test [--rule-id RULE_ID] --input-by USER --confirm-real-push [--json]` | 可扩展盘中监控与每 3 分钟 launchd（另有 09:59 最后补扫）；长期规则监控上证指数从 `<3955` 站上 `>=3955`，并用同花顺官方实时 `883421.THS` 监控同花顺全A（沪深）相对昨收的单日涨跌幅严格 `<-4.00%`（等于不触发，点位/昨收/更新时间不完整或陈旧时 fail-closed）；临时规则含 2026-08-31 国瓷材料严格跌破 67.22 元与 2026-08-31～09-02 中科飞测严格跌破前 5 个已收盘开放日的前复权 MA5，均线证据不完整时 fail-closed；横截面规则在 `09:30<=quote_time<10:00` 扫描最新价达到正式涨停价且累计成交额 `>=100亿元` 的 A 股，同股当日只推一次，覆盖板块/ST以及沪深前五开放日、北交所首日无涨跌幅限制口径；部分行情不得伪装完整空池。历史临时规则与下线规则保持既有语义；两类状态均 pending 先落盘、失败同日重试、跨日过期，runtime 切换 guard 同时保护；不写 SQLite、计划层、持仓或关注池 |
| `market-tasks` | `python main.py intraday-summary run [--dry-run\|--no-push] [--json]` | 全市场盘中半小时扫描：09:30/13:00 建基线，10:00/10:30/11:00/11:30/13:30/14:00/14:30/15:00 用两点新浪实时快照差分，输出涨跌扩散、涨幅中位数、成交额增量、4 个宽基、申万二级强弱与个股波动并推钉钉；全市场≥4000 且覆盖≥95%、行情当日且≤10分钟陈旧，上一槽位缺失=`partial` 明示未计算。默认精简正文，本地 MD/HTML 保留折叠明细，钉钉短列表附个股波动上行、下行各五只。报告先原子落 `data/reports/intraday-summary/`，pending outbox 落 `data/runs/intraday-summary/state.json`，成功才记 sent；不写 SQLite/计划层/持仓/关注池 |
| `market-tasks`（`tail-scan` 内部依赖） | Provider capability `get_stock_concept_memberships(ts_codes)`（非 CLI） | 消费者为 `services.tail_scan.concept_context`（由 `scorer` 接线，`industry_logic` / `renderer` 消费）：按候选反查同花顺 `type=N` 当前快照，复用共享成员数 `<=300` 过滤。`stock_concept_names` / `stock_concept_total` / `stock_concept_status` / `stock_concept_source` / `stock_concept_snapshot_at` 表示过滤后的完整当前归属，仅供报告（最多 5 个 + 总数）和产业证据，不进粗分/PK；`concept_names` / `concept_status` / `in_hot_concept` 保持上一交易日资金流热命中兼容语义（先按 `company_num<=300` 过滤容器再补足 Top8，报告最多 2 个），仍只有 `in_hot_concept` 参与原粗分。归属当前快照不是历史 as-of；`source_failed` / `coverage_failed` / `member_failed` / `missing` 分别保留，不能把失败或覆盖不足写成确定未命中 |
| `market-tasks` | `python main.py ma-breakout daily [--date YYYY-MM-DD] [--windows 5,10] [--leader-lookback-days 60] [--top-n N] [--dry-run] [--no-push] [--json]` | 4日均线二波尾盘观察池：工作日 14:50 单次实时快照，且只允许上海当日 14:45～15:00 执行；先从 `leader_tracking` 取近 60 自然日人工确认历史龙头/最票宇宙（`trend_leader_pool` 不作默认来源），历史 9 个完成交易日取 `get_market_daily_quotes`，目标日用 `get_realtime_quotes` 的实时价和累计成交额合成临时 bar（新浪元→Tushare千元），再复用原 MA4 重新拐头 + 成交额 MA5/MA10 突破 + 快照时未涨停条件。实时行情日期必须为当日、最多陈旧10分钟；全批失败重试1次，缺票补取1次；全部不可判=`source_failed`，部分缺失/陈旧=`partial`。按累计成交额降序落 `data/reports/ma-breakout/YYYY-MM-DD.{md,json}` 并推钉钉，正文标 `[判断·实时快照]`、尚未收盘确认；`--no-push` 落盘不推，`--dry-run`/`--json` 不落不推；非当日/非时间窗/非交易日均跳过，不再回退上一交易日、不再运行21:35收盘版；不写交易计划/关注池/SQLite |
| `ingest-inspector` | `python main.py ingest run --stage --date` | 运行采集阶段任务，写 `ingest_runs` / `raw_interface_payloads` |
| `ingest-inspector` | `python main.py ingest run-interface --name --date` | 运行单接口采集，真实执行 provider 并记录失败 |
| `ingest-inspector` | `python main.py ingest list-interfaces` | 查看接口注册表 |
| `ingest-inspector` | `python main.py ingest inspect --date` | 查看采集状态、失败项与审计信息 |
| `ingest-inspector` | `python main.py ingest health --date --days` | 查看近 N 天采集健康摘要与稳定性状态 |
| `ingest-inspector` | `python main.py ingest retry` | 查看待重试分组摘要 |
| `ingest-inspector` | `python main.py ingest reconcile --stale-minutes` | 清理陈旧 running 采集记录 |
| `plan-workbench` | `python main.py plan draft --date` | 生成最小 `MarketObservation` + `TradeDraft` |
| `plan-workbench` | `python main.py plan draft --date --from-review --input-by` | 从已保存复盘生成 `review` observation 和次日 `TradeDraft` |
| `plan-workbench` | `python main.py plan show-draft --date/--draft-id` | 查看交易草稿 |
| `plan-workbench` | `python main.py plan confirm --date/--draft-id` | 确认交易计划并写入 `trade_plans` |
| `plan-workbench` | `python main.py plan diagnose --date/--plan-id` | 诊断交易计划并读取事实快照 |
| `plan-workbench` | `python main.py plan review --date/--plan-id` | 回写 `PlanReview` |
| `repo-maintenance-workflows` | `make check-scripts` | 运行脚本层检查，覆盖 skill 同步后的最小回归 |
| `repo-maintenance-workflows` | `python3 -m pytest scripts/tests/test_cli_smoke.py -v` | 快速验证 skills 依赖的 CLI 签名未漂移 |
| `repo-maintenance-workflows` | `make commands-doc` | 在确认索引需要更新且已获修改授权后，重新生成命令索引 |
| `repo-maintenance-workflows` | `make commands-check` | 只读校验命令索引与 Makefile 一致；应先于 `commands-doc` 执行 |
| `repo-maintenance-workflows` | `db backup --output PATH --input-by USER [--json]` | 用 SQLite backup API 生成 `0600` 完整快照及 SHA-256 回执；v40 生产迁移前必须先停写并执行 |
| `repo-maintenance-workflows` | `db migrate --require-backup PATH --input-by USER [--json]` | 仅在备份权限、版本及当前源库规范快照 SHA 全部一致时，原子激活/修复 teacher_notes v40 来源列与三组 partial unique 索引；普通 API/CLI 不会隐式跨越 v39→v40 |
| `daily-review` | `db add-calendar` | 手动录入投资日历事件（节假日/财经/财报等） |
| *(管理)* | `db init` | 初始化数据库 + 导入历史 YAML |
| *(管理)* | `db sync` | 重试 pending_writes 中的失败记录 |
| *(管理)* | `db reconcile` | 对账：YAML 与 DB 数据一致性比对 |

2026-09-20方盛制药监控续期：旧规则 `fangsheng-reach-11-11-20260903-16` 已到期并退出默认监控与真实测试入口，历史定义和状态保留供审计。新规则 `fangsheng-reach-11-11-20260921-1012` 从下一交易日2026-09-21重新计满10个交易日，至2026-10-12（首尾包含；9月21、22、23、24、28、29、30日及10月8、9、12日），不追补9月17、18日。仍监控新浪实时 `603998.SH >=11.11元`，等于触发；首次已命中提醒、同日持续命中去重、回落线下再触达提醒。10月13日起停止该规则取数与推送；使用独立规则标识，不修改旧命中记录，沿用盘中每3分钟及现有钉钉、日历、新鲜度守卫，其他监控不变。

`intraday-monitor` 临时规则补充：`medicilon-below-87-65-20260907-1006` 监控美迪西 `688202.SH <87.65元`，2026-09-07～10-06（含首尾，共30自然日）有效；新浪行情、等于不触发、首次已命中提醒、持续命中去重、恢复后重新跌破提醒，到期停止该票取数和推送。仍复用现有 `check` / `e2e-test` 入口，无新命令。

`intraday-monitor` 临时规则补充：`haoxiangni-breakout-11-24-20260909-22` 监控好想你 `002582.SZ >11.24元`、`pinwo-foods-breakout-25-89-20260909-22` 监控品渥食品 `300892.SZ >25.89元`、`liangpin-store-breakout-10-17-20260909-22` 监控良品铺子 `603719.SH >10.17元`；三条均在 2026-09-09～09-22（含首尾，14自然日）有效，新浪行情、严格突破且等于不触发、首次已命中提醒、持续命中去重、回落后重新突破提醒，到期停止对应票取数和推送。调度统一改为每 3 分钟，仍复用现有 `check` / `e2e-test` 入口，无新命令。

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

长春燃气均线附近监控：`changchun-gas-near-ma20-20260914-22`，新浪实时 `600333.SH` 价格进入动态前复权 MA20 的 ±1% 区间（含边界）时提醒。MA20=(前19个已收盘开放日的前复权收盘价之和+当日最新价)/20，历史数据按实时昨收锚定到当前价格坐标；同日缓存复用历史、每次最新价更新均线，样本日期或昨收锚变化重新取数，日历/日线/因子/实时行情缺证据 fail-closed。有效期为 2026-09-14～09-22 的7个交易日（14、15、16、17、18、21、22日），盘中每3分钟检查；首次已在区间内提醒、持续在区间内去重、离开后再次进入提醒，9月23日起停止此规则。复用现有 pending/sent 状态与钉钉，不写持仓、关注池或计划层。

长春燃气 MA5 重新站上监控：`changchun-gas-reclaim-ma5-20260914-22`，与上述 MA20 规则独立并存；动态前复权 MA5=(前4个已收盘开放日收盘价之和+当日最新价)/5，沿用相同复权锚与缺源守卫。仅同日观测从价格≤MA5转为价格>MA5时推钉钉，相等不触发；每天首次有效采样只建基线，已在线上或隔夜跳空站上不补报，持续在线上去重，回落至不高于均线后再上穿可重推。有效期2026-09-14～09-22（7个交易日），沿用盘中每3分钟检查，9月23日起停止。

福龙马临时突破监控：`fulongma-breakout-14-36-20260916-24`，新浪实时 `603686.SH >14.36元`（严格大于，等于不触发）；有效期2026-09-16～09-24首尾包含，共7个开放交易日（16、17、18、21、22、23、24日），9月25日起停止。沿用盘中每3分钟、首次已突破提醒、同日持续命中去重、回落至阈值或下方后再次突破提醒；复用原有日历/新鲜度守卫与钉钉，其他监控不变。 2026-09-16将阈值从14.15调整为14.36，使用新规则身份避免继承旧命中状态；旧规则退出默认监控，原有效期不延期。

2026-09-16：有研硅（688432.SH）旧46.14元监控已按用户要求下线，`youyan-silicon-breakout-46-14-20260916-30` 从 `DEFAULT_RULES` 移除，不再为该规则取数、告警或提供 `e2e-test` 选择。历史规则定义与状态仅供审计，监控能力与其他规则保留。

欣旺达7个交易日临时监控：`sunwoda-breakout-19-94-20260917-28`，新浪实时 `300207.SZ >19.94元`，严格大于、等于不触发。有效期2026-09-17～09-28首尾包含，共7个开放交易日（17、18、21、22、23、24、28日），周末与中秋休市不计入，9月29日起停止该规则取数与推送。沿用盘中每3分钟、首次已突破提醒、同日持续命中去重、回落至阈值或下方后再次突破提醒，复用日历/新鲜度守卫与钉钉；其他监控、历史状态不变，不写持仓、关注池或计划层。

双星新材一个月临时监控：`shuangxing-materials-breakout-12-98-20260917-1016`，新浪实时 `002585.SZ >12.98元`，严格大于、等于不触发。用户于9月16日收盘后新增，按下一交易日9月17日起至2026年10月16日（首尾包含，30自然日）有效，10月17日起停止该规则取数与推送；交易日盘中每3分钟检查，首次已突破提醒、同日持续命中去重、回落至阈值或下方后再次突破提醒。复用日历/新鲜度门禁、pending/sent状态和钉钉，福龙马14.36与有研硅旧46.14元规则下线状态不变，不写持仓、关注池或计划层。

## API 端点依赖表

当前 skills 直接引用的端点：

| Skill | API 端点 | 方法 | 说明 |
|-------|---------|------|------|
| `daily-review` / `sector-projection-analysis` | `/api/review/{date}/prefill` | GET | 拉取八步复盘预填充数据（含板块候选；返回 `emotion_leader` / `capacity_leader`，`lead_stock` 仅作兼容；v1.4+ 额外返回 `cognitions_by_step`：按八步聚合的 `status=active` 底层认知，每步最多 5 条；`review_signals.market.hithink_post_signals` 只读提供同花顺历史热股榜 Top30、游资龙虎榜聚合及 A 股异动归因摘要 `[来源陈述]`） |
| `daily-review` | `/api/review/{date}` | GET | 读取已保存的复盘内容 |
| `daily-review` | `/api/review/{date}` | PUT | 提交复盘主观判断；兼容摘要式 `facts` / `judgement` / `plan` / `holdings` 并轻量映射到页面可见字段 |
| `daily-review` / `plan-workbench` | `/api/review/{date}/to-draft` | POST | 将既有复盘事实/判断转成 `review` observation 与次日 `TradeDraft`；当前转换只消费 `step1_market` / `step2_sectors`，忽略 `step8_plan` 及 `key_factor / secondary_factors` 兼容镜像，三位一体 factor score / decision / evaluation / metrics 明确不复制进 draft |
| `daily-review` / `sector-projection-analysis` | `/api/review-factors/{date}/score` | POST | 执行双层影子评分；body 可含 `steps` / `no_llm` / `retry_of_run_id`，`input_by` 运行时必填（缺失、空值或仅空白返回 422），Web 显式传 `web`；`input_by` 不进入 cache key；结果落 append-only score run，每次请求另落 append-only request audit（含 cache hit）；不写 `TradeDraft` / `TradePlan` |
| `daily-review` | `/api/review-factors/{date}/evaluation` | GET | 只读生成严格 T+1 客观回验建议；query 可含 `source_date` / `score_run_id`，不写库 |
| `daily-review` | `/api/review-factors/{date}/evaluation` | PUT | 重新生成严格 T+1 建议并人工确认；body 含 `confirmed_outcome / input_by`，可选 `source_date / score_run_id / evaluation_note` |
| `daily-review` / `sector-projection-analysis` | `/api/review-factors/metrics?days=20` | GET | 查看最近 N 个有效交易日影子指标；`days` 取 1～250，默认 20 |
| `plan-workbench` | `/api/plans/drafts` | POST | 创建 `TradeDraft` |
| `plan-workbench` | `/api/plans/drafts/{draft_id}` | GET | 查看 `TradeDraft` |
| `plan-workbench` | `/api/plans/{draft_id}/confirm` | POST | 从草稿确认正式计划 |
| `plan-workbench` | `/api/plans/{plan_id}` | GET | 查看 `TradePlan` |
| `plan-workbench` | `/api/plans/{plan_id}/diagnostics` | GET | 查看计划诊断 |
| `plan-workbench` | `/api/plans/{plan_id}/review` | POST | 回写 `PlanReview` |
| `ingest-inspector` | `/api/ingest/interfaces` | GET | 查看接口注册表 |
| `ingest-inspector` | `/api/ingest/inspect` | GET | 查看某日采集状态摘要 |
| `ingest-inspector` | `/api/ingest/health` | GET | 查看近 N 天采集健康摘要 |
| `ingest-inspector` | `/api/ingest/runs` | GET | 查看某日采集运行记录 |
| `ingest-inspector` | `/api/ingest/errors` | GET | 查看某日采集错误记录 |
| `ingest-inspector` | `/api/ingest/run` | POST | 运行指定 stage 采集 |
| `ingest-inspector` | `/api/ingest/run-interface` | POST | 运行单接口采集 |
| `ingest-inspector` | `/api/ingest/retry` | GET | 查看待重试分组摘要 |
| `market-tasks` | `/api/backtest/strategies` | GET | 本地策略、版本、阶段、`signal_source` 和 `standard_scorecard` |
| `market-tasks` | `/api/backtest/runs` | GET/POST | 仅本机，查清单或以 input_by 与 job 创建实验，JSON 限 1 MiB，须核验本次新归档 |
| `market-tasks` | `/api/backtest/runs/{run_id}`、`/api/backtest/runs/{run_id}/report` | GET | 已核对清单与文件摘要的详情及本地报告 |
| `market-tasks` | `/api/backtest/scorecards`、`/api/backtest/scorecards/{score_id}`、`/api/backtest/scorecards/{score_id}/report` | GET | 仅本机，逐包核对摘要，返回成绩目录、逐日统计和环境对照报告，不开放写入或原始凭据 |
| `market-tasks` | `/api/backtest/compare` | GET | 比较日期范围、样本、来源、版本和撮合假设 |
| `market-tasks` | `/api/regulatory-monitor?date=YYYY-MM-DD` | GET | 保留的监管异动兼容查询接口，读取旧结构数据 |
| `market-tasks` | `/api/regulatory-monitor/overview?date=YYYY-MM-DD` | GET | 读取盘后派生的 `regulatory_anomaly_overview` 总览；返回来源状态及分层的 `[事实]` / `[计算]` 数据，不触发采集或写入 |
| `market-tasks` | `/api/market/sector-labels/{date}` | GET | 只读申万二级每日趋势标签：`close>MA144/MA233` 半年线/年线上 `[事实]` + 最近10个交易快照日内价量同日双创此前20个交易快照日新高的共振 `[判断]`，含最近事件事实证据与数据不足三态；可信目标日 as-of 宇宙优先，遗留或元数据不可信时继承最近可信宇宙、全程无可信时按窗口内历史观察并集保守兜底；部分缺 L2 为 `status=partial`，全缺为 `status=missing_l2`，均保留缺失项并置 `null`；SQLite `mode=ro`，请求期不迁移、不触发采集或写入 |
| `knowledge-to-plan` | `/api/knowledge/assets` | POST | 新增资料资产（禁止 `teacher_note` / `course_note`，422） |
| `knowledge-to-plan` | `/api/knowledge/assets` | GET | 列出资料资产（limit/offset；asset_type 仅 news_note/manual_note；keyword/created_*） |
| `knowledge-to-plan` | `/api/knowledge/assets/{asset_id}` | DELETE | 删除资料资产 |
| `knowledge-to-plan` | `/api/knowledge/assets/{asset_id}/draft` | POST | 从资料生成 observation/draft（遗留 `teacher_note` 行 422，走 teacher-notes draft） |
| `knowledge-to-plan` | `/api/knowledge/teacher-notes/{note_id}/draft` | POST | 从老师笔记生成 observation/draft |
| `knowledge-to-plan` | `/api/teacher-notes` | GET/POST | 资料工作台老师观点列表与录入 |
| `cognition-evolution` | `/api/cognition/cognitions` | GET | 只读列出交易认知（`category` / `status` / `conflict_group` / `keyword` 过滤） |
| `cognition-evolution` | `/api/cognition/cognitions/{id}` | GET | 只读单条认知详情（JSON 字段已 parse） |
| `cognition-evolution` | `/api/cognition/instances` | GET | 只读列出认知实例（`cognition_id` / `outcome` / `teacher_id` / `date_from/to` 过滤；结构化观点/因子/假设/反馈 JSON 已 parse） |
| `cognition-evolution` | `/api/cognition/reviews` | GET | 只读列出周期复盘 |
| `cognition-evolution` | `/api/cognition/reviews/{id}` | GET | 只读复盘详情（聚合 JSON 已 parse） |

## Skill 参考附录（非 CLI/API）

| Skill | 路径 | 说明 |
|-------|------|------|
| `daily-review` | [daily-review/references/eight-step-prompt-templates.md](daily-review/references/eight-step-prompt-templates.md) | 八步复盘分步提问话术模板（配合 SKILL 速查） |
| `daily-review` | [daily-review/references/index-analysis.md](daily-review/references/index-analysis.md) | ①各大指数趋势、日线MACD、5日量价与同指数60分钟对照；原MA表保留，正文摘要/明细折叠，反向修复、解除条件与缺口必查，Agent流程要求而非自动硬门 |
| `daily-review` | [daily-review/references/multi-agent-review.md](daily-review/references/multi-agent-review.md) | 9 路完整采集、精简正文、Claim 唯一归属；①大势优先读取盘后归档，固定保留跨资产五类与 USD/CNY 在岸即期/1Y C-Swap，自动附事实日布伦特 CFD、DXY、XAU/USD 三项盘后参考报价，沿用 WTI/COMEX 黄金期货证据，组装器按来源日汇总最近 8～15 个同日外汇点并自动画静态 SVG 双图；③自动读取同日 emotion-leader JSON，并以严格 T-1 固定注入“阶段结论—止跌信号—新周期确认—代表个股—数据状态”五段情绪变化卡，同时折叠断板逐股 T-2/T-1/T 反馈；④固定自动展示非 ST 10/20/30cm 涨停宽度、首板/连板延续、北交所最近最多 5 份可用归档、同日 `<=10` 元低价股总体及 `<=5` 元/`5～10` 元分档赚钱效应，以及严重异动 T+1/3/5/10 已实现反馈，同时展示与③硬对账的断板赚钱效应聚合，完整 `ok` 样本可进入 `style_regime`，partial/source_failed 不计分；⑥从同一 JSON 自动注入近 20 个开放日打开连板高度的 `[事实]` 与对应启动日节点候选 `[判断]`，证据不足 fail-closed；另含容量/板块矩阵/申万二级半年线-年线-近期价量共振标签/滚动新高/事件窗硬门，以及 ETF 净申赎估算额、核心宽基互斥归属、A500/A50/中证500 边界与拆分标准化对账；当前正式 HTML 固定为 7 chunks / 15 anchors，不再生成仓位环境段和独立次日推演段，保留 ⑧次日计划与数据缺口；另含折叠证据与 HTML 预算/拒绝生成契约 |
| `cognition-evolution` | [cognition-evolution/references/cognition-candidate-rules.md](cognition-evolution/references/cognition-candidate-rules.md) | 强候选最小标准、不建议落库条件、refine 默认动作与自检清单 |
| `repo-maintenance-workflows` | [repo-maintenance-workflows/references/maintenance-checklist.md](repo-maintenance-workflows/references/maintenance-checklist.md) | 只读诊断、Review、跨入口对齐、每日巡检、同步与验证检查清单 |
| `repo-maintenance-workflows` | [repo-maintenance-workflows/references/teacher-notes-v40-migration.md](repo-maintenance-workflows/references/teacher-notes-v40-migration.md) | teacher_notes v40 停写、0600 备份、SHA 绑定与显式迁移门禁 |
| `sector-projection-analysis` | [sector-projection-analysis/references/methodology.md](sector-projection-analysis/references/methodology.md) | 《0524板块推演术》提炼后的板块推演方法论 |
| `repo-maintenance-workflows` | [repo-maintenance-workflows/references/maintenance-checklist.md](repo-maintenance-workflows/references/maintenance-checklist.md) | 只读诊断、Review、跨入口对齐、每日巡检、同步与验证检查清单 |
| `repo-maintenance-workflows` | [repo-maintenance-workflows/references/teacher-notes-v40-migration.md](repo-maintenance-workflows/references/teacher-notes-v40-migration.md) | teacher_notes v40 停写、0600 备份、SHA 绑定与显式迁移门禁 |
| `market-tasks` | [market-tasks/references/base-market-runs.md](market-tasks/references/base-market-runs.md) | 基础盘前/盘后副作用、历史补跑风险与 legacy schedule 查重边界 |
| `market-tasks` | [market-tasks/references/ingestion-and-feeds.md](market-tasks/references/ingestion-and-feeds.md) | 公众号白名单、行业推荐与相关推送契约 |
| `market-tasks` | [market-tasks/references/market-observability.md](market-tasks/references/market-observability.md) | 市场统计、历史新高、相关性、择时与两融联动契约 |
| `market-tasks` | [market-tasks/references/stock-scanners.md](market-tasks/references/stock-scanners.md) | 股票扫描、观察池与候选确认契约 |
| `market-tasks` | [market-tasks/references/research-and-digests.md](market-tasks/references/research-and-digests.md) | 研报、业绩与认知摘要契约 |
| `review-and-plan` | [review-and-plan/references/review-template-rules.md](review-and-plan/references/review-template-rules.md) | 盘后短线复盘 15 条永久规则（含防拥挤高结构化排版、大白话术语、双线异动与核验口径）；配套只读采集 `collect_review_plan.py`、静态校验 `lint_review_doc.py`、确认录入后 Drive 备份脚本 `sync_review_gdrive.py`（核验未共享私有目录与零账户 ID，原地同步 `YYYY-MM-DD.md` 与 `index.html`，配合 Notion MCP 同步零账本手机端次日观察锚数据库）及 Google Calendar 时间锚幂等同步脚本 `sync_review_gcalendar.py`（硬拦截共享日历与零账本金额，按 `[ts-anchor:...]` 同步 09:10 Notion 入口、未来高优事件、出监与停牌截止日） |
| `review-and-plan` | [review-and-plan/references/premarket-plan-rules.md](review-and-plan/references/premarket-plan-rules.md) | 盘前完整预案 6 大板块模板、盯盘作战手册排版与持仓对齐规范 |
| `review-and-plan` | [review-and-plan/references/html-dashboard-rules.md](review-and-plan/references/html-dashboard-rules.md) | 交互式 HTML 作战看板必填清单（首页置顶节点/当日最票/跨日情绪核心 + 5–8 大核心主线近 7 日方向追踪）与浏览器预览规范 |

`repo-maintenance-workflows` 不绑定固定业务 API；入口保留授权边界、执行与验证要求，诊断/Review/对齐/巡检细节按需读取维护检查清单，并按 `.agents/rules/skills-sync.md` 核对索引与受影响文档。

Raindrop 的 `instrument-agent` 和 `setup-agent-replay` 仅保留在用户级 `~/.agents/skills/`。新机器按需运行 `raindrop setup --global`。在仓库内运行 `raindrop setup --local` 会重新生成这两个重复入口。仓库的链路追踪和 Workshop MCP 由 `Makefile`、`.mcp.json` 和运行时代码维护，不依赖项目内的安装向导。

## 常用 API 总览（按需）

### 复盘（`routes/review.py`，前缀 `/api/review`）

| 方法 | 路径 | 说明 |
|------|------|------|
| GET | `/api/review/{date}` ★ | 读取指定日期复盘（含 exists 标志） |
| GET | `/api/review/{date}/prefill` ★ | 预填充数据（行情+笔记+持仓+日历+ v1.4+ `cognitions_by_step` + `review_signals.market.hithink_post_signals` 同花顺只读增量摘要） |
| PUT | `/api/review/{date}` ★ | 保存/更新复盘主观判断；保存时轻量标准化常见摘要字段到 Web 表单可见字段；`step5_leaders` 的展示内代码若含非法后缀或与显式 `stock_code` 冲突，返回 422 并原子回滚复盘与 tracking 写入；若含 `step8_plan.factor_decision`，在同一写事务内用本次第 1～6 步与当前预填校验 score run 证据摘要，输入变化返回 422、要求重跑评分；未提交新决定但当前证据已变化时自动清除旧决定及兼容镜像；不进入 `TradeDraft` |
| POST | `/api/review/{date}/to-draft` ★ | 将已保存复盘转换为 `review` observation / `TradeDraft`；只消费第 1、2 步，不复制第 8 步 factor decision 或兼容镜像 |

### 复盘因子评分（`routes/review_factors.py`，前缀 `/api/review-factors`）

| 方法 | 路径 | 说明 |
|------|------|------|
| POST | `/api/review-factors/{date}/score` ★ | 双层影子评分；body=`steps? / no_llm? / retry_of_run_id? / input_by`，`input_by` 运行时必填（缺失、空值或仅空白返回 422），Web 显式传 `web`；`input_by` 不进入 cache key，同 key 默认复用，显式 retry 建 append-only 子 run |
| GET | `/api/review-factors/{date}/evaluation` ★ | 只读生成严格 T+1 建议；query=`source_date? / score_run_id?` |
| PUT | `/api/review-factors/{date}/evaluation` ★ | 人工确认 T+1 结果；body=`confirmed_outcome / input_by` + 可选来源日、run、备注 |
| GET | `/api/review-factors/metrics` ★ | 影子期汇总，`days` 默认 20、范围 1～250；缺数/不适用与表现样本分开 |

### 老师观点（`routes/crud.py`）

| 方法 | 路径 | 说明 |
|------|------|------|
| GET | `/api/teachers` | 列出所有老师 |
| GET | `/api/teacher-notes` | 查询笔记列表（keyword/teacher/from/to；limit 默认 200、最大 500；offset 分页）。**列表为减负不返回 `raw_content` 全文**，仅给 `has_raw_content` 布尔 + `raw_content_preview`（前 200 字）；需全文走详情端点 |
| GET | `/api/teacher-notes/{note_id}` | 读取单条笔记（含 `raw_content` 全文） |
| POST | `/api/teacher-notes` | 新建笔记（含 teacher_name 自动创建老师）；自动来源须传完整六字段 provenance bundle、原文与 `input_by`，按文章 ID / URL / 内容 fallback 幂等返回已有 ID；可选 `sync_watchlist_from_mentions: true` 同步关注池（默认不同步，派生关注项继承同一 `input_by`） |
| PUT | `/api/teacher-notes/{note_id}` | 更新笔记 |
| DELETE | `/api/teacher-notes/{note_id}` | 删除笔记 |

### 持仓池（`routes/crud.py`）

| 方法 | 路径 | 说明 |
|------|------|------|
| GET | `/api/holdings` | 列出持仓（?status=active/closed/all） |
| GET | `/api/holdings/{hid}` | 读取单条持仓 |
| POST | `/api/holdings` | 新建/更新持仓（upsert；`input_by` 缺省 `web`） |
| PUT | `/api/holdings/{hid}` | 更新持仓字段（`input_by` 缺省 `web`；**禁改 `status`**——含 `status` 返回 422；closed 行不可变返回 409） |
| DELETE | `/api/holdings/{hid}` | **soft close**：置 `status='closed'` 保留行与 `input_by` 审计，不物理删除；重新开仓走 POST 新行 |

### 关注池（`routes/crud.py`）

| 方法 | 路径 | 说明 |
|------|------|------|
| GET | `/api/watchlist` | 列出关注池（?tier=&status=watching） |
| GET | `/api/watchlist/{wid}` | 读取单条关注标的 |
| POST | `/api/watchlist` | 添加到关注池 |
| PUT | `/api/watchlist/{wid}` | 更新关注标的（层级/状态/备注） |
| DELETE | `/api/watchlist/{wid}` | 删除关注标的 |

### 黑名单（`routes/crud.py`）

| 方法 | 路径 | 说明 |
|------|------|------|
| GET | `/api/blacklist` | 列出黑名单 |
| POST | `/api/blacklist` | 加入黑名单 |
| DELETE | `/api/blacklist/{bid}` | 从黑名单移除 |

### 行业信息（`routes/crud.py`）

| 方法 | 路径 | 说明 |
|------|------|------|
| GET | `/api/industry` | 列出行业信息（?keyword= 触发全文搜索） |
| POST | `/api/industry` | 新建行业信息 |
| PUT | `/api/industry/{iid}` | 更新行业信息 |
| DELETE | `/api/industry/{iid}` | 删除行业信息 |

### 宏观信息（`routes/crud.py`）

| 方法 | 路径 | 说明 |
|------|------|------|
| GET | `/api/macro` | 列出宏观信息（?keyword= 触发全文搜索） |
| POST | `/api/macro` | 新建宏观信息 |
| PUT | `/api/macro/{mid}` | 更新宏观信息 |
| DELETE | `/api/macro/{mid}` | 删除宏观信息 |

### 投资日历（`routes/crud.py`）

| 方法 | 路径 | 说明 |
|------|------|------|
| GET | `/api/calendar` | 最近 100 条日历事件 |
| GET | `/api/calendar/range` | 按日期区间查询（?from=&to=&impact=&category=） |
| POST | `/api/calendar` | 新建日历事件 |
| PUT | `/api/calendar/{cid}` | 更新日历事件 |
| DELETE | `/api/calendar/{cid}` | 删除日历事件 |

### 交易记录（`routes/crud.py`）

| 方法 | 路径 | 说明 |
|------|------|------|
| GET | `/api/trades` | 查询交易记录（?from=&to=&stock_code=） |
| GET | `/api/trades/{tid}` | 读取单条交易 |
| POST | `/api/trades` | 新建交易记录 |
| PUT | `/api/trades/{tid}` | 更新交易记录 |
| DELETE | `/api/trades/{tid}` | 删除交易记录 |

### 行情（`routes/crud.py`）

| 方法 | 路径 | 说明 |
|------|------|------|
| GET | `/api/market/history` | 截至 `to_date` 的最近 N 日行情摘要（`days`，默认最新，省略 raw_data） |
| GET | `/api/market/concentration/history` | 成交额 Top20 板块集中度趋势（`days`、可选 `to_date`，截至所选日的最近 N 日 CR3/头部成交额/占两市/板块占比序列 + 最新日连续在榜/异动快照，供盘面概览图表） |
| GET | `/api/market/sector-gain-ranking/{date}` | 成交额前50 区间涨幅排名（读 `daily_volume_concentration.gain_universe` → `rankings`=申万二级板块榜 + `concept_rankings`=同花顺概念题材榜[多标签]，5/10/20 日三档，组按组内涨幅最大个股降序/平手比次大，全客观区间涨幅守红线不出价位目标；无记录/旧记录返三档空列表；供八步复盘「2.板块」步骤双维度展示） |
| GET | `/api/market/sector-labels/{date}` | 申万二级每日趋势标签（读取 `sector_crowding_daily` 现算、不落派生值）：半年线/年线上=`close>MA144/MA233` `[事实]`；近期价量共振=最近10个交易快照日内 close 与 amount 同日严格突破此前20个交易快照日高点 `[判断]`，返回最近事件证据与 `true/false/null` 三态；可信目标日 as-of 宇宙优先，遗留或元数据不可信时继承最近可信宇宙、全程无可信时按窗口内历史观察并集保守兜底；部分缺 L2 为 `status=partial`，全缺为 `status=missing_l2`，均保留缺失项并置 `null`；SQLite `mode=ro` 且请求期不迁移，供八步复盘「2.板块」五档筛选展示 |
| GET | `/api/market/timing/{date}` | 大盘择时观察某交易日（读 `market_timing_signal`：6 指数斐波那契变盘点 + 底分型状态 + 市场上下文[共振数/成交额地量分位/涨跌家数/跌停]，全 [判断]；无数据 `available:false`，供盘面概览 MarketTimingPanel） |
| GET | `/api/market/margin-index-correlation/{date}` | 两融余额与指数联动性某交易日（读 `margin_index_correlation_daily` 经 `web_payload.build_daily_payload`：背离预警/余额水位+趋势/领先滞后/同步相关四维，全 [判断] 守红线；无记录 `available:false`，供八步复盘「1.大盘」MarginIndexCorrelation 组件渲染） |
| GET | `/api/market/timing/history` | 大盘择时市场级序列（`?days=&to_date=`，按日去重的共振指数数 + 成交额近20日地量分位升序序列，供盘面概览趋势图；`to_date` 给定时只取该日及之前，复盘历史日期不带出未来数据[前瞻偏差]） |
| GET | `/api/market/research-coverage` | 区间研报覆盖排行（`days`、`limit`、可选 `to_date`，合并截至所选日最近 N 日篇数排行 `items`（仅 `stock_code/stock_name/report_count`，**per-stock 不含行业**）+ 按申万一级行业汇总 `industry`：`[{industry, stock_count, report_count}]`，缺成分降级未分类；行业统计只看 `industry` 字段） |
| GET | `/api/market/{date}` | 读取指定日期全市场行情摘要（扁平列 + 部分从 raw_data 展开） |
| GET | `/api/post-market/{date}` | 盘后信封，保留 T+1 来源日与观察日。可选 `as_of` 截断三项次日反馈；旧库缺块时只读核对同版归档 |

### 计划与资料（`routes/planning.py`）

| 方法 | 路径 | 说明 |
|------|------|------|
| POST | `/api/knowledge/assets` ★ | 新建资料资产（禁止 `teacher_note` / `course_note`） |
| GET | `/api/knowledge/assets` ★ | 列出资料资产（asset_type 仅 news_note/manual_note） |
| DELETE | `/api/knowledge/assets/{asset_id}` ★ | 删除资料资产 |
| POST | `/api/knowledge/assets/{asset_id}/draft` ★ | 从资料资产生成 observation / draft（遗留 `teacher_note` 不可用） |
| POST | `/api/knowledge/teacher-notes/{note_id}/draft` ★ | 从老师笔记生成 observation / draft |
| POST | `/api/plans/drafts` ★ | 创建 `TradeDraft` |
| GET | `/api/plans/drafts/{draft_id}` ★ | 查看 `TradeDraft` |
| POST | `/api/plans/{draft_id}/confirm` ★ | 从 draft 确认正式计划 |
| GET | `/api/plans/{plan_id}` ★ | 查看 `TradePlan` |
| GET | `/api/plans/{plan_id}/diagnostics` ★ | 查看计划诊断 |
| POST | `/api/plans/{plan_id}/review` ★ | 回写 `PlanReview` |

### 采集底座（`routes/ingest.py`）

| 方法 | 路径 | 说明 |
|------|------|------|
| GET | `/api/ingest/interfaces` ★ | 查看接口注册表 |
| GET | `/api/ingest/inspect` ★ | 查看某日采集状态摘要 |
| GET | `/api/ingest/runs` ★ | 查看某日采集运行记录 |
| GET | `/api/ingest/errors` ★ | 查看某日采集错误记录 |
| POST | `/api/ingest/run` ★ | 运行指定 stage 采集 |
| POST | `/api/ingest/run-interface` ★ | 运行单接口采集 |
| GET | `/api/ingest/retry` ★ | 查看待重试分组摘要 |

### 交易认知（`routes/cognition.py`，前缀 `/api/cognition`）

| 方法 | 路径 | 说明 |
|------|------|------|
| GET | `/api/cognition/cognitions` ★ | 列出 `trading_cognitions`（过滤：category/sub_category/status/evidence_level/conflict_group/keyword；limit 默认 100、offset 分页） |
| GET | `/api/cognition/cognitions/{id}` ★ | 单条认知（JSON 字段已 parse 成数组/对象） |
| GET | `/api/cognition/instances` ★ | 列出 `cognition_instances`（过滤：cognition_id/outcome/teacher_id/source_type/date_from/date_to；分页） |
| GET | `/api/cognition/reviews` ★ | 列出 `periodic_reviews`（过滤：period_type/review_scope/status/date_from/date_to；分页） |
| GET | `/api/cognition/reviews/{id}` ★ | 单条周期复盘（聚合 JSON 已 parse） |

### 搜索与分析（`routes/search.py`）

| 方法 | 路径 | 说明 |
|------|------|------|
| GET | `/api/search/unified` | 跨表全文搜索（?q=&types=&from=&to=） |
| GET | `/api/search/export` | 搜索结果导出为 Markdown（同参数，返回纯文本） |
| GET | `/api/teachers/{teacher_id}/timeline` | 指定老师的笔记时间线 |
| GET | `/api/stock/{code}/mentions` | 个股被提及记录（跨笔记/行业/宏观） |
| GET | `/api/style-factors/series` | 风格因子时序数据（?metrics=&from=&to=） |

### 月线监控状态语义补充

`monthly-pattern monitor` 的完成月种子使用 AND 三态短路：结构损坏、非法 close、月份缺口仍优先 `blocked`；`price_shape_valid=False` 只表示对应月内形态未知。任一其他可信硬门已明确失败时归 `not_matched` 并计 `shape_short_circuited_not_matched`，只有没有已知失败且最终结论仍依赖未知形态时才计 `blocked_price_shape`；该重分类不得扩大 `matched` 种子集合。

## 自动化检查

`scripts/tests/test_cli_smoke.py` 会验证上表中所有 **`db` 子命令**（`ALL_SKILL_COMMANDS`）与 `main.py` 顶层架构命令（`ARCHITECTURE_COMMANDS`：`pre` / `post` / `schedule` / `review factor-*` / `ingest` / `plan` / `knowledge` / `executions` / `recommend` / `volume-watch` / `new-high` / `sector-correlation` / `sector-crowding` / `market-timing` / `margin-index-correlation` / `research-digest` / `earnings-digest` / `cognition-digest` / `trend-leader` / `monthly-pattern` / `string-yang` / `pattern-scan` / `daily-leaders` / `board-break` / `emotion-leader` / `ma-breakout` / `tail-scan` / `intraday-monitor` / `intraday-summary` / `wechat-teacher-feed` / `macro-flash` / `morning-brief`）的 argparse 签名（不启动子进程、不连库）。Makefile 对显式盘前/盘后 `DATE` 的传递另由 `test_makefile_market_targets.py` 验证。

每次 `pytest scripts/tests/test_cli_smoke.py` 都会同步检查：
- 依赖表所列 `db` 子命令名未被重命名
- 必需参数未被删除或改名
- choices 集合未缩减

## 变更流程

1. 修改 `cli.py` 或 API routes 时，同步更新此 INDEX.md
2. 优先运行 `make check-scripts`；若仅需检查 CLI 签名，可运行 `python3 -m pytest scripts/tests/test_cli_smoke.py -v`
3. 若命令参数有不向后兼容的变更，更新对应 SKILL.md 中的示例
4. 修改 `scripts/main.py` 新增/调整顶层命令（`pre` / `post` / `schedule` / `review factor-*` / `ingest` / `plan` / `knowledge` / `executions` / `recommend` / `volume-watch` / `new-high` / `sector-correlation` / `sector-crowding` / `market-timing` / `margin-index-correlation` / `*-digest` / `trend-leader` / `monthly-pattern` / `string-yang` / `pattern-scan` / `daily-leaders` / `board-break` / `emotion-leader` / `ma-breakout` / `tail-scan` / `intraday-monitor` / `macro-flash` / `morning-brief` 等）时，须在 `test_cli_smoke.py` 的 `ARCHITECTURE_COMMANDS` 加参数化用例，并同步更新相关 SKILL.md 与 AGENTS.md（见 `.agents/rules/skills-sync.md` §2.1）


- 历史天量：`python3 scripts/main.py volume-record daily --date YYYY-MM-DD --input-by USER [--metric both|volume|amount] [--no-push] [--dry-run] [--json]`，默认成交量/成交额分别核验上市以来严格新高，随20:00盘后既有调度归档并推钉钉；简洁名单、倍数与双创结果，一句缺口提示，详细诊断留本地。`volume-record push --date YYYY-MM-DD --input-by USER`只补发归档、相同内容去重。完整契约见`.agents/skills/market-tasks/SKILL.md`历史天量章节；只写`data/reports/volume-record/`报告/基线/回执，不写业务库或池计划。


2026-09-23：发布板块增量归因、趋势放量回踩及每日复盘HTML集成。沿用20:00盘后与21:30趋势扫描，新增按日 review.json 并绑定同日Markdown；②板块/⑤龙头由正式组装器消费，缺失与失败明确进入ops，不新增调度。说明见 docs/sector-increment-and-trend-evidence.md。

2026-10-29 七天横盘不创新低故障修复：Tushare 镜像客户端固定向根地址按请求体接口名路由，兼容 SDK 1.4.25 追加接口路径的变化；HTTP/协议错误不得降成空表，初始化须返回有效目标日历。证券宇宙、日线和复权接口失败保留来源错误（隐藏上游账户链接），不再被 `rows:0` 覆盖；真实空结果仍接受原数量/覆盖硬门。手工补跑使用 `no-new-low daily --date YYYY-MM-DD --no-push --input-by USER`，定时入口请求者默认 `launchd`，报告记录 `input_by`。

发布审查补充：日历窗口逐自然日核验完整性；行情与复权代码在数值过滤前独立查重；模型返回非法 winner 类型按无效对局处理，不得打断报告归档。

## 2026-10-30 复盘图形与逐股名单

正式 HTML 组装器内嵌16类本地图形及可选的3张当日摘要配图；没有图片时正常生成。行业/热门题材五日涨停热力图、板块内部涨跌、封板时刻、梯队去向与滚动新高名单均保留股票名称和代码及来源口径。身份来源通过 `visual_identity_sources_<日期>.json` 与正式新高 manifest 逐项重算核验；来源缺失/失败、未收录、真实0分开展示。题材原榜计数不由部分名单重算：同日成员仅 `is_new=Y` 确认，N排除、缺失状态单列关联线索；涨停原因标签匹配保留原文与规则，不能称完整成员。图形服务只读，无业务写入或推送。详见 [图形规范](daily-review/references/html-report-template/visuals.md)。

2026-11-01：`volume-watch daily` 必须显式提供非空 `--input-by`；Make 入口默认 USER，既有21:00 runner 固定 launchd。请求者及开始/采集完成时间写入 `source_json.audit` 与 `capacity_trend.audit`；刷新回退保留旧证据审计，本次尝试审计在 `latest_attempt.audit`。手动补采使用 `--no-push`。

2026-11-01 昨日涨停股次日反馈：既有盘后任务新增 raw_data.strong_stock_feedback，严格上一开放日名单，复权高点触及/开收盘/收阴独立统计；行情与前高覆盖分开，缺源不补零。随原信封落库；正式复盘③情绪只读同日块，不改断板统计/评分/池/计划。见 docs/strong-stock-feedback.md。

2026-11-02 强势股反馈历史分组：来源日首板/连板与常规10/20/30cm独立分组，未知单列；只读完整SSE日历锁定近5/10/20日，complete/empty按股票日合并，缺日不凑窗、不补零。日报摘要与正式复盘20日明细/图表共享口径，历史不补采不补写。见 docs/strong-stock-feedback.md。

2026-11-05 已停用板块核心联动展示，历史分析器与归档来源核验保留。新复盘 HTML 和盘后报告均不再生成该模块。见 `docs/sector-core-linkage.md`。

2026-11-02平均股价临近26元监控：`avg-price-near-26-20261102-27` 使用通达信独立身份 `880003.TDX`，固定26元±1%（25.74～26.26元，含边界），不是均线或同花顺全A；有效期2026-11-02～11-27首尾包含，共20个开放日，11月28日起停用。沿用盘中每3分钟、首次已在区间内提醒、持续在区间内去重、离开后再进入可重推及钉钉。`TdxProvider.get_realtime_quotes` 仅接受该身份，显式请求 `get_index_bars(8,1,'880003',0,2)`，验证两根升序唯一、交易时段原始日期时间及有限正数OHLC；采用最新1分钟K线close而非逐笔价，pytdx已还原价格、不再缩放，不将分钟量额冒充当日累计量额，不伪造昨收或以抓取时间代替行情时间。保留原日/周线能力与有限节点fallback；服务仍严格执行当日/10分钟新鲜度与未来时间守卫，缺源为source_failed（其他来源正常时partial）、不产生该规则基线或告警，不把失败解释为未临近。不改现有其他规则与两份状态账本，不写业务库、持仓、关注池或计划，不发送真实测试消息；模拟测试不代表真实源或钉钉送达已验证。

平均股价发布审查补充：分钟节点验收与监控服务共享 `utils.realtime_quote` 的同一当日/10分钟/未来2分钟策略；陈旧或超前首节点必须关闭并继续尝试后续节点，全部失败不出快照。盘中单socket操作超时不超过1秒、节点尝试软预算5秒（已在途握手可能略跨预算，不是强制杀进程硬期限），日/周线原策略不变；统一入口先跑10:00即关闭的横截面扫描，避免新增慢源吞掉09:59补扫。原`guards`导出保持兼容；未取得真实分钟回包前，不猜测09:30/09:31或午休开盘标签并增加相邻分钟硬门，该契约风险与真实源/推送验收仍须如实说明。

2026-11-02收盘后新增安图生物（603658.SH）临近五周均线监控：`antu-bio-near-weekly-ma5-20261103-30`，有效期2026-11-03～11-30首尾包含，下一开放日起计满20个交易日，12月1日起停用。`threshold_mode=intraday_ma`扩展`threshold_period=week`（旧规则默认day不变）：动态五周均线=(前4个已完成交易周的前复权收盘价+本周最新价)/5，价格进入均线±1%（含边界）时推钉钉，盘中每3分钟，首次已在区间内提醒、持续在区间内去重、离开后再进入可重推。`weekly_history_dates`只读完整SSE日历按ISO周锁定周内最后开放日，节假日短周不写死周五、整周休市跳过、本周不冒充完成周；日线及因子从最早样本周起覆盖至严格上一开放日，100%日期对齐后统一前复权，并以实时昨收锚定当前价格坐标，不把周五价误当周中昨收。周末样本同周可缓存但跨日/跨周/昨收锚变化须重验，最新价每次刷新均线；日历/历史价/因子/实时行情缺失或陈旧均fail-closed，不用未复权或残缺样本硬算。仅新增该规则与通用周取样能力，保留其他规则、日均线语义和两份历史账本，不写业务库、持仓、关注池或计划，不发送真实测试消息。

2026-11-02收盘后新增通达信研究行业银行（881385.TDX）跌破五周均线监控：`bank-below-weekly-ma5-20261103-16`，下一开放日2026-11-03至11-16首尾包含，共10个交易日，11月17日起停用。盘中每3分钟检查，最新1分钟K线close严格低于动态五周均线时推钉钉，等于不触发；首次新鲜行情已在线下提醒、当日持续在线下去重、恢复后再跌破可重推；下一交易日首次新鲜行情仍在线下可再次提醒。均线=(前4个已完成ISO交易周最后开放日的指数收盘点位+本周最新分钟价)/5，复用完整SSE日历及跨日/周刷新；`threshold_history_mode=index`只取同一指数日线，不调用股票复权因子、不按昨收重缩放、不替换为同花顺881155、通达信880471或申万801780。旧规则默认stock_qfq不变，告警注明指数原始点位。TdxProvider白名单新增881385.TDX分钟及日线，支持与880003.TDX同批请求、单指数失败隔离；分钟保留原始行情时间、同日/10分钟/未来2分钟守卫，800根日线深度与完整目标区间校验，银行日线采用与分钟相同的5秒节点软预算和单socket最多1秒超时（在途操作非硬期限）。缺源/缺周末样本/陈旧行情fail-closed，不报未跌破或成功，不写业务库/持仓/关注池/计划，保留两份正式状态账本。真实只读取数与计算核对不代表盘中钉钉端到端送达验证。

- 2026-11-02：emotion-leader既有日报附加一波延续／二波重启证据卡；复用前复权行情，5日板块容量只读背景，独立状态、保留人工定性。正式复盘③同日来源签名核验，不改变原标签/选股/计划，无新增CLI/API。见 `docs/wave-evidence.md`。
- 2026-11-02：既有post附加每日≥5%／≤-5%广度事实，原信封双写，全市场/申万二级及5/10/20开放日历史；正式复盘②和波段证据卡同源展示。没有新增CLI/API或调度，缺源不补0。见 `docs/market-strength.md`。

- 2026-11-03：daily-review 精简图表与老师分组摘要同步；原文/详细统计折叠，板块10/20/30cm分列，连续跌停固定保留，首次/最后封板时间轴取消；默认仅本地HTML，取消默认Sites发布。

2026-11-03收盘后新增泛亚微透（688386.SH）临近46.56元监控：`fanya-micro-near-46-56-20261104-10`，从下一开放日2026-11-04至11-10首尾包含，共5个交易日，11月11日起停用。沿用固定价格附近口径46.56元±1%（46.0944～47.0256元，含边界），不是均线，也不要求只从上方接近。新浪实时取数，盘中每3分钟检查、触发推钉钉；每个交易日首次新鲜行情已在区间内提醒，当日持续在区间内去重，离开后再进入可重推。复用现有当日/10分钟/未来2分钟新鲜度与只读交易日历守卫，缺源/陈旧不建立该规则基线、不伪装为未临近；失败pending同交易日重试，到期不补发。仅追加规则、导出、默认注册、CLI说明及隔离测试，不改通用服务、其他规则或调度，不写SQLite/持仓/关注池/计划，部署保留两份状态账本；只读真实行情核对不等于盘中钉钉端到端验证，不发送真实测试消息。

2026-11-04开盘前新增汇顶科技（603160.SH）突破60.90元监控：`goodix-breakout-60-90-20261104-17`，2026-11-04至11-17首尾包含，共10个交易日，11月18日起停用。新浪实时价格严格高于60.90元才触发，等于不触发；沿用盘中每3分钟检查和钉钉，每个交易日首次新鲜行情已在线上提醒，当日持续在线上去重，回落至线下或相等后再次突破可重推。复用现有只读交易日历、当日/10分钟/未来2分钟新鲜度门，缺源或陈旧不建立该规则基线、不伪装为未突破；失败pending同交易日重试、到期不补发。仅追加规则、导出、默认注册、CLI说明及隔离测试，不改通用服务/行情源/其他规则/调度，不写SQLite、持仓、关注池或计划；部署保留两份正式状态账本。真实证券身份核对不等于盘中钉钉送达验证，不发送真实测试消息。

2026-11-04收盘后监控调整（优先于此前泛亚有效期说明）：泛亚微透688386.SH的`fanya-micro-near-46-56-20261104-10`已移出DEFAULT_RULES，生产不再取数或触发该规则；保留历史常量/导出/显式隔离回归及正式历史状态，不重写账本，下线前守卫须确认没有该规则待发送事件；既有服务在下次有效检查会将已停用规则pending标过期、不补发。新增钧达股份A股002865.SZ的`junda-breakout-42-15-20261105-18`：严格>42.15元，2026-11-05～11-18含首尾共10个交易日、11月19日起停用。新增安图生物603658.SH的`antu-bio-breakout-39-44-20261105-1202`：严格>39.44元，2026-11-05～12-02含首尾共20个交易日、12月3日起停用；不替换或延长原动态五周均线附近规则，两规则独立身份/状态，同股合批取价。两条新价格规则均新浪实时、盘中每3分钟检查及钉钉；等于不触发，每个交易日首次已在线上提醒、当日持续在线上去重、回落至线下或相等后再突破可重推。复用现有完整交易日历、当日/10分钟/未来2分钟新鲜度及失败重试/到期保护，不改服务/行情源/调度/其它规则定义，不写SQLite/持仓/关注池/计划；部署保留两份正式状态账本，不发送真实测试消息。

2026-11-04收盘后追加春立医疗A股（688236.SH）突破14.04元监控：`chunli-medical-breakout-14-04-20261105-18`，从下一开放日2026-11-05至11-18首尾包含，共10个交易日，11月19日起停用。新浪实时价格严格>14.04元，等于不触发；沿用盘中每3分钟检查及钉钉，每个交易日首次新鲜行情已在线上提醒、当日持续在线上去重、回落至相等或线下后再突破可重推。复用既有只读交易日历、新鲜度、失败重试及到期保护，不改服务/行情源/调度、不发送真实测试消息。泛亚下线、钧达及安图新价格规则和安图原五周均线规则保持；其它规则定义、正式两份账本、SQLite、持仓、关注池和计划不改。参数化测试同表追加春立，覆盖10开放日、严格边界、缺源/陈旧、去重/重入、失败重试和过期待发取消；不以模拟测试冒充实盘送达。

2026-11-17 每日复盘新增：②板块量能对照复用题材归档，分别显示指数、市场及题材量能，不判主线；①指数缺口修复由既有market-timing日线附加存证，只读重算近60开放日新形成缺口、盘中/收盘回补与MA20。缺源不补0、旧档未计算、完整SSE日历；仅存既有fractal_json可选块，不新增调度/推送/池/计划，首次分歧留后续。详见 `docs/review-volume-gap.md`。

盘中异动由本机 launchd 在交易时段每 10 分钟调用 `scripts/tools/intraday_events.py`。同批多股的标题列出上冲和回落各几只。同股紧邻上一批已接收的提醒反向时，正文并列两段区间涨跌及现价相对第一段起点的位置。重建当日本地关键位与提醒摘要使用 `--summarize-date YYYY-MM-DD --input-by USER`。见[采样和钉钉提醒](../../docs/intraday-events.md)。
