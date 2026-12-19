# 复盘、情绪与风格统计

按[协作入口](../../AGENTS.md)的现行运行、写入与推送约束执行。下文路径以仓库根目录为基准。

> 一次性授权仅限所列日期与范围。正式复盘涉及成交榜、板块容量或择时时，另读[市场指标](market.md)。

## 事实日期与证据覆盖

2026-11-28 复盘数据口径：择时按同日已核验的非 ST 跌停统计，上证日均线按严格 SSE 开放日取值，历史持仓按所选日快照，恒生科技指数现货与 3033.HK ETF 价格分列。盘中行业榜描述相对名次，断板反包区分上涨占比和涨跌家数比，ETF 连续申赎按可比披露展示前后变化。见[复盘日期与信号覆盖](../../README.md#复盘日期与信号覆盖)。

2026-11-28 行情回看使用所选事实日作为趋势截止日，行业和概念跌榜取当日 `bottom`。形态扫描摘要同时交代可判定、未判定与命中数。盘后次日反馈双写后区分原交易日与观察日；指定 `as_of` 时按反馈日截断。四指数分钟监控按真实时段回执核算覆盖，每日最票在既有定时窗口内定向补采失败来源。入口见[复盘日期与信号覆盖](../../README.md#复盘日期与信号覆盖)。

四指数盘中监控按每个五分钟时段的最后一份回执统计实时覆盖，见[时段回执](../../docs/index-volume-monitor.md)。

2026-11-05 已停用板块核心联动展示，历史分析器与归档来源核验保留。新复盘 HTML 和盘后报告均不再生成该模块。见 `docs/sector-core-linkage.md`。

## 手写复盘与影子评分

2026-11-08 用户手写复盘独立归档：`scripts/project-python scripts/tools/handwritten_review.py import --date YYYY-MM-DD --source-file SOURCE.txt --supplement-file SUPPLEMENT.md --input-by USER`，随后 `build --input-by USER`。入口 `data/handwritten-review/index.html`；原文与事后整理分离、同内容幂等、拒绝覆盖不同旧档。每次daily-review按 `.agents/skills/daily-review/references/handwritten-review.md` 在⓪回收前日锚点、②／③／⑤持续交代固定对象、⑧写具体次日条件；未定义/缺源保留待核，不冒充自动评分。不写老师库、池、计划，不改历史正式报告或增加调度推送。

- `scripts/project-python scripts/main.py review factor-score|factor-confirm|factor-evaluate|factor-metrics ...`（八步复盘三位一体影子评分：第 1 层固定四因子、仅在主因子成立时把该因子的受控证据卡传给最多 6 个 `core` 板块做第 2 层评分；`style_regime` 只认指数相对强弱/10、20、30cm 板型混合/已实现溢价/完整 `ok` 的断板次日赚钱效应，断板反馈 `partial/source_failed` 不计入，`leader_signal` 只认剔 ST 连板梯队/晋级实现/前高标回验，其中晋级实现仅绑定 outcome 评分日，前高标回验的来源日必须等于 `trade_calendar` 严格上一开放日（不得以 `prev_market` 最近行情替代），优先显式 `popularity_provenance`（存在但非法或错位即拒绝；仅键缺失的历史数据可用同一 `promotion` 日期元数据 fallback），Step 5 人工最票/自动 leader 仅作 `[判断]` context 且不抬高质量；LLM 只给相对重要度而非概率、胜率或建议，规则门与总分由程序控制；每个评分请求必须带 `--input-by`，逐次追加 `daily_review_factor_score_requests` 审计，cache hit 也记录但请求者不进入 cache key，旧 run diagnostics 保留首次请求信息；系统建议必须经人工 `accepted / overridden / undetermined` 确认，确认在原子事务内重建当前预填与第 1～6 步证据摘要，输入变化必须先重跑评分；确认后任何入口实际改写第 1～6 步会清除旧 `factor_decision` 及兼容镜像；评分、确认、回验只接受完整交易日历中的开放日，T+1 按来源快照与次日客观事实做四因子确定性比较；`factor-metrics` 优先采用人工决定引用的 canonical run，默认观察 20 个有效交易日；评分 run 与请求审计均追加写、显式 retry 建子 run，**全链路不生成、不更新 `TradeDraft` / `TradePlan`**）

## 涨跌广度与连续跌停

- 每日涨跌广度：`main.py post`同批共享日线/ST，采集证券宇宙/申万二级，统计收盘≥5%与≤-5%数量及有效样本占比；随既有盘后信封/daily_market落库。5/10/20开放日历史缺日不补0，正式复盘②与波段证据卡同源只读；无新增调度/业务表/计划写入。见 `docs/market-strength.md`。

2026-11-18 连续跌停个股数随既有20:00 `post` 自动采集：按严格SSE连续开放日，复用当日及只读历史跌停名单，非ST连续≥2日数量与ST已核验数量分开；缺日不跨越、未知不补0，天数下界不冒充精确起始日。`raw_data.consecutive_limit_down`随原盘后信封双写并在盘后摘要展示；来源范围内数量不代表全市场总数，ST/北交所覆盖未核验显式partial。无新调度/推送，不回写历史。见`docs/consecutive-limit-down.md`。

## 连板池与限定日期补采

2026-11-10 连板股票池趋势：既有20:00 post复用涨停名单及日线，统计当日收盘涨停、连续≥2板、剔ST/退市/B股的数量与日线成交额合计（亿元），写入`raw_data.consecutive_pool`并随原信封双写。正式复盘③自动重算近20开放日数量/金额两幅趋势，逐日名单与口径折叠；缺失断线不补零、数量与金额覆盖分开，历史仅只读可核验归档。不新增调度/推送/池/计划。见`docs/consecutive-pool.md`。

2026-11-10 用户授权开发完成后补采过去一个自然月连板池数据（2026-10-11至2026-11-10）：`scripts/project-python scripts/tools/consecutive_pool_backfill.py --start-date YYYY-MM-DD --end-date YYYY-MM-DD --input-by USER`，仅补`raw_data.consecutive_pool`并标准双写；完整SSE日历、备份原归档、保存来源/哈希/请求者回执，失败不覆盖，不推送。见`docs/consecutive-pool.md`。

## 昨日涨停、强势股与题材反馈

2026-11-01 昨日涨停股次日反馈：既有盘后任务新增 raw_data.strong_stock_feedback，严格上一开放日名单，复权高点触及/开收盘/收阴独立统计；行情与前高覆盖分开，缺源不补零。随原信封落库；正式复盘③情绪只读同日块，不改断板统计/评分/池/计划。见 docs/strong-stock-feedback.md。

2026-11-02 强势股反馈历史分组：来源日首板/连板与常规10/20/30cm独立分组，未知单列；只读完整SSE日历锁定近5/10/20日，complete/empty按股票日合并，缺日不凑窗、不补零。日报摘要与正式复盘20日明细/图表共享口径，历史不补采不补写。见 docs/strong-stock-feedback.md。

2026-11-03 课程证据三期：盘后同批保存当日题材启动证据；固定前日题材涨停样本计算次日反馈；趋势日报复用已有行情/因子展示单板回撤、低开、一价和MA穿线。正式复盘②/⑤来源重算，缺失不补0，不改变选股、池状态或计划。main保持既有90自然日日线窗口及在池对象复权取数，未入池候选若缺因子则独立降级，不为新卡新增请求。见 `docs/theme-launch.md` 与 `docs/limit-pullback-evidence.md`。

## 低价股统计、回填与必备趋势图

- `scripts/project-python scripts/main.py post --date YYYY-MM-DD` 的盘后主报告同批采集 `raw_data.low_price_effect`：按当日未复权收盘价 `<=10` 元定义低价股并拆 `<=5` 元 / `5～10` 元，剔除 ST/退市与沪深 B 股，统计等权涨跌中位/均值、上涨率、`>=5%`/`<=-5%` 尾部、真实涨跌停率、成交额占比与相对全市场中位差；全市场日线唯一/有效行≥4000/有效率≥98%及非空 ST 名单为硬门，辅助涨跌停/成交额缺口标 `partial`，硬源失败标 `source_failed` 且不得报成样本0；随现有工作日20:00 `today-post` 单一调度落 `post-market.yaml`/`daily_market.raw_data` 并渲染报告，不新增独立 launchd/业务表，不写计划层/关注池，不输出买卖建议；每日复盘 HTML 的④风格区由正式组装器只读同日块自动注入 `data-style-low-price-effect`，`partial/source_failed` 显式进 `ops` 且不补0

- `scripts/project-python scripts/main.py low-price-effect backfill --end-date YYYY-MM-DD --days N --input-by USER [--refetch] [--json]` / `low-price-effect trend ...` 是该指标的历史专用入口：精确使用本地开放日历，只补四个必要日期源并原子更新既有盘后信封、复用 `daily_market` 双写，默认生成 CSV/JSON/PNG；完整旧事实默认幂等跳过且刷新降级不覆盖，图表仅连接 `complete` 点；不触发持仓、关注池、监管派生或推送

2026-11-13 用户固定展示偏好：以后每份每日复盘 HTML 的④风格区，必须在低价股单日统计附近绘制并嵌入「低价股赚钱效应·近20个交易日趋势」，沿用2026-11-12图样：≤5元、>5且≤10元、全市场三组；上图为每日涨跌幅中位数（%），下图为每日上涨家数占比（%），分别标0%和50%参考线，三组颜色/线型保持一致。以报告事实日为截止，按已核验交易日历取最近20开放日，只读各事实日归档并核验日期、口径及样本；只连接完整有效点，缺失/失败断线并标覆盖，不补0、不插值、不用当前样本回填历史。明确每日按未复权收盘价重新分组，非固定组合或累计收益；保留来源与逐日样本可查，交付前核对图已嵌入、最新日期/数值与单日卡一致及中文标签可读。无足够历史时保留图位与缺口说明，不伪造趋势。此为Agent生成与交付固定要求，不宣称底层组装器已自动生成；不新增调度、推送或业务写入。

## 次新股与中字头

- `main.py post` 的既有交易日20:00盘后任务同步采集 `raw_data.ipo_effect`：上市1～365/183/90自然日的沪深北A股，剔ST/退市/B股及上市首日，另列一年内剔除上市前5开放日与仅沪深对照；等权涨跌均值/中位、上涨率、±5%尾部、开收盘表现及相对全市场中位差，完整次新成分/来源/缺口随 `post-market.yaml` 和 `daily_market` 信封保存。只读SSE完整日历、开放日且上海16:00后取数；行情唯一、有效行≥4000、有效率/宇宙覆盖≥98%、行情100%匹配身份，硬源失败 `source_failed`，部分缺口 `partial`，休市 `skipped`，不补0。不新增调度、业务表、关注池或计划层写入。

2026-11-04 中字头赚钱效应：既有20:00 post复用全市场行情和事实日名称快照，统计简称以“中”开头的非ST/退市/B股；强势前三与上涨容量前三作为[判断]核心观察，同值并列、缺源暂停排名。随原盘后信封保存并在正式复盘④来源重算展示；不自动写人工最票/关注池/计划、不新增调度或推送。见 `docs/zhong-prefix-effect.md`。
