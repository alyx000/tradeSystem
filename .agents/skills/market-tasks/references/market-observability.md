# 市场统计与联动观察

先按[市场任务](../SKILL.md)核对授权、事实日与发送范围。以下按子命令查阅，各节独立。

## CFM DRAM 公开报价监控（dram-price）

只读抓取 CFM 闪存市场公开的 DDR 颗粒报价页与首页 DRAM 综合指数；不登录、不绕过访问控制、不保存原始 HTML，也不批量复制历史数据。公开页注明 DDR 报价通常每周二 11:00（GMT+8）更新，法定节假日除外，因此自动化应在周二更新后低频运行，不做分钟级轮询。

```bash
scripts/project-python scripts/main.py dram-price run --dry-run --json   # 真实源预览，零写入零推送
scripts/project-python scripts/main.py dram-price run --json             # 建立/更新本地可信基线与 Markdown 报告
scripts/project-python scripts/main.py dram-price show --json             # 只读最近完整可信快照
```

- 结构化快照仅保存来源更新时间、抓取时间、DDR 品种价格字段和 DRAM 指数；可信快照位于 `data/runs/dram-price/latest.json`，报告位于 `data/reports/dram-price/YYYY-MM-DD.md`。每次完整报告同时生成且只生成一张 `YYYY-MM-DD-trend.png`，在同图的三个分区展示最近最多 12 期 DRAM 综合指数、DDR4 与 DDR5 公开报价；只读取 `complete` 历史快照，当前品种在历史缺失处断线，不补零、不插值。JSON 收据同时返回 `chart_path`、`artifact_status` 与 `artifact_error`。
- 首次完整运行建立基线；之后按产品 ID 比较价格、品种新增/删除及综合指数变化。无变化不推送，钉钉必须显式 `--push`。
- DDR 核心表不可达或字段漂移为 `source_failed`；指数缺失、单行解析失败或来源过旧为 `partial`。二者都不得推进可信基线，也不得解释为价格为零或品种为空。
- 本地图、报告或快照发布失败时 `event=artifact_failed`、退出码 5，返回结构化 JSON 失败收据并回滚已发布文件，不推进可信基线；`partial/source_failed` 不生成可信趋势图。
- 不写 SQLite、持仓、关注池、TradeDraft 或 TradePlan；报价与指数变化只作 `[事实]` 行业观察，不单独推出股票价格方向或买卖结论。

## 成交额板块集中度监控（volume-watch）

每交易日 21:00 自动跑（launchd `com.alyx.tradesystem.volume-watch`），也可手动：

```bash
scripts/project-python scripts/main.py volume-watch daily --input-by USER --date YYYY-MM-DD --dry-run
scripts/project-python scripts/main.py volume-watch daily --input-by USER --date YYYY-MM-DD --no-push --refetch
scripts/project-python scripts/main.py volume-watch trend --date YYYY-MM-DD --days 10
```

- `daily`：read-through 读 `daily_market.top_volume_stocks`（缺则重拉）→ 申万二级打标（三级降级：申万成分命中 → `stock_basic` 兜 name → 「未分类」）→ 聚合 → 落 `daily_volume_concentration` → 渲染（含 **Top20 个股明细表**：名称(代码)/申万二级行业/成交额/带符号涨跌，成交额降序）→ 钉钉。非交易日无数据自动跳过（不写库不推送）。
- `--refetch`：跳过 read-through，强制走 provider 重拉 top20。用于**回填历史**——库里 `top_volume_stocks` 可能是某次换算 fix（如 `/1e4`→`/1e5`）之前采集的陈旧值，read-through 命中即用会灌坏数据；`--refetch` 用当前（已修复）provider 代码重取。
- `trend`：只读最近 N 日（默认 30），输出板块轮动 / 头部量级环比 / 个股连续在榜；不采集、不落库、不推送。
- **报告结构 v2**（全事实层，守红线，钉钉手机端友好）：头部摘要(合计/占两市 + 涨跌分布红/绿/平+均值+最强弱) → CR3 行(环比 pp + 窗口分位 + 连升/连降) → 板块集中度(**列表非表格**——钉钉手机端不渲染 markdown 表格) → 📈 板块区间涨幅排名(成交额前50,5/10/20 日三档) → 🔥 板块热度趋势(各行业占 Top20 比重 vs 前期,🔴升温/🟢降温,A股红涨绿跌) → 💰 头部资金(量级 vs 近期均值放/缩量 + 新陈代谢核心/今日新进 + 今日新进资金流向行业) → 🔄 异动个股(今日新进带行业+涨跌 / 退出,替代逐只罗列 Top20) → 📌 连续在榜(streak≥2,Top8)。不足 2 交易日出兜底文案、不渲染跨日块。
- **📈 区间涨幅排名（成交额前50，独立于上方 Top20 集中度）—— 申万板块榜 + 同花顺题材榜双维度**：独立取**成交额前50**个股 → `get_stock_daily_range` 算 5/10/20 日区间涨幅(`(close[-1]/close[-1-N]-1)*100`，历史不足/末根非榜单日/NaN→None) → 出两份榜：
  - **申万板块榜**：按申万二级单标签分组，剔「未分类」，`build_sector_gain_ranking`。
  - **同花顺题材榜**：复用共享 `concept_tags.build_stock_concept_map`(`get_ths_member` 反查 + 容器概念≤300 过滤)给每票打 `concepts`，**多标签**(一票进它每个概念)、概念在 universe 内成员 ≥2 才出，`build_concept_gain_ranking`。
  - 两份均**组按组内涨幅最大个股降序、平手比次大**(向量字典序降序)，5/10/20 各一份独立榜。原始集(含 industry + concepts + gains)落 `daily_volume_concentration.gain_universe_json`(v34 增列 + ALTER 兜底；concepts 为 JSON 增键无新列)。题材取数健康状态另落 `source_json.gain_concept`：`complete` / `healthy_sparse` / `source_failed` / `fallback_preserved`；例如热概念 Top15 与成交额前50只有 4/50 交集但链路成功时是 `healthy_sparse`，不得写成“概念标签缺失”。纯函数被 Markdown 与 API 共用。健壮性：gains/概念取数失败各自 fail-closed(不拖垮主日报)，降级重跑按覆盖判据保留库内既有榜单不抹(coverage-aware 幂等)。全客观区间涨幅(属 [事实])，守红线不出价位目标/不给买卖建议。经只读 API `GET /api/market/sector-gain-ranking/{date}`(`rankings`+`concept_rankings`) 在八步复盘「2.板块」(`SectorGainRanking` 组件，申万/题材维度切换 + 三档周期 Tab)展示。慧博/同花顺概念依赖 `TUSHARE_TOKEN` 积分(`ths_member`)。
- 行业口径=**申万二级**（联动 `get_sector_rankings`）；「未分类」（次新等）不计入前3行业集中度，报告标 `industry_coverage`。
- 依赖 env：`TUSHARE_TOKEN`（`scripts/.env`，`index_member_all` 需积分）、`DINGTALK_WEBHOOK_TOKEN/SECRET`（`~/.config/tradeSystem.env`，daily 推送）。

## 前复权历史新高统计（new-high）

生产入口随 `main.py post` / `cmd_post` 在工作日 20:00 执行，复用 `today-post` 单一调度，不挂独立 launchd、不进 APScheduler，也不自动推送。任务统计 A 股全市场创前复权历史新高个股数，按申万二级行业分组；生产入口只写历史水位表 `stock_adjusted_high_watermark`、每日快照表 `daily_new_high_stats`，以及仓库根 `data/reports/new-high/` 的目标日 MD/JSON。报告每个行业默认只展示 Top10，完整明细保留在 SQLite/JSON，方便后续 CLI/API/Web 读取。

```bash
scripts/project-python scripts/main.py new-high daily --date YYYY-MM-DD --dry-run
scripts/project-python scripts/main.py new-high trend --date YYYY-MM-DD --days 30 --json
```

- **口径**：当日 `high * adj_factor` 严格大于该股票截至昨日历史最大 `high * adj_factor`，计为创前复权历史新高；首日新股/首次出现股票只初始化水位，不计新高。
- **回填用途**：`backfill` 不是为了推送历史报告，而是为了先建立“截至昨日”的历史前复权高点基准；空库直接跑持久化 `daily` 会返回 `baseline_missing`，`--dry-run` 也只会在内存中把首次出现股票视为初始化，均不能宣称完整全历史口径。
- **生产门禁与补缺**：仅当 schema 完整、`daily_new_high_stats` 与 `stock_adjusted_high_watermark` 的尾日基线都存在且相等，并且基线尾日后至目标日的每个自然日都在完整 `trade_calendar` 中时才运行；按开放日升序补缺。申万行业源必须成功且非空；每个候选日必须同时满足：行情/复权代码无重复、有效行情与复权 join 100%、有效行情数≥4000、行情唯一代码/复权宇宙覆盖率≥95%、行情代码/申万二级覆盖率≥99%、相邻 canonical 日市场数比率在 98%～102%；否则返回 `source_failed` 或 `coverage_failed`，两表均不推进。
- **事务、不可变与续跑**：canonical 日只允许追加，已有日期直接 `already_complete`；每个交易日的两表写入处于同一事务，`BEGIN IMMEDIATE` 后二次查重并复核 stats/watermark 尾日 CAS。采集期间尾日变化则不写、重新规划下一开放日；成功前缀保留，失败日停止，下一次从失败日续跑。watermark 另有 `last_seen_date` 不回退的防御门。
- **报告与隔离**：生产成功仅写目标日 MD/JSON，不自动推钉钉；两份内容先完成序列化，再各自通过同目录临时文件 + 原子替换落盘。`already_complete` 保留与 canonical 记录一致的有效文件，自动修复缺失、空白、非法 JSON、日期/计数错位或正文不一致的文件。new-high 失败日志保留成功前缀、失败日、失败源与错误摘要，且不影响 `cmd_post` 主流程及后续 margin 任务。
- **手工运行语义**：持久化 `daily` 复用与生产相同的连续补缺协调器，不允许跨开放日跳写；`backfill` 强制刷新范围内各年份交易日历以修复已有年份缺口，休市日不调用行情源，已有 canonical 日期只跳过，新后缀按开放日升序追加；若请求范围跳过当前尾日后的任一开放日则 `historical_gap` 且不写入，开放日来源失败也立即停止。当前 schema 没有逐日全量水位快照，因此不支持用当前/未来水位原地重算历史日；任意历史更正必须从目标日前可信 checkpoint 重建整个后缀。`daily` 默认落库并写 `data/reports/new-high/YYYY-MM-DD.{md,json}`，显式 `--push` 才推钉钉，`--dry-run` 不落库、不落报告、不推送；`trend` 只读，`backfill` 永不推送。
- **守红线**：全 [事实] 统计，不出价位目标、不做买卖建议、不写交易计划层、不入关注池。
- **依赖 env**：`TUSHARE_TOKEN`（全市场 `daily` + `adj_factor` + 申万行业映射）；钉钉 env 仅在显式 `--push` 时需要。

## 历史天量双口径采集与钉钉报告（volume-record）

```bash
scripts/project-python scripts/main.py volume-record daily --date YYYY-MM-DD --input-by USER --metric both --dry-run --json
```

- 默认随既有交易日20:00 `main.py post` 同批运行，失败隔离，无新增调度。`volume-record daily --date YYYY-MM-DD --input-by USER [--metric both|volume|amount] [--no-push] [--dry-run] [--json]` 默认双口径采集、先归档再推钉钉；`--no-push`只落本地，`--dry-run`不落盘不推送，`--codes`抽样仅dry-run。用户明确启用的是本报告，不改变其它报告的推送偏好。
- 沪深北A股剔ST/退市/B股与上市首日；成交量（手）、成交额（千元，直接取amount）分别严格超过上市以来此前最高值，持平不计；原始量额不复权，分别输出名单/原纪录日期和值/倍数/缺口，另列已核验双创交集。历史目标以当日身份为准，不以未来退市简称回删；行业/名称为采集时快照。
- 只读完整SSE当月日历，开放日且上海16:00后取数；行情身份唯一/日期一致，数量≥4000、覆盖≥98%。两口径独立校验，缺数不相互污染。近期最多60开放日的同口径较高或持平事实仅能排除，剩余仍需上市以来全历史认证；反例逐票归档，缺源回原认证路径。
- 历史日线按5000自然日分段，首日覆盖上市；完全相同重复行折叠并审计，冲突失败。完成月按日/月总量对账：固定Tushare镜像monthly为股/元，daily为手/千元，分别除100/1000，容忍最多1手/1千元舍入差；单位不符失败。整月缺口不能凭空证明停牌，当月缺日必须有全天停牌证明。
- 成交量保留`data/reports/volume-record/YYYY-MM-DD.json/.md`及baseline；成交额在`amount/`，默认总报告在`dual/`。基线目录/版本/最高值字段分离，SHA校验；认证前缀与补齐后缀共同证明完整历史，追溯修订需独立重建。partial/source_failed保留缺口，不补0；降级不抹旧命中、另存attempt；Markdown先写，JSON最后作为完成收据，归档失败不报完成。
- `volume-record push --date YYYY-MM-DD --input-by USER [--metric both|volume|amount] [--json]`只推已归档报告、不重采；核验日期/版本/SHA及complete或partial状态。自动推送核对本次采集SHA，归档失败/降级保护旧报告/skipped不发送旧结果。
- 钉钉仅列完整命中名单、当日量额（万手/亿元）、原纪录倍数和双创名单；部分完成仅一句提示，不逐股推缺口/程序错误/覆盖统计。完整原纪录日期、来源与诊断保留本地。超长消息分片不截断名单；成功回执在`dingtalk/`，相同内容去重、失败续推跳过成功片；初始化/发送必须确认成功，不输出凭据。
- `daily --json`分开输出`collection`与`delivery`；partial/source_failed或推送失败非零退出。不写业务SQLite、关注池、持仓、认知或计划层。
- 验证：`scripts/project-python -m pytest scripts/tests/test_volume_record.py scripts/tests/test_volume_record_notification.py scripts/tests/test_non_trading_day.py scripts/tests/test_cli_smoke.py -q`、`make check-scripts`、`make commands-check`。

## 板块相关性监控（sector-correlation）

- 同日同值涨跌幅重复行折叠且审计计数；同日冲突序列剔除并展示 partial 缺口。`daily --no-push --input-by USER` 落库并打印、不推送，`--dry-run` 不落库不推送；请求者写入快照 meta。

工作日 21:15 随 `market-indicators` 运行，定时和手动补采都关闭本报告钉钉。手工补采用 `sector-correlation daily --date YYYY-MM-DD --no-push --input-by USER`。

```bash
scripts/project-python scripts/main.py sector-correlation daily --date 2026-05-29 --dry-run   # 预览,不落库不推送
scripts/project-python scripts/main.py sector-correlation matrix --date 2026-05-29            # 打印完整矩阵(不推送)
scripts/project-python scripts/main.py sector-correlation trend --date 2026-05-29 --days 20   # 只读漂移趋势
```

- **数据源 Tushare 主源**（镜像 `tushare.xyz`，区间拉取）：指数 `index_daily`(`pct_chg`)、申万二级 `sw_daily`(`pct_change`/`amount`)、同花顺概念 `ths_daily`(`pct_change`/`turnover_rate`，**无成交额列**)。akshare/eastmoney 降为 fallback（实测当前不通）。
- **多日活跃选板块（固定配额）**：行业按**多日平均成交额** Top-`--top-industries`(默认15)、概念按**多日平均换手率** Top-`--top-concepts`(默认10)，各排各的；逐日快照取近 `--activity-days`(默认10) 天。概念名撞行业名自动加 `(概念)` 后缀防丢数据。
- **多窗 5/20/60**：原始日涨跌幅 Pearson（联动）+ **剔除上证后的残差超额相关**（真跷跷板，逆向以此为准）+ 板块对 4 指数（上证/创业板/沪深300/科创50）的相关与 β。日报头条出**近5日联动榜**（短期共振）+ **结构联动榜 60 日**；反向榜双窗对照取 **5日/60日**（两窗都显著=稳定跷跷板，仅 5 日显著=近期偶然，5 个点相关噪声大需结合 60 日）。20 日窗仍入库 / matrix。
- 行业口径=申万二级（同 volume-watch）；概念=同花顺，名撞行业时自动加 `(概念)` 后缀防丢数据。
- `daily`：采集→落 `sector_correlation_daily`（一天一行 JSON 列）→ 渲染，现行任务不推送；`matrix`：读当天(缓存命中纯只读免初始化 Tushare，`--refetch` 强制现算)打印完整矩阵不推送；`trend`：只读最近 N 日漂移。无指数/有效板块<5/各窗有效列<5 → 跳过(不落库不推送)。
- **守红线**：报告标注"相关为同期统计共现，非因果、非买卖建议"；窗口/样本天数显式展示。
- 依赖 env 同 volume-watch（`TUSHARE_TOKEN` + 钉钉）。详见 [`sector-projection-analysis`](../../sector-projection-analysis/SKILL.md) 的定性推演可调取本定量证据。

## 板块拥挤度每日采集（sector-crowding）

每交易日 21:30 自动跑（launchd `com.alyx.tradesystem.market-indicators`，错开 volume-watch 21:00 / sector-correlation 21:15），**默认不推送**（复盘时 `report` 查看；多 agent 复盘路2 固定引用 `report` 输出作 `sector_crowding_snapshot` 素材，见 [multi-agent-review](../../daily-review/references/multi-agent-review.md)），也可手动：

```bash
scripts/project-python scripts/main.py sector-crowding daily --date YYYY-MM-DD --dry-run
scripts/project-python scripts/main.py sector-crowding report --date YYYY-MM-DD
scripts/project-python scripts/main.py sector-crowding trend --sector 801080.SI --days 60
```

- **每日板块趋势标签（申万二级）**：复用 `sector_crowding_daily` 的 `close/amount_billion` 历史事实，按目标日读取时现算，不新增表、不把派生值写回快照：
  - `半年线上`：当日板块指数收盘严格高于 `MA144`（最近 144 个交易快照收盘均值），属 `[事实]`；不足 144 个完整交易快照或窗口内缺收盘时为 `null/数据不足`。
  - `年线上`：当日板块指数收盘严格高于 `MA233`（最近 233 个交易快照收盘均值），属 `[事实]`；不足 233 个完整交易快照或窗口内缺收盘时为 `null/数据不足`。
  - `近期价量共振`：最近 10 个交易快照日内，至少有一天板块指数收盘与成交额**同日**严格突破各自此前 20 个交易快照日高点，属 `[判断]`；响应保留最近共振日及两组突破值作为 `[事实]` 证据。最近窗口不能完整评估且没有已确认事件时为 `null/数据不足`，不得伪装成 `false`。
  - 当日采集以 `index_classify.is_pub` + 单码目标日前后行情构造目标日申万 L2 as-of 宇宙：当前发布码缺失、或历史有效期内缺失均 fail-closed；尚未生效/已经退出的合法空窗不误报，也不把 `is_pub=0` 的退役码当成当前应到码。分类表须经双读集合一致及已验证基线（SW2021 L2 总码≥134、当前发布码≥120）门禁，稳定部分返回也不落库。完整快照把可信 `l2_expected_codes`、catalog 数量与 `l2_universe_basis` 随元数据保存。读取时优先使用目标日可信 as-of 宇宙，允许合法新增、退出和换码；仅遗留/手工快照无元数据或元数据与实际覆盖不一致时才继承最近可信宇宙，若窗口内全程无可信元数据则按历史观察并集保守兜底，防连续部分返回逐日缩小清单。部分缺失返回 `available:true/status:partial`；目标日 L2 全缺返回 `available:false/status:missing_l2`，但仍保留预期板块清单的审计项；所有缺失项三类标签均为 `null`，不得以缩小后的清单伪装 `success`。
  - 历史代码有效期按 `sw_daily` 首末可观察行情边界推断；`index_classify` 不提供生效/退出日期，因此“真实首个有效日恰好缺数”与“尚未生效”、“真实最后有效日恰好缺数”与“已经退出”在事实源上不可区分。系统会重试空响应并记录 `l2_universe_basis`，但不把这个推断边界包装成独立官方生效日期。
  - 报告只列命中板块并给汇总（部分覆盖时显式告警）；完整 L2 清单经只读 API `GET /api/market/sector-labels/{date}` 在八步复盘「2.板块」展示，支持全部 / 半年线上 / 年线上 / 近期共振 / 年线+共振筛选。该端点使用 SQLite `mode=ro` 专用连接，请求期不执行迁移；无目标日快照返回 `available:false`，不触发采集或写入。

- **三部分口径**（认知来源：卞老师「拥挤度三维度」框架；采集/落库=申万 L1 全量 + L2 全量，报告 L2 只展示 TOP10，L1/L2 严格按 level 隔离不混排双计）：

| 部分 | 口径 | 输出 |
|---|---|---|
| 交易拥挤度 | `行业当日成交额 ÷ 全市场总成交额`（全市场总额缺失/异常时 share 置空 + meta 标 `missing_data`，不落假值） | 占比% + 行业自身历史分位 + 绝对参考线 |
| 斜率拥挤度 | 5/20/60 日累计涨幅（close 序列，末根 close 日期必须等于目标交易日，否则该窗口置空）+ 自身历史分位 | 三窗口涨幅+分位；20 日分位 ≥90% 标「高斜率」 |
| 资金流代理 | 行业主力资金流连续净流入 + ETF 份额 5 日变化 + 两融余额变化 | **每行强制标注「非公募持仓真值」，不参与双高评分**；ETF 份额单次跳变超存量 30%（疑拆分）标「勿直读」 |

  持仓拥挤度的公募季报**真值**属 v2 独立任务，v1 只有上表第三行的代理信号。

- **与 volume-watch 的口径边界（防混用）**——两任务都涉及「成交额集中」，命名严格区分：

| 任务 | 口径 | 报告命名 |
|---|---|---|
| `volume-watch` | 成交额 Top20 个股按申万二级聚合，share = 占 Top20 内部比重 | 「Top20 主线集中度」 |
| `sector-crowding` | 申万行业指数成交额 ÷ 全市场总成交额 | 「全行业交易拥挤度」 |

- **派生指标不落库、读取时现算**：`sector_crowding_daily` 一天一行 JSON 快照只存原始事实（close/amount/share_pct）；历史分位、双高清单及每日板块趋势标签一律在读取时从自身历史序列滚动计算——避免回填/修正历史后已落库的派生值过期。
- **绝对参考线**：交易拥挤度 ≥30% 提示、≥40% 历史极值区（2020-21 白酒 ~42%，本轮电子/TMT 到过 47%）。
- **运行语义**：`daily` 默认落库不推送，`--push` 才推钉钉，`--dry-run` 仅打印（不落库不推送，豁免非交易日守卫）；非交易日守卫 + 采集结果日期一致性校验；`report` / `trend` 只读。
- **回填 fail-closed**：`backfill` 用经自然日完整性校验的上交所 `trade_cal` 开放日作独立脊柱；任一行业码失败、响应错码/越界/落在非开放日、**可判定有效期内**整段空返回，或首端/内部/末端缺交易快照日均整体中止不落库，因而全体 L2 同日缺失也不能随行情日期并集一起漏检。区间前后行情探针结合 `is_pub` 识别尚未生效与已经退出的合法空窗（空响应须连续 3 次稳定，重跑即重试，UPSERT 幂等）。每个历史日把按上述可观察边界得到的 L2 保存为 as-of 宇宙；单片返回恰 2000 行视为镜像静默截断直接报错；两阶段流程（按码分片采集→内存按日期聚合→整日一次性 UPSERT）防同日互相覆盖；默认 2019-01-01 起（覆盖白酒极值基准）。
- **守红线**：事实呈现 + `[判断]` 标注，不出价位、不给买卖建议、不写计划层、不入关注池。调度唯一入口为 `market-indicators`（工作日 21:30），不进 `main.py schedule`/APScheduler。
- 依赖 env：`TUSHARE_TOKEN`（`sw_daily` 等）；钉钉凭据仅显式 `--push` 时需要。

## 两融余额与指数联动性（margin-index-correlation）

**随 `main.py post` 盘后采集一并执行**（折进 `cmd_post` 末尾，由 `today-post` launchd 工作日 20:00 触发；不单独挂 launchd、不进 schedule/APScheduler）。注意：两融由交易所盘后发布、20:00 多未发全 → `get_margin_series` 回退到 T-1 完整日，报告标注「两融为 T-1」（联动按 5/20/60 窗，差一天影响极小）。失败隔离不影响主盘后流程。也可手动：

现行盘后和手工补采均不推钉钉。

```bash
# 人工补跑示例。此命令仍会持久化且不支持 --input-by，Agent 不执行。原调度不变。
scripts/project-python scripts/main.py margin-index-correlation daily --date YYYY-MM-DD --no-push
scripts/project-python scripts/main.py margin-index-correlation signals --date YYYY-MM-DD --days 30 --json
```

- **数据源**：`get_margin_series(start,end)` 取两融**区间序列**——Tushare `pro.margin` 主源（沪深北三市合计+分项，复用 `get_margin_data` 完整性逻辑只保留应到交易所齐全的完整日）/ akshare 交易所官网降级（仅沪深，无北交所，新到旧迭代封顶 `max_days` 防 Tushare 宕机时上百次串行请求）；指数复用 sector 的 `fetch_index_series`（`index_daily` 的 `pct_chg`）。
- **核心口径（锁死）**：两融余额是**水位**，必须先 `margin_returns` 转**日变化率(%)** 再与指数 `pct_chg` 同口径做 Pearson——漏做 pct_change 直接拿绝对余额算相关=伪高相关。
- **四维**：① **背离预警**（头条）：近 5/20 日**复利累计**口径，指数涨两融降 / 指数跌两融升；以**指数交易日脊柱锁窗**，两融缺窗内交易日标「日期缺口」不评估（防稀疏日当连续日伪造预警）。② **余额水位+趋势**：绝对值/日环比/近20日分位/连增连降/偏离MA20。③ **领先/滞后**：lagged corr，`lag>0`=两融滞后指数、`lag<0`=两融领先。④ **同步相关**：5/20/60 窗 Pearson（复用 sector `align_panel`/`raw_correlation`）。
- **对照**：total两融 × 多宽基（上证/创业板/沪深300/科创50）+ 沪市两融 × 上证 + 深市两融 × 深成（满足「上证为主 + 多宽基 + 沪深各自对照」）。
- `daily`：采集→落 `margin_index_correlation_daily`（一天一行 JSON 列）→渲染，使用 `--no-push`[落库+打印]/`--dry-run`[内存不落不推]；**非交易日守卫仅 persist 时生效**（dry-run 豁免）。两融盘后发布滞后时取最近完整日，`meta.stale` 标记 + 报告提示「两融为 T-1」。
- **守红线**：全标 `[判断]`，不出价位、不给买卖建议、不写计划层；脚注声明不构成投资建议。
- **复盘网站**：经只读 API `GET /api/market/margin-index-correlation/{date}`（`web_payload.build_daily_payload` 读 `margin_index_correlation_daily`，无记录 `available:false`）在八步复盘「1.大盘」`MarginIndexCorrelation.tsx` 组件渲染四维（背离头条 + 余额水位表 + 领先滞后 + 同步相关多窗表，stale 时提示两融为 T-1）。
- 同一接口的 `balance_history` 按请求快照的真实日和市场范围展示近 60 个 SSE 开放日。缺数据或口径不同时断线，真实日不合法或晚于请求日时整个快照不可用。现有归档可能含事后补录。
- 依赖 env 同 volume-watch（`TUSHARE_TOKEN` + 钉钉）。

## 大盘择时观察（market-timing）

复盘页通过 `GET /api/market/timing/{date}` 只读现有快照。`risk_panel` 分列杠杆背离、同步确认和上证周线环境，量能只作参考。两融与上证分别使用最近六个连续开放日，两融最多滞后两个开放日。先核对实际日期、口径和缺口。来源失败或不连续时相关项目待核验。该观察不参与打分、调度或发送。

用于 6 指数斐波那契时间周期、**日线**底分型生命周期、**周/月均线状态与事件**及市场级客观上下文的只读观察；所有结论标为 `[判断]`，不预判方向、不出价位、不给买卖建议。这里不采集 60 分钟 K 线，不能替代老师盘中所说的 60 分钟底分型。

`market-timing daily` 默认六指数中的微盘股改用通达信 `880823.TDX`，`avg_price` 仍为通达信880003。最近800根日线支持当前740自然日回看，历史中证2000不重新命名。

```bash
scripts/project-python scripts/main.py market-timing daily --date YYYY-MM-DD --dry-run
scripts/project-python scripts/main.py market-timing signals --date YYYY-MM-DD --index 000001.SH --limit 30 --json
```

- `daily` 三档：裸命令=落库+推送；`--no-push`=落库+打印；`--dry-run`=内存计算、不落库不推送。
- 手工 pivot 必须同时给 `--pivot-index` 与 `--pivot-date`；未知指数、非法日期或日期不在窗口时 fail-fast。
- 时间周期从双向 swing 拐点起算，命中 `5/8/13/21/34/55/89`；多指数同日命中只增强“共振”观察，不推断方向。
- 日线底分型从 bars 无状态推导，生命周期固定为 `none/forming/confirmed/invalid`，避免漏跑造成状态漂移。右沿 K 自身若满足放量中阳、MA5 拐头并收盘突破左侧 K 高点，可在三 K 结构完成当日确认；若当日未确认，后续日须收盘突破左右两侧 K 的较高点。当日及前 5 日成交量任一缺失时确认 fail-closed。
- 信号落 `market_timing_signal`；同日同指数重跑刷新。`signals` 支持 `--date`、`--index`、`--limit` 与 `--json`。工作日与周日 21:40 随 `market-indicators` 运行，固定 `--no-push`，不进入 `schedule` / APScheduler。
- 指数范围：上证、深成、创业板、科创50、通达信微盘股880823与平均股价；报告同时呈现成交额近20日地量分位、跌停家数和涨跌家数。
- 通达信专路：日线 `880823.TDX`（微盘股）/`avg_price`（平均股价）固定调用 tdx，要求完整800根有效且日期唯一的日线并覆盖请求窗口起点，再按日期截取；浅历史节点继续尝试下一节点，全部不足返回 `insufficient_depth`；节点按目标代码有效K线选择，失败不换指数、不补零。历史中证2000保留原名与代码；不重写归档。微盘股日线成交量仅作同源相对比较，绝对单位未核实。
- **周/月均线状态（课程第一课方向判断体系）**：出处老师《交易系统》课程第一课。逐指数给出「收盘 vs 5 周线 / 5 月线的位置」与「5 周线 / 5 月线方向」，并检测当日新触发的事件：
  - `站上5周线`（带放量 qualifier：当日量 ≥ 前 5 日均量 × `FRACTAL_VOLUME_RATIO`，与底分型确认同口径）
  - `跌破5周线（第一次警戒）`
  - `5周线拐头向下且收于线下（第二次警戒）`——课程原框架的两阶段序列，实测 2026-07-13 科创50 先触发第一次、7-20 再触发第二次
  - `月线阴线打穿5/10/20月线`——当月阴线且开盘在三线之上、收盘打穿三线全部
  - 周线 / 月线**反包 K 线**（阴包阳 / 阳包阴，实体反包口径）
  - **口径要点**：① 周/月聚合**含当前未完成期**（同看盘软件；与 `value-watch` 的「只认完成周」相反——那边为事件账本去重，这边为盘后逐日即时观察）；② 方向 = 含当前期的均线值 vs 截至上一完成期的均线值；③ 事件 = 今日视角 vs 昨日视角的条件翻转，**同条件持续为真不重复报**；④ 全部无状态从 bars 推导（`MA_STATE_LOOKBACK_DAYS` = 740 自然日，供 20 月均线及其方向判定），历史不足的字段落 `None` 不硬算；⑤ 落 `market_timing_signal.ma_state_json` / `ma_events_json`（老库经版本无关兜底 ALTER 补列）。
  - **守红线**：报告显式声明「不构成买卖建议」。2026-07-25 用户裁定**删除「不给仓位建议」红线**，课程的仓位档位语义（五成以下 / 七成 / 动态满仓）不再被禁止输出；但当前实现**只呈现结构状态与事件**，尚未实现「结构状态 → 档位」的映射，需要时另行实现。

## 价值投资条件监控（value-watch）

原有规则来自 `teacher_notes#391`（鞠磊价值投资年课），红利低波指数参考 `teacher_notes#1620`（边风炜 2026-12-21 复盘）。工作日 21:45 晚间选股分时调度 `com.alyx.tradesystem.evening-scans` 的 `value-watch` 时段（接 market-timing 21:40 之后），不进 `schedule`/APScheduler。

```bash
scripts/project-python scripts/main.py value-watch daily --date YYYY-MM-DD --dry-run
scripts/project-python scripts/main.py value-watch report --date YYYY-MM-DD
```

- **三层口径**：
  - ① **红利买入触发**：银行指数 `801780.SI`（10/15% 两档）与长江电力 `600900.SH`（仅 10% 档）自 120 交易日滚动高点的回撤 episode——进入须回撤 ≥ 档位；退出须**两道门同时成立**：回撤 < 档位-2pp（迟滞挡贴线抖动）**且**滚动高点已刷新（`basis_date` ≠ 进入时的 `entry_basis_date`，挡「分母锁死时反弹让读数变浅但这轮回撤未结束」）。两门正交：迟滞治抖动、基准刷新治假修复。实证（v2，2026-07-25）：银行指数 2025-11-11 判离开、22 个交易日后 2025-12-10 又进入，中间最浅仅 7.14%、基准全程锁在 2025-07-10——同一轮回撤被拆成两个 episode；加门后 5 年 12→8 次、≤45 天的再进入 6→3 次。门有界不会让 episode 永挂：`entry_basis_date` 最多在窗口内停留 `BASIS_WINDOW` 个交易日，滚出后基准必然换人。
  - **红利低波**：中证红利低波动100（930955）和标普中国A股大盘红利低波50（SPCLLHCP）仅设 10% 档，复用上述 120 个开放日最高收盘、双条件解除和原钉钉账本。2026-06-30 为固定起点，2026-12-22 首个完整窗口，预热期不触发。中证取官网价格指数。标普取 Yahoo Finance 人民币指数收盘并在原快照保留序列，初始历史及漏跑日取 Balanced Portfolio 价格指数序列，回撤标为参考。缺日历、缺点位、陈旧或冲突只降级对应指数，不替换为 ETF。
  - ② **卖出阶梯**：active 持仓 ∩ 四大行（工/建/农/中）+ 长电，按 `entry_price` 计算**价格涨幅**（raw close，未含分红），10/15/20% 各档首触与 20 档后回落事件；事件身份键 `canonical:entry_date:holding_id`。
  - ③ **稀缺价值**：片仔癀 `600436.SH` 周线 MA5/10/20 粘合 ≤3% **且 MA5 高于上一完成周**（「粘合再向上」，仅约束 MA5）+ 周 MACD(12/26/9) 上零轴**同周成立**；signaled 后连续 2 个完成周不满足才失效（去抖）。
- **运行语义**：落 `value_watch_daily` 快照（一天一行，同日重跑 UPSERT）；**事件账本 `sent_events` 去重**——同一事件键只推一次，enter 类补推需当前仍成立、exit 类迟到必补；**strict 日历闸门**——目标日 = 最新已收盘交易日才推送，日历 blocked 时一律不推（落库照常）；**陈旧守卫** `stale_source`——源数据停在上一交易日时该标的本日不评估（与 `source_failed` 分开呈现）；单标的失败隔离不中断整批；非交易日守卫（`--dry-run` 豁免）。三档 = 裸 `daily`[落库+推] / `--no-push`[落库+打印候选] / `--dry-run`[全内存不落库不推送不写账本]；历史 `--date` 落库但绝不推；`report` 只读已落库快照。
- **调度**：工作日 21:45 晚间选股分时调度 `com.alyx.tradesystem.evening-scans` 的 `value-watch` 时段（接 market-timing 21:40 之后），不进 `schedule`/APScheduler；错过可接受——次日运行按事件账本自动补齐。
- **事件键版本按族独立**（`config.KEY_VERSIONS`：`drawdown`/`ladder`/`scarcity`）：改一族口径只 bump 该族，另两族键逐字不变，历史 `sent_events` 账本继续压住它们。全局单一版本会让未改口径族被重推（ladder enter 永久 active、scarcity signal 在 signaled 期 active）。`LOGIC_VERSION` 另计，只标快照 payload 版本、不进事件键。
- **守红线**：数字标 `[事实]`、解读标 `[判断]` 分别注明对应老师来源；非操作指令、不构成投资建议、不写计划层、不入关注池。
- 依赖 env：`TUSHARE_TOKEN`（`pro.sw_daily` 直连）+ 钉钉凭据 `DINGTALK_WEBHOOK_TOKEN/SECRET`（推送时）。
