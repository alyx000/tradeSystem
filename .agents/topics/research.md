# 独立研究、老师资料与摘要

按[协作入口](../../AGENTS.md)的现行运行、写入与推送约束执行。下文路径以仓库根目录为基准，旧例中的 `python3 main.py` 统一用 `scripts/project-python scripts/main.py`。

## 只读工具与可选本地归档

2026-12-12 新增只读分析与可选本地归档能力（均不改 20:00 盘后主任务、不写 SQLite 业务表/关注池/计划层、不推送）：
- **ETF 期权情绪**：`SinaProvider.get_etf_option_chain`（覆盖 50/300/500/科创50 ETF 期权近/次近月全链 T 型报价 + 希腊字母/IV + 标的现货）+ `services/etf_option_sentiment.py` + `scripts/project-python scripts/tools/etf_options.py snapshot|show`（计算 ATM IV、期限结构、25D 偏度、成交/持仓 PCR 与 Max Pain；`--save` 须显式 `--input-by`，原子落 `data/reports/etf-options/YYYY-MM-DD/snapshot.{json,md}`）。
- **机构扎堆调研**：`EastmoneyProvider`（`scripts/providers/eastmoney_provider.py`，注册于 `setup_providers`，`priority=7`，内置串行限流，声明 `get_institution_surveys`）+ `services/institution_survey.py` + `scripts/project-python scripts/tools/institution_survey.py scan|detail|show`（默认过滤纯业绩说明会/路演，按个股与申万二级行业聚合及前后窗口环比升温；`--save` 须显式 `--input-by`，原子落 `data/reports/institution-survey/YYYY-MM-DD/scan-<days>d.{json,md}`）。
- **本地筹码分布（CYQ）**：纯函数 `scripts/utils/cyq.py` + `services/chip_distribution.py` + `scripts/project-python scripts/tools/chip_distribution.py calc|show`（复用 `TushareProvider` 日线 + 复权因子 + `daily_basic` 自由流通换手率，强制 `utils.qfq.apply_qfq` 前复权、缺因子 fail-closed；输出获利比例、平均成本、70%/90% 成本区间与集中度、筹码峰与字符分布图；`--save` 须显式 `--input-by`，原子落 `data/reports/chip-distribution/YYYY-MM-DD/<ts_code>.{json,md}`）。
- 课程第一期模型（`teacher_notes#1493`：MACD+CYQ 涨停/次日盘中状态/20cm 高振幅）`scripts/tools/course_models.py`

2026-12-12 腾讯 3 秒分笔成交接入：`scripts/providers/tencent_provider.py` 实现 `TencentProvider`（注册于 `setup_providers`，`priority=6`，声明 `get_stock_ticks` capability，仅支持沪深 A 股与 ETF，不支持北交所/指数，仅保留最近一个交易日、无历史回补）；保留整秒分界接头拼接与前/后双快照连续竞价及盘后成交额对账校验。独立只读与可选本地归档 CLI 为 `scripts/project-python scripts/tools/stock_ticks.py fetch|show`（输出全 `[事实]` 分档/时段/精确分价表/最大单笔汇总；`--save` 原子落 `data/reports/stock-ticks/YYYY-MM-DD/<ts_code>.json/.md` 且强制要求 `--input-by`，含 `ticks_sha256` 校验）。不改动 20:00 盘后主任务，不写 SQLite 业务表/关注池/计划层，不新增定时调度或推送。

## 公众号老师观点

- `python3 main.py wechat-teacher-feed should-run|doctor|collect|show ...`（微信公众号老师观点白名单采集：本机 WeRSS 仅绑定 loopback，固定“安静拆主线 / 股痴流沙河 / 爱在冰川”；post-market 仅目标日为开放日运行，pre-trading-eve 仅次日为开放日运行，日历缺失 fail-closed；collect 只写 `data/runs/wechat-teacher-feed/` 原文与 manifest，必须显式 `--input-by`，不写 `teacher_notes`、不入关注池；22:30 只读取绑定 digest 的候选确认稿，用户针对该批明确确认后才可用完整来源包调用 `db add-note --input-by codex_automation`；失败、缺源、正文缺失或 refresh 未验证不得伪装为 empty）

## 研报、业绩预告与认知

- `python3 main.py research-digest daily ...`（每日研报速读：A股研报评级[巨潮 cninfo `get_research_report_list`] + 美股机构评级[yfinance `upgrades_downgrades`，仅方向变动 init/up/down/reinit] → 鞠磊框架「首次覆盖」加权 Top3 → MD 落盘 + 钉钉；`--dry-run` 仅打印、`--no-llm` 关美股叙事；红线只约束 LLM 叙事不约束取数；生产定时入口已迁移到 Codex 自动化「每日慧博研报速读（Computer Use）」每天 22:00 触发，先用 Computer Use 读取慧博终端当前 HotReport URL 并在慧博终端下载候选 PDF 到本地目录，再运行 JS workflow 读取本地 PDF；旧 `com.alyx.tradesystem.research-digest` launchd 已停用，避免绕过 Computer Use；`trend` 子命令=研报覆盖·申万一级行业趋势[数据底座 `raw_interface_payloads.research_report_list` 随 `cmd_post` post_extended 每日落库，近N有效日 vs 前N有效日占比Δpp、份额口径免疫月末脉冲、`status='empty'` 真空日不进分母，`--backfill` 幂等回补缺失/`empty` 日(完成态=非空 success,迟到回填自动吃进)；每行业另附 `streak_up` 连续上行有效日数[滚动 recent_n 窗份额逐窗严格递增的尾部步数，完整窗<2 为 null=数据不足不伪造 0]，供复盘作「覆盖持续上行」观察信号；全 [事实] 计数，复盘「2.板块」可引用，仍守「机构议程背景、禁作短线方向先验」定位]）

- `python3 main.py earnings-digest daily ...`（业绩预告/快报速报：全市场 `forecast_vip`/`express_vip` 按公告日回看窗口[默认3自然日]采集落 `raw_interface_payloads` + 水位线增量[只认 success] + 次日缺口验证[下一交易日开盘跳空≥2% 触发，**市场投票方向取收盘涨跌**(收盘才是市场对预告的真实一票，高开低走自动翻为利好不及预期；收平昨收=中性)，2×2] + 五段渲染[命中/缺口/申万行业Top5/分类计数/净利中值≥5000万Top榜]+口径三券商一致预期[全年预测×H1占比折算,标 [判断]] → MD 落盘 + 钉钉；空窗口日不推送；`--dry-run` 仅打印[采集落库照常]、`--lookback-days` 手动补采、`--no-consensus` 关一致预期；工作日+周日 22:00 launchd 单源调度，不进 `schedule`/APScheduler）

- `python3 main.py cognition-digest recent3d|weekly|monthly ...`（交易认知沉淀只读汇总：只读认知三表[`trading_cognitions`/`cognition_instances`]按窗口算热度+共识+新增 Top-N + gemini 体系/方向建议[复用 gemini runner + `REDLINE_KEYWORDS` 红线护栏] → 钉钉；`--dry-run` 仅打印、`--no-llm` 模板兜底；3 个 per-task launchd[recent3d 日 18:30 / weekly 周日 20:00 / monthly 每月 1 号 09:00]，不写库不改 schema 不进 `schedule`/APScheduler）
