# 正式复盘的事实与展示核验清单

本文件作为多 Agent 正式 HTML 复盘交付前的快速核验索引，避免在多份文档重复维护细则。各维度唯一真源归属如下：

- **9 路采集分工、数据口径基线与裁决规则**：[九路复盘流程](multi-agent-review.md)
- **7 块 / 15 锚点 DOM 硬门、sidecar 与组装器自动注入**：[HTML 报告模板](html-report-template/README.md)
- **15 类视觉面板、休市 `R/F/C` 日期契约与 `visual_identity_sources`**：[图形层规范](html-report-template/visuals.md)

## 阅读层次与呈现偏好

- **精简默认**：首屏依次展示 `.reading-verdict` 一句总判断、带分母与样本范围的数字卡及 `.reading-focus` 三栏（今日关键变化 ≤3、最重要反证 1、明日核验 ≤3）。大涨大跌广度用当日数量/占比与近 20 开放日趋势；情绪用双日对照与晋级比例；昨日涨停反馈分开展示触高率、收阴率与开收盘反馈；风格用 10/20/30cm 首板/连板、各期限异动反馈与低价股分档对比。
- **信息分层**：长统计口径、逐股完整名单与重复原始数字默认折叠，必要图例、事实日期、分母与缺口保持可见。未知不补零，不把缺日连成完整趋势，不把不同期限样本当同一组合。
- **老师观点**：按老师汇总核心锚点、按指数汇总关键点位，默认展示注明条数的分组摘要，不同来源分歧不合并为共识，两张完整表与原文默认折叠（见 [老师锚点规范](html-report-template/teacher-anchors.md)）。
- **已停用项（禁止恢复）**：封板时间轴（`limit-timeline`）、板块核心联动（`sector-core-linkage`）、独立板块广度大图（`sector-breadth` 仅保留 ② 折叠明细）、仓位环境与纪律参考、独立次日推演、默认 Sites 自动发布（仅明确要求时按 [Sites 按需发布](sites-delivery.md) 执行）。

## 分章节必核要点

| 章节 | 必核事实与模块 | 对应专项规范 |
| --- | --- | --- |
| ⓪ 前日对照 | 逐条回收严格上一开放日手写复盘锚点与前日判分；独立阅读器位于 `data/handwritten-review/index.html` | [手写复盘闭环](handwritten-review.md) |
| ① 大势 | 大势/大类资产/外汇/掉期综合裁决（`data-as-of=F`、`data-reviewed-through=R`）；布伦特/DXY/XAU 盘后参考报价；日线 MA5/MA10 死叉试算 + 指数动能量价；六指数 15/30/60m sidecar；近 60 日指数缺口修复；增量资金渠道推断 | [指数分析](index-analysis.md)、[增量资金推断](incremental-capital.md)、[量能与缺口](../../../../docs/review-volume-gap.md) |
| ② 板块 | 集中度 + 申万二级趋势标签（MA144/MA233/价量共振）+ 成对主升/主跌辨识度 + 全行业拥挤度 + 31 行业研报覆盖（核对窗口不晚于 `F`）；题材启动 + 四列题材反馈表（不另写重复简表）+ 行业增量 + 活跃板块调整风险 + 盘面跟踪摘要 + 板块推演 11 项模板 + 折叠板块涨跌明细 | [题材反馈规范](theme-feedback-display.md)、[盘面跟踪](../../../../docs/market-followup.md)、[板块调整风险](../../../../docs/sector-adjustment-risk.md)、[模板内容](html-report-template/template-content.md) |
| ③ 情绪 | 情绪核心生命周期 v2（含停牌核验）+ 独立 `current_height` 近 20 日连板高度图 + 情绪变化五段卡 + 断板/核心/Top20 三类 20 日反馈趋势 + 连板股票池 20 日趋势 + 市场连续跌停名单 + 异动监管与断板股反馈 + 断板反包全员 PK 榜 | [连续跌停固定项](consecutive-limit-down.md)、[连板股票池](../../../../docs/consecutive-pool.md)、[断板盘后](../../../../docs/board-break-rebreak.md) |
| ④ 风格 | 断板赚钱效应聚合摘要（与 ③ 对账、不复制逐股表）+ 10/20/30cm 与北交所宽度 + 异动汇总 + 低价股（≤10/≤5/5–10 元及近 20 日趋势）+ 中字头赚钱效应 + 全部机构席位主表与单向席位精简辅助表 | [中字头赚钱效应](../../../../docs/zhong-prefix-effect.md) |
| ⑤ 龙头 | 容量中军独立筛选 sidecar + 滚动 60/120/250 日新高 sidecar + 趋势主升研究证据（`trend-leader/<F>.review.json` SHA256 对账）+ 龙头接力 5 项模板 | [多 Agent 容量契约](multi-agent-review.md#容量中军独立筛选硬契约)、[HTML 容量硬门](html-report-template/README.md#容量中军元数据硬门) |
| ⑥ 节点 | 未来 7 自然日宏观事件窗 + 股指期货交割提醒（规则推算 `[判断]`）+ 情绪高度突破节点联动 | [HTML 事件窗硬门](html-report-template/README.md#未来七日事件窗硬门) |
| ⑧ / ops | 次日验证条件按验证时点分组；所有 `partial / source_failed / missing-data` 均进入 `ops` 缺口影响卡并保留原说明；15 类面板逐一浏览器核验（含 `≤700px` 手机端单指标趋势图） | [图形层规范](html-report-template/visuals.md) |
