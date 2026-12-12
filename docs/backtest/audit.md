# 回测数据与策略审计

## 先看能检验的范围

[事实] 行情和回测截止 2026-12-11 收盘，资产清单于 2026-12-12 22:24 上海时间复查。非交易日事件保留原始日期。详见[逐表可复算清单](coverage.md)，按观察区间首尾日之间的 SSE 开放日计算。清单的“有数据日”不等于样本齐备，尤其单个静态截面无法证明历史覆盖。核对工作区的 `scripts/db/schema.py`、实际 SQLite 表、`ingest/registry.py`、`ingest_service.py`、`tushare_provider.py`、双写信封及落盘原始回执。复查命令在研究工作树执行，源目录指定持有历史的原工作区。

```sh
scripts/project-python -B scripts/tools/backtest_audit.py --source-root /Users/alyx/tradeSystem
```

- [事实] 当前机器 Python 3.12.10，arm64。库中有历史分支留下的两张 `weekly_dip_*` 表，不能假定其他安装一定有。2021–2023 没有连续本地 SSE 年历。月线能覆盖相应月份不等于日历可用。
- [事实] 2026-11-16 至 12-11 共 20 个开放日有断板盘中记录。另有 11-15 休市记录。46 份 live 中完整 16，部分 15，源失败 11，跳过 4。候选行 293、排除 125、待核 16，均为批次人次。通过生产证据构建和原判重算的 19 榜有 131 行、480 场。21 个模型响应通过输入、内容和结构校验，正式观察仅 1 人次。部分榜能核对数值 PK 也不升格为正式观察。
- [判断] 近期 36 个连续开放日的日线足以验证短窗工程实现。09:35 只有 5 个有榜日。3 个时点与多个持有窗共用股票和行情，长期效果、模型增益和最佳参数均无法确立。不得用全部归档天数充当有效交易天数。

## 资产证据和使用边界

表内相对目录以 `data/reports` 为根，表名指 `data/trade.db`。每类资产的日期、非空开放日、日覆盖率与按对象计数见[实测表](coverage.md)。未证明取得时间的数据只能用于研究结果量度。切勿把事后取得的市场结果倒灌为开盘特征。

| 数据与来源 | 位置和关键结构 | 可用时点、缺口、污染风险与可支持方向 |
| --- | --- | --- |
| Tushare 全市场日线 | `weekly_dip_daily_bars` 的代码、日期、原始 OHLC、手、千元、因子和 `updated_at`，对应认证表。另见 `volume-buildup/runs/D/cache/market.pkl` 和 `report.json` | 早期 260 日多为补录。近 36 日以 SHA、交易日和取得时间验证。旧专项 `intraday-pattern-strict-core/*/market/*_daily.csv` 仅作对照。中间有空档。大块 `daily.pkl` 为滚动衍生对象，不加载任意 pickle。用于形态与收益、按历史原价模拟 |
| 个股分钟 | `course-core-minutes`、`theme-intraday-breadth/minutes` 的逐股 rows/来源/量额/取得时间，新浪、通达信等。盘中 live 按代码和时槽留 5、10、230 根，含排除记录。旧 `intraday-pattern-*/**/*_minute.csv` 为独立研究 | 旧研究 31 日非连续样本，晚采不能变成早盘输入。新全天两组分别 92/92 与 311/314 股日通过单源 240 根校验，组间重叠，未形成全市场库。支持匹配后的分钟反馈，缺成交或缺窗不插值 |
| 指数分钟和盘中快照 | 东方财富四指数 `index-volume-monitor/ohlcv-5m`，通达信 `tdx-index-5m`，按时刻、采样时点和计数留档。新浪 `intraday-events/D/批次/report.json` 及 `receipt.json` | 四指数 1449/2112，后者两指数 1002/1056。11-20 至 12-11 全部 16 日 382 份非空报告与摘要匹配，2056960/2057430 个快照报价，286 份有行业映射。十分钟采样不能当一分钟 K 线。可检验广度、分时行业取向 |
| 复权及权益 | 日线因子、`raw_interface_payloads.adj_factor`、同日 `cache/factors.pkl`，键为代码、交易日 | 复用 `utils.qfq.apply_qfq`，截至当日末根。当前最新归一基准不能用于过去。因子跳变不提供登记、派息、到账、送转拆分和税务明细。缺权益事件必须阻断受影响的持仓估值 |
| 基础资料、ST、限价和停复牌 | `universe.pkl` 的 L+D+P、上市和退市日，`limits-D.pkl` 实际上下限，`suspensions-D.pkl` 类型和时段。另有 `stock_st`、`regulatory_suspend`、`stock_basic` 和 `stk_limit` 原回包 | 同日归档 47/50 天，单一 stock_basic/stk_limit 截面不能外推。使用当日状态，不能用当前代码表做幸存者筛选。缺制度或临停事实时不保证成交 |
| 涨跌停和连板 | `daily_market.raw_data.raw_data` 下 `limit_up/down.stocks`、`consecutive_pool.rows`、`board_break_feedback.details`，`limit_step` | 当日收盘后才确定，非 ST、连板确认和停牌需分别核对。次日反馈只作标签。盘后双分支与盘中基线独立 |
| 申万一二级 | `intraday-pattern-strict-core/2026-09-13/members.csv` 的 L1/L2 和 in/out，1430 行，708 股、5 个一级、6 个二级。盘后 `market_strength.rows`、`sector_increment.components` 及盘中冻结映射 | 9 月专项仅一个事后研究横截面，区间重叠须去歧义，无全市场一级变更史。盘中原始映射同时含 sw_l1、sw_l2，仅限当时已冻结且逐项核验的成员。不能沿用当期增量报告给上一日作历史归属。可做行业 PK、同业比较 |
| 同花顺概念、资金、重点题材 | `ths_member`、`moneyflow_cnt_ths` 与 `limit_cpt_list`，信封 `theme_launch.evidence.membership` 和 `tracked_theme_members.snapshots` 含主题代码、逐成员、取得时间 | 4 月单一全表不能回填。后两项仅覆盖入榜及前夜指定题材。看资金强弱、已冻结题材扩散，非完整概念史。人工 `main_themes` 空表不能解释为市场无主线 |
| 龙虎榜 | `raw_interface_payloads.top_inst` 实际 `tushare:top_list`，金额、股票、原因 | 151 日是上榜股票汇总，不含机构席位身份，缺少同票多原因消重和真实机构明细。只能做上榜事件 |
| 业绩与公告 | `disclosure_date` 中预计/实际日期，`earnings_forecast/express` 的 ann_date，`monthly_pattern_financial_snapshots` 的公告日、版本可见日、首次观察、哈希及财务 JSON | 披露日非分钟时间，周末公告须考虑自然日。财务版本需同时过公告、可见和观察门槛。全市场公告停采，持仓与关注股是选择性样本，不读取私人内容。可做公告后反应，不可利用同日未知结果 |
| 市场环境 | `daily_market` 的金额、上涨与下跌数、指数，`market_timing_signal` 的指数、周期及均线事件，`emotion-leader/D.json` 的核心/晋级/归档 | 当日收盘状态用于后续交易日。旧档可能补写次日反馈，只选白名单字段，不使用最新池替代历史 |
| 老师意见和最票 | `teacher_notes` 的观点日、发布/抓取/录入时间，`daily-leaders` 候选、`daily_reviews.step5_leaders`、`leader_tracking` | 清单复查时 1,497 条仅 25 条有发布时间。原始日期为 2023-04-08 至 2026-12-12，154 个已知开放日、62 个休市日和 2 个未知日历日期。1 条观点日期晚于 12 月 11 日。录入不证明当时已知，候选稿不等于人工确认。池为可变状态，缺逐版确认时间时只能做描述，禁止回填身份 |
| 竞价、封开板、盘口、分笔 | `course-opening-auction` 的四次虚拟及最终撮合，`course-board-events` 的核验路径，`broken_board_pool`、`limit-up/down-orderbook` 的采样量价，腾讯 `stock-ticks/2026-12-11` 13 份股票文件 | 竞价有五份源失败。封开板路径已验证 419/542。买一卖一是离散时点，不提供队列顺序、逐单成交或排队成功率。分笔仅单日抽样 |
| 月线 | `monthly_pattern_bars`、认证表和财务快照 | 58 个完成月 306374 行，2022-02 至 2026-11。需验证当月认证、取得时点和当期上市宇宙。只能从满足条件后检验，不得取未完成月 |

## 断板全档和生产一致性

1. `board-break-intraday/live` 的每个 manifest 校验两份正文 SHA 和阶段。保留盘中原始名单、排除与待核、实际截止、模型时点、数据缺口、逐场结果和行业时间。回放不调用 `service.run`、`evaluate` 或 `deliver`。原始截止价只用于信号量度，排序须在整批完成后使用。
2. `rehearsal` 26 份和 `diagnostic` 21 份均独立。另有 `feedback-recovery` 恢复材料、`delivery-previews` 历史文案及 25 对尝试/结果回执。送达尝试时间与模型、扫描完成、用户收到消息的时间不同。
3. `board-break` 日报 109 份，`published` 有 5 份首发文本。复用 `rank_feedback._original` 对照本机历史日志，含首发档在内 22 日能核原文和事前时间，仍须逐场验排名。`reruns` 的 11 月 13 日重排、`board-break-readiness/2026-11-15` 休市演练、`board-break-tail/2026-11-12` 补充、`board-break-feedback` 7 份和 `board-break-rank-feedback` 的 12 月 4 日页面均不混入盘中 live。

## 已有策略可回测性

[判断] “已实现”指生产选股或事实检测。所有行都缺少用户确认的完整组合出入规则，以下实验不对生产行为赋义。

| 方向 | 现有证据与入口 | 复用和可检验程度 |
| --- | --- | --- |
| 断板反包 | 已实现，`board_break_intraday/{service,pk,pk_evidence,pk_sector,llm,store}`，盘后 `board_break/{scanner,rebreak,rank_feedback}` | 复用纯构证、验签、逐场重排与已存 AI，组合用独立实验。盘后四日双分支不能混进尾盘 |
| 过大阴 | 开盘变体已实现，`tools/opening_large_bearish.find_anchors`，另有课程阴线模式 | 60 日放量阴线与十分钟首次突破需独立确认，隔离 `screen` 外部行情和发送。仅三天归档，不合并不同战法 |
| 串阳首阴 | 已实现，`string_yang.scanner.detect_setup` | 纯函数复用，主线裁决、当时概念及完整长窗需另验。缺旧主线时只能做个股形态研究 |
| 趋势主升 | 已实现，`trend_leader.detectors`、`review_evidence` | 可按带时间的回踩证据研究，首次加速/缓涨可纯算。不可读当前 active 池反推旧日候选 |
| 尾盘强势 | 已实现，`tail_scan.scanner.filter_quotes` | 有 14:40 量价筛选，非 14:50。需完整原时点报价、上市阶段和原裁决。不能用最近十分钟样本冒充 |
| 月线 | 已实现，`monthly_pattern.detectors` 及财务版本 | 完成月形态函数可用。独立重建池状态，行业缺口暂停题材型 |
| 择时 | 已实现，`market_timing.detectors` | 分型、周期事件可复用。仓位映射未定义，先作为环境标签 |
| 财报净利润跳空 | 部分，`earnings_digest.gap_check.check_gaps` | 是预告方向、开盘阈值和收盘投票，未覆盖完整财报净利规则。需分离盘前事件和收盘反馈 |
| 机构净买 | 尚无可核验的机构策略数据 | `get_dragon_tiger` 一类汇总与席位不同。不可用名称代替核查 |
| 60 分钟背离 | 部分，`sector_adjustment_risk.detectors.divergence`、`monthly_pattern.indicator_watch` | 板块顶背离与个股底背离需分开。固定窗口与峰值确认后生效，个股分钟长度有限 |
| 情绪核心与首次分歧 | 部分，`emotion_leader`、`analyzers.sector_rhythm._classify_phase` | 生命周期与板块分歧各有规则，不能等同人工核心首次分歧。前一日固定对象可量度 |
| 老师观点与每日最票 | 候选与确认流程已实现，交易规则未定义 | `daily_leaders.candidates.build_candidates` 和 `teacher_alignment` 可重用。时间未知与人工身份未确认保持缺失，禁止调用当前模型补判 |
