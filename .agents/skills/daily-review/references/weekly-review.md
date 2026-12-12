# 周度综合复盘 HTML（含手动复盘回验闭环）

2026-12-06 固化：周度综合复盘 HTML（输出路径 `data/reports/周复盘_YYYY-MM-DD_YYYY-MM-DD.html`）正式纳入用户在 `data/handwritten-review/YYYY-MM-DD/` 录入的手动复盘档案，对本周每日事前判断做跨日/周度事实回验。

## 边界与红线

- **只读不写库、不推送**：只读 `data/trade.db`（`mode=ro`）、`data/handwritten-review/` 与本地只读报告；不发起网络请求，不写 `teacher_notes`、`leader_tracking`、`watchlist`、`TradeDraft` 或 `TradePlan`，不修改历史归档。
- **严格事前/事后隔离**：本周每个开放日 `D` 对应严格上一开放日 `P` 的手动复盘，统一通过 `services.handwritten_review.load_entry_before(archive / P, D + 'T09:30:00+08:00')` 核验。
  - 原稿在 `D 09:30` 前录入且修订链完整：`pre_open_valid=true`，计入事前统计；开盘后的晚修订被排除并显式披露。
  - 原稿在 `D 09:30` 后才录入：标 `post_open_late`，仍可展示原内容供反思，但**不得计入事前预测命中率或 L2 事前统计**。
  - 档案缺失或校验损坏：分别显式标「未归档」或 `source_failed`，不得拿前一日冒充、不得补 0。
- **三源分列、不混算**：`[事实]`（行情/成交/榜单）、`[手动复盘]`（用户自写原稿与整理）、`[老师观点]`（`teacher_notes`）、`[判断]`（本报告解读）严格区分；「据手动复盘描述」不能升格为行情核验通过。
- **不自动主观打分**：预聚合脚本只输出已核验行情与覆盖率，不自动判「超预期 / 符合 / 低于」；主会话逐条对照事前阈值与实测数据给出带依据的回验结论，未定义阈值标「待定义」。

## 标准预聚合入口

生成周复盘 HTML 前，先运行只读预聚合 CLI，从本地完整 SSE 日历、`trade.db` 与手动复盘档案产出结构化 JSON：

```bash
scripts/project-python scripts/tools/weekly_handwritten_audit.py \
  --start-date YYYY-MM-DD \
  --end-date YYYY-MM-DD \
  --output /tmp/weekly_audit_YYYYMMDD_YYYYMMDD.json
```

可选 `--format markdown` 打印简洁摘要。实现位于 `scripts/services/weekly_handwritten_audit.py` 与 `scripts/tools/weekly_handwritten_audit.py`，专项测试为 `scripts/tests/test_weekly_handwritten_audit.py`。

## 周度综合复盘 HTML 固定章节

沿用单文件本地 HTML 风格（响应式表格横滚、红涨绿跌、标签分层），固定包含以下章节：

1. **顶部 Hero KPI + 本周一句话结论**：周指数复利涨跌、成交额区间、手动复盘覆盖率（本周归档天数 + T+1 事前验证槽位）、L2 事前 T+1 胜率/中位、个人成交概况（0 笔时显式标缺口/未导入，不猜是否空仓）。
2. **一、大盘与情绪：五日结构与指数周涨幅**：严格用逐日涨跌幅复利计算指数周涨幅（不用周五收盘/周一收盘替代），固定包含**平均股价（`880003.TDX`，取 `market_timing_signal` `avg_price`）**以及上证/深成/创业板/科创50/沪深300/中证1000；逐日表含上证/创业板/科创50/平均股价、两市成交、涨跌家数、非 ST 涨停/跌停/连跌停、炸板率、最高板、当日主线题材与手动复盘当日标题对照。
3. **二、手动复盘的复盘（核心闭环）**：
   - **人话可读原则**：正文只用一句通俗中文交代「本周复盘是否都在次日开盘前写完（无马后炮）以及缺录哪天」；`SHA-256`、`load_entry_before`、`revision`、具体录入时间戳等技术核验明细统一折叠进 `<details>` 或放第六节口径声明，不堆在正文顶部。
   - **2.1 事前条件 ID 逐日回验**（`P -> D`）：按 5 个验证槽位列出市场级条件与重点股条件 ID、事前录入校验状态、当日实测事实与回验结果（满足 / 未满足 / 部分满足 / 待核验 / 待定义），提炼「哪些条件有效救命 / 哪些阈值定偏」。
   - **2.2 L2「最」点名准度复盘**：展示每次 L2 点名的角色、事前有效性、T+1 复权涨跌（含涨停/跌停标记）、T+2 与周五收盘累计收益；分列「T+1 爆发力」与「持至周末延续性」的对比。
   - **2.3 L1 情绪核心一周演变**：追踪保留、新增、剔除动作及其周累计收益，复盘汰弱留强是否及时。
   - **2.4 每日核心定性、成交额箭头与节点时间轴**：串联本周每日定性与节点增删，检查节奏判断领先还是滞后。
   - **2.5「完美交易」vs 实际成交流水对照**：逐日并列每日写下的「完美交易」与 `broker_executions`（若本周流水为 0，显式标缺口并保留当日完美交易自检）。
   - **2.6 本周原文待核事项收口**：列出仍未闭环的滞后数据、未核一次信源与传闻。
4. **三、老师观点共识与分歧（独立来源）**：汇总本周 `teacher_notes` 数量与核心共识/分歧，与手动复盘分源并列。
5. **四、个人交易与当前持仓快照**：展示 `broker_executions` / `trade_thesis` 与 `holdings` 当前非平仓快照（含 `current_price` 更新时间与缺失标注）。
6. **五、下周观察清单与核心命题**：汇总截至周五仍未失效的观察锚、未来 7 日关键事件窗及下周待改进动作。
7. **六、数据缺口与口径声明**：完整披露所有未归档日期、晚录/修订排除、重复行/停牌/未核验项与复权口径。

## 验证命令

```bash
scripts/project-python -m pytest scripts/tests/test_weekly_handwritten_audit.py scripts/tests/test_handwritten_review.py -q
make commands-check
```
