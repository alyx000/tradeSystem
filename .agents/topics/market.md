# 市场指标与容量趋势

按[协作入口](../../AGENTS.md)的现行运行、写入与推送约束执行。下文路径以仓库根目录为基准。

## 成交榜与成交额集中度

- **审计与输入要求**：`volume-watch daily` 必须显式提供非空 `--input-by`；Make 入口默认 USER，既有 21:00 runner 固定 `launchd`。请求者及开始/采集完成时间写入 `source_json.audit` 与 `capacity_trend.audit`；刷新回退保留旧证据审计，本次尝试审计在 `latest_attempt.audit`。手动补采使用 `--no-push`。

- **运维与并发边界**：`volume-watch` 将题材健康状态持久化为 `complete/healthy_sparse/source_failed/fallback_preserved`，成功但 4/50 等小交集不得报来源缺口；`trend-leader daily` 先原子落 `data/reports/trend-leader/YYYY-MM-DD.md` 再推送，`--no-push` 仍落报告、`--dry-run` 不落；`pattern-scan` 用两个 worker 有界并发处理股票，每票仍保持行情成功后才取复权因子的调用顺序与次数，并按输入顺序消费结果。

- `scripts/project-python scripts/main.py volume-watch ...`（成交额 Top20 板块集中度：`daily` 采集+落库+渲染+钉钉推送[三档=裸/`--no-push` 落库不推(历史回补)/`--dry-run` 不落库仅打印] / `trend` 只读趋势；申万二级口径联动 `get_sector_rankings`，落 `daily_volume_concentration`；`daily` 报告额外含**成交额前50 区间涨幅排名**[独立取前50→`get_stock_daily_range` 算 5/10/20 日涨幅→**申万二级板块榜** + **同花顺概念题材榜**(多标签，复用 `get_ths_member` 反查 + 容器≤300 过滤，concepts 落 `gain_universe_json`)，组按组内涨幅最大个股降序/平手比次大，三档独立榜，全 [事实] 守红线]，经只读 API `/api/market/sector-gain-ranking/{date}`(`rankings`+`concept_rankings`) 在八步复盘「2.板块」双维度展示）

- 成交榜容量趋势（出处 `teacher_notes#1089`）：随既有 `volume-watch daily` 对当日Top20逐票计算前复权MA20位置/方向及近5根有效K线涨跌（5根为工程窗口，不等于连续市场交易日），落既有 `source_json.capacity_trend`；同日同观察对象刷新失败可保留完整旧块并显式记录 `fallback_preserved/latest_attempt`。旧快照未计算、缺源不补零；正式复盘②板块区只读同日快照，不自动认定中军身份、不参与选股或计划。详见 `docs/capacity-trend.md`。

- **容量板块与历史**：日报/正式复盘只读派生近 10 个开放日的板块汇总、动态样本比例及同股同分类变化；`trend` 沿用 `--days`（容量上限 60）。完整 SSE 日历锁窗，旧快照未计算/缺日/失败/回退显式展示并阻断跨日比较；换榜和改类单列，比例只代表 Top20 可计算样本。两市成交额及来源另列，不新增采集/落库/调度。详见 `docs/capacity-trend.md`。

## 历史天量与历史新高

- 历史天量：`scripts/project-python scripts/main.py volume-record daily --date YYYY-MM-DD --input-by USER [--metric both|volume|amount] [--no-push] [--dry-run] [--json]`，默认成交量/成交额分别核验上市以来严格新高，随20:00盘后既有调度归档并推钉钉；简洁名单、倍数与双创结果，一句缺口提示，详细诊断留本地。`volume-record push --date YYYY-MM-DD --input-by USER`只补发归档、相同内容去重。完整契约见`.agents/skills/market-tasks/SKILL.md`历史天量章节；只写`data/reports/volume-record/`报告/基线/回执，不写业务库或池计划。

- R31 前复权历史新高只作市场观察，保留风险过滤及[旧版选股的历史研究](../../docs/backtest/signals.md#回测怎样取数)。历史天量独立选股不变。
- `scripts/project-python scripts/main.py new-high daily|trend|backfill ...`（前复权历史新高统计：全市场当日日线 + `adj_factor` 计算 `high*adj_factor`，维护 `stock_adjusted_high_watermark` 历史水位，按申万二级聚合落 `daily_new_high_stats`；`daily` 默认落库+本地 MD/JSON 报告、不推送，`--push` 才推钉钉；`--dry-run` 不落库不落报告；`trend` 只读最近 N 日；`backfill` 默认近 5 年按日期正序建立水位和历史统计，报告每行业默认 Top10，完整明细保留 SQLite/JSON；生产入口随 `main.py post` / `cmd_post` 工作日 20:00 执行，复用 `today-post` 单一调度，不挂独立 launchd、不进 APScheduler；仅写两张业务表及仓库根 `data/reports/new-high/` 的目标日文件，不自动推钉钉；仅在 schema 完整、stats/watermark 尾日基线相等且尾日至目标日的自然日日历完整时，按 `trade_calendar` 开放日升序补缺；申万行业源必须成功且非空，行情/复权代码不得重复、有效 join 必须 100%、有效行情数≥4000、行情唯一代码/复权宇宙覆盖≥95%、行情代码/申万二级覆盖≥99%、相邻 canonical 市场数比率须在 98%～102%，否则失败且不推进水位；canonical 日只追加不原地覆盖，单日两表同事务，`BEGIN IMMEDIATE` 后二次查重并复核 stats/watermark 尾日 CAS，尾日变化动态重规划；成功前缀保留、失败日停止且下次续跑；报告先序列化并经同目录临时文件原子替换，`already_complete` 保留有效报告、自动修复缺失或损坏文件；失败隔离不影响 `cmd_post` 主流程及 margin；手工 `daily` 复用连续补缺协调器，`backfill` 强制刷新范围内年度交易日历、已有 canonical 日期只跳过，并拒绝任何跳过尾日后开放日的范围，任意历史更正必须从可信 checkpoint 重建后缀，禁止用未来水位原地重算；全 [事实] 守红线，不写计划层、不入池）

## 择时与创业板指权重

- `scripts/project-python scripts/main.py market-timing daily|signals ...`（大盘择时观察：6 指数[上证/深成/创业板/科创50/通达信微盘股880823（独立代码880823.TDX）/平均股价(通达信880003 经 pytdx 日线)] 斐波那契时间周期变盘点[双向 swing 拐点起算，命中 5/8/13/21/34/55，多指数同日共振增强] + 底分型生命周期[三K结构 none/forming/confirmed(放量中阳突破前高)/invalid，无状态从 bars 推导抗漏跑] + **周/月均线状态与事件**[出处老师《交易系统》课程第一课方向判断体系：收盘 vs 5周线/5月线位置 + 5周线/5月线方向，事件=站上5周线(带放量 qualifier)/跌破5周线(第一次警戒)/5周线拐头向下且收于线下(第二次警戒)/月线阴线打穿5/10/20月线/周线与月线反包K线；周月聚合含当前未完成期(同看盘软件，区别于 value-watch 只认完成周)，方向=与上一完成期比，事件=今昨视角翻转不重复报，无状态从 740 自然日 bars 推导抗漏跑，历史不足落 None 不硬算；**课程仓位档位语义(五成/七成/动态满仓)不进系统输出**] + 市场级客观上下文[两市成交额近20日地量分位/跌停家数/涨跌家数] → 落 `market_timing_signal`[PK(trade_date,index_code) 重跑 refreshed，含 `ma_state_json`/`ma_events_json`] + MD 只读观察清单 + 钉钉；全标 [判断] 守红线[不预判方向/不出价位/不给买卖建议]；daily 三档=裸[落库+推]/`--no-push`[落库+打印]/`--dry-run`[内存不落不推，历史校准]，`--pivot-index`+`--pivot-date` 手工 swing 覆盖[D3 hybrid，未知指数/非法日期/日期不在窗口 fail-fast]，`signals` 只读看池[`--date`/`--index`/`--json`]；工作日+周日 21:40 随 `market-indicators` 运行，固定 `--no-push`[接 trend-leader 21:30 之后]，不进 `schedule`/APScheduler）

- **创业板指（399006）权重**：归档国证月度权重、当日成分及已披露权重。20:00 盘后复用原有 runner，历史按 Tushare 月份回补。回查入口为 `scripts/project-python scripts/tools/chinext_weights.py show --as-of YYYY-MM-DD`，实际披露覆盖和按取得时点回看见[创业板指历史成分与权重](../../docs/chinext-weights.md)。

## 板块相关性与两融联动

板块相关性与两融联动均暂停钉钉推送。手工补采按[发送限制](operations.md#钉钉渠道与手工补跑)执行。

- `scripts/project-python scripts/main.py sector-correlation ...`（板块相关性：`daily` 采集+落库+渲染+钉钉 / `matrix` 完整矩阵只读 / `trend` 漂移趋势；Tushare 主源多日活跃选板块[行业成交额 / 概念换手率]+4 指数，多窗 5/20/60 原始相关+剔大盘超额相关+β，落 `sector_correlation_daily`） 同日同值涨跌幅重复行折叠且审计计数；同日冲突序列剔除并展示 partial 缺口。`daily --no-push --input-by USER` 落库并打印、不推送，`--dry-run` 不落库不推送；请求者写入快照 meta。

- `scripts/project-python scripts/main.py margin-index-correlation daily|signals ...`（两融余额与指数联动性：新增 `get_margin_series` 取两融区间序列[Tushare `pro.margin` 主源沪深北三市合计+分项，复用完整性逻辑只留应到交易所齐全的完整日 / akshare 官网降级仅沪深、新到旧迭代封顶防宕机时上百串行请求]，两融余额转**日变化率(%)** 后与指数 `pct_chg` 同口径做四维：① 背离预警[头条，近5/20日复利累计指数涨两融降/指数跌两融升，**指数交易日脊柱锁窗**两融缺日标「日期缺口」防稀疏日伪造] ② 余额水位+趋势[绝对值/日环比/近20日分位/连增连降/偏离MA20] ③ 领先/滞后[lagged corr，`lag>0`=两融滞后指数] ④ 同步相关[5/20/60窗 Pearson 复用 sector aggregator]；对照 total两融×多宽基(上证/创业板/沪深300/科创50)+沪市两融×上证+深市两融×深成 → 落 `margin_index_correlation_daily` + 钉钉；全标 [判断] 守红线[不出价位/不给买卖建议/不写计划层]；daily 三档=裸[落库+推]/`--no-push`[落库+打印]/`--dry-run`[内存不落不推]，非交易日守卫仅 persist 时；`signals` 只读最近 N 日[`--date`/`--days`/`--json`]；**随 `main.py post` 盘后采集一并执行**(折进 cmd_post 末尾、失败隔离不影响主流程；不单独挂 launchd、不进 `schedule`/APScheduler；cmd_post 工作日 20:00 触发，两融交易所盘后发布滞后故多为 T-1，报告标注 stale)；经只读 API `/api/market/margin-index-correlation/{date}`(`web_payload.build_daily_payload`) 在八步复盘「1.大盘」`MarginIndexCorrelation` 组件渲染四维；CLI `daily --date` 可手动补采/校准）
