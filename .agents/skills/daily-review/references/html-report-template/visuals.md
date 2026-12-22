# 每日复盘图形层规范（15 类面板与日期契约）

正式多 Agent HTML 采用「顶部摘要图（如已生成）→ 15 类章节证据图表 → 折叠原始证据」布局。本文件为图形层、休市日期契约与身份来源的唯一真源。

## 现行面板边界与已停用项

- **固定 15 类图形面板**（与 `review_visuals.js` 注册表一一对应）：`breadth`、`index-matrix`、`sectors`、`sector-limits`、`sector-heatmap`、`break-distribution`、`ladder-flow`、`style-feedback`、`institution-flow`、`capacity`、`new-highs`、`new-high-flow`、`calendar`、`checks`、`coverage`。
- **板块内部涨跌明细**：已撤掉独立大图，`sector-breadth` 不再作为图形面板；原成员、上涨/平盘/下跌、无行情、涨停及来源保留在 ② 默认收起的「板块涨跌明细与覆盖」（`data-review-evidence="sector-breadth"`）。正文仅在同一批股票、可比前日口径及覆盖已核验时概括上涨占比变化与核心/成员同步度，缺可比数据不新增强弱判断。
- **已停用图形（禁止重新生成）**：
  - `limit-timeline`（涨停时间轴：首次与最后封板）已删除。
  - `sector-core-linkage`（板块核心联动卡片/覆盖色块/明细）已停用，仅保留历史来源与旧归档核验能力。
- **模块呈现风格**：默认先给实际结果、关键数字、短图例、事实日期、分母与覆盖缺口；长口径、技术状态与完整逐股名单收进原生折叠区，不用长段方法说明冒充分析。

## 休市与开放日日期契约（R / F / C）

| 日期 | 含义与硬门 |
| --- | --- |
| `R` / `report_date` | 用户要求的复盘日；文件名、未来七日事件窗口、待验证清单使用 `R` |
| `F` / `fact_date` / 源 `as_of` | 经完整本地 SSE 交易日历核验的最近开放日；开放日必须 `F = R`，来源失败不得跨日回退；仅逐自然日完整证明 `F` 开放且 `(F, R]` 全休市时才展示 `F` 历史行情（不靠周六/周日猜测，日历缺口标来源失败） |
| `C` / `classification_as_of` | 优先使用实际 `F` 申万二级成分快照；仅休市复盘且 `F` 快照完全缺失时允许采用 `R` 快照回看，行业图标 `partial` 并明确标「非历史成分回放」；已存在的失败 `F` 快照不得覆盖，当前名称不能补证历史梯队资格 |

### 生成顺序与对账要求

1. 正式 `assemble_report.py ... --trade-db <数据库>` 通过 `services.review_visual_context` 只读核验 SSE 日历并确定 `F`。
2. `build_index_intraday_manifest.py R --trade-db <同一数据库> --output <TMP>/index_intraday_R.json` 自动取 `F` 的 18 组分钟线（`report_date=R`、`as_of=F`，末根须为 `F 15:00`，不改写旧文件日期）。已有 `F` 完整分钟 sidecar 时可显式传入 `--index-intraday-manifest <F归档路径>` 复用，保留原 `source_report_date` 与 SHA256，不覆盖 `R` 的失败尝试。
3. 容量与滚动新高生成器传 `R --as-of F`；`visual_identity_sources_R.json` 的 U/ST、daily、逐日题材榜使用实际事实日期键（至少准备截至 `F` 的 5 个开放日）；成分键及 `as_of/fetched_at` 使用 `C`。
4. chunk 中板块涨跌段 `data-viz-as-of`、集中度表、容量表、滚动新高表、日线 MA 对照表均标 `F`（日线表兼容表头 `指数`、`收盘/涨跌%`、`MA5/MA10`；容量兼容带「收盘/MA5」标签的均线数值并展示「股票名称＋代码」）。
5. 断板分布读取 `daily/F/post-market.yaml`；风格开盘统计读取严格上一开放日归档的 `premium_backfill` 并独立核验其 `prev_date/trade_date`（不以人气股回执代替），缺失组不补零。
6. Python 直接调用 `render_report / attach_identity_flows / validate_report / write_report` 时，须传入同一份 `visual_context`，归档图形同时传 `market_snapshot`；`load_chart_market` 的 `previous_date` 使用已校验新高 manifest 开放日窗口倒数第二日。未显式传上下文的旧调用只允许同日数据。

## 生成机制与红线边界

- `assemble_report.py` 的 `attach_visuals` 自动内嵌 `review_visuals.css` / `review_visuals.js` 与 `review_reading.css` / `review_reading.js`：本地单文件、零网络/CDN、无外部图表库、无浏览器存储或业务写入。
- 图表只投影报告已核验的表格与来源，不产生额外判断或综合评分；JS 关闭时原文仍可完整阅读。
- 缺值、错日、来源失败不补零；休市图形同时标 `F` 与 `R`。每图带「查看依据」自动展开对应证据，不破坏全局搜索、证据开关与 15 章导航。
- 逐股明细默认展示「股票名称＋代码」；名称须匹配该事实日股票身份，缺失或冲突写「名称待核」，不得只给裸代码或复制旧日报名单。
- 模板变更不自动改写历史正式报告；更新已交付报告须获用户授权并先保留副本。

## 十五类图形与输入契约

下表「同日 / 当日」行情均指已核验事实日 `F`；事件窗口用 `R`，行业与名称快照用 `C`。

| # | 章节 | 面板 ID | 输入来源 | 表达与限制 |
| --- | --- | --- | --- | --- |
| 1 | 速览 | `breadth` | `.kpi .k/.v/small`（上涨家数 `占X% · 昨Y%`、非 ST 涨停/跌停与 `昨N`、两市成交额） | 上涨占比固定 0–100%，数量零起点；成交额独立列，不由涨跌幅倒算昨日额 |
| 2 | ①指数 | `index-matrix` | `table[data-index-intraday-structure="v1"]` 行属性 + 日线 MA 折叠表 | 15/30/60 分钟收盘相对 MA5；日线单列 MA5 相对 MA10，不混同、不替换国证 2000 代理身份 |
| 3 | ②板块 | `sectors` | `data-sector-concentration="v1"` + 带显式收益契约的事实段 | 涨跌段须带 `data-viz-measure="sector-daily-return-pct"`、`data-viz-as-of`、`data-viz-kind="fact"`、`data-viz-source-status="complete\|partial"`，文字以 `[事实]` 开头；浓度列取第 6 列百分点变化，无显式契约时仅绘浓度图标 `partial` |
| 4 | ②热门涨停 | `sector-limits` | 双日完整 U/ST 名单 + 分类日 `C` 申万二级快照 | 按当日涨停数排序展示前排（全量可展开），今日条形按 10cm/20cm/30cm 常规板型拆分并保留昨日空心对照与首板/连板明细；复用 `price_limit` 口径，未知板型单列、含未分类项并守恒；热门不等于主线 |
| 5 | ②五日热力图 | `sector-heatmap` | 近 5 开放日 U/ST 回执 + `C` 申万二级快照 + 逐日 `limit_cpt_list` 原榜 | 支持「申万行业／热门题材」切换，默认今日前 10（可展开全量）；点击格子显示名称＋代码；失败日灰显，空完整源才为 0；题材可重叠不可跨行加总 |
| 6 | ③断板分布 | `break-distribution` | `data-board-break-feedback` 逐股开盘/收盘属性 | 固定横轴切换开盘/收盘，均值/中位按展示精度复算；缺值不补零 |
| 7 | ③梯队去向 | `ladder-flow` | 昨日固定涨停身份集、双日 U/ST、当日日线与名称快照 | 固定昨日名单为分母，晋级须高度 +1；缺名称/停牌待核与资格变化另列，不混入今日新首板 |
| 8 | ④风格承接 | `style-feedback` | evidence 内表头 `组别 / 样本 / 开盘均值 / 中位 / 高开率` | 零轴点图（●均值 / ◇中位），保留来源组 → 反馈日说明，非收盘收益 |
| 9 | ④机构席位 | `institution-flow` | `data-institution-flow="v1"` 全部机构主表 | 净买/净卖正负零轴图，单日与多日分开切换不混加；仅代表主表 Top 样本，非全机构合计；「机构专用」称席位不称家数；缺净额不由买卖补算 |
| 10 | ⑤容量矩阵 | `capacity` | `data-capacity-health="v1"` 中 `data-tier="core"` 行 | 前复权收盘相对 MA5/10/20/60/144/233（↑/↓/—），显示值相等标「≈待核原值」；Top50 为连续性非趋势分 |
| 11 | ⑤滚动新高 | `new-highs` | `data-new-high-structure="v1"` 双日 60/120/250 日计数 | 前日/当日同轴零起点；盘中新高、三窗口重叠不可相加；缺失无条形 |
| 12 | ⑤新高变迁 | `new-high-flow` | 正式新高清单双日股票身份 + 名称快照 | 60/120/250 日窗口切换，交集/昨日退出/今日新增均列「名称＋代码」；退出不等于趋势破坏 |
| 13 | ⑥事件轴 | `calendar` | `table[data-event-window="v1"]` | 报告日后 7 个自然日（每日最多 3 项 + 另 N 项说明）；未来事件不追加事实判断 |
| 14 | ⑧验证卡 | `checks` | `section#s8` 直接子层 `ul/ol > li` | 原文条件卡统一保留待验证，不自动勾选或推导交易动作 |
| 15 | ops 覆盖 | `coverage` | 各模块 `data-as-of` / `data-source-status` | 分项展示完整/partial/失败/滞后，不合成综合完整率 |

**移动端趋势小图降级（`review_reading.js`）**：屏宽 `≤ 700px` 时，成交榜反馈、断板反馈、核心反馈、最高连板、外汇、低价股、连板池七类宽趋势图自动转为单指标纵排小图并支持触控选日（桌面与打印保持原图）。逐日数值表必须保留在本页折叠证据中，不得仅放外置附件。

## 身份图形来源（`visual_identity_sources_<R>.json`）

主会话由程序序列化 provider 原始回执至 scratchpad，不手编计数：

- **键结构**：双日及近 5 开放日 `YYYYMMDD_U`、`YYYYMMDD_st`，当日 `YYYYMMDD_daily`、`YYYYMMDD_identity`，以及逐日 `YYYYMMDD_theme_ranking`。
- **分页与底线**：`U/st/daily` 保存 `api/params/status/rows/pages`（offset 每 2000 递增至末页为空、日期匹配、代码唯一）；`daily` ≥ 4000 行，`st` 非空。优先复用同事实日既有完整归档并记文件路径/SHA。
- **`identity`**：取分类日 `C` 的 `index_member_all`（`api/status/as_of/fetched_at/rows`，`is_new=Y`），重复同分类折叠，缺映射/冲突记一次未分类；明确带「退市」的旧 `Txxxxx.SH` 不入当前 A 股宇宙。`in_date/out_date` 是成员关系日期，非上市/退市日。
- **热门题材视角与股票名称**：
  - `YYYYMMDD_theme_ranking` 只读导出 `raw_interface_payloads` 原包（保留原 `payload_json` 使 SHA256 与 `payload_hash` 一致），严格校验事实日、排名 `1..N` 与计数；未收录不生成 counts 键（UI 标「未录」，不补 0），整日失败为 `null`（标「缺」）；原榜含泛概念及少量行业，不声称剔 ST，状态为 `partial`。
  - 热力图点击显示名称与代码，分层呈现同日 `ths_member` 抽样成员（仅 `is_new=Y` 确认为部分成员，`N` 排除，缺失单列未核验关联并标抽样覆盖）和同日 `limit_list_ths.lu_desc` 原因涉及股票（保留原原因与公开匹配规则，不视作完整成员）。晚于事实日的成员不得回填历史；原榜计数不变，未匹配 ≠ 0，来源失败显式保留。
- **只读重算与校验**：`review_sector_visuals.py` 与 `review_theme_visuals.py` 仅内存重算、不取数写库；`validate_report/write_report` 将内嵌 `review-identity-data` 与原始回执逐项对账，不接受手填 JSON 替代。

## imagegen 摘要图（可选）

仅在用户要求或明确授权时生成，校对关键字与数值后存至 `data/reports/review-images/<R>/`：

- `01-复盘摘要.png`（默认展示）、`02-结构分化.png` / `03-验证条件.png`（折叠展示），完整提示词留同目录，保留 `[事实]/[判断]`，不生成虚构 K 线或目标价。
- 组装器只读取上述精确路径并内嵌 PNG；无图不阻塞、不复用旧日图片、不自动调用生图。

## 验证清单

1. 定向测试：

```bash
scripts/project-python -B -m pytest -q \
  scripts/tests/test_review_theme_visuals.py \
  scripts/tests/test_review_sector_visuals.py \
  scripts/tests/test_review_identity_flows.py \
  scripts/tests/test_daily_review_visuals.py \
  scripts/tests/test_daily_review_html_report.py \
  scripts/tests/test_review_weekend_visuals.py \
  scripts/tests/test_daily_review_index_intraday_manifest.py
```

2. 浏览器验收（不可仅以退出码或面板数量替代）：核验全部 **15 个面板**的数据映射、日期、缺值不补零、热力图行业/题材切换、新高窗口切换、机构单日/多日切换、搜索、来源跳转及 `1440 / 768 / 390px`（含窄屏单指标趋势图）与深色/打印可读性。浏览器不可用时须在交付报告中明确声明限制。
