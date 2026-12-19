---
description: 当修改 CLI 或 API 文件时，提醒同步更新 skills 文档
globs: "scripts/db/cli.py, scripts/db/migrate.py, scripts/db/schema.py, scripts/main.py, scripts/cli/backtest.py, scripts/backtest/**/*.py, scripts/automations/scorecard_dingtalk.py, deploy/launchd/scorecard_after_close.py, scripts/cli/low_price_effect.py, scripts/analyzers/ipo_effect.py, scripts/analyzers/low_price_effect.py, scripts/cli/emotion_leader.py, scripts/cli/wechat_teacher_feed.py, scripts/cli/review_factors.py, scripts/cli/tail_scan.py, scripts/cli/daily_leaders.py, scripts/cli/value_watch.py, scripts/cli/sector_crowding.py, scripts/cli/monthly_pattern.py, scripts/services/trinity_factor/*.py, scripts/services/tail_scan/*.py, scripts/services/daily_leaders/*.py, scripts/services/value_watch/*.py, scripts/services/sector_crowding/*.py, scripts/services/monthly_pattern/*.py, scripts/services/low_price_effect_history.py, scripts/services/emotion_leader/*.py, scripts/providers/base.py, scripts/providers/tushare_provider.py, scripts/api/routes/*.py, .agents/skills/**/*.md, .cursor/skills/**/*.md, scripts/cli/bottom_rebreak.py, scripts/cli/dram_price.py, scripts/analyzers/sector_increment.py, scripts/services/trend_leader/observations.py, scripts/services/trend_leader/review_evidence.py, scripts/services/trend_leader/research_evidence.py, scripts/collectors/market.py, scripts/generators/report.py, scripts/services/bottom_rebreak/*.py, scripts/services/dram_price/*.py, scripts/services/board_break/*.py, .agents/skills/daily-review/references/html-report-template/*.py"
---

调整 [存储维护](../../docs/storage-maintenance.md) 的范围、交易日窗口或周日时钟时，同步维护索引、launchd 模板、运行说明及 `test_storage_maintenance.py`。

2026-12-12 [运行健康](../../docs/operations-health.md)由 `GET /api/ingest/operations`、采集工作台与 `scripts/tools/ops_health.py` 共用。调整补采条件须同步 ingest-inspector、AGENTS.md 和接口回归测试。

2026-12-12 盘后健康核验使用 `make ingest-health`，区分未执行、空回包、待披露与来源失败。复盘使用事实日回执。每日最票先按市场证据评选，老师观点单独对照。统一入口保留 `bottom-rebreak`、`shock-feedback`、`dram-price`，盘中监控保留规则管理与逐时段证据。东财数据源同时支持指数行情、指数分钟线和机构调研。

2026-12-12 [盘面跟踪](../../docs/market-followup.md)的采集和展示口径需同步 `market-tasks`、`daily-review`、`INDEX.md` 与 `scripts/tests/test_market_followup.py`。历史基准和回验窗口、披露日、公开及私人数据边界变更需同步 `scripts/tests/test_market_studies.py`。

慧博生产自动化的下载、审计、发布与配图契约在[研报速读附录](../skills/market-tasks/references/research-and-digests.md)。调整这些要求时一并核对市场任务正文、索引与应用内同一条自动化。

2026-12-12 三项只读能力接入：扩展 `providers/base.py` 与 `sina_provider.py`（`get_etf_option_chain`），新增 `providers/eastmoney_provider.py`（`get_institution_surveys`，于 `main.py` 与 `config.yaml` 注册）、`utils/cyq.py`、三个服务（`etf_option_sentiment.py` / `institution_survey.py` / `chip_distribution.py`）、三个独立 CLI（`tools/etf_options.py` / `tools/institution_survey.py` / `tools/chip_distribution.py`）与 `tests/test_option_survey_cyq.py`，同步 `AGENTS.md` 与 `INDEX.md`。不改 20:00 盘后任务、不写业务表、无调度/推送变更。

2026-12-12 课程第一期模型入口为 `scripts/tools/course_models.py`，调整命令或归档时同步索引及 `scripts/tests/test_course_models.py`。按事实日和时槽匹配，盘后日线单列，缺源保留缺口，不新增调度或推送。

2026-12-12 腾讯 3 秒分笔成交：扩展 `providers/base.py` 新增 `get_stock_ticks`、新增 `providers/tencent_provider.py`、`services/stock_ticks.py`、`tools/stock_ticks.py` 与 `tests/test_tencent_ticks.py`，在 `main.py` (`setup_providers`) 与 `config.yaml` 注册 `TencentProvider`，同步 `AGENTS.md` 与 `INDEX.md`。仅独立 CLI + Provider 只读/可选本地归档，不改 20:00 盘后任务、不写业务表、无调度/推送变更。

2026-12-05 工作日 09:15、09:20、09:21、09:24 采竞价；常规盘中采样留存重点股封开板与题材扩散，20:00 按前夜点名名单回放分钟。见[技术课三项盘面采集](../../docs/course-market-collection.md)。

2026-12-06 周度综合复盘纳入手动复盘回验：新增只读预聚合服务 `scripts/services/weekly_handwritten_audit.py`、CLI `scripts/tools/weekly_handwritten_audit.py`、专项测试 `scripts/tests/test_weekly_handwritten_audit.py` 与周复盘规范 `.agents/skills/daily-review/references/weekly-review.md`，并同步 `.agents/skills/INDEX.md`。严格只读 `trade.db` 与 `data/handwritten-review/`，按完整 SSE 日历与 09:30 事前截断核验，不改 `main.py`/API/schema/调度或推送。

2026-11-08 推送偏好：关闭20:00盘后／晚间任务的「关注池日报」钉钉自动推送，`cmd_evening` 对该报告排除 `dingtalk`。关注池采集、到价提醒与其他渠道保持原行为；独立手工 `watchlist` 入口保留。Agent 不得借手工入口恢复发送，除非用户明确要求。

2026-11-08 手写整理修订：独立工具增加`amend --date --supplement-file --expected-sha256 --reason --input-by`，只追加整理稿及审计，保留原文与旧稿；版本比较及来源链核验，损坏日期项显式失败。同步reference/INDEX/AGENTS/README与专项测试，不变更业务schema或正式复盘归档。

2026-11-08 手写复盘：同步独立档案CLI `scripts/tools/handwritten_review.py`、service、`test_handwritten_review.py`、daily-review入口/跨日闭环reference、多Agent流程及INDEX。原文与事后整理分离、原子入档、摘要校验、拒绝覆盖；⓪前日条件、②／③／⑤固定对象、⑧次日具体条件为Agent生成和交付要求，尚非组装器自动行情回验。无main.py/API/schema/调度/推送或池/计划变更；历史正式报告保持原档。

2026-09-15 推送偏好：关闭「盘后数据报告」「涨停板次日溢价率回填」「严重异动反馈观察」「宏观快讯速读」四类钉钉自动推送，采集、计算与本地归档照常。`cmd_post` 主报告及 `cmd_evening` 溢价回填仅排除 dingtalk 渠道；`shock_feedback.run_for_post` 固定 `push=False`（含失败报告）；宏观快讯定时 runner 固定带 `--no-push`。其他报告、告警与其他渠道不变；手工 CLI 的显式推送能力保留，但 Agent 补跑上述报告须使用不推送模式，除非用户重新明确要求发送。此条优先于下文旧的自动推送说明。

2026-11-28 盘中异动采样变更需核对本机唯一调度、每槽计划与实采回执、重报原因、历史入选名单及消息数。多股标题按区间方向核对只数，同股紧邻反向的两段涨跌按上一批已接收正文与三批报价核对。关键位合并摘要只落本地。同步 INDEX、协作入口与 docs/intraday-events.md。

2026-12-09 同花顺投资账本（TZZB）成交流水自动同步与每日交易复盘提醒：扩展 `services/broker_executions`（`parser.py`/`normalizer.py`/`importer.py`/`models.py`/`repair.py`）、`db/queries.py` 与 `cli/executions.py` 支持 `tzzb-json` 导入与 T+0→T+1 清算费用受控补写；新增 `scripts/automations/tzzb_executions_sync.py`、`deploy/launchd/tzzb-executions-sync-runner.sh`、`deploy/launchd/com.alyx.tradesystem.tzzb-executions-sync.plist` 与 `test_tzzb_executions_sync.py`，同步 `portfolio-manager/SKILL.md`、`INDEX.md` 与 `AGENTS.md`。`launchd` 仅静默同步并写本地 `0600` 待办（关闭钉钉外发），提醒由 Antigravity 工作日 21:40 定时自动化触发，写入统一经 `executions import` 标准 CLI，无 schema 变更。

行业推荐日报、周报共用聚合和选句。变更排序、自然日窗口、覆盖分母或引用规则时，同步市场任务的行业推荐段、索引及推荐测试。

2026-11-28 板块节奏按报告事实日对齐开放日，分别展示 5/10 日指数区间收益、上榜日涨幅合计与各自覆盖。模型读取同一口径，旧档合计保留原口径标识。盘后和晚间任务停用 Obsidian 自动导出，手工使用 `obsidian` 或 `make today-obsidian`。

盘中断板复核的 `open-review-5m` 与 `open-review` 分别在北京时间 09:35、09:40 执行。调整 CLI 或阶段规则时同步 market-tasks、Skills 索引和 [盘中断板反包文档](../../docs/board-break-intraday.md)。10 点前百亿扫描复用当日核验的沪深北股票名单，每轮独立取实时报价，缺行情时列已核验命中并标明覆盖不足。

2026-12-06 大金重工类量价观察改用钉钉短卡。手机最多点名三只，保留当日 A/B 数量、相对同板块量能、连续放量和必要缺口。完整名单及形态跟踪继续归档。仓库入口为 `tools.volume_buildup.deliver_enriched`，使用已核验当日底稿，正文 SHA 去重。见 `docs/volume-buildup.md`。

2026-11-17 大金重工类量价观察：最近5个SSE开放日逐日重算A，允许第三根阴线在最高/最低价均严格上移时通过价格结构，量能/涨停门与B原规则保留。最终名单统一排除北交所及事实日收盘跌停，缺价单列待核验。手机一股一行，旧名单/详细持续性留完整稿；按股票保留全部出现日期及当前状态，历史缺口不补0；`scripts/tools/volume_buildup_recent.py`只读可信归档，`volume_buildup_prepare.py`以SHA守卫接入既有每日交付，不新增调度或业务写入。见 `docs/volume-buildup.md`。

2026-11-17 断板反包排名：全部候选参加PK，取消加权Top12截断；保留1200秒超时与无效场熔断。按总胜场、同胜场组完整直接交手胜场排序，仍同则并列；加权分仅供参考，不参与准入或破平，未完成PK不生成排名。板块缺口按同日行业核验，保守范围可证明优势时程序执行板块优先；一价占比下限已确定居多时参与比较。详见 `docs/board-break-rebreak.md`；手动重跑不推送。



2026-11-10 十点环境观察（出处 teacher_notes#1178）：既有指数成交额监控在10:01～10:05的已完成10:00半小时槽位复用原请求K线，逐指数记录高开、10点低于开盘、同窗成交量及成交额同比。近似平量±5%为工程观察定义，非课程给定阈值；四指数分别展示，不合并成全市场结论。只新增每次尝试JSON的`opening_environment`证据与中文解读，不入pending、不新增取数/调度/推送/业务写入，不改变三账本契约。缺源独立降级，金额已检查后环境缺口不单独重试，无记录不代表未命中；详见`docs/opening-environment.md`。

2026-10-09：`daily-leaders` 历史最票仅作身份与曾入选对照，不独立产生候选，不继承历史属性或排序加分；“是否曾入选”按股票身份匹配，与当前行业归类解耦，合法代码优先；无代码旧记录仅按历史与当日行情/预填均无冲突的名称回退。资金流旧简称经历史补码后须重新刷新当日行情，按当日名称和申万二级展示。旧票须重新命中当日复盘预填、涨幅强度或资金流领涨，并通过现有成交额门。确定性兜底「趋势中军」仅指同板块候选的成交额容量领先，未验证趋势形态，报告须明确说明；新稿以 `candidate_policy.history_context_only=true` 标记，旧稿不冒充新口径。已同步 market-tasks、INDEX、AGENTS/CLAUDE；CLI 签名、确认写入及调度不变。

2026-09-21：`trend-leader daily` 同批附加股东户数／已披露业绩证据卡，标题显示“股票名称（代码）”；按代码覆盖最多12只、回看800自然日，仅引用观察日前已公告事实，保留未覆盖与 `partial/source_failed`。不改变池准入／退出，不新增调度或推送开关。见 [证据卡口径](/Users/alyx/tradeSystem/docs/trend-leader-research-evidence.md)。


# Skills 同步检查规则

盘中价位管理变更须对齐 `intraday-monitor rule add|extend|disable`、`status`、市场任务指引和[规则手册](../../docs/intraday-price-rules.md)。新规则沿用原阈值引擎；核验无正式写入的预览、逐规则缺口与发送回执。

2026-11-28 回归核对择时页盘后核验值与原快照、均线窗口和缺口、历史持仓及信号的来源、港股指数与代理的证券身份及单位，以及个股提醒最后成功时间。资金流向以亿元为单位；盘中行业排名、广度分母和 ETF 披露比较须对照原始回执。

2026-11-28 行情回看与盘后反馈接口变更时，核对所选日期对趋势查询、缓存及情绪预填的约束，以及 T+1 三块的原日和观察日。行业和概念跌榜取归档 `bottom`。形态扫描、指数分钟回执及每日最票的缺源状态须与用户可见摘要一致。同步核对 [README](../../README.md#复盘日期与信号覆盖) 和 [每日最票就绪检查](../../docs/daily-leaders-readiness.md)。

2026-11-25 新增工商银行A股（601398.SH）`icbc-below-8-88-20261125-1201`：11月25日至12月1日（含，5个SSE开放日），12月2日起停用。沿用每3分钟检查新浪新鲜实时价及钉钉；严格低于8.88元提醒，等于不触发。每日首次已跌破提醒，持续命中去重、恢复至8.88元或以上后再次跌破可重推；其他监控和调度不变。

2026-11-25 新增通达信平均股价（880003.TDX）`avg-price-below-20-40-20261125-26`：仅11月25、26日（2个SSE开放日），11月27日起停用。沿用每3分钟检查新鲜1分钟K线最新收盘价，严格低于20.40元才发钉钉，等于不触发；每日首次已跌破提醒、持续在阈值下去重、恢复至20.40元或以上后再次跌破可重推。提示保留分钟价三位精度；旧26元±1%规则仍独立运行到11月27日，其他规则及调度不变。

2026-11-23 安图生物（603658.SH）新增独立动态前复权五个月均线监控：`antu-bio-near-monthly-ma5-20261123-1218`，11月23日至12月18日（20个SSE开放日），12月19日起停用；盘中每3分钟，最新价进入均线±1%（含边界）时钉钉提醒，持续命中去重、离开后重新进入可再提醒。按完整SSE日历取前4个已完成自然月最后开放日的前复权收盘价，与本月最新价一起平均；Tushare日线/因子须齐全，按新浪实时昨收锚定当前价格坐标，缺日历、数据或新鲜行情时不触发。本月不另计已发生的日收盘；原五周线和39.44元规则不变。

2026-11-21 审查规则精简（优先于下方 2026-11-02 旧条）：`post-dev-review.md` 瘦身为 Codex MCP 轻量门禁——仅高风险改动（schema/迁移、写库与状态流转、调度/推送出口、CLI/API/provider/共享契约变更、凭据路径）自动触发 Codex MCP 单路只读审查（不可用时退回 1 名会话内审查者），最多 2 轮；常规/UI/文档改动免强制审查，移除三档并行与“反驳写进代码注释”。已同步 `implementation-plan.md`、`tdd-commit-strategy.md`、`repo-maintenance-workflows`、`INDEX.md` 及 `AGENTS.md`/`CLAUDE.md`。

2026-11-18 连续跌停个股数随既有20:00 `post` 自动采集：严格SSE连续开放日，复用当日及只读历史跌停名单，非ST连续≥2日数量与ST已核验数量分开；缺日不跨越、未知不补0，天数下界不冒充精确起始日。`raw_data.consecutive_limit_down`随原盘后信封双写并在盘后摘要展示；来源范围内数量不代表全市场总数，ST/北交所覆盖未核验显式partial。无新调度/推送，不回写历史。见`docs/consecutive-limit-down.md`。

2026-11-17盘中新增顺钠股份（000533.SZ）涨停炸板提醒：`shunna-board-break-20261117`，仅11月17日一个开放日有效，18日起停用。沿用每3分钟新浪行情和钉钉；日内最高价触及按当日昨收和板型计算的涨停价、且最新价严格低于该价时提醒，持续炸板去重，观察到回封后再炸可重推。缺失、陈旧或矛盾行情不告警；其他监控、调度不变。

2026-11-17 每日复盘阅读优化续：`review_reading.js/.css`随`attach_visuals`内嵌，跨日验证来源独立分组、缺口说明影响、模板细分状态、七类手机趋势图按日期选值；同步daily-review、模板README、INDEX。验收原表/来源不变、复合/待核不误判、未知缺口保留、缺值断线、部分覆盖、外汇来源与共同基准、低价图一致线型、幂等及离线交互；源表不在本页时保留原图，不能猜数。无需CLI/API/schema或调度变更。

2026-11-16 每日复盘阅读优化：同步`theme_feedback`、`zhong_prefix_effect`、`review_style_charts`渲染器、HTML样式、daily-review及模板/题材说明和INDEX。测试全量/部分/失败/空样本、逐股子集关系、独立分母和来源签名；首屏重点由主会话依据原正文编排，非自动推断。预览独立输出、历史报告保留，不新增取数或业务写入。

2026-11-16 每日最票保留工作日21:00；`propose --push`必须通过当日数据就绪检查，定时入口增加`--wait-ready --input-by launchd`，未就绪每5分钟重试至23:00、超时不推送，仍发精简稿。见 `docs/daily-leaders-readiness.md`。


宽幅震荡 MA30 筛选与钉钉摘要的独立入口 `scripts/tools/tgb_wide_range_*.py` 有变更时，同步 `docs/tgb-wide-range.md`、Skills 索引和专项验证，覆盖筛选边界、全名单、静默、失败提醒及送达去重。

2026-11-16 每日最票定时任务改为每个工作日21:00（本机Asia/Shanghai），继续按精简确认稿推送；只调整既有launchd时间，不新增任务、不改其他调度。

2026-11-16 断板反包PK固定口径：近期涨幅只按正向辨识度看待，不奖励涨得少、不仅因涨得多扣分；反包后再断板为中性形态，结合前段高度，不以当前首板或再次断板标签天然判弱。辨识度与当日表现冲突须解释独立证据；版本`recognition-neutral-branch-v1`，报告保留版本及最长120字理由。见`docs/board-break-rebreak.md`。

2026-11-16 断板反包盘后增加独立“连板≥2→断板→反包首板→再断板”分支，严格四个相邻开放日，原分支不变。报告和复盘保留昨日1板与前段高度，六项同日成功来源回执必备；缺源独立降级，不伪报空榜。详见 `docs/board-break-rebreak.md`。

2026-11-16 每日最票确认稿默认精简：每票保留板块、属性、简短要点、风险和证据缺口；备选仅列名称和板块，完整证据留在同日 JSON。CLI 展示、Markdown 归档与既有推送一致，选股与人工确认逻辑不变。见 `docs/daily-leaders-compact.md`。

2026-11-15 提前下线汇顶科技（603160.SH）突破60.90元、昭衍新药（603127.SH）跌破动态前复权MA5、钧达股份（002865.SZ）突破42.15元三条盘中规则。上述规则退出默认监控及真实测试入口，不再为这些规则抓取行情或推送；历史定义、原有效期和正式账本保留，其他规则及每3分钟调度不变。

2026-11-12收盘后新增恒玄科技（688608.SH）触及或跌破动态前复权MA20：`bestechnic-touch-ma20-20261113-16`，仅11月13日和16日两个开放日有效，11月17日起停用。以前19个开放日的Tushare日线和复权因子、按新浪昨收锚定，加当日最新价计算；到达或低于均线（含等于）才提醒。沿用盘中每3分钟及钉钉，首次已命中可提醒，持续去重，回到线上后再触及可重推；缺失或陈旧行情不生成新告警。其他监控和调度不变。

2026-11-12开盘前新增科创50（000688.SH）跌破动态20日均线：`star50-below-ma20-20261112-1209`，11月12日至12月9日首尾包含，共20个开放日，12月10日起停用。前19个开放日的Tushare指数原始收盘点位加新浪当日最新点位求平均，不做股票复权；严格低于才提醒，等于不触发。沿用盘中每3分钟检查和钉钉，当日首次已在线下可提醒、持续去重、恢复后再跌破可重推；历史、日历或新鲜行情缺失不生成新告警。既有科创50动态5日均线规则不变，两条规则独立判断。

2026-11-11新增日出东方（603366.SH）涨停炸板提醒：`richu-board-break-20261111-12`，11月11日、12日两个开放日有效，13日起停用。沿用每3分钟新浪行情与钉钉；按当日昨收和板型计算涨停价，日内最高价等于涨停价且最新价严格低于才提醒。无需采样正好看到涨停，持续炸板去重，观察到回封后再炸可重推；收盘快照可首次识别，不重复确认；缺失、陈旧或不一致行情不生成新告警。其他规则、调度不变。

2026-11-10收盘后新增昭衍新药A股（603127.SH）严格跌破动态前复权MA5：`joinn-below-ma5-20261111-17`，11月11～17日含首尾5个开放日（11、12、13、16、17日），11月18日起停用。用前4个开放日Tushare日线与复权因子、按新浪昨收锚定，再加当日最新价计算；严格低于才提醒，等于不触发。每3分钟检查，首次新鲜行情已在线下可提醒、持续去重、恢复后再跌破可重推；缺数据不生成新告警。沿用钉钉与三账本，不改其他规则或调度，不发送真实测试消息。

2026-11-10 连板池补采入口`tools/consecutive_pool_backfill.py`及`services/consecutive_pool_history.py`须同步INDEX与`docs/consecutive-pool.md`；测试覆盖日期区间完整日历、原归档备份、仅改目标块、并发变化拒写、幂等和双写失败恢复。

2026-11-10 连板股票池数量/成交额：`collectors/market.py` → `analyzers/consecutive_pool.py` → 原盘后信封；`services/review_consecutive_pool.py` → 正式HTML③。变更须同步daily-review、INDEX及`docs/consecutive-pool.md`，验证缺值断线、单位、日期、覆盖与不新增请求/推送。

2026-11-10收盘后新增登康口腔（001328.SZ）触及或跌破动态前复权MA20：`dengkang-touch-ma20-20261111-24`，11月11～24日含首尾10个开放日，11月25日起停用。用前19个开放日Tushare日线及复权因子、按新浪昨收锚定，再加当日最新价计算；股价到达或低于均线时提醒（含等于，不设附近带）。每3分钟检查，首次已命中提醒、持续去重、回到线上后再触发可重推；缺历史、日历或新鲜行情不告警。沿用钉钉与三账本，不改其他规则或调度，不发送真实测试消息。

2026-11-10追加创业板指（399006.SZ）跌破动态5日均线：`chinext-below-ma5-20261110-16`，11月10～16日含首尾5个开放日（10、11、12、13、16日），11月17日起停用。沿用科创50动态MA5口径：前4个开放日Tushare指数原始收盘点位加新浪当日最新点位除以5，不做股票复权；严格低于才提醒，等于不触发。每3分钟检查，首次新鲜行情已在线下提醒，持续命中去重、恢复后再跌破可重推，缺数据不告警。其他规则及调度不变，保留三账本，不发送真实测试消息。

2026-11-10盘中规则调整（优先于此前瑞芯微有效期说明）：瑞芯微603893.SH的`rockchip-below-209-47-20261109-13`已移出默认监控及真实测试选择，历史定义和账本保留；顺灏股份10.41元规则不变。新增科创50（000688.SH）`star50-below-ma5-20261110-1207`，2026-11-10～12-07含首尾20个开放日，12月8日起停用。新浪最新点位严格低于动态MA5时提醒，MA5=(Tushare前4个开放日指数原始收盘点位之和+当日最新点位)/5，不复权，等于不触发。复用盘中每3分钟、每日首次已在线下提醒、持续去重、恢复后再跌破可重推及钉钉；缺日历、历史或新鲜行情不告警。现有15/30分钟指数成交额监控不变，切换保留三份状态账本，不发送真实测试消息。

2026-11-08追加顺灏股份（002565.SZ）严格突破10.41元监控：`shunhao-breakout-10-41-20261109-13`，2026-11-09～11-13首尾包含，共5个开放交易日，11月14日起停用。新浪实时价格严格>10.41元，等于不触发；盘中每3分钟、每个交易日首次已在线上提醒、持续命中去重、回落至相等或线下后再突破可重推。与瑞芯微209.47元跌破规则独立，不改通用服务、行情源、调度或其他规则；沿用日历/新鲜度/到期pending保护，保留三账本历史和SHA，不写业务库/池/计划、不发送真实测试消息。

2026-11-08新增瑞芯微（603893.SH）跌破209.47元监控：`rockchip-below-209-47-20261109-13`，从下一开放日2026-11-09至11-13首尾包含，共5个交易日，11月14日起停用。新浪实时价格严格<209.47元，等于不触发；沿用盘中每3分钟检查与钉钉，每个交易日首次新鲜行情已在线下提醒，当日持续在线下去重、恢复至相等或线上后再跌破可重推。新规则独立身份，不覆盖瑞芯微已到期的203.90/219.02元历史规则；不改通用服务、行情源、调度或其他监控，不写SQLite/持仓/关注池/计划。沿用交易日历、新鲜度与到期pending保护，部署核对三份账本SHA；不发送真实测试消息，不把模拟测试当成盘中送达验证。

2026-11-30 指数分时放量：上证指数、深证成指、创业板指、科创50监控固定已完成5/15分钟成交额，严格上一交易日同窗增加≥50%推钉钉，规则标识`index-volume-growth-50pct-5m-15m`。旧30%回执可按原规则核验成交额分母，历史命中和发送账本按版本隔离，未命中静默。东方财富原生5分钟金额（元）、15分钟同一交易时段三根合计；缺日历/行情/零基数不补0。复用180秒任务，独立第三账本`index-volume-state.json`，收盘后1～5分钟窗口内重试、过期不补发；切换guard保护三账本，不改原价格规则。见`docs/index-volume-monitor.md`。 同步market-tasks、INDEX、AGENTS/CLAUDE、README及launchd说明；沿用既有Provider能力和check --input-by（人工默认USER，runner显式launchd），无API/SQLite变化。market-tasks无agents/openai.yaml，保留现状。

2026-11-04 中字头赚钱效应：既有20:00 post复用全市场行情和事实日名称快照，统计简称以“中”开头的非ST/退市/B股；强势前三与上涨容量前三作为[判断]核心观察，同值并列、缺源暂停排名。随原盘后信封保存并在正式复盘④来源重算展示；不自动写人工最票/关注池/计划、不新增调度或推送。见 `docs/zhong-prefix-effect.md`。

2026-11-03 板块延续与量能背景：同步`theme_feedback`渲染、日报与正式HTML传入的当日`theme_launch`、双来源签名、模板README、INDEX及`docs/theme-launch.md`。不同日期/成员口径/覆盖分母保持独立；新增`test_theme_continuity.py`验证只读组合、源值篡改和部分覆盖。无CLI/API/schema变化。

2026-11-02 每日老师锚点与指数点位（两表默认展开，原文折叠）：同步 daily-review、多 Agent 流程、HTML组装器、只读来源核验和回归测试；缺源不省略，保留日期及条件。[规范](../skills/daily-review/references/html-report-template/teacher-anchors.md)。

2026-11-02：复盘图形区分报告日、完整 SSE 日历核验的事实日与成分快照日，覆盖旧“同日报告日”约束。同步 `review_visual_context.py`、`review_chart_market.py`、身份/板块投影、分钟生成器与正式组装器；容量解析保留缺值，风格图独立核验溢价回填日期。更新 daily-review / multi-agent-review / README 及 `test_review_weekend_visuals.py`，用16面板浏览器验收防回归。[日期契约与流程](../skills/daily-review/references/html-report-template/visuals.md)。


2026-10-25：修改`data-incremental-capital`须同步daily-review SKILL、references/incremental-capital.md、多Agent流程、HTML模板README、INDEX及test_daily_review_incremental_capital.py。核对①唯一可见摘要、折叠来源/窗口/数值/局限、两类同日完整支持且至少一类对应直接渠道、反证与缺口、失败不补零和旧素材缺口兜底；结构验证不等于事实复算，不将成交放量或ETF份额变化说成全市场净流入，不识别无直接证据的投资者身份。

2026-10-09：复盘 HTML 固定增加用户提供的「板块推演填空」11项与「情绪周期龙头接力」5项，分别位于②板块和⑤龙头；完整原文与两张思维导图内嵌。主会话按既有证据填写带日期、来源锚点、事实/判断标签的答案，缺项不补猜；竞价待验证、用户操作及仓位待填写。正式组装器只读注入，保持7 chunks/15 anchors；不新增采集、推送、业务写入。详见模板 `template-content.md`。

2026-10-13：`daily-leaders` 备选隔离修复。LLM 判为「备选」的条目仅存入 `backup_candidates` 观察区，不授予最票属性、不占可确认名额，也不因名单不足而用容量兜底重新入选；「剔除」不进入确认名单。显式备选/剔除状态优先于旧 `leader_role`/`attribute_type`，不因缺失或失败的 LLM 状态而失效；新稿标记 `candidate_policy.backups_observation_only=true`，分别统计备选与剔除数。旧稿展示隔离降级项并提示重新生成，`confirm` 在事务前拒绝含降级状态的主名单及空主名单；观察区不随「全部录入」写入。未带降级状态的正常模型失败/`--no-llm` 兜底口径不变。 已同步 daily-review、market-tasks、INDEX、AGENTS/CLAUDE；CLI 签名和调度不变。

反馈趋势：正式复盘③自动展示最近20个开放日的断板次日反馈与全部活跃核心反馈；核心四图同纵轴，partial虚线、缺值断线不补零。日报和HTML按同日原始regulatory_suspend记录核验全天停牌，保留真实缺失与证据；daily支持--input-by报告审计。历史失败派生报告在事实齐全后可通过--date/--no-push重算，先保留备份。

2026-09-13：`market-timing` 默认微盘股从中证2000代理切换到通达信 `880823.TDX`，同步 provider/fetch、六指数清单、市场概览卡片及复盘规范。tdx日线完整800根及窗口起点覆盖校验、浅历史换节点或显式insufficient_depth失败、目标代码验证与失败不换指数；历史中证2000保留身份。同步INDEX、market-tasks/reference、daily-review及相关reference、AGENTS/CLAUDE；CLI签名未变。

长春燃气均线附近监控：`changchun-gas-near-ma20-20260914-22`，新浪实时 `600333.SH` 价格进入动态前复权 MA20 的 ±1% 区间（含边界）时提醒。MA20=(前19个已收盘开放日的前复权收盘价之和+当日最新价)/20，历史数据按实时昨收锚定到当前价格坐标；同日缓存复用历史、每次最新价更新均线，样本日期或昨收锚变化重新取数，日历/日线/因子/实时行情缺证据 fail-closed。有效期为 2026-09-14～09-22 的7个交易日（14、15、16、17、18、21、22日），盘中每3分钟检查；首次已在区间内提醒、持续在区间内去重、离开后再次进入提醒，9月23日起停止此规则。复用现有 pending/sent 状态与钉钉，不写持仓、关注池或计划层。

长春燃气 MA5 重新站上监控：`changchun-gas-reclaim-ma5-20260914-22`，与上述 MA20 规则独立并存；动态前复权 MA5=(前4个已收盘开放日收盘价之和+当日最新价)/5，沿用相同复权锚与缺源守卫。仅同日观测从价格≤MA5转为价格>MA5时推钉钉，相等不触发；每天首次有效采样只建基线，已在线上或隔夜跳空站上不补报，持续在线上去重，回落至不高于均线后再上穿可重推。有效期2026-09-14～09-22（7个交易日），沿用盘中每3分钟检查，9月23日起停止。

福龙马临时突破监控：`fulongma-breakout-14-36-20260916-24`，新浪实时 `603686.SH >14.36元`（严格大于，等于不触发）；有效期2026-09-16～09-24首尾包含，共7个开放交易日（16、17、18、21、22、23、24日），9月25日起停止。沿用盘中每3分钟、首次已突破提醒、同日持续命中去重、回落至阈值或下方后再次突破提醒；复用原有日历/新鲜度守卫与钉钉，其他监控不变。 2026-09-16将阈值从14.15调整为14.36，使用新规则身份避免继承旧命中状态；旧规则退出默认监控，原有效期不延期。

2026-09-16：有研硅（688432.SH）旧46.14元监控已按用户要求下线，`youyan-silicon-breakout-46-14-20260916-30` 从 `DEFAULT_RULES` 移除，不再为该规则取数、告警或提供 `e2e-test` 选择。历史规则定义与状态仅供审计，监控能力与其他规则保留。

欣旺达7个交易日临时监控：`sunwoda-breakout-19-94-20260917-28`，新浪实时 `300207.SZ >19.94元`，严格大于、等于不触发。有效期2026-09-17～09-28首尾包含，共7个开放交易日（17、18、21、22、23、24、28日），周末与中秋休市不计入，9月29日起停止该规则取数与推送。沿用盘中每3分钟、首次已突破提醒、同日持续命中去重、回落至阈值或下方后再次突破提醒，复用日历/新鲜度守卫与钉钉；其他监控、历史状态不变，不写持仓、关注池或计划层。

双星新材一个月临时监控：`shuangxing-materials-breakout-12-98-20260917-1016`，新浪实时 `002585.SZ >12.98元`，严格大于、等于不触发。用户于9月16日收盘后新增，按下一交易日9月17日起至2026年10月16日（首尾包含，30自然日）有效，10月17日起停止该规则取数与推送；交易日盘中每3分钟检查，首次已突破提醒、同日持续命中去重、回落至阈值或下方后再次突破提醒。复用日历/新鲜度门禁、pending/sent状态和钉钉，福龙马14.36与有研硅旧46.14元规则下线状态不变，不写持仓、关注池或计划层。

2026-09-13：`daily-review/references/index-analysis.md` 为各大指数趋势、动能、量价与跨周期解释的详细规范；同步SKILL、第1路流程、HTML模板README与INDEX。核对124开放日MACD预热后最后5日、量额同源/同窗、原11日MA独立保留、同指数跨周期身份、代理不可合并、反向修复和单项缺口；这是Agent生成流程要求，尚非组装器自动注入/硬门，不新增业务写入。规范变更时五处入口需同步，CLI签名未变仍跑smoke。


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

盘中临时规则同步（2026-09-09）：好想你 `002582.SZ >11.24元`、品渥食品 `300892.SZ >25.89元`、良品铺子 `603719.SH >10.17元`，有效期均为 2026-09-09～09-22（首尾包含）；三条均核对严格突破、首次命中、同日去重与恢复重入、有效期前后不取数不推送，CLI 帮助与 E2E 规则选择同步覆盖。全局 launchd 节拍同步从 300 秒改为 180 秒，保留 09:59 补扫。

盘中临时规则同步（2026-09-07）：美迪西 `688202.SH <87.65元`，有效期 2026-09-07～10-06（首尾包含）；核对严格跌破、首次命中、同日去重与恢复重入、有效期前后不取数不推送，CLI 帮助与 E2E 规则选择同步覆盖。

2026-09-20方盛制药监控续期：旧规则 `fangsheng-reach-11-11-20260903-16` 已到期并退出默认监控与真实测试入口，历史定义和状态保留供审计。新规则 `fangsheng-reach-11-11-20260921-1012` 从下一交易日2026-09-21重新计满10个交易日，至2026-10-12（首尾包含；9月21、22、23、24、28、29、30日及10月8、9、12日），不追补9月17、18日。仍监控新浪实时 `603998.SH >=11.11元`，等于触发；首次已命中提醒、同日持续命中去重、回落线下再触达提醒。10月13日起停止该规则取数与推送；使用独立规则标识，不修改旧命中记录，沿用盘中每3分钟及现有钉钉、日历、新鲜度守卫，其他监控不变。

2026-09-16：`sector_adjustment_risk` 服务、盘后collector与正式HTML组装器形成单一信号源；同步 daily-review、模板README、market-tasks、INDEX与 docs/sector-adjustment-risk.md。无顶层CLI签名／schema／新调度／推送变更；专用报告工具要求 --input-by。后续改动需同步参数、来源验证、缺口语义及脚本/HTML测试。

## 触发条件

当你修改以下任何文件时，此规则自动触发：

- `scripts/db/cli.py` — CLI 子命令定义
- `scripts/db/migrate.py` / `scripts/db/schema.py` — schema 版本、显式迁移门禁与唯一索引契约
- `scripts/main.py` — 顶层命令注册（pre/post/schedule 等）
- `scripts/cli/backtest.py`、`backtest`、`scripts/backtest/`、`/api/backtest/` 与 `web/src/pages/BacktestWorkbench.tsx` — `market-tasks`、[回测协议](../../docs/backtest/README.md)、`test_cli_smoke.py` 及 `scripts/tests/backtest`。核对 JSON 限长、重复键、模式默认值、本次回执、归档版本、时点、本机访问、禁推和禁写业务数据。改动 `backtest scorecard`、`/api/backtest/scorecards`、`/api/backtest/scorecards/{score_id}` 或 `/api/backtest/scorecards/{score_id}/report` 时，同步核对归档全量验签、环境可见性、日期与时槽、名单缺口和页面脚本限制。固定查看入口与策略目录改动须同步检查报告目标、标准成绩选择、派生页失败回执、模型接入说明及 `test_report_home.py`。核对 `backtest signals`、`--sync-signals`、CLI 和 API 的 `standard_scorecard` 与 `signal_source`。用 `test_signal_history.py`、`test_signal_reader.py` 和 `test_course_archives.py` 验证原档和复算、事务回滚、T+10 及未来数据隔离，详见[信号历史库](../../docs/backtest/signals.md)。另查主项目晚间入口、同日钉钉摘要、原名单与复算分列、重复发送保护和真实送达状态，手工验证禁推。
- `scripts/analyzers/low_price_effect.py` / `scripts/collectors/market.py` / `scripts/generators/report.py` — 标准盘后低价股赚钱效应的价格分档、样本剔除、覆盖硬门、状态语义、YAML 与报告契约
- `scripts/cli/low_price_effect.py` / `scripts/services/low_price_effect_history.py` — 低价股历史补采、既有盘后信封原子更新、SQLite 双写、降级保护与趋势图断线契约
- `scripts/cli/emotion_leader.py` / `scripts/services/emotion_leader/*.py` — 连板启动、情绪核心晋级、前复权生命周期统计、波段判断、归档、打开高度节点联动与三档运行语义
- `scripts/collectors/market.py` 的 `prefetch_calendar*` / `scripts/services/calendar_sync.py` — 宏观日历 YAML 原子更新、SQLite 幂等同步、覆盖收据与 06:30 launchd 语义
- `scripts/cli/wechat_teacher_feed.py` — 微信公众号白名单 phase、归档、候选过滤与失败语义
- `scripts/cli/review_factors.py` / `scripts/services/trinity_factor/*.py` — 三位一体评分、人工确认、T+1 与影子指标语义
- `scripts/cli/tail_scan.py` / `scripts/services/tail_scan/*.py` — 尾盘实时筛选、逐票产业逻辑、证据边界与报告/推送语义
- `scripts/cli/daily_leaders.py` / `scripts/services/daily_leaders/*.py` — 每日最票候选的板块口径、属性、收敛上限、LLM 复核与确定性降级语义
- `scripts/cli/value_watch.py` / `scripts/services/value_watch/*.py` — 价值投资条件监控三层口径、事件账本去重、日历闸门与三档运行语义
- `scripts/cli/sector_crowding.py` / `scripts/services/sector_crowding/*.py` — 板块拥挤度、申万二级半年线/年线位置与近期价量共振标签语义
- `scripts/services/tail_scan/concept_context.py`，或 `scripts/providers/base.py` / `scripts/providers/tushare_provider.py` 中 `get_stock_concept_memberships` capability — 尾盘扫描当前归属与 T-1 热概念分层语义
- `scripts/utils/pattern.py` — 形态篇多头排列 / MACD 零轴状态 / 5·13 均量线阳放阴缩节奏纯函数（消费方：`pattern-scan`）
- `scripts/cli/pattern_scan.py` / `scripts/services/pattern_scan/*.py` — 形态篇四条件共振口径、主线复用、前复权与三档运行语义
- `scripts/api/routes/*.py` — API 路由定义
- `.agents/skills/**/*.md` — skill 文档本身（真源；`.cursor/skills/` 与 `.claude/skills/` 是 symlink 壳）

## 必须执行的检查清单

### 0. 先判断是否存在统一入口

更新 `.agents/skills/**/*.md` 时，优先检查仓库根目录 `Makefile` 是否已经提供等价入口：

- 检查优先写 `make check` / `make check-web` / `make check-scripts`
- 开发启动优先写 `make dev` / `make dev-api` / `make dev-web`
- 日常任务优先写 `make today-*`
- 若 `Makefile` 已提供别名，SKILL.md 示例里应优先展示 `make` 入口，再补充底层 `python3 main.py ...`

`INDEX.md` 里的依赖表仍保留真实底层 CLI/API，不要改成 `make` 目标名。

### 1. 检查 INDEX.md 是否需要更新

打开 `.agents/skills/INDEX.md`，逐行核对：

- [ ] 所有新增 CLI 子命令都已添加到依赖表
- [ ] 所有重命名的命令已在表中更新
- [ ] 所有删除的命令已从表中移除
- [ ] 核对项目技能清单时，确认 Raindrop 的 `instrument-agent` 和 `setup-agent-replay` 未重复安装到仓库的 `.agents/skills/`
- [ ] 新增 API 端点已添加到 API 依赖表
- [ ] `main.py` 新增的 `ingest/plan/knowledge` 命令已同步到相关 skill
- [ ] `review factor-*` 的双层评分、人工确认、严格 T+1、20 日影子指标及“不进入 TradeDraft”边界已同步到 `daily-review` / `sector-projection-analysis`
- [ ] 若命令已从“骨架”变为真实可执行，移除 `SKILL.md` / `INDEX.md` 中的“规划中/骨架”描述

### 2. 运行 Smoke 测试

```bash
make check-scripts
```

若仅需快速验证 CLI 签名，也可单独运行：

```bash
python3 -m pytest scripts/tests/test_cli_smoke.py -v
```

- 所有测试必须通过才算完成
- 若有失败，说明 skill 引用的命令签名已过期，必须同时修复：
  - `cli.py` 中的命令定义，或
  - `test_cli_smoke.py` 中的 `ALL_SKILL_COMMANDS`，以及
  - 对应 `SKILL.md` 中的使用示例

### 2.1 新增顶层 subparser 时必加 ARCHITECTURE_COMMANDS

**`scripts/main.py` 新增任何顶层子命令组**（如 `review` / `recommend` / `new-high` / `ingest` / `plan` / `knowledge` / `executions` 等），不仅要在 `INDEX.md` 加依赖行，**还必须**：

1. 在 `scripts/tests/test_cli_smoke.py` 的 `ARCHITECTURE_COMMANDS` 数组里**加参数化用例**，覆盖：
   - 子命令的所有 mode（如 `recommend daily` / `recommend weekly`）
   - 常用选项组合（`--dry-run` / `--lookback-days` 等）
   - 至少 1 条最简形式 + 1 条全选项形式
2. 这些用例由现有 `test_architecture_command_parseable` 跑参数化校验，仅做 `parser.parse_args()`，**不真实执行命令**
3. 验证：`pytest scripts/tests/test_cli_smoke.py -k <new-cmd> -v` 必须全绿

**为什么**：INDEX.md 写了新命令、SKILL.md 给了示例，但如果 argparse 实际签名不对（参数名错、required 漏标、subparser 没注册），Agent 调用就会失败。`ALL_SKILL_COMMANDS` 校验 `db` 子命令，`ARCHITECTURE_COMMANDS` 校验 `main.py` 顶层子命令，两者分工不能漏。

行业推荐项目（2026-05-16）G3 R12 实战：先在 `ARCHITECTURE_COMMANDS` 加 5 条 `recommend` 参数化 → 跑出 `invalid choice: 'recommend'` RED → 再去 `main.py` 注册 subparser → 验证 GREEN。严格按这个顺序走的项目内 CLI 永远不会出现"agent 调用失败但代码全绿"的悬空状态。

### 3. 检查受影响的 SKILL.md

根据改动内容，检查对应 skill 文档：

| 改动文件 | 需检查的 SKILL.md |
|---------|-----------------|
| `cli.py` 的 `add-note/add-industry/add-macro` | `record-notes/SKILL.md`；若改动老师观点成功/duplicate 收据或回查语义，同时检查 `cognition-evolution/SKILL.md`、`INDEX.md` 与两个 skill 的 `agents/openai.yaml`，保留“新建回查后自动提取候选、认知层写入再次确认”边界 |
| `cli.py` 的 `stock-resolve` | `record-notes/SKILL.md`、`portfolio-manager/SKILL.md` |
| `cli.py` 的 `holdings-*`（含 `--thesis-id` 关联语义）/ `watchlist-*` / `add-trade` / `blacklist-*` | `portfolio-manager/SKILL.md` |
| `cli.py` 的 `query-notes/db-search` | `daily-review/SKILL.md` |
| `.agents/skills/daily-review/references/html-report-template/assemble_report.py` 或多 Agent HTML chunks / anchors / `sector-labels` / 断板反馈 / `data-style-market-effect` / `data-style-low-price-effect` / `data-style-shock-feedback` / ETF 净申赎契约 | `daily-review/SKILL.md`、`daily-review/references/multi-agent-review.md`、`daily-review/references/html-report-template/README.md`、`INDEX.md` 与 `scripts/tests/test_daily_review_html_report.py`；正式布局核对 7 chunks / 15 anchors；断板反馈核对 `s3 data-board-break-feedback` 逐股时间轴与 `s4 data-style-board-break-feedback` 默认可见聚合逐项同源；④自动模块必须从盘后逐股池重算非 ST 10/20/30cm 总数、首板/连板/高度，北交所与 30cm 对账并显示最近最多 5 份可用归档；低价股模块必须只读报告日同日 `raw_data.low_price_effect`，展示 `<=10` 元总体及 `<=5` 元、`5～10` 元分档，严格校验样本与分项闭合，不得回退旧日；严重异动显示 T+1/3/5/10 已实现汇总；`partial/source_failed` 必须进入 ops 且不得写 0；`sector-labels` 核对唯一可见事实/判断汇总、折叠命中并集、MA144/MA233 与 10/20 共振固定口径、命中/不足计数逐行对账、`complete/partial/missing-data` 三态；ETF 核对净申赎估算额、核心宽基互斥归属与拆分标准化对账 |
| `scripts/collectors/market.py` 的盘后跨资产采集，或多 Agent HTML `s1` 的大势 / 大类资产 / 外汇掉期契约 | `market-tasks/SKILL.md`、`daily-review/SKILL.md`、`daily-review/references/multi-agent-review.md`、`daily-review/references/html-report-template/README.md`、`INDEX.md` 与对应 provider / collector / HTML 测试；核对独立的 `raw_data.cross_asset_quotes` 三项报价及源时间，按事实日插入大类资产证据并逐项披露缺口，保留 WTI/COMEX 黄金期货；核对 `main.py post` 工作日 20:00 同批写入 `post-market.yaml.raw_data` 的全球权益/中国风险映射/商品/波动率/利率五类与人民币即期/C-Swap，复盘优先盘后且旧归档才允许盘前回退并登记缺口；A50/黄金/原油/铜须优先取不晚于目标日的日期化日线，避免晚间下一期货交易日快照混入，A50 东财期指有限重试后仅允许用明确标注 `index_proxy`/`proxy_for` 的 XIN9 日期化代理、商品东财失败后须走新浪日期化备用，日期化源均失败才允许降级 fetch-only；唯一默认可见 `data-big-picture=verdict`、折叠层唯一 `data-cross-asset-context` 与 `data-rmb-fx-observation`、最近事实日 `data-as-of` 与报告日 `data-reviewed-through` 分离；大类资产每行须有可见主数值，fetch-only 不冒充来源交易日且会强制整表 partial；USD/CNY 买卖中值和 1Y C-Swap 须锁中国货币网域名、严格观察/抓取时间、定盘/报价语义与数值不变量；外汇单腿缺失时 partial 必须保留另一腿并显式标缺，partial/failed 均须在 `ops` 可见，禁止静默省略 |
| 多 Agent HTML `data-rmb-fx-chart`、`data-emotion-leader`、`data-emotion-change`、`data-emotion-height-chart` 或 `data-emotion-node` 自动模块 | `daily-review/SKILL.md`、`daily-review/references/multi-agent-review.md`、`daily-review/references/html-report-template/README.md`、`INDEX.md` 与 `scripts/tests/test_daily_review_html_report.py`；外汇图只消费已验证的中国货币网即期/1Y C-Swap 事实，按来源日去重并绘制最近 8～15 个同日工作日点，历史不足不补 0、不插值；情绪生命周期核对同日 JSON 的 status/coverage/refresh/计数/晋级/二板候选/前 12 只/source_errors，波段标 `[判断]`；情绪变化五段卡必须使用严格 T-1，固定展示阶段结论、止跌信号、新周期确认、代表个股、数据状态，阶段和定性标签标 `[判断]`，数字标 `[事实]`，严格 T-1、字段、样本或高度窗有缺口时保留 `partial/missing-data/未计算`，不得借更早日期或补 0；连板高度图按 `trade_calendar.date` 最近最多 20 个开放日对齐日报，至少 2 个有效日才绘图，确认空池才可记 0，缺日报/损坏/不可判必须断线并标 partial，不得补 0 或插值；情绪节点固定比较目标日与此前 20 个开放日非 ST 最高连板，高度对比标 `[事实]`、核心启动日节点候选标 `[判断]`，缺口必须显式 `missing-data`；五模块均由组装器注入，chunk 不得手写重复模块 |
| `cli.py` 的 `db backup/db migrate` 或 `db/migrate.py` / `db/schema.py` 的 teacher_notes provenance | `repo-maintenance-workflows/references/teacher-notes-v40-migration.md`、`record-notes/SKILL.md`、`INDEX.md`；保留停写→0600 完整备份→源快照 SHA 绑定→显式原子迁移边界，普通入口不得隐式跨 v39→v40 |
| `main.py` 的 `pre/post/schedule` | `market-tasks/SKILL.md` |
| `scripts/main.py` 的 `regulatory` / `cmd_post` 监管接线、`scripts/services/regulatory_overview.py`、`scripts/api/routes/regulatory_monitor.py`，或 provider/registry 的 `stk_alert` / `stk_shock` / `stk_high_shock` 行为 | `market-tasks/SKILL.md` + `INDEX.md` 中 `regulatory` CLI/API 行；必须核对三个 Tushare range 接口统一进入 `post_extended`、盘后派生 `regulatory_anomaly_overview`、原始空结果 `preserve_nonempty_on_empty`、总览状态 `complete/partial/failed`、来源状态 `success/empty/partial/failed/stale/late`、`[事实]` / `[计算]` 分层、沪市主板区间收益率差与深市主板/创业板/科创板逐日偏离累加的分板块口径、上市后前 5 个无涨跌幅限制日排除、确认严重异动后的下一开放日重置与缺日 `partial`、`today/next_day` 理论触发涨幅/价格/涨跌停可达性、旧 `/api/regulatory-monitor` 兼容与新 `/api/regulatory-monitor/overview?date=`、辅助失败不阻断 `cmd_post`，以及手工写入必须显式 `--input-by`；不得仅凭 API 契约宣称前端已完成改造 |
| `main.py` / `scripts/cli/wechat_teacher_feed.py` / `scripts/services/wechat_teacher_feed/` | `market-tasks/SKILL.md`、`record-notes/SKILL.md`、`record-notes/references/ingestion-rules.md`、`INDEX.md` 与 `AGENTS.md`；保持“采集只落 manifest、按 digest 确认后才 add-note、默认不入池”边界 |
| `scripts/analyzers/low_price_effect.py`、`scripts/collectors/market.py` 的 `low_price_effect` 接线、`scripts/generators/report.py` 的低价股章节、`scripts/cli/low_price_effect.py` 或 `scripts/services/low_price_effect_history.py` | `market-tasks/SKILL.md` + `INDEX.md` + `AGENTS.md` / `CLAUDE.md`；核对复用 `main.py post` 工作日 20:00 单一调度、未复权收盘价≤10元并拆≤5元/5～10元、剔除 ST/退市与沪深 B 股、个股等权与成交额单位、真实涨跌停名单、全市场相对中位、行情代码唯一/有效行≥4000/有效率≥98%硬门、ST 空/失败整块 `source_failed`、涨跌停/成交额辅助缺口只降级 `partial`、YAML/raw-data 双写与报告可见、来源失败不伪装样本0；历史专用入口必须显式 `--input-by`，只调用四个必要源，原子更新既有信封并复用 dual-write，刷新降级不覆盖完整旧事实，趋势只连 complete 点且不补0，不触发推送/持仓/关注池/监管；不写独立业务表/计划层/关注池、不输出买卖建议 |
| `scripts/main.py` 的 `prefetch-calendar`、`scripts/collectors/market.py` 的 `prefetch_calendar*`、`scripts/services/calendar_sync.py` 或 `scripts/providers/akshare_provider.py` 的 `get_macro_calendar*` | `market-tasks/SKILL.md` + `INDEX.md` 中 `prefetch-calendar` 行 + `AGENTS.md` / `CLAUDE.md` + `deploy/launchd/README.md`；核对单日来源异常不伪装成健康空、区间任一日失败则 fail-closed、YAML 同目录原子替换、SQLite `(date,event)` 幂等、人工来源不覆盖、显式 `--input-by`、未来 7 日覆盖不足 `partial` 非零退出，以及 06:30 早于 07:00 盘前且模板未经确认不自动安装 |
| `scripts/main.py` 的 `cmd_post` new-high 接线、`scripts/cli/new_high.py`、`scripts/services/new_high/` 或 `scripts/utils/trade_date.py` 的 new-high 日历语义 | `market-tasks/SKILL.md` + `INDEX.md` 中 `new-high` 行；须核对复用 `today-post` 工作日 20:00 单一调度、无独立 launchd/APScheduler、只写两表及目标日报告且不自动推送、schema/基线相等/自然日日历完整、行业源非空、有效行情绝对地板、重复/有效 join/复权宇宙/申万覆盖/相邻日市场数门禁、按开放日动态升序补缺、canonical 只追加、单日同事务、`BEGIN IMMEDIATE` 二次查重 + 尾日 CAS、成功前缀与失败续跑、目标日报告原子替换及 `already_complete` 损坏自愈、手工 `daily` 连续协调/`backfill` 强刷年度日历且拒绝跳过尾日后开放日/历史更正须重建后缀、失败隔离且不阻断 margin 的完整契约 |
| `scripts/cli/trend_leader.py` 或 `scripts/services/trend_leader/` | `market-tasks/SKILL.md` + `INDEX.md` 中 `trend-leader` 行 + `AGENTS.md` / `CLAUDE.md`；必须核对自动申万主线最近最多 3 个有效集中度快照（空/全部 UNCLASSIFIED 不计）、2～3 条至少命中 2 次/仅 1 条命中 1 次、`--sectors` 绕过稳定门、默认 `hybrid` LLM 失败关闭概念并标 `fallback_l2`、显式 `hybrid --no-llm` / `l2+concept` 机械分支、报告快照数/门槛/来源/LLM 状态、本地 MD 先原子落盘再推送、dry-run 零报告写入及不回溯清理历史池边界 |
| `scripts/cli/monthly_pattern.py`、`scripts/services/monthly_pattern/`、`monthly_pattern_*` schema/migration，或 provider 的 `get_market_monthly_quotes` / `get_financial_snapshots` capability | `market-tasks/SKILL.md` + `INDEX.md` 中 `monthly-pattern` 行 + `AGENTS.md` / `CLAUDE.md` + `deploy/launchd/README.md`；必须核对只用完成月、月线与 `adj_factor` 前复权、股票基础资料 `L/D/P` 全状态按 `list_date/delist_date` 还原历史 as-of 外部宇宙并用 `monthly_pattern_bar_manifests` certified 收据认证覆盖、供应商新旧影子代码重复仅在同交易所+完整有效月线九字段/复权一致+唯一 canonical 对应+窗口内无角色反转/链式映射时抑制并留版本化 manifest 收据，缓存复用校验九字段摘要并将持久化六字段+复权逐项对照 canonical bar，schema/摘要/计数/事实任一损坏即 cache miss（否则 fail-closed，不拼接分段行情或迁移旧 episode）、公告日 as-of 财务（同公告日修订按内容哈希追加且无法证明公开日时从首次观测日起可见；年报 verified / 中报仅 pre_screen）、三策略及历史行业无 as-of 时题材 fail-closed、基本面 verified 下一严格完成月确认、active/risk 严格重入资格、连续两完成月跌破 MA5 才进入 exited 终态并保留 episode 历史、申万二级成交额稳定前排仅标 `[判断]`、五表、所有 daily/backfill 写入口显式 `--input-by`、裸/`--no-push`/`--dry-run` 三档、backfill/pool 边界、每月 2 日 23:10 per-task launchd 单次调度且休眠错过可接受，以及不写 TradeDraft/TradePlan/关注池、不提供买卖建议 |
> 月度模式日报评分变更还必须核对：全量技术候选只计数、财务 verified 才可入榜；同股多策略去重后的固定 100 分权重与确定性排序；Top10 按申万二级聚合且板块内降序、Top3 排除 risk/行业冲突/低完整度；`daily_basic` 必须目标日前最近成功且不超过 7 天、覆盖≥90%，金融 PB 与非金融 PE(TTM) 优先及同行业同指标最少 5 个样本；合同负债/研发投入按行业适用，缺失不冒充失败。该层只能改变日报与推送展示，不得改变 pool 状态机或计划层。
| `scripts/services/monthly_pattern/indicator_watch*.py` / `monitor_daily.py` 或 `monthly-pattern monitor*` CLI | `market-tasks/SKILL.md` + `INDEX.md` 中 `monthly-pattern monitor` / `monitor-daily` 行 + `AGENTS.md` / `CLAUDE.md` + `deploy/launchd/README.md`；必须核对只读复用 certified 完成月、不自动补采/不回退旧月，最新完成月 as-of 宇宙与 certified `universe_count` 精确对账后区分合法退出与缺尾月，并覆盖整窗无 bar 的在册代码；五阳与初始 MA5 支撑只认完成月，目标月仅在 T 日前复权坐标下以前四个连续自然月月末收盘 + 当前 T 日收盘计算动态 MA5 当前资格硬门，`support_held=True` 才能进主清单，`False` 必须单列等待且不得被日/周 MACD 共振越过，`None` 必须单列不可判并把运行标为 `partial`，也不得用 as-of 目标月新增完成月种子；等待桶仅为同一目标月的无状态日频快照，跨月保留期限未定义前不得持久化成永久池；默认日期遵守上海 15:30 收盘安全线，目标日之后的日线/周线不得进入历史结果，日线与周线统一用 T 日前复权锚，MACD `above_zero` 与 `bullish_on_zero` 分开，5/13 均量只标现有系统辅助口径，目标日 ST 身份与可选行业/简称解耦且空/非法 ST 结果 fail-closed，历史行业无 as-of 时标未知，关键源缺失分 `blocked/partial` 而非正常空候选；手工 `monitor` 默认不落文件、不推送、不挂调度，只有显式 `--save-report` 才写本地 Markdown；自动 `monitor-daily` 禁止截断，只在当前已收盘开放日运行，初始化/日历/只读库故障也要落 blocked 健康收据，日历未确认时只落本地 pending 且不得推送；显式历史日默认仅预览且永不推送，只有同时带 `--no-push` 才保存并推进基线；日期文件只作 latest 摘要，每次调用须追加不可覆盖的 planned/delivery/final 审计 JSON，以本地原子快照+pending/sent 账本实现 complete 基线差异和事件流 at-least-once 通知，partial/blocked 不推进股票基线且健康指纹包含所有缺口身份/原因（含 `insufficient_history`）、首次完整快照与完成月翻页不制造批量事件；独立 launchd 用无时区 15 分钟 tick，由 runner 只在上海工作日 19:10（含）至 19:25（不含）执行一次，不进 schedule/APScheduler；两者均不改月线七表/池、不要求 `--input-by`、不写 TradeDraft/TradePlan/关注池、不提供买卖建议 |
| `scripts/cli/tail_scan.py` 或 `scripts/services/tail_scan/` | `market-tasks/SKILL.md` + `INDEX.md` 中 `tail-scan` 行 + `AGENTS.md` / `CLAUDE.md`。核对 Astra high 与 Antigravity CLI 兜底、并发上限、共享时限及分场统计 |
| `scripts/cli/daily_leaders.py` 或 `scripts/services/daily_leaders/` | `market-tasks/SKILL.md` + `INDEX.md` 中 `daily-leaders` 行 + `AGENTS.md` / `CLAUDE.md`；核对历史最票仅作对照、当日来源独立入选、容量标签不冒充趋势验证及新旧稿口径标记；核对申万二级板块口径、语义属性与板型分离、同板块同属性唯一、最终最多 15、LLM 失败仍按相同硬约束兜底，并保持展示内代码解析、非法后缀及显式代码冲突 fail-closed |
| `scripts/cli/emotion_leader.py` 或 `scripts/services/emotion_leader/` | `market-tasks/SKILL.md` + `INDEX.md` 中 `emotion-leader` 行 + `AGENTS.md` / `CLAUDE.md`；核对二板候选、三板/高度前二晋级、ST 排除、停牌日期间隔但高度逐级递增、人工第 5 步核心只读合并、启动日前收盘基准、全 OHLC 前复权、波段 `[判断]`、归档只改展示、此前 20 个开放日完整高度窗与 `height_breakthrough` 三态、打开高度 `[事实]` 与启动日节点候选 `[判断]`、增量刷新、`--full-refresh`、`ok/partial/source_failed` 及 dry-run/json 零写入 |
| `scripts/utils/pattern.py`，或 `scripts/cli/pattern_scan.py` / `scripts/services/pattern_scan/` | `market-tasks/SKILL.md`（形态篇小节）+ `INDEX.md` 中 `pattern-scan` 行 + `AGENTS.md` / `CLAUDE.md`；核对四条件缺一不可（多头排列严格递减、`zero_axis_bullish`=DIF 与 DEA **同时**>0 且 DIF>=DEA 而非只看 DIF、放量阳占比≥50% 且「放量阳→缩量阴」≥1 组且放量阴打断待成组、近 20 交易日未加速复用 `trend_leader.detectors.accel_threshold` 不得复制口径）、默认复用同日串阳首阴报告已归档的主线板块与概念裁决及降级状态，缺档或无扫描范围标 `source_failed`；自定义范围仅截取已入选项，串阳首阴报告归档的主线数据缺口一并继承、**均量线用 `vol` 且窗口 5/13**（区别于 `ma-breakout` 的成交额 5/10，两套故意不复用）、**前复权须 `apply_qfq(keys=OHLC_PRICE_KEYS)` 含 open**（判阴阳要 close/open 同坐标系，只复权 close 会在除权日把阳线判成阴线）且因子缺失整票剔除不硬算、两个 worker 有界并发但每票调用顺序/次数与输入结果顺序不变、样本不足与「形态不满足」分开计数不折叠、全宇宙取数失败必须 `source_failed` 不得报成空池、报告须声明前复权口径与「形态成立不等于应当买入」、排序为成交额降序非形态强弱排名、无池无状态不写库、22:45 per-task launchd 单一调度不进 `schedule`/APScheduler；回归 `scripts/tests/test_pattern.py` |
| `scripts/cli/ma_breakout.py` / `scripts/services/ma_breakout/` / `deploy/launchd/com.alyx.tradesystem.ma-breakout.plist` | `market-tasks/SKILL.md`（ma-breakout 小节）+ `INDEX.md` 中 `ma-breakout` 行 + `AGENTS.md` / `CLAUDE.md` + `deploy/launchd/README.md`；核对仅保留工作日14:50尾盘快照、CLI 14:45～15:00 且上海当日/交易日守卫、历史完成日线+当日实时价/累计成交额合成（新浪元→Tushare千元）、实时日期/新鲜度、`partial` 与 `source_failed` 分离、不回退上一交易日、不恢复21:35收盘版、不写SQLite/计划层/关注池；回归 `test_ma_breakout_{scanner,cli,launchd}.py` |
| `cmd_post` 逐证券融资融券明细 | 核对事实日、分页及沪深北覆盖，区分当日取数与前一开放日的披露重查，失败应保留旧回执。 |
| `scripts/cli/morning_brief.py` 或 `scripts/services/morning_brief/` | `market-tasks/SKILL.md` 盘前早报小节、`INDEX.md`、`AGENTS.md`、`CLAUDE.md` 和 `deploy/launchd/README.md` 同步维护隔夜行情及金十要闻的取数窗口、缺口、输出和定时入口。验证新生成早报跳过全市场公告，旧报告仍可查看。 |
| `scripts/cli/intraday_monitor.py` 或 `scripts/services/intraday_monitor/` | `market-tasks/SKILL.md` + `INDEX.md` 中 `intraday-monitor` 行 + `AGENTS.md` / `CLAUDE.md` + `deploy/launchd/README.md`；核对原有单标的规则语义不漂移；`value_mode=daily_pct_change` 必须用同一实时回包的最新值与昨收自行计算并稳定浮点边界，等于阈值不误触发，昨收/时间/布局缺证据 fail-closed；动态 `previous_close_ma` 必须由只读开放日历精确锁定样本、日线与复权因子逐日对齐并前复权，缺证据 fail-closed；横截面 `limit-up-amount-100b-before-1000` 精确为上海 `09:30<=quote_time<10:00` 最新价达到正式涨停价且累计成交额 `>=100亿元`，覆盖主板/ST/双创/北交所分币舍入、基金排除、沪深前五开放日及北交所首日无涨跌幅限制排除、同股当日一次；部分响应/时点不可判必须 `partial` 且已确认命中仍推，重复行情/多 active rule 不漏不重；保留行情失败重试一次、独立 pending/sent 状态、失败同日及窗口后重试、跨日过期、每3分钟+09:59补扫与双状态 transition guard（部署时分两次调用兼容旧 guard）；`e2e-test` 仍只验证单标的且必须单独授权；全链路不写 SQLite/计划层/持仓/关注池、不构成买卖建议 |
| `scripts/cli/intraday_summary.py` 或 `scripts/services/intraday_summary/` | `market-tasks/SKILL.md` + `INDEX.md` 中 `intraday-summary` 行 + `AGENTS.md` / `CLAUDE.md` + `deploy/launchd/README.md`；核对默认精简正文、MD/HTML 事实回读兼容、钉钉短列表附个股波动上行和下行各五只、缺口可见及两份报告落盘后才入 pending；核对 09:30/13:00 基线与八个半小时推送槽位、只读交易日历 fail-closed、全市场≥4000且行情覆盖≥95%、当日/10分钟新鲜度、价格与累计成交额两点差分、午休不跨窗、宽基/申万缺失只降级对应段、上一槽位缺失须标 partial/未计算、报告先落盘且 pending 成功后才记 sent、同槽位去重与跨日过期、三档运行、独立 launchd 槽位后5分钟窗口；不写 SQLite/计划层/持仓/关注池、不预测方向、不构成买卖建议 |
| `scripts/cli/value_watch.py` 或 `scripts/services/value_watch/` | `market-tasks/SKILL.md` + `INDEX.md` 中 `value-watch` 行 + `AGENTS.md` / `CLAUDE.md`（reference 详情在 `market-tasks/references/market-observability.md`）；核对三层口径（红利回撤 episode 档位+2pp 迟滞 / 卖出阶梯 `entry_price`+`entry_date` 身份键与 `insufficient_identity` / 稀缺周线粘合+MACD 同周与 2 完成周失效）、`sent_events` 事件账本首发去重（enter 需仍成立、exit 迟到必补）、strict 日历闸门（目标日=最新已收盘交易日才推、blocked 不推）、陈旧守卫 `stale_source`、三档运行（裸/`--no-push`/`--dry-run` 全内存）与 21:45 per-task launchd 单一调度 |
| `scripts/cli/sector_crowding.py` 或 `scripts/services/sector_crowding/` | `market-tasks/SKILL.md` + `market-tasks/references/market-observability.md` + `INDEX.md` 中 `sector-crowding` CLI/API 行；核对申万 L2-only、当日采集按 `is_pub` + 可观察行情有效期构造目标日 as-of 宇宙，分类表双读一致并过已验证总码/发布码基线、回填使用自然日完整的 SSE 开放日独立脊柱，错码/越界/非开放日、有效期内空码及首端/内部/末端缺日均 fail-closed，空探针须连续3次稳定且合法生效前/退出后空窗不误杀；明确 `index_classify` 无官方生效/退出日导致的首末有效日推断边界；目标日可信 as-of 宇宙优先，遗留或脏元数据快照继承最近可信宇宙、全程无可信时按窗口内历史观察并集保守兜底，部分缺失 `status=partial`/全缺 `status=missing_l2` 且保留缺失项为 `null`、`close>MA144/MA233` 半年线/年线上 `[事实]`、最近10个交易快照日内 close/amount 同日双创此前20个交易快照日新高的价量共振 `[判断]`、最近事件证据、数据不足三态、读取时现算不落派生值、标签 GET 使用 SQLite `mode=ro` 且请求期不迁移，以及 API/Web 对齐 |
| `scripts/cli/macro_flash.py` 或 `scripts/services/macro_flash/` | `market-tasks/SKILL.md`（宏观快讯速读小节）+ `INDEX.md` 中 `macro-flash` 行；保留"只归档不入库、入库须走 record-notes 确认再 `db add-macro`"边界，以及独立 launchd（交易日盘后 20:00 / 周日 22:00 回溯 54h）不进 `main.py schedule`、同日 complete 幂等跳过、`show` 仅 complete+sha 校验通过才展示正文的语义 |
| `scripts/services/tail_scan/concept_context.py`，或 provider 的 `get_stock_concept_memberships` capability | `market-tasks/SKILL.md` + `INDEX.md` 中 `tail-scan` capability/消费者/字段用途 + `AGENTS.md` / `CLAUDE.md`；必须核对当前 `type=N` 快照（非历史 as-of）与 T-1 热概念分层、共享容器过滤、报告 5 个/2 个上限、完整归属不进粗分/PK、兼容热字段语义，以及 `source_failed` / `coverage_failed` / `member_failed` / `missing` 状态不混淆 |
| `scripts/utils/llm_cli.py` 或 LLM CLI/env 语义调整 | `market-tasks/SKILL.md` + `INDEX.md` 中 recommend/research-digest/cognition-digest 行 |
| `scripts/workflows/research-digest-workflow.mjs` / `scripts/workflows/huibo_helper.py` / 慧博 Antigravity 诊断语义调整 / `HUIBO_REPORT_PDF_DIR` 下载归档目录约定调整 | `market-tasks/SKILL.md` + `INDEX.md` 中 research-digest workflow 行 |
| `main.py` 的 `ingest *` | `ingest-inspector/SKILL.md` |
| `main.py` 的 `plan *` | `plan-workbench/SKILL.md` |
| `main.py` 的 `knowledge add-note/list/draft-*` | `knowledge-to-plan/SKILL.md` |
| `main.py` 的 `knowledge cognition-* / instance-* / review-*` | `cognition-evolution/SKILL.md`（若涉及观点结构化字段、`feedback_action` 或 `evolving_views_json` 聚合，也同步 `INDEX.md` 中 cognition-evolution / `/api/cognition/instances` 说明） |
| `main.py` 的 `executions import / list / audit-export` | `portfolio-manager/SKILL.md`（券商成交流水事实层，与 `db add-trade` 复盘维度分离） |
| `main.py` / `scripts/cli/review_factors.py` 的 `review factor-*`，或 `scripts/services/trinity_factor/` | `daily-review/SKILL.md`、`sector-projection-analysis/SKILL.md`、`INDEX.md` 与 `AGENTS.md`；必须同步独立客观来源族，`style_regime.board_break_realization` 只接受日期/覆盖/计数可对账的完整 `ok` 断板反馈，`partial/source_failed` 不计入；并精确区分 `promotion_realization` 仅校验 outcome 评分日、`prior_core_feedback` 显式 `popularity_provenance` 优先且非法 / 错位即拒绝、仅 provenance 键缺失的历史数据允许用同一 `promotion` 日期元数据 fallback；Step 5 人工最票 / 自动 leader 只能作 context 且不得抬高证据质量；同时保留评分/确认/回验仅接受开放交易日、每次 score（含 cache hit）追加 request audit 且 `input_by` 不进 cache key、主因子受控证据卡进入第 2 层、确认原子重建证据摘要并拒绝陈旧 run、后续评分输入写入自动清除旧决定、来源感知严格 T+1、canonical run 指标、append-only retry 与“不进入 TradeDraft/TradePlan”边界 |
| `scripts/cli/executions.py` 任意改动 | `portfolio-manager/SKILL.md` + `INDEX.md` 中 `executions ...` 行 |
| `scripts/services/broker_executions/` 任意改动 | `portfolio-manager/SKILL.md`（若行为契约变更）；任何 schema 字段/UNIQUE 调整还需同步 `INDEX.md` |
| `scripts/services/trade_thesis/` 或 `scripts/db/schema.py` 中 `trade_mode` 语义/枚举调整 | `portfolio-manager/SKILL.md` + `INDEX.md` 中 `thesis-*` 行 |
| 仓库维护工作流、CLI/API 对齐、巡检、文档/索引同步 | `repo-maintenance-workflows/SKILL.md` 保留边界与验证，细节按需读取其 `references/maintenance-checklist.md`；诊断、Review 与巡检默认只读，授权修复按范围验证 |
| `api/routes/review.py` | `daily-review/SKILL.md`、`sector-projection-analysis/SKILL.md`（含 `POST /api/review/{date}/to-draft` 时也检查 `plan-workbench/SKILL.md`；若预填字段语义调整，如 `lead_stock` / `emotion_leader` / `capacity_leader`，或保存字段标准化语义调整，同步 Skill 文案；`step5_leaders` 身份校验失败必须返回 422，并原子回滚复盘与 tracking 写入） |
| `api/routes/review_factors.py` | `daily-review/SKILL.md`、`sector-projection-analysis/SKILL.md` 与 `INDEX.md`；评分/回验/metrics 路径必须与 `review factor-*` CLI 共用 service 语义 |
| `api/routes/planning.py` 中 `/api/plans/*` | `plan-workbench/SKILL.md` |
| `api/routes/planning.py` 中 `/api/knowledge/*` | `knowledge-to-plan/SKILL.md` |

> `monthly-pattern monitor` 还必须保持完成月种子的 AND 三态短路契约：结构损坏优先 `blocked`；月内复权形态未知但已有其他可信硬门失败时归 `not_matched` 并计 `shape_short_circuited_not_matched`；仅结论真正依赖未知形态时计 `blocked_price_shape`，且重分类不得扩大 `matched` 集合。

> `monthly-pattern facts-backfill` 必须同步 `market-tasks/SKILL.md`、`INDEX.md`、`AGENTS.md`、`CLAUDE.md` 与 `deploy/launchd/README.md`：dry-run 必须从严格只读连接复制到内存并先生成确认哈希，partial 仍给信息性预览；收据哈希须绑定 raw/manifest/既有派生事实水位，真实写入只接受同一重算收据且 unresolved/截断/漂移均为 0，并在 `BEGIN IMMEDIATE` 写锁内再次复核；A 股选股宇宙须显式排除并审计 B 股，五个主分类与种子数必须守恒；日线手/千元须换算为月线股/元后交叉验证，raw 月末复权因子也须一致；全市场月线源通过 as-of 覆盖门后才可证明 `certified_no_trade`，且证据哈希须绑定全市场月线与历史宇宙完整排序行摘要。确认后仅可在同一事务内运行派生两表专用 schema ensure，表、索引、防改触发器按 SQL 指纹验签，禁止从该入口调用全库 migrate；只追加独立派生事实与审计行，DDL 与事实共同回滚，禁止覆盖 raw 五表或把 `certified_no_trade` 合成为价格。

### 3.1 检查 `agents/openai.yaml` 是否仍匹配

若受影响的 skill 目录中存在 `agents/openai.yaml`：

- [ ] `display_name` 仍与 skill 目标一致
- [ ] `short_description` 仍能准确概括当前 SKILL.md
- [ ] `default_prompt` 仍显式引用 `$skill-name`
- [ ] 若 SKILL.md 已明显改义，重新生成或更新 `agents/openai.yaml`

### 4. 验证报告（每次修改后输出）

```
Skills 同步检查结果：
- [✅/❌] INDEX.md 已更新
- [✅/❌] test_cli_smoke.py 全部通过
- [✅/❌] 受影响的 SKILL.md 已检查并更新（如需）
- [✅/❌] 受影响的 agents/openai.yaml 已检查并更新（如需）
```

### 次新股赚钱效应盘后同步检查

修改 `analyzers/ipo_effect.py`、`collectors/market.py` 或对应盘后渲染时，同步 `market-tasks/SKILL.md`、`INDEX.md` 与 `AGENTS.md` 的 `raw_data.ipo_effect` 契约：1～365/183/90自然日、剔除上市首日/ST/退市/B股，5开放日对照、沪深子组、等权日收益/开收盘表现、覆盖缺口与成分明细。复用20:00单一调度和 `daily_market` 信封，不新增业务表；回归 `test_ipo_effect.py` 与盘后专项测试。

## Rules 文件真源 + IDE symlink 壳同步

`.agents/rules/<rule>.md` 是真源，`.claude/rules/<rule>.md` 与 `.cursor/rules/<rule>.mdc` 是 symlink 壳（让两个 IDE 都能加载到真源）。

### 新增 / 重命名 / 删除 `.agents/rules/` 文件时必须的连带操作

| 操作 | `.agents/rules/` | `.claude/rules/` | `.cursor/rules/` |
|---|---|---|---|
| 新增 `<rule>.md` | `git add .agents/rules/<rule>.md` | `ln -s ../../.agents/rules/<rule>.md .claude/rules/<rule>.md && git add` | `ln -s ../../.agents/rules/<rule>.md .cursor/rules/<rule>.mdc && git add` |
| 重命名 `A.md` → `B.md` | `git mv .agents/rules/A.md .agents/rules/B.md` | 删旧 symlink + 建新（路径变了） | 删旧 + 建新（文件名 + 扩展名都变） |
| 删除 `<rule>.md` | `git rm .agents/rules/<rule>.md` | `git rm .claude/rules/<rule>.md` | `git rm .cursor/rules/<rule>.mdc` |

### 验证

```bash
python3 -m pytest scripts/tests/test_agent_symlinks.py -v
```

测试覆盖：
- `.agents/` 真源目录存在
- `.cursor/skills` 与 `.claude/skills` 是符号链接指向 `.agents/skills/`
- `.agents/rules/*.md` 都有对应的 `.claude/rules/<>.md` 与 `.cursor/rules/<>.mdc` symlink

`pre-push` hook 也跑全套 pytest，会兜底 catch；但**别依赖 hook，新增 rule 时主动建好三处**，否则会被 pre-push 拒推 + 需要补一个 amend/follow-up commit。

### 同时必须做的两件事（容易遗漏）

1. **在 `CLAUDE.md` + `AGENTS.md` 的"AI 协作规则"表格里加索引行**：写明该规则的"作用"，让 agent 启动时能看到规则存在。
2. **如果新规则涉及代码触发条件**（如"修改 X 文件时触发 Y 检查"），考虑加进现有规则的 globs / 触发条件章节，或建明确触发链。

参见 [[karpathy-behavior]]（精准修改、清理影响面），[[implementation-plan]]（计划阶段的范围声明）。

## 背景说明

AI Agent（Claude Code / Codex / Cursor）通过 `.agents/skills/` 中的文档了解如何调用 CLI 和 API（`.cursor/skills/` 与 `.claude/skills/` 是 symlink 壳）。
如果 CLI 签名或 API 接口变更而 skill 文档未更新，Agent 将生成错误的命令，导致数据写入失败。
尤其是 `scripts/main.py` 中新增的 `review`、`ingest`、`plan`、`knowledge` 命令组，以及 `api/routes/review_factors.py` / `planning.py` 中的复盘评分、计划和资料接口，会直接影响影子评分 / observation / draft / plan / 采集诊断的协作流。
此规则确保每次底层变更时，skill 文档始终与实际接口保持同步。

### 2026-09-16 板块相关性重复行情修复

sector-correlation 同步核对：同日同值涨跌幅重复行折叠且审计计数；同日冲突序列剔除并展示 partial 缺口。`daily --no-push --input-by USER` 落库并打印、不推送，`--dry-run` 不落库不推送；请求者写入快照 meta。 回归 collector、CLI、service、formatter 及 CLI smoke；原21:15调度保持。


- 历史天量：`python3 scripts/main.py volume-record daily --date YYYY-MM-DD --input-by USER [--metric both|volume|amount] [--no-push] [--dry-run] [--json]`，默认成交量/成交额分别核验上市以来严格新高，随20:00盘后既有调度归档并推钉钉；简洁名单、倍数与双创结果，一句缺口提示，详细诊断留本地。`volume-record push --date YYYY-MM-DD --input-by USER`只补发归档、相同内容去重。完整契约见`.agents/skills/market-tasks/SKILL.md`历史天量章节；只写`data/reports/volume-record/`报告/基线/回执，不写业务库或池计划。


2026-09-23：发布板块增量归因、趋势放量回踩及每日复盘HTML集成。沿用20:00盘后与21:30趋势扫描，新增按日 review.json 并绑定同日Markdown；②板块/⑤龙头由正式组装器消费，缺失与失败明确进入ops，不新增调度。说明见 docs/sector-increment-and-trend-evidence.md。

2026-10-29 七天横盘不创新低故障修复：Tushare 镜像客户端固定向根地址按请求体接口名路由，兼容 SDK 1.4.25 追加接口路径的变化；HTTP/协议错误不得降成空表，初始化须返回有效目标日历。证券宇宙、日线和复权接口失败保留来源错误（隐藏上游账户链接），不再被 `rows:0` 覆盖；真实空结果仍接受原数量/覆盖硬门。手工补跑使用 `no-new-low daily --date YYYY-MM-DD --no-push --input-by USER`，定时入口请求者默认 `launchd`，报告记录 `input_by`。

| 触碰路径 | 同步要求 |
|---|---|
| `scripts/cli/no_new_low.py` 或 `scripts/services/no_new_low/` | `market-tasks/SKILL.md`（七天横盘不创新低小节）+ `INDEX.md` 中 `no-new-low` 行 + `AGENTS.md` / `CLAUDE.md` + `deploy/launchd/README.md`；核对最近 8 根有效 K 线首根为基准、后续 7 根前复权 low 不低于基准（相等允许、停牌不占根数），并同时满足总振幅≤12%、收盘相对锚点最大偏离≤8%、期末净漂移≤±5%，排除台阶式上涨/大幅冲高回落；目标日 as-of 证券宇宙与 ST/退市/B 股排除、全市场批量行情/复权逐日唯一性/有效行/联结率/覆盖率硬门、`source_failed` 不得写成空池、申万二级当前成分快照列入 Markdown/钉钉/全量 JSON 但不进筛选/强池/PK 且缺失显式 `partial/source_failed`、全量候选 JSON 与按横盘收敛事实预截最多 12 只/66 场事实卡 PK（成交额仅最后破平）、排序按胜场→同胜场组直接交手胜场→横盘事实且完全同证据共享名次（代码只稳定序列）、PK 禁止奖励区间上涨/低点大幅抬高/相对强度、熔断不伪造名次、报告先落盘后推送、三档运行与 `--no-llm`、无池无状态不写 SQLite/持仓/关注池/认知/计划层、工作日 23:20 独立 launchd |

发布审查补充：日历窗口逐自然日核验完整性；行情与复权代码在数值过滤前独立查重；模型返回非法 winner 类型按无效对局处理，不得打断报告归档。


2026-10-30：情绪核心分区改为 current-history-v1，人工优先权含确认日起5开放日、近期涨停10开放日；HTML v2当期/历史各12只，待核验独列，复用tracking.py与完整交易日历。组内高度优先于有效人工身份，历史人工名单不再占当期名额；到期仅取消优先权、不删除确认记录。同步market-tasks、daily-review、模板README、INDEX及分区/缓存/正式校验测试；保留旧v1验收、partial/source_failed与真实缓存指标日期。该规则取代旧人工确认永久加权和混合前12口径。

## 2026-10-30 复盘图形与逐股名单

正式 HTML 组装器内嵌16类本地图形及可选的3张当日摘要配图；没有图片时正常生成。行业/热门题材五日涨停热力图、板块内部涨跌、封板时刻、梯队去向与滚动新高名单均保留股票名称和代码及来源口径。身份来源通过 `visual_identity_sources_<日期>.json` 与正式新高 manifest 逐项重算核验；来源缺失/失败、未收录、真实0分开展示。题材原榜计数不由部分名单重算：同日成员仅 `is_new=Y` 确认，N排除、缺失状态单列关联线索；涨停原因标签匹配保留原文与规则，不能称完整成员。图形服务只读，无业务写入或推送。详见 [图形规范](../skills/daily-review/references/html-report-template/visuals.md)。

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

- 2026-11-03 课程证据三期：盘后同批保存当日题材启动证据；固定前日题材涨停样本计算次日反馈；趋势日报复用已有行情/因子展示单板回撤、低开、一价和MA穿线。正式复盘②/⑤来源重算，缺失不补0，不改变选股、池状态或计划。main保持既有90自然日日线窗口及在池对象复权取数，未入池候选若缺因子则独立降级，不为新卡新增请求。见 `docs/theme-launch.md` 与 `docs/limit-pullback-evidence.md`。

- 2026-11-03 同步用户已确认偏好：后续仅做会话内独立审查，重点改动两名内部审查者，不再启动外部审查服务或为旧外部审查门请求授权。规则真源 `.agents/rules/post-dev-review.md`。

2026-11-03收盘后新增泛亚微透（688386.SH）临近46.56元监控：`fanya-micro-near-46-56-20261104-10`，从下一开放日2026-11-04至11-10首尾包含，共5个交易日，11月11日起停用。沿用固定价格附近口径46.56元±1%（46.0944～47.0256元，含边界），不是均线，也不要求只从上方接近。新浪实时取数，盘中每3分钟检查、触发推钉钉；每个交易日首次新鲜行情已在区间内提醒，当日持续在区间内去重，离开后再进入可重推。复用现有当日/10分钟/未来2分钟新鲜度与只读交易日历守卫，缺源/陈旧不建立该规则基线、不伪装为未临近；失败pending同交易日重试，到期不补发。仅追加规则、导出、默认注册、CLI说明及隔离测试，不改通用服务、其他规则或调度，不写SQLite/持仓/关注池/计划，部署保留两份状态账本；只读真实行情核对不等于盘中钉钉端到端验证，不发送真实测试消息。

2026-11-04开盘前新增汇顶科技（603160.SH）突破60.90元监控：`goodix-breakout-60-90-20261104-17`，2026-11-04至11-17首尾包含，共10个交易日，11月18日起停用。新浪实时价格严格高于60.90元才触发，等于不触发；沿用盘中每3分钟检查和钉钉，每个交易日首次新鲜行情已在线上提醒，当日持续在线上去重，回落至线下或相等后再次突破可重推。复用现有只读交易日历、当日/10分钟/未来2分钟新鲜度门，缺源或陈旧不建立该规则基线、不伪装为未突破；失败pending同交易日重试、到期不补发。仅追加规则、导出、默认注册、CLI说明及隔离测试，不改通用服务/行情源/其他规则/调度，不写SQLite、持仓、关注池或计划；部署保留两份正式状态账本。真实证券身份核对不等于盘中钉钉送达验证，不发送真实测试消息。

2026-11-04收盘后监控调整（优先于此前泛亚有效期说明）：泛亚微透688386.SH的`fanya-micro-near-46-56-20261104-10`已移出DEFAULT_RULES，生产不再取数或触发该规则；保留历史常量/导出/显式隔离回归及正式历史状态，不重写账本，下线前守卫须确认没有该规则待发送事件；既有服务在下次有效检查会将已停用规则pending标过期、不补发。新增钧达股份A股002865.SZ的`junda-breakout-42-15-20261105-18`：严格>42.15元，2026-11-05～11-18含首尾共10个交易日、11月19日起停用。新增安图生物603658.SH的`antu-bio-breakout-39-44-20261105-1202`：严格>39.44元，2026-11-05～12-02含首尾共20个交易日、12月3日起停用；不替换或延长原动态五周均线附近规则，两规则独立身份/状态，同股合批取价。两条新价格规则均新浪实时、盘中每3分钟检查及钉钉；等于不触发，每个交易日首次已在线上提醒、当日持续在线上去重、回落至线下或相等后再突破可重推。复用现有完整交易日历、当日/10分钟/未来2分钟新鲜度及失败重试/到期保护，不改服务/行情源/调度/其它规则定义，不写SQLite/持仓/关注池/计划；部署保留两份正式状态账本，不发送真实测试消息。

2026-11-04收盘后追加春立医疗A股（688236.SH）突破14.04元监控：`chunli-medical-breakout-14-04-20261105-18`，从下一开放日2026-11-05至11-18首尾包含，共10个交易日，11月19日起停用。新浪实时价格严格>14.04元，等于不触发；沿用盘中每3分钟检查及钉钉，每个交易日首次新鲜行情已在线上提醒、当日持续在线上去重、回落至相等或线下后再突破可重推。复用既有只读交易日历、新鲜度、失败重试及到期保护，不改服务/行情源/调度、不发送真实测试消息。泛亚下线、钧达及安图新价格规则和安图原五周均线规则保持；其它规则定义、正式两份账本、SQLite、持仓、关注池和计划不改。参数化测试同表追加春立，覆盖10开放日、严格边界、缺源/陈旧、去重/重入、失败重试和过期待发取消；不以模拟测试冒充实盘送达。

2026-11-17 每日复盘新增：②板块量能对照复用题材归档，分别显示指数、市场及题材量能，不判主线；①指数缺口修复由既有market-timing日线附加存证，只读重算近60开放日新形成缺口、盘中/收盘回补与MA20。缺源不补0、旧档未计算、完整SSE日历；仅存既有fractal_json可选块，不新增调度/推送/池/计划，首次分歧留后续。详见 `docs/review-volume-gap.md`。

盘中异动采样变更需核对本机唯一调度、计划与实采回执、重报原因、历史入选名单和消息数，以及关键位本地摘要。多股标题按区间方向核对只数，同股紧邻反向的两段涨跌按上一批已接收正文与三批报价核对。同步技能索引、协作入口与[盘中异动说明](../../docs/intraday-events.md)。
