工作日 20:40 的既有「盘后采集校验 Agent」核对原批次、确认无并发后，先用 `scripts/project-python -B scripts/tools/ops_health.py --date YYYY-MM-DD` 查看运行健康。原任务的默认盘后接口定向补采统一调用一次 `scripts/project-python -B scripts/tools/ops_health.py --date YYYY-MM-DD --repair --input-by codex_automation`，以回读结果验收。跳过、失败或部分完成的接口不得再次逐项重试。保留原有专项归档检查、允许的独立指标补采、最终复验及禁推送边界。仅限当日上海时间 20:40 至 22:00 前，禁止补跑整批。见[运行健康](docs/operations-health.md)。


### 运行入口与推送设置（2026-12-12）

使用 `scripts/project-python`。盘后主报告、涨停溢价回填、严重异动反馈、关注池日报、两融与指数联动、板块相关性、宏观快讯、盘前简报均暂停钉钉自动推送，继续原有采集和本地归档。观察池异动提醒暂停，核心关注的到价提醒保留。手动补跑遵守相同偏好。两日及每周交易复盘仅在本地交付，账本明细不外发。相关配置优先于下方历史说明。

[本地量化回测](docs/backtest/README.md)用 `backtest list|inspect|scorecard|signals|run|optimize|compare`。从[统一信号历史库](docs/backtest/signals.md)读名单，23:20 原任务先导入再计分。手工生成须 `--input-by USER --no-push`，CLI 和工作台不发送、不补采、不写业务表。仅主项目 23:20 原任务收尾可按开放日发一条[钉钉摘要](docs/backtest/scorecard.md#钉钉日报)，明细留在本机看板。

工作日 09:15、09:20、09:21、09:24 的竞价采样与正常交易时段分开。十分钟时槽保留封开板与题材扩散证据，盘后按事实日核对。盘中指数监控沿用各自的行情源、时段和回执。手动回验不补发历史。

[盘后六组复核](docs/shape-pilot.md)复用 22:45 形态扫描。二波、宽幅震荡、堆量与缩量、串阳首阴、断板反包和均线回踩共用每月 40 美元上限。2026-12-14 起最多 20 个开放日，仅本地对照。查 `shape_pilot.py summary`，历史 `preview` 免费，保留计费回执。

2026-12-12 新增只读分析与可选本地归档能力（均不改 20:00 盘后主任务、不写 SQLite 业务表/关注池/计划层、不推送）：
- **ETF 期权情绪**：`SinaProvider.get_etf_option_chain`（覆盖 50/300/500/科创50 ETF 期权近/次近月全链 T 型报价 + 希腊字母/IV + 标的现货）+ `services/etf_option_sentiment.py` + `scripts/project-python scripts/tools/etf_options.py snapshot|show`（计算 ATM IV、期限结构、25D 偏度、成交/持仓 PCR 与 Max Pain；`--save` 须显式 `--input-by`，原子落 `data/reports/etf-options/YYYY-MM-DD/snapshot.{json,md}`）。
- **机构扎堆调研**：`EastmoneyProvider`（`scripts/providers/eastmoney_provider.py`，注册于 `setup_providers`，`priority=7`，内置串行限流，声明 `get_institution_surveys`）+ `services/institution_survey.py` + `scripts/project-python scripts/tools/institution_survey.py scan|detail|show`（默认过滤纯业绩说明会/路演，按个股与申万二级行业聚合及前后窗口环比升温；`--save` 须显式 `--input-by`，原子落 `data/reports/institution-survey/YYYY-MM-DD/scan-<days>d.{json,md}`）。
- **本地筹码分布（CYQ）**：纯函数 `scripts/utils/cyq.py` + `services/chip_distribution.py` + `scripts/project-python scripts/tools/chip_distribution.py calc|show`（复用 `TushareProvider` 日线 + 复权因子 + `daily_basic` 自由流通换手率，强制 `utils.qfq.apply_qfq` 前复权、缺因子 fail-closed；输出获利比例、平均成本、70%/90% 成本区间与集中度、筹码峰与字符分布图；`--save` 须显式 `--input-by`，原子落 `data/reports/chip-distribution/YYYY-MM-DD/<ts_code>.{json,md}`）。
- 课程第一期模型（`teacher_notes#1493`：MACD+CYQ 涨停/次日盘中状态/20cm 高振幅）`scripts/tools/course_models.py`

2026-12-12 腾讯 3 秒分笔成交接入：`scripts/providers/tencent_provider.py` 实现 `TencentProvider`（注册于 `setup_providers`，`priority=6`，声明 `get_stock_ticks` capability，仅支持沪深 A 股与 ETF，不支持北交所/指数，仅保留最近一个交易日、无历史回补）；保留整秒分界接头拼接与前/后双快照连续竞价及盘后成交额对账校验。独立只读与可选本地归档 CLI 为 `scripts/project-python scripts/tools/stock_ticks.py fetch|show`（输出全 `[事实]` 分档/时段/精确分价表/最大单笔汇总；`--save` 原子落 `data/reports/stock-ticks/YYYY-MM-DD/<ts_code>.json/.md` 且强制要求 `--input-by`，含 `ticks_sha256` 校验）。不改动 20:00 盘后主任务，不写 SQLite 业务表/关注池/计划层，不新增定时调度或推送。

2026-12-11 推送偏好：暂停「两融 × 指数联动」的钉钉自动推送。20:00 盘后任务继续采集、计算与入库，复盘仍可查看。Agent 手工补采使用 `margin-index-correlation daily --no-push`，仅经用户明确授权才可发送。此条优先于下文旧推送说明。

2026-12-10 同花顺账号自选由独立 CLI `scripts/project-python scripts/tools/ths_watchlist.py` 管理。用户在本机终端 `login --input-by USER` 扫码，`list [--json]` 按需读取远端全局自选和各分组成员。单票移出分组与全局删除分别预览，核对后附确认值执行并回读。联调只使用不在任何名单内的测试标的和临时分组。会话保存在本机，交易系统关注池独立。见 [同花顺自选](README.md#同花顺自选)。

2026-12-09 Codex 工作日 22:30 交易复盘：原「每日四交易日交易复盘」的标准脚本 `scripts/automations/four_trading_day_review.py` 现以最近 2 个开放日为本期、紧邻的前 2 个开放日为上期，日表保留无流水的开放日。旧任务标题、脚本名及归档后缀可能仍有「四交易日」，只用于兼容既有入口与去重；机械验收按 2 日执行，不重跑旧归档、不补发钉钉。FIFO 历史配对回看保持不变。

2026-12-09 每周交易复盘和最近 2 交易日复盘，通过本机 Codex 已授权的 TZZB 只读查询区间总盈亏。两日脚本用 `--tzzb --input-by codex_automation` 查询本期和上期，周报用 `scripts/automations/tzzb_trade_review.py` 将最近 7 个自然日的汇总写入同日 Markdown 和 HTML。账本汇总及覆盖仅在本地报告展示，账户标识和明细留在本机，取数异常显式留缺。券商流水、FIFO 与原定时继续沿用。两项任务关闭钉钉和外部发送，Codex 定时任务结果仅交付日期、状态和本地报告入口。

2026-12-09 两日复盘的文字分析和 HTML 布局由 Antigravity CLI 生成，入口 `scripts/automations/antigravity_trade_review.py`。程序仅发送由券商事实表生成的去标识化相对方向，本机回填标准复盘和 TZZB 区间账本数据。Codex 完成通知仍只给日期、状态和本地报告入口。

2026-12-06 后端手工与定时命令统一通过仓库的 `scripts/project-python` 启动。文中已有的 `python3` 示例可在激活项目环境后执行。Python 版本由 `.python-version` 指定，安装用 `make bootstrap-python`，环境核验用 `make doctor`，完整验证用 `make check-scripts`。现行 runner 的解释器以此条为准。见 [安装依赖](README.md#1-安装依赖)。

2026-12-05 现行盘中任务新增工作日 09:15、09:20、09:21、09:24 竞价采样。常规十分钟槽保存逐次封开板来源和前夜题材扩散，20:00 核对当日事件并回放点名股票的分钟量价。见[技术课三项盘面采集](docs/course-market-collection.md)。

2026-11-29 创业板指（399006）归档国证月度权重、当日成分及已披露权重。20:00 盘后复用原有 runner，历史按 Tushare 月份回补。回查入口为 `python3 scripts/tools/chinext_weights.py show --as-of YYYY-MM-DD`，实际披露覆盖和按取得时点回看见[创业板指历史成分与权重](docs/chinext-weights.md)。

2026-11-08 推送偏好：关闭20:00盘后／晚间任务的「关注池日报」钉钉自动推送，`cmd_evening` 对该报告排除 `dingtalk`。关注池采集、到价提醒与其他渠道保持原行为；独立手工 `watchlist` 入口保留。Agent 不得借手工入口恢复发送，除非用户明确要求。

2026-11-08 用户手写复盘独立归档：`python3 scripts/tools/handwritten_review.py import --date YYYY-MM-DD --source-file SOURCE.txt --supplement-file SUPPLEMENT.md --input-by USER`，随后 `build --input-by USER`。入口 `data/handwritten-review/index.html`；原文与事后整理分离、同内容幂等、拒绝覆盖不同旧档。每次daily-review按 `.agents/skills/daily-review/references/handwritten-review.md` 在⓪回收前日锚点、②／③／⑤持续交代固定对象、⑧写具体次日条件；未定义/缺源保留待核，不冒充自动评分。不写老师库、池、计划，不改历史正式报告或增加调度推送。

2026-09-15 推送偏好：关闭「盘后数据报告」「涨停板次日溢价率回填」「严重异动反馈观察」「宏观快讯速读」四类钉钉自动推送，采集、计算与本地归档照常。`cmd_post` 主报告及 `cmd_evening` 溢价回填仅排除 dingtalk 渠道；`shock_feedback.run_for_post` 固定 `push=False`（含失败报告）；宏观快讯定时 runner 固定带 `--no-push`。其他报告、告警与其他渠道不变；手工 CLI 的显式推送能力保留，但 Agent 补跑上述报告须使用不推送模式，除非用户重新明确要求发送。此条优先于下文旧的自动推送说明。

2026-11-28 盘中异动采样采用本机 `com.alyx.tradesystem.intraday-events` 单一定时入口。每个 SSE 开放日 09:32—11:22、13:02—14:52 每 10 分钟采样。同批多股的钉钉标题列出上冲和回落各几只。同股紧邻上一批已接收的提醒反向时，正文并列两段区间涨跌及现价相对第一段起点的位置。区间方向与当日涨跌相反时写明距昨收的幅度。重报保留入选原因，并在可核验时列出上次已接收的同向提醒时间及两次提醒价的变化。关键位按股票／指数及点位合并，当日 `key-levels-summary.md` 留存确认时间、方向、个股首次穿越区间成交额及相对前五个交易日同时段的倍数，并按已接收的个股提醒回看下一批表现。见[盘中异动说明](docs/intraday-events.md)。

2026-12-09 同花顺投资账本（TZZB）成交流水自动同步与每日交易复盘提醒：`executions import` 支持 `tzzb-json`（`tzzb-money-history-v1`）快照，统一取 `feeTotal`、按同日同桶分配确定性去重键、支持单笔唯一成交 T+0→T+1 受控补写清算费用、双向跨源 1:1 匹配与跨批次 `broker_code='tzzb:<fund_key>'` 账户绑定防串账。后台 `launchd`（`com.alyx.tradesystem.tzzb-executions-sync`）调用 `scripts/automations/tzzb_executions_sync.py` 于工作日 08:35 / 21:35 / 22:20 静默同步（关闭钉钉外发），本地待办写入 `tmp/tzzb-inbox/daily-review-todo-<account>-YYYY-MM-DD.md/.json`（`0600` 权限）；提醒改由 Antigravity 工作日 21:40 定时自动化「每日交易复盘提醒」在会话内弹出，配合 `portfolio-manager` 对话录入主观思路。

2026-11-28 推送偏好：07:00《盘前简报》继续采集并归档，钉钉关闭该报告的推送。

2026-11-28 已停采全市场公告。盘后原始采集和盘前早报均跳过全市场公告，已归档公告可回查，持仓和关注股仍按股票代码查询。盘后任务同时核对上一开放日的逐证券融资融券披露，按实际交易日分别显示当日和前期明细。

2026-11-28 复盘数据口径：择时按同日已核验的非 ST 跌停统计，上证日均线按严格 SSE 开放日取值，历史持仓按所选日快照，恒生科技指数现货与 3033.HK ETF 价格分列。盘中行业榜描述相对名次，断板反包区分上涨占比和涨跌家数比，ETF 连续申赎按可比披露展示前后变化。见[复盘日期与信号覆盖](README.md#复盘日期与信号覆盖)。

2026-11-28 行情回看使用所选事实日作为趋势截止日，行业和概念跌榜取当日 `bottom`。形态扫描摘要同时交代可判定、未判定与命中数。盘后次日反馈双写后区分原交易日与观察日；指定 `as_of` 时按反馈日截断。四指数分钟监控按真实时段回执核算覆盖，每日最票在既有定时窗口内定向补采失败来源。入口见[复盘日期与信号覆盖](README.md#复盘日期与信号覆盖)。

2026-11-18 连续跌停个股数随既有20:00 `post` 自动采集：按严格SSE连续开放日，复用当日及只读历史跌停名单，非ST连续≥2日数量与ST已核验数量分开；缺日不跨越、未知不补0，天数下界不冒充精确起始日。`raw_data.consecutive_limit_down`随原盘后信封双写并在盘后摘要展示；来源范围内数量不代表全市场总数，ST/北交所覆盖未核验显式partial。无新调度/推送，不回写历史。见`docs/consecutive-limit-down.md`。

交易日 09:35、09:40 开盘复核和 14:50 尾盘扫描推送断板反包 PK 至钉钉。简报列出全部已排名候选、逐股依据、观察结论及行业快照时间。09:40 同时对照 09:35 名次。候选未核全时交代初筛、排除、待核数量和缺口，核验为零时发送零候选简报。

2026-11-28 盘中断板 PK 改为逐场先看截止前的申万二级行业快照，剔除本股后中位表现和上涨占比均明确领先才由行业定胜；其余比较分时量价承接与尾盘 30 分钟走势。09:40 只比较开盘后行情与前 10 根闭合分钟，个股相对昨收涨幅只作参考。回执逐只给出胜负和依据，行业与个股各标实际时点。详见 `docs/board-break-intraday.md`。 观察名单为空时仍按本批 `pk.rows` 交代所有数值候选。

2026-11-17 断板反包排名：全部候选参加PK，取消加权Top12截断；保留1200秒超时与无效场熔断。按总胜场、同胜场组完整直接交手胜场排序，仍同则并列；加权分仅供参考，不参与准入或破平，未完成PK不生成排名。板块缺口按同日行业核验，保守范围可证明优势时程序执行板块优先；一价占比下限已确定居多时参与比较。详见 `docs/board-break-rebreak.md`；手动重跑不推送。

# 交易系统 - AI 协作入口

开发后审查以 [现行审查规则](.agents/rules/post-dev-review.md) 为准，覆盖旧协作上下文中的双路并行要求。后端默认使用 `scripts/project-python`。只读核对公募候选、调度时钟、MCP 和解释器时，见[离线巡检](.agents/ai-workflow-audit.md)。

盘中固定价位走 `intraday-monitor rule add|extend|disable --input-by USER`，预览加 `--dry-run`；逐规则结果走只读 `intraday-monitor status [--all] [--json]`。不手改登记簿，不更改既有发送语义。见[价位规则](docs/intraday-price-rules.md)。

2026-11-28 用户已停用盘后和晚间任务的 Obsidian 自动导出。显式手工入口为 `python3 scripts/main.py obsidian`。板块节奏以所选日为截止，分别展示指数区间收益、上榜日涨幅合计、上榜天数及各自覆盖。

宽基 ETF 的 5 分钟行情沿用现有盘中采样时钟，区分实时取得与盘后回放。重点涨停股按同批买一挂量留存封单变化。20:00 归档境内 IF、IM 具体合约行情和公开会员持仓，并复用当日逐股快照计算银行与券商的盘中对照，供正式复盘核查。见[技术课盘面采集](docs/course-market-collection.md)。

2026-11-28 情绪与盘中消息采集。20:00 盘后保留非 ST 跌停触价和收盘状态；10 分钟采样留存重点对象的盘口及相邻报价变化。重点题材催化分别记录媒体发布时间、原发可核验时间与系统取得时间。外盘同步报价须与实际品种、合约和报价时间匹配。入口见[技术课盘面采集说明](docs/course-market-collection.md)。

2026-11-28 技术课采集补充。盘后保留东财逐股炸板池，来源失败时保留缺口。前夜核心及同题材昨日涨停股的 09:25 最终竞价采用独立成交来源；通达信平均股价与微盘股的 5 分钟行情在盘中独立归档。题材扩散复用前夜成分、经过核验的点名组和已有盘中逐股快照，分别标注样本范围与实际采样时刻。入口与取数口径见[技术课采集说明](docs/course-market-collection.md)。

2026-11-28 技术课数据采集：既有四指数盘中监控逐日保留 5 分钟原始量价；工作日 20:00 的盘后 runner 额外调用 `python3 scripts/tools/course_core_minutes.py --date YYYY-MM-DD --input-by launchd`，按开盘前已有名单采核心与同题材对照的全天分钟。手工重试带 `--input-by USER`。盘后信封 `raw_data.tracked_theme_members` 记录前夜重点题材当日成员，掉榜仍按事实日核验，缺证据保留原因。见 [技术课盘中量价与题材成分采集](docs/course-market-collection.md)。

2026-11-24 推送偏好：暂停「观察池异动」提醒（`tier2_surge`）。晚间任务与手工 `watchlist` 共用 `WatchlistCollector` 的 `TIER2_SURGE_ALERT_PAUSED` 开关。关注池行情继续更新，核心关注的目标价、止损及涨跌停提醒照常。

2026-11-23 安图生物（603658.SH）新增独立动态前复权五个月均线监控：`antu-bio-near-monthly-ma5-20261123-1218`，11月23日至12月18日（20个SSE开放日），12月19日起停用；盘中每3分钟，最新价进入均线±1%（含边界）时钉钉提醒，持续命中去重、离开后重新进入可再提醒。按完整SSE日历取前4个已完成自然月最后开放日的前复权收盘价，与本月最新价一起平均；Tushare日线/因子须齐全，按新浪实时昨收锚定当前价格坐标，缺日历、数据或新鲜行情时不触发。本月不另计已发生的日收盘；原五周线和39.44元规则不变。

2026-11-17盘中新增顺钠股份（000533.SZ）涨停炸板提醒：`shunna-board-break-20261117`，仅11月17日一个开放日有效，18日起停用。沿用每3分钟新浪行情和钉钉；日内最高价触及按当日昨收和板型计算的涨停价、且最新价严格低于该价时提醒，持续炸板去重，观察到回封后再炸可重推。缺失、陈旧或矛盾行情不告警；其他监控、调度不变。

2026-11-16 每日最票保留工作日21:00，发布前核验当日盘后及行情；未就绪每5分钟重试至23:00，超时不推送，继续精简稿。见 `docs/daily-leaders-readiness.md`。

2026-11-16 断板反包PK固定口径：近期涨幅只按正向辨识度看待，不奖励涨得少、不仅因涨得多扣分；反包后再断板为中性形态，结合前段高度，不以当前首板或再次断板标签天然判弱。辨识度与当日表现冲突须解释独立证据；版本`recognition-neutral-branch-v1`，报告保留版本及最长120字理由。见`docs/board-break-rebreak.md`。

2026-11-16 断板反包盘后增加独立“连板≥2→断板→反包首板→再断板”分支，严格四个相邻开放日，原分支不变。报告和复盘保留昨日1板与前段高度，六项同日成功来源回执必备；缺源独立降级，不伪报空榜。详见 `docs/board-break-rebreak.md`。


2026-11-15 提前下线汇顶科技（603160.SH）突破60.90元、昭衍新药（603127.SH）跌破动态前复权MA5、钧达股份（002865.SZ）突破42.15元三条盘中规则。上述规则退出默认监控及真实测试入口，不再为这些规则抓取行情或推送；历史定义、原有效期和正式账本保留，其他规则及每3分钟调度不变。

2026-11-13 用户固定展示偏好：以后每份每日复盘 HTML 的④风格区，必须在低价股单日统计附近绘制并嵌入「低价股赚钱效应·近20个交易日趋势」，沿用2026-11-12图样：≤5元、>5且≤10元、全市场三组；上图为每日涨跌幅中位数（%），下图为每日上涨家数占比（%），分别标0%和50%参考线，三组颜色/线型保持一致。以报告事实日为截止，按已核验交易日历取最近20开放日，只读各事实日归档并核验日期、口径及样本；只连接完整有效点，缺失/失败断线并标覆盖，不补0、不插值、不用当前样本回填历史。明确每日按未复权收盘价重新分组，非固定组合或累计收益；保留来源与逐日样本可查，交付前核对图已嵌入、最新日期/数值与单日卡一致及中文标签可读。无足够历史时保留图位与缺口说明，不伪造趋势。此为Agent生成与交付固定要求，不宣称底层组装器已自动生成；不新增调度、推送或业务写入。

2026-11-12收盘后新增恒玄科技（688608.SH）触及或跌破动态前复权MA20：`bestechnic-touch-ma20-20261113-16`，仅11月13日和16日两个开放日有效，11月17日起停用。以前19个开放日的Tushare日线和复权因子、按新浪昨收锚定，加当日最新价计算；到达或低于均线（含等于）才提醒。沿用盘中每3分钟及钉钉，首次已命中可提醒，持续去重，回到线上后再触及可重推；缺失或陈旧行情不生成新告警。其他监控和调度不变。

2026-11-12开盘前新增科创50（000688.SH）跌破动态20日均线：`star50-below-ma20-20261112-1209`，11月12日至12月9日首尾包含，共20个开放日，12月10日起停用。前19个开放日的Tushare指数原始收盘点位加新浪当日最新点位求平均，不做股票复权；严格低于才提醒，等于不触发。沿用盘中每3分钟检查和钉钉，当日首次已在线下可提醒、持续去重、恢复后再跌破可重推；历史、日历或新鲜行情缺失不生成新告警。既有科创50动态5日均线规则不变，两条规则独立判断。

2026-11-11新增日出东方（603366.SH）涨停炸板提醒：`richu-board-break-20261111-12`，11月11日、12日两个开放日有效，13日起停用。沿用每3分钟新浪行情与钉钉；按当日昨收和板型计算涨停价，日内最高价等于涨停价且最新价严格低于才提醒。无需采样正好看到涨停，持续炸板去重，观察到回封后再炸可重推；收盘快照可首次识别，不重复确认；缺失、陈旧或不一致行情不生成新告警。其他规则、调度不变。

2026-11-10收盘后新增昭衍新药A股（603127.SH）严格跌破动态前复权MA5：`joinn-below-ma5-20261111-17`，11月11～17日含首尾5个开放日（11、12、13、16、17日），11月18日起停用。用前4个开放日Tushare日线与复权因子、按新浪昨收锚定，再加当日最新价计算；严格低于才提醒，等于不触发。每3分钟检查，首次新鲜行情已在线下可提醒、持续去重、恢复后再跌破可重推；缺数据不生成新告警。沿用钉钉与三账本，不改其他规则或调度，不发送真实测试消息。

2026-11-10 用户授权开发完成后补采过去一个自然月连板池数据（2026-10-11至2026-11-10）：`python3 scripts/tools/consecutive_pool_backfill.py --start-date YYYY-MM-DD --end-date YYYY-MM-DD --input-by USER`，仅补`raw_data.consecutive_pool`并标准双写；完整SSE日历、备份原归档、保存来源/哈希/请求者回执，失败不覆盖，不推送。见`docs/consecutive-pool.md`。

2026-11-10 连板股票池趋势：既有20:00 post复用涨停名单及日线，统计当日收盘涨停、连续≥2板、剔ST/退市/B股的数量与日线成交额合计（亿元），写入`raw_data.consecutive_pool`并随原信封双写。正式复盘③自动重算近20开放日数量/金额两幅趋势，逐日名单与口径折叠；缺失断线不补零、数量与金额覆盖分开，历史仅只读可核验归档。不新增调度/推送/池/计划。见`docs/consecutive-pool.md`。


2026-11-10 十点环境观察（出处 teacher_notes#1178）：既有指数成交额监控在10:01～10:05的已完成10:00半小时槽位复用原请求K线，逐指数记录高开、10点低于开盘、同窗成交量及成交额同比。近似平量±5%为工程观察定义，非课程给定阈值；四指数分别展示，不合并成全市场结论。只新增每次尝试JSON的`opening_environment`证据与中文解读，不入pending、不新增取数/调度/推送/业务写入，不改变三账本契约。缺源独立降级，金额已检查后环境缺口不单独重试，无记录不代表未命中；详见`docs/opening-environment.md`。

2026-11-10收盘后新增登康口腔（001328.SZ）触及或跌破动态前复权MA20：`dengkang-touch-ma20-20261111-24`，11月11～24日含首尾10个开放日，11月25日起停用。用前19个开放日Tushare日线及复权因子、按新浪昨收锚定，再加当日最新价计算；股价到达或低于均线时提醒（含等于，不设附近带）。每3分钟检查，首次已命中提醒、持续去重、回到线上后再触发可重推；缺历史、日历或新鲜行情不告警。沿用钉钉与三账本，不改其他规则或调度，不发送真实测试消息。

2026-11-10追加创业板指（399006.SZ）跌破动态5日均线：`chinext-below-ma5-20261110-16`，11月10～16日含首尾5个开放日（10、11、12、13、16日），11月17日起停用。沿用科创50动态MA5口径：前4个开放日Tushare指数原始收盘点位加新浪当日最新点位除以5，不做股票复权；严格低于才提醒，等于不触发。每3分钟检查，首次新鲜行情已在线下提醒，持续命中去重、恢复后再跌破可重推，缺数据不告警。其他规则及调度不变，保留三账本，不发送真实测试消息。

2026-11-10盘中规则调整（优先于此前瑞芯微有效期说明）：瑞芯微603893.SH的`rockchip-below-209-47-20261109-13`已移出默认监控及真实测试选择，历史定义和账本保留；顺灏股份10.41元规则不变。新增科创50（000688.SH）`star50-below-ma5-20261110-1207`，2026-11-10～12-07含首尾20个开放日，12月8日起停用。新浪最新点位严格低于动态MA5时提醒，MA5=(Tushare前4个开放日指数原始收盘点位之和+当日最新点位)/5，不复权，等于不触发。复用盘中每3分钟、每日首次已在线下提醒、持续去重、恢复后再跌破可重推及钉钉；缺日历、历史或新鲜行情不告警。现有15/30分钟指数成交额监控不变，切换保留三份状态账本，不发送真实测试消息。

2026-11-08追加顺灏股份（002565.SZ）严格突破10.41元监控：`shunhao-breakout-10-41-20261109-13`，2026-11-09～11-13首尾包含，共5个开放交易日，11月14日起停用。新浪实时价格严格>10.41元，等于不触发；盘中每3分钟、每个交易日首次已在线上提醒、持续命中去重、回落至相等或线下后再突破可重推。与瑞芯微209.47元跌破规则独立，不改通用服务、行情源、调度或其他规则；沿用日历/新鲜度/到期pending保护，保留三账本历史和SHA，不写业务库/池/计划、不发送真实测试消息。

2026-11-08新增瑞芯微（603893.SH）跌破209.47元监控：`rockchip-below-209-47-20261109-13`，从下一开放日2026-11-09至11-13首尾包含，共5个交易日，11月14日起停用。新浪实时价格严格<209.47元，等于不触发；沿用盘中每3分钟检查与钉钉，每个交易日首次新鲜行情已在线下提醒，当日持续在线下去重、恢复至相等或线上后再跌破可重推。新规则独立身份，不覆盖瑞芯微已到期的203.90/219.02元历史规则；不改通用服务、行情源、调度或其他监控，不写SQLite/持仓/关注池/计划。沿用交易日历、新鲜度与到期pending保护，部署核对三份账本SHA；不发送真实测试消息，不把模拟测试当成盘中送达验证。

2026-11-30 指数分时放量：上证指数、深证成指、创业板指、科创50监控固定已完成5/15分钟成交额，严格上一交易日同窗增加≥50%推钉钉，规则标识`index-volume-growth-50pct-5m-15m`。旧30%回执可按原规则核验成交额分母，历史命中和发送账本按版本隔离，未命中静默。东方财富原生5分钟金额（元）、15分钟同一交易时段三根合计；缺日历/行情/零基数不补0。复用180秒任务，独立第三账本`index-volume-state.json`，收盘后1～5分钟窗口内重试、过期不补发；切换guard保护三账本，不改原价格规则。见`docs/index-volume-monitor.md`。

2026-11-04 中字头赚钱效应：既有20:00 post复用全市场行情和事实日名称快照，统计简称以“中”开头的非ST/退市/B股；强势前三与上涨容量前三作为[判断]核心观察，同值并列、缺源暂停排名。随原盘后信封保存并在正式复盘④来源重算展示；不自动写人工最票/关注池/计划、不新增调度或推送。见 `docs/zhong-prefix-effect.md`。

2026-11-03 课程证据三期：盘后同批保存当日题材启动证据；固定前日题材涨停样本计算次日反馈；趋势日报复用已有行情/因子展示单板回撤、低开、一价和MA穿线。正式复盘②/⑤来源重算，缺失不补0，不改变选股、池状态或计划。main保持既有90自然日日线窗口及在池对象复权取数，未入池候选若缺因子则独立降级，不为新卡新增请求。见 `docs/theme-launch.md` 与 `docs/limit-pullback-evidence.md`。

2026-09-21 推送偏好：关闭「板块相关性」钉钉自动推送，工作日 21:15 采集、计算、落库与本地日志照常。`sector-correlation-runner.sh` 固定带 `--no-push --input-by launchd`；Agent 补跑也须使用 `--no-push --input-by USER`，除非用户重新明确要求发送。此条优先于下文旧的板块相关性推送说明。

2026-09-21：`trend-leader daily` 同批附加股东户数／已披露业绩证据卡，标题显示“股票名称（代码）”；按代码覆盖最多12只、回看800自然日，仅引用观察日前已公告事实，保留未覆盖与 `partial/source_failed`。不改变池准入／退出，不新增调度或推送开关。见 [证据卡口径](docs/trend-leader-research-evidence.md)。


本文件仅保留总则与索引，具体规则请按任务加载对应主题文档。
原有内容**没有删除**，已按主题拆到 `.cursor/agent-context/`（待 v2 迁出到 `.agents/agent-context/`）。

> **目录中性化声明**：`.agents/skills/` 与 `.agents/rules/` 是团队共享 agent context 真源，与具体 IDE 无关。`.cursor/skills`、`.cursor/rules/*.mdc` 是 Cursor IDE 的 symlink 壳；`.claude/skills`、`.claude/rules/*.md` 是 Claude Code 的 symlink 壳。**所有写入只动 `.agents/`**。本期 `.agents/` 仅承载 skills + rules，`agent-context` 暂留 `.cursor/agent-context/`，待 v2 一并迁出。

## 先读结论

1. 这是一个 A股/港股短线交易分析系统，AI 负责复盘、分析、整理与执行辅助，**不替代交易决策**。
2. Agent 写入统一走 CLI 标准入口，**禁止直接写 SQLite、YAML 或手工拼 JSON**。
3. 所有写入命令必须显式带 `--input-by`；`review factor-score` 也必须记录评分请求者，但该审计字段不参与 cache key。Agent **不得绕过确认直接写 `confirmed` 的 `TradePlan`**。
4. 所有 AI 输出使用简体中文；涉及技术方案、执行计划、业务逻辑解析时，默认遵循 `.agents/rules/solution-format.md`。
5. 修改 `scripts/main.py`、`scripts/api/routes/*.py`、`.agents/skills/**/*.md` 后，必须同步更新 `.agents/skills/INDEX.md` 与 `.agents/rules/skills-sync.md`。

## 渐进式加载顺序


| 任务类型                             | 必读文件                                                                                                       | 按需补读                                                                                                     |
| -------------------------------- | ---------------------------------------------------------------------------------------------------------- | -------------------------------------------------------------------------------------------------------- |
| 任意任务                             | `AGENTS.md`                                                                                                | 无                                                                                                        |
| 盘前/盘后/复盘/主线/情绪判断                 | [00-core-trading-framework.md](/Users/alyx/tradeSystem/.cursor/agent-context/00-core-trading-framework.md) | [20-architecture-and-data.md](/Users/alyx/tradeSystem/.cursor/agent-context/20-architecture-and-data.md) |
| CLI / API / DB / 计划流转 / Agent 写入 | [10-agent-collaboration.md](/Users/alyx/tradeSystem/.cursor/agent-context/10-agent-collaboration.md)       | [20-architecture-and-data.md](/Users/alyx/tradeSystem/.cursor/agent-context/20-architecture-and-data.md) |
| 架构、数据模型、事实层 / 草稿 / 计划状态流         | [20-architecture-and-data.md](/Users/alyx/tradeSystem/.cursor/agent-context/20-architecture-and-data.md)   | [10-agent-collaboration.md](/Users/alyx/tradeSystem/.cursor/agent-context/10-agent-collaboration.md)     |
| 命令执行、环境、推送、目录结构、文件修改规范           | [30-runtime-and-ops.md](/Users/alyx/tradeSystem/.cursor/agent-context/30-runtime-and-ops.md)               | [10-agent-collaboration.md](/Users/alyx/tradeSystem/.cursor/agent-context/10-agent-collaboration.md)     |
| 需要拆分对照或回滚老版本                     | [99-full-reference.md](/Users/alyx/tradeSystem/.cursor/agent-context/99-full-reference.md)                 | `00` 到 `30` 号主题文档                                                                                        |


## 红线

- 不做具体买卖建议
- 不预测具体价格目标
- 不在没有数据支撑时做主观判断
- 不将 `[判断]` 伪装成 `[事实]`
- 不替代用户的“看得懂”判断

## 标准写入语义

- `main.py post` 的既有交易日20:00盘后任务同步采集 `raw_data.ipo_effect`：上市1～365/183/90自然日的沪深北A股，剔ST/退市/B股及上市首日，另列一年内剔除上市前5开放日与仅沪深对照；等权涨跌均值/中位、上涨率、±5%尾部、开收盘表现及相对全市场中位差，完整次新成分/来源/缺口随 `post-market.yaml` 和 `daily_market` 信封保存。只读SSE完整日历、开放日且上海16:00后取数；行情唯一、有效行≥4000、有效率/宇宙覆盖≥98%、行情100%匹配身份，硬源失败 `source_failed`，部分缺口 `partial`，休市 `skipped`，不补0。不新增调度、业务表、关注池或计划层写入。

系统区分 **人工入口** 与 **Agent 标准入口**：

- **人工入口**：Web / API / CLI 都可用
- **Agent 标准入口**：统一通过 CLI 写入
- **统一语义层**：CLI / API / Web 必须共享同一 service、同一默认值、同一校验与状态流转

当前及后续标准命令组：

- `python3 main.py db ...`（含 `db thesis-{open,close,fill,list,suggest,review,reopen}` 交易思路中间层 v24，半自动联动 broker_executions 与复盘；teacher_notes v40 首次启用必须停写后走 `db backup --output ... --input-by ...` → `db migrate --require-backup ... --input-by ...`，备份须 0600 且与当前源库完整快照 SHA 一致，普通 API/CLI 不隐式跨越 v39→v40）
- `python3 main.py ingest ...`
- `python3 main.py plan ...`
- `python3 main.py knowledge ...`
- `python3 main.py executions ...`（券商成交流水事实层：`import` / `list` / `audit-export`；`import` 默认严格 thesis 模式 + auto-close 联动）
- `python3 main.py post --date YYYY-MM-DD` 的盘后主报告同批采集 `raw_data.low_price_effect`：按当日未复权收盘价 `<=10` 元定义低价股并拆 `<=5` 元 / `5～10` 元，剔除 ST/退市与沪深 B 股，统计等权涨跌中位/均值、上涨率、`>=5%`/`<=-5%` 尾部、真实涨跌停率、成交额占比与相对全市场中位差；全市场日线唯一/有效行≥4000/有效率≥98%及非空 ST 名单为硬门，辅助涨跌停/成交额缺口标 `partial`，硬源失败标 `source_failed` 且不得报成样本0；随现有工作日20:00 `today-post` 单一调度落 `post-market.yaml`/`daily_market.raw_data` 并渲染报告，不新增独立 launchd/业务表，不写计划层/关注池，不输出买卖建议；每日复盘 HTML 的④风格区由正式组装器只读同日块自动注入 `data-style-low-price-effect`，`partial/source_failed` 显式进 `ops` 且不补0
- `python3 scripts/main.py low-price-effect backfill --end-date YYYY-MM-DD --days N --input-by USER [--refetch] [--json]` / `low-price-effect trend ...` 是该指标的历史专用入口：精确使用本地开放日历，只补四个必要日期源并原子更新既有盘后信封、复用 `daily_market` 双写，默认生成 CSV/JSON/PNG；完整旧事实默认幂等跳过且刷新降级不覆盖，图表仅连接 `complete` 点；不触发持仓、关注池、监管派生或推送
- `python3 main.py prefetch-calendar --input-by USER [--days 14] [--from YYYY-MM-DD] [--json]`（未来宏观事件日历：provider 取数 → `tracking/calendar_auto.yaml` 同目录原子替换 → `calendar_events` 按 `(date,event)` 幂等同步；人工来源不覆盖，未来 7 日覆盖不足 `partial` 非零退出；仓库提供每天 06:30、早于盘前任务的 launchd 模板，但安装与首次真实同步须经用户确认）
- `python3 main.py review factor-score|factor-confirm|factor-evaluate|factor-metrics ...`（八步复盘三位一体影子评分：第 1 层固定四因子、仅在主因子成立时把该因子的受控证据卡传给最多 6 个 `core` 板块做第 2 层评分；`style_regime` 只认指数相对强弱/10、20、30cm 板型混合/已实现溢价/完整 `ok` 的断板次日赚钱效应，断板反馈 `partial/source_failed` 不计入，`leader_signal` 只认剔 ST 连板梯队/晋级实现/前高标回验，其中晋级实现仅绑定 outcome 评分日，前高标回验的来源日必须等于 `trade_calendar` 严格上一开放日（不得以 `prev_market` 最近行情替代），优先显式 `popularity_provenance`（存在但非法或错位即拒绝；仅键缺失的历史数据可用同一 `promotion` 日期元数据 fallback），Step 5 人工最票/自动 leader 仅作 `[判断]` context 且不抬高质量；LLM 只给相对重要度而非概率、胜率或建议，规则门与总分由程序控制；每个评分请求必须带 `--input-by`，逐次追加 `daily_review_factor_score_requests` 审计，cache hit 也记录但请求者不进入 cache key，旧 run diagnostics 保留首次请求信息；系统建议必须经人工 `accepted / overridden / undetermined` 确认，确认在原子事务内重建当前预填与第 1～6 步证据摘要，输入变化必须先重跑评分；确认后任何入口实际改写第 1～6 步会清除旧 `factor_decision` 及兼容镜像；评分、确认、回验只接受完整交易日历中的开放日，T+1 按来源快照与次日客观事实做四因子确定性比较；`factor-metrics` 优先采用人工决定引用的 canonical run，默认观察 20 个有效交易日；评分 run 与请求审计均追加写、显式 retry 建子 run，**全链路不生成、不更新 `TradeDraft` / `TradePlan`**）
- 2026-07-29 运维补充（优先于下方旧耗时注记）：`volume-watch` 将题材健康状态持久化为 `complete/healthy_sparse/source_failed/fallback_preserved`，成功但 4/50 等小交集不得报来源缺口；`trend-leader daily` 先原子落 `data/reports/trend-leader/YYYY-MM-DD.md` 再推送，`--no-push` 仍落报告、`--dry-run` 不落；`pattern-scan` 用两个 worker 有界并发处理股票，每票仍保持行情成功后才取复权因子的调用顺序与次数，并按输入顺序消费结果。
- `python3 main.py volume-watch ...`（成交额 Top20 板块集中度：`daily` 采集+落库+渲染+钉钉推送[三档=裸/`--no-push` 落库不推(历史回补)/`--dry-run` 不落库仅打印] / `trend` 只读趋势；申万二级口径联动 `get_sector_rankings`，落 `daily_volume_concentration`；`daily` 报告额外含**成交额前50 区间涨幅排名**[独立取前50→`get_stock_daily_range` 算 5/10/20 日涨幅→**申万二级板块榜** + **同花顺概念题材榜**(多标签，复用 `get_ths_member` 反查 + 容器≤300 过滤，concepts 落 `gain_universe_json`)，组按组内涨幅最大个股降序/平手比次大，三档独立榜，全 [事实] 守红线]，经只读 API `/api/market/sector-gain-ranking/{date}`(`rankings`+`concept_rankings`) 在八步复盘「2.板块」双维度展示）
- 成交榜容量趋势（出处 `teacher_notes#1089`）：随既有 `volume-watch daily` 对当日Top20逐票计算前复权MA20位置/方向及近5根有效K线涨跌（5根为工程窗口，不等于连续市场交易日），落既有 `source_json.capacity_trend`；同日同观察对象刷新失败可保留完整旧块并显式记录 `fallback_preserved/latest_attempt`。旧快照未计算、缺源不补零；正式复盘②板块区只读同日快照，不自动认定中军身份、不参与选股或计划。详见 `docs/capacity-trend.md`。
- `python3 main.py value-watch daily|report ...`（价值投资条件监控，认知出处 `teacher_notes#391` 鞠磊价值投资年课[红利价值/稀缺价值]：Tushare `pro.sw_daily` 直连+`get_stock_daily_range`+active `holdings`+`trade_calendar` → 三层口径[①红利买入触发=银行指数 801780.SI(10/15% 档)与长电 600900.SH(10% 档)自 120 交易日滚动高点回撤 episode，进入≥档位、退出须<档位-2pp 迟滞防贴线抖动 ②卖出阶梯=active 持仓∩四大行+长电按 entry_price 算价格涨幅(raw close 未含分红)，10/15/20% 首触与 20 档回落事件，身份键 canonical:holding_id(entry_date 可修正不进键) ③稀缺价值=片仔癀周线 MA5/10/20 粘合≤3%且 MA5 向上(仅约束 MA5)+周 MACD(12/26/9) 上零轴同周成立，连续 2 完成周不满足才失效] → 落 `value_watch_daily` + **事件首发才推钉钉**[`sent_events` 账本去重，enter 需当前仍成立、exit 迟到必补；strict 日历闸门=目标日为最新已收盘交易日才推、blocked 不推；历史 `--date` 落库不推]；陈旧守卫 stale_source+单标的失败隔离+非交易日守卫[dry-run 豁免]；daily 三档=裸[落库+推]/`--no-push`[落库+打印候选]/`--dry-run`[全内存不落不推不写账本]，`report` 只读快照；工作日 21:45 per-task launchd[接 market-timing 21:40 之后]，不进 `schedule`/APScheduler；数字[事实]/解读[判断]·出处#391，非操作指令、不构成投资建议、不写计划层不入关注池）
- `python3 main.py new-high daily|trend|backfill ...`（前复权历史新高统计：全市场当日日线 + `adj_factor` 计算 `high*adj_factor`，维护 `stock_adjusted_high_watermark` 历史水位，按申万二级聚合落 `daily_new_high_stats`；`daily` 默认落库+本地 MD/JSON 报告、不推送，`--push` 才推钉钉；`--dry-run` 不落库不落报告；`trend` 只读最近 N 日；`backfill` 默认近 5 年按日期正序建立水位和历史统计，报告每行业默认 Top10，完整明细保留 SQLite/JSON；生产入口随 `main.py post` / `cmd_post` 工作日 20:00 执行，复用 `today-post` 单一调度，不挂独立 launchd、不进 APScheduler；仅写两张业务表及仓库根 `data/reports/new-high/` 的目标日文件，不自动推钉钉；仅在 schema 完整、stats/watermark 尾日基线相等且尾日至目标日的自然日日历完整时，按 `trade_calendar` 开放日升序补缺；申万行业源必须成功且非空，行情/复权代码不得重复、有效 join 必须 100%、有效行情数≥4000、行情唯一代码/复权宇宙覆盖≥95%、行情代码/申万二级覆盖≥99%、相邻 canonical 市场数比率须在 98%～102%，否则失败且不推进水位；canonical 日只追加不原地覆盖，单日两表同事务，`BEGIN IMMEDIATE` 后二次查重并复核 stats/watermark 尾日 CAS，尾日变化动态重规划；成功前缀保留、失败日停止且下次续跑；报告先序列化并经同目录临时文件原子替换，`already_complete` 保留有效报告、自动修复缺失或损坏文件；失败隔离不影响 `cmd_post` 主流程及 margin；手工 `daily` 复用连续补缺协调器，`backfill` 强制刷新范围内年度交易日历、已有 canonical 日期只跳过，并拒绝任何跳过尾日后开放日的范围，任意历史更正必须从可信 checkpoint 重建后缀，禁止用未来水位原地重算；全 [事实] 守红线，不写计划层、不入池）
- `python3 main.py sector-correlation ...`（板块相关性：`daily` 采集+落库+渲染+钉钉 / `matrix` 完整矩阵只读 / `trend` 漂移趋势；Tushare 主源多日活跃选板块[行业成交额 / 概念换手率]+4 指数，多窗 5/20/60 原始相关+剔大盘超额相关+β，落 `sector_correlation_daily`） 同日同值涨跌幅重复行折叠且审计计数；同日冲突序列剔除并展示 partial 缺口。`daily --no-push --input-by USER` 落库并打印、不推送，`--dry-run` 不落库不推送；请求者写入快照 meta。
- `python3 main.py market-timing daily|signals ...`（大盘择时观察：6 指数[上证/深成/创业板/科创50/通达信微盘股880823（独立代码880823.TDX）/平均股价(通达信880003 经 pytdx 日线)] 斐波那契时间周期变盘点[双向 swing 拐点起算，命中 5/8/13/21/34/55，多指数同日共振增强] + 底分型生命周期[三K结构 none/forming/confirmed(放量中阳突破前高)/invalid，无状态从 bars 推导抗漏跑] + **周/月均线状态与事件**[出处老师《交易系统》课程第一课方向判断体系：收盘 vs 5周线/5月线位置 + 5周线/5月线方向，事件=站上5周线(带放量 qualifier)/跌破5周线(第一次警戒)/5周线拐头向下且收于线下(第二次警戒)/月线阴线打穿5/10/20月线/周线与月线反包K线；周月聚合含当前未完成期(同看盘软件，区别于 value-watch 只认完成周)，方向=与上一完成期比，事件=今昨视角翻转不重复报，无状态从 740 自然日 bars 推导抗漏跑，历史不足落 None 不硬算；**课程仓位档位语义(五成/七成/动态满仓)不进系统输出**] + 市场级客观上下文[两市成交额近20日地量分位/跌停家数/涨跌家数] → 落 `market_timing_signal`[PK(trade_date,index_code) 重跑 refreshed，含 `ma_state_json`/`ma_events_json`] + MD 只读观察清单 + 钉钉；全标 [判断] 守红线[不预判方向/不出价位/不给买卖建议]；daily 三档=裸[落库+推]/`--no-push`[落库+打印]/`--dry-run`[内存不落不推，历史校准]，`--pivot-index`+`--pivot-date` 手工 swing 覆盖[D3 hybrid，未知指数/非法日期/日期不在窗口 fail-fast]，`signals` 只读看池[`--date`/`--index`/`--json`]；工作日+周日 21:40 per-task launchd[接 trend-leader 21:30 之后]，不进 `schedule`/APScheduler）
- `python3 main.py margin-index-correlation daily|signals ...`（两融余额与指数联动性：新增 `get_margin_series` 取两融区间序列[Tushare `pro.margin` 主源沪深北三市合计+分项，复用完整性逻辑只留应到交易所齐全的完整日 / akshare 官网降级仅沪深、新到旧迭代封顶防宕机时上百串行请求]，两融余额转**日变化率(%)** 后与指数 `pct_chg` 同口径做四维：① 背离预警[头条，近5/20日复利累计指数涨两融降/指数跌两融升，**指数交易日脊柱锁窗**两融缺日标「日期缺口」防稀疏日伪造] ② 余额水位+趋势[绝对值/日环比/近20日分位/连增连降/偏离MA20] ③ 领先/滞后[lagged corr，`lag>0`=两融滞后指数] ④ 同步相关[5/20/60窗 Pearson 复用 sector aggregator]；对照 total两融×多宽基(上证/创业板/沪深300/科创50)+沪市两融×上证+深市两融×深成 → 落 `margin_index_correlation_daily` + 钉钉；全标 [判断] 守红线[不出价位/不给买卖建议/不写计划层]；daily 三档=裸[落库+推]/`--no-push`[落库+打印]/`--dry-run`[内存不落不推]，非交易日守卫仅 persist 时；`signals` 只读最近 N 日[`--date`/`--days`/`--json`]；**随 `main.py post` 盘后采集一并执行**(折进 cmd_post 末尾、失败隔离不影响主流程；不单独挂 launchd、不进 `schedule`/APScheduler；cmd_post 工作日 20:00 触发，两融交易所盘后发布滞后故多为 T-1，报告标注 stale)；经只读 API `/api/market/margin-index-correlation/{date}`(`web_payload.build_daily_payload`) 在八步复盘「1.大盘」`MarginIndexCorrelation` 组件渲染四维；CLI `daily --date` 可手动补采/校准）
- `python3 main.py wechat-teacher-feed should-run|doctor|collect|show ...`（微信公众号老师观点白名单采集：本机 WeRSS 仅绑定 loopback，固定“安静拆主线 / 股痴流沙河 / 爱在冰川”；post-market 仅目标日为开放日运行，pre-trading-eve 仅次日为开放日运行，日历缺失 fail-closed；collect 只写 `data/runs/wechat-teacher-feed/` 原文与 manifest，必须显式 `--input-by`，不写 `teacher_notes`、不入关注池；22:30 只读取绑定 digest 的候选确认稿，用户针对该批明确确认后才可用完整来源包调用 `db add-note --input-by codex_automation`；失败、缺源、正文缺失或 refresh 未验证不得伪装为 empty）
- `python3 main.py research-digest daily ...`（每日研报速读：A股研报评级[巨潮 cninfo `get_research_report_list`] + 美股机构评级[yfinance `upgrades_downgrades`，仅方向变动 init/up/down/reinit] → 鞠磊框架「首次覆盖」加权 Top3 → MD 落盘 + 钉钉；`--dry-run` 仅打印、`--no-llm` 关美股叙事；红线只约束 LLM 叙事不约束取数；生产定时入口已迁移到 Codex 自动化「每日慧博研报速读（Computer Use）」每天 22:00 触发，先用 Computer Use 读取慧博终端当前 HotReport URL 并在慧博终端下载候选 PDF 到本地目录，再运行 JS workflow 读取本地 PDF；旧 `com.alyx.tradesystem.research-digest` launchd 已停用，避免绕过 Computer Use；`trend` 子命令=研报覆盖·申万一级行业趋势[数据底座 `raw_interface_payloads.research_report_list` 随 `cmd_post` post_extended 每日落库，近N有效日 vs 前N有效日占比Δpp、份额口径免疫月末脉冲、`status='empty'` 真空日不进分母，`--backfill` 幂等回补缺失/`empty` 日(完成态=非空 success,迟到回填自动吃进)；每行业另附 `streak_up` 连续上行有效日数[滚动 recent_n 窗份额逐窗严格递增的尾部步数，完整窗<2 为 null=数据不足不伪造 0]，供复盘作「覆盖持续上行」观察信号；全 [事实] 计数，复盘「2.板块」可引用，仍守「机构议程背景、禁作短线方向先验」定位]）
- `python3 main.py earnings-digest daily ...`（业绩预告/快报速报：全市场 `forecast_vip`/`express_vip` 按公告日回看窗口[默认3自然日]采集落 `raw_interface_payloads` + 水位线增量[只认 success] + 次日缺口验证[下一交易日开盘跳空≥2% 触发，**市场投票方向取收盘涨跌**(收盘才是市场对预告的真实一票，高开低走自动翻为利好不及预期；收平昨收=中性)，2×2] + 五段渲染[命中/缺口/申万行业Top5/分类计数/净利中值≥5000万Top榜]+口径三券商一致预期[全年预测×H1占比折算,标 [判断]] → MD 落盘 + 钉钉；空窗口日不推送；`--dry-run` 仅打印[采集落库照常]、`--lookback-days` 手动补采、`--no-consensus` 关一致预期；工作日+周日 22:00 launchd 单源调度，不进 `schedule`/APScheduler）
- `python3 main.py cognition-digest recent3d|weekly|monthly ...`（交易认知沉淀只读汇总：只读认知三表[`trading_cognitions`/`cognition_instances`]按窗口算热度+共识+新增 Top-N + gemini 体系/方向建议[复用 gemini runner + `REDLINE_KEYWORDS` 红线护栏] → 钉钉；`--dry-run` 仅打印、`--no-llm` 模板兜底；3 个 per-task launchd[recent3d 日 18:30 / weekly 周日 20:00 / monthly 每月 1 号 09:00]，不写库不改 schema 不进 `schedule`/APScheduler）
- `python3 main.py trend-leader daily|pool ...`（趋势主升漏斗扫描，对齐鞠磊：候选=当日涨停[`get_limit_up_list`]∪双创(20cm)涨幅≥15%加速[`get_market_daily_changes`，board-aware「20cm涨15%+」=GAP A] ∩ 主线板块[截至目标日最近最多3个有效 `daily_volume_concentration` 快照的 Top-K 申万二级（空记录/全部 UNCLASSIFIED 不计；2～3个快照至少命中2次，仅1个时命中1次）∪ `--sectors` 手工板块（直接保留、不受持续性门槛）∪ 同花顺概念净流入 Top-M(`get_concept_moneyflow_ths`+`get_ths_member`，`--top-concepts`默认8；只查资金流前排有限概念成员，默认预取 max(40, Top-M*5)，成员数≤300剔容器概念=GAP B)]；默认 `--main-line hybrid` 用 LLM 只过滤同花顺概念分支[不新增事实/不否决稳定申万主线/不做买卖建议，异常、超时、非法输出或红线命中时关闭概念分支并标 `fallback_l2`]；`hybrid --no-llm` 与 `--main-line l2+concept` 明确使用机械概念分支，`--main-line l2` 为纯申万口径 → 区间 OHLCV[`get_stock_daily_range`] → 首次加速(board-aware)+主线缓涨入池、缩量回踩/贴MA5/乖离信号、趋势破坏[跌破MA10/连破MA5]退池，落 `trend_leader_pool` 状态机[派生信号层，池内身份=裸码归一] → 渲染盘后只读观察清单[展示有效快照数、命中门槛、来源/降级状态与 LLM 状态；全标 [判断]、守红线不出价位/不给买卖建议/不写计划层；触发列分涨停/双创15%加速，概念分支票标「二级·分支:概念名」] + 钉钉；候选展示 **5/144/233 日均线位置**[`utils.ma_position`，出处课程第一课「同题材优先选站上三线的票」；纯 [事实] 算术标注，样本不足标 `·` 不硬算，**不计分/不进 PK 输入契约/不作硬过滤门槛**，**前复权口径**[`utils.qfq`；未复权跨除权会把方向标反，实测 1.9% 分红即可翻转 MA233 结论；因子取不到标 `—` 不硬算]，扩窗 400 自然日、检测器仍吃 90 自然日切片故行为不变[长窗失败退回短窗]，每日重算随 `last_signal_json` 落池[存结构不存渲染串]]；本次口径只影响新扫描，不回溯清理历史池；`daily` 三档=裸[落池+推]/`--no-push`[落池+仅打印]/`--dry-run`[内存副本跑不落池不推，历史校准]，`pool` 只读看池[`--status`/`--json`]；同日重跑/推送失败重试 refreshed 仍合并展示不丢；`--top-k`/`--top-concepts` 须正整数；工作日 21:30 per-task launchd[接 volume-watch 21:00 之后]，不进 `schedule`/APScheduler）
- `python3 main.py string-yang daily ...`（主线板块串阳首阴股票池：主线判断=成交额集中度[`daily_volume_concentration` Top-K 申万二级] + 同花顺概念分支[`get_concept_moneyflow_ths`+`get_ths_member`，成员数≤300剔容器] + 近 N 日老师观点[`teacher_notes`] → LLM 只裁决主线申万二级/概念分支，不选股、不生成买卖建议，失败或无有效裁决降级成交额 Top-K；候选=申万二级∈主线 或 概念∩主线概念 → 区间 OHLCV[`get_stock_daily_range`] → 排除 ST/退市风险 → 只筛“昨日以前连续≥5根阳线、串阳段无涨停且最大单日涨幅≤7%、最近20个交易日无涨停、首阴收盘价/MA60≤1.08、今日出现第一根放量阴线[今日成交额>前5个交易日最大成交额]”的确认票，不输出尚未出阴线的预备池；概念分支票标「申万二级·分支:概念名」；按今日成交额/前5日最大成交额排序，MD 落 `data/reports/string-yang/YYYY-MM-DD.md` + 钉钉；`--no-llm` 强制降级成交额 Top-K，`--top-concepts`/`--teacher-lookback-days` 控制证据窗口；全标 [判断] 守红线[不出价位/不给买卖建议/不写计划层/不入关注池]；三档=裸[落报告+推]/`--no-push`[落报告不推]/`--dry-run`[仅打印不落不推]；工作日 21:50 per-task launchd[接 market-timing 21:40 之后]，不进 `schedule`/APScheduler）
- `python3 main.py daily-leaders propose|show|confirm ...`（每日最票候选确认流：`propose` 汇总复盘预填、趋势池、历史最票、老师观点与认知证据，生成 `data/reports/daily-leaders/` Markdown/JSON 确认稿；`--push` 推送钉钉 Markdown 草稿；`show` 只读查看；`confirm --date ... --input-by ...` 经用户确认后写入复盘第 5 步并同步 `leader_tracking`。v1 仅支持 DingTalk Markdown + Codex/CLI 确认，钉钉按钮 callback/直接写回 deferred 到 v2；全程守红线，不给买卖建议、不出价位；工作日 21:00 per-task launchd[使用届时可用资料]，不进 `schedule`/APScheduler）
  - 2026-10-13 最票备选隔离：LLM 判为「备选」的条目仅存入 `backup_candidates` 观察区，不授予最票属性、不占可确认名额，也不因名单不足而用容量兜底重新入选；「剔除」不进入确认名单。显式备选/剔除状态优先于旧 `leader_role`/`attribute_type`，不因缺失或失败的 LLM 状态而失效；新稿标记 `candidate_policy.backups_observation_only=true`，分别统计备选与剔除数。旧稿展示隔离降级项并提示重新生成，`confirm` 在事务前拒绝含降级状态的主名单及空主名单；观察区不随「全部录入」写入。未带降级状态的正常模型失败/`--no-llm` 兜底口径不变。
  - `daily-leaders propose` 的历史最票仅作身份与曾入选对照，不独立产生候选，不继承历史属性或排序加分；“是否曾入选”按股票身份匹配，与当前行业归类解耦，合法代码优先；无代码旧记录仅按历史与当日行情/预填均无冲突的名称回退。资金流旧简称经历史补码后须重新刷新当日行情，按当日名称和申万二级展示。旧票须重新命中当日复盘预填、涨幅强度或资金流领涨，并通过现有成交额门。确定性兜底「趋势中军」仅指同板块候选的成交额容量领先，未验证趋势形态，报告须明确说明；新稿以 `candidate_policy.history_context_only=true` 标记，旧稿不冒充新口径。
  - `daily-leaders propose` 优先按当前申万二级归板块，未映射票标「未分类」且概念只保留为来源证据；属性固定为趋势中军/连板核心/前排活跃/弹性前排，10/20/30cm 独立为板型。LLM 仅复核预收敛后的最多 30 只，必须完整覆盖且不得夹带池外股票；程序强制同板块同属性仅 1 只、股票全局唯一、最终最多 15 只。`--max-candidates` 仅接受 1..15；LLM 失败或 `--no-llm` 仍按相同硬约束确定性兜底。`confirm` 复用提案层 Unicode 空白压缩板块键并在事务前重复校验三项硬约束，旧稿不合规直接拒绝；展示内股票代码支持有/无空白及合法交易所后缀，非法后缀或与显式 `stock_code` 冲突时 fail-closed；合法股票代码以裸 6 位写入第 5 步并优先作为 `leader_tracking` 身份，旧 payload 无代码才回退名称；同股同规范板块属性的旧名称型 tracking 行仅在全局及同批名称映射无歧义时于事务内迁移/合并。
- `python3 main.py pattern-scan daily ...`（形态篇选股形态观察清单，出处 `teacher_notes#444` 鞠磊《形态篇（第一节技术课程）》、认知 `cog_3b32e660`：板块优先——默认复用同日串阳首阴报告的 LLM 裁决（申万二级 ∪ 同花顺概念，沿用归档中明确标注的成交额兜底；归档缺失或无可用裁决时标记来源失败），显式 `--top-k` / `--top-concepts` 仅按归档顺序限制已入选范围，四条个股条件仍按行情计算 → 板块内全量剔 ST → 逐票拉 300 自然日 OHLCV[`get_stock_daily_range`]+复权因子[`get_stock_adj_factor_range`] → **前复权**[`utils.qfq.apply_qfq(keys=OHLC_PRICE_KEYS)`，**含 open**：判 K 线阴阳须 close/open 同坐标系，只复权 close 会在除权日把阳线判成阴线；因子取不到整票剔除计 `qfq_failed`，绝不退回未复权硬算] → 四条件共振[`utils.pattern`，缺一不可]：①均线多头排列 MA5/10/20/30/55 严格递减[恰等于不算排列，与 `ma_position`「站上」同口径] ②MACD 零轴上方金叉**或零上运行**[判定字段 `zero_axis_bullish`=DIF 与 DEA **同时**>0 且 DIF>=DEA；只看 DIF 会把「DIF 翻正而 DEA 仍零下」的纠结段误判为零上，与课程「零下金叉难成主升浪」相悖] ③量能节奏[近 20 交易日放量阳线(当日 `vol` 同时站上 5/13 日**均量线**)占阳线≥50%(课程说「大部分」不是「每根」)，且完整「放量阳→缩量阴」≥1 组，放量阴线打断待成组的放量阳；**用 `vol` 非 `amount`、窗口 5/13 非 ma-breakout 的成交额 5/10，两套故意不复用**] ④尚未加速[近 20 交易日无涨停/双创15%+，复用 `trend_leader.detectors.accel_threshold` board-aware 单一真源；前三条成立但已加速单列 `already_accelerated`] → 按今日成交额降序渲染 MD 落 `data/reports/pattern-scan/YYYY-MM-DD.md` + 钉钉；样本不足与「形态不满足」分开计数不折叠[次新股不得被误报为形态破坏]；全宇宙取数失败 → `source_failed` 落失败报告+推告警+非零退出，报告显式写「不代表已完成筛选后的空池」；全标 [判断] 守红线[不出价位/不给买卖建议/不写计划层/不入关注池]，报告显式声明「形态成立不等于应当买入」，课程举例个股只作认知实例历史样本不进推送；三档=裸[落报告+推]/`--no-push`[落报告不推]/`--dry-run`[仅打印]；无池无状态不写库；工作日 22:45 per-task launchd[接 daily-leaders 21:00 之后，逐票双调用实测 883 只 23 分 12 秒故单独占窗口，避开 string-yang 21:50 / earnings-digest 22:00 并发]，不进 `schedule`/APScheduler）
- `python3 main.py board-break daily ...`（断板反包观察清单：昨日连板≥2 断板[≤6%未跌停，10cm 主板剔 ST] → 八维度加权打分[主线/增减持(减持按250日分位翻极性)/定增/公告/业绩/近10日涨幅/MACD，全 [判断] 附依据明细] + LLM 两两 PK 循环赛[熔断/红线过滤，`--no-llm` 关] → 双排序 MD 落盘 `data/reports/board-break/` + 钉钉；三档 裸/`--no-push`/`--dry-run` + `--date`；候选展示 **5/144/233 日均线位置**[`utils.ma_position`，出处课程第一课「同题材优先选站上三线的票」；纯 [事实] 算术标注，样本不足标 `·` 不硬算，**不计分/不进 PK 输入契约/不作硬过滤门槛**，前复权口径随打分依据明细末行展示，末根非 T 日与乖离/MACD 一并降级]；`source_failed` 落失败报告+推告警+非零退出；无池无状态，隔日交易归用户；工作日 21:20 per-task launchd[volume-watch 21:00/sector-correlation 21:15 之后、trend-leader 21:30 之前]，不进 `schedule`/APScheduler）
- `python3 main.py emotion-leader daily ...`（情绪核心生命周期只读监控：从 `daily_market.raw_data` 重建非 ST 连板，二板候选、三板或当日高度前二晋级，合并复盘第5步人工核心；以启动日前收盘为基准，用全 OHLC 前复权统计最大/区间涨幅、距峰值、最高连板与当日状态；当期核心与历史核心退潮反馈（含修复）分区，各前12只；人工确认含确认日起5个交易日有效（age 0..4），最近10个交易日内涨停（age 0..9）、有效人工确认或已刷新核验的当日生命周期新高进入当期。组内先比较数据可判、历史最高板，再比较有效人工优先权、最近涨停日（缺失用启动日）、最大涨幅、创新高和当日绝对涨跌幅；不设正涨幅门槛。日历按逐自然日完整的 trade_calendar 验证，不用行情样本数计龄；缺日历/行情/确认日期单列待核验，不判为退潮。人工到期也适用超过20交易日且回撤≤−30%的归档规则，无涨停记录者从最后确认日计龄；归档缓存保留真实 metric_as_of，不作为今日反馈；固定比较目标日与此前20个开放日非ST最高连板，严格创新高时输出打开高度核心启动日，高度对比属 `[事实]`、启动日节点候选属 `[判断]`，窗口或启动日缺口=`missing_data`；波段属 `[判断]`，归档只改展示；默认读取目标日前最近同口径日报增量刷新上期活跃/本期新增/重新触发者，已归档未触发者只复用旧指标并标 `metric_as_of`，`--full-refresh` 强制全量；目标日涨跌停事实不完整=`source_failed`，历史/行业/单票行情复权缺口=`partial`，不得报成空池；三档=裸[原子落MD+JSON并推]/`--no-push`[只落]/`--dry-run`或`--json`[不落不推]；不写 SQLite/持仓/关注池/计划层）
- `python3 main.py ma-breakout daily ...`（4日均线二波尾盘观察池：只保留工作日14:50单次实时快照，CLI仅允许上海当日14:45～15:00且交易日执行；历史龙头宇宙仍只取近60自然日、复盘第5步人工确认的 `leader_tracking`，`trend_leader_pool` 不作默认来源；历史9个完成交易日用 `get_market_daily_quotes`，目标日以 `get_realtime_quotes` 实时价和累计成交额合成临时bar[新浪amount元→Tushare daily千元]，复用 MA4 重新拐头[今日MA4>昨日，昨日<前日<前两日]+累计成交额突破MA5/MA10+快照时未涨停条件；实时行情日期须为当日、最多陈旧10分钟，全批失败重试1次、缺票补取1次，全部不可判=`source_failed`、部分缺失/陈旧=`partial`；按累计成交额降序落 `data/reports/ma-breakout/YYYY-MM-DD.{md,json}` + 钉钉，显式标 `[判断·实时快照]`、尚未收盘确认；`--no-push`落盘不推，`--dry-run`/`--json`不落不推；非当日/非时间窗/非交易日跳过，不再回退上一交易日、不再运行21:35收盘版；不写SQLite/交易计划/关注池，不进`schedule`/APScheduler）
- `python3 main.py intraday-monitor check [--dry-run] [--json]` / `intraday-monitor e2e-test [--rule-id RULE_ID] --input-by USER --confirm-real-push [--json]`（可扩展盘中实时监控与独立每3分钟 launchd，额外 09:59 最后补扫；长期单标的规则包括新浪实时 `000001.SH` 上证指数从 `<3955` 站上 `>=3955`，以及同花顺官方实时 `883421.THS` 同花顺全A（沪深）相对昨收单日涨跌幅严格 `<-4.00%`，等于不触发，点位/昨收/更新时间不完整或陈旧时 fail-closed；临时规则含 2026-08-31 `300285.SZ` 国瓷材料严格跌破 67.22 元、2026-08-31～09-02 `688361.SH` 中科飞测严格跌破前 5 个已收盘开放日的前复权 MA5，以及 2026-09-09～09-22 好想你严格突破 11.24 元、品渥食品严格突破 25.89 元、良品铺子严格突破 10.17 元；均线证据不完整时 fail-closed；横截面规则 `limit-up-amount-100b-before-1000` 在上海 `09:30<=quote_time<10:00` 批量扫描最新价达到交易所正式涨停价且当日累计成交额 `>=100亿元` 的 A 股，同股当日只提醒一次，覆盖主板/ST/双创/北交所分币舍入、基金排除、沪深前五开放日与北交所首日无涨跌幅限制排除；部分响应不得伪装完整空池。历史临时规则与下线规则保持既有语义；两类状态独立 pending 先落盘、发送失败同日及窗口后重试、跨日过期，runtime 切换 guard 同时保护；`e2e-test` 仍只验证单标的且须单独授权；不写 SQLite/TradeDraft/TradePlan/持仓/关注池，不构成买卖建议；Mac 休眠期间不触发）
- `python3 main.py intraday-summary run [--dry-run|--no-push] [--json]`（全市场盘中半小时扫描：09:30/13:00 建基线，10:00/10:30/11:00/11:30/13:30/14:00/14:30/15:00 以新浪实时全市场两点快照差分，汇总涨跌扩散、涨幅中位数、成交额增量、4宽基、申万二级与个股波动后推钉钉；只读交易日历，股票清单≥4000、有效行情覆盖≥95%、行情当日且≤10分钟陈旧；缺上一槽位=`partial` 明示未计算，行业/指数缺失只降级对应段；报告先原子落盘，pending 成功后才记 sent，同槽位去重、跨日过期；不写 SQLite/计划层/持仓/关注池，不预测方向、不构成买卖建议；独立 launchd 每分钟轻量 tick、仅槽位后5分钟进入 Python，Mac 休眠错过不补）

2026-11-18 用户确认盘中扫描默认采用精简版：一句结论、核心变化（本期与上期对照）、板块持续性。本地同槽位 MD/HTML 保留折叠明细，钉钉短列表正文包含个股波动榜，上行、下行各五只。缺口直接显示，原调度及发送去重沿用。见 `docs/intraday-summary-report.md`。

- `python3 main.py morning-brief daily [--date YYYY-MM-DD] [--dry-run|--no-push]`（盘前早报：①隔夜行情快照[标普/纳指/道指+纳斯达克中国金龙(PGJ代理)+黄金/原油/铜，registry 逐标的失败隔离标缺] ②海外/国内要闻[复用 `macro_flash.collector` 金十采集器，窗口=上一交易日 20:00→今 08:00 接盘后档不重叠，`config.yaml` `morning_brief.keywords` 双主题词表归组+important「其他要闻」兜底，每主题15/其他5条] → 落 `data/reports/morning-brief/YYYY-MM-DD.md` 原子写 + 钉钉[18KB 整块截断复用 macro-flash formatter]；金十失败=`source_failed` 落失败报告+推告警+非零退出，单标的行情失败只降级对应段=`partial` 缺口在报告头显式列出；非交易日守卫[dry-run 豁免]；三档=裸[落报告+推]/`--no-push`[落报告不推]/`--dry-run`[仅打印]；全为转述事实层无 LLM 生成段、不扫红线关键词[红线约束生成不约束事实]，不写 SQLite 业务表/计划层/关注池、不构成买卖建议；工作日 08:00 per-task launchd[接 calendar-sync 06:30 / today-pre 07:00 之后]，不进 `schedule`/APScheduler）
- `python3 main.py tail-scan daily ...`（盘中尾盘强势股扫描：14:40 单次快照全市场实时行情[`get_realtime_quotes`，单点脆弱源失败重试一次仍失败 → `source_failed`] → 四条件筛选[涨幅>7% ∩ 非ST ∩ 成交额>20亿 ∩ 未涨停，全 [事实]；涨停按实时价是否触及板块制度、前收盘价及交易所分币舍入后的正式涨停价判定，在事实卡/PK前剔除；上市后前5个开放日不套用常规理论涨停价，上市日或所需交易日历无法确认时 `source_failed`；阈值可用 `--min-pct`/`--min-amount` 调] → 四维事实卡[逻辑:T-1主线申万二级Top-K+同花顺概念资金流T-1Top-M+老师观点命中 / 三位一体:候选池涨幅名次+指数背景 / 节奏:近5日涨幅/MA上方/连涨天数/半日放量追平昨日全日节奏代理`first_surge` / 节点:距前高/是否破前高，单维度取数失败只降级不中断整批] + 产业逻辑增强[主营:Tushare `stock_company` 主源/AkShare `stock_zyjs_ths` 补缺，为扫描时当前公开静态资料、非历史 as-of，摘要优先级=`main_business`>`introduction`>`business_scope`；产业链位置仅基于申万二级+主营摘要+产品受控归纳；近30自然日催化只读 `teacher_notes` 精确代码/慧博精确名称/`industry_info` 基于申万二级/主营摘要/产品/已验证概念标签受控匹配，证据按 [事实]/[老师观点]/[研报观点]/[来源陈述] 分层，失败仅降级对应维度] → 粗权重分仅用于PK强池截断[`PK_POOL_MAX=12`]与排序破平[不进PK prompt] + LLM 两两 PK 循环赛[180s预算熔断/无效场率>50%熔断/红线过滤，`--no-llm` 关，候选<2只自走`status=skipped`] → 渲染 MD[排序为 [判断]，每票显示 `[事实·主营]`/`[判断·产业链位置]`/近期催化分层标签，含数据时效声明:实时快照 vs T-1逻辑/板块；本地 MD 全量，钉钉超长时≤18000 UTF-8 bytes 且最多展示前12个完整候选块并附完整报告路径] 落盘 `data/reports/tail-scan/` + 钉钉；候选展示 **5/144/233 日均线位置**[`utils.ma_position`，出处课程第一课「同题材优先选站上三线的票」；纯 [事实] 算术标注，样本不足标 `·` 不硬算，**不计分/不进 PK 输入契约/不作硬过滤门槛**，**前复权口径**[`utils.qfq`；未复权跨除权会把方向标反，实测 1.9% 分红即可翻转 MA233 结论；因子取不到标 `—` 不硬算]，历史收盘+实时价比较[实时价缺失也标 `—` 不拿 T-1 冒充盘中]，扩窗 400 自然日、原有指标仍吃 40 自然日切片故行为不变[长窗失败退回短窗]]；三档 裸/`--no-push`/`--dry-run` + `--date`；`source_failed` 落失败报告+推告警+非零退出；无池无状态，不写交易计划/关注池；工作日 14:40 per-task launchd[`com.alyx.tradesystem.tail-scan`]，不进 `schedule`/APScheduler；休眠期间不触发[需盘中 mac 唤醒]）

  - `tail-scan` 概念层固定分两层同时展示：`get_stock_concept_memberships` 按候选反查同花顺 `type=N` 的扫描时当前快照（非历史 as-of），复用共享成员数 `<=300` 过滤，报告归属概念最多展示 5 个并保留总数；T-1 热概念严格取上一交易日资金流，先按 `company_num<=300` 剔除容器再补足 Top8，每票最多展示 2 个命中。完整归属仅供报告与产业证据，不进入粗分或 PK；兼容 `concept_names` / `in_hot_concept` 仍表示热命中；`source_failed` / `coverage_failed` / `member_failed` / `missing` 必须分别表达，不得把失败写成未命中。

- `python3 main.py monthly-pattern daily|pool|monitor|monitor-daily|backfill|facts-backfill ...`（完成月月线模式观察池：全市场月线 + `adj_factor` 前复权，只在月末完成后扫描“基本面月线趋势 / 题材月线进攻 / 月线再加速”三策略；每个完成月以股票基础资料 `L/D/P` 全状态按 `list_date/delist_date` 做历史 as-of 外部宇宙覆盖认证，只有带 `monthly_pattern_bar_manifests` certified 收据的月线事实可扫描；供应商新旧证券影子代码重复仅在同交易所、完整且有效的月线九字段与复权因子一致、唯一对应宇宙内 canonical code 且窗口内无角色反转/链式映射时抑制并留版本化 manifest 收据，缓存复用校验九字段摘要并将持久化六字段+复权逐项对照 canonical bar，schema/摘要/计数/事实损坏即 cache miss，否则 fail-closed，不拼接分段行情或迁移旧 episode；`daily` / `backfill` 必须显式带 `--input-by`；财务按公告日 as-of，同公告日修订按内容哈希追加保存，无法证明独立公开日的版本只能从首次观测日起可见；年报可标 `fundamental_verified`、中报只作 `pre_screen`，财务源缺失时保守停在技术候选层；基本面 verified 只有后续严格下一完成月仍满足条件才转 active；active 转弱进入 risk，risk 仅在完成月技术严格重新转强且对应财务/主线资格恢复后回 active；最近两个严格相邻完成月均收于月 MA5 下方后进入 episode 终态 exited，后续重新命中另开新 episode；历史行业映射无 as-of 能力时题材策略 fail-closed，不以当前行业穿越回放；主线仅取申万二级成交额稳定前排并明确标 `[判断]`；原始五表[`monthly_pattern_bars` / `monthly_pattern_bar_manifests` / `monthly_pattern_financial_snapshots` / `monthly_pattern_runs` / `monthly_pattern_pool`]与 `data/reports/monthly-pattern/` 保持原契约，另有两张独立派生事实/审计表；默认落库+报告+钉钉，`--no-push` 落库报告不推，`--dry-run` 内存副本不落不推；每月 2 日 23:10 per-task launchd 单次运行，休眠错过可接受，不进 `schedule`/APScheduler；不写 `TradeDraft` / `TradePlan` / 关注池，不给买卖建议）
  - 日报重点漏斗：全量技术候选只保留后台计数；只有 `fundamental_verified` / `active` 且财务证据 verified 的股票进入固定 100 分综合评分（技术30、主线25、基本面20、行业估值10、分行业合同负债/研发投入10、数据完整度5）。估值只读目标日前最近成功 `daily_basic`，最多 7 天且市场覆盖≥90%；金融行业优先 PB，其他行业优先正 PE(TTM)，缺失回退 PS(TTM)/PB，只在同申万二级+同指标、样本≥5 的组内算分位。日报按申万二级聚合展示板块内降序 Top10，并从无 risk、行业明确、数据完整度≥4 的股票中给全局 Top3；评分只改变报告重点层，不写回池状态、不生成计划或买卖建议。
  - 历史顺序硬门：扫描日早于现有 `monthly_pattern_runs` 或 pool episode 的最大状态日期时必须 fail-closed；历史更正只能从可信检查点重建完整后缀，禁止在 live pool 上把未来状态回灌旧月份。
  - 手工 `monitor` 为无状态只读影子任务：只复用已有 certified 完成月，最新月 as-of 宇宙须与 manifest 分母精确对账后排除合法退出代码，其余每票必须覆盖全局最新完成月且整窗无 bar 也计缺失；筛“前序连续阳月≥5 + 回踩月 MA5/10/20 多头且 low≤MA5≤close”，再用 T 日统一前复权日线以前四个连续自然月月末收盘 + 当前 T 日收盘计算动态 MA5，`close>=dynamic_ma5` 才进入当前主清单，失守的历史种子单列等待且不得晋级日/周共振，动态 MA5 无法判定的单列不可判并将运行标为 `partial`；目标月 as-of 值不用于新增完成月种子。等待桶仅为同一目标月的无状态日频快照，月度翻页后按新完成月重建，不持久化没有失效期限定义的旧等待项。随后计算日/周 MACD；默认日期遵守上海 15:30 收盘安全线，目标日 ST 身份独立于简称/可选行业源且空/非法结果 fail-closed；5/13 均量只作现有系统辅助事实，板块只作 `[判断]` 背景。默认只打印，`--save-report` 才落本地 Markdown；不写月线五表/池，不推送、不挂定时、不要求 `--input-by`。RSR/RSI、9/9/9、60 分钟背离、牛熊硬门和“低位”未确认前不得自动化。
  - `monitor-daily` 是独立自动编排：per-task launchd 每 15 分钟轻量 tick，runner 只在上海工作日 19:10（含）至 19:25（不含）执行一次重任务，避免 Mac 切换本机时区后漂移；只在最近已收盘开放日等于上海自然日今天时运行。生产禁截断；显式历史日期默认仅预览且永不推送，只有同时带 `--no-push` 才保存并推进基线。日期文件是 latest 摘要，每次调用另追加不可覆盖的 planned/delivery/final 审计记录；文件型 pending/sent 账本只落 `data/runs/monthly-pattern-monitor/` 和 `data/reports/monthly-pattern-monitor/`。只有同完成月的 `complete→complete` 比较个股，`partial/blocked` 不推进股票基线，健康指纹含所有缺口身份/原因，首次完整快照与完成月翻页只建基线；交易日历/初始化故障也落 blocked 健康收据，日历未确认时只落本地并挂 pending、不推送。动态 5 月线、日/周 MACD 与观察阶段变化才推钉钉，发送成功才记 sent，失败下次 at-least-once 重试；不写 SQLite 七表、月线池、关注池、TradeDraft 或 TradePlan，不进 schedule/APScheduler。

  - 完成月种子采用 AND 三态短路：结构损坏、非法 close、月份缺口仍优先 `blocked`；月内复权形态未知时，若任一其他可信硬门已明确失败则归 `not_matched` 并计 `shape_short_circuited_not_matched`，只有没有已知失败且最终结论仍依赖未知形态时才计 `blocked_price_shape`，且不得因此扩大 `matched` 种子集合。

  - `facts-backfill` 仅手工审计回补：`--dry-run` 从严格只读连接复制到内存副本，同票合并真正 blocked 的缺口与已知形态异常并生成 `receipt_hash`，partial 也给信息性预览；收据绑定 raw/manifest/既有派生事实输入水位，真实写入必须显式带相同 `--expect-receipt-hash`，且 unresolved、截断和事实漂移均为 0，并在 `BEGIN IMMEDIATE` 写锁内再次复核。A 股选股宇宙显式排除并审计 `200/201/900` 沪深 B 股，五个主分类与种子数须守恒；日线手/千元换算为月线股/元后做交叉验签，raw 月末复权因子也须一致；全市场月线源通过 as-of 覆盖门后才可认证 `certified_no_trade`，证据哈希绑定全市场月线与历史宇宙完整排序行摘要。确认后只在同一事务运行派生两表专用 schema ensure，表、索引、防改触发器按 SQL 指纹验签，DDL 与事实共同提交或回滚，禁止调用全库 migrate；只追加 `monthly_pattern_derived_month_facts` 与 `monthly_pattern_derived_fact_runs`，不覆盖 raw 五表，不伪造月 K，不挂 launchd、不推送。

## 规则与模板入口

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

盘中临时监控补充：`intraday-monitor` 新增美迪西 `688202.SH <87.65元`，2026-09-07～10-06（首尾包含，30自然日）有效，仅交易日盘中每3分钟检查。等于不触发，首次已命中提醒、持续命中去重、恢复后重新跌破提醒；到期停止该规则，不影响其他监控，不写持仓、关注池或计划层。

2026-09-20方盛制药监控续期：旧规则 `fangsheng-reach-11-11-20260903-16` 已到期并退出默认监控与真实测试入口，历史定义和状态保留供审计。新规则 `fangsheng-reach-11-11-20260921-1012` 从下一交易日2026-09-21重新计满10个交易日，至2026-10-12（首尾包含；9月21、22、23、24、28、29、30日及10月8、9、12日），不追补9月17、18日。仍监控新浪实时 `603998.SH >=11.11元`，等于触发；首次已命中提醒、同日持续命中去重、回落线下再触达提醒。10月13日起停止该规则取数与推送；使用独立规则标识，不修改旧命中记录，沿用盘中每3分钟及现有钉钉、日历、新鲜度守卫，其他监控不变。

盘中临时监控补充：`intraday-monitor` 新增好想你 `002582.SZ >11.24元`、品渥食品 `300892.SZ >25.89元`、良品铺子 `603719.SH >10.17元`，2026-09-09～09-22（首尾包含，14自然日）有效，仅交易日盘中每3分钟检查。三条均为严格突破，等于不触发；首次已在线上提醒、持续命中去重、回落后重新突破提醒；到期停止对应规则，不影响其他监控，不写持仓、关注池或计划层。

### AI 协作规则（真源 `.agents/rules/`）


| 规则文件                      | 作用                                                                    |
| ------------------------- | --------------------------------------------------------------------- |
| `language.md`             | 所有 AI 输出使用简体中文，代码标识符保持英文                                              |
| `karpathy-behavior.md`    | 行为基线：先校验假设、简洁优先、精准修改、目标驱动验证，减少 Agent 常见失误                            |
| `dev-workflow.md`         | 开发三阶段流程：设计验证方案 → 实现（含单测）→ 执行验证并报告                                     |
| `implementation-plan.md`  | 实施计划必须含范围、分层测试、验收命令与完成标准；不强制固定多 Agent 分组                         |
| `solution-format.md`      | 技术方案 / 执行计划 / 业务逻辑解析默认使用结构化章节、表格与纯 Mermaid 图表输出                       |
| `test-design.md`          | 分层测试设计：金字塔原则、隔离原则、自底向上执行                                              |
| `post-dev-review.md` | Codex MCP 轻量只读审查（2026-11-21精简）：仅高风险改动触发单路 Codex MCP 只读审查（不可用时退回 1 名会话内审查者），最多两轮；常规/UI 改动免强制审查 |
| `skills-sync.md`          | CLI / API / Skills 变更后同步 `INDEX.md`、跑 `test_cli_smoke`、检查受影响 SKILL.md；新增顶层 subparser 必加 `ARCHITECTURE_COMMANDS` 参数化 |
| `launchd-deploy.md`       | macOS launchd 定时任务部署规范：包装脚本必须 set PATH + source env；安装后必须 launchctl start 真触发验证；LLM 任务超时建议 180s+ |
| `tdd-commit-strategy.md`  | TDD 实施完成后按功能层次切 commit（不每个 R/G 一个、不全 squash）；commit message 标 What/Why/TDD 轮数；`git add` 用具体路径不用 `-A` |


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

- [technical-design.md](/Users/alyx/tradeSystem/docs/templates/technical-design.md)
- [execution-plan.md](/Users/alyx/tradeSystem/docs/templates/execution-plan.md)
- [api-contract.md](/Users/alyx/tradeSystem/docs/templates/api-contract.md)

## 主题索引

1. [00-core-trading-framework.md](/Users/alyx/tradeSystem/.cursor/agent-context/00-core-trading-framework.md)
2. [10-agent-collaboration.md](/Users/alyx/tradeSystem/.cursor/agent-context/10-agent-collaboration.md)
3. [20-architecture-and-data.md](/Users/alyx/tradeSystem/.cursor/agent-context/20-architecture-and-data.md)
4. [30-runtime-and-ops.md](/Users/alyx/tradeSystem/.cursor/agent-context/30-runtime-and-ops.md)
5. [99-full-reference.md](/Users/alyx/tradeSystem/.cursor/agent-context/99-full-reference.md)


- 历史天量：`python3 scripts/main.py volume-record daily --date YYYY-MM-DD --input-by USER [--metric both|volume|amount] [--no-push] [--dry-run] [--json]`，默认成交量/成交额分别核验上市以来严格新高，随20:00盘后既有调度归档并推钉钉；简洁名单、倍数与双创结果，一句缺口提示，详细诊断留本地。`volume-record push --date YYYY-MM-DD --input-by USER`只补发归档、相同内容去重。完整契约见`.agents/skills/market-tasks/SKILL.md`历史天量章节；只写`data/reports/volume-record/`报告/基线/回执，不写业务库或池计划。

- `python3 main.py no-new-low daily ...`（七天横盘不创新低盘后观察，出处 `teacher_notes#548`：每票最近 8 根有效 K 线首根为基准，后续连续 7 根前复权最低价不低于基准，相等允许、停牌日不占根数；另以总振幅≤12%、收盘相对锚点最大偏离≤8%、期末净漂移≤±5%硬性排除台阶式上涨/大幅冲高回落；全市场日线与复权因子经过唯一性、有效行、联结率和目标日宇宙覆盖硬门，剔 ST、退市及沪深 B 股；全量候选写 JSON，并按申万二级当前成分快照列板块，板块仅展示、不参与筛选/强池/PK，缺失或失败显式 `partial/source_failed`；按横盘收敛事实预截前 12 只（成交额仅最后破平）进入最多 66 场 LLM 两两循环赛，禁止奖励区间上涨/低点大幅抬高/相对强度，按胜场、同胜场组直接交手胜场、横盘事实排序，完全同证据共享名次且不按代码制造排名，熔断时不伪造名次；核心行情 `source_failed` 告警且非零退出；先原子落 `data/reports/no-new-low/YYYY-MM-DD.md/.json/.html` 再推钉钉；支持 `--no-push` / `--dry-run` / `--no-llm`；无池无状态，不写 SQLite、持仓、关注池、认知或计划层，不给买卖建议；工作日 23:20 独立 launchd，不进 `schedule`/APScheduler） 全量合格名单在 Markdown / 可搜索 HTML 按板块展示（板块内代码顺序仅供查找），极窄横盘前 12 只及 PK 单列附表；钉钉明确标记摘要，名次不代表综合质量。

2026-10-29 七天横盘不创新低故障修复：Tushare 镜像客户端固定向根地址按请求体接口名路由，兼容 SDK 1.4.25 追加接口路径的变化；HTTP/协议错误不得降成空表，初始化须返回有效目标日历。证券宇宙、日线和复权接口失败保留来源错误（隐藏上游账户链接），不再被 `rows:0` 覆盖；真实空结果仍接受原数量/覆盖硬门。手工补跑使用 `no-new-low daily --date YYYY-MM-DD --no-push --input-by USER`，定时入口请求者默认 `launchd`，报告记录 `input_by`。

发布审查补充：日历窗口逐自然日核验完整性；行情与复权代码在数值过滤前独立查重；模型返回非法 winner 类型按无效对局处理，不得打断报告归档。

2026-11-01：`volume-watch daily` 必须显式提供非空 `--input-by`；Make 入口默认 USER，既有21:00 runner 固定 launchd。请求者及开始/采集完成时间写入 `source_json.audit` 与 `capacity_trend.audit`；刷新回退保留旧证据审计，本次尝试审计在 `latest_attempt.audit`。手动补采使用 `--no-push`。

2026-11-01 容量板块与历史：日报/正式复盘只读派生近10个开放日的板块汇总、动态样本比例及同股同分类变化；trend沿用--days（容量上限60）。完整SSE日历锁窗，旧快照未计算/缺日/失败/回退显式展示并阻断跨日比较；换榜和改类单列，比例只代表Top20可计算样本。两市成交额及来源另列，不新增采集/落库/调度。详见 `docs/capacity-trend.md`。

2026-11-01 昨日涨停股次日反馈：既有盘后任务新增 raw_data.strong_stock_feedback，严格上一开放日名单，复权高点触及/开收盘/收阴独立统计；行情与前高覆盖分开，缺源不补零。随原信封落库；正式复盘③情绪只读同日块，不改断板统计/评分/池/计划。见 docs/strong-stock-feedback.md。

2026-11-02 强势股反馈历史分组：来源日首板/连板与常规10/20/30cm独立分组，未知单列；只读完整SSE日历锁定近5/10/20日，complete/empty按股票日合并，缺日不凑窗、不补零。日报摘要与正式复盘20日明细/图表共享口径，历史不补采不补写。见 docs/strong-stock-feedback.md。

2026-11-05 已停用板块核心联动展示，历史分析器与归档来源核验保留。新复盘 HTML 和盘后报告均不再生成该模块。见 `docs/sector-core-linkage.md`。

2026-11-02平均股价临近26元监控：`avg-price-near-26-20261102-27` 使用通达信独立身份 `880003.TDX`，固定26元±1%（25.74～26.26元，含边界），不是均线或同花顺全A；有效期2026-11-02～11-27首尾包含，共20个开放日，11月28日起停用。沿用盘中每3分钟、首次已在区间内提醒、持续在区间内去重、离开后再进入可重推及钉钉。`TdxProvider.get_realtime_quotes` 仅接受该身份，显式请求 `get_index_bars(8,1,'880003',0,2)`，验证两根升序唯一、交易时段原始日期时间及有限正数OHLC；采用最新1分钟K线close而非逐笔价，pytdx已还原价格、不再缩放，不将分钟量额冒充当日累计量额，不伪造昨收或以抓取时间代替行情时间。保留原日/周线能力与有限节点fallback；服务仍严格执行当日/10分钟新鲜度与未来时间守卫，缺源为source_failed（其他来源正常时partial）、不产生该规则基线或告警，不把失败解释为未临近。不改现有其他规则与两份状态账本，不写业务库、持仓、关注池或计划，不发送真实测试消息；模拟测试不代表真实源或钉钉送达已验证。

平均股价发布审查补充：分钟节点验收与监控服务共享 `utils.realtime_quote` 的同一当日/10分钟/未来2分钟策略；陈旧或超前首节点必须关闭并继续尝试后续节点，全部失败不出快照。盘中单socket操作超时不超过1秒、节点尝试软预算5秒（已在途握手可能略跨预算，不是强制杀进程硬期限），日/周线原策略不变；统一入口先跑10:00即关闭的横截面扫描，避免新增慢源吞掉09:59补扫。原`guards`导出保持兼容；未取得真实分钟回包前，不猜测09:30/09:31或午休开盘标签并增加相邻分钟硬门，该契约风险与真实源/推送验收仍须如实说明。

2026-11-02收盘后新增安图生物（603658.SH）临近五周均线监控：`antu-bio-near-weekly-ma5-20261103-30`，有效期2026-11-03～11-30首尾包含，下一开放日起计满20个交易日，12月1日起停用。`threshold_mode=intraday_ma`扩展`threshold_period=week`（旧规则默认day不变）：动态五周均线=(前4个已完成交易周的前复权收盘价+本周最新价)/5，价格进入均线±1%（含边界）时推钉钉，盘中每3分钟，首次已在区间内提醒、持续在区间内去重、离开后再进入可重推。`weekly_history_dates`只读完整SSE日历按ISO周锁定周内最后开放日，节假日短周不写死周五、整周休市跳过、本周不冒充完成周；日线及因子从最早样本周起覆盖至严格上一开放日，100%日期对齐后统一前复权，并以实时昨收锚定当前价格坐标，不把周五价误当周中昨收。周末样本同周可缓存但跨日/跨周/昨收锚变化须重验，最新价每次刷新均线；日历/历史价/因子/实时行情缺失或陈旧均fail-closed，不用未复权或残缺样本硬算。仅新增该规则与通用周取样能力，保留其他规则、日均线语义和两份历史账本，不写业务库、持仓、关注池或计划，不发送真实测试消息。

2026-11-02收盘后新增通达信研究行业银行（881385.TDX）跌破五周均线监控：`bank-below-weekly-ma5-20261103-16`，下一开放日2026-11-03至11-16首尾包含，共10个交易日，11月17日起停用。盘中每3分钟检查，最新1分钟K线close严格低于动态五周均线时推钉钉，等于不触发；首次新鲜行情已在线下提醒、当日持续在线下去重、恢复后再跌破可重推；下一交易日首次新鲜行情仍在线下可再次提醒。均线=(前4个已完成ISO交易周最后开放日的指数收盘点位+本周最新分钟价)/5，复用完整SSE日历及跨日/周刷新；`threshold_history_mode=index`只取同一指数日线，不调用股票复权因子、不按昨收重缩放、不替换为同花顺881155、通达信880471或申万801780。旧规则默认stock_qfq不变，告警注明指数原始点位。TdxProvider白名单新增881385.TDX分钟及日线，支持与880003.TDX同批请求、单指数失败隔离；分钟保留原始行情时间、同日/10分钟/未来2分钟守卫，800根日线深度与完整目标区间校验，银行日线采用与分钟相同的5秒节点软预算和单socket最多1秒超时（在途操作非硬期限）。缺源/缺周末样本/陈旧行情fail-closed，不报未跌破或成功，不写业务库/持仓/关注池/计划，保留两份正式状态账本。真实只读取数与计算核对不代表盘中钉钉端到端送达验证。

- 一波延续／二波重启证据卡：随既有emotion-leader日报的已刷新核心生成，形态事实与板块Top20背景分开，旧卡/缓存/停牌/缺源不补零；原波段标签、候选和排序保持独立，无新写库/调度。正式复盘③核验同日来源。详见 [口径](docs/wave-evidence.md)。
- 每日涨跌广度：`main.py post`同批共享日线/ST，采集证券宇宙/申万二级，统计收盘≥5%与≤-5%数量及有效样本占比；随既有盘后信封/daily_market落库。5/10/20开放日历史缺日不补0，正式复盘②与波段证据卡同源只读；无新增调度/业务表/计划写入。见 `docs/market-strength.md`。

2026-11-03收盘后新增泛亚微透（688386.SH）临近46.56元监控：`fanya-micro-near-46-56-20261104-10`，从下一开放日2026-11-04至11-10首尾包含，共5个交易日，11月11日起停用。沿用固定价格附近口径46.56元±1%（46.0944～47.0256元，含边界），不是均线，也不要求只从上方接近。新浪实时取数，盘中每3分钟检查、触发推钉钉；每个交易日首次新鲜行情已在区间内提醒，当日持续在区间内去重，离开后再进入可重推。复用现有当日/10分钟/未来2分钟新鲜度与只读交易日历守卫，缺源/陈旧不建立该规则基线、不伪装为未临近；失败pending同交易日重试，到期不补发。仅追加规则、导出、默认注册、CLI说明及隔离测试，不改通用服务、其他规则或调度，不写SQLite/持仓/关注池/计划，部署保留两份状态账本；只读真实行情核对不等于盘中钉钉端到端验证，不发送真实测试消息。

2026-11-04开盘前新增汇顶科技（603160.SH）突破60.90元监控：`goodix-breakout-60-90-20261104-17`，2026-11-04至11-17首尾包含，共10个交易日，11月18日起停用。新浪实时价格严格高于60.90元才触发，等于不触发；沿用盘中每3分钟检查和钉钉，每个交易日首次新鲜行情已在线上提醒，当日持续在线上去重，回落至线下或相等后再次突破可重推。复用现有只读交易日历、当日/10分钟/未来2分钟新鲜度门，缺源或陈旧不建立该规则基线、不伪装为未突破；失败pending同交易日重试、到期不补发。仅追加规则、导出、默认注册、CLI说明及隔离测试，不改通用服务/行情源/其他规则/调度，不写SQLite、持仓、关注池或计划；部署保留两份正式状态账本。真实证券身份核对不等于盘中钉钉送达验证，不发送真实测试消息。

2026-11-04收盘后监控调整（优先于此前泛亚有效期说明）：泛亚微透688386.SH的`fanya-micro-near-46-56-20261104-10`已移出DEFAULT_RULES，生产不再取数或触发该规则；保留历史常量/导出/显式隔离回归及正式历史状态，不重写账本，下线前守卫须确认没有该规则待发送事件；既有服务在下次有效检查会将已停用规则pending标过期、不补发。新增钧达股份A股002865.SZ的`junda-breakout-42-15-20261105-18`：严格>42.15元，2026-11-05～11-18含首尾共10个交易日、11月19日起停用。新增安图生物603658.SH的`antu-bio-breakout-39-44-20261105-1202`：严格>39.44元，2026-11-05～12-02含首尾共20个交易日、12月3日起停用；不替换或延长原动态五周均线附近规则，两规则独立身份/状态，同股合批取价。两条新价格规则均新浪实时、盘中每3分钟检查及钉钉；等于不触发，每个交易日首次已在线上提醒、当日持续在线上去重、回落至线下或相等后再突破可重推。复用现有完整交易日历、当日/10分钟/未来2分钟新鲜度及失败重试/到期保护，不改服务/行情源/调度/其它规则定义，不写SQLite/持仓/关注池/计划；部署保留两份正式状态账本，不发送真实测试消息。

2026-11-04收盘后追加春立医疗A股（688236.SH）突破14.04元监控：`chunli-medical-breakout-14-04-20261105-18`，从下一开放日2026-11-05至11-18首尾包含，共10个交易日，11月19日起停用。新浪实时价格严格>14.04元，等于不触发；沿用盘中每3分钟检查及钉钉，每个交易日首次新鲜行情已在线上提醒、当日持续在线上去重、回落至相等或线下后再突破可重推。复用既有只读交易日历、新鲜度、失败重试及到期保护，不改服务/行情源/调度、不发送真实测试消息。泛亚下线、钧达及安图新价格规则和安图原五周均线规则保持；其它规则定义、正式两份账本、SQLite、持仓、关注池和计划不改。参数化测试同表追加春立，覆盖10开放日、严格边界、缺源/陈旧、去重/重入、失败重试和过期待发取消；不以模拟测试冒充实盘送达。

2026-11-28 盘中异动采样由本机 launchd 在 SSE 开放日每 10 分钟运行。同批多股的标题列出上冲和回落各几只。同股紧邻上一批已接收的提醒反向时，正文并列两段区间涨跌及现价相对第一段起点的位置。个股提醒在区间方向与当日涨跌相反时写明距昨收的幅度。同向重报保留触发原因，附上可核验的上次同向已接收提醒时间与价差。上一交易日晚手写复盘的个股与宽基关键位、个股区间成交额及提醒下一批表现汇总到本地。见[盘中异动说明](docs/intraday-events.md)。
