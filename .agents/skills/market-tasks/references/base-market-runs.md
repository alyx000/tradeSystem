# 盘前、盘后与归档

先按[市场任务](../SKILL.md)核对授权、事实日与发送范围。以下按子命令查阅，各节独立。

## 看板与信封

```bash
make market-open DATE=YYYY-MM-DD
make market-json DATE=YYYY-MM-DD
make market-envelope DATE=YYYY-MM-DD
```

查看归档先核对日期与 `raw_data`。缺项先查原始批次、接口回执和来源状态，不直接重跑。

## 盘前盘后执行与副作用

| 任务 | 标准入口 | 核验重点 |
| --- | --- | --- |
| 07:00 盘前简报 | `pre --date YYYY-MM-DD` | 保留采集归档，关闭该报告钉钉。08:00 `morning-brief` 另见[资讯](ingestion-and-feeds.md)。 |
| 20:00 盘后批次 | `post --date YYYY-MM-DD` | 连带晚间任务、行情、派生与双写。核对报告、信封、数据库和专项回执。主报告禁推不等于所有独立子任务禁推。 |
| 晚间任务 | `evening` | 核对涨停溢价原交易日和观察日、关注池行情、核心到价提醒。不要在同批重复触发。 |
| 关注池日报 | `watchlist` | 独立入口可能发送，禁止借此恢复已暂停的报告或观察池异动。 |
| 手工导出 | `obsidian` | 仅明确要求时使用，盘后及晚间自动导出已停用。 |

`make today-open`、`make today-close`、`make today-pre`、`make today-post` 先核对 Makefile 实际日期和调用链。手工补跑前确认覆盖影响、并发及所有下游发送，不把整批命令用于单项修复。核对[定时任务](../../../../deploy/launchd/README.md)和已安装入口，不与旧 `schedule` 重复运行。

全市场公告已停采。持仓与关注股仍按代码查询，逐证券两融按当日和上一开放日披露分别核验。技术课采样和盘后核对见[盘中监控](intraday-monitor.md)。

盘后用 `make ingest-health` 查看状态，按事实日查证。默认接口受限补采只走 [ingest-inspector](../../ingest-inspector/SKILL.md)。`cmd_post` 主报告、`cmd_evening` 溢价回填和关注池日报仅排除钉钉，严重异动反馈含失败报告均关闭推送。

Top20 次日反馈已并入 `main.py post` 的 20:00 盘后同批流程，复用 registry、严格日历和收盘闸门，只采当日并重画 20 日趋势（失败隔离）；旧独立自动化已停用，20:40 盘后采集校验任务保留；手工补历史用 `scripts/project-python scripts/tools/top20_feedback.py`（共用编排 `services/top20_feedback_report.py`）。

## 跨资产盘后快照

`main.py post` 在工作日 20:00 的主采集阶段同步抓取全球权益（美股三指数、日经、韩国综指）、中国风险映射（金龙代理、A50）、黄金/原油/铜、VIX 与中美债券收益率，并与人民币在岸即期、USD/CNY 1Y C-Swap 一起写入 `daily/<T>/post-market.yaml.raw_data`。这是多 Agent 复盘自 2026-07-27 起的默认跨资产来源；盘前同类取数只服务早间简报和旧归档兼容。

来源日期语义保持严格分离：A50、黄金、原油、铜优先读取不晚于目标日的日期化日线并保存真实 `as_of`，避免北京时间晚间把下一期货交易日快照并入当日复盘；A50 先取东财期货日期化日线并做有限重试，失败后仅在盘后目标日场景取 Tushare `index_global/XIN9` 且明确标注为 `index_proxy` 的富时中国 A50 指数日期化代理（不得冒充期指），商品在东财失败时再取新浪日期化日线；日期化历史源均失败才降级实时快照，仅保存 `_fetched_at` 并按 `fetch-only` 使用，禁止把目标日或抓取日冒充市场交易日。单个外部源失败只在对应块写 `source_failed`，不阻断 A 股盘后主链。

同批追加独立的 `raw_data.cross_asset_quotes`。新浪布伦特原油 CFD、美元指数 DXY、现货黄金 XAU/USD 参考报价分别保留源代码、北京时间及抓取时间，并随原盘后信封写入 YAML 与 `daily_market`。北京时间 20:00 起取数，只接受目标日且抓取前 30 分钟内的报价，逐项记录缺口。原 WTI、COMEX 黄金仍走各自的商品期货链路。

## 次新股赚钱效应盘后统计

`main.py post` 复用已启用的交易日20:00盘后调度，在 `post-market.yaml.raw_data.ipo_effect` 与既有 `daily_market` 保存统计、完整次新成分和来源收据，盘后 Markdown 展示同日统计。不新增独立任务、业务表或计划/关注池写入。

- 上市日龄按目标日减上市日的自然日差计算，分1～365天、1～183天、1～90天，均含边界；沪深北A股剔除ST/退市/B股和上市首日，各组嵌套不能相加。另列一年内剔除上市前5个开放日、一年内仅沪深两组。
- 统计等权涨跌均值/中位、上涨率、≥5%与≤-5%占比、开盘至收盘表现及中位相对全市场差（pp）。开收盘统计不代表可实现交易收益，不自动输出强弱评级或买卖建议。
- `get_market_daily_quotes` + `get_stock_universe_as_of` + 本批完整 `get_stock_st` 为事实来源；日历只读SSE且最近21自然日完整、目标日为开放日、上海当日16:00后才取数；非交易日/未收盘为 `skipped`，日历未知失败关闭。
- 全市场有效日线≥4000、有效率及目标日宇宙行情覆盖≥98%，代码唯一且行情100%匹配证券身份，日线日期必须精确匹配。身份/上市日期/ST硬源失败=`source_failed`；部分行情/开盘价缺口=`partial`，逐组保存应有/有效样本及缺失代码，停牌未确认不当作空集，不补0。
- 仅增加未来标准盘后采集；不直接改写历史归档，不用当前证券简称声称已恢复历史简称快照。

## 低价股赚钱效应盘后统计

`main.py post` 随工作日 20:00 的标准盘后任务，同批计算并保存 `post-market.yaml.raw_data.low_price_effect`，不新增独立 launchd、APScheduler 或业务表。现有 `daily_market` 的 raw data 双写会保留该块，盘后 Markdown 同时展示独立章节。

- **低价口径**：当日未复权收盘价 `<=10` 元，另拆 `<=5` 元与 `5～10` 元；样本为当日有有效日线的沪深北 A 股，剔除 ST/退市及沪深 B 股。
- **赚钱效应指标**：个股等权的日涨跌中位/均值、上涨率、`>=5%` 强势率、`<=-5%` 明显回撤率、基于当日真实涨跌停名单的涨跌停率、成交额占全市场比例，以及低价股涨跌中位相对全市场的差值。全部为 `[事实·计算]`，不输出强弱评级、价格目标或买卖建议。
- **硬源与覆盖**：`get_market_daily_quotes(date)` 必须日期匹配、代码唯一、有效行至少 4000 且有效率至少 98%；ST 名单为空/失败会令整块 `source_failed`。涨跌停或成交额辅助字段缺失时为 `partial`，保留仍可验证的核心统计；`source_failed` 不得写成低价股样本为 0。
- **复盘 HTML 消费**：多 Agent 每日复盘的正式组装器只读报告日该块，在④风格区自动注入 `data-style-low-price-effect`，展示 `<=10` 元总体及 `<=5` 元 / `5～10` 元分档；`partial` 保留核心值并把缺项标“未计算”，`source_failed`/缺块进入 `ops`，不得回退旧日或补 0。
- **回补边界**：分类使用目标日原始收盘价，不做复权。单日完整盘后重跑仍可用 `main.py post --date`；只补本指标或生成趋势时必须走下列标准命令，不得直接手改 YAML/SQLite。`backfill` 精确读取本地 `trade_calendar`，只调用 ST、涨停、跌停、全市场日线四个日期键控接口，原子更新既有盘后信封并复用 `daily_market` 双写；已有 `complete` 默认幂等跳过，`--refetch` 的新结果若降级则保留旧事实。命令不触发持仓、关注池、监管派生或任何推送。

```bash
# 补采截至目标日的最近 10 个交易日，并生成 CSV/JSON/PNG
scripts/project-python scripts/main.py low-price-effect backfill --end-date YYYY-MM-DD --days 10 --input-by USER --json

# 只读最终归档重新画图；partial/source_failed 断线，不补 0、不插值
scripts/project-python scripts/main.py low-price-effect trend --end-date YYYY-MM-DD --days 10 --json
```

趋势产物默认落 `data/reports/low-price-effect/`；主图对比低价股与全市场涨跌中位，辅图展示低价股上涨家数占比和成交额占比。补采后优先对账目标日 YAML 与 `daily_market.raw_data`；本地 API 未启动时可直接按最终文件和 SQLite 核验，不以 localhost 失败否定已完成双写。

## 监管异动盘后采集（regulatory）

`stk_alert` / `stk_shock` / `stk_high_shock` 统一通过 Tushare 的 range 接口按日期区间采集，并全部注册到 `post_extended`。盘后原始事实层采集完成后，再派生 `regulatory_anomaly_overview` 总览快照；该派生任务属于 `cmd_post` 的辅助任务，失败只记录 `failed` 与错误，不阻断其余盘后流程。

```bash
# 手工采集会写原始事实层与派生快照，必须显式记录请求者
scripts/project-python scripts/main.py regulatory --date YYYY-MM-DD --input-by USER

# 仅查旧兼容表，不采集、不写入，因此无需 --input-by
scripts/project-python scripts/main.py regulatory --query --date YYYY-MM-DD --type 1 --json
```

数据边界：

- 原始接口返回空结果时启用 `preserve_nonempty_on_empty` 保护，避免瞬时空窗覆盖同目标日已经存在的非空事实。
- 总览整体状态为 `complete` / `partial` / `failed`；各来源状态为 `success` / `empty` / `partial` / `failed` / `stale` / `late`，来源失败、陈旧或迟到不能伪装成“无异动”。
- 监管公告、监控区间和已确认记录属于 `[事实]`；基于行情计算的偏离值、阈值比较和理论触发价属于 `[计算]`，不得混写成监管事实或交易建议。偏离值按交易所/板块规则计算：沪市主板为区间个股收益率减区间上证指数收益率，深市主板/创业板/科创板为每日“个股涨跌幅－对应指数涨跌幅”累加；上市后前 5 个无涨跌幅限制交易日不计入，已确认严重异常波动后的下一开放日起重新起算。重置后若行情缺日则标 `partial`，不凭日线缺口猜测复牌日。
- `trigger_candidates.today` 用今日以前的 9/29 个有效日和今日指数实际涨跌幅计算今日理论触发涨幅/价格/涨跌停可达性；`next_day` 用包含今日的 9/29 个有效日并假设次日指数涨跌幅为 0 计算，二者都遵守重置边界。
- 旧只读接口 `GET /api/regulatory-monitor?date=...` 保留兼容；新总览接口为 `GET /api/regulatory-monitor/overview?date=...`。这里仅声明 API 契约，不代表任何前端页面已经完成改造。

## 行业增量、调整风险与中字头

- **行业增量（`raw_data.sector_increment`）**：随 20:00 盘后链统计全量沪深 A 股（含 ST 剔 B 股，采集时申万二级快照），展示增额、份额变化与市场净增额贡献；净增额过小不算贡献，缺口保留 `partial/source_failed`，复盘 HTML ② 同日只读消费；无新调度、业务表或推送开关。趋势主升同批记录前复权放量启动后的回踩观察，股东户数和已披露业绩只引用观察日前公告。见[趋势主升证据](stock-scanners.md)及 [口径与验证](../../../../docs/sector-increment-and-trend-evidence.md)。
- **活跃板块调整风险（`raw_data.sector_adjustment_risk`）**：随 20:00 盘后同批生成，覆盖行业＋概念活跃榜、日线 MACD 预警及可得的 60 分钟确认，复盘 HTML ② 自动消费。保留本地 JSON 和 HTML，无独立推送、业务表或状态机。仅原任务有专项授权时，单独补采运行 `scripts/project-python scripts/tools/sector_adjustment_risk.py --date YYYY-MM-DD --input-by codex_automation`，不得为此补跑整批 `post`。见 [说明](../../../../docs/sector-adjustment-risk.md)。
- **中字头赚钱效应**：随 20:00 `post` 复用全市场行情与事实日名称快照，统计简称以「中」开头的非 ST/退市/B 股；强势前三与上涨容量前三作 `[判断]` 核心观察，同值并列、缺源暂停排名，随盘后信封保存并在正式复盘 ④ 只读重算展示；不写最票/关注池/计划、不新增调度或推送。见 [说明](../../../../docs/zhong-prefix-effect.md)。

## 盘面跟踪（market_followup）

独立工作日 21:55 [盘面跟踪](../../../../docs/market-followup.md) 仅落本地、无推送。最近开放日补采用 `scripts/project-python scripts/tools/market_followup.py daily --date YYYY-MM-DD --input-by USER`，历史只用 `build`。候选形态、竞价和前排变化为研究标签，回看分开有效与到期样本，历史不足不补零；持仓与交易分析只限本机 `private.html`。

## 公募新基金募集来源自动采集

使用 `scripts/project-python scripts/tools/fund_subscription.py collect --input-by codex_automation`，由当前 Codex 任务每日跟进执行；不挂入 post/schedule，不推钉钉。来源参数固定 isbuy=0；保存代码级列表，市场覆盖 partial，不合并未核实 A/C、不汇总募集金额。公告/月报先发现再通过 `archive-evidence --url ... --title ... --input-by codex_automation` 归档，下载成功不代表内容核实。失败退出 2，读取本次 latest_attempt 与旧 latest_success 时要区分日期。参见 [完整说明](../../../../docs/fund-subscription-collection.md)。
