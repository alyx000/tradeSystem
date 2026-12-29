# 股票扫描、观察池与候选确认

先按[市场任务](../SKILL.md)核对授权、事实日与发送范围。以下按子命令查阅，各节独立。

按下方二级标题中的命令定位。盘后情绪自动化只读 `emotion-leader`，不启动断板扫描。历史回看先查同日归档，预览或落库的区别以各子命令为准。

## 情绪核心生命周期监控（emotion-leader）

- **核心跟踪排序**：当期核心与历史核心退潮反馈（含修复）分区，各前12只；人工确认含确认日起5个交易日有效（age 0..4），最近10个交易日内涨停（age 0..9）、有效人工确认或已刷新核验的当日生命周期新高进入当期。组内先比较数据可判、历史最高板，再比较有效人工优先权、最近涨停日（缺失用启动日）、最大涨幅、创新高和当日绝对涨跌幅；不设正涨幅门槛。日历按逐自然日完整的 trade_calendar 验证，不用行情样本数计龄；缺日历/行情/确认日期单列待核验，不判为退潮。人工到期也适用超过20交易日且回撤≤−30%的归档规则，无涨停记录者从最后确认日计龄；归档缓存保留真实 metric_as_of，不作为今日反馈。

每日盘后情绪变化与核心生命周期分析按[主入口](../SKILL.md)的固定流程执行。自动化只比较严格 T-1，默认按缓存增量刷新。只有显式手工校准时才用 `--full-refresh`。

```bash
scripts/project-python scripts/main.py emotion-leader daily --date YYYY-MM-DD --no-push --max-rows 12 --input-by codex_automation
```

- 原自动化仅在当日增量模式下，遇到此前 SSE 开放日明确失败且无股票记录的涨跌停来源时，核验本机 `data/reports/emotion-height-history` 中目标日前已取得的同日同类回执。核对哈希、来源、分页和股票身份后只读使用，来源记入 `recovered_sources`。不替代目标日，不补采、不改库、不重写旧报告。启动日改变时重新计算对应指标。
- **发现与晋级**：只读 `daily_market.raw_data` 逐日涨停事实，剔除 ST；二连板进入候选，三连板或当日非 ST 连板高度前二自动晋级。允许停牌造成日期间隔，但连板高度必须逐级递增；回看窗截断时只能按已覆盖开放日保守推断启动日。复盘第 5 步已确认且仍活跃的「连板核心/前排活跃/弹性前排」从 `leader_tracking` 合并为人工核心，不反向写库。
- **打开高度与节点联动**：固定比较目标日非 ST 二板及以上的最高连板数与此前 **20 个开放日**的最高连板数；只有目标日严格创新高才记 `height_breakthrough.status=triggered`，并输出该高度全部核心及其生命周期 `launch_date`。高度对比是 `[事实]`，将这些启动日列为「情绪节点日候选」是 `[判断]`；它不替代事件日历或市场/板块结构确认。20 日窗口、目标日涨停事实或启动日对账任一不完整时必须为 `missing_data`，不得写成未触发。
- **生命周期统计**：启动日为本轮连板第一板，基准为启动日前一交易日收盘；区间 OHLC 全部使用 `utils.qfq.apply_qfq(keys=OHLC_PRICE_KEYS)` 前复权，输出最大涨幅、区间涨幅、距峰值、峰值日、最高连板数和当日状态。因子缺失、错位或目标日行情陈旧时单票 fail-closed 为 `partial`，不退回未复权硬算。
- **波段与归档**：波段标签属于 `[判断]`——收盘自运行峰值回撤不少于 10% 后，重新触及前高才确认下一波；仅自低点反弹不少于 10% 时标候选。非人工核心最后涨停超过 20 个交易日且距峰值不高于 -30% 时只从活跃展示归档，不删除事实。

自动化必须用 `--no-push`，不能改成裸命令或仅用 `--json`。

- **状态与输出**：目标日涨跌停事实不完整为 `source_failed`；历史开放日缺口、申万行业失败或单票行情/复权失败为 `partial`；失败/缺失不得写成空池。裸 `daily` 原子落 `data/reports/emotion-leader/YYYY-MM-DD.{md,json}` 并推钉钉，`--no-push` 落报告不推，`--dry-run`/`--json` 不落不推。
- **增量刷新**：默认读取目标日前最近一份同回看口径的有效 JSON，只刷新上期活跃、本期新晋级、当日重新涨停或第 5 步人工确认标的；上期已归档且未重新触发者只复用旧指标并记录 `metric_as_of/cache_note`，不混入当天活跃统计或来源错误。缓存损坏、口径变化或不存在时自动回退全量；`--full-refresh` 可强制全量校准。
- **只读边界**：不写 SQLite、持仓、关注池、TradeDraft 或 TradePlan；数值标 `[事实]`、波段标 `[判断]`，不出价位、不给买卖建议。

- **日间比较**。按原任务核涨跌停、炸板率、首板、二板及以上、最高板、首进二和二进三。核活跃与归档、涨停、跌停、新高、晋级与新增候选。以 T-1 前 12 核心为固定样本，对照两日涨跌幅与标签，区分负反馈修复、继续负反馈、正转负。正常计算为 0 与样本不足分开。
- **断板股弱转强**。只读当日 `raw_data.board_break_feedback`，核样本数、开盘与收盘上涨率及涨幅中位数、再涨停与跌停数、低开收涨和继续走弱代表，提示小样本限制。止跌信号和新周期确认分别给定性判断，阶段标签和交付顺序沿用原任务。

## 断板反包盘中复核

标准入口为 `scripts/project-python scripts/main.py board-break tail|open-review-5m|open-review --input-by USER --no-push [--json]`。北京时间 09:35、09:40 分别用五根、十根闭合分钟，交接按严格上一 SSE 开放日正式尾盘清单及 SHA256 核验。钉钉按阶段归档和去重。09:35 文案先列候选核验结果、正式观察和缺口，逐股简列名次及判断。见 [盘中断板反包](../../../../docs/board-break-intraday.md)。

手工回验不推送。本机 `board-break-intraday` 负责三个时点，旧 Codex 定时任务保持暂停。正式 14:50 尾盘扫描与次日 09:35、09:40 复核沿用各自回执。09:40 对照 09:35，列出全部数值候选。候选待核与核验为零分列。

## 断板反包盘后扫描（board-break）

每交易日 21:20 自动跑（launchd `com.alyx.tradesystem.board-break`，排在 volume-watch 21:00 + sector-correlation 21:15 之后、trend-leader 21:30 之前），也可手动：

```bash
scripts/project-python scripts/main.py board-break daily --date YYYY-MM-DD --input-by USER --dry-run
scripts/project-python scripts/main.py board-break daily --date YYYY-MM-DD --input-by USER --no-push
```

- **筛选分支**：原分支按昨日连续涨停 ≥2 板、今日断板且未跌停、涨幅 ≤6% 核对（仅限非 ST 10cm 主板）；独立「连板 ≥2 → 断板 → 反包首板 → 再断板」分支按严格四个相邻开放日核对，保留昨日 1 板与前段高度，六项同日成功来源回执必备，缺源独立降级、不伪报空榜。
- **全员 PK 与排序口径**：全部候选参加 PK（无加权 Top12 截断），保留 1200 秒超时与无效场熔断；按总胜场、同胜场组完整直接交手胜场排序，仍同则并列；加权分仅作维度解释参考（主线、增持回购、定增、减持、重大公告、业绩、近期涨幅、MACD，单项缺源标注），不参与准入或破平，未完成 PK 不生成排名。板块缺口按同日行业保守范围可证明优势时执行板块优先，一价占比下限居多时参与比较。PK 固定口径（`recognition-neutral-branch-v1`）：近期涨幅按正向辨识度看待，不奖励涨得少、不单因涨得多扣分；反包后再断板为中性形态，结合前段高度判断，辨识度与当日表现冲突须解释独立证据，报告保留版本及最长 120 字理由。模型只接收事实卡，非法 `winner` 类型按无效对局处理。手动重跑不推送。详见 [筛选分支与排名](../../../../docs/board-break-rebreak.md)。

查看[筛选分支与排名](../../../../docs/board-break-rebreak.md)。`--no-llm` 关闭模型比较，不能用加权排序替代 PK。核对 `data/reports/board-break/` 的各来源、分支、有效场次、模型覆盖和报告状态。来源失败时保留缺口，手动补跑不发失败告警。

- 依赖 env 同 volume-watch（`TUSHARE_TOKEN` + 钉钉）；PK 依赖 Antigravity CLI（同 research-digest/cognition-digest 家族，独立 runner），可调 env 见[资讯附录](ingestion-and-feeds.md)：`ANTIGRAVITY_BIN`/`AGY_BIN`、`LLM_MODEL`、`LLM_TIMEOUT_SECONDS`（launchd 下建议 180+，见 `launchd-deploy.md`）；红线过滤复用 `services.recommend.formatter.REDLINE_KEYWORDS`。

## 每日最票候选确认稿（daily-leaders）

工作日 21:00 由 per-task launchd 触发；`propose --push` 必须通过当日数据就绪检查，定时入口带 `--wait-ready --input-by launchd`，未就绪每 5 分钟重试至 23:00，超时不推送。确认稿默认精简：每票保留板块、属性、简短要点、风险与证据缺口，备选仅列名称和板块，完整证据留在同日 JSON（CLI、Markdown 归档与推送一致）。先按市场证据评选，老师观点单独对照；只查候选用 `daily-leaders show`，人工确认与生成分开。详见 [就绪检查](../../../../docs/daily-leaders-readiness.md)、[精简稿规范](../../../../docs/daily-leaders-compact.md) 与 [候选证据](../../../../docs/daily-leaders-evidence.md)。

```bash
scripts/project-python scripts/main.py daily-leaders show --date YYYY-MM-DD
scripts/project-python scripts/main.py daily-leaders propose --date YYYY-MM-DD --input-by USER --no-llm --max-candidates 15
```

- **口径**：汇总当日复盘预填候选、当日行情强度、资金流、老师观点与认知证据；历史最票仅作身份与曾入选对照，不独立产生候选，不继承历史属性或排序加分；“是否曾入选”按股票身份匹配，与当前行业归类解耦，合法代码优先；无代码旧记录仅按历史与当日行情/预填均无冲突的名称回退。资金流旧简称经历史补码后须重新刷新当日行情，按当日名称和申万二级展示。旧票须重新命中当日复盘预填、涨幅强度或资金流领涨，并通过现有成交额门。先过滤成交额低于 20 亿或缺少可验证成交额的个股；个股优先按当前申万二级成分映射归板块（历史回放需注意这是扫描时当前快照），概念/资金流原板块只保留为 `source_sector` 辅助证据，未命中申万二级时统一标为「未分类」，不得把概念伪装成行业。股票身份按合法代码优先、规范名称兜底，重复名称 token 会折叠，代码/名称歧义时 fail-closed 不猜。最票属性固定为「趋势中军 / 连板核心 / 前排活跃 / 弹性前排」，`10cm / 20cm / 30cm` 作为独立板型事实；同一板块同一属性只留综合排序最好的 1 只，同一股票全局只出现一次。
- **收敛与降级**：LLM 仅复核确定性预收敛后的最多 30 只候选；只有完整覆盖全部池内候选、没有池外股票且字段通过严格校验时才算复核成功，部分覆盖、池外 key、非法角色/排名或不安全文本均整体降级。程序最终硬约束不超过 15 只。`--max-candidates` 默认 15，只接受 `1..15` 的更小上限；LLM timeout / 非法输出 / `--no-llm` 时仍按同一板块属性规则确定性兜底，不得退回 30 条原始候选。确定性兜底「趋势中军」仅指同板块候选的成交额容量领先，未验证趋势形态，报告须明确说明；新稿以 `candidate_policy.history_context_only=true` 标记，旧稿不冒充新口径。全部标注事实/判断边界，不出价位、不给买卖建议。
- **备选隔离**：LLM 判为「备选」的条目仅存入 `backup_candidates` 观察区，不授予最票属性、不占可确认名额，也不因名单不足而用容量兜底重新入选；「剔除」不进入确认名单。原有 `leader_role` 和 `attribute_type` 不得撤销明确的备选或剔除标记。显式备选/剔除状态按新口径生效（`candidate_policy.backups_observation_only=true`，分别统计备选与剔除数），不因缺失或失败的 LLM 状态而失效。旧稿展示隔离降级项并提示重新生成，`confirm` 在事务前拒绝含降级状态的主名单及空主名单；观察区不随「全部录入」写入。未带降级状态的正常模型失败/`--no-llm` 兜底口径不变。
- **确认写入护栏**：`confirm` 复用提案层的 Unicode 空白压缩板块键，并在开启事务前重新校验最多 15 只、股票规范身份全局唯一、同板块同属性唯一；旧确认稿若不满足新约束会显式拒绝，不做静默裁剪。展示内股票代码支持有/无空白及 `.SH/.SZ/.BJ` 后缀；六位代码后的非法后缀、展示代码与显式 `stock_code` 冲突均 fail-closed。合法 `stock_code` 以裸 6 位代码写入第 5 步并由 `leader_tracking` 优先作为身份；仅旧 payload 缺失代码时回退展示名称。同股、同规范板块属性的旧名称型 tracking 行仅在全库及同批名称代码映射唯一时于同一事务内迁移或与既有代码行合并，避免历史误归与分叉。
- **确认流**：v1 是钉钉 Markdown 草稿 + Codex/CLI 确认；用户确认后再执行 `confirm` 写入复盘第 5 步并同步 `leader_tracking`。钉钉按钮 callback / 直接写回属于 v2，不要当成已实现能力。
- **调度**：`daily-leaders propose --push` 是 per-task launchd，工作日 21:00，使用届时可用资料生成精简确认稿；不进 `main.py schedule`/APScheduler。

## 趋势主升漏斗扫描（trend-leader）

每交易日 21:30 自动跑（launchd `com.alyx.tradesystem.evening-scans` 的 `trend-leader` 时段，排在 volume-watch 21:00 + sector-correlation 21:15 之后，确保主线池 `daily_volume_concentration` 已落库），也可手动：

- **研究证据卡与涨停回撤证据**：`trend-leader daily` 同批附加股东户数/已披露业绩证据卡（标题显示「股票名称（代码）」，按代码覆盖最多 12 只、回看 800 自然日，仅引用观察日前已公告事实，保留未覆盖与 `partial/source_failed`，见 [证据卡口径](../../../../docs/trend-leader-research-evidence.md)），以及通过主线门的当日涨停股单板回撤/低开/日线一价/MA 穿线事实（含原检测器拒绝入池者，复用已取行情与因子并只读 20 开放日历史涨停归档，随原日报与 `.review.json` 展示，见 [涨停回撤证据](../../../../docs/limit-pullback-evidence.md)）；二者均不改变池准入/退出，不新增调度或推送开关。

```bash
scripts/project-python scripts/main.py trend-leader pool --status active
scripts/project-python scripts/main.py trend-leader daily --date YYYY-MM-DD --dry-run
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
- 依赖 env 同 volume-watch（`TUSHARE_TOKEN` + 钉钉）。口径与回执见[候选与证据](../../../topics/leaders.md)。

## 完成月月线模式观察池（monthly-pattern）

每月 2 日 23:10 由 per-task launchd 模板 `com.alyx.tradesystem.monthly-pattern` 单次触发，避免同一完成月被工作日重复刷新和推送；休眠错过可接受，不做开机补跑。不进 `main.py schedule` / APScheduler。该调度模板只在仓库提供，部署需人工安装。

```bash
scripts/project-python scripts/main.py monthly-pattern daily --input-by USER --dry-run
scripts/project-python scripts/main.py monthly-pattern pool --status active
scripts/project-python scripts/main.py monthly-pattern monitor --date YYYY-MM-DD --json
scripts/project-python scripts/main.py monthly-pattern monitor-daily --dry-run
scripts/project-python scripts/main.py monthly-pattern facts-backfill --date YYYY-MM-DD --months 48 --input-by USER --dry-run
```

按完成月顺序回放使用 `backfill --start-month YYYY-MM --end-month YYYY-MM --input-by USER --dry-run`。另一个命令 `facts-backfill` 只在用户确认预览收据后按下方哈希校验流程执行。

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
- **每日自动层 `monitor-daily`**：复用上述只读计算，但禁止 `max_seeds` 截断；独立 launchd `com.alyx.tradesystem.monthly-pattern-monitor` 工作日 19:10 定点唤醒，按上海时间只在 19:10 至 19:25 前放行一次。本机时区需与上海一致，切换时区可能漏跑，过窗不补发；不进 `main.py schedule` / APScheduler。默认运行必须满足“未显式传 `--date` 且最近已收盘开放日=上海自然日今天”，周末、节假日和盘中安全跳过；初始化、交易日历或只读库故障仍落 `blocked` 健康收据，其中日历未确认时只写本地并保留 pending，绝不越过交易日推送闸门。显式历史 `--date` 默认只预览、不落文件且永不推送；只有同时带 `--no-push` 才保存并推进基线。完整 JSON latest 快照落 `data/runs/monthly-pattern-monitor/snapshots/YYYY-MM-DD.json`，Markdown latest 报告落 `data/reports/monthly-pattern-monitor/YYYY-MM-DD.md`，每次实际写入另在 `data/runs/monthly-pattern-monitor/attempts/YYYY-MM-DD/` 原子追加不可覆盖的 `planned` / `delivery` / `final` JSON，保留完整事件与发送结果；`state.json` 只作完整基线、pending outbox 和 sent/suppressed 去重水位，不是业务池。只有同一 `seed_month_end` 的 `complete -> complete` 才比较股票状态；`partial/blocked` 只报运行健康且不推进股票基线，健康指纹包含所有导致 partial 的缺口股票身份与原因（含 `insufficient_history`）；首个完整快照只初始化基线，完成月翻页只报 rollover 并重建基线，禁止批量伪造进出事件；同日状态哈希重跑幂等，名称/行业/主线标签及数值证据变化不触发状态事件。动态 MA5 收复/失守、日/周 MACD 双线零上与零上运行、日线重回和日周共振等变化才进入通知候选；通知发送前先原子落 pending，钉钉成功后才记 sent，失败下次按事件流 at-least-once 重试（即使随后状态反转，未送达的历史变化仍保留）。`--no-push` 会保存快照并明确抑制本轮新通知，`--dry-run` 不写文件、不推送。全程 SQLite `mode=ro`，不写原始五表、派生两表、`monthly_pattern_pool`、关注池、TradeDraft 或 TradePlan。
- **完成月种子三态短路**：最近 20 个完成月的连续性与合法 close 仍优先 fail-closed；最近 6 个月形态窗中，声明为有效的 OHLC 结构同样优先 fail-closed。因月内复权无法认证而出现的 `price_shape_valid=False` 只把对应形态硬门记为未知，但其 open/high/low 仍须存在、有限且为正；若均线排列、`close>=MA5`、已知阴月或已知 `low` 等任一可信硬门已明确失败，整票直接归 `not_matched`，并计 `shape_short_circuited_not_matched`；只有没有已知失败且最终结论确实依赖未知形态时，才计 `blocked_price_shape`。三态短路不得把原 blocked 股票直接变成 matched。
- **动态硬门三态 fail-closed**：`support_held=True` 才进入 `candidates`；`False` 进入 `waiting_monthly_reclaim`；月份不足、证据缺失或旧结构无法得出布尔结论时进入 `indeterminate_current_month_ma5`，运行至少为 `partial`，不得把未知项展示在动态 MA5 门内。
- **跨月边界**：`waiting_monthly_reclaim` 是无状态、同一目标月内的日频计算结果；自动层只把完整快照保存为通知基线，月度翻页即整体替换基线，绝不把旧等待项持久化成跨月业务 episode。课程提到“下个月跌破后再等收回”，但没有给等待 episode 的保留/失效期限，不得擅自扩成永久池。
- **守红线**：只维护派生观察池，不写 `TradeDraft` / `TradePlan` / 关注池，不出目标价，不给具体买卖建议。技术事实、财务事实与主线 `[判断]` 在报告中分层展示。
- 依赖 env：`scripts/.env` 中 `TUSHARE_TOKEN`；默认推送另需 `~/.config/tradeSystem.env` 中 `DINGTALK_WEBHOOK_TOKEN` / `DINGTALK_WEBHOOK_SECRET`。

## 串阳首阴股票池（string-yang）

每交易日 21:50 自动跑（launchd `com.alyx.tradesystem.evening-scans` 的 `string-yang` 时段，排在 volume-watch 21:00、sector-correlation 21:15、trend-leader 21:30、market-timing 21:40 之后），也可手动：

```bash
scripts/project-python scripts/main.py string-yang daily --date YYYY-MM-DD --dry-run
```

- **只推确认票**：只输出“今日已经出现第一根阴线”的票；连续五阳但尚未出阴线的预备池不输出。
- **主线口径**：默认把 `daily_volume_concentration` 当日 Top-K 申万二级（默认 5）、同花顺概念资金分支 Top-N（默认 8，`get_concept_moneyflow_ths` + `get_ths_member`，成员数≤300 剔容器概念）、近 N 日老师观点（默认 7 天，`teacher_notes`）交给 LLM；LLM 只裁决主线申万二级/概念分支，不选股、不生成买卖建议；失败或无有效裁决降级成交额 Top-K。`--no-llm` 强制只用成交额 Top-K。
- **筛选口径**：个股所属申万二级 ∈ 主线 或 个股同花顺概念 ∩ 主线概念 → 拉区间 OHLCV（`get_stock_daily_range`）→ 排除 ST/退市风险 → 昨日以前连续 ≥5 根阳线 → 串阳段无涨停且最大单日涨幅 ≤7% → 最近 20 个交易日无涨停 → 首阴收盘价 / MA60 ≤ 1.08 → 今日 `close < open` 第一根阴线且今日成交额 > 前5个交易日最大成交额。概念分支票在报告标「申万二级·分支:概念名」。
- **排序口径**：按今日成交额 / 前5日最大成交额优先，其次今日成交额；报告同时展示今日额 / 昨日成交额。
- **三档运行**：裸 `daily`（写 `data/reports/string-yang/YYYY-MM-DD.md` + 推钉钉）/ `--no-push`（落报告不推送）/ `--dry-run`（仅打印，不落报告不推送）。非交易日守卫仅在非 dry-run 时生效。
- **守红线**：全标 `[判断]`，不出价位、不给买卖建议、不写交易计划层、不自动入关注池。
- 依赖 env 同 volume-watch（`TUSHARE_TOKEN` + 钉钉），LLM 额外依赖 `ANTIGRAVITY_BIN`/`AGY_BIN`、可选 `LLM_MODEL`、`LLM_TIMEOUT_SECONDS`（默认 180）。

## 低位分型 K 线（julei_fractal）

按[低位分型](../../../../docs/julei-fractal.md)先查两组日档和送达回执。只读预览用 `scripts/project-python -B scripts/tools/julei_fractal.py --date YYYY-MM-DD --input-by USER --no-push`。工作日 22:45 复用形态入口。按突破日核对板块，首阴与二阴分别统计和推送，二阴逐日跟踪至 T+10。有效空组无反馈时静默，不能把缺口当作零命中。不得手动替代定时发送。

## 形态篇选股形态观察清单（pattern-scan）

出处：`teacher_notes#444` 鞠磊《形态篇（第一节技术课程）· 牛市板块内选股形态标准》，认知 `cog_3b32e660`。

每交易日 22:45 自动跑（launchd `com.alyx.tradesystem.pattern-scan`，排在 daily-leaders 21:00 之后；本任务以两个 worker 有界并发处理股票，单票仍保持“行情成功后才取复权因子”的原调用语义，并按输入顺序消费结果，避免全市场突发并发；单独占窗口避开 string-yang 21:50 / earnings-digest 22:00），也可手动：

```bash
scripts/project-python scripts/main.py pattern-scan daily --date YYYY-MM-DD --input-by USER --dry-run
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

## 盘中尾盘强势股扫描（tail-scan）

工作日 14:40 per-task launchd（`com.alyx.tradesystem.tail-scan`），不进 `schedule`/APScheduler；休眠期间不触发（需盘中 mac 唤醒）。也可手动执行：

```bash
scripts/project-python scripts/main.py tail-scan daily --date YYYY-MM-DD --dry-run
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
scripts/project-python scripts/main.py ma-breakout daily --dry-run
```

- **口径**：用于二波，不找当前才冒出来的强票，也不找太久远的老龙头。先从 `leader_tracking`（复盘第 5 步人工确认最票/龙头）取目标日前近端历史龙头宇宙，默认近 60 自然日（可用 `--leader-lookback-days` 调整；若首次出现较早但最近仍被跟踪，也保留）。`trend_leader_pool` 自动趋势主升观察池只说明曾经强势，不作为默认历史龙头来源。历史 9 个完成交易日用 `get_market_daily_quotes`，目标日只对历史龙头批量取 `get_realtime_quotes`：实时价临时代替今日收盘价，累计成交额从新浪“元”换算为 Tushare 日线“千元”后合成今日临时 bar，保持原 MA4 与成交额 MA5/MA10 检测器量纲。MA4 重新拐头向上 = 今日 MA4 > 昨日 MA4，且昨日 MA4 < 前日 MA4 < 前两日 MA4；截至快照累计成交额同时突破两条均额线；快照时涨停的股票剔除。
- **时效与失败语义**：实时行情日期必须等于上海当日，最多陈旧 10 分钟、最多超前 2 分钟；全批失败重试 1 次，缺票再按缺失代码补取 1 次。全部不可判为 `source_failed`；部分股票缺失/陈旧为 `partial` 并保留 `source_errors`，不得写成完整空池。尾盘结果是 `[判断·实时快照]`，尚未收盘确认。
- **输出**：按快照累计成交额降序渲染尾盘只读观察清单，表格展示历史龙头依据与首次出现日期；Markdown/JSON 报告落 `data/reports/ma-breakout/YYYY-MM-DD.{md,json}`；不出价位、不做买卖建议、不写交易计划层/关注池。
- **运行语义**：无状态、不落库；裸 `daily` 落盘、打印并推钉钉；`--no-push` 落盘并打印但不推送；`--dry-run` 仅打印、不落盘不推送；`--json` 输出结构化结果且不落盘不推送。目标日期不是上海当日、当前不在 14:45～15:00、或当日不是交易日时，均跳过且不落盘不推送；不再回退到上一完成交易日，也不再运行晚间确认版。
- **依赖 env**：`TUSHARE_TOKEN` + 钉钉 `DINGTALK_WEBHOOK_TOKEN/SECRET`。

## 七天横盘不创新低（no-new-low）

来源为 `teacher_notes#548` 的“七天不创新低”底部反击观察。这里把“横住”固定为可审计硬门：每只股票取截至目标日最近 8 根有效 K 线，首根作基准，后续连续 7 根 K 线的前复权最低价均不得低于基准最低价；并且 8 根 K 线总振幅 `<=12%`、所有收盘相对锚点收盘的最大偏离 `<=8%`、期末净漂移 `<=±5%`。停牌日不占 K 线根数，相等不算创新低。仅满足低点不破、但已经台阶式上涨或大幅冲高回落的股票必须剔除。

- **名单展示**　Markdown 和可搜索 HTML 按板块列出全部合格股票，板块内按代码排列。支持按名称、代码、板块查找。单列极窄横盘前 12 只，钉钉摘要仅摘录前三只。名次仅反映横盘收敛程度。
- **客户端与错误隔离**：Tushare 镜像客户端固定向根地址按请求体接口名路由，兼容 SDK 1.4.25 追加接口路径的变化。初始化须返回有效目标日历，HTTP/协议错误不得降成空表。证券宇宙、日线和复权接口失败保留来源错误（隐藏上游账户链接），不被 `rows:0` 覆盖。日历窗口逐自然日核验完整性，行情与复权代码在数值过滤前独立查重。定时入口默认 `--input-by launchd`，报告记录 `input_by`。

```bash
scripts/project-python scripts/main.py no-new-low daily --date YYYY-MM-DD --input-by USER --no-push
```

- **事实源与硬门**：一次批量读取最近 20 个完成交易日的全市场日线与复权因子，逐日检查唯一代码、有效行数、行情/因子联结率和目标日宇宙覆盖；瞬时失败最多尝试 2 次。硬源失败落 `source_failed` 报告并推告警，非零退出，绝不把未完成采集写成候选 0。
- **候选边界**：证券身份按目标日 as-of 宇宙校验，剔除 ST、退市和沪深 B 股；JSON 的 `scan.candidates` 保存全量名单和 `horizontal_rank`，`scan.top_candidates` 取前 12 只。筛选与数值均为前复权 `[事实]`，不写数据库、持仓、关注池、认知或计划层。
- **板块展示**：每只候选列出申万二级行业，口径为扫描时的当前成分快照（并非目标日历史 as-of），仅用于报告展示，不参与机械筛选和排序。映射缺失标“未分类”；来源可用但候选覆盖不全标 `partial`，来源失败标 `source_failed` 并显示错误，但不推翻已通过行情硬门的核心扫描结果。
- **机械排序**　依次按总振幅、最大收盘偏离、期末净漂移绝对值、量比与 1 的距离从小到大排列。最后按 T 日成交额从大到小破平，完全相同则共享名次。代码仅用于稳定展示顺序。不调用模型，旧参数 `--no-llm` 仅为兼容保留。
- **输出与调度**：正常运行先原子落 `data/reports/no-new-low/YYYY-MM-DD.md/.json/.html`，再推送钉钉；推送失败非零退出但保留本地报告。`--no-push` 只落盘，`--dry-run` 只打印。工作日 23:20 独立 launchd 调度，任务内交易日守卫 fail-closed，不进 `schedule`/APScheduler。
- **红线**：报告是盘后形态观察与相对事实比较，不给具体买卖建议、价格目标或胜率判断。

## 低位换手再突破观察（bottom-rebreak）

形态来源是用户提供的义翘神州课程片段，不属于 `teacher_notes#444` 的四条件 `pattern-scan`。原文强调严格时序：低位放量换手并脱离低点 → 缩量挖坑 → 原先空头发散的均线收敛 → 一阳穿多线 → 1～3 个交易日内收盘再次突破，MACD 同时在零轴上转强。

```bash
scripts/project-python scripts/main.py bottom-rebreak daily --date YYYY-MM-DD --dry-run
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

回答「最近触发严重异常波动的票，后来走成什么样」。事件源是交易所严重异常波动公告，由 `cmd_post` 的 `post_extended` 每日落进 `raw_interface_payloads.stk_high_shock`——**本命令只读本地事实，不触发采集**。

```bash
scripts/project-python scripts/main.py shock-feedback daily --date YYYY-MM-DD --dry-run
# 人工补跑示例。此命令仍会持久化且不支持 --input-by，Agent 不执行。原调度不变。
scripts/project-python scripts/main.py shock-feedback daily --date YYYY-MM-DD --no-push
```

- **事件口径**：去重键是 `(code, 触发日)` 而非 `code`——同股在窗口内二次触发是两个独立事件（如万邦医药 2026-07-13 与 2026-08-13），按 code 折叠会丢掉后一次反馈。默认 `--reason` 只取「连续10个交易日内收盘价格涨幅偏离值累计达100%」；同一接口下还有跌幅类（-50% / -70%）与「N 次同向异动」类，语义完全不同，混在一张表里会把涨出来的和跌出来的样本平均掉，需要时显式切换。
- **窗口**：按**触发日**回看 60 自然日（`--lookback-days`），≈40 个交易日，既覆盖「刚触发还没走完」的增量，也让最早那批走满 T+10 后仍在统计里。payload 的 `biz_date` 不作窗口过滤——同一事件会被后续多天回溯采集重复带回，按采集日裁窗口会漏事件。
- **反馈计算**：以触发日收盘为基准（**前复权**，`utils.qfq.apply_qfq`；因子对不齐标 `qfq_failed` 不可判，绝不退回未复权硬算）算 T+1/T+3/T+5/T+10 收盘收益。**T+N 按实际 bar 序列推进，停牌日不占位**：停牌 3 天后复牌那根是 T+1 而非 T+4（严重异动常伴随核查停牌，蓝盾光电 2026-07-24～08-07 停牌即此形态）。样本不足标 `—`，不用最后一根冒充。
- **两套极值口径不可混用**：逐票表的「至今最高 / 至今最低收盘」是触发日到最新交易日的**全区间**极值，观察窗越长越极端，**逐票之间不可横向比较**；跨样本统计一律用截断到 `T+1~T+10` 的 `window_*` 值，且只计入走满 T+10 的样本。2026-08-14 真跑实测：混用会把回撤中位从 -12% 拉到 -48%。
- **状态四态**：`ok` / `partial`（部分票不可判，**或**目标日事件源有缺口，缺口逐条列出且不计入统计）/ `empty`（窗口内确实无个股触发，采集健康，**不是失败**）/ `source_failed`（窗口内无任何采集记录，或有事件但全票取数失败 → 落失败报告 + 推告警 + 非零退出，报告显式声明「不代表窗口内无个股触发」且事件数渲染成「未知」而非 0）。
- **两道源门缺一不可**：`has_source` 判「窗口内采集跑过没有」，其 `status` **必须含 `'empty'`**——`ingest_service._store_payload` 写的是 `"success" if rows else "empty"`，「采集成功但当天无个股触发」落的正是 `empty`（真实库 125 行，而 `'partial'` 从未被写入），只认 `success` 会把一整段安静窗口误判成采集中断、每晚推假告警。`has_fresh_source` 判「目标日当天采集跑过没有」——窗口内留着前几天的 payload 时，即使目标日 `post` 整个失败，事件集仍能从历史 payload 拼出，报告会以 `ok` 呈现而当日新触发的票静默缺席，故目标日无采集证据一律降级 `partial` 并显式列缺口。
- **瞬时失败与「零行」分开**：行情与复权因子各重试 1 次，但**只重试调用失败，不重试「成功但零行」**——退市/长期停牌的票区间内本就没有 bar（标 `no_bars`），那是数据本身没有，不是数据源坏了；混为一谈会在窗口内恰好全是这类票时得出假的 `source_failed`。
- **仅获授权发送时的预算**：钉钉正文按 `PUSH_BODY_MAX_BYTES = 18_000` 截断（与 `macro-flash` / `tail-scan` / `monthly-pattern` 同预算），本地报告始终全量。`--lookback-days 180` 或换成样本更多的 reason 时逐票表会撑破钉钉 20000 字节上限导致整条拒收。
- **红线**：逐票数值标 `[事实]`（前复权算术），汇总规律标 `[判断]`；不出价位、不给买卖建议、不预测方向、不写计划层、不入关注池。无池无状态，**不写业务表**（池/计划层/持仓/关注池）——非 dry-run 路径复用共享非交易日守卫，该守卫在本年日历未覆盖时会补写 `trade_calendar` 缓存（幂等，覆盖已齐即 no-op），与 `pattern-scan` / `bottom-rebreak` / `string-yang` / `trend-leader` 同一约定。

随 20:00 `post` 在 `post_extended` 落好 `stk_high_shock` 之后运行，保留独立非交易日守卫，复用 registry。成功和失败均不推送。正式报告在 `data/reports/shock-feedback/YYYY-MM-DD.md`，历史只读已存事件。
