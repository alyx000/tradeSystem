# 形态、价值与尾盘扫描

按[协作入口](../../AGENTS.md)的现行运行、写入与推送约束执行。下文路径以仓库根目录为基准。


[堆量与涨停后缩量](../../docs/volume-buildup.md)和[宽幅震荡](../../docs/tgb-wide-range.md)分别按运行目录 `data/reports/volume-buildup/recurring-contract.md`、`data/reports/tgb-wide-range/recurring-contract.md` 最新修订执行。沿用各自基线、短卡校验及发送条件。缺契约时不猜测或重建。

C 组正式选股、近五日跟踪和原短卡继续按堆量契约执行。契约中关于 23:20 分列两份 C 组成绩的旧说明已停用。[标准日更](../../docs/backtest/scorecard.md)仅保留 R15 `limit-contraction`，R16 `limit-contraction-close` 仅供历史查询与离线复算，不补正式缺档。

盘后六组复核与 0408、0323 的共享额度及各自边界见[课程交接](research.md#课程与形态定时交接)。

## 形态扫描与六组本地复核

[盘后六组复核](../../docs/shape-pilot.md)复用 22:45 形态扫描。二波、宽幅震荡、堆量与缩量、串阳首阴、断板反包和均线回踩同 0408、0323 共用每月 40 美元上限。2026-12-14 起最多 20 个开放日，仅本地对照。查 `shape_pilot.py summary`，历史 `preview` 免费，保留计费回执。

仅使用匿名量价。均线回踩指均线突破后首次回踩。试点不推送、不补跑。用 `shape_pilot.py preview` 免费预览历史，`summary` 查看试点汇总。

- `scripts/project-python scripts/main.py pattern-scan daily ...`（形态篇选股形态观察清单，出处 `teacher_notes#444` 鞠磊《形态篇（第一节技术课程）》、认知 `cog_3b32e660`：板块优先——默认复用同日串阳首阴报告的 LLM 裁决（申万二级 ∪ 同花顺概念，沿用归档中明确标注的成交额兜底；归档缺失或无可用裁决时标记来源失败），显式 `--top-k` / `--top-concepts` 仅按归档顺序限制已入选范围，四条个股条件仍按行情计算 → 板块内全量剔 ST → 逐票拉 300 自然日 OHLCV[`get_stock_daily_range`]+复权因子[`get_stock_adj_factor_range`] → **前复权**[`utils.qfq.apply_qfq(keys=OHLC_PRICE_KEYS)`，**含 open**：判 K 线阴阳须 close/open 同坐标系，只复权 close 会在除权日把阳线判成阴线；因子取不到整票剔除计 `qfq_failed`，绝不退回未复权硬算] → 四条件共振[`utils.pattern`，缺一不可]：①均线多头排列 MA5/10/20/30/55 严格递减[恰等于不算排列，与 `ma_position`「站上」同口径] ②MACD 零轴上方金叉**或零上运行**[判定字段 `zero_axis_bullish`=DIF 与 DEA **同时**>0 且 DIF>=DEA；只看 DIF 会把「DIF 翻正而 DEA 仍零下」的纠结段误判为零上，与课程「零下金叉难成主升浪」相悖] ③量能节奏[近 20 交易日放量阳线(当日 `vol` 同时站上 5/13 日**均量线**)占阳线≥50%(课程说「大部分」不是「每根」)，且完整「放量阳→缩量阴」≥1 组，放量阴线打断待成组的放量阳；**用 `vol` 非 `amount`、窗口 5/13 非 ma-breakout 的成交额 5/10，两套故意不复用**] ④尚未加速[近 20 交易日无涨停/双创15%+，复用 `trend_leader.detectors.accel_threshold` board-aware 单一真源；前三条成立但已加速单列 `already_accelerated`] → 按今日成交额降序渲染 MD 落 `data/reports/pattern-scan/YYYY-MM-DD.md` + 钉钉；样本不足与「形态不满足」分开计数不折叠[次新股不得被误报为形态破坏]；全宇宙取数失败 → `source_failed` 落失败报告+推告警+非零退出，报告显式写「不代表已完成筛选后的空池」；全标 [判断] 守红线[不出价位/不给买卖建议/不写计划层/不入关注池]，报告显式声明「形态成立不等于应当买入」，课程举例个股只作认知实例历史样本不进推送；三档=裸[落报告+推]/`--no-push`[落报告不推]/`--dry-run`[仅打印]；无池无状态不写库；工作日 22:45 per-task launchd[接 daily-leaders 21:00 之后，逐票双调用实测 883 只 23 分 12 秒故单独占窗口，避开 string-yang 21:50 / earnings-digest 22:00 并发]，不进 `schedule`/APScheduler）

## 价值投资与串阳首阴

[鞠磊低位分型](../../docs/julei-fractal.md)单独核验串阳突破后的逐日缩量，不套用下文首阴放量规则。22:45 原形态入口按首阴、二阴分别归档，在有新信号、到期反馈或数据缺口时分别推送。二阴另从 T+1 到 T+10 逐日跟踪。

- `scripts/project-python scripts/main.py value-watch daily|report ...`（价值投资条件监控，认知出处 `teacher_notes#391` 鞠磊价值投资年课[红利价值/稀缺价值]：Tushare `pro.sw_daily` 直连+`get_stock_daily_range`+active `holdings`+`trade_calendar` → 三层口径[①红利买入触发=银行指数 801780.SI(10/15% 档)、长电 600900.SH(10% 档)，以及边风炜 #1620 的红利低波指数 930955、SPCLLHCP（各 10% 档，见[行情与覆盖](../skills/market-tasks/references/market-observability.md)），自 120 交易日滚动最高收盘回撤，进入≥档位、退出须<档位-2pp 且高点日期已刷新 ②卖出阶梯=active 持仓∩四大行+长电按 entry_price 算价格涨幅(raw close 未含分红)，10/15/20% 首触与 20 档回落事件，身份键 canonical:holding_id(entry_date 可修正不进键) ③稀缺价值=片仔癀周线 MA5/10/20 粘合≤3%且 MA5 向上(仅约束 MA5)+周 MACD(12/26/9) 上零轴同周成立，连续 2 完成周不满足才失效] → 落 `value_watch_daily` + **事件首发才推钉钉**[`sent_events` 账本去重，enter 需当前仍成立、exit 迟到必补；strict 日历闸门=目标日为最新已收盘交易日才推、blocked 不推；历史 `--date` 落库不推]；陈旧守卫 stale_source+单标的失败隔离+非交易日守卫[dry-run 豁免]；daily 三档=裸[落库+推]/`--no-push`[落库+打印候选]/`--dry-run`[全内存不落不推不写账本]，`report` 只读快照；工作日 21:45 晚间选股分时调度[接 market-timing 21:40 之后]，不进 `schedule`/APScheduler；数字[事实]/解读[判断]·按标的注明出处，非操作指令、不构成投资建议、不写计划层不入关注池）

- `scripts/project-python scripts/main.py string-yang daily ...`（主线板块串阳首阴股票池：主线判断=成交额集中度[`daily_volume_concentration` Top-K 申万二级] + 同花顺概念分支[`get_concept_moneyflow_ths`+`get_ths_member`，成员数≤300剔容器] + 近 N 日老师观点[`teacher_notes`] → LLM 只裁决主线申万二级/概念分支，不选股、不生成买卖建议，失败或无有效裁决降级成交额 Top-K；候选=申万二级∈主线 或 概念∩主线概念 → 区间 OHLCV[`get_stock_daily_range`] → 排除 ST/退市风险 → 只筛“昨日以前连续≥5根阳线、串阳段无涨停且最大单日涨幅≤7%、最近20个交易日无涨停、首阴收盘价/MA60≤1.08、今日出现第一根放量阴线[今日成交额>前5个交易日最大成交额]”的确认票，不输出尚未出阴线的预备池；概念分支票标「申万二级·分支:概念名」；按今日成交额/前5日最大成交额排序，MD 落 `data/reports/string-yang/YYYY-MM-DD.md` + 钉钉；`--no-llm` 强制降级成交额 Top-K，`--top-concepts`/`--teacher-lookback-days` 控制证据窗口；全标 [判断] 守红线[不出价位/不给买卖建议/不写计划层/不入关注池]；三档=裸[落报告+推]/`--no-push`[落报告不推]/`--dry-run`[仅打印不落不推]；工作日 21:50 晚间选股分时调度[接 market-timing 21:40 之后]，不进 `schedule`/APScheduler）

## 七天横盘不创新低

- `scripts/project-python scripts/main.py no-new-low daily` 按 `teacher_notes#548` 观察最近 8 根有效 K 线。后 7 根前复权最低价均不低于首根基准，允许相等，停牌日不计。总振幅 ≤12%、收盘相对锚点最大偏离 ≤8%、期末净漂移绝对值 ≤5%。核验日线与复权因子的唯一性、有效行、联结率和目标日宇宙覆盖，剔除 ST、退市及沪深 B 股。
- 全量合格名单按板块展示，板块内按代码查找。申万二级取当前成分快照，仅供展示，缺失或失败标 `partial` 或 `source_failed`。按总振幅、最大收盘偏离、期末净漂移绝对值、量比与 1 的距离从小到大排序，最后按当日成交额从大到小破平。全部相同则并列，代码只稳定展示顺序。单列机械排序前 12 只，不调用模型。
- 工作日 23:20 由独立 launchd 启动，不进 `schedule` 或 APScheduler。先原子写入 `data/reports/no-new-low/YYYY-MM-DD.md/.json/.html`，再发钉钉摘要。核心行情 `source_failed` 发告警并非零退出。`--no-push` 只落盘，`--dry-run` 只打印。扫描不写业务库、持仓、关注池、认知或计划，不给买卖建议。

2026-10-29 七天横盘不创新低故障修复：Tushare 镜像客户端固定向根地址按请求体接口名路由，兼容 SDK 1.4.25 追加接口路径的变化；HTTP/协议错误不得降成空表，初始化须返回有效目标日历。证券宇宙、日线和复权接口失败保留来源错误（隐藏上游账户链接），不再被 `rows:0` 覆盖；真实空结果仍接受原数量/覆盖硬门。手工补跑使用 `no-new-low daily --date YYYY-MM-DD --no-push --input-by USER`，定时入口请求者默认 `launchd`，报告记录 `input_by`。

日历窗口按自然日核验完整性，行情与复权代码在数值过滤前独立查重。

## 均线二波与尾盘强势股

- `scripts/project-python scripts/main.py ma-breakout daily ...`（4日均线二波尾盘观察池：只保留工作日14:50单次实时快照，CLI仅允许上海当日14:45～15:00且交易日执行；历史龙头宇宙仍只取近60自然日、复盘第5步人工确认的 `leader_tracking`，`trend_leader_pool` 不作默认来源；历史9个完成交易日用 `get_market_daily_quotes`，目标日以 `get_realtime_quotes` 实时价和累计成交额合成临时bar[新浪amount元→Tushare daily千元]，复用 MA4 重新拐头[今日MA4>昨日，昨日<前日<前两日]+累计成交额突破MA5/MA10+快照时未涨停条件；实时行情日期须为当日、最多陈旧10分钟，全批失败重试1次、缺票补取1次，全部不可判=`source_failed`、部分缺失/陈旧=`partial`；按累计成交额降序落 `data/reports/ma-breakout/YYYY-MM-DD.{md,json}` + 钉钉，显式标 `[判断·实时快照]`、尚未收盘确认；`--no-push`落盘不推，`--dry-run`/`--json`不落不推；非当日/非时间窗/非交易日跳过，不再回退上一交易日、不再运行21:35收盘版；不写SQLite/交易计划/关注池，不进`schedule`/APScheduler）

- `scripts/project-python scripts/main.py tail-scan daily ...`（盘中尾盘强势股扫描：14:40 单次快照全市场实时行情[`get_realtime_quotes`，单点脆弱源失败重试一次仍失败 → `source_failed`] → 四条件筛选[涨幅>7% ∩ 非ST ∩ 成交额>20亿 ∩ 未涨停，全 [事实]；涨停按实时价是否触及板块制度、前收盘价及交易所分币舍入后的正式涨停价判定，在事实卡/PK前剔除；上市后前5个开放日不套用常规理论涨停价，上市日或所需交易日历无法确认时 `source_failed`；阈值可用 `--min-pct`/`--min-amount` 调] → 四维事实卡[逻辑:T-1主线申万二级Top-K+同花顺概念资金流T-1Top-M+老师观点命中 / 三位一体:候选池涨幅名次+指数背景 / 节奏:近5日涨幅/MA上方/连涨天数/半日放量追平昨日全日节奏代理`first_surge` / 节点:距前高/是否破前高，单维度取数失败只降级不中断整批] + 产业逻辑增强[主营:Tushare `stock_company` 主源/AkShare `stock_zyjs_ths` 补缺，为扫描时当前公开静态资料、非历史 as-of，摘要优先级=`main_business`>`introduction`>`business_scope`；产业链位置仅基于申万二级+主营摘要+产品受控归纳；近30自然日催化只读 `teacher_notes` 精确代码/慧博精确名称/`industry_info` 基于申万二级/主营摘要/产品/已验证概念标签受控匹配，证据按 [事实]/[老师观点]/[研报观点]/[来源陈述] 分层，失败仅降级对应维度] → 粗权重分仅用于PK强池截断[`PK_POOL_MAX=12`]与排序破平[不进PK prompt] + LLM 两两 PK 循环赛[180s预算熔断/无效场率>50%熔断/红线过滤，`--no-llm` 关，候选<2只自走`status=skipped`] → 渲染 MD[排序为 [判断]，每票显示 `[事实·主营]`/`[判断·产业链位置]`/近期催化分层标签，含数据时效声明:实时快照 vs T-1逻辑/板块；本地 MD 全量，钉钉超长时≤18000 UTF-8 bytes 且最多展示前12个完整候选块并附完整报告路径] 落盘 `data/reports/tail-scan/` + 钉钉；候选展示 **5/144/233 日均线位置**[`utils.ma_position`，出处课程第一课「同题材优先选站上三线的票」；纯 [事实] 算术标注，样本不足标 `·` 不硬算，**不计分/不进 PK 输入契约/不作硬过滤门槛**，**前复权口径**[`utils.qfq`；未复权跨除权会把方向标反，实测 1.9% 分红即可翻转 MA233 结论；因子取不到标 `—` 不硬算]，历史收盘+实时价比较[实时价缺失也标 `—` 不拿 T-1 冒充盘中]，扩窗 400 自然日、原有指标仍吃 40 自然日切片故行为不变[长窗失败退回短窗]]；三档 裸/`--no-push`/`--dry-run` + `--date`；`source_failed` 落失败报告+推告警+非零退出；无池无状态，不写交易计划/关注池；工作日 14:40 per-task launchd[`com.alyx.tradesystem.tail-scan`]，不进 `schedule`/APScheduler；休眠期间不触发[需盘中 mac 唤醒]）

  - `tail-scan` 概念层固定分两层同时展示：`get_stock_concept_memberships` 按候选反查同花顺 `type=N` 的扫描时当前快照（非历史 as-of），复用共享成员数 `<=300` 过滤，报告归属概念最多展示 5 个并保留总数；T-1 热概念严格取上一交易日资金流，先按 `company_num<=300` 剔除容器再补足 Top8，每票最多展示 2 个命中。完整归属仅供报告与产业证据，不进入粗分或 PK；兼容 `concept_names` / `in_hot_concept` 仍表示热命中；`source_failed` / `coverage_failed` / `member_failed` / `missing` 必须分别表达，不得把失败写成未命中。
