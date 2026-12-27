# 独立研究、老师资料与摘要

按[协作入口](../../AGENTS.md)的现行运行、写入与推送约束执行。下文路径以仓库根目录为基准。

## 只读工具与可选本地归档

2026-12-12 新增只读分析与可选本地归档能力（均不改 20:00 盘后主任务、不写 SQLite 业务表/关注池/计划层、不推送）：
- **ETF 期权情绪**：`SinaProvider.get_etf_option_chain`（覆盖 50/300/500/科创50 ETF 期权近/次近月全链 T 型报价 + 希腊字母/IV + 标的现货）+ `services/etf_option_sentiment.py` + `scripts/project-python scripts/tools/etf_options.py snapshot|show`（计算 ATM IV、期限结构、25D 偏度、成交/持仓 PCR 与 Max Pain；`--save` 须显式 `--input-by`，原子落 `data/reports/etf-options/YYYY-MM-DD/snapshot.{json,md}`）。
- **机构扎堆调研**：`EastmoneyProvider`（`scripts/providers/eastmoney_provider.py`，注册于 `setup_providers`，`priority=7`，内置串行限流，声明 `get_institution_surveys`）+ `services/institution_survey.py` + `scripts/project-python scripts/tools/institution_survey.py scan|detail|show`（默认过滤纯业绩说明会/路演，按个股与申万二级行业聚合及前后窗口环比升温；`--save` 须显式 `--input-by`，原子落 `data/reports/institution-survey/YYYY-MM-DD/scan-<days>d.{json,md}`）。
- **本地筹码分布（CYQ）**：纯函数 `scripts/utils/cyq.py` + `services/chip_distribution.py` + `scripts/project-python scripts/tools/chip_distribution.py calc|show`（复用 `TushareProvider` 日线 + 复权因子 + `daily_basic` 自由流通换手率，强制 `utils.qfq.apply_qfq` 前复权、缺因子 fail-closed；输出获利比例、平均成本、70%/90% 成本区间与集中度、筹码峰与字符分布图；`--save` 须显式 `--input-by`，原子落 `data/reports/chip-distribution/YYYY-MM-DD/<ts_code>.{json,md}`）。
- **中美利率与美元周期只读宏观参照卡**：`services/macro_cycle_card/` + `scripts/project-python -B scripts/tools/macro_cycle_card.py snapshot|show`（采集 DXY 3Y/5Y/10Y 分位与 106/108/110 参照带、中美国债曲线与严格同日交集 10Y/2Y 利差、中国 M1-M2 剪刀差及 CPI/PPI、黄金/铜/布伦特原油，并只读对照本地 `sector_crowding_daily` 申万 L1 五大传导分组；缺失不补零、中美休市错位显式单列；`--save` 须显式 `--input-by`，原子落 `data/reports/macro-cycle-card/YYYY-MM-DD/{snapshot.json,snapshot.md,card.html}`，详见[宏观参照卡说明](../../docs/macro-cycle-card.md)）。
- 课程第一期模型（`teacher_notes#1493`：MACD+CYQ 涨停/次日盘中状态/20cm 高振幅）`scripts/tools/course_models.py`

2026-12-12 腾讯 3 秒分笔成交接入：`scripts/providers/tencent_provider.py` 实现 `TencentProvider`（注册于 `setup_providers`，`priority=6`，声明 `get_stock_ticks` capability，仅支持沪深 A 股与 ETF，不支持北交所/指数，仅保留最近一个交易日、无历史回补）；保留整秒分界接头拼接与前/后双快照连续竞价及盘后成交额对账校验。独立只读与可选本地归档 CLI 为 `scripts/project-python scripts/tools/stock_ticks.py fetch|show`（输出全 `[事实]` 分档/时段/精确分价表/最大单笔汇总；`--save` 原子落 `data/reports/stock-ticks/YYYY-MM-DD/<ts_code>.json/.md` 且强制要求 `--input-by`，含 `ticks_sha256` 校验）。不改动 20:00 盘后主任务，不写 SQLite 业务表/关注池/计划层，不新增定时调度或推送。

## 公众号老师观点

- `scripts/project-python scripts/main.py wechat-teacher-feed should-run|doctor|collect|show ...`（微信公众号老师观点白名单采集：本机 WeRSS 仅绑定 loopback，固定“安静拆主线 / 股痴流沙河 / 爱在冰川”；post-market 仅目标日为开放日运行，pre-trading-eve 仅次日为开放日运行，日历缺失 fail-closed；collect 只写 `data/runs/wechat-teacher-feed/` 原文与 manifest，必须显式 `--input-by`，不写 `teacher_notes`、不入关注池；22:30 只读取绑定 digest 的候选确认稿，用户针对该批明确确认后才可用完整来源包调用 `db add-note --input-by codex_automation`；失败、缺源、正文缺失或 refresh 未验证不得伪装为 empty）

## 研报、业绩预告与认知

- 慧博正式任务只按[研报附录](../skills/market-tasks/references/research-and-digests.md)执行。先 `should-run`，下载前跨日查重，私有云盘原件核实后清理临时副本。仅新篇经本轮终端逐篇核题下载。独立审计通过才可阅读和发布，部分发布须当次授权。核实配图和送达，禁止旧入口与断点续跑。

- `scripts/project-python scripts/main.py earnings-digest daily ...`（业绩预告/快报速报：全市场 `forecast_vip`/`express_vip` 按公告日回看窗口[默认3自然日]采集落 `raw_interface_payloads` + 水位线增量[只认 success] + 次日缺口验证[下一交易日开盘跳空≥2% 触发，**市场投票方向取收盘涨跌**(收盘才是市场对预告的真实一票，高开低走自动翻为利好不及预期；收平昨收=中性)，2×2] + 五段渲染[命中/缺口/申万行业Top5/分类计数/净利中值≥5000万Top榜]+口径三券商一致预期[全年预测×H1占比折算,标 [判断]] → MD 落盘 + 钉钉；空窗口日不推送；`--dry-run` 仅打印[采集落库照常]、`--lookback-days` 手动补采、`--no-consensus` 关一致预期；工作日+周日 22:00 launchd 单源调度，不进 `schedule`/APScheduler）

- `scripts/project-python scripts/main.py cognition-digest recent3d|weekly|monthly ...`（交易认知沉淀只读汇总：只读认知三表[`trading_cognitions`/`cognition_instances`]按窗口算热度+共识+新增 Top-N + gemini 体系/方向建议[复用 gemini runner + `REDLINE_KEYWORDS` 红线护栏] → 钉钉；`--dry-run` 仅打印、`--no-llm` 模板兜底；共用一个 launchd 入口[recent3d 工作日 18:30 / weekly 周日 20:00 / monthly 每月 1 号 09:00]，不写库不改 schema 不进 `schedule`/APScheduler）

## 课程与形态定时交接

以下仅描述已部署的原任务，缺脚本或本机说明时标记未核验。保留课程附件原路径和原件，仅对本机核验清单中的缺件回源，查 `scripts/project-python -B scripts/tools/course_media_read.py status --input-by USER` 和运行目录 `docs/course-media.md`。

- 课程三模式含涨停大阴线突破与变体。仅由本机 `course-models` 在工作日提前 7 分钟唤醒，按原槽位只启动一次 `scripts/project-python -B scripts/automations/course_models_daily.py --slot 0935|1400|1450|2015 --save --input-by launchd --push`（槽位四选一）。旧 Codex 任务保持暂停。课程一保留 R05 盘后选股、次日 09:35 和 14:00 的跟踪与通知。R06 仅作观察，课程二保留 R07 在 14:50 的正式选股、风险过滤和通知。R14 停止日更和计分，保留[历史查询与离线复算](../../docs/backtest/signals.md#回测怎样取数)。按日和时点分查覆盖、归档、HTTP 和 errcode，不把送达当作覆盖完整。手工预览 `--no-push`，历史样卡实发须逐次明确授权，不补发、不写业务库。20:15 正式槽位收尾同步更新纯本地[过大阴突破跨日跟踪](../../docs/yin-break-tracker.md)（`yin_break_tracker.py status` 只读查询，看板在 `data/reports/course-models/yin-break-tracker/index.html`，不推送、不写业务库）。
- [六组形态复核](../../docs/shape-pilot.md)复用 22:45 原任务，从 2026-12-14 起最多 20 个开放日。与 0408、0323 共用每月 40 美元上限。只存本地，核计费回执，`shape_pilot.py preview` 为历史预览，`summary` 查汇总，不补跑。
- [形态复核](../../docs/shape-review.md)分查 09:40 过实体、课程过整根和 MACD 双突破。正式命中后由 GPT-6.3 Astra 逐股复核，查 `astra`、`shape_reviews` 与 `review`。存疑、失败、未核单列，意见不改原名单。手工单日仅显式 `--astra` 付费，历史禁推。

以下课程只读正式批次和本地提醒，实采、补取与历史回放分存，不重启、不推送、不写关注池或计划。各模式详见运行目录 `docs/course-编号.md`，使用 `scripts/project-python -B` 调对应工具。

| 模式 | 原任务与核验 |
| --- | --- |
| 0408 | `course_0408_monitor.py summary`，Astra 仅匿名复核，缺采不判弱。R35 弱转强事前名单只作观察，保留基础池、次日竞价、09:42 确认与复核及离线回放。R37 串阳首阴事前名单只作观察，保留基础池、次日盘中确认、行业联动及 Astra 复核。R25 正式选股和 R36 均量线补充选股不变。旧选股记录按[原身份查询](../../docs/backtest/signals.md#回测怎样取数) |
| 0823 平台首破 | 复用课程 20:15、09:35、14:00。只取同日成分，正式盘后匿名复核量价，次日只跟踪通过项。`course_0823.py --date YYYY-MM-DD` 仅初筛，回放不调用模型 |
| 0811 梯量与二波 | 原 20:15 任务冻结题材前五，半小时入口每五分钟复核。`course_0811.py --date YYYY-MM-DD --no-push` 回放 |
| 0323 六项 | 复用半小时和 22:45 入口，区分首小时、MA4 二波、成交额前百、周线双突破、完成月与月内预览、低位业绩拐点及财报可见版本。仅正式盘后 Astra 核周线、完成月、MA4。`course_0323.py --status` 查实采，`--date YYYY-MM-DD --slot all` 免费回放 |
| 0812 断板次日与指数共振 | 复用半小时入口每分钟时钟，开放日每五分钟复核。`course_0812.py --status` 只读回执 |
