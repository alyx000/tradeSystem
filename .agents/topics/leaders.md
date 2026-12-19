# 最票、趋势主升与情绪核心

按[协作入口](../../AGENTS.md)的现行运行、写入与推送约束执行。下文路径以仓库根目录为基准。

## 每日最票与候选确认

2026-11-16 每日最票保留工作日21:00，发布前核验当日盘后及行情；未就绪每5分钟重试至23:00，超时不推送，继续精简稿。见 `docs/daily-leaders-readiness.md`。

- `scripts/project-python scripts/main.py daily-leaders propose|show|confirm ...`（每日最票候选确认流：`propose` 汇总复盘预填、趋势池、历史最票、老师观点与认知证据，生成 `data/reports/daily-leaders/` Markdown/JSON 确认稿；`--push` 推送钉钉 Markdown 草稿；`show` 只读查看；`confirm --date ... --input-by ...` 经用户确认后写入复盘第 5 步并同步 `leader_tracking`。v1 仅支持 DingTalk Markdown + Codex/CLI 确认，钉钉按钮 callback/直接写回 deferred 到 v2；全程守红线，不给买卖建议、不出价位；工作日 21:00 per-task launchd[使用届时可用资料]，不进 `schedule`/APScheduler）
  - 2026-10-13 最票备选隔离：LLM 判为「备选」的条目仅存入 `backup_candidates` 观察区，不授予最票属性、不占可确认名额，也不因名单不足而用容量兜底重新入选；「剔除」不进入确认名单。显式备选/剔除状态优先于旧 `leader_role`/`attribute_type`，不因缺失或失败的 LLM 状态而失效；新稿标记 `candidate_policy.backups_observation_only=true`，分别统计备选与剔除数。旧稿展示隔离降级项并提示重新生成，`confirm` 在事务前拒绝含降级状态的主名单及空主名单；观察区不随「全部录入」写入。未带降级状态的正常模型失败/`--no-llm` 兜底口径不变。
  - `daily-leaders propose` 的历史最票仅作身份与曾入选对照，不独立产生候选，不继承历史属性或排序加分；“是否曾入选”按股票身份匹配，与当前行业归类解耦，合法代码优先；无代码旧记录仅按历史与当日行情/预填均无冲突的名称回退。资金流旧简称经历史补码后须重新刷新当日行情，按当日名称和申万二级展示。旧票须重新命中当日复盘预填、涨幅强度或资金流领涨，并通过现有成交额门。确定性兜底「趋势中军」仅指同板块候选的成交额容量领先，未验证趋势形态，报告须明确说明；新稿以 `candidate_policy.history_context_only=true` 标记，旧稿不冒充新口径。
  - `daily-leaders propose` 优先按当前申万二级归板块，未映射票标「未分类」且概念只保留为来源证据；属性固定为趋势中军/连板核心/前排活跃/弹性前排，10/20/30cm 独立为板型。LLM 仅复核预收敛后的最多 30 只，必须完整覆盖且不得夹带池外股票；程序强制同板块同属性仅 1 只、股票全局唯一、最终最多 15 只。`--max-candidates` 仅接受 1..15；LLM 失败或 `--no-llm` 仍按相同硬约束确定性兜底。`confirm` 复用提案层 Unicode 空白压缩板块键并在事务前重复校验三项硬约束，旧稿不合规直接拒绝；展示内股票代码支持有/无空白及合法交易所后缀，非法后缀或与显式 `stock_code` 冲突时 fail-closed；合法股票代码以裸 6 位写入第 5 步并优先作为 `leader_tracking` 身份，旧 payload 无代码才回退名称；同股同规范板块属性的旧名称型 tracking 行仅在全局及同批名称映射无歧义时于事务内迁移/合并。

## 趋势主升与证据卡

2026-09-21：`trend-leader daily` 同批附加股东户数／已披露业绩证据卡，标题显示“股票名称（代码）”；按代码覆盖最多12只、回看800自然日，仅引用观察日前已公告事实，保留未覆盖与 `partial/source_failed`。不改变池准入／退出，不新增调度或推送开关。见 [证据卡口径](../../docs/trend-leader-research-evidence.md)。

- `scripts/project-python scripts/main.py trend-leader daily|pool ...`（趋势主升漏斗扫描，对齐鞠磊：候选=当日涨停[`get_limit_up_list`]∪双创(20cm)涨幅≥15%加速[`get_market_daily_changes`，board-aware「20cm涨15%+」=GAP A] ∩ 主线板块[截至目标日最近最多3个有效 `daily_volume_concentration` 快照的 Top-K 申万二级（空记录/全部 UNCLASSIFIED 不计；2～3个快照至少命中2次，仅1个时命中1次）∪ `--sectors` 手工板块（直接保留、不受持续性门槛）∪ 同花顺概念净流入 Top-M(`get_concept_moneyflow_ths`+`get_ths_member`，`--top-concepts`默认8；只查资金流前排有限概念成员，默认预取 max(40, Top-M*5)，成员数≤300剔容器概念=GAP B)]；默认 `--main-line hybrid` 用 LLM 只过滤同花顺概念分支[不新增事实/不否决稳定申万主线/不做买卖建议，异常、超时、非法输出或红线命中时关闭概念分支并标 `fallback_l2`]；`hybrid --no-llm` 与 `--main-line l2+concept` 明确使用机械概念分支，`--main-line l2` 为纯申万口径 → 区间 OHLCV[`get_stock_daily_range`] → 首次加速(board-aware)+主线缓涨入池、缩量回踩/贴MA5/乖离信号、趋势破坏[跌破MA10/连破MA5]退池，落 `trend_leader_pool` 状态机[派生信号层，池内身份=裸码归一] → 渲染盘后只读观察清单[展示有效快照数、命中门槛、来源/降级状态与 LLM 状态；全标 [判断]、守红线不出价位/不给买卖建议/不写计划层；触发列分涨停/双创15%加速，概念分支票标「二级·分支:概念名」] + 钉钉；候选展示 **5/144/233 日均线位置**[`utils.ma_position`，出处课程第一课「同题材优先选站上三线的票」；纯 [事实] 算术标注，样本不足标 `·` 不硬算，**不计分/不进 PK 输入契约/不作硬过滤门槛**，**前复权口径**[`utils.qfq`；未复权跨除权会把方向标反，实测 1.9% 分红即可翻转 MA233 结论；因子取不到标 `—` 不硬算]，扩窗 400 自然日、检测器仍吃 90 自然日切片故行为不变[长窗失败退回短窗]，每日重算随 `last_signal_json` 落池[存结构不存渲染串]]；本次口径只影响新扫描，不回溯清理历史池；`daily` 三档=裸[落池+推]/`--no-push`[落池+仅打印]/`--dry-run`[内存副本跑不落池不推，历史校准]，`pool` 只读看池[`--status`/`--json`]；同日重跑/推送失败重试 refreshed 仍合并展示不丢；`--top-k`/`--top-concepts` 须正整数；工作日 21:30 per-task launchd[接 volume-watch 21:00 之后]，不进 `schedule`/APScheduler）

## 情绪核心与波段证据

- `scripts/project-python scripts/main.py emotion-leader daily ...`（情绪核心生命周期只读监控：从 `daily_market.raw_data` 重建非 ST 连板，二板候选、三板或当日高度前二晋级，合并复盘第5步人工核心；以启动日前收盘为基准，用全 OHLC 前复权统计最大/区间涨幅、距峰值、最高连板与当日状态；当期核心与历史核心退潮反馈（含修复）分区，各前12只；人工确认含确认日起5个交易日有效（age 0..4），最近10个交易日内涨停（age 0..9）、有效人工确认或已刷新核验的当日生命周期新高进入当期。组内先比较数据可判、历史最高板，再比较有效人工优先权、最近涨停日（缺失用启动日）、最大涨幅、创新高和当日绝对涨跌幅；不设正涨幅门槛。日历按逐自然日完整的 trade_calendar 验证，不用行情样本数计龄；缺日历/行情/确认日期单列待核验，不判为退潮。人工到期也适用超过20交易日且回撤≤−30%的归档规则，无涨停记录者从最后确认日计龄；归档缓存保留真实 metric_as_of，不作为今日反馈；固定比较目标日与此前20个开放日非ST最高连板，严格创新高时输出打开高度核心启动日，高度对比属 `[事实]`、启动日节点候选属 `[判断]`，窗口或启动日缺口=`missing_data`；波段属 `[判断]`，归档只改展示；默认读取目标日前最近同口径日报增量刷新上期活跃/本期新增/重新触发者，已归档未触发者只复用旧指标并标 `metric_as_of`，`--full-refresh` 强制全量；目标日涨跌停事实不完整=`source_failed`，历史/行业/单票行情复权缺口=`partial`，不得报成空池；三档=裸[原子落MD+JSON并推]/`--no-push`[只落]/`--dry-run`或`--json`[不落不推]；不写 SQLite/持仓/关注池/计划层）

- 一波延续／二波重启证据卡：随既有emotion-leader日报的已刷新核心生成，形态事实与板块Top20背景分开，旧卡/缓存/停牌/缺源不补零；原波段标签、候选和排序保持独立，无新写库/调度。正式复盘③核验同日来源。详见 [口径](../../docs/wave-evidence.md)。
