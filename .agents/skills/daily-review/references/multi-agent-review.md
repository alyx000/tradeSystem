# 多 Agent 盘后复盘（9 路并行采集 → 本地 HTML 报告）

本流程是每日复盘的**默认形态**：「9 路 subagent 并行采集 → 主会话汇总裁决 → 生成 sidecar 与 7 块 HTML → 正式组装校验 → 本地静态 HTML 交付（`data/reports/复盘_YYYY-MM-DD.html`）」。

- **只读与交付边界**：产物为本地只读单文件 HTML，不写复盘工作台、交易计划层或认知库（如需回写工作台，交由用户在 Web 复盘工作台确认保存）；默认本地交付，仅用户明确要求时才按 [Sites 按需发布](sites-delivery.md) 上传。
- **单一真源分工**：本文件负责 9 路编排、数据口径基线与内容裁决；HTML/DOM 属性硬门与自动注入模块见 [HTML 报告模板](html-report-template/README.md)；15 类视觉面板、休市 `R/F/C` 日期契约与身份来源见 [图形层规范](html-report-template/visuals.md)。

## 编排总览

1. **前置核对**：读取 [手写复盘闭环](handwritten-review.md) 与 `data/handwritten-review/` 已校验档案，提取严格上一开放日条件 ID 与固定观察对象并分配至对应路（第 9 路老师来源保持独立）。休市复盘按 [图形层规范](html-report-template/visuals.md#休市与开放日日期契约r--f--c) 区分报告日 `R`、事实日 `F`、成分快照日 `C`。
2. **9 路 subagent 并行发车**：每路完整采集与计算，将结构化主输出与完整证据写入 `<job>/tmp/<面>_<date>.md`（不得因正文预算删减采集）。
3. **主会话汇总裁决**：读 9 份素材，完成口径仲裁、第 0 节判分、增量资金渠道推断、用户模板填空整理及跨面冲突对齐；完成八步复盘与认知对照后再生成重点因子裁决。正文只保留变化、冲突、改变总裁决或影响持仓的内容。
4. **生成确定性 sidecar 与辅助片段**（禁止手写或复制旧文件）：
   - `build_index_intraday_manifest.py` → `index_intraday_<R>.json`（六指数 × 15/30/60 分钟 18 组结构）
   - `build_capacity_manifest.py` → `capacity_<R>.json`（选定 1～3 个申万二级方向的容量排名）
   - `build_new_high_structure_manifest.py` → `new_high_<R>.json`（近 251 开放日滚动 60/120/250 日新高）
   - `visual_identity_sources_<R>.json`（由程序序列化近 5 日 U/ST、当日日线、分类日 `C` 申万二级成分与逐日题材原榜，见 [visuals.md](html-report-template/visuals.md)）
   - `teacher_anchors_<R>.html`（按 [teacher-anchors.md](html-report-template/teacher-anchors.md) 整理老师核心锚点与指数关键点位）
   - `review_template_answers_<R>.html`（按 [template-content.md](html-report-template/template-content.md) 整理板块推演 11 项与龙头接力 5 项）
5. **分块渲染与官方组装**：写 7 个 body chunk → 运行 `assemble_report.py`（自动注入盘后/情绪/外汇/反馈/事件/15 面板与阅读增强脚本，并做结构、Claim、证据、预算、sidecar 及静态安全硬校验；任一硬门不通过即拒绝落盘，不自动删字）→ 桌面/手机浏览器核验后本地交付。

## 9 路分工

| 路 | 面 | 主要数据源 | 素材文件 |
| --- | --- | --- | --- |
| 1 | 大势 / 大类资产 / 外汇掉期 / 择时 / 期指 / 两融 / 多周期结构 | `daily/<F>/post-market.yaml`（`global_indices*` / `us_china_assets` / `commodities` / `risk_indicators` / `forex` / `fx_swaps` / `cross_asset_quotes`；旧归档缺跨资产块时才回退同日 `pre-market.yaml.market_data`）+ 镜像 `index_daily` / `fut_daily` + 库 `market_timing_signal` / `margin_index_correlation_daily` + pytdx 六指数 15/30/60m | `market_<R>.md` |
| 2 | 板块 / 集中度 / 全行业拥挤度 / 趋势标签 / 辨识度 / 题材反馈 / 研报业绩 | 库 `daily_volume_concentration` + `sector-crowding report --date <F>` + `research-digest trend --json --top 31` + 镜像 `daily` / `sw_daily` / `moneyflow_ind_ths` + `daily/<F>/post-market.yaml`（`sector_increment` / `sector_adjustment_risk` / `theme_launch`）+ 独立盘面跟踪回执 `data/reports/market-followup/<F>/receipt.json`（见 [market-followup.md](../../../../docs/market-followup.md)） | `sector_<R>.md` |
| 3 | 情绪 / 涨跌停 / 连续跌停 / 梯队 / 核心生命周期 / 事后反馈 | 镜像 `limit_list_d(U/D/Z)` + `daily`；同日及严格 T-1 `emotion-leader` JSON 与盘后归档；`shock-feedback/<F>.md`；`post-market.yaml.raw_data`（`board_break_feedback` / `consecutive_pool` / `consecutive_limit_down`）；`board-break/<F>.md` | `emotion_<R>.md` |
| 4 | 龙虎榜与机构席位 | 镜像 `top_list` / `top_inst` | `lhb_<R>.md` |
| 5 | ETF 份额申赎 | 镜像 `fund_share` / `fund_daily` | `etf_flow_<R>.md` |
| 6 | 板块相关性 | 库 `sector_correlation_daily` | `sector_corr_<R>.md` |
| 7 | 历史同类日基率 | 镜像 `index_daily` 全历史 | `analog_days_<R>.md` |
| 8 | 龙头 / 趋势池 / 滚动新高 / 派生报告 | 库 `trend_leader_pool` + 镜像近 251 开放日 `daily` / `adj_factor` + `data/reports/` 派生报告（含 `trend-leader/<F>.review.json`） | `trend_<R>.md` |
| 9 | 老师观点 / 持仓 / 行业信息 / 未来事件窗 | 库 `teacher_notes` / `holdings` / `broker_executions` / `trade_thesis` / `industry_info` / `calendar_events` + `tracking/calendar_auto.yaml` + `trade_calendar` | `teacher_portfolio_<R>.md` |

## 跨路专项合成要求

- **手写复盘跨日闭环**：主会话汇总时按条件 ID 逐条回收到 ⓪，按唯一归属在 ②／③／⑤ 保留固定对象反馈，在 ⑧ 写具体对象、验证时点与满足/失效条件。新增对象不替换昨日名单；无当日手写稿也继续回收既有条件；未定义阈值不判超/符合/低于预期，缺项标待核，不恢复已停用的「板块核心联动」。详见 [handwritten-review.md](handwritten-review.md)。
- **增量资金推断**：主会话综合第 1 路（融资与成交）、第 2/3 路（板块与风格代理）、第 4 路（机构席位样本）、第 5 路（ETF 净申赎），按 [incremental-capital.md](incremental-capital.md) 生成 ① 大势唯一 `data-incremental-capital` 判断与折叠证据表。不得把 ETF、融资、龙虎榜相加，不得仅凭风格推定投资者身份；具体候选缺少两类当日完整支持时标 `unknown`。
- **用户模板填空**：第 2/3/8 路提供板块扫描、周期/连接点、A–E 优先级、回流/充分演绎/逻辑审美、情绪晋级与连续两日负反馈、核心身份与趋势条件；主会话综合第 1/9 路按 [template-content.md](html-report-template/template-content.md) 生成 `review_template_answers_<R>.html`。只整理已有证据，不为填空补采；竞价标待验证，仓位/执行/滚动标待用户填写；缺源保留 `partial/source_failed/missing-data`。

## 单路输出契约（采集完整，主输出精简）

每路素材固定包含：

| 字段 | 约束 |
| --- | --- |
| `verdict` | 1 条本路裁决，标 `[事实]` 或 `[判断]` |
| `delta_facts` | 最多 3 条，只写相对上一交易日发生变化的事实 |
| `conflicts_or_gaps` | 最多 2 条，记录来源冲突或影响可信度的数据缺口 |
| `confirm_if` / `invalidate_if` | 各 1 条，下一交易日可核验条件 |
| `freshness` | 同时记录来源数据日、归属交易日与抓取时间，三者不可替代 |
| `evidence` | 完整必备事实、原始表格、老师原文、历史序列与口径，不得因未进正文而丢弃 |

各路专属必交素材：

| 路 | 专属素材 | 核心内容与口径边界 |
| --- | --- | --- |
| 1 | `big_picture_verdict` / `cross_asset_context` / `rmb_fx_observation` | 正文 1 句同时覆盖大势、大类资产、外汇与掉期；折叠层保留五类跨资产事实与 USD/CNY 即期中值 + 1Y C-Swap（见下方硬契约）；`cross_asset_quotes`（布伦特/DXY/XAU）由组装器自动附表 |
| 1 | `index_analysis` / `daily_ma_cross_check` / `index_intraday_structure` | 按 [index-analysis.md](index-analysis.md) 逐指数核对 MA5/MA10 死叉风险、MA5 方向、日线 MACD 近 5 日、5 日量价与 60m 对照；六指数 15/30/60m 明细由 sidecar 注入 |
| 2 | `sector_concentration_*` / `sector_labels_*` / `rising_recognition` / `falling_recognition` | 正文保留 1 句集中度裁决 + 1 句趋势标签汇总（半年线/年线 `[事实]`，近期价量共振 `[判断]`）；主升/主跌辨识度矩阵必须成对采集；当日行业涨跌事实段带 `data-viz-*` 契约供图表投影；`gain_concept=healthy_sparse` 写「交集稀疏」而非「概念标签缺失」 |
| 2 | `sector_crowding_snapshot` / `research_coverage_trend` | 只读 `sector-crowding report --date <F>`（命名为「全行业交易拥挤度」，与 Top20 主线集中度分表）+ `research-digest trend --json --top 31`（全量 31 行业，保留 `recent` / `prior` 窗口日期与逐行业 `recent_share / delta_pp / streak_up`；定位=机构议程背景，禁作短线方向先验，`streak_up ≥ 3 ∧ Δpp > 0` 单列观察候选）。**历史回看防未来数据**：`research-digest trend` 无 `--date` 参数、始终读库内最新有效日，因此必须核对 `recent_days` 与 `prior_days` 均不晚于事实日 `F`；无法取得对应历史窗口时标 `missing-data` 留缺，不得将事实日之后的研报纳入当日判断 |
| 2 | `theme_feedback` | 提供全部有来源题材的昨日固定涨停样本、今日上涨、再次涨停与独立覆盖；正式渲染器输出四列对比表（详见 [theme-feedback-display.md](theme-feedback-display.md)） |
| 3 | `emotion_leader_lifecycle` / `emotion_change` / `height_breakthrough` | 提供同日与严格 T-1 可比市场事实、T-1 前 12 核心逐股反馈变化、同日断板股反馈及 20 开放日最高连板比较；当日最高板读取独立 `current_height`（不受 20 日突破窗完整性限制） |
| 3 | `consecutive_limit_down` / `shock_feedback` / `board_break_feedback` / `board_break_ranking` | 固定交付市场连续跌停逐股逐日证据（见 [consecutive-limit-down.md](consecutive-limit-down.md)）；异动监管反馈与断板次日反馈分开，不套用 `board-break` 选股门槛；断板反包候选榜由组装器只读 `data/reports/board-break/<F>.md` 注入 |
| 4 | `institution_flow` / `institution_one_way` | **全部机构席位主表为主**（至少净买 Top 3 + 净卖 Top 3，含买卖净/涨跌幅/换手/成交额/龙虎榜整体/上榜原因；缺分项标「买卖分项未留存」）；**单向席位精简辅助**（指纹 `(ts_code, exalter, reason, buy, sell)` 去重，严格 `buy>0 ∧ sell=0` / `sell>0 ∧ buy=0`，只买/只卖合为一表：单日 Top 6、多日 Top 3，板块/题材合为一表各 Top 3，多标签不求和，单日/多日不直加，「机构专用」称席位不称家数） |
| 8 | `new_high_structure_*` / `trend_leader` | 滚动 60/120/250 日新高结构由 sidecar 驱动；趋势池仅提供历史身份与派生报告，不得提供容量筛选宇宙 |
| 9 | `event_window_*` / `teacher_anchors` | 1 句事件窗裁决 + 报告日后 7 个自然日事件表（股指期货交割由组装器另行推算）；老师核心锚点与指数关键点位按 [teacher-anchors.md](html-report-template/teacher-anchors.md) 整理 |

主会话取材优先级：

- **P0**：总裁决、active 持仓变化/失效条件、影响结论可信度的关键缺口（必须默认可见）。
- **P1**：相对前日有效变化、多来源冲突、服务次日确认/证伪的证据（正文预算内可见）。
- **P2**：无变化存量、完整历史、原始明细、正常运维状态与方法说明（进入折叠证据层；重复解释不进入任一层）。

## 口径基线（必带进 subagent prompt）

### 单位换算

| 接口 | 字段 | 单位 → 亿 |
| --- | --- | --- |
| tushare `index_daily` | `amount` | 千元 → 亿 = `/1e5` |
| tushare `sw_daily` | `amount` | **万元** → 亿 = `/1e4`（与 `index_daily` 不同） |
| tushare `top_list` / `top_inst` | 金额 | **元** → 亿 = `/1e8` |
| tushare `fund_share` | `fd_share` | **万份** → 亿份 = `/1e4` |
| tushare `moneyflow_ind_ths` | `net_amount` | 打印一行核对量级 |

### 两市成交额口径

- **综指口径 = 上证综指 `000001.SH` + 深证综指 `399106.SZ`**（禁止用深证成指 `399001` 替代全深市）。
- 库内口径常量指回 `scripts/services/market_timing/constants.py:MARKET_AMOUNT_INDICES`。复盘取量能一律用镜像综指口径自算，再与库内值互证。

### 其他固定口径

- **微盘股**：通达信 `880823.TDX`（pytdx 专路）；历史中证 2000 `932000.CSI` 保留原身份，不拼接为微盘股。
- **平均股价**：通达信 `880003`（镜像不可取，用库内 `market_timing_signal.avg_price` / pytdx 专路）。
- **字段名**：`ths_daily` 无 `amount` 列；`sw_daily` 涨跌幅列为 `pct_change`；`index_daily` / `daily` 为 `pct_chg`。
- **ETF 净申赎**：`fd_share` 份额差（万份 → 亿份）× 当日收盘价，统一命名为「净申赎估算额」，不得写成二级市场「资金净流入」。
- **ETF 宽基互斥归属**：先确认核心宽基，再按 `A500 → A50 → 中证500 → 中证1000 → 沪深300 → 科创族 → 创业板 → 上证50 → 中证/国证2000 → 其他核心宽基` 单一归属（`A50` 用 `A50(?!0)`，`中证500` 不得命中 `A500ETF`）；行业/主题/红利衍生指数不混入核心宽基；家族行之和须与核心宽基合计对账；主题方向重叠须显式标注「独立观察、不参与加总」。
- **ETF 拆分还原**：遇份额跳变 + 价格近似等比落位（如 512480/515880/588170/562590/515070/159995 等），确认拆分比后按拆后口径还原有机份额变化并计入合计；仅拆分比无法确认时整票剔除并标缺口。
- **龙虎榜**：`top_inst` 同席位跨买/卖榜须按指纹去重；单日段与多日段不可直加。
- **分页底线**：镜像 `index_member_all` 与 `daily` 按 2000 行/页静默截断，必须 offset 循环至空页，不得用 `len < limit` 判停。

## 第 1 路专项检查

### 指数趋势、动能与量价

第 1 路先读 [index-analysis.md](index-analysis.md)，与下方日线 MA 死叉检查及分钟 sidecar 同步执行：逐指数输出 MA5 方向、日线 MACD（124 开放日预热，保留末 5 日）、同源 5 日量价、同指数 60 分钟对照与确认/解除条件；正文合并为综合摘要，数值表入 ① 折叠证据。国证 2000 分钟代理不得与通达信微盘股或历史中证 2000 日线合并为同指数共振。

### 日线 MA5 / MA10 死叉风险（第1路固定检查）

①大势固定检查各大指数（至少上证、深成、创业板、科创50、通达信微盘股 `880823.TDX`、平均股价 `880003`；若另列沪深300/上证50/中证500/中证1000 亦逐一检查）的**日线 MA5 是否即将死叉 MA10**，不可用分钟均线替代：

- 取截至事实日 `F` 最近 11 个完整开放日收盘（与交易日历一一对应），比较用未四舍五入值，输出今日/前日 MA5、MA10、归一化差距 `100×(MA5/MA10−1)`、点数差 `MA5−MA10` 及其日变化。
- 区分状态：由线上/相等转为严格线下 =「本日死叉」；此前已在线下 =「死叉后仍在线下」；相等 =「贴线」（不算死叉）。
- 「即将」采用唯一机械情景试算：当前 `MA5 > MA10` 时，假设下一开放日收盘等于今日收盘（滚动移除旧值）试算得 `MA5 < MA10`，标 `[判断] 次日平收情景死叉预警`；仅收窄未死叉写「收敛中，平收情景未死叉」，不得凭肉眼宣称即将死叉。缺日或异常标「未计算」并进 `ops`。

### 大势、大类资产与外汇掉期（第 1 路 → `s1`）

- 大类资产读 `daily/<F>/post-market.yaml.raw_data` 的 `global_indices / global_indices_apac / us_china_assets / commodities / risk_indicators`；缺 `as_of` 时标 `fetch-only` 并可见写「源交易日缺失」。仅 2026-07-27 以前或跨资产块确缺的旧归档允许回退同日 `pre-market.yaml.market_data` 并在 `ops` 明示。
- `raw_data.cross_asset_quotes`（布伦特 CFD、美元指数 DXY、XAU/USD）由组装器自动附表；原表保留 WTI 与 COMEX 黄金。
- 人民币即期（`raw_data.forex.usd_cny`，中国货币网买卖算术中值，非中间价/收盘价）与 1Y C-Swap（`raw_data.fx_swaps.usd_cny_1y`，16:30 定盘、Pips、全价、报价/交易来源）分列。具体 DOM 与趋势图硬门见 [HTML 报告模板](html-report-template/README.md#大势大类资产与外汇掉期硬门)。

### 指数周/月均线与 15/30/60 分钟结构

- **周/月均线**：只读库内 `market_timing_signal`（`ma_state_json` / `ma_events_json`，口径指回 `scripts/services/market_timing/ma_state.py`），不在复盘重算。`s1` 默认可见**仅占 1 行**（位置 + 方向 + 最多 2 条按 🔴 > ⚠️ > 🟢 排序的翻转事件），其余明细进折叠层；`ma_events_json` 为空是当日无事件（非缺口），`ma_state_json` 为空才记 `ops`；标 `[判断]` 且禁止给买卖建议。
- **15/30/60 分钟结构**：运行 `build_index_intraday_manifest.py <R> --trade-db <db> --output <tmp>/index_intraday_<R>.json`（固定六指数：上证 `1/000001`、深成 `0/399001`、创业板 `0/399006`、科创50 `1/000688`、国证2000 代理 `0/399303`、平均股价 `1/880003`，pytdx category `1/2/3` 各取 `400/300/240` 根）。默认可见只注入 1 句跨周期传导结论，18 组明细统一放折叠表；缺源部分保留并记 `ops`，严禁用日线或其他指数补位。

## 龙头与新高专项契约

### 容量中军独立筛选（硬契约）

「容量中军」是成交容量身份，必须先过当日全市场成交额门槛，再评估量价健康度；`trend_leader_pool`、`leader_tracking`、`daily-leaders` 或老师点名均**不得**替代成交容量筛选宇宙。

| `tier` | 必须同时满足 | 报告归属 |
| --- | --- | --- |
| `core` | 当日全市场成交额排名 ≤ 30 且归属申万二级方向排名 ≤ 2 | ⑤「容量中军健康度」正文裁决（有变化时）与折叠健康表 |
| `candidate` | 当日全市场成交额排名 31～50 且归属方向排名 ≤ 2 | ⑤折叠健康表，显式标「候选」 |
| 不合格 | 上述两档均不满足 | 另放「趋势池历史代表（含当日退池）」或 ②「辨识度票」，禁止使用「旧池中军」标签 |

- 主会话选定 1～3 个申万二级方向后，必须调用 `build_capacity_manifest.py` 生成 `capacity_<R>.json`（禁止 Agent 手算或篡改 sidecar）：

```bash
scripts/project-python .agents/skills/daily-review/references/html-report-template/build_capacity_manifest.py \
  <REPORT_DATE> --as-of <FACT_DATE> \
  --direction <申万二级方向1> [--direction <申万二级方向2>] [--direction <申万二级方向3>] \
  --output <scratchpad目录>/capacity_<REPORT_DATE>.json
```

- 近 5 开放日入 Top50 次数只表示连续性，不能反向补足当日容量资格；helper 失败时保留失败 sidecar 并在 ⑤ 输出 `missing-data` 且在 `ops` 披露。完整 DOM 字段校验见 [HTML 模板](html-report-template/README.md#容量中军元数据硬门)。

### 历史新高结构（硬契约）

⑤中的「历史新高结构」固定指**前复权滚动 60/120/250 日新高**（非 `daily_new_high_stats` 全历史高水位），由 helper 只读最近 251 个开放日 `daily.high × adj_factor` 计算：

```bash
scripts/project-python .agents/skills/daily-review/references/html-report-template/build_new_high_structure_manifest.py \
  <REPORT_DATE> --as-of <FACT_DATE> \
  --output <scratchpad目录>/new_high_<REPORT_DATE>.json
```

- 默认正文 1 句结构裁决，折叠层展示双日 60/120/250 计数、60 日行业 Top3/CR3、名单延续率与最多 5 只代表票（代表票仅通过容量 sidecar 时才可标 `core/candidate`）。DOM 校验见 [HTML 模板](html-report-template/README.md#历史新高结构硬门)。

## 红线与禁用（写进每路 prompt）

- **北向资金维度一律不采**；股通席位仅作单票承接事实，不升格为市场级维度。
- 全程标注 `[事实]` / `[判断]`；不做买卖建议、不预测目标价、不将 `[判断]` 伪装成 `[事实]`。
- 只读取数：`sqlite3 "file:<db>?mode=ro"` 纯 SELECT，SQL 禁含 `REPLACE`；查表前先 `PRAGMA table_info`。
- 镜像脚本样板：`load_dotenv('scripts/.env')` 取 `TUSHARE_TOKEN`；`api = ts.pro_api(token); api._DataApi__http_url = 'http://tushare.xyz'`。沙箱无法直连 eastmoney 时板块/指数历史走 Tushare 镜像。

## 精简 HTML 输出契约

### 固定 chunks、anchors 与展示顺序

展示路径固定为：`速览 → 三位一体重点因子 → ⓪前日判分 → ①–⑦ → 老师观点 → 行业信息 → 认知对照 → ⑧次日计划 → 数据缺口`（已移除「仓位环境与纪律参考」和独立「次日推演」）。7 个 chunk 与 15 个锚点按精确顺序各出现一次：

| chunk | 固定 anchors | 正文归属 |
| --- | --- | --- |
| `head` | `tldr`, `factor` | 首屏一句总判断 + 6 个 KPI + 三栏聚焦（关键变化≤3 / 最重要反证1 / 明日核验≤3）；三位一体重点因子 |
| `s0` | `s0` | ⓪前日判分 |
| `s1` | `s1` | ①大势（境内大盘 + 大类资产 + 外汇掉期 + 增量资金） |
| `s2` | `s2` | ②板块 |
| `s456` | `s3`, `s4`, `s5`, `s6` | ③情绪、④风格、⑤龙头、⑥节点 |
| `s7t` | `s7`, `teachers`, `industry`, `cognition` | ⑦持仓、老师观点、行业信息、认知对照 |
| `s8ops` | `s8`, `ops` | ⑧次日计划、数据缺口 |

每节默认「**1 句裁决 + 最多 3 条关键证据 + 1 条证伪或缺口**」，无新增写一行、不生成空表（下方不可精简模块除外）。宽基 ETF 归 ① 大盘，主题 ETF 归 ② 板块，④ 风格不重复。同一结论最多出现两次：唯一归属章节完整解释（`id="claim-*"`）+ 最多 1 处锚点短引（`data-claim-ref="claim-*"`）。

### 不可精简保留清单

下列模块即使无新增也必须保留模板规定的结构化三态（`v1 / none / missing-data`），禁止静默省略；具体 DOM 属性与自动注入责任均以 [HTML 报告模板 · 组装与硬校验](html-report-template/README.md#组装与硬校验) 为准：

- **①大势**：大势/跨资产/外汇/掉期综合裁决、五类跨资产表、人民币即期 + 1Y C-Swap 表与双图、六指数 15/30/60m 结构、日线 MA5/MA10 与指数动能检查、指数缺口修复、增量资金渠道推断。
- **②板块**：集中度裁决与表、申万二级趋势标签（MA144/MA233/价量共振）、成对主升/主跌辨识度矩阵、全行业交易拥挤度、研报覆盖趋势（31 行业）、题材启动、题材反馈四列对比表、行业增量与调整风险、盘面跟踪摘要、板块涨跌明细（折叠）、板块推演 11 项模板。
- **③情绪**：情绪梯队裁决、情绪核心生命周期 v2 + 最高连板 20 日图、情绪变化五段卡、断板/核心/成交额 Top20 三类 20 日反馈趋势、连板股票池 20 日趋势、市场连续跌停名单、异动监管与断板股次日反馈、断板反包候选 PK 榜。
- **④风格**：风格裁决、板型宽度（10/20/30cm + 北交所）与异动汇总、低价股（≤10 / ≤5 / 5–10 元）赚钱效应、中字头赚钱效应、断板赚钱效应聚合摘要（不复制逐股表）、全部机构席位主表 + 单向席位精简辅助表。
- **⑤龙头**：容量中军独立健康表、滚动 60/120/250 日新高结构、趋势主升研究证据（`trend-leader/<F>.review.json`）、龙头接力 5 项模板。
- **⑥节点**：未来 7 个自然日事件窗、股指期货交割提醒、情绪高度突破节点联动。
- **老师 / ⑧**：老师核心锚点与指数关键点位（分组摘要 + 折叠全表）、⑧次日验证条件清单。

### 预算与拒绝策略

| 区域 | 非空白字符 | 表格 | 表格行 |
| --- | ---: | ---: | ---: |
| `tldr` | ≤ 500 | 计入正文 | 计入正文 |
| 默认可见正文 | 目标 ≤ 6,000，硬上限 10,500 | ≤ 12 | ≤ 80 |
| 折叠证据层 | ≤ 40,000 | ≤ 60 | ≤ 400 |

（注：自动注入的反馈趋势来源表、行业调整风险表与对账全行业增量表按组装器规则单独核算附加预算。）超限、Claim 悬空/重复、锚点异常、sidecar 错位或存在外部静态依赖时，组装器拒绝落盘并定位责任章节，不得自动删字。

## 常见交叉裁决点（主会话汇总必查）

- **成交额三口径冲突**：库内值 vs 板块路占比反推 vs 同类日路 → 一律以镜像综指口径自算值仲裁。
- **同类日基率判分**：前日预埋 T+1 基率方向 vs 当日实际，逐指数命中/落空 + 左尾条件是否触发。
- **矛盾证据对齐**：龙虎榜席位 × ETF 申赎（常滞后盘面一日）× 相关性 × 情绪四路是否自洽。
- **持仓 thesis 失效条件核验**：`holdings` active × open `trade_thesis` 逐条重算失效线；残留行标数据缺口，清理须用户确认。
