# 盘中监控与提醒

先按[市场任务](../SKILL.md)核对授权、事实日与发送范围。以下按子命令查阅，各节独立。

## 竞价、盘中异动与关键位

工作日 09:15、09:20、09:21、09:24 的竞价采样与正常交易时段分开。十分钟时槽保留封开板与题材扩散证据，盘后按事实日核对。盘中指数监控沿用各自的行情源、时段和回执。手动回验不补发历史。

[技术课采集](../../../../docs/course-market-collection.md)区分竞价、09:25 最终成交、常规十分钟槽和盘后回放。核对来源实际时间、封开板、同题材扩散及前夜点名名单，缺样本留缺。
[盘中异动](../../../../docs/intraday-events.md)沿用 `intraday-events` 独立时钟，核对上一批已接收提醒、方向、价差和 `key-levels-summary.md`，不把缺采当作无异动。

## 盘中实时阈值监控（intraday-monitor）

跨年登记缺日历时，用 `scripts/project-python scripts/main.py intraday-monitor sync-calendar --year 2027 --input-by USER --dry-run --json`（年份按缺口替换）核验 Tushare 上交所年历。正式补齐共享库须明确授权；移除 `--dry-run` 后仅插入缺失日期。再预览原规则，续期用 `--expected-until` 核对原到期日。不得以工作日代替交易日。

盘中普通固定价位无需改代码：用 `intraday-monitor rule add|extend|disable --input-by USER`，可先加 `--dry-run --json`。用 `status --all` 读取规则 ID、当日检查/缺口/发送及有效期。见[价位登记与检查](../../../../docs/intraday-price-rules.md)。

```bash
scripts/project-python scripts/main.py intraday-monitor status --all --json
scripts/project-python scripts/main.py intraday-monitor check --dry-run --input-by USER --json
```

正式 `check --input-by USER` 会写 pending 并可能发送。`--json` 本身不阻止推送。先按规则 ID 核实有效期和当日状态，历史定义不表示仍在监控。

独立 launchd `com.alyx.tradesystem.intraday-monitor` 每 3 分钟做一次无时区 tick，并额外固定在本机 09:59 补扫一次（runner 仍以 Asia/Shanghai 二次门禁），runner 在上海交易时段 `09:30-11:30 / 13:00-15:00` 做常规检查；Python 对 11:30/15:00 结束分钟保留不足 1 分钟的进程启动宽限，另允许 `15:01-15:05` 补取不早于 15:00 的终态行情。

- **长期规则示例**：`sse-composite-reclaim-3955` 使用 `direction=above`、`inclusive=True`、`emit_on_initial_match=False`、动作“站上”。必须先观察到 `<3955`，随后 `>=3955` 才推送；启动或当日首次检查已在线上不补发，持续在线上不重复，跌回下方后再次站上可重推。
- **同花顺全A（沪深）单日跌幅规则**：`ths-all-a-hushen-daily-drop-over-4pct` 使用 `883421.THS`、`value_mode=daily_pct_change`、`direction=below`、`inclusive=False`。比较值固定由同一份实时回包中的“最新点位 / 昨收 - 1”计算并规范到 8 位小数，不信任外部涨跌幅展示字段；严格小于 -4.00% 才触发，等于不触发。数据源为同花顺官方 `realhead_v6`，必须同时提供最新点位、昨收与 `updateTime`；日期非当天、更新时间超过 10 分钟、昨收非正或 JSONP 布局漂移均 fail-closed。首次已跌超 4% 会提醒，持续命中去重，恢复到 -4% 或上方后再次跌破可重推。规则长期有效，直至用户下线。
- **10点前百亿成交涨停板**：`limit-up-amount-100b-before-1000` 使用当前上市 A 股清单与新浪批量实时行情，累计成交额按元换算为亿元并以 `>=100` 命中；这里的可证事实是“最新成交价达到正式涨停价”，不把未采集盘口队列伪装成“封单仍在”。涨停价复用 `utils.price_limit.compute_limit_prices`，覆盖沪深主板 10%/ST 5%、双创 20%、北交所 30% 与交易所分币舍入，基金、沪深上市后前五开放日及北交所上市首日无涨跌幅限制股票不误报。新浪部分响应或行情时间不可判时标 `partial`，已确认命中仍进账本推送，缺失不得伪装完整空池。独立状态 `data/runs/intraday-monitor/market-scan-state.json` 以“规则+股票+交易日”去重；同一 tick 多票合并一条钉钉，失败 pending 可在 10:00 后继续重试且不再抓行情，跨日过期。

- **扩展方式**：单标的阈值由 `MonitorRule` 配置，`value_mode=price|daily_pct_change` 区分价格/点位与单日涨跌幅比较值；横截面扫描由 `MarketScanRule` 配置。抓取、匹配、pending/sent 账本、推送与调度彼此分层。新增同类横截面条件不修改 launchd 或单标的状态机。`threshold_mode=daily_up_limit` 与横截面涨停判断均复用 `utils.price_limit.compute_limit_prices`；`threshold_mode=previous_close_ma` 复用只读交易日历与 `utils.qfq.apply_qfq`，动态均线缺证据时失败关闭。
- **可靠性**：行情日期必须为上海当日，行情时间最多陈旧 10 分钟；旧行情/缺行情 fail-closed。事件先原子写对应状态文件 pending，再推钉钉；发送失败保留到同一交易日下一 tick 重试，成功后才记 sent。切换 runtime 前 transition guard 同时核对价格、横截面和指数成交额三份状态文件，未知 pending 会机械阻断回滚。
- **真实链路测试**：CLI `e2e-test` 可用 `--rule-id` 选择任一当前生效的注册生产规则（默认上证 3955），并必须带 `--input-by` 与一次性显式确认 `--confirm-real-push`；缺少确认时在 provider 初始化、日历、行情与推送之前返回 `authorization_required`，已过期规则同样在 provider 前返回 `inactive_rule`。必须经用户单独授权后，才可在交易时段以新鲜真实行情和仅本次测试线验收。测试不读写正式状态；只有退出码 0、`status=complete`、`pushed=true` 才能报告成功。
- **边界**：监控线是用户给定条件，只标 `[事实]`，不构成买卖建议，不写 SQLite、TradeDraft、TradePlan、持仓或关注池。Mac 休眠期间 launchd 不触发；需要强保障时须配盘中唤醒或迁 VPS。

平均股价数据核验。分钟节点验收与监控服务共享 `utils.realtime_quote` 的同一当日/10分钟/未来2分钟策略；陈旧或超前首节点必须关闭并继续尝试后续节点，全部失败不出快照。盘中单socket操作超时不超过1秒、节点尝试软预算5秒（已在途握手可能略跨预算，不是强制杀进程硬期限），日/周线原策略不变；统一入口先跑10:00即关闭的横截面扫描，避免新增慢源吞掉09:59补扫。原`guards`导出保持兼容；未取得真实分钟回包前，不猜测09:30/09:31或午休开盘标签并增加相邻分钟硬门，该契约风险与真实源/推送验收仍须如实说明。

## 指数放量与十点环境

东财首查双节点临时断连时，先核验通达信原生五分钟线；不可用时只用另一次完整分钟响应，分别汇总两日已闭合的同窗金额。核对回执的 `kline_transport`、`source` 和 `kline_endpoint`，区分 `tdx` 原生线与 `tdx_1m` 分钟汇总。通达信结果不混入东财归档或十点环境，不据跨来源相邻窗口描述趋势。

- **指数分时放量**（规则标识 `index-volume-growth-50pct-5m-15m`）：上证指数、深证成指、创业板指、科创50 监控固定已完成 5/15 分钟成交额，较严格上一交易日同窗增加 ≥50% 推钉钉（旧 30% 回执按原规则核验，历史命中和发送账本按版本隔离，未命中静默）。使用东方财富原生 5 分钟金额（元），15 分钟按同一交易时段三根合计；缺日历/行情/零基数不补 0。复用 180 秒任务与独立第三账本 `index-volume-state.json`，收盘后 1～5 分钟窗口内重试、过期不补发；切换 guard 保护三账本，不改原价格规则。详见 [指数放量规则](../../../../docs/index-volume-monitor.md)。
- **十点环境观察**：30 分钟仅用于 [十点环境](../../../../docs/opening-environment.md) 的 `opening_environment` 证据，金额检查完成后不因环境缺口单独重试。

## 全市场盘中半小时扫描（intraday-summary）

独立 launchd `com.alyx.tradesystem.intraday-summary` 每分钟轻量 tick，只在上海目标槽位后的 5 分钟内进入命令；Python 再用只读 `trade_calendar` 确认交易日。09:30 与 13:00 仅保存开盘/午后基线，10:00、10:30、11:00、11:30、13:30、14:00、14:30、15:00 生成最近半小时盘面摘要并推钉钉。

```bash
scripts/project-python scripts/main.py intraday-summary run --dry-run
scripts/project-python scripts/main.py intraday-summary run --no-push
```

- **两点快照口径**：每个槽位用当前上市 A 股清单批量取新浪实时行情；全市场有效股票不少于 4000 且覆盖至少 95%，行情日期必须为上海当日、陈旧不超过 10 分钟。半小时涨跌用两点最新价差分，区间成交额用新浪累计成交额差分；上午收盘和午后开盘不跨午休比较。
- **摘要内容**：默认精简版依次显示一句结论、核心变化和板块持续性。对照同日相邻完整槽位的报告汇总值，不跨午休。钉钉以短列表展示，并附个股波动榜上行、下行各五只。指数、行业和个股的完整明细留在本地可折叠 HTML，缺口仍直接显示。见 `docs/intraday-summary-report.md`。
- **失败与缺口**：交易日历缺失、实时源失败、全市场覆盖不足均 fail-closed，不生成正常摘要；缺少上一槽位基线时仍推当前快照，但明确标 `partial` 与“最近半小时未计算”；申万映射或宽基缺失只降级对应段，不把缺口写成 0 或完整空值。
- **落盘与送达**：滚动快照与 outbox 落 `data/runs/intraday-summary/state.json`，精简正文及完整事实 Markdown/HTML 落 `data/reports/intraday-summary/YYYY-MM-DD/HHMM.md/.html`；两份报告落盘后才将摘要进入 pending，钉钉成功后才记 sent，失败在同槽位 5 分钟窗口内重试，同一槽位已送达后不重复抓取或推送。跨日旧 pending 过期。
- **只读边界**：不写 SQLite、持仓、关注池、TradeDraft 或 TradePlan，不预测后续方向、不构成买卖建议。Mac 休眠或错过槽位 5 分钟窗口时不补发陈旧摘要；需要强保障时须配置盘中唤醒或迁 VPS。

详见[精简版摘要](../../../../docs/intraday-summary-report.md)。只读历史回验不重采、不补推。

## 追溯旧规则

先看[价位沿革](../../../topics/price-history.md)。历史个股规则、生效期、停用和替换记录可用 `git show 31ffa443f4096326b3ce0badd6718a787e757685:.agents/skills/market-tasks/SKILL.md` 查看当时第 542–657、905–919 行。现在是否启用以 `status --all` 和对应回执为准。
