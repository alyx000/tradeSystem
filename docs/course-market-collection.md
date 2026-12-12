# 技术课盘中量价与题材成分采集

事前名单支持手写原文中明确列出的 L1 和 L2 定稿名单。数量、分层表、名称和证券代码逐项核对。仅纳入核验通过的对象，未定稿或仅在对照文字中出现的对象不自动加入。题材表括号内的并列短名称按完整分组读取，概念归属仍需按事实日核对。

| 对象 | 来源与执行时点 | 归档 |
|---|---|---|
| 创业板指历史成分与权重 | 国证当日成员及已披露权重、国证月度全表、Tushare 逐月历史。盘后分别核验事实日、覆盖和取得时间。 | [查询与归档](chinext-weights.md) |
| 上证指数、深证成指、创业板指、科创50 | 现有四指数盘中监控复用当次东方财富 5 分钟行情，逐次累积已闭合的 K 线。每个完整交易日每个指数 48 根。上午、下午分别聚合 30 分钟，六根全部有效才生成。 | `data/reports/index-volume-monitor/ohlcv-5m/YYYY-MM-DD.json` |
| 四指数 10:30 相对开盘的位置 | 每个交易日按 09:35 首根 K 线的开盘点位、10:30 的收盘点位判断低于、持平或高于，列点差、百分比与实际取得时间。缺失或冲突按指数留缺，当天晚到的行情更新同一张本地表。 | `data/reports/index-volume-monitor/YYYY-MM-DD/1030-vs-open.md` |
| 前夜核心与同题材对照股 | 使用上一开放日资料和本日开盘前可核验的版本确定名单。原 20:00 定时入口在常规盘后采集结束后，逐只采集 09:31—11:30、13:01—15:00 的闭合分钟。保存开高低收、成交量、成交额及单股来源，分别核验同日参考昨收、涨跌停价和停牌记录。 | `data/reports/course-core-minutes/YYYY-MM-DD.json` |
| 前夜重点细分题材 | 常规盘后任务从前夜有效的手写复盘选题，通过同花顺概念身份核验后留存当日成员。优先复用同日已有成员，掉出当日前十仍跟踪前夜选定的对象。比较基准取严格上一开放日。 | `daily/YYYY-MM-DD/post-market.yaml` 中的 `raw_data.tracked_theme_members`，随原报告双写 |
| 逐股炸板明细 | 常规盘后任务保存东财炸板池的代码、首次封板时间、炸板次数、金额和价格。来源失败时封板率与炸板率保留缺口。 | `raw_data.broken_board_pool`，独立查验可存至 `data/reports/broken-board-pool/YYYY-MM-DD.json` |
| 前夜核心股与同题材昨日涨停股的 09:25 竞价 | 四个早盘竞价时槽采虚拟量价；09:32 查最终撮合，20:00 补缺并核对参考昨收。专用源不可用时采用通达信按日分笔与腾讯同日量额交叉核对。实际撮合时点、上游返回和本机取得时点分开。 | `data/reports/course-opening-auction/YYYY-MM-DD.json` |
| 通达信平均股价、微盘股 | 盘中按已有时槽查询 880003、880823 各自 5 分钟的开高低收，记录原始行情时间。每个指数的缺口和取数尝试可独立查验。 | `data/reports/tdx-index-5m/YYYY-MM-DD.json` |
| 题材盘中扩散 | 盘后使用前夜已知的成分与同日逐股报价快照。每批按实际采样时刻计算上涨占比、涨跌幅中位数；相邻同半场快照可核验时计算区间成交额。手写点名样本单列覆盖范围。 | `data/reports/theme-intraday-breadth/YYYY-MM-DD.json` |
| 非 ST 跌停触价与收盘状态 | 复用盘后日线、实际跌停价、事实日身份及停牌资料，统计最低成交价触及跌停后，多少只收盘仍在跌停、多少只已离开。 | `raw_data.limit_down_touch`；独立复核归档在 `data/reports/limit-down-touch/` |
| 跌停价附近的卖一盘口 | 前一开放日跌停及本日新触价的可观察对象，复用实际 10 分钟批次，留存有来源的卖一价量、最新成交价及报价时间。两个采样点之间的变化只定位到时间区间。 | `data/reports/limit-down-orderbook/YYYY-MM-DD.json` |
| 重点题材催化 | 使用开盘前可核验的题材，与金十报道匹配。媒体报道时间、原文发布时间、盘中程序首次取得、从盘后档能确认的最迟已知时间分别记录。 | `data/reports/theme-catalysts/YYYY-MM-DD.json` |
| 外盘同刻报价 | 对纳指 100 期货、新加坡 A50 期货、恒生科技现货逐品种核验。按上海采样时点对照原始报价时间，同窗涨跌要求同品种同合约且基准有效。 | `data/reports/course-cross-market/YYYY-MM-DD/` |
| 宽基 ETF 分钟量价 | 512100、510300 按五分钟收盘时间留存基金自身成交量额，核对同刻标的指数、微盘以及邻近十分钟槽的逐股涨跌家数。每个参照各有实际采样时间与覆盖。 | `data/reports/broad-etf-minutes/YYYY-MM-DD/` |
| 重点涨停股的买一封单 | 开盘前的核心和锚点、盘中已见触及真实涨停价的股票，沿用本批买一、卖一和真实报价时间，核对相邻时点的排队金额变化。 | `data/reports/limit-up-orderbook/YYYY-MM-DD.json` |
| 境内股指期货 | 20:00 按 IF、IM 具体合约留存收盘、结算、成交、持仓及公开会员榜，与同日沪深 300、中证 1000 现货收盘计算基差。 | `data/reports/domestic-index-futures/YYYY-MM-DD.json` |
| 银行与券商盘中强弱 | 对当日冻结的四类申万二级银行及证券Ⅱ按等权样本统计上涨家数和涨跌幅中位数，20:00 汇总，正式复盘②板块展示。 | `data/reports/bank-broker-intraday/YYYY-MM-DD.json` |

## 查验与单独重试

以下命令从项目根目录执行，补采日期取所需的已收盘开放日。历史分钟取数受供应商可见窗口限制。

```bash
python3 scripts/tools/course_core_minutes.py --date 2026-11-27 --input-by USER --json
python3 .worktrees/intraday-monitor-runtime/scripts/tools/index_bar_archive.py --date 2026-11-27 --input-by USER
python3 scripts/tools/tracked_theme_members_replay.py --date 2026-11-27 --input-by USER --json
python3 scripts/tools/broken_board_pool.py --date 2026-11-27 --input-by USER --save
python3 scripts/tools/course_opening_auction.py --date 2026-11-27 --input-by USER --json
python3 .worktrees/intraday-monitor-runtime/scripts/tools/tdx_index_archive.py --date 2026-11-27 --input-by USER
python3 scripts/tools/theme_intraday_breadth.py --date 2026-11-27 --input-by USER --save
python3 scripts/tools/limit_down_touch.py --date 2026-11-27 --input-by USER --save
python3 scripts/tools/limit_down_orderbook.py --date 2026-11-27 --input-by USER
python3 scripts/tools/theme_catalysts.py --archive --date 2026-11-27 --input-by USER
python3 scripts/tools/course_cross_market.py --replay --date 2026-11-27 --slot 10:02 --input-by USER
python3 scripts/tools/course_cross_market.py --replay-day --date 2026-11-27 --input-by USER
python3 scripts/tools/broad_etf_minutes.py --replay-day --date 2026-11-27 --input-by USER
python3 scripts/tools/limit_up_orderbook.py --date 2026-11-27 --input-by USER
python3 scripts/tools/domestic_index_futures.py --date 2026-11-27 --input-by USER
python3 scripts/tools/bank_broker_intraday.py --date 2026-11-27 --input-by USER --save
```

四指数使用本机已加载的 `com.alyx.tradesystem.intraday-monitor` 运行目录。读取当日结果时先看 `valid_count` 和各指数缺失时刻。个股先看冻结名单和 `coverage`，再看每只股票来源。240 根齐全和交易参考资料完整分别计数，尾盘已有 230 根只代表相应时段有证据。定时入口带 `--retry-previous`，完成当日本轮取数后，对严格上一开放日已落档但分钟缺失的对象再试一次。之后取得的历史数据按实际取得时刻留痕。

题材成员按事实日保存。前夜原文、概念身份、当日成员、前一日对照各有独立覆盖限制。只在两日成员都核实后计算新增与退出。历史缺少成员证据时不能使用现在的成分替补。选题依据、概念代码和重跑规则见[重点细分题材成分](tracked-theme-members.md)。

东财原始炸板池与按日线最高价触及涨停后收盘回落的逐股结果分别展示，后者只能核对曾经触价。见[逐股炸板池](broken-board-pool.md)。

09:25 竞价保存按日查询的实际成交，样本在 09:15 前确定。通达信两个指数各有独立的 5 分钟覆盖；回执同时给出本次返回根数和累积存档根数。题材扩散分别列前夜概念完整成分和手写点名样本。见[竞价成交口径](course-opening-auction.md)、[通达信分时](../.worktrees/intraday-monitor-runtime/docs/tdx-index-5m.md)、[题材扩散](theme-intraday-breadth.md)。

低位堆量的同日行业证据复用盘后行业块和同日停牌归档，细节见[低位连续堆量与板块背景](low-volume-cluster.md)。

宽基放量与市场涨跌的时间对照见[宽基 ETF 分钟量价](broad-etf-minutes.md)。盘中盘口的股数、金额及相邻时点限制见[涨停买一封单](limit-up-orderbook.md)。境内股指的交割月、基差方向与会员披露范围见[境内股指期货](domestic-index-futures.md)。银行与券商使用的行业名称、分母和完整度见[盘中行业强弱对照](bank-broker-intraday.md)。

复盘时可以用[盘后跌停触价](limit-down-touch.md)核对当日有多少只收盘已离开跌停价，再在[跌停盘口](limit-down-orderbook.md)看重点股在哪两个采样点之间发生了变化。[题材快讯](theme-catalysts.md)保存报道内容及当时能够看到它的时间。[外盘报价](course-cross-market.md)分别保留盘中实收与盘后按相同分钟补取的结果，盘后取得的证据只供回看。

四指数盘中监控覆盖可用 `python3 .worktrees/intraday-monitor-runtime/scripts/tools/index_bar_archive.py --coverage --start-date 2026-11-23 --date 2026-11-27` 只读查看。每个 5 分钟槽位按当时最后一次回执分类，上午、下午分别统计，盘后补得的原始 K 线不参与实时完整率。

09:45 和 09:50 的四指数放量检查在普通补查仍遇暂时性行情故障时，间隔至少 30 秒再查仍缺的指数。15:00 汇总和同一覆盖查询按两个窗口分别列出额外请求、实际补回项和达标项。

同一命令的 `archive_fallback` 汇总实际借助同源归档补齐的比较项、涉及的时段和最终补齐的完整时段。盘中放量提醒同时显示有完整同源价格的本窗开收涨跌幅。旧回执缺少证据时保留未知。详见[指数放量提醒与覆盖统计](../.worktrees/intraday-monitor-runtime/docs/index-volume-monitor.md)。

运行目录的 `index_bar_archive.py --baseline-coverage --date YYYY-MM-DD` 可核对当天有多少个 5 分钟成交额点能够用于下一开放日的比较。定时补查另行统计实际额外请求、补回的比较项及其中的放量命中。15 分钟成交额提醒可用前 10 分钟与末 5 分钟分别对照上一交易日，观察放量集中在哪一段。

同一命令也核对 15 分钟基准。上日缺少五分钟分段时可采用当时已核验的整窗成交额，当天仍需同窗三根齐全。15:00 运行结果另列上一开放日可事后证实的漏检。复核同时读取相邻交易日的成交额回执，以及 10 点环境归档中的两日开盘原始 5 分钟 K 线。运行目录的 `index_bar_archive.py --audit-gaps --start-date YYYY-MM-DD --date YYYY-MM-DD` 可逐项查看当时失败原因及两侧金额的实际出处。

## 每日复盘里的三项课程回验

| 位置 | 观察对象 | 如何读结果 |
|---|---|---|
| ① 大势 | 鞠磊事先点名的指数缺口与两市补量条件 | 列出笔记编号、观点日期和可以核验的原文。指数按形成日最高价与前一开放日最低价定缺口，分别核对盘中和收盘首次回补。金额区分较前日增加、达到课程当次参照额及后续维持。有明确期限才判到期，条件或行情不足时标待核。 |
| ③ 情绪 | 上一开放日连续收盘跌停至少两日的非 ST 股票 | 先看昨日最长梯队今日是否仍收跌停、实际涨跌多少，再看全部已核样本。并列保留，全天停牌和今日状态待核分列。 |
| ⑤ 个股 | 前夜已确定的核心股 | 按当日开盘价与昨收识别高开。用同日核验日线的最低价和收盘价判断全天是否跌破、收盘是否收复。盘中报价的累计最低价可证明截至采样时已跌破；最新价在开盘价上方、平价和下方的次数另列。缺日线时只报告有证据的时段。 |

以上均随正式复盘从既有事实只读生成。休市日报标注实际观察日；老师观点按当时可见的来源核对，前夜名单按开盘前截止时刻核验。

## 竞价、逐次封板与题材扩散

工作日复用现行盘前、盘中及盘后任务。07:00 准备前夜点名组，09:15 按截止时已经登记的来源冻结名单。09:15、09:20、09:21、09:24 只采竞价，同日 09:32 检查竞价终值。常规十分钟槽留存盘面异动原始记录、同批盘口及按前夜名单计算的扩散。20:00 补查竞价，核对逐股封板与日期，按同一份名单回放全天分钟。每项独立留收据。

| 证据 | 入口与归档 |
|---|---|
| 虚拟撮合、买卖未匹配量、09:25 实际成交 | [竞价来源与时点](course-opening-auction.md) · `data/reports/course-opening-auction/` |
| 首封、各次开板和回封 | [逐次事件和开板旁证](limit-up-orderbook.md) · `data/reports/course-board-events/` |
| 前夜名单、盘中广度、成交额与分板型表现 | [题材名单和分钟覆盖](theme-intraday-breadth.md) · `data/reports/theme-intraday-breadth/` |
