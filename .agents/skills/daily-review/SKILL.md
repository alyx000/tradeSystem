---
name: daily-review
description: 协助用户完成每日「八步复盘法」，自动拉取客观数据、引导填写主观判断，并将复盘写入数据库
---


2026-11-17 每日复盘新增：②板块量能对照复用题材归档，分别显示指数、市场及题材量能，不判主线；①指数缺口修复由既有market-timing日线附加存证，只读重算近60开放日新形成缺口、盘中/收盘回补与MA20。缺源不补0、旧档未计算、完整SSE日历；仅存既有fractal_json可选块，不新增调度/推送/池/计划，首次分歧留后续。详见 `docs/review-volume-gap.md`。

# Skill: 每日复盘（八步复盘法）

2026-12-12 正式组装器读取[盘面跟踪](../../../docs/market-followup.md)同事实日回执与来源，②自动追加竞价、题材变化和首封前后对照，附历史基准、题材阶段、首封先后关系可判定数。标签仅为观察，点名组不代表完整概念。缺口进运维区。不得从个人分析页取数或自行注入 `data-market-followup`。

2026-11-17 板块广度展示更正（优先于旧16面板要求）：撤掉“板块内部：上涨、平盘与下跌”独立大图，`sector-breadth`不再作为图形面板，固定图形为15个；原成员、上涨/平盘/下跌、无行情、涨停及来源仅保留在②默认收起的“板块涨跌明细与覆盖”。正文只在同一批股票、可比前日口径及覆盖已核验时概括上涨占比变化、核心与其余成员是否同步；缺少可比数据则不新增强弱判断。题材四列表、行业/题材热力图及其余图形保留，原始事实不删除，不新增采集或业务写入。

2026-11-16 每日最票保留工作日21:00；`propose --push`必须通过当日数据就绪检查，定时入口增加`--wait-ready --input-by launchd`，未就绪每5分钟重试至23:00、超时不推送，仍发精简稿。见 `docs/daily-leaders-readiness.md`。

2026-11-16 阅读优化：首屏按“一句总判断、三项关键变化、一项最重要反证、三项明日核验”组织，沿用数字卡并在比例旁说明筛选范围/分母；只摘要已有结论，不新增评分。题材反馈由正式渲染器生成全部来源题材四列表，chunk不再另写重复简表；复杂统计、量能和逐股信息折叠。断板反馈完整解释归③；④保留现有受校验的默认可见摘要，只移除额外人工重复长解读，必备图表仍保留。风格市场基准明确剔ST/退市/B股及有效样本，不能混用速览日线分母。见HTML模板说明和题材反馈展示规范；本地交付，不改事实数据或推送。

2026-11-10 用户固定展示偏好：题材反馈统一用简洁对比表/条形图，四列“题材｜昨天涨停｜今天上涨｜其中再涨停”，覆盖全部有来源题材；逐股、价格路径、分板型及统计长句默认折叠。缺口不补0、部分覆盖不冒充全量。此条覆盖旧的前三题材长摘要，按[题材反馈展示规范](references/theme-feedback-display.md)生成与验收。

2026-11-10 连板股票池趋势：正式组装器在③情绪区自动重算近20个开放日非ST连续≥2板数量与日线成交额合计（亿元），正文保留最新值和两幅趋势，逐日股票名单/口径折叠。数量与金额覆盖分开、缺失断线不补0；休市日使用日历证明的最近事实日。来源为既有post新增的`raw_data.consecutive_pool`，旧档只读可核验来源，不用旧涨停金额字段、不修改历史报告。不新增调度/推送/池/计划。见`docs/consecutive-pool.md`。

2026-11-08 用户手写复盘与跨日闭环：独立档案位于 `data/handwritten-review/`，入口 `index.html`；原文与事后整理分开，经 `scripts/tools/handwritten_review.py import/build --input-by USER` 保存与校验。每份复盘必须按[手写复盘闭环](references/handwritten-review.md)补实三处：⓪逐条回收严格上一开放日锚点；②／③／⑤持续交代固定对象的正负反馈与角色；⑧写明次日对象、时点、满足/失效条件或待定义。原始判断、行情事实和事后整理不可混淆；不替换旧样本、不反写阈值、不把未知判通过。即使当日无手写稿，也继续回收已有条件和对象；未提供/缺源显式保留。本项为Agent生成与交付要求，不宣称已有自动行情评分硬门；不恢复已停用的板块核心联动，不修改历史正式报告，不写老师库、池或计划。

2026-11-05 用户停用“板块核心联动”：当前11-04报告移除该模块，后续正式HTML与盘后Markdown不再生成卡片、明细或相关缺口提示。保留历史来源、分析器和旧归档核验能力，不改最票名单；该附加模块不属于固定16类图表，其他图表与题材反馈保留。此条优先于下方旧展示要求。

2026-11-04 中字头赚钱效应：既有20:00 post复用全市场行情和事实日名称快照，统计简称以“中”开头的非ST/退市/B股；强势前三与上涨容量前三作为[判断]核心观察，同值并列、缺源暂停排名。随原盘后信封保存并在正式复盘④来源重算展示；不自动写人工最票/关注池/计划、不新增调度或推送。见 `docs/zhong-prefix-effect.md`。

2026-11-02 图形化补充：用户要求板块核心联动与机构席位也用图。核心联动在原证据卡内按归档板块/角色展示股票状态卡与覆盖色块，严格区分已核验走弱、已核验未触发、待核验，不用未知填强弱。机构席位增加净买/净卖图，单日与多日累计分开切换，名称＋代码、完整买卖净与来源可查；只代表原主表展示样本，不是全机构合计。基础面板由15增至16（新增institution-flow，已删除的limit-timeline仍不生成），不增加导航锚点；长口径与明细默认折叠，手机可读。

2026-11-02 最新展示偏好：用户删除“涨停时间轴：首次与最后封板”，今天及以后HTML均不再生成该面板；固定图表由16类改为15类，其余图形保留。题材启动、板块核心联动等模块默认先给实际结果；缺源/未计算只留简短中文说明，技术状态、计算口径和出处放可展开依据，不用长段方法说明冒充分析。此条优先于下文旧16面板/时间轴展示约定；来源事实及历史原始归档保留。

2026-11-02 用户固定要求：以后每份复盘③情绪必须包含“市场连续跌停股票”，展示名称＋代码、连续天数、起始日及来源。第3路按连续开放日收盘跌停核验，完整无名单与缺源/未计算分别表达，不得用跌停总数或核心负反馈代替；主会话交付前检查。详见[连续跌停固定项](references/consecutive-limit-down.md)（生成流程要求，尚非组装器自动硬门）。

2026-11-02 用户固定要求：每日 HTML 必须生成“老师核心锚点”和“老师提到的指数关键点位”。第9路读取本次原文、主会话准备 `teacher_anchors_<REPORT_DATE>.html`；正式组装器核对所选数据库的 note ID、归档日和引文后，在老师章节生成默认可见的分组摘要；两张完整表与来源原文默认折叠（2026-11-03精简偏好）。保留确认条件、观点日期、不同老师分歧与转写待核；缺源明确显示，不把旧观点冒充今日事实。详见 [老师锚点与指数点位规范](references/html-report-template/teacher-anchors.md)。


2026-11-02 周末/休市图形修复（优先于下方“同日报告日”旧描述）：正式组装器和分钟 sidecar 生成器通过 `services.review_visual_context` 只读核验完整 SSE 交易日历，区分报告日 R、最近事实日 F、成分快照日 C。开放日 F=R，来源失败不回退；只有逐自然日完整证明 F 开放、(F,R] 全休市，才展示 F 的历史行情。日历缺失不猜测。分钟/容量/板块/新高/反馈图按 F 校验，事件日历与待验证清单仍按 R。行业优先 F 快照，缺失才允许采用 R 快照回看并显式 partial/非历史成分回放；已存在的失败 F 快照不得被覆盖，当前名称不能补证历史梯队资格。正式归档与原始回执日期不改写。容量兼容带“收盘/MA5”等标签的均线数值，并显示名称＋代码。断板分布读取 F 盘后归档；风格图读取严格上一开放日的 premium_backfill 并核验其自身来源/反馈日期，不依赖人气股回执，缺失组不补零。交付需检查16面板实际数据和交互，不只检查面板数量；详见 `visuals.md` 的日期契约与验收。



2026-11-03 用户取消默认Sites发布：每日复盘及修订默认交付本地HTML；只有用户明确要求发布到Sites时才执行发布，不自动上传或重试此前未完成的发布。现有站点及文件保留。按需发布参考见[Sites交付](references/sites-delivery.md)。

## 用户每日复盘默认模板（2026-10-30）

用户已确认：以后每日复盘默认沿用2026-10-29版多 Agent HTML 模板。此偏好优先于旧的入口选择说明；未明确要求其他形式时，走多 Agent HTML 流程，无需再次确认模板，不默认写入表单或计划层。

- 固定保留16类图表（不含涨停时间轴）、现有章节与可展开证据；行业与热门题材视角都保留。每次组装前按 `visuals.md`（HTML模板目录）逐项读取/核验当日来源与严格开放日窗口，并准备 `visual_identity_sources_<报告日>.json`；不能因未准备来源而静默省略图表。
- 涨停、梯队、新高及其他逐股明细默认展示“股票名称＋代码”。名称须与该事实日股票身份匹配；缺失或冲突写“名称待核”，不得只给裸代码而不说明缺口，也不得从旧日报复制名单。
- 热门题材保留原榜数量，分别展示已确认成员、有效性未核验的关联、涨停原因涉及股票。部分名单、未收录、来源失败与真实0必须区分；每日重新核验，不为凑齐数量补猜。
- 交付前核对16个图形面板及股票名称展示，保留来源跳转、搜索和手机布局检查。缺源时保留面板及明确状态，不宣称数据完整。摘要配图只使用对应报告日已生成且核验的图片，不复用旧日图；本偏好不新增定时任务或推送。

2026-10-30 热门题材视角：五日热力图增加“申万行业／热门题材”切换，题材使用逐日 `limit_cpt_list` 原榜聚合，默认今日原榜前10。原始信封/哈希/日期/排名/计数对账；未收录≠0、失败≠部分覆盖；泛概念及少量行业保留原榜口径，不声称剔ST。无完整当日成员归档时不编股票名单；多标签不能跨行加总。详见模板 `visuals.md`，同步 `review_theme_visuals.py` 与专项/浏览器验收。

2026-10-30 三图追加：正式HTML扩展为16类图形，②板块增加最近5开放日涨停数热力图、有效交易样本涨跌分布和首次/最后封板时间轴。五日U/ST回执优先读既有完整归档；统一报告日申万二级分类、缺源不补0、无行情不算平盘、ST名单与名称并集差异披露、五位封板时刻规范化，连线不表示持续封板。源契约见模板 `visuals.md`；同步 `review_sector_visuals.py` 与专项/浏览器验收，无业务写入或推送。

2026-10-30（用于10-29复盘）：图形层由九类扩展为十三类，增加热门板块涨停数（首板/连板/前日对照）、断板个股分布、固定昨日梯队去向及新高身份变迁。主会话须保存双日涨停/ST、当日日线与同日申万二级成员原始回执 `visual_identity_sources_<日期>.json`；正式组装及验收与来源逐项对账，缺源/失败保留，详情见模板 `visuals.md`。同日分类用于两日对照，热门不等于主线；不新增采集、业务写入或推送。同步身份服务测试与13面板浏览器验收。

2026-10-29：多 Agent HTML 默认采用「顶部摘要图（如已生成）→ 九类章节图表 → 折叠原始证据」。正式组装器内嵌本地图形脚本，直接投影已核验表格；缺失/错日灰显，不补零、不合成评分。只读表头与日期契约、imagegen配图命名及桌面/手机验收见 [图形层规范](references/html-report-template/visuals.md)。没有配图不阻塞，组装器不自动调用生图或复用旧日图片。

2026-10-26 取数修正（优先于下文旧高度描述）：连板高度趋势读取独立的 `current_height` 当日事实；旧日报缺该字段时可由同日完整涨停明细或带哈希/分页/日期证据的历史补采复算。当日高度不再受20日突破比较窗完整性限制，突破事件门仍严格不放宽。板块增量与趋势研究证据在完整日历确认休市后展示最近开放日，标明事实日与复核日；开放日来源失败不得跨日回退。历史反馈重算仅落本地证据，不修改旧盘后YAML或业务库。

2026-10-09：复盘 HTML 固定增加用户提供的「板块推演填空」11项与「情绪周期龙头接力」5项，分别位于②板块和⑤龙头；完整原文与两张思维导图内嵌。主会话按既有证据填写带日期、来源锚点、事实/判断标签的答案，缺项不补猜；竞价待验证、用户操作及仓位待填写。正式组装器只读注入，保持7 chunks/15 anchors；不新增采集、推送、业务写入。详见模板 `template-content.md`。

2026-09-20：三项观察固定进入正式HTML。②板块自动读取同日 `raw_data.sector_increment`；⑤龙头自动读取 `data/reports/trend-leader/<T>.review.json` 的放量后回踩、股东户数及已披露业绩，默认摘要＋折叠明细。趋势证据随原21:30扫描同批原子归档，并校验同日Markdown摘要SHA，禁止从当前池回填历史。缺失、错日、来源失败或覆盖不足明确进入ops；尚未生成不等于无信号。chunk不得手填这些模块，不影响容量资格、正式评分、计划层或原池状态机。详见模板「三项观察集成」。

2026-09-16：复盘 HTML 固定由正式组装器只读计算股指期货交割日程，覆盖 IF/IH/IC/IM；交割前 5 个交易日及当日，在速览与⑥节点默认可见提醒日期、到期合约、剩余交易日。以中金所第三个星期五规则和完整本地 SSE 日历推算，休市逐日顺延；日期标 `[判断]` 并明确尚未核验当月公告/临时调整，规则标 `[事实]`。缺日不猜、不补0，缺口进入 ops；不推断涨跌、不写业务库。详见模板「股指期货交割提醒」。

2026-09-16：复盘②板块由正式组装器自动注入「活跃板块调整风险」，读取同日盘后 `raw_data.sector_adjustment_risk`（缺键或受控补采恢复时读同日专用报告；恢复说明可见）。行业＋活跃概念，日线预警与60分钟确认分层，缺源 partial/source_failed 显式入ops；chunk不得手填模块。来源#826、候选认知及工程代理阈值见 [说明](/Users/alyx/tradeSystem/docs/sector-adjustment-risk.md)。不新增推送或计划写入。

本文件为**速查**；八步中每一步的**详细提问话术、占位示例与附录说明**见 [references/eight-step-prompt-templates.md](references/eight-step-prompt-templates.md)。

> **两种复盘形态**：本 SKILL 主流程是**单 Agent 表单式**复盘（review workbench 预填 + 引导填写 + 写库/钉钉）。
> 当用户要求「像之前那样出 HTML 复盘」「用多 agent 复盘 YYYY-MM-DD」时，改走 [references/multi-agent-review.md](references/multi-agent-review.md)：
> 9 路 subagent 仍完整采集 → 主会话只筛选变化、冲突、会改变总裁决或影响持仓的内容 → 精简正文 + 可折叠证据的只读 HTML 报告（`data/reports/复盘_*.html`）。每路主输出固定为 1 条裁决、最多 3 条相对上一交易日的增量事实、最多 2 条冲突/缺口、各 1 条 `confirm_if` / `invalidate_if`；完整事实和表格进入证据层。口径基线（单位换算 / 两市综指口径 `000001.SH + 399106.SZ` / ETF 拆分名单 / 北向禁用 / 红线）与 [HTML 模板](references/html-report-template/README.md) 不变。

多 Agent HTML 报告默认每节只显示「1 句裁决 + 最多 3 条证据 + 1 条证伪或缺口」，同一结论只允许在速览短引一次、在唯一归属章节完整解释一次；无新增内容只写一行，不生成空表。组装器对固定 7 chunks、15 anchors、Claim / evidence 结构、正文/附录预算和静态外部依赖做硬校验，超限必须定位责任章节并拒绝生成，不得自动删字。

①大势的「大类资产」由组装器从事实日 `post-market.yaml.raw_data.cross_asset_quotes` 自动展示布伦特原油、美元指数和 XAU/USD 的盘后参考报价及源时间。原商品表保留 WTI 与 COMEX 黄金。新增报价逐项缺失显式显示，并进入数据缺口。旧归档沿原规则。

①大势不得再被窄化为境内指数：路 1 必须读取报告窗口最近开放日的盘后归档；其中 `raw_data` 同时包含跨资产五类证据、人民币在岸即期与 USD/CNY 1Y C-Swap。2026-07-27 以前或盘后跨资产块缺失的旧归档才允许回退同日 `pre-market.yaml.market_data`，且必须把回退状态写入缺口。`s1` 默认可见区保留一句同时点明“大势 / 大类资产 / 外汇 / 掉期”的裁决；完整跨资产表与人民币即期/掉期表进入折叠证据，并分别使用 `data-cross-asset-context`、`data-rmb-fx-observation` 的 `v1 / missing-data` 结构化状态。组装器优先读取同日盘后外汇原始归档、以历史复盘补缺，按来源日保留最近8～15个日期，三序列独立更新并标注各自最新日；即期与1Y全价共轴、掉期点单列Pips。掉期报价为实线圆点、交易为虚线方点；相邻非空点的报价/交易切换以带来源说明的虚线连接，真实缺值断线；历史不足不补0、不插值。报告日为休市日时，`data-as-of` 仍指向最近事实日，`data-reviewed-through` 必须等于报告日；抓取时间不能冒充来源交易日，缺源必须在数据缺口可见，禁止静默省略。

①大势固定检查各大指数的**日线 MA5 是否即将死叉 MA10**，不能由15/30/60分钟均线替代。至少覆盖上证、深成、创业板、科创50、通达信微盘股（880823.TDX）和平均股价（880003）；报告若另列沪深300、上证50、中证500、中证1000等宽基，也逐一检查。读取截至事实日最近11个完整开放日收盘，逐日核对日期、唯一性与有效价格，计算今日/前日 MA5、MA10、归一化差距 `100×(MA5/MA10−1)`、点数差 `MA5−MA10` 及其日变化（以点数差收窄判断收敛）。当前由线上或相等转为严格线下才称“本日死叉”；此前已在线下称“死叉后仍在线下”；相等称“贴线”，不算死叉。“即将”默认采用明确情景：当前 MA5>MA10，假设下一开放日收盘等于今日收盘，滚动移除旧值后试算 MA5<MA10，标 `[判断] 次日平收情景死叉预警`；只收窄但未满足者写“收敛中，平收情景未死叉”，不得凭肉眼或任意百分比宣称即将发生。预警是条件试算而非方向预测；下一日若未发生按实际收盘解除/重判。默认可见区用一句话点名本日死叉、情景预警与缺失指数，完整数值表放①折叠证据；来源不足保留“未计算”并进入数据缺口。本项是复盘必查流程，当前不新增组装器自动注入或硬门，不改正式评分、计划或持仓。

①还固定携带六指数（上证、深成、创业板、科创50、国证2000代理、平均股价）的 15/30/60 分钟 K 线结构。正式组装前必须运行 `build_index_intraday_manifest.py` 生成 `index_intraday_<REPORT_DATE>.json`；组装器默认可见区只注入 1 句跨周期 MA5 传导结论，18 组明细统一放折叠表，逐行压缩展示 MA5/10/20、MACD、近30根高低点与机械底背离。完整态必须恰好 18 行且末根均为目标日 15:00；部分失败保留有效行并自动登记 `ops`，全缺使用结构化 `missing-data`，sidecar 缺失或错日一律拒绝正式落盘。禁止用日线或其他指数补位。

③情绪固定消费同日 `data/reports/emotion-leader/<T>.json`，由组装器自动注入 `data-emotion-leader`，chunk 不得手写：默认可见 status、历史覆盖、增量刷新模式/数量、活跃/归档、今日涨停/创新高、今日晋级核心与新增二连板候选，当期核心与历史核心退潮反馈（含修复）分区，各前12只；人工确认含确认日起5个交易日有效（age 0..4），最近10个交易日内涨停（age 0..9）、有效人工确认或已刷新核验的当日生命周期新高进入当期。组内先比较数据可判、历史最高板，再比较有效人工优先权、最近涨停日（缺失用启动日）、最大涨幅、创新高和当日绝对涨跌幅；不设正涨幅门槛。日历按逐自然日完整的 trade_calendar 验证，不用行情样本数计龄；缺日历/行情/确认日期单列待核验，不判为退潮。人工到期也适用超过20交易日且回撤≤−30%的归档规则，无涨停记录者从最后确认日计龄；归档缓存保留真实 metric_as_of，不作为今日反馈。 source_errors 保留。组装器还汇总该目录最近最多 20 份日报，固定注入默认可见的 `data-emotion-height-chart` 静态 SVG，逐日展示非 ST 二板及以上最高连板；可用历史少于 2 日使用 `missing-data`，确认无符合项才记 0，日报缺失或高度不可判必须保留为断线并标 `partial`，不得补 0 或插值。当日展示必须明示“强正反馈 / 弱正反馈 / 负反馈 / 跌停负反馈 / 平盘 / 未计算”，不得把回撤核心只笼统写成“震荡”；同高度、同人工确认状态时启动日越新越靠前。波段逐行标 `[判断]`；`partial` 如实披露缺口并保留有效明细，`source_failed` 或 JSON 缺失/损坏使用 `missing-data`，只有 `ok` 真空池才允许 `none`，不得把失败写成 0 或空池。同一 JSON 的 `height_breakthrough` 还由组装器自动注入 ⑥节点的 `data-emotion-node`：目标日非 ST 最高连板严格超过此前 20 个开放日最高值时，高度对比标 `[事实]`，对应核心启动日仅标为 `[判断] 情绪节点日候选`；比较窗或启动日证据不完整必须显示 `missing-data`。

③情绪还由正式组装器只读同日与严格上一开放日的 `emotion-leader` JSON、同日与 T-1 盘后归档，自动注入唯一默认可见的 `data-emotion-change="v1|missing-data"` 五段卡，固定按“阶段结论—止跌信号—新周期确认—代表个股—数据状态”展示。市场层比较涨停/跌停、炸板率、首板、二板及以上、最高板和两级晋级率；个股层从 T-1 前12只核心核对负反馈修复、继续负反馈和由正转负；断板层展示样本数、开收盘上涨率与中位数、再次涨停/跌停及低开转收涨代表；新周期层必须显示 `height_breakthrough` 与此前20个开放日高度比较。止跌与新周期只允许“增强/中性/减弱/未计算”，阶段标签只允许既定七类并标 `[判断]`。严格 T-1、逐股事实、断板样本或高度窗缺失时必须降级为 `partial/missing-data/未计算` 并进入 `ops`，不得以更早日期代替、不得补0；chunk 不得自行注入。

③情绪还必须固定纳入两类事后反馈：`data/reports/shock-feedback/<T>.md` 的异动监管后 T+1/T+3/T+5/T+10 反馈，以及 `daily/<T>/post-market.yaml.raw_data.board_break_feedback` 的 `T-2 连板→T-1 断板→T 日` 开盘/收盘反馈。两类明细都放入折叠证据，分别使用 `data-shock-feedback` 与 `data-board-break-feedback` 的 `v1 / none / missing-data` 状态；上游 `partial` 有有效样本时必须保留明细并在 `ops` 披露，有效样本为 0 时使用 `missing-data + partial`；`empty` 或完整无断板样本才可写 `none`，`source_failed` 不得伪装成 0。断板反馈是独立市场反馈统计，不得套用 `board-break` 观察清单的主板、涨幅上限、非跌停或 PK 选股门槛。

④风格必须把同一份断板反馈纳入风格化赚钱效应，并在默认可见区输出唯一 `data-style-board-break-feedback="v1|none|missing-data"` 聚合摘要：样本/覆盖率、开盘均值与中位数/高开率、收盘均值与中位数/收涨率、再涨停与跌停计数都要与③逐股明细对账。完整 `ok` 且有样本时，这份聚合事实同时作为 `style_regime.board_break_realization` 的独立客观来源；`partial/source_failed` 只披露状态和有效样本，不得当作完整评分证据、不得补 0。③保留逐股事实，④只保留聚合指标，禁止复制整张明细表。

④还由组装器固定注入唯一 `data-style-market-effect="v1|missing-data"`，chunk 不得手写。该模块从最近最多 5 份可用 `daily/<T>/post-market.yaml.raw_data.limit_up.stocks` 重算非 ST 涨停宽度：10cm / 20cm / 30cm 各自展示总数、首板、连板和最高高度，总量与逐股池、`count_ex_st / consecutive_board_count_ex_st / highest_board_ex_st` 必须对账；最近样本逐日显示总涨停/首板/连板/10cm/20cm/30cm，北交所按 `.BJ` 身份单独展开当前涨停并严格等于 30cm 分项。模块内唯一 `data-style-shock-feedback="v1|none|missing-data"` 从同日严重异动报告的汇总统计展示 T+1/T+3/T+5/T+10 中位数与正收益样本；每个地平线只统计已走满样本，`partial/source_failed` 自动进入 `ops`，不得补 0。涨停宽度/北交所标 `[事实]`，跨样本严重异动汇总标 `[判断]`。

④同时由组装器从报告日 `daily/<T>/post-market.yaml.raw_data.low_price_effect` 固定注入唯一 `data-style-low-price-effect="v1|missing-data"`，chunk 不得手写。`v1` 默认用图展示当日收盘价 `<=10` 元低价股的样本数、涨跌中位、上涨率及相对全市场中位差，均值、`>=5%` / `<=-5%` 尾部、真实涨跌停率和成交额占比保留在折叠完整统计，并拆 `<=5` 元与 `5～10` 元两档；口径严格使用当日未复权收盘价，剔除 ST/退市与沪深 B 股。`partial` 保留仍可验证的核心统计，把不可判辅助项写成“未计算”并进入 `ops`；`source_failed` 或同日块缺失使用 `missing-data`，不得回退旧交易日、补 0 或伪装成样本 0。

④风格统计龙虎榜机构席位时，信息层级必须以“全部机构席位（含单向及双向）”为主、“单向席位”为辅。主表至少展示机构净买 Top 3 与净卖 Top 3，逐股给出机构买入/卖出/净额、当日涨跌幅/换手/成交额、龙虎榜整体买入/卖出/净额及上榜原因；若原始证据只留存机构净额，必须在该行明示“买卖分项未留存”，不得伪造分项。单日段与多日段不直加。

单向席位仍先按 `(ts_code, exalter, reason, buy, sell)` 指纹去重，并严格以 `buy>0 且 sell=0` / `sell>0 且 buy=0` 判定，不得用净额正负代替。展示上只作辅助观察：“只买不卖”与“只卖不买”合并为一张精简表，单日段按单向金额取 Top 6、多日段取 Top 3，只保留榜单段、股票、方向、单向金额、当日涨幅及申万二级/主要题材；同股反向单向席位可保留两行。不再另列逐席金额、该股机构合计、龙虎榜整体、上榜原因或个股归属对照表，这些上下文由全部机构主表承载。单向板块/题材汇总合并为一张表，申万二级和题材各只展示单向总额 Top 3；单日/多日用榜单段列区分，同股且只买/只卖金额完全相同的多个题材合并一行。题材一股多标签不可求和；当前成员关系必须标取数时间与覆盖状态。`buy>0 且 sell>0` 的同席位混合买卖只进入全部机构主表；“机构专用”只能称席位，不得解释为可识别的机构家数。

HTML 默认展示顺序为：`速览 → 三位一体重点因子 → ⓪前日判分 → ①–⑦ → 老师观点 → 行业信息 → 认知对照 → ⑧次日计划 → 数据缺口`。「仓位环境与纪律参考（影子）」与独立「次日推演」不再生成，也不得出现在章节导航。重点因子仍必须在 9 路完整采集、八步复盘与认知对照综合完成后生成，只是在 HTML 中前置展示，不得因展示顺序提前而跳过后续事实输入。该章节必须用 `data-factor-mode` 区分正式 `factor-score`、`rule_only`、人工影子分析或明确无数据；未运行正式评分时必须使用 `shadow` 并写明“影子口径、不写库”。

多 Agent HTML 中的“容量中军”必须从全市场成交额排名**独立筛选**，不得把 `trend_leader_pool`、`leader_tracking` 或最票身份直接当成容量资格：`core` = 当日全市场成交额排名 ≤30 且归属方向成交额排名 ≤2；`candidate` = 当日全市场成交额排名 31～50 且归属方向成交额排名 ≤2。最近 5 个开放交易日进入 Top50 的次数只展示容量连续性，不能覆盖当日成交额门槛。未达门槛者只能进入“趋势池历史代表”或“辨识度票”分表，禁止使用“旧池中军”标签；⑤必须输出结构化容量表、完整来源下的无合格项声明，或来源不足声明。完整筛选、健康度和 HTML 元数据契约见 [多 Agent 流程](references/multi-agent-review.md#容量中军独立筛选硬契约) 与 [HTML 模板](references/html-report-template/README.md#容量中军元数据硬门)。

容量排名不能由 Agent 自报：主会话选定 1～3 个申万二级方向后，必须运行模板内 `build_capacity_manifest.py`，从只读镜像生成 `capacity_<REPORT_DATE>.json`；官方 `assemble_report.py` 落盘时默认读取该 sidecar，并逐 `ts_code` 对账全部资格行。禁止手写、编辑或复制旧 sidecar；helper 返回失败 sidecar 时，⑤只能使用结构化 `missing-data` 并在数据缺口保持可见，不能绕过 sidecar 发布。

②板块的集中度、“主升方向 × 辨识度个股”和申万二级每日趋势标签不得被精简掉：默认正文固定保留 1 句集中度裁决，以及 1 句同时区分 `[事实]` 半年线/年线与 `[判断]` 近期价量共振的标签汇总；折叠证据分别保留唯一集中度表、唯一标签命中并集、唯一主升辨识度矩阵及与之成对的主跌辨识度矩阵。标签固定使用 `close>MA144/MA233` 和最近 10 个交易快照日内价量同日突破此前 20 日高点的口径，命中数、数据不足数与逐行布尔值必须对账；无命中、部分覆盖与来源缺失使用不同结构化状态，禁止静默省略。②折叠证据另固定携带全行业拥挤度快照（路2 跑只读 `sector-crowding report`：占比/分位、斜率分位、双高清单状态；其中趋势标签为组装器硬门，其余为文档级要求），命名「全行业交易拥挤度」与 Top20 主线集中度分表不混排，缺失时在数据缺口登记。⑥节点同样固定保留 1 句未来事件窗裁决、报告日后 7 个自然日的结构化证据，以及组装器自动生成的情绪高度节点联动三态；启动日候选不占用或替代未来事件窗。具体硬门见 [板块集中度与辨识度硬门](references/html-report-template/README.md#板块集中度与主升主跌辨识度硬门)、[板块趋势标签硬门](references/html-report-template/README.md#板块趋势标签硬门) 和 [事件窗硬门](references/html-report-template/README.md#未来七日事件窗硬门)。

⑤龙头还必须保留“历史新高结构”：默认正文 1 句前复权滚动 60/120/250 日新高裁决与最多 3 条增量证据，完整双日计数、行业 Top3/CR3、名单延续和代表票进入折叠层。该口径由 `build_new_high_structure_manifest.py` 对最近 251 个开放日的 `daily.high × adj_factor` 只读重算，不能拿 `daily_new_high_stats` 的全历史高水位结果代替；无法完整重算时必须输出结构化 `missing-data` 和可见缺口，不得静默删除。详见 [历史新高结构硬门](references/html-report-template/README.md#历史新高结构硬门)。

③情绪同时固定携带独立的「断板反包候选双排名」：正式组装器只读同日 `data/reports/board-break/<T>.md`，自动注入默认折叠的唯一 `data-board-break-ranking="v1|none|missing-data"`；完整展示所有候选的代码、名称、连板高度、断板日涨幅、行业、加权分及排名、PK 胜场及排名和分歧标记，不重跑评分、不截成 Top3、不搬入交易动作或参考价位。PK 未运行/不足两只/熔断时显示“PK未计算”，PK 强池外保留加权名次并注明未进池；评分维度缺口或熔断使用 `partial` 并登记 `ops`。只有三项核心来源成功且有明确健康空候选收据才用 `none`，错日、来源失败或格式损坏用 `missing-data + source_failed`，不得补 0。榜单与原文快照逐项对账，chunk 禁止手写；它不替代③断板股次日反馈，也不进入④风格评分事实源。详细契约见模板「断板反包候选双排名硬门」。2026-11-16新增反包后再断板分支：兼容原10列与新11列表，昨日真实1板与前段高度分列；不明身份的1板仍拒绝，新分支缺源须保留partial及ops，不得把原分支成功等同两分支完整。

①各大指数同时执行[趋势、动能、量价与跨周期检查](references/index-analysis.md)，第1路必须读取该规范：保留原日线MA5/MA10表，补充MA5方向、日线MACD最后5日变化、同指数5日量价及60分钟对照；正文合并为一句综合摘要，数值与条件放折叠证据。日线MACD固定124个完整开放日预热并保留最后5日，量能不足单项未计算；国证2000分钟代理不得与通达信微盘股或历史中证2000日线合并为同指数共振。修复与转弱证据双向检查，未来条件标 `[判断]`，缺口进入 `ops`；不由死叉推导必跌或中阴线。本项为Agent生成流程要求，尚非组装器自动计算或强制硬门。

2026-11-17 阅读优化续：正式组装器内嵌`review_reading.js/.css`，⓪按原条件结果分别汇总各来源表，⑧按原验证时点分组；保留ID、原日期、条件、失效标准及原表跳转，不混合系统/老师样本、不自动打分，复合状态保持原文。缺口卡说明“缺什么、影响什么判断”，完整原说明折叠保留；模板区分完整、部分整理、待验证、待填写。手机端将七类宽趋势图拆成单指标小图并提供日期选择，缺值断线；源表缺失保留原图。20日图表逐日数值表须留在本页折叠证据，不能仅外置附件；长逐股名单可外置。详见HTML模板说明，旧报告仅另存预览。

## 精简阅读默认（2026-11-03）

复盘默认以摘要与图表表达：大涨大跌广度用当日数量/占比与近20开放日趋势；情绪用双日对照与晋级比例；昨日涨停反馈分开显示触高率、收阴率与开收盘反馈；风格用10/20/30cm首板/连板堆叠、各期限异动反馈及低价股分档对比。长统计口径、完整名单与重复原始数字默认折叠，必要图例、事实日期、分母和缺口保持可见。未知不补零，不把缺日连成完整趋势，不把不同期限样本当同一组合。

老师核心锚点按老师汇总，指数点位按指数汇总，默认展示注明条数的摘要摘录；多份来源不同口径不合并为共识，完整条件、原话、出处和各来源对照默认折叠。汇总保留原有条件和待验证状态，不能把历史观察写成当前确定结论。后续复盘沿用此阅读层次；交付仍默认本地HTML，Sites只在用户明确要求时发布。

## 使用场景

①大势新增必答「当下增量资金是什么、依据是什么」：主会话综合ETF申赎、融资、机构席位及量价/风格证据，按[增量资金推断](references/incremental-capital.md)生成默认可见判断和折叠证据表。具体候选须两类同日完整支持，至少一类对应渠道直接证据；明确反证、日期、数值、覆盖和可信度，不将成交额当净流入、不猜最终投资者身份。组装器校验结构，缺模块自动显示无法识别及ops缺口；旧归档不修改。

当用户说：

- 「开始今天的复盘」
- 「帮我复盘」
- 「打开复盘工作台」
- 「看一下今天的复盘预填充」
- 「做三位一体因子评分 / 看 20 日影子指标」

时激活此 skill。

## 优先入口

优先使用仓库根目录：

```bash
make review-open DATE=YYYY-MM-DD
make review-prefill DATE=YYYY-MM-DD
make notes-search KEYWORD=主线 FROM=YYYY-MM-DD TO=YYYY-MM-DD
make db-search KEYWORD=情绪 FROM=YYYY-MM-DD TO=YYYY-MM-DD
python3 main.py review factor-score --date YYYY-MM-DD --input-by USER [--json]
python3 main.py review factor-metrics [--days 20] [--json]
```

需要调试时再使用 API：

- `GET /api/review/{date}/prefill`
- `GET /api/review/{date}`
- `PUT /api/review/{date}`
- `POST /api/review/{date}/to-draft`
- `POST /api/review-factors/{date}/score`
- `GET /api/review-factors/{date}/evaluation`
- `PUT /api/review-factors/{date}/evaluation`
- `GET /api/review-factors/metrics?days=20`

## 核心流程

1. 先确认复盘日期。
2. 拉取预填充数据，先展示客观事实，再引导用户填写主观判断。（逐步提问时可打开 [附录话术模板](references/eight-step-prompt-templates.md)。）
   其中 `projection_candidates.facts` 会同时返回 `emotion_leader` / `capacity_leader`，兼容字段 `lead_stock` 默认跟随 `capacity_leader`；资金流源字段里的股票只作“资金流字段股”参考，不要直接当成板块龙头结论。老师笔记 `sectors` 若是自由文本且匹配不到已知板块，不应直接升格成候选板块。
   预填充同时会返回 `cognitions_by_step`（按八步聚合的 `status=active` 底层认知，每步最多 5 条），用法见下文「认知联动」章节。
3. 输出第 0 节「前日对照判分」（见下文「前日对照判分（T-1 验证）」章节）：前日观察打分 vs 当日实际、前日老师方向性观点判分。若 T-1 无打分文件或无可判分观点，对应子块写「本日不适用」，不要静默省略。
4. 按八步复盘法汇总：
   - 大盘分析
   - 板块梳理（机构定价视角可引用 `python3 main.py research-digest trend` 的申万一级研报覆盖占比 [事实] 计数；「哪些板块覆盖热度上行/下行」属趋势解读，提及时标 [判断]。**定位=机构议程背景，禁止当短线方向先验引用**——2026-07 实测覆盖 Δpp 与后 1~2 日板块涨跌 Spearman≈0[单期样本]，它反映卖方研究日历而非资金轮动；数据不足时跳过，不强行引用。`--json` 每行业附 `streak_up` 连续上行有效日数[滚动窗份额逐窗严格递增尾部步数]，「覆盖持续上行」只作机构关注度提升的中期观察信号[判断]（出处参照 teacher_notes#614 鞠磊「医药研报覆盖显著增加是机构关注度提升的观察信号」），同样不作短线先验）
   - 情绪周期
   - 风格化赚钱效应
   - 龙头 / 最票识别（**Agent 主动推荐**：进入此步时，Agent 先读取预填候选 `step5_leaders` + 历史最票 `leader_tracking` + 前 4 步上下文 + [最票方法论](../sector-projection-analysis/references/leader-identification.md)，综合分析后输出结构化最票推荐，标注 `[判断]`，等用户确认/修改后再录入）
   - 节点判断
   - 持仓检视
   - 次日计划
   - 最票备选隔离（2026-10-13）：LLM 判为「备选」的条目仅存入 `backup_candidates` 观察区，不授予最票属性、不占可确认名额，也不因名单不足而用容量兜底重新入选；「剔除」不进入确认名单。显式备选/剔除状态优先于旧 `leader_role`/`attribute_type`，不因缺失或失败的 LLM 状态而失效；新稿标记 `candidate_policy.backups_observation_only=true`，分别统计备选与剔除数。旧稿展示隔离降级项并提示重新生成，`confirm` 在事务前拒绝含降级状态的主名单及空主名单；观察区不随「全部录入」写入。未带降级状态的正常模型失败/`--no-llm` 兜底口径不变。
   - 每日 21:00 会由 `python3 main.py daily-leaders propose --push` 生成第 5 步「龙头 / 最票」候选确认稿并推送钉钉 Markdown；候选优先按当前申万二级分组，概念仅作来源证据，未映射票统一标「未分类」；以趋势中军/连板核心/前排活跃/弹性前排为语义属性，程序强制同板块同属性仅 1 只、股票全局唯一、最终最多 15 只。LLM 必须完整覆盖受控候选池且不得夹带池外股票，否则按同约束确定性兜底。v1 只作为确认草稿，用户在 Codex 中确认后再由 Agent 执行 `python3 main.py daily-leaders confirm --date YYYY-MM-DD --input-by codex` 写入复盘第 5 步并同步 `leader_tracking`；确认入口复用提案层的 Unicode 空白压缩板块键，并在事务前重新校验上述三项硬约束，旧稿不合规则拒绝而不静默裁剪。合法股票代码规范为裸 6 位身份；同股同板块属性的旧名称型 tracking 行仅在全库及同批名称代码映射无歧义时于该事务内迁移或合并，避免历史误归与分叉。不要描述为钉钉按钮回调已可写回。
5. 保存前先给用户一版结构化复盘摘要，用户确认后再写入。
6. 若处于三位一体 20 日影子期，保存后按下文「三位一体因子影子评分」执行评分与专属人工确认；系统建议不能代替用户确认。
7. 若用户要把复盘直接衔接到次日计划，保存后调用 `POST /api/review/{date}/to-draft`，只生成 observation / draft，不确认正式计划；当前转换实现只读取 `step1_market` 与 `step2_sectors`，忽略 `step8_plan` 及其 `key_factor / secondary_factors` 兼容镜像，**不得把 factor 评分、确认或回验结果手工补进 `TradeDraft`**。

## 三位一体因子影子评分（20 个有效交易日）

这是复盘内的**影子观察层**，不是交易计划生成器：

1. `factor-score` 从当日复盘第 1～6 步与 `prefill` 生成四张固定因子证据卡：`market_node / sector_rhythm / style_regime / leader_signal`。`style_regime` 的独立客观来源族是指数相对强弱、10/20/30cm 板型混合、已实现溢价；`leader_signal` 的独立客观来源族是剔除 ST 的连板梯队、晋级实现与前高标回验。`promotion_realization` 当前只保证 `promotion.trade_date` 与评分日一致；`prior_core_feedback` 的来源日必须等于 `trade_calendar` 严格上一开放日，不得以 `prefill.prev_market` 的最近行情日替代。日期血缘优先读取显式 `popularity_provenance`，该键存在但类型非法或日期错位时直接拒绝且不得 fallback，只有历史数据完全缺少该键时，才允许用同一 `style_factors.promotion.prev_date / trade_date` 作兼容 fallback。来源日期缺失或错位不得抬高证据质量。规则门、证据质量、封顶与总分由程序控制，不喂给 LLM；主观 context 可供解释，但不能抬高客观门槛。
2. 第 1 层 LLM 只给四因子相对重要度，程序重算后选主因子；只有主因子成立且存在候选时，才把该主因子的受控证据卡传入第 2 层，对确定性排序中的最多 6 个 `candidate_tier=core` 板块评分。`watch/context` 不得升格；Step 5 人工最票与自动 leader 名称只能作为标注 `[判断]` 的 context，不能伪装成客观来源或提升证据质量。每行必须引用至少一条正向证据和一个 T+1 check；所有分数只表示相对重要度，**不是概率、胜率或买卖建议，也不得进入 `TradeDraft` / `TradePlan`**。
3. 因子层失败时不展示数字 LLM 分，只允许唯一规则降级或“不确定”；板块层失败时保留已成立的主因子，并回退到确定性 `core` 排序。`sector_failed` 是完整可展示的部分降级结果，可命中缓存；需要重跑时显式传 `--retry-of-run-id`，新建 append-only 子 run，不覆盖旧 run。
4. 展示系统建议后，必须让用户三选一：`accepted`（接受）、`overridden`（改选，必须写 `override_reason`）或 `undetermined`（看不懂/不确认）。CLI 入口：

```bash
python3 main.py review factor-score --date YYYY-MM-DD --input-by USER [--steps-file steps.json] [--no-llm] [--retry-of-run-id RUN_ID] [--json]
python3 main.py review factor-confirm --date YYYY-MM-DD --run-id RUN_ID --decision-file decision.json --input-by USER [--json]
```

不带 `--no-llm` 时必须显式配置非空 `LLM_MODEL`；系统不会偷偷选默认模型。`--no-llm` 只跑规则门并产出 `rule_only` 影子建议。

`decision.json` 示例：

```json
{"status":"accepted"}
{"status":"overridden","primary_factor":"style_regime","supporting_factors":["market_node"],"override_reason":"人工看到不同连接"}
{"status":"undetermined","override_reason":"看不懂，继续观察"}
```

`factor-score` 只追加审计 score run，但仍必须带 `--input-by`：每次有效请求都追加 `daily_review_factor_score_requests`，缓存命中也记录当前请求者与 resolved run；请求者不参与 cache key，旧 run 的 `diagnostics.request.input_by` 保留首次请求信息。`POST /api/review-factors/{date}/score` 的 `input_by` 同样是运行时必填，缺失、空值或仅空白均返回 422；Web 显式传 `web`，且 `input_by` 不进入 cache key。评分、人工确认与回验仅接受完整交易日历中的开放日，写入必须显式标注 `--input-by` / `input_by`。确认时服务端必须在同一写事务内用当前预填与第 1～6 步重建证据摘要；摘要与 score run 不一致时拒绝确认并要求重跑。CLI `factor-confirm` 读取数据库已保存步骤，因此通过 `--steps-file` 评分的内容必须先保存到同日复盘，再基于当前内容重跑评分。确认只写 `daily_reviews.step8_plan.factor_decision`，并镜像兼容字段 `key_factor / secondary_factors`；其他第 8 步内容必须保留。确认后，Web/API 或 `daily-leaders confirm` 实际改写第 1～6 步时必须同步清除旧决定及兼容镜像，防止回验消费陈旧结论。未确认前不得写入 `factor_decision`。`to-draft` 只读取第 1、2 步，不读取第 8 步或上述兼容镜像；CLI/API/Web 都不得因此创建或更新 `TradeDraft` / `TradePlan`。

### 严格 T+1 与 20 日指标

- 来源日与回验日都必须是完整交易日历中的开放日，且回验日必须是来源复盘日的**严格下一交易日**。程序按主因子比较来源 run 证据快照与次日客观事实：大盘比较方向，风格比较可比维度，板块比较 core 连续性，龙头比较客观梯队事实；不可比才返回 `missing_data`。人工再确认 `hit / partial / miss / missing_data / not_applicable`。
- CLI `factor-evaluate` 会合并“生成建议 + 人工确认”两步；`--run-id` 不传时优先取来源日已确认 run，否则取最新可用 run：

```bash
python3 main.py review factor-evaluate --date T_PLUS_1 --source-date SOURCE_DATE [--run-id RUN_ID] --outcome hit|partial|miss|missing_data|not_applicable --input-by USER [--note TEXT] [--json]
python3 main.py review factor-metrics [--days 20] [--json]
```

- “20 日影子模式”只统计开放交易日；同日存在 retry 时优先采用人工决定引用的 canonical run，无确认时再取最新可缓存有效 run，避免失败 retry 覆盖已确认父 run。用 `factor-metrics --days 20` 比较成功率、降级率、覆盖率、接受/改选与分组表现；它不是自动定时器或放行开关。
- API 对应为 `POST /api/review-factors/{date}/score`、`GET/PUT /api/review-factors/{date}/evaluation`、`GET /api/review-factors/metrics?days=20`。评分 body 的 `input_by` 运行时必填，缺失、空值或仅空白返回 422；Web 必须显式传 `web`，且 `input_by` 不进入 cache key。因子人工确认没有单独的 `review-factors` endpoint，Web/API 走 `PUT /api/review/{date}` 的 `step8_plan.factor_decision`，同样必须带 `score_run_id / status / input_by`。

## 保存字段契约

复盘工作台是结构化表单。Agent 写入时优先使用页面字段：

- `step1_market.notes`（开头放第 0 节「前日验证」段，见「前日对照判分」章节）
- `step2_sectors.selection_summary / projections / next_day_focus / notes`
- `step3_emotion.phase / transition.reason / notes`
- `step4_style.preference / effects / notes`
- `step5_leaders.top_leaders / transition / notes`
- `step6_nodes.market_node / sector_node / style_node / overall`
- `step7_positions.positions[].action_plan`
  - 涉及"建仓周期"复盘时,可调 `db thesis-review --id N --executed-as-planned {0,1,2} --input-by U [--lessons --discipline-score --exit-trigger]` 写到 `thesis_review` 表(plan precious-crunching-ocean v24)
- `step8_plan.key_factor / watch_directions / risks / discipline / summary`
- `step8_plan.factor_decision`（三位一体人工确认：`score_run_id / status / primary_factor / supporting_factors / override_reason / confirmed_at / input_by`；同时镜像 `key_factor / secondary_factors`，但不进入 `TradeDraft`）

`PUT /api/review/{date}` 会兼容摘要式 `facts / judgement / plan / holdings` 写入并轻量映射到页面可见字段，但这只是兜底；正式复盘稿仍应按上面的表单字段组织，避免“API 保存成功但页面看不到重点内容”。若 `step5_leaders` 的股票展示包含非法代码后缀，或展示内代码与显式 `stock_code` 冲突，接口返回 422，并在同一事务内回滚复盘与 `leader_tracking` 写入。

## 前日对照判分（T-1 验证）

从 v1.5 起，每次复盘在进入八步**之前**，先产出第 0 节「前日对照判分」；保存时并入 `step1_market.notes` 开头的「前日验证」段。两个子块都要出现（不适用时显式写「本日不适用」）：

### 0a. 前日观察打分 vs 当日实际

- 若存在 `data/reports/观察股打分_<T-1>.md`（观察股打分的标准落盘位置与命名），或 T-1 复盘含观察优先级排序，则用当日真实行情（tushare 只读）对照：
  - 高 / 中 / 低分组的当日平均涨跌；
  - 各维度分（题材 / 位置 / 承接 / 情绪）与当日收益的方向一致性，重点标记**反向失效的维度**（如兑现日「前日承接强」次日反而领跌）。
- 结论全部标 `[判断]`。单日样本噪音大，**单日反向不构成框架否定**；同一维度连续多日（参考阈值 ≥3 个交易日）同向失效，才升级为打分框架修订议题。

### 0b. 老师观点判分（多空对照记分）

- 从 T-1 `teacher_notes` 提取**次日可验证的方向性观点**：有明确验证点或失效条件的短线观点才可判分；swing / 中长线观点标 `pending`，不判死。
- 用当日事实（指数、申万行业涨跌、关键个股）逐条判 `✓ 命中 / ✗ 落空 / ◐ 部分 / pending`，同时记录当日市况标签（如「兑现日」「修复日」「风格切换日」）——跨日累计后形成「谁在什么市况下更准」的先验。
- 判分表进复盘报告第 0 节；老师观点原文引用一律标「老师观点」，判分结论标 `[判断]`。

### 边界与红线

- 判分对象是「观点 vs 事实」的对照，不评价老师个人，**不得**由判分结果推导出「跟随 / 回避某老师」类操作建议。
- 判分中发现的可复用模式（如「兑现日盘中反包次日多为反向指标」）→ **切到 [`cognition-evolution`](../cognition-evolution/SKILL.md)** 出强候选卡片，用户确认后才落库；本 skill 只判分、只记录，不写认知库（与「认知联动 · 边界」同一约束）。
- 第 0 节所有内容不构成买卖建议。

## 认知联动（cognitions_by_step）

从 v1.4 起，`GET /api/review/{date}/prefill` 额外返回 `cognitions_by_step`：按八步聚合的 `status=active` 底层认知快照（来自 [`cognition-evolution`](../cognition-evolution/SKILL.md) 沉淀的 `trading_cognitions`）。对应 Web 复盘工作台每步顶部的「相关底层认知」只读面板。

### 每一步都要做的一件事

进入每个步骤 **之前**，先扫 `cognitions_by_step.<step_key>`：

- 若数组非空，**用 1–2 句自然语言**把相关认知「挂到」当前步骤的主观引导中（例如：「这里有一条 active 认知『连板高度决定板块生命周期』，置信度 80%，你判断板块节奏时是否适用？」）
- 若与当前事实冲突，**必须显式指出冲突**并询问用户（不要替用户选择哪条正确）
- 若数组为空，**不要强行编造**或绕行去 `/api/cognition` 查全集——本步骤没有沉淀的认知，按正常话术推进

### 步骤 → category 映射（只读，与后端 `_STEP_CATEGORY_MAP` 对齐）

| 步骤 | step_key | 覆盖 category |
|------|----------|---------------|
| 大盘分析 | `step1_market` | `structure`, `macro`, `cycle` |
| 板块梳理 | `step2_sectors` | `structure`, `signal` |
| 情绪周期 | `step3_emotion` | `sentiment` |
| 风格化赚钱效应 | `step4_style` | `structure`, `signal` |
| 龙头 / 最票 | `step5_leaders` | `execution` |
| 节点判断 | `step6_nodes` | `cycle`, `position` |
| 持仓检视 | `step7_positions` | `sizing`, `position`, `execution`, `fundamental` |
| 次日计划 | `step8_plan` | `execution`, `synthesis`, `valuation` |

排序规则：`confidence DESC, instance_count DESC, updated_at DESC, cognition_id ASC`，每步最多 5 条；字段白名单包含 `cognition_id / title / category / sub_category / evidence_level / confidence / instance_count / validated_count / invalidated_count / pattern / conflict_group / tags`。

### 边界：引用 ≠ 验证

- **本 skill 只「引用」不「验证」**：复盘对话中**禁止**调用 `python3 main.py knowledge instance-add / validate / cognition-refine` 等写操作
- 若在引用过程中用户发现「这条认知今天又被一次验证 / 推翻」，**切到** [`cognition-evolution`](../cognition-evolution/SKILL.md) 处理实例录入与验证
- 若用户认为某条认知需要 refine 或 deprecate，**同样切到 `cognition-evolution`**，不要在复盘对话里就地修认知

## 禁止事项

- 不要替用户臆造主观判断。
- 不要把 `[判断]` 写成 `[事实]`。
- 不要在用户未确认前直接提交 `PUT /api/review/{date}`。
- 不要把复盘工作台任务误当成 `TradePlan` 确认流程。
- 不要把 factor 系统建议自动视为用户决定；必须人工 `accepted / overridden / undetermined` 后才写 `factor_decision`。
- 不要把 factor score run、`factor_decision`、T+1 回验或 20 日指标写入/转换为 `TradeDraft`、`TradePlan` 或交易池。
- 不要在用户否定最票推荐后反复质疑——用户拍板即以用户结论为准。
- **不要在复盘对话里调用 `instance-add` / `validate` / `cognition-refine` 等认知写操作**（见上文「认知联动 · 边界」），需求切到 `cognition-evolution`。
- 不要把 `cognitions_by_step` 的认知标题或 pattern **当作客观事实**引用——它们是过往沉淀的**判断体系**，需和当日事实对照后再决定是否采纳。

## 最小验证

- `make review-prefill DATE=YYYY-MM-DD` 或 `GET /api/review/{date}/prefill` 能返回数据。
- 保存后重新读取 `GET /api/review/{date}`，确认内容存在。
- 保存后打开 `/review/{date}` 做页面级验证，至少检查 1–2 个关键文本可见；若页面提示“当前存在本地草稿，可能覆盖服务端版本”，先按用户意图选择本地草稿或服务端版本。
- 若当天数据缺失，明确提示先切到 `market-tasks` 补跑采集。

## 切换条件

- 若缺少当日行情或盘后数据，切到 [`market-tasks/SKILL.md`](../market-tasks/SKILL.md)。
- 若用户要生成或确认次日计划，切到 [`plan-workbench/SKILL.md`](../plan-workbench/SKILL.md)。
- 若用户要先录入老师观点，再作为复盘依据，切到 [`record-notes/SKILL.md`](../record-notes/SKILL.md)。
- 若用户想在本次复盘基础上新增 / 验证 / refine / deprecate 认知，切到 [`cognition-evolution/SKILL.md`](../cognition-evolution/SKILL.md)。
- 若发现 API / Web / CLI 语义漂移或保存异常，切到 [`repo-maintenance-workflows/SKILL.md`](../repo-maintenance-workflows/SKILL.md)。

## 结果汇报格式

1. 已读取 / 已保存的对象与日期
2. 客观事实摘要与用户主观结论
3. 验证结果
4. 剩余风险或待补充项

2026-10-30 题材股票名称补充：热力图点击显示名称与代码，分开呈现同日 `ths_member` 抽样成员（仅 `is_new=Y` 可确认为部分成员；`N` 排除、缺失状态单列为有效性未核验的关联线索，注明抽样覆盖）和同日 `limit_list_ths.lu_desc` 原因标签涉及股票（保留原原因与公开匹配规则，不视为完整成员）。严格校验事实日期、名称、股票身份及分页；晚于事实日成员不得回填历史。原榜计数不变，未匹配不等于0，来源失败显式保留。
