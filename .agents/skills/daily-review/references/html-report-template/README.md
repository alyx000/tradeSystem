# 盘后复盘 HTML 报告模板

2026-11-17 板块广度展示更正（优先于旧16面板要求）：撤掉“板块内部：上涨、平盘与下跌”独立大图，`sector-breadth`不再作为图形面板，固定图形为15个；原成员、上涨/平盘/下跌、无行情、涨停及来源仅保留在②默认收起的“板块涨跌明细与覆盖”。正文只在同一批股票、可比前日口径及覆盖已核验时概括上涨占比变化、核心与其余成员是否同步；缺少可比数据则不新增强弱判断。题材四列表、行业/题材热力图及其余图形保留，原始事实不删除，不新增采集或业务写入。

2026-11-17 跨日验证、缺口及手机趋势图：`attach_visuals`自动内嵌`review_reading.js/.css`，只投影本页原始证据，无网络请求、业务写入或评分。⓪每份来源表独立按原条件结果汇总，待定义/待核验不算未满足；复合状态另组并保留原文。⑧按原验证时点分组，保留ID、日期、原条件、满足/失效标准及原表跳转，不自动回填结果或合并命中率。结构或表头无法识别时保留原表。

缺口区新增“缺口—影响—章节证据”卡，仅映射已有明确缺失状态；所有原说明保留在完整清单中，未映射缺口不能删除。模板摘要分别显示完整、部分整理、待验证、待填写、缺少资料，不能将未填当条件未成立。

手机宽度≤700px时，成交榜反馈、断板反馈、核心反馈、最高连板、外汇、低价股、连板池七类宽图转换为单指标纵排小图，提供可触控日期选择与当天数值/样本/状态。桌面和打印保留原图。反馈比例轴固定0–100%及50%参考线；缺失断线、部分覆盖空心点，数量与金额覆盖独立。低价三组颜色/线型上下图一致，仅连接完整点，逐日重新分组口径保留。外汇即期独立标记，交易来源用方点/虚线、来源切换虚线，变化幅度沿用首个共同有效基准日。源表不可核验则保留原图并提示，不能由图片猜数；逐日数值表必须保留在本页折叠证据，长逐股名单可外置附件。旧报告只另存预览。离线DOM/数值验证不等于实际手机截图验收；浏览器不可用时明确说明限制。

断板反包当前仅PK排名：新10列表为PK名次＋加权分参考＋分支，不含加权名次或分歧标记；全员PK，按逐场胜负重算总胜场/完整组内交手及共享名次。PK未完赛不退回加权榜；旧10/11列双榜格式仍兼容。覆盖收据与partial/ops保留，见`docs/board-break-rebreak.md`。

2026-11-16 断板反包v3沿用PK附加证据覆盖收据硬门；行业缺口保守范围和一价占比下限可参与PK，partial仍进ops，不因已有程序裁决隐藏缺口。v2及更早格式保持兼容，见`docs/board-break-rebreak.md`。

2026-11-16 阅读优化（覆盖旧的题材前三长摘要）：`theme_feedback.render_html`自动生成全部来源题材四列表及固定分母细条，原量能/分板型/逐股统计保留折叠；chunk禁止重复制作`theme-feedback-reading-guide`。中字头与低价图默认显示筛选口径和有效样本，部分覆盖不得报作全量。

首屏仍由主会话撰写head chunk：在`tldr`内依次安排`.reading-verdict`一句总判断、原数字卡和`.reading-focus`三栏（今日关键变化最多3条、最重要反证1条、明日核验最多3条）；移动端自动纵排。摘要只引用正文已核验数字/判断，附对应章节跳转，不能凭排序自动生成判断。上涨比例数字卡标明分子/分母及样本范围；“全部日线”与“剔ST等后的市场基准”分别命名。完整因子理由归factor、断板解释归③、条件全文归⑧；④仍保留现有受校验的默认可见断板摘要，不再额外人工重复长解读。其他引用尽量短引，不删除固定图表/前日锚点/来源。此为生成要求与样式支持，不宣称组装器会自动选择重点或反证。旧报告不批量重写，预览使用独立输出文件。

2026-11-16 断板反包PK v2报告必须带“PK附加证据覆盖”收据；涨停路径或板块证据部分覆盖/缺失保留排名并进入partial/ops，旧版本仍兼容。带动板块未计算为显式能力边界，不单独作为运行失败。见`docs/board-break-rebreak.md`。

2026-11-16 断板反包双榜兼容旧10列与新增“入选分支”的11列盘后清单。反包后再断板候选保留昨日实际1板，另展示前段连板高度；未标明反包分支的1板仍拒绝。新分支缺源保留已核验候选和partial/ops，不能伪造空榜。规则见`docs/board-break-rebreak.md`。

2026-11-10 题材反馈默认简洁格式：②用一张“题材｜昨天涨停｜今天上涨｜其中再涨停”对比表，附上涨占比细横条，覆盖全部有来源题材；复杂指标与逐股证据折叠。覆盖下文旧的最多3题材长摘要要求，详见[生成与验收规范](../theme-feedback-display.md)。此项为Agent交付要求，不宣称已改动底层渲染器。

2026-11-08 手写复盘闭环：按[执行规范](../handwritten-review.md)在⓪回收昨日条件ID，在②／③／⑤按唯一归属保留固定对象反馈，在⑧明确次日条件；长表折叠，不新增导航锚点，不替换固定图表。独立原文和事后整理见 `data/handwritten-review/index.html`。这是主会话生成及交付检查要求，未新增组装器自动行情回验；条件未定义、来源缺失、身份或数值冲突均显式待核，不把事后整理伪装成事前标准。

2026-11-05 用户停用“板块核心联动”：当前11-04报告移除该模块，后续正式HTML与盘后Markdown不再生成卡片、明细或相关缺口提示。保留历史来源、分析器和旧归档核验能力，不改最票名单；该附加模块不属于固定16类图表，其他图表与题材反馈保留。此条优先于下方旧展示要求。

2026-11-04 中字头赚钱效应：既有20:00 post复用全市场行情和事实日名称快照，统计简称以“中”开头的非ST/退市/B股；强势前三与上涨容量前三作为[判断]核心观察，同值并列、缺源暂停排名。随原盘后信封保存并在正式复盘④来源重算展示；不自动写人工最票/关注池/计划、不新增调度或推送。见 `docs/zhong-prefix-effect.md`。

2026-11-03 板块延续与量能背景：②的既有`data-theme-feedback`同时对照昨日涨停分布、固定昨日样本今日反馈及当日题材成员量能，来源为`teacher_notes#1108`。正文最多3题材，完整对照折叠；市场/题材放缩量、成交份额、不同覆盖分母与两份成员日期分开。掉榜不判转弱，市场partial不判断全市场放缩量，量能缺源不抹掉有效反馈；来源签名同时绑定`theme_feedback`和`theme_launch`。不新增采集、评分或业务写入。见仓库`docs/theme-launch.md`。

2026-11-02 图形化补充：用户要求板块核心联动与机构席位也用图。核心联动在原证据卡内按归档板块/角色展示股票状态卡与覆盖色块，严格区分已核验走弱、已核验未触发、待核验，不用未知填强弱。机构席位增加净买/净卖图，单日与多日累计分开切换，名称＋代码、完整买卖净与来源可查；只代表原主表展示样本，不是全机构合计。基础面板由15增至16（新增institution-flow，已删除的limit-timeline仍不生成），不增加导航锚点；长口径与明细默认折叠，手机可读。

2026-11-02 最新展示偏好：用户删除“涨停时间轴：首次与最后封板”，今天及以后HTML均不再生成该面板；固定图表由16类改为15类，其余图形保留。题材启动、板块核心联动等模块默认先给实际结果；缺源/未计算只留简短中文说明，技术状态、计算口径和出处放可展开依据，不用长段方法说明冒充分析。此条优先于下文旧16面板/时间轴展示约定；来源事实及历史原始归档保留。

2026-11-02 用户要求以后固定展示③“市场连续跌停股票”。由第3路核验后写入s3 chunk，默认摘要＋完整折叠名单，包含名称/代码、连续天数、起始日及来源；真实无名单和`partial/source_failed/not_computed`分开表达。主会话交付前必须检查，当前不是组装器自动计算或新增机器硬门；不增加图表/导航数量。见[连续跌停固定项](../consecutive-limit-down.md)。

2026-11-02：②板块区增加 `data-theme-launch` 题材启动证据卡，由正式组装器读取 `raw_data.theme_launch` 并复算来源；前10题材按成员快照独立统计10/20/30cm与身位、量价。禁止chunk手写，缺口进ops，休市须核验日历且保留事实日，不回填历史成员。详见 `docs/theme-launch.md`。

2026-11-02 用户固定要求：每日 HTML 必须生成“老师核心锚点”和“老师提到的指数关键点位”。第9路读取本次原文、主会话准备 `teacher_anchors_<REPORT_DATE>.html`；正式组装器核对所选数据库的 note ID、归档日和引文后，在老师章节生成默认可见的分组摘要；两张完整表与来源原文默认折叠（2026-11-03精简偏好）。保留确认条件、观点日期、不同老师分歧与转写待核；缺源明确显示，不把旧观点冒充今日事实。详见 [老师锚点与指数点位规范](teacher-anchors.md)。


2026-11-02 周末/休市图形修复（优先于下方“同日报告日”旧描述）：正式组装器和分钟 sidecar 生成器通过 `services.review_visual_context` 只读核验完整 SSE 交易日历，区分报告日 R、最近事实日 F、成分快照日 C。开放日 F=R，来源失败不回退；只有逐自然日完整证明 F 开放、(F,R] 全休市，才展示 F 的历史行情。日历缺失不猜测。分钟/容量/板块/新高/反馈图按 F 校验，事件日历与待验证清单仍按 R。行业优先 F 快照，缺失才允许采用 R 快照回看并显式 partial/非历史成分回放；已存在的失败 F 快照不得被覆盖，当前名称不能补证历史梯队资格。正式归档与原始回执日期不改写。容量兼容带“收盘/MA5”等标签的均线数值，并显示名称＋代码。断板分布读取 F 盘后归档；风格图读取严格上一开放日的 premium_backfill 并核验其自身来源/反馈日期，不依赖人气股回执，缺失组不补零。交付需检查16面板实际数据和交互，不只检查面板数量；详见 `visuals.md` 的日期契约与验收。


2026-10-30 热门题材视角：五日热力图增加“申万行业／热门题材”切换，题材使用逐日 `limit_cpt_list` 原榜聚合，默认今日原榜前10。原始信封/哈希/日期/排名/计数对账；未收录≠0、失败≠部分覆盖；泛概念及少量行业保留原榜口径，不声称剔ST。无完整当日成员归档时不编股票名单；多标签不能跨行加总。详见模板 `visuals.md`，同步 `review_theme_visuals.py` 与专项/浏览器验收。

2026-10-30 三图追加：正式HTML扩展为16类图形，②板块增加最近5开放日涨停数热力图、有效交易样本涨跌分布和首次/最后封板时间轴。五日U/ST回执优先读既有完整归档；统一报告日申万二级分类、缺源不补0、无行情不算平盘、ST名单与名称并集差异披露、五位封板时刻规范化，连线不表示持续封板。源契约见模板 `visuals.md`；同步 `review_sector_visuals.py` 与专项/浏览器验收，无业务写入或推送。

2026-10-30（用于10-29复盘）：图形层由九类扩展为十三类，增加热门板块涨停数（首板/连板/前日对照）、断板个股分布、固定昨日梯队去向及新高身份变迁。主会话须保存双日涨停/ST、当日日线与同日申万二级成员原始回执 `visual_identity_sources_<日期>.json`；正式组装及验收与来源逐项对账，缺源/失败保留，详情见模板 `visuals.md`。同日分类用于两日对照，热门不等于主线；不新增采集、业务写入或推送。同步身份服务测试与13面板浏览器验收。

2026-10-29：正式组装器默认增加九类只读图形：市场宽度与量能、指数周期矩阵、板块涨跌与成交集中、风格隔夜反馈、容量健康、新高双日对照、七日事件时间轴、次日条件卡及来源覆盖。原始证据与校验不变，缺值不补零；顶部可内嵌同日报告目录的已校验 imagegen 摘要图。输入字段、图片命名及浏览器验收见 [图形层规范](visuals.md)。

2026-10-26 数据缺口修复：板块增量归因与趋势证据在完整日历确认休市时读取最近开放日，并同时显示复核日与事实日；开放日缺源不回退。板块增量全行业折叠表只有与标准来源逐字对账后，才按实际表格行文增加证据容量，正文解释预算不变。历史曲线缺口必须逐日核验；当日连板高度与20日突破事件分别判定，历史窗不齐不能抹掉有完整当日涨停明细支持的高度。

## 板块推演与龙头接力模板

2026-10-09：复盘 HTML 固定增加用户提供的「板块推演填空」11项与「情绪周期龙头接力」5项，分别位于②板块和⑤龙头；完整原文与两张思维导图内嵌。主会话按既有证据填写带日期、来源锚点、事实/判断标签的答案，缺项不补猜；竞价待验证、用户操作及仓位待填写。正式组装器只读注入，保持7 chunks/15 anchors；不新增采集、推送、业务写入。详见模板 `template-content.md`。

实现与答案格式见 [模板内容契约](template-content.md)。历史报告原件保持不变；预览使用 `--output` 另存。

2026-09-28 低价股休市展示：低价股与板块风险共用`services.review_calendar`核验连续休市窗口。开放日严格同日，休市只读取最近开放日且不继续回退；事实日和复核日分离，历史摘要默认可见、完整统计可展开，partial/缺源保留。正式验收将低价股日期、属性与可见文本同传入源快照对账；历史模式缺少来源参数时拒绝验收。

2026-09-27 板块风险休市展示：开放日仍只认同日证据。仅只读完整日历确认报告日休市、最近开放日至报告日之间没有遗漏或其他开放日时，展示带原始事实日期的最近开放日历史风险；`data-as-of`为事实日，`data-reviewed-through`为报告日，默认可见说明休市不新增信号。历史partial及缺口保留，日历未核验或历史源失败不猜测、不回退更旧快照。

2026-09-27 外汇图修复：深色SVG继承图表文字颜色；缺失日期在横轴及文字中显式标注。保留共轴水平图与掉期点图，新增共同有效基准日的汇率百分比变化视图；真实缺值仍断线，报价/交易切换以带来源说明的虚线连接，跨来源比较保留口径差异。即期报价与16:30掉期定盘不同步，两线价差不能直接核对掉期点。仅修改渲染，不改事实数据。

## 三项观察集成

- ②板块沿用同日盘后 `raw_data.sector_increment`。⑤龙头只读 `data/reports/trend-leader/<T>.review.json`，展示放量后回踩与最多12只股东户数/已披露业绩证据，保留完整未覆盖名单。
- 快照由现有 `trend-leader daily` 在Markdown落盘后原子生成，以SHA256绑定同日日报；裸跑/`--no-push`归档，`--dry-run`不落盘。不新增调度，不在生成HTML时取数或查询当前趋势池。
- 默认状态摘要＋带日期/数量元数据的折叠明细。`data-trend-review-evidence=<T>`由组装器唯一注入并按官方渲染结果对账；chunk自填、重复、错日或显示篡改拒绝。该模块不参与容量资格、候选排名或因子评分。
- 同日快照/日报缺失标`missing-data`；损坏、错日、日报SHA不匹配标`source_failed`；行情/板块支持/财务不全与超出12只覆盖保留`partial`并进入ops。通常21:30扫描启动后产出；提前生成的静态HTML须在证据到齐后重新组装，不自动刷新或回退旧日。

2026-09-16：②板块固定增加 `data-sector-adjustment-risk`：可见风险摘要＋折叠全量证据，读取同日盘后块，缺键或受控补采恢复时读取 `data/reports/sector-adjustment-risk/YYYY-MM-DD.json`，不跨日回退。恢复说明可见，组装器重算信号并核对输出，28板块最多29表格行单独预算；缺分钟只能日线预警，缺口进ops。技术与补采入口见 [说明](/Users/alyx/tradeSystem/docs/sector-adjustment-risk.md)。

停牌核验：情绪日报和 HTML 共用 `emotion_leader/suspensions.py`，只读同日 `raw_interface_payloads.regulatory_suspend` 最新成功且日期、代码、计数一致的 `tushare:suspend_d` 快照；仅全天停牌可解释“目标日行情缺失或陈旧”，日内停牌、复牌、错日及其他错误不豁免。历史 JSON 保留原样，HTML 内存核验后区分有效行情/全天停牌/未解决缺失并展示原始记录编号。历史来源缺口与整日报告失败继续保留。趋势“触及区间高点”含持平；样本分母仍是全部活跃核心，停牌不补零。

③情绪区固定加入两类反馈趋势（`data-board-feedback-trend` / `data-core-feedback-trend`），保留连板高度图。只读 SSE 完整自然日日历中的最近20个开放日及前2日：断板逐股重算开盘/收盘均值、收盘中位数和收涨率；核心读取全部活跃样本的涨停/跌停/创新高/新增核心计数（非连板晋级率）。完整点之间用实线；有值 partial 用空心点及虚线连接，缺值/失败/无样本才断线且不补零。核心四指标拆为同纵轴小图，桌面2列、窄屏1列，逐日样本仍见明细。逐日样本、分母与状态可展开，缺口进入 ops；不补采、不写业务库、不推送。实现：`scripts/services/review_feedback_trends.py`，由组装器自动加载，chunk 不得手写。

配合 [`../multi-agent-review.md`](../multi-agent-review.md) 使用。默认产物 = `data/reports/复盘_YYYY-MM-DD.html`（只读，不写工作台/计划层）；回归样例必须用 `--output` 写非 canonical 文件，避免覆盖原报告。

## 文件

①大势新增默认可见的`data-incremental-capital="verdict|missing-data"`及折叠`evidence`表，完整约束与来源边界见[增量资金推断](../incremental-capital.md)。主会话填判断、数值依据、来源日期、反证及覆盖局限，组装器执行结构校验；没有该模块的旧素材自动注入“无法识别”及ops缺口，不自动推断。既有归档仍可校验，不重写历史。原7 chunks/15 anchors和正文预算不变。

趋势图来源表单独预留每图最多20个交易日加1行表头（两图最多42行）；原有证据400行预算仍单独执行，正文、字数与表数限制保持原值。新生成通过组装器防重复注入，图必须位于③默认可见，日期有序且不得晚于报告日。

- `review_style.css` — 报告样式 **v2「纸面档案阅读器」**：米纸底色 + 衬线大标题 + 粘性顶栏/导航 + 阅读进度 + 表格横向滚动 + 证据展开/收起 + 回到顶部，并包含 USD/CNY/1Y C-Swap 静态 SVG 在宽屏、窄屏与系统暗色模式下的样式。正文 class 语义不变（tag t-fact/t-judge / kpi / callout.note/.risk/.warn / tr.hl / up/.down/.warn / p-up/.p-mid/.p-down / twocol / mono / num / src / sub）。
- `build_capacity_manifest.py` — 容量排名 sidecar 官方生成器：只读镜像、最多 3 个申万二级方向、全市场 `daily.amount` 排名、最近 5 个开放日连续性；禁止 Agent 手写 sidecar。
- `build_new_high_structure_manifest.py` — 历史新高结构生成器：只读最近 251 个开放日，按 `daily.high × adj_factor` 生成滚动 60/120/250 日双日计数、行业结构与代表票；不写库。
- `build_index_intraday_manifest.py` — 六指数 15/30/60 分钟结构生成器：只读 pytdx，固定生成 18 组 MA/MACD/swing/底背离事实；不写库。
- `assemble_report.py` — 组装脚本（结构、Claim、证据、预算、外部依赖校验 + 阅读器外壳 + 原生 JS）；同时自动读取同日情绪核心 JSON 注入 `s3`，汇总最近最多 20 份情绪日报注入最高连板静态趋势图，把打开高度对应的启动日候选注入 `s6`，从已验证复盘档案汇总人民币外汇历史并向 `s1` 注入静态趋势图；另从盘后 YAML 与同日严重异动 Markdown 向 `s4` 自动注入 10/20/30cm、首板/连板、北交所最近样本、低价股赚钱效应和 T+1/3/5/10 反馈固定模块。`s3` chunk 还必须提交异动监管反馈与断板股次日反馈两份结构化证据。用法见文件头。

## Body chunk 骨架（7 块）

分块写便于逐节迭代；每块是纯 HTML 片段（无 `<html>`/`<head>`/`<body>`）：

| chunk | 内容 |
|---|---|
| `head` | `tldr`, `factor`：header + 6 个 KPI + 3 条短结论 + 🧩三位一体重点因子 |
| `s0` | `s0`：第 0 节前日对照判分 |
| `s1` | `s1`：①大势（境内大盘 + 大类资产 + 外汇掉期） |
| `s2` | `s2`：②板块 |
| `s456` | `s3`, `s4`, `s5`, `s6`：③情绪 + ④风格 + ⑤龙头 + ⑥节点 |
| `s7t` | `s7`, `teachers`, `industry`, `cognition`：⑦持仓 + 🎓老师观点 + 📰行业信息 + 🧠认知对照 |
| `s8ops` | `s8`, `ops`：⑧次日计划 + 🔧数据缺口 + footer |

## 组装与硬校验

正式组装前先用官方 helper 生成指数分钟结构、容量与滚动新高 sidecar，再跑组装脚本。默认读取同一 scratchpad 下的 `index_intraday_`、`capacity_` 与 `new_high_` 三个同日报告文件：

```bash
python3 .agents/skills/daily-review/references/html-report-template/build_index_intraday_manifest.py \
  <REPORT_DATE> --output <scratchpad目录>/index_intraday_<REPORT_DATE>.json

python3 .agents/skills/daily-review/references/html-report-template/build_capacity_manifest.py \
  <REPORT_DATE> --as-of <TRADE_DATE> \
  --direction <申万二级方向1> [--direction <申万二级方向2>] [--direction <申万二级方向3>] \
  --output <scratchpad目录>/capacity_<REPORT_DATE>.json

python3 .agents/skills/daily-review/references/html-report-template/build_new_high_structure_manifest.py \
  <REPORT_DATE> --as-of <TRADE_DATE> \
  --output <scratchpad目录>/new_high_<REPORT_DATE>.json

python3 .agents/skills/daily-review/references/html-report-template/assemble_report.py <scratchpad目录> <YYYY-MM-DD>
python3 .agents/skills/daily-review/references/html-report-template/assemble_report.py <scratchpad目录> <YYYY-MM-DD> \
  --output data/reports/复盘_YYYY-MM-DD_compact.html
```

组装器默认读取 `data/reports/emotion-leader/<REPORT_DATE>.json`、`daily/` 盘后归档与 `data/reports/shock-feedback/<REPORT_DATE>.md`，外汇优先读取 `daily/` 的原始归档，以 `data/reports/复盘_*.html` 补充无归档日期，保留最近最多15个日期并独立更新三序列；仅在回归或迁移时使用 `--emotion-leader-report` / `--daily-dir` / `--shock-feedback-report` / `--fx-history-dir` 改读路径。情绪、板型、低价股或严重异动源失败会生成显式 `missing-data` 并进入 `ops`；外汇有汇率观测的日期少于8个会保留历史不足说明，均不补 0、不插值。

sidecar 使用其他 helper 输出路径时显式传入；三个参数都只改变读取路径，不是跳过门禁：

```bash
python3 .agents/skills/daily-review/references/html-report-template/assemble_report.py <scratchpad目录> <REPORT_DATE> \
  --capacity-manifest <容量sidecar路径> \
  --new-high-manifest <滚动新高sidecar路径> \
  --index-intraday-manifest <指数分钟结构sidecar路径> \
  --output <报告路径>
```

要点（`compact-v2` 外壳，当前 15-anchor 布局）：

- 7 个正式 chunk 必须齐全；15 个锚点 `tldr/factor/s0/s1/s2/s3/s4/s5/s6/s7/teachers/industry/cognition/s8/ops` 必须按此顺序各出现一次。缺失、重复或乱序均拒绝生成。HTML 展示路径固定为“速览 → 三位一体重点因子 → ⓪前日判分 → ①–⑦ → 老师观点 → 行业信息 → 认知对照 → ⑧次日计划 → 数据缺口”。
- 「仓位环境与纪律参考（影子）」和独立「次日推演」已从正式生成链路、桌面/移动导航与锚点契约移除。旧 17-anchor 静态 HTML 仍可直接阅读和迁移校验，但不得作为新报告模板。
- 每节默认「1 句裁决 + 最多 3 条证据 + 1 条证伪或缺口」；无新增只写一行，不生成空表。
- `s1` 不能只交付境内大盘。它必须有唯一默认可见 `data-big-picture="verdict"`，以及折叠证据中的唯一 `data-cross-asset-context` 和 `data-rmb-fx-observation`；报告日休市时三者的 `data-as-of` 仍指向最近事实日，`data-reviewed-through` 等于报告日。缺源只能使用结构化 `missing-data` 并在 `ops` 可见，不得静默通过。
- `s1` 还必须由组装器生成唯一 `data-rmb-fx-chart="v1|missing-data"`：至少8个有汇率观测日期、最多15个日期；即期买卖算术中值与1Y C-Swap全价共轴，掉期点单列Pips，三序列各自标最新日期/值。报价实线圆点、交易虚线方点；相邻非空点的来源切换以带 `data-source-transition="true"` 和来源说明的虚线连接，真实缺值断线，折叠表保留逐日来源/未计算；原始归档同日无效不得回退旧HTML同日值。chunk 自行注入、日期乱序、数值越界或价格语义缺失均拒绝生成。
- 2026-10-26 历史掉期补缺：`python3 scripts/tools/fx_history.py --date YYYY-MM-DD [--date YYYY-MM-DD] --input-by USER` 从中国货币网 `FxCSwapHisory` 单日完整响应保存原文、SHA和真实抓取时点至 `data/reports/fx-history/`。组装器只读校验后，仅补缺失的1Y全价/掉期点；有效盘后事实优先，同日恢复源冲突拒用，未来来源日拒用。补采允许抓取日晚于定盘日，但不放宽原即期/盘后快照同日约束；补采时间在图表证据中披露。即期买卖中值不能以收盘价、中间价或全价减掉期点代替；单腿缺失分别标记。无业务库、旧YAML、计划或推送写入。
- `s1` 同时由组装器生成唯一 `data-index-intraday-structure="v1|missing-data"`：默认可见仅 1 句 15/30/60 分钟传导判断，折叠层固定六指数 × 三周期 18 行；缺源保留有效行并自动登记 `ops`，不允许静默省略。
- `s3` 的情绪核心生命周期从同日 JSON 自动注入唯一 `data-emotion-leader="v2|none|missing-data"`；旧归档 v1 仍可校验。当期核心与历史核心退潮反馈（含修复）分区，各前12只；人工确认含确认日起5个交易日有效（age 0..4），最近10个交易日内涨停（age 0..9）、有效人工确认或已刷新核验的当日生命周期新高进入当期。组内先比较数据可判、历史最高板，再比较有效人工优先权、最近涨停日（缺失用启动日）、最大涨幅、创新高和当日绝对涨跌幅；不设正涨幅门槛。日历按逐自然日完整的 trade_calendar 验证，不用行情样本数计龄；缺日历/行情/确认日期单列待核验，不判为退潮。人工到期也适用超过20交易日且回撤≤−30%的归档规则，无涨停记录者从最后确认日计龄；归档缓存保留真实 metric_as_of，不作为今日反馈。 新日报保存 tracking_calendar 与 tracking_policy，HTML/Markdown 共用 services/emotion_leader/tracking.py；旧日报由正式 CLI 只读目标库日历后分区，源文件不改写。只有 ok 真空池允许 none，partial/source_failed 不得伪装为空池。
- `s3` 紧随生命周期卡自动注入唯一 `data-emotion-change="v1|missing-data"` 五段卡，顺序固定为阶段结论、止跌信号、新周期确认、代表个股、数据状态。来源只读同日和严格 T-1 的 emotion-leader JSON 及盘后 YAML；逐项比较涨跌停/炸板/梯队/晋级率，核对 T-1 前12核心的负反馈修复与转弱，并展示断板股开收盘统计、低开转收涨代表及20开放日高度比较。阶段与两层信号均为受控 `[判断]`，逐股涨跌幅、反馈和市场数字均为 `[事实]`。严格 T-1 或任一来源不完整时必须显示 `partial/missing-data/未计算` 并登记 `ops`，不得退回更早基线、不得补0；chunk 手写同名模块直接拒绝生成。
- `s3` 还必须由组装器从情绪日报目录最近最多 20 份 JSON 生成唯一、默认可见的 `data-emotion-height-chart="v1|missing-data"` 静态 SVG。每点取 `height_breakthrough.source_status=complete` 的当日非 ST 二板及以上最高连板，图后附日期/高度/状态折叠表；至少 2 个有效日才画。确认无符合项才允许高度 0；日报缺失、损坏或高度不可判时保留空行、折线断开并标 `partial`，不得补 0 或插值。chunk 自行注入、日期乱序、点数/状态不一致均拒绝生成。
- `s3` 折叠证据还必须且只能包含一份 `data-shock-feedback="v1|none|missing-data"` 和一份 `data-board-break-feedback="v1|none|missing-data"`。前者读取 `data/reports/shock-feedback/<T>.md`，完整表固定保留回看起止日、总事件数、可判数及 T+1/T+3/T+5/T+10；同股二次触发以“代码 + 触发日”区分。后者读取 `daily/<T>/post-market.yaml.raw_data.board_break_feedback`，完整表固定保留 `T-2/T-1/T` 三日、连板/断板/反馈样本数、覆盖率以及逐股断板日、反馈开盘/收盘和结果；不得用 `data/reports/board-break/<T>.md` 的观察清单候选代替这份市场反馈统计。
- 两类反馈都保留上游状态：`ok|partial` 且至少有一条有效明细时用 `v1`；异动反馈真实 `empty`、断板反馈 `ok` 且真实无样本时才用 `none`；`partial` 且有效明细为 0 时使用 `missing-data + partial`，`source_failed` 使用 `missing-data + source_failed`。所有 `partial/source_failed` 都必须在 `ops` 出现对应“数据不完整”缺口，禁止把失败写成 0、空表或 `none`。
- `s4` 必须且只能包含一份默认可见、标 `[事实]` 的 `p[data-style-board-break-feedback="v1|none|missing-data"]`。它与 `s3` 的断板反馈同源同态，`v1` 携带样本数/覆盖率、开收盘均值与中位数、高开/收涨率、再涨停/跌停计数；组装器从 `s3` 逐行重算并拒绝任何不一致。`none` 与 `missing-data` 必须跟随 `s3` 状态，不得自行推断或补 0；逐股明细不在 `s4` 重复。
- `s4` 还必须且只能包含一份由组装器自动注入、默认可见的 `div[data-style-market-effect="v1|missing-data"]`；chunk 同时禁止手写 `data-style-market-effect` 和其内部的 `data-style-shock-feedback`。`v1` 从最近最多 5 份可用盘后 YAML 逐股重算并逐日展示非 ST 总涨停、首板、连板、10/20/30cm，当前日另展示各板型最高高度；三类之和必须与总量及首板/连板闭合，北交所 `.BJ` 当前身份和序列严格等于 30cm。严重异动摘要从同日 Markdown 的汇总表读取 T+1/T+3/T+5/T+10 中位数及正收益样本，状态与事件数和 `s3[data-shock-feedback]` 对账。市场板型标 `[事实]`、跨样本反馈标 `[判断]`；失败和部分态自动写入 `ops`，不得补 0。
- `s4` 同时必须且只能包含一份由组装器自动注入、默认可见的 `div[data-style-low-price-effect="v1|missing-data"]`，chunk 禁止手写。`v1` 只读报告日 `post-market.yaml.raw_data.low_price_effect`，默认可见当日未复权收盘价 `<=10` 元总体以及 `<=5` 元、`5～10` 元分档的样本数、等权中位/均值、上涨率、`>=5%` / `<=-5%`、真实涨跌停率、成交额占比和相对全市场中位差；两个分档的样本、上涨、强涨强跌及可用涨跌停计数必须与总体闭合。`partial` 保留有效核心指标、不可判辅助项显示“未计算”并进入 `ops`；`source_failed`、缺块或日期错位用 `missing-data`，不得借旧日、补 0 或渲染成样本 0。
- `s4` 必须以“全部机构席位（含单向及双向）”为主表：至少展示机构净买 Top 3 与净卖 Top 3，逐股展示机构买/卖/净额、当日涨跌幅/换手/成交额、龙虎榜整体买/卖/净额及上榜原因。只有净额没有买卖分项时必须显式标“买卖分项未留存”，禁止补猜。单日段与多日段不直加。
- `s4` 的单向席位只作辅助观察。底层仍按 `(ts_code, exalter, reason, buy, sell)` 去重，严格以 `buy>0 且 sell=0` / `sell>0 且 buy=0` 判定，只买/只卖合并一表。单日段只取金额 Top 6，多日段取 Top 3；列只保留榜单段、股票、方向、单向金额、当日涨幅、申万二级/主要题材，不再铺开逐席、个股机构合计、龙虎榜整体、上榜原因和独立个股归属表。申万二级/题材汇总合并一表，两个维度各取单向总额 Top 3，用榜单段列区分单日/多日；题材同暴露标签合并一行且不可求和。当前成员关系须标取数时间与覆盖状态；“机构专用”只能称席位，不得称机构家数。
- `s6` 还由组装器从同一 JSON 自动注入唯一 `data-emotion-node="v1|none|missing-data"`。仅当目标日非 ST 二板及以上的最高连板数严格超过此前 20 个完整开放日的最高值时使用 `v1`：高度对比标 `[事实]`，打开高度核心的生命周期启动日只标为 `[判断] 情绪节点日候选`。比较窗、目标日涨停事实或启动日对账不完整必须用 `missing-data`，不得写成 `none`。
- `factor` 默认显示主因子、第一辅助、其余因子变化和切换/失效状态。章节容器必须是默认可见的 `<section class="blk" id="factor">`，并声明 `data-factor-mode="formal|rule_only|shadow|no_data"`：有分析时须有且仅有 1 个默认可见 judgment Claim、1～3 个默认可见 `<li>`、1 个默认可见 `data-factor-role="status"`；Claim / `<li>` 必须各自有可见的 `[事实]/[判断]` 标签和实质正文，正文不得藏进后代 `hidden`。状态节点不得藏入普通 `<details>` / `hidden`，且只接受与 mode 对应的规范模板：`formal=正式 factor-score 已完成`、`rule_only=rule_only 结果`；`shadow` 只能使用“正式评分停在日期 / 本日未运行 / 本日尚未评分 / 完成条件未满足”之一，并同时写明“影子口径、不写库”。唯一 `data-evidence-kind="factor-detail"` 折叠证据须实际含 `market_node / sector_rhythm / style_regime / leader_signal`。`no_data` 只允许标题和唯一 `<p data-factor-role="no-data">[事实] 本日无新增/本日无可判数据</p>`。完整四因子证据卡与切换对账不再归到 `s8`。
- Claim owner 使用唯一 `id="claim-*"`；跨节引用使用匹配的 `data-claim-ref="claim-*"`，每个 owner 最多 1 个短引用。悬空引用、重复 owner 或多次引用均拒绝生成。
- 完整证据使用默认收起的 `<details class="evidence" data-as-of="YYYY-MM-DD" data-items="N"><summary>…</summary>…</details>`；summary 后必须有非空文本、表格或内嵌媒体。搜索命中折叠证据时临时展开，退出搜索后恢复原状态；“展开/收起全部”只控制证据区。
- 外壳纯静态、无外部依赖；报告正文禁止 `script/style/form/iframe/object/embed`、事件属性和 `javascript:` URL，禁止远程 `src`/样式、CDN、`fetch`、XHR 与 WebSocket；普通来源超链接可以保留。

### 日线 MA5 / MA10 死叉风险展示（流程必查）

①大势须有默认可见的一句检查摘要，以及折叠的各指数明细：当前/前日MA5与MA10、两线归一化差距、点数差及点数差日变化、当日交叉状态、次日平收情景MA5/MA10与预警。覆盖范围与严格口径见[多Agent流程](../multi-agent-review.md#日线-ma5--ma10-死叉风险第1路固定检查)。实际均线与交叉标 `[事实]`，未来平收试算标 `[判断]`；相等不算死叉，缺源写未计算并在ops披露。只读日线独立取证，不能用分钟均线或均线方向替代。本项目前为Agent必查及人工复算验收要求，尚非组装器自动生成/强制校验模块；不得宣称程序已自动监控。

### 指数趋势、动能与量价（流程必查）

①同时遵循[各大指数分析规范](../index-analysis.md)：原日线MA摘要合并为综合指数摘要，保留原MA数值/平收情景表，并在同一折叠证据区补充日线MACD最后5日、MA5方向、同源5日量价、同指数60分钟对照和确认/解除条件。可分窄表，不增加默认展开大表或重复分钟18行。缺失保留单项未计算并进入ops；日线通达信微盘股（以及历史中证2000）与分钟国证2000代理只并列观察，不合并为同指数共振。新增内容由第1路计算、主会话复算并渲染，当前不是组装器自动注入或硬门；生成成功仍须检查来源、计算与实际页面。

### 六指数 15/30/60 分钟结构硬门

- `assemble_report.py` 每次正式落盘必须读取本次 `build_index_intraday_manifest.py` 原子生成的 `index-intraday-structure-v1` sidecar；缺失、错日、手工损坏或 HTML 不一致均拒绝落盘。
- 固定指数为上证、深成、创业板、科创50、国证2000代理和平均股价；固定周期为 pytdx category `1/2/3`（15/30/60 分钟），样本数 `400/300/240`。完整态必须恰好 18 行，且每行末根为已核验事实日 F 15:00；sidecar 的 report_date 保留复核日 R，as_of 使用 F。
- 默认可见区只注入 1 句站上 MA5 的跨周期传导结论；折叠表每行只保留末根/收盘、MA5/10/20、MACD、近30根高低点与机械底背离。部分失败保留有效行并自动登记数据缺口；全缺使用规范 `missing-data`。禁止用日线或其他指数补位。

### 断板反包候选双排名硬门

- 正式 CLI 默认只读 `data/reports/board-break/<REPORT_DATE>.md`；回归可传 `--board-break-report PATH`，但仍严格核对文件内报告日与上一交易日。只读当日原文快照，不触发采集、评分、PK、推送或业务写入。
- `s3` 默认折叠证据层必须恰好一份 `data-board-break-ranking="v1|none|missing-data"`；由组装器注入，任何 chunk 手写均拒绝。它与 `data-board-break-feedback` 是两个独立必检模块，不能互相代替。摘要显示候选数与 PK 状态，完整表不截断，分别展示加权分名次与 PK 胜场名次。
- `v1` 携带来源摘要 `data-source-sha256`、报告日/上一交易日、候选数量、来源状态、PK 状态与场次/未进池名单；每行保留代码、名称、行业、高度、断板涨幅、两套排名和分歧标记，并与可见值、原文快照完全对账。禁止重新推算或改写原始名次；加权分/PK 排名标 `[判断]`，不显示机械参考价位或买卖动作。
- PK `not_run/skipped/melted` 保留加权榜、显示“PK未计算”，不能补 0 胜或伪造排名；`ok` 的未进池候选保留加权名次并注明未进池。维度缺口、主线降级、展示项缺失或 PK 熔断/无效场标 `partial` 并进入 `ops`；保持三源失败与真实空榜分离。
- `none` 仅接受三项核心来源成功且明确健康空候选的原文；`missing-data + source_failed` 用于缺失/错日/损坏/核心源失败，候选数为 `unavailable`，并在 `ops` 显示“断板反包排名数据不完整”。`write_report` 对有效榜要求提供原文快照；`validate_report(..., board_break_report=原文)` 额外对账同一快照。
- 新增验证入口：`python3 -m pytest scripts/tests/test_daily_review_board_break_ranking.py scripts/tests/test_daily_review_html_report.py -q`；回归产物仍必须使用非 canonical 输出路径。

### 异动监管与断板股反馈硬门

- 两个模块都必须位于 `section#s3` 的默认收起 `details.evidence` 内，全页各恰好一份，`data-as-of` 必须等于报告日。
- 异动监管完整态使用 `table[data-shock-feedback="v1"]`，并带 `data-source-status="ok|partial"`、`data-lookback-start/end`、正整数 `data-event-count / data-displayed-count`；明细行数必须等于可判数、可判数不得超过总事件数，`ok` 时两数必须相等，可见摘要同步展示“事件 N 例 / 可判 M 例”。逐行携带唯一 `data-code + data-trigger-date`，可见表头必须含触发日、代码与 T+1/T+3/T+5/T+10。真实空窗使用 `<p data-shock-feedback="none" data-source-status="empty">[事实] 异动监管反馈回看窗口内无事件</p>`；无有效明细的部分覆盖或来源失败使用 `<p data-shock-feedback="missing-data" data-source-status="partial|source_failed">[事实] 异动监管反馈数据不完整，本日无法判定</p>`。
- 断板完整态使用 `table[data-board-break-feedback="v1"]`，并带 `data-source-status="ok|partial"`、严格递增且以报告日为终点的 `data-connected-date / data-break-date / data-outcome-date`、`data-connected-count / data-break-candidate-count / data-break-count / data-sample-count / data-feedback-coverage-pct`；计数必须满足“反馈样本≤确认断板≤断板候选≤连板”，覆盖率按反馈样本/确认断板重算，可见摘要同步展示断板数、反馈样本数和覆盖率。逐行携带 `data-code / data-previous-height / data-break-change-pct / data-feedback-open-pct / data-feedback-close-pct / data-outcome`，可见表头固定含代码、连板、断板日涨幅、反馈开盘、反馈收盘和结果。完整无样本使用 `<p data-board-break-feedback="none" data-source-status="ok" data-empty-reason="no_connected_candidates|no_board_breaks" data-sample-count="0" ...>[事实] 本日无断板股次日反馈样本</p>`；无有效明细的部分覆盖或来源失败使用 `<p data-board-break-feedback="missing-data" data-source-status="partial|source_failed">[事实] 断板股次日反馈数据不完整，本日无法判定</p>`。
- ④风格的 `p[data-style-board-break-feedback="v1"]` 必须默认可见，并带 `data-as-of / data-source-status / data-sample-count / data-feedback-coverage-pct / data-open-mean-pct / data-open-median-pct / data-open-up-rate / data-close-mean-pct / data-close-median-pct / data-close-up-rate / data-relimit-count / data-limit-down-count`；对应指标必须同时在正文可见。状态、报告日、样本和覆盖率必须与③一致；开收盘指标和涨跌停计数由③逐股行确定性重算。若 `partial` 明细明确标注涨停或跌停状态未核验，对应 count 使用 `unavailable` 且正文写“未计算”，不得写 0。完整空样本写 `none + ok + data-sample-count="0"` 和 `[事实] 本日无断板股次日赚钱效应样本`；部分或失败且无有效样本写 `missing-data + partial|source_failed` 和 `[事实] 断板股次日赚钱效应数据不完整，本日无法判定`。
- ④板型模块 `data-style-market-effect="v1"` 必须带 `data-as-of / data-reviewed-through / data-source-status / data-limit-up-count / data-first-board-count / data-consecutive-board-count / data-highest-board`，以及每个 10/20/30cm 的 `count / first / continuation / max-height`；北交所另带 `data-bse-count / first / continuation / max-height / displayed-count / codes / names`，且逐字段等于 30cm；历史序列带 1～5 组同长、升序并落到 `as-of` 的 `data-history-dates / data-limit-up-series / data-first-board-series / data-consecutive-board-series / data-board-10-series / data-board-20-series / data-board-30-series / data-bse-series`，每个日期都要闭合。内部 `data-style-shock-feedback="v1"` 必须带事件数和四个地平线各自的 `sample-count / median-pct / positive-count / positive-rate`，全部指标默认可见。无可靠板型源或严重异动源分别使用对应 `missing-data + partial|source_failed` 并登记 `ops`，不允许用 0 代替未知。
- 任一 `partial` 或 `missing-data` 都必须在 `section#ops` 可见写出对应“异动监管反馈数据不完整”或“断板股次日反馈数据不完整”缺口。不得用 `none`、空表、0 或另一模块的正常状态掩盖失败。

### 大势、大类资产与外汇掉期硬门

`section#s1` 固定承载境内市场与外部资产背景，不新增导航锚点：

- 默认可见摘要必须有且仅有一个 `<p data-big-picture="verdict" data-as-of="YYYY-MM-DD" data-reviewed-through="<报告日>">`。它必须带 `[判断]`，同时覆盖“大势”、“大类资产/跨资产”、“外汇/人民币即期/USD-CNY”和“掉期/C-Swap”四组语义，且位于 `details` / `hidden` 之外。
- 大类资产证据旁的 `data-post-asset-quotes="v1"` 由组装器只读事实日 `post-market.yaml.raw_data.cross_asset_quotes` 自动插入。表中分别列布伦特原油（CFD）、美元指数（DXY）、现货黄金（XAU/USD）、报价单位及源时间，缺项同步进 `ops`。旧源表及 WTI、COMEX 黄金保留，旧归档没有该块时沿用原展示。
- 大类资产证据必须在折叠层两态之一且全页唯一：非空 `<table data-cross-asset-context="v1">` 或 `<p data-cross-asset-context="missing-data">[事实] 大类资产数据不完整，本日无法判定</p>`。v1 行使用 `data-asset-class="global-equity|china-risk|commodity|volatility|rates"`、唯一 `data-instrument`、非空 `data-source`、受控 `data-status`、`data-date-kind`、严格本地时间和可见 `data-primary-value`。`complete` 必须覆盖五类且每行都有真实来源日；出现任一 `fetch-only` 时只能标 `partial`。`partial` 至少保留三类并在 `ops` 可见披露；只有抓取时间没有来源交易日时，`data-source-date` 留空且可见文字固定写“源交易日缺失”。`source-date` 不得晚于 `observed-at`，两者均不得晚于观察日；来源日和主数值必须同时在可见单元格保留，不能只藏在属性中。
- 人民币外汇证据同样全页唯一：非空 `<table data-rmb-fx-observation="v1">` 或 `<p data-rmb-fx-observation="missing-data">[事实] 人民币即期与1Y C-Swap数据不完整，本日无法判定</p>`。v1 表固定表头加 `spot` 与 `c-swap-1y` 两条身份行。`complete` 时两腿都必须有效；`partial` 时必须保留一腿完整事实，并把另一腿写成 `data-status="missing" data-price-kind="missing"` 的可见缺失行，同时在 `ops` 披露；两腿均缺才使用整块 `missing-data`。有效行固定 `data-pair="USD/CNY"`，只接受中国货币网对应域名和来源，来源日、观察时间、抓取时间必须严格可解析且同日。spot 使用 `computed_bid_ask_mid` 且 `bid <= mid <= ask`、`mid=(bid+ask)/2`；掉期使用 `c_swap_fixing`、`data-tenor="1Y"`、`data-quote-source="报价数据"`、有限 Pips 与正全价，并在可见单元格保留“即期 / 买 / 卖 / 算术中值 / C-Swap / Pips / 定盘 / 报价数据”语义。
- 两张表与默认可见摘要的 `data-as-of` 必须一致，三者 `data-reviewed-through` 都必须等于报告日。`partial / failed` 必须在 `section#ops` 保持相应可见缺口；不允许用 `none` 把来源失败伪装成“没有事件”。

最小结构：

```html
<p data-big-picture="verdict" data-as-of="2026-07-24"
   data-reviewed-through="2026-07-26">[判断] 大势需结合大类资产、外汇与掉期共同确认。</p>
<details class="evidence" data-as-of="2026-07-24" data-items="3">
  <summary>大势完整证据（3 项）</summary>
  <div class="evidence-body">
    <table data-cross-asset-context="v1" data-as-of="2026-07-24"
           data-reviewed-through="2026-07-26" data-source-status="complete">…</table>
    <table data-rmb-fx-observation="v1" data-as-of="2026-07-24"
           data-reviewed-through="2026-07-26" data-source-status="complete">…</table>
  </div>
</details>
```

### 容量中军元数据硬门

容量中军表只接收通过全市场成交额与方向成交额双门槛的股票，不能从趋势池 membership 推导。规则分层与“趋势池历史代表 / 辨识度票”隔离要求以 [`multi-agent-review.md`](../multi-agent-review.md#容量中军独立筛选硬契约) 为准。

- 官方 `assemble_report.py` 每次落盘都必须读取确定性 sidecar：默认 `<scratchpad目录>/capacity_<REPORT_DATE>.json`，或显式 `--capacity-manifest <PATH>`。sidecar 必须由同目录 `build_capacity_manifest.py` 本次生成；禁止手写、事后编辑、复制旧文件或由 Agent 自报排名。缺失、JSON/schema 无效、报告日或 `as_of` 错位都拒绝落盘。
- helper 要求 1～3 个申万二级方向，以分页后的全市场 `daily.amount` 排名和最近 5 个开放日生成 `capacity-health-v1`，并与上市股票基线和申万映射分别核对覆盖率；跨年日历、周末伪交易日、过期 `as_of` 或覆盖不足均 fail-closed。完整 sidecar 有资格行时，HTML 必须逐 `ts_code` 完整展示 sidecar 内全部行，并逐项匹配可见名称、方向、tier、全市场排名、方向排名、Top50 天数及成交额；不得挑选、增删或改写。

- 每份报告的 `section#s5` 无条件三选一，不以标题关键词决定是否校验：全页唯一、非空的 `<table data-capacity-health="v1">`，或全页唯一的 `<p data-capacity-health="none" ...>`，或全页唯一的 `<p data-capacity-health="missing-data" ...>`。多选、全缺或出现在 `s5` 之外均拒绝生成。普通趋势池、主跌辨识度或历史代表表禁止携带这些属性。
- 容量表必须携带 `data-as-of="YYYY-MM-DD"`、`data-source-status="complete"`、`data-universe-count="正整数"`、`data-rank-source="daily.amount"`；每个 `tbody > tr` 必须携带 `data-code="规范 ts_code"`、非空 `data-direction`、`data-tier="core|candidate"`、`data-market-rank="正整数"`、`data-direction-rank="正整数"`、`data-top50-days="0..5"`。表格可见列也必须展示 tier、全市场排名、方向排名和 Top50 天数，便于人工核对。
- 组装器必须按元数据重算资格并拒绝错分：`core` = `market-rank <= 30` 且 `direction-rank <= 2`；`candidate` = `31 <= market-rank <= 50` 且 `direction-rank <= 2`。`top50-days` 只展示最近 5 个开放交易日的容量连续性，不能覆盖当日 `market-rank` 门槛。`data-code` 必须匹配规范 ts_code，表内不得重复；`market-rank` 不得超过 `data-universe-count`。任一值缺失、越界，或不合格行进入容量表，均拒绝生成。
- `trend_leader_pool`、`leader_tracking`、最票或老师观点只能作为其他证据，不能替代上述字段。禁止使用“旧池中军”；未过门者另表命名为“趋势池历史代表（含当日退池）”或“辨识度票”。
- 若来源完整但 `core` 与 `candidate` 均为空，不生成空表；改用 `<p data-capacity-health="none" data-as-of="YYYY-MM-DD" data-source-status="complete">[事实] 本日无可确认容量中军</p>`。若来源不完整，必须改用 `<p data-capacity-health="missing-data" data-as-of="YYYY-MM-DD" data-source-status="partial|failed">[事实] 容量排名数据不完整，本日无法判定</p>`，并在数据缺口章节保持可见。两种文本必须精确匹配，`data-as-of` 不得晚于报告交易日。
- helper 因全市场少于 4,000 行、最近 5 个开放日、申万二级映射或 provider 失败而写出失败 sidecar 时，组装器只接受与 sidecar `as_of/status` 一致的 `missing-data`。helper 返回退出码 1 不等于 sidecar 不可用：必须保留其 `errors` 供数据缺口展示；禁止手工把失败 sidecar 改成 complete 或用自然语言替代结构化状态。

合格行的最小骨架：

```html
<table data-capacity-health="v1" data-as-of="2026-07-17" data-source-status="complete"
       data-universe-count="5522" data-rank-source="daily.amount">
  <thead><tr><th>层级</th><th>方向</th><th>股票</th><th>全市 / 方向排名</th><th>近5日Top50</th><th>涨跌 / 成交额</th><th>量比</th><th>均线 / 前高</th><th>健康度</th></tr></thead>
  <tbody>
    <tr data-code="000977.SZ" data-direction="算力" data-tier="core"
        data-market-rank="17" data-direction-rank="1" data-top50-days="4">
      <td>core</td><td>算力</td><td>示例股票</td><td>17 / 1</td><td>4 / 5</td><td>+1.00% / 100.00 亿</td><td>1.10x</td><td>…</td><td>[判断] …</td>
    </tr>
  </tbody>
</table>
```

### 板块集中度与主升主跌辨识度硬门

`section#s2` 的精简只压缩解释，不得删除集中度和主升/主跌辨识度事实：

- 默认可见正文必须有且仅有 1 个 `<p data-sector-concentration="verdict">`，保持在 `details` / `hidden` 之外，只写 1 句带 `[事实]` 或 `[判断]` 标签的集中度裁决。来源不足时也必须明确“无法判定”，不能省略该句。
- 集中度证据必须在 `details.evidence` 内三选一且全页唯一：携带 `data-as-of="YYYY-MM-DD" data-source-status="complete"` 的非空 `<table data-sector-concentration="v1">`；完整覆盖但无记录时 `<p data-sector-concentration="none" data-as-of="YYYY-MM-DD" data-source-status="complete">[事实] 本日无可用板块集中度数据</p>`；来源不完整时 `<p data-sector-concentration="missing-data" data-as-of="YYYY-MM-DD" data-source-status="partial|failed">[事实] 板块集中度数据不完整，本日无法判定</p>`。
- 主升和主跌为一对独立必交模块。主升模块必须三选一：携带 `data-as-of` 与 `data-source-status="complete"` 的唯一非空 `<table data-rising-recognition="v1">`；`<p data-rising-recognition="none" data-as-of="YYYY-MM-DD" data-source-status="complete">[事实] 本日无符合规则的主升辨识度个股</p>`；或 `<p data-rising-recognition="missing-data" data-as-of="YYYY-MM-DD" data-source-status="partial|failed">[事实] 主升辨识度矩阵数据不完整，本日无法判定</p>`。
- 主跌模块同理三选一：携带 `data-as-of` 与 `data-source-status="complete"` 的唯一非空 `<table data-falling-recognition="v1">`；`<p data-falling-recognition="none" data-as-of="YYYY-MM-DD" data-source-status="complete">[事实] 本日无符合规则的主跌辨识度个股</p>`；或 `<p data-falling-recognition="missing-data" data-as-of="YYYY-MM-DD" data-source-status="partial|failed">[事实] 主跌辨识度矩阵数据不完整，本日无法判定</p>`。两侧都必须存在一种状态，禁止只保留主跌、只保留主升或把两侧混成一张表；任一 `missing-data` 都须在数据缺口章节保持可见。
- 三张证据表或其状态元素必须位于 `section#s2`；同类多张、全部缺失、空表、放在正文默认可见区或用自然语言代替结构化状态，均拒绝生成。

### 板块趋势标签硬门

`section#s2` 每次还必须展示申万二级的半年线、年线与近期价量共振标签，不得用全行业拥挤度表或主升/主跌矩阵代替：

- 默认可见正文必须有且仅有 1 个 `<p data-sector-labels="verdict" data-as-of="YYYY-MM-DD">`。该句同时展示半年线上、年线上、近期价量共振、年线+共振四项命中数；半年线/年线标 `[事实]`，近期共振标 `[判断]`。部分覆盖或无法判定必须在本句显式披露。
- 证据层全页唯一三选一：有已确认命中时使用 `<table data-sector-labels="v1">`，只列三标签命中并集；完整覆盖且四项均为零时使用 `<p data-sector-labels="none">[事实] 本日半年线、年线与近期价量共振标签均无命中板块</p>`；无法形成任何可信判断时使用 `<p data-sector-labels="missing-data">[事实] 板块趋势标签数据不完整，本日无法判定</p>`。三者的 `data-as-of` 必须与可见摘要一致且不晚于报告日。
- 三种状态都固定携带 `data-half-year-window="144"`、`data-year-window="233"`、`data-resonance-lookback="10"`、`data-resonance-breakout-window="20"`；`v1 / none` 另须携带 L2 总数、目标日缺失数、四项命中数和三类数据不足数。`complete` 只允许所有缺失/不足数为零；仍有已确认命中但覆盖不完整时使用 `partial` 表，并在摘要与 `section#ops` 可见写明“板块趋势标签数据不完整”。
- `v1` 每行必须有唯一申万 `.SI` 代码、`data-above-half-year-ma`、`data-above-year-ma`、`data-recent-resonance` 三个明确布尔值，且至少一项为 `true`。半年线/年线命中在可见单元格标 `[事实]`；近期共振命中标 `[判断]` 并携带不晚于来源日的 `data-last-resonance-date`。逐行布尔值必须与四项汇总数完全对账。
- 来源全缺时 `missing-data` 使用 `data-source-status="partial|failed"`，并在可见摘要和 `section#ops` 登记；不得把缺失或历史不足伪装成 `none / false`。标签只读取已落库的 `sector_crowding_daily` 并现算，不在 HTML 流程重复采集或落派生值。

### 历史新高结构硬门

`section#s5` 的“历史新高结构”固定使用前复权滚动窗，不得拿 `daily_new_high_stats` 的全历史高水位结果代替：

- 每次正式落盘必须读取本次 helper 原子生成的 `rolling-new-high-structure-v1` sidecar，默认路径为 `<scratchpad目录>/new_high_<REPORT_DATE>.json`；缺失、手工损坏、日期/口径错位，或 HTML 与 sidecar 不一致都拒绝生成。sidecar 必须保留 251 个开放日逐日市场覆盖，任一日低于上市股票基线 90% 均 fail-closed。
- 默认可见正文必须有且仅有 1 个 `<p data-new-high-structure="verdict">`，位于折叠/隐藏区域之外，写 1 句带标签的 60/120/250 日结构裁决。
- 证据层必须三选一且全页唯一：非空 `<table data-new-high-structure="v1">`、`<p data-new-high-structure="none">` 或 `<p data-new-high-structure="missing-data">`；空壳表、重复模块、错放章节或 CSS 隐藏均拒绝生成。
- 完整表必须携带 `data-as-of`、严格更早的 `data-prev-as-of`、`data-source-status="complete"`、`data-market-count>=4000`、`data-basis="rolling-adjusted-high"`，以及 `data-current-60/120/250-count` 与 `data-prev-60/120/250-count` 六个非负整数；计数须满足 60 日 ≥ 120 日 ≥ 250 日。
- 组装器会对账默认可见裁决、表格可见双日计数、60 日行业 Top3/CR3、名单重合/延续率/换手率和最多 5 个代表票；用 `hidden`、CSS 隐藏或旧数字冒充正确值同样拒绝生成。代表票只有与容量 sidecar 对账通过后才能标 `core/candidate`；其余只称“滚动新高辨识度票”。
- 三窗口均为 0 且来源完整时使用 `<p data-new-high-structure="none" data-as-of="YYYY-MM-DD" data-source-status="complete">[事实] 本日无符合 60/120/250 日滚动新高口径的个股</p>`。行情、复权因子、上市日期或行业映射不足时使用 `<p data-new-high-structure="missing-data" data-as-of="YYYY-MM-DD" data-source-status="partial|failed">[事实] 滚动新高结构数据不完整，本日无法判定</p>`，并在数据缺口章节保持可见。

### 股指期货交割提醒

正式组装器每次通过 `scripts/services/index_futures_delivery.py` 只读 `--trade-db` 的 `trade_calendar`，在⑥节点自动注入唯一 `data-index-futures-delivery="v1|none|missing-data"`；禁止 chunk 手写。IF/IH/IC/IM 到期月第三个星期五为基准日，遇休市逐自然日向后寻找开放日；本月已过则寻找下月（含跨年）。剩余交易日不含报告日、含交割日；默认前5个交易日及交割当日用 `v1`，并在速览短引，其他日期用 `none` 保留下一次日程，不显示临近提示。休市报告仍按报告自然日计数。

规则与来源链接标 `[事实]`；日期和倒计时标 `[判断]`、`data-date-basis="rule-derived"`，明确本地 SSE 日历只是常规交易日代理、当月公告和中金所临时调整尚未核验（`data-notice-verified="false"`），不冒充交易所逐月公告，不预设涨跌。顺延路径及报告日至交割日须逐自然日完整、状态合法、来源为 SSE；缺日、重复或读取失败一律 `missing-data`，剩余日数未计算并进入 ops，不补0、不静默省略。此模块独立于宏观七日清单，不会被每日最多3项的裁剪过滤；不联网、不新增调度、不写 SQLite/关注池/计划层。

### 未来七日事件窗硬门

`section#s6` 必须保留节点与未来一周事件窗：

- 正式 CLI 只读接入 `tracking/calendar_auto.yaml` 的 `receipt/events` 和 `trade_calendar`，可用 `--calendar-source` / `--trade-db` 指定隔离来源；不联网、不采集、不写业务库。⑥原事件窗由程序更新，情绪节点仍独立生成。来源完整只表示该宏观日历的已知计划，不代表全部行业展会。
- 必须同时满足抓取日等于报告日、收据明确覆盖后续7个自然日、全部交易日历记录有效、事件与本批收据来源及抓取时点一致，才输出 `complete`。跨日补抓保留历史 `missing-data`，另用 `data-event-window-supplement` 七日表展示当前抓取日程与真实补充时点，不能作为当晚已知事实。
- 每日最多展示3条计划（优先核心地区高重要性）及其余精确计数，全文链接回来源；所有时间为北京时间，公布值不进入复盘事件模型。完整来源中的无事件日与未核验日明确区分。来源缺口同步至⑧数据缺口，成功刷新移除旧的独立事件缺口项。

- 连板高度趋势、情绪节点联动与未来事件窗是三个独立模块，互不替代。全页必须且只能有一份组装器生成的 `data-emotion-height-chart="v1|missing-data"` 和一份 `data-emotion-node="v1|none|missing-data"`；chunk 自行注入直接拒绝生成。
- `v1` 必须带 `data-lookback-open-days="20"`、目标日/此前窗口最高板数、此前窗口起止日以及至少一只打开高度核心；默认可见正文同时包含 `[事实] 打开非ST连板高度` 和 `[判断] 启动日…情绪节点日候选`，折叠表逐票显示代码、当日高度、启动日与启动日来源。启动日不得晚于报告日。
- 未打开高度时使用规范 `none` 事实句；20 个开放日比较窗、目标日涨停事实或启动日对账任一不完整时使用 `missing-data`，禁止把缺口解释为“未触发”。节点候选只是一条需结合事件日历和市场/板块结构复核的 `[判断]`。

- 默认可见正文必须有且仅有 1 个 `<p data-event-window="verdict">`，位于 `details` / `hidden` 之外，只写 1 句带 `[事实]` 或 `[判断]` 标签的事件窗裁决。
- 证据层必须三选一且全页唯一：非空 `<table data-event-window="v1">`、`<p data-event-window="none">` 或 `<p data-event-window="missing-data">`。三者均须携带 `data-window-start`（报告日 +1）、`data-window-end`（报告日 +7）、`data-as-of` 与 `data-source-status`，精确覆盖报告日后的 7 个自然日；表格的 `data-source-status` 只能为 `complete`。
- 表格每个事件行必须显示事件日期、该日 `交易 / 休市` 状态、事件内容及其是否影响次日验证；只收录会影响次日验证的时间窗口。
- 窗口内没有此类事件时使用 `<p data-event-window="none" data-window-start="YYYY-MM-DD" data-window-end="YYYY-MM-DD" data-as-of="YYYY-MM-DD" data-source-status="complete">[事实] 未来7个自然日无影响次日验证的新增事件</p>`。交易日历或事件来源不完整时使用 `<p data-event-window="missing-data" data-window-start="YYYY-MM-DD" data-window-end="YYYY-MM-DD" data-as-of="YYYY-MM-DD" data-source-status="partial|failed">[事实] 未来7个自然日事件窗数据不完整，本日无法判定</p>`，并在数据缺口章节保持可见。空表、窗口日期错位、静默省略或只写自然语言均拒绝生成。

### 内容预算

| 区域 | 非空白字符 | 表格 | 表格行 |
|---|---:|---:|---:|
| `tldr` | ≤ 500 | 计入正文 | 计入正文 |
| 默认可见正文 | 目标 ≤ 6,000；硬上限 10,500 | ≤ 12 | ≤ 80 |
| `details.evidence` 折叠层 | ≤ 40,000 | ≤ 60 | ≤ 400 |

组装器按章节计算并报告用量；超过硬上限时指出责任章节并非零退出，不自动截断、改写或把冗余移入折叠层。

## 同题材次日反馈（2026-11-03）

正式组装器读取`--daily-dir`与`--trade-db`，固定前一开放日题材成员和当日涨停交集，复用反馈日昨日涨停股反馈及完整涨停名单，生成②的`data-theme-feedback`。默认文字显示固定样本/覆盖及中位表现，分板型和逐股证据折叠；再次涨停与两日连板核验分开。缺失不补0、开放日不回退、休市日保留报告/事实/成员日期，不补采、不写业务数据。来源重算后整块签名核验，禁止chunk手写，预算只按匹配证据增加。口径见`docs/theme-launch.md`，测试见`test_theme_feedback.py`。

## 迭代要点

- 逐节增改后重跑结构与预算校验；用户新增证据（老师观点/持仓变动/派生报告补跑）就地织入唯一归属章节再重建。
- 报告全程 `[事实]`/`[判断]` 分标；红线见 `multi-agent-review.md`。
- 量能一律用镜像综指口径 `000001.SH + 399106.SZ` 自算；北向资金维度继续禁用，只读边界不变。

2026-09-13：新增 `python3 scripts/tools/top20_feedback.py --input-by USER [--end-date YYYY-MM-DD]`，以严格上一 SSE 开放日归档成交额 Top20 为固定样本，按反馈日行情昨收计算开盘/收盘均值、中位数和收涨率。独立原子落 `data/reports/top20-feedback/` JSON/HTML；每日补齐最近20个交易日，完整缓存幂等复用，不写业务库/旧盘后归档、不推送。复盘组装器只读该来源自动注入 `data-top20-feedback-trend`；partial 空心虚线，缺值断线、不补零。

2026-09-13 调度合并：Top20 次日反馈已并入 `main.py post` 的20:00盘后同批流程，复用 registry、严格日历和收盘闸门，只采当日并重画20日趋势；失败隔离。独立20:40 Codex自动化停用；手工 `scripts/tools/top20_feedback.py` 仍可补历史。共用编排 `services/top20_feedback_report.py`。


### 2026-09-29 外汇趋势图假日修复

人民币外汇趋势图按已核实的 CFETS／上海清算所人民币节假日表处理假日：无有效观测的已知假日不占横轴、不计缺口；有效单腿或双腿观测优先保留。当前表覆盖 2026 年；未核实年份/日期仍保留工作日缺口，不能借用美元结算假日或 A 股日历推断。真实缺值继续断线；相邻非空点的报价/交易切换用带来源说明的虚线连接，不插值、不补零。

2026-10-30 题材股票名称补充：热力图点击显示名称与代码，分开呈现同日 `ths_member` 抽样成员（仅 `is_new=Y` 可确认为部分成员；`N` 排除、缺失状态单列为有效性未核验的关联线索，注明抽样覆盖）和同日 `limit_list_ths.lu_desc` 原因标签涉及股票（保留原原因与公开匹配规则，不视为完整成员）。严格校验事实日期、名称、股票身份及分页；晚于事实日成员不得回填历史。原榜计数不变，未匹配不等于0，来源失败显式保留。

## 用户每日复盘默认模板（2026-10-30）

用户已确认：以后每日复盘默认沿用2026-10-29版多 Agent HTML 模板。此偏好优先于旧的入口选择说明；未明确要求其他形式时，走多 Agent HTML 流程，无需再次确认模板，不默认写入表单或计划层。

- 固定保留16类图表（不含涨停时间轴）、现有章节与可展开证据；行业与热门题材视角都保留。每次组装前按 `visuals.md`（HTML模板目录）逐项读取/核验当日来源与严格开放日窗口，并准备 `visual_identity_sources_<报告日>.json`；不能因未准备来源而静默省略图表。
- 涨停、梯队、新高及其他逐股明细默认展示“股票名称＋代码”。名称须与该事实日股票身份匹配；缺失或冲突写“名称待核”，不得只给裸代码而不说明缺口，也不得从旧日报复制名单。
- 热门题材保留原榜数量，分别展示已确认成员、有效性未核验的关联、涨停原因涉及股票。部分名单、未收录、来源失败与真实0必须区分；每日重新核验，不为凑齐数量补猜。
- 交付前核对16个图形面板及股票名称展示，保留来源跳转、搜索和手机布局检查。缺源时保留面板及明确状态，不宣称数据完整。摘要配图只使用对应报告日已生成且核验的图片，不复用旧日图；本偏好不新增定时任务或推送。
