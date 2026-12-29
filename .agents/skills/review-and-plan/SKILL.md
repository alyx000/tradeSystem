---
name: review-and-plan
description: 协助用户完成「每日短线复盘（支持指定任意交易日，含多源数据核验、双线异动速查、实盘账本与主观思路整合、归档构建）」、「盘前完整交易预案（支持指定日期、防未来数据截断、隔夜外盘实时拉取、三套情景剧本与持仓执行清单）」并默认同步交付「交互式 HTML 作战看板」。另支持只读午间复盘与午后预案。与重型 9 路 HTML 复盘（daily-review）解耦。
---

# Skill: 短线复盘与预案（review-and-plan）

本 Skill 固化用户的高频短线研究闭环，**均支持指定任意交易日生成**，覆盖三个研究场景和配套看板：

1. **盘后短线复盘**（触发词：「生成今日复盘」「生成 `12-11` 复盘」「补做 `YYYY-MM-DD` 复盘」「生成今日手动复盘」「重新给我完整的一版」）
2. **盘前完整预案**（触发词：「给我完整的预案」「生成今日盘前预案」「生成 `12-14` 预案」「今日交易预案」）
3. **午间复盘与午后预案**。按 11:30 截点核对半场证据，输出六模块午间卡，默认只在本机展示。
4. **交互式 HTML 作战看板（默认自动同步交付）**：每次执行短线复盘或盘前预案时，**默认自动同步绘制 1 份独立交互式 HTML 作战看板 Artifact**（无需用户额外说「画 html」；也可按「画个 html / 做成交互看板 / 在浏览器打开」单独触发），按 [references/html-dashboard-rules.md](references/html-dashboard-rules.md) 强制置顶节点、当日最票、跨日情绪核心、次开放日观察锚与精简 5–8 大核心主线近 7 日每日方向追踪。

> 与 `daily-review` 的边界：`daily-review` 负责 9 路多 Agent 正式 HTML（`data/reports/复盘_*.html`）及数据库八步表单；本 Skill 负责**人机协作的精炼短线复盘（落盘 `data/handwritten-review/`）**与**盘前实盘执行预案**，确认录入前严格只读；**仅在用户明确回复「确认录入」后**，除本地归档与私有云端同步外，经用户常驻授权自动通过标准 CLI `daily-leaders confirm --date YYYY-MM-DD --input-by USER --leaders-file ...` 将已确认的「当日最票」写入 `daily_reviews` 第 5 步并同步 `leader_tracking`；始终**不写** `teacher_notes`、`trade_plans`、`watchlist`、`trading_cognitions` 或 `cognition_instances`，**不触发任何钉钉推送**。

---

## 指定日期与历史回溯边界

- **任意交易日指定**：用户说「生成 `12-11` 复盘」「补做 `2026-12-05` 复盘」「生成 `12-14` 预案」时，将日期规范化为 `YYYY-MM-DD` 传入 `--date`；未指定日期时，盘后默认取当前最近 SSE 开放日，盘前默认取当日（若为休市日则取下一开放日并显式说明）。
- **防未来数据原则**：
  - 盘后 `post --date YYYY-MM-DD`：严格按 SSE 开放日历定位上一开放日 `P`，所有行情、连板、两融、开盘啦 ETF、双线异动、2y/10y 新高、龙虎榜、中美利率与美元周期背景锚（截至 `T`，历史回看 1–15 日月度宏观保守截断至 M-2）、老师观点、`trade_thesis` 与**已录入交易认知（`trading_cognitions` / `cognition_instances`）**均严格截至目标事实日 `T`；
  - 同花顺 TZZB 历史日期查询：`queryMoneyHistory`、`queryDayProfitSummary`、`queryPnlSummary` 均传目标历史 `YYYYMMDD`；**注意 `queryStockPosition` 仅返回当前实时持仓，补做历史日期时不得把今日持仓冒充该日收盘持仓**，须明确标注口径或仅展示当日流水与盈亏；
  - 盘前 `pre --date YYYY-MM-DD`：脚本对 `yfinance` 欧美隔夜资产严格截断 `< 目标日`、亚太早盘严格截断 `<= 目标日`，对中美利率与美元周期背景锚严格截断 `<= min(目标日 - 1 自然日, 今日)`，对 `trade_thesis` 仅取截至目标日盘前仍未关闭的持仓思路，对已录入交易认知严格截至上一开放日盘后，确保历史回溯零未来数据泄露（`post`/`pre` 均支持 `--no-macro-cycle` 显式跳过宏观锚）。

---

## 核心铁律（不可违背）

1. **严格区分 `[事实]` 与 `[判断]`**，证据不足标待核，不补零、不跨日拼接、不给买卖建议或价格目标、不替用户判断是否看得懂。
2. **两阶段人工确认门禁（盘后复盘）**：先输出完整草稿并列出待确认项（节点归属、跨日情绪核心增删、当日最票 5 只增删、完美交易），**必须等用户明确回复「确认录入」**后，才允许跑 Lint 并执行 `handwritten_review.py import` 与 `build`。
3. **同花顺 TZZB 隐私红线与私人云端例外边界**：实盘交易与持仓数据仅作本地复盘与盘前预案使用，**严禁在任何输出、归档文本或外部渠道暴露原始账户 ID（如 `fundKey`）**；**仅在用户明确回复「确认录入」或事后修订后**，允许按用户授权：① 将已通过静态校验的完整复盘定稿（`YYYY-MM-DD.md`）与总阅读器（`index.html`）同步至本人未共享私有 Google Drive 目录「交易复盘归档」（`1IKkTHaX0zK-iZ05wpTLZ-HH26Cyibwgt`，脚本强核 `shared=false` 与零原始账户 ID）；② 将**零账本明细的手机端盯盘速查卡**（红线警报、跨日情绪核心、当日最票、重点 5 股折叠强弱线、市场级 4 项可勾选红线、当日关键时点与 Drive 原文链接）同步至本人私有 Notion 数据库「短线次日观察锚」（`data_source_id`: `43bb3083-d661-8180-8032-000b0324a83a`）；③ 将**零账本明细的关键时间锚**（次开放日 09:10 Notion 入口、未来 7 日加粗高优宏观/催化事件、重点监控出监时点与停牌预案披露截止日）幂等同步至本人私有 Google Calendar（优先匹配「A股交易锚」，未建则回退 `primary`，硬拦截 `Family` 等共享日历、不加受邀人），绝不扩散至其他外发渠道。
4. **全文时间与表述红线**：全文所有事件一律写 **「具体日期＋北京时间」**（如 `12-10（周四）21:30 北京时间`），彻底禁用 `明晚 / 明晨 / 今夜 / 今早 / 明早 / 明日 / 明后天 / 本周五 / 下周一 / 下周 / 昨晚` 等相对时间词；异动空间一律写 **具体百分比与约束线**，禁用 `彻底松绑 / 涨停安全 / 彻底绕完 / 全面解绑` 等过度表述。
5. **主营与概念标签严区分**：连板股与热门高标必须通过 Tushare `stock_company` 核对主营业务，明确区分主业与未核概念标签（如白色家电股挂「量子科技」标签），未核依据单列进「原文待核事项」；写任何「新高」必须经 2 年／10 年前复权历史高点核验。
6. **大白话与高结构化防拥挤交付**：面向人阅读的正文、标题与表格一律使用「跨日情绪核心」「当日最票」「申万二级行业」「通达信直连」「交易所披露」「个人交易思路」「已录入交易认知」等自然中文金融表达，**严禁暴露晦涩缩写（`L1 / L2 / SW L2`）及底层程序类名、数据表/字段名、内部认知编号、接口或文件名（如 `TdxProvider`、`limit_list_d`、`trade_thesis`、`thesis_review`、`trading_cognitions`、`cog_xxx`、`feeTotal`、`executed_as_planned`、`stop_hit`、`source_failed`、`market-alerts.csv`、`TZZB MCP` 等）**；同时生成盘后复盘与盘前预案（或单份篇幅较长）时，**拆成独立 Markdown 文档（Artifact）输出**，不在聊天气泡堆砌长文与窄宽表；严格执行两份附录中的防拥挤分表与卡片化排版规范。
7. **强制对照已录入交易认知（只读）**：无论是盘后复盘还是盘前预案，**必须检索截至目标日的已录入交易认知库**（由 `collect_review_plan.py` 自动拉取，也可按当日主题加 `--cog-keywords` 补充检索），从中筛选 **3–5 条最贴合当日盘面或次日情景的已有认知**做显式验证与盘前纪律锚挂载，避免“录了不用”；本流程只读对照，如需新增认知或写验证实例仍交由 `cognition-evolution` 经用户确认后执行。
8. **生成后强制委托 Codex 做独立只读数据审查**：每次完成盘后复盘草稿、盘前完整预案或交互式 HTML 作战看板初稿（以及大范围修订）后、交付用户前，**必须通过本机 `codex exec -s read-only` 委托独立只读审查者核查全部数据与口径**（重点核对：指数与持仓动态 5 周线/均线、涨跌停/连板/极端负反馈口径与历史极值宣称、龙虎榜 1 日/3 日席位不混加、主营业务 vs 概念标签、出监管次日首日反馈 vs 后续日区分、双线异动空间、账户对账与多份文档交叉一致，以及零红线违规）；发现 P0/P1 错误须先同步修正全部产出并重跑 `lint_review_doc.py` 后再交付用户（审查全程只读、不写库、不推送、不暴露原始账户 ID；若本机 `codex` 不可用须在交付时如实注明未审）。

---

## 场景一：盘后短线复盘标准流程

完整 14 条模板规范与格式要求见 [references/review-template-rules.md](references/review-template-rules.md)。

### Step 1：一键拉取客观事实（只读）

优先运行配套只读采集脚本（复用 `scripts/project-python`、`TushareProvider` 与 `TdxProvider`，绝不写库或推送）：

```bash
scripts/project-python .agents/skills/review-and-plan/scripts/collect_review_plan.py post \
  --date YYYY-MM-DD \
  [--images /path/to/img1.jpg /path/to/img2.jpg /path/to/img3.jpg] \
  [--l1 002086.SZ,688820.SH,...] \
  [--extra 000555.SZ,...] \
  [--out /tmp/review-YYYY-MM-DD.txt]
```

同步调用 **同花顺 TZZB MCP**（若已连接）拉取目标日实盘交易与盈亏：
- 先 `promptAccountSelection`（如尚未获知账户绑定）获取真实账户参数（**严禁输出原始账户 ID**）；
- 并行调用 `queryMoneyHistory`、`queryDayProfitSummary`、`queryPnlSummary`（当日实盘复盘可同时调用 `queryStockPosition`；历史补做日期不将实时持仓冒充历史持仓）。
- 同步对照脚本拉出的 `data/trade.db` 中截至目标日的 `trade_thesis` / `thesis_review`（合并展示主观买入逻辑、交易定性与明确失效锚）。

### Step 2：交叉核对上传配图与核心口径

- 用户附送的复盘长图（如湖南人、看懂龙头股）**仅作题材归类与热点交叉参考，绝不直接抄表**；所有涨跌停计数、成交额、连板数、龙虎榜、新高均以 Tushare / `daily_market` / `TdxProvider` 实测为准，有口径差异必须并列披露。
- 若脚本提示 `kaipanla-daily/YYYY-MM-DD/market-alerts.csv` 存在，逐项比对 Day 1 异动空间与 **出监管正反馈**（近 3 个开放日刚出监标的当日表现＋即将出监标的抢跑情况）。
- 风格化章节严禁机械复读 `trend-leader` 池进出人数，必须综合脚本输出的市值分层、低价股效应、10cm/20cm 首板及连板溢价、断板次日反馈、炸板率与资金流向给出真实判断。
- 必须对照脚本拉出的**已录入交易认知**，精选 3–5 条与当日行情（如高开抛压、主线拥挤、机构回踩、跨资产共振、轮动切换）最相关的认知，在复盘中给出「当日盘面验证 / 次日触发边界」简明对照（正文用自然中文标题，不暴露内部 `cog_xxx` 编号）。

### Step 3：独立只读数据审查、输出草稿并等待用户修订确认

- 按 [references/review-template-rules.md](references/review-template-rules.md) 完成复盘草稿（以及同步绘制的交互式 HTML 看板）后，**先通过 `codex exec -s read-only` 委托独立只读数据审查**，将审查报告落入会话 `scratch/`，逐条修正全部 P0/P1 数据与口径误差并通过 `lint_review_doc.py` 校验，再交付用户（以独立 Markdown 文档呈现，保留全部 4 个标准 `## ` 标题：`前日锚点逐条验证`、`固定对象跨日反馈`、`次日具体条件`、`原文待核事项`，且严守标准 Markdown 以兼容 `handwritten_review.py` HTML 渲染），对话中仅附链接与 4 项人工待确认清单。
- 若用户提出局部修订，先按要求重查数据（如重抓 TDX 或补拉新增老师观点），更新草稿供复核；**未收到「确认录入」前绝不落盘**。

### Step 4：归档前静态 Lint 校验与正式落盘

收到用户明确回复 **「确认录入」** 后：

1. 将原文记录（含发起指令、上传配图 SHA-256、所有修订与确认项）写入 scratch `YYYY-MM-DD-source.txt`；将去除草稿引导语后的完整定稿写入 `YYYY-MM-DD-supplement.md`。
2. 运行归档前 Lint 校验（返回码 0 才允许继续）：

```bash
scripts/project-python .agents/skills/review-and-plan/scripts/lint_review_doc.py \
  --supplement /path/to/YYYY-MM-DD-supplement.md \
  --source /path/to/YYYY-MM-DD-source.txt
```

3. 执行标准归档与构建并回读回执：

```bash
scripts/project-python scripts/tools/handwritten_review.py import \
  --date YYYY-MM-DD \
  --source-file /path/to/YYYY-MM-DD-source.txt \
  --supplement-file /path/to/YYYY-MM-DD-supplement.md \
  --input-by USER && \
scripts/project-python scripts/tools/handwritten_review.py build --input-by USER && \
cat data/handwritten-review/YYYY-MM-DD/receipt.json
```

4. **自动录入已确认「当日最票」（经用户常驻授权，仅在 Step 4.3 本地归档与构建成功后执行）**：
   - 将本次经用户确认的「当日最票」名单组装为标准 JSON 落入 scratch `YYYY-MM-DD-leaders.json`（含 `date` 与 `top_leaders`；每项含 `stock`、规范 `stock_code`、当前申万二级 `sector` [未映射标 `未分类`]、`leader_role` [`趋势中军`/`连板核心`/`前排活跃`/`弹性前排`] 与精炼 `attribute`，严格满足全局个股唯一、同板块同属性唯一且不混入未确认备选），走标准 CLI 写入复盘第 5 步并同步 `leader_tracking`：

```bash
scripts/project-python scripts/main.py daily-leaders confirm \
  --date YYYY-MM-DD \
  --input-by USER \
  --leaders-file /path/to/YYYY-MM-DD-leaders.json
```

   - 回读命令输出的 JSON 结果（核对 `ok: true` 与 `synced_leader_tracking` 计数）；若确认名单为空或触发同板块同属性冲突，立即停止并向用户说明，严禁绕过 CLI 直写数据库。

5. **自动同步至本人私有 Google Drive、Notion 盯盘数据库与 Google Calendar（仅在 Step 4.3 本地归档与构建成功后执行）**：

   - **4a. Google Drive 完整归档备份**（原地更新 `YYYY-MM-DD.md` 与 `index.html` 至未共享私有目录 `1IKkTHaX0zK-iZ05wpTLZ-HH26Cyibwgt`，核验 `shared=false` 与零账户 ID）：

```bash
scripts/project-python .agents/skills/review-and-plan/scripts/sync_review_gdrive.py \
  --date YYYY-MM-DD --input-by USER
```

   - **4b. Notion 手机端盯盘卡同步**（替代 Google Docs，零账本明细）：通过 `notion_notion` MCP 将次开放日观察锚写入私有数据库 **「短线次日观察锚」**（数据库 `https://app.notion.com/p/43bb3083d66181a09b1eca1b7f9a260f`，`data_source_id`: `43bb3083-d661-8180-8032-000b0324a83a`；若同观察日记录已存在则原地更新，否则新建）：
     - 固定手机端美学结构：顶部 `<callout icon="🚨" color="red_bg">` 红线警报 → `<callout icon="🧭" color="blue_bg">` 情绪核心与最票速览 → 重点 5 股 `<toggle heading="h3">` 折叠卡片（**标题直接写 `标的｜锚价 · 强 ≥X · 弱 <Y`**，展开看换手与空间）→ 市场级 4 项 `- [ ]` 可勾选红线 → `<callout icon="⏰" color="yellow_bg">` 当日关键时点（仅列次开放日当天）→ 底部附 Drive 完整 `.md` 链接；**严格零账本/持仓金额与零原始账户 ID**。

   - **4c. Google Calendar 关键时间锚幂等同步**（零账本明细、全部 `--visibility private --transparency transparent --send-updates none`、显式 `+08:00` 北京时间、自动优先匹配私有副日历「A股交易锚」或安全回退 `primary`）：

```bash
scripts/project-python .agents/skills/review-and-plan/scripts/sync_review_gcalendar.py \
  --date YYYY-MM-DD --input-by USER
```

     - 同步四类锚点（通过 `[ts-anchor:...]` 幂等查重与原地更新，绝不重复建日程）：① 次开放日 `09:10–09:20` Notion 盯盘快捷入口（钴蓝 `9`）；②「未来 7 日核心事件」中加粗的高优宏观/催化节点（番茄红 `11`）；③ 开盘啦 `监管期证券` 出监前 5 分钟提醒（橘色 `6`）；④ 停牌标的重组/公告最晚披露截止日全天提醒（橘色 `6`，仅留公告与技术失效锚）。
   - 若云端接口瞬时限流或失败，**不影响本地归档成功状态**，如实回报本地回执与云端补传命令。

> 若同日已归档且用户要求事后修订整理稿，**严禁覆盖原文**，改用 `handwritten_review.py amend --date YYYY-MM-DD --supplement-file NEW.md --expected-sha256 CURRENT_SHA --reason 原因 --input-by USER` 后重新 `build`，随后重跑 `sync_review_gdrive.py`、原地更新对应观察日的 Notion 页面并重跑 `sync_review_gcalendar.py`。

---

## 场景二：盘前完整预案标准流程

完整 6 大板块结构与编写细则见 [references/premarket-plan-rules.md](references/premarket-plan-rules.md)。

### Step 1：拉取目标日盘前隔夜与实时数据（只读）

**绝不直接照搬昨夜盘后结论**——盘前必须重新核验隔夜美股终值、亚太走势、最新两融与当日日历：

```bash
scripts/project-python .agents/skills/review-and-plan/scripts/collect_review_plan.py pre \
  --date YYYY-MM-DD
```

- 若隔夜美股/商品/VIX/DXY 出现剧烈异动（如主要指数单日涨跌 ≥1.5%、SOX ≥2.5%、VIX ≥15% 或重大宏微观事件），**必须同步用 `search_web` 查明真实催化导火索**（如某巨头财报/融资暂停/关税或政策突发），纳入盘前突发变量模块。
- 若为当日实时盘前预案且需核对最新持仓与可用现金，可只读调用 TZZB MCP `queryStockPosition` 交叉核验（严禁输出原始账户 ID）。

### Step 2：输出 6 大模块可执行预案（独立作战手册）

按 [references/premarket-plan-rules.md](references/premarket-plan-rules.md) 以独立 Markdown 文档一次输出可直接放屏盯盘的作战手册（顶部配 30 秒总控卡与盘中决策流程图，末尾配可勾选分时段清单）：
1. **盘前突发变量与当日时间锚**（隔夜外盘 × 中概映射 × 两融更新 × 当日指数调样/出监/海外事件具体北京时间）
2. **大盘与量能三套情景剧本**（情景 A 外跌内强或放量突破 / 情景 B 分化震荡 / 情景 C 恐慌下杀防守）
3. **现有持仓分优先级执行预案**（按处理紧迫度 P1→Pn 排序，退出锚严格对齐用户 `trade_thesis` 失效条件，标注减负后仓位推演）
4. **四大核心观察方向与标的强弱锚**（结合上一开放日跨日情绪核心、当日最票、出监管正反馈、断板反包 PK 前排与隔夜外盘映射）
5. **当日高标双线异动红线警戒速查表**（10 日 100% 与 30 日 200% 双线取小）
6. **09:15–15:00 分时段执行清单、新开仓硬门槛与已录入交易认知纪律锚**（结合上一开放日复盘与已录入认知库精选 3–5 条贴合当日盘面的核心认知，写明对应场景与失效边界；高仓位或周五临近周末时优先做减法，严禁盘中情绪高潮追高）

> 交付前同样执行核心铁律第 8 条：通过 `codex exec -s read-only` 交叉核验隔夜外盘终值/盘后报价、两融最新披露、持仓失效锚与交互式 HTML 看板的一致性，修正全部 P0/P1 误差后再交付用户。

---

## 场景三：午间复盘与午后预案

按[午间规则](references/midday-review-rules.md)核对指定开放日的 11:30 快照。午间时段为上海时间 11:30–12:45。普通研究只读，不入库、不归档、不同步、不推送，默认不制作 HTML 看板。独立的私有快照只由[另行获准的原任务](../../../deploy/launchd/README.md#午间半场数据包)按原时段和隐私要求处理。

```bash
scripts/project-python .agents/skills/review-and-plan/scripts/collect_review_plan.py midday --date YYYY-MM-DD --at-time 11:30
```

- 优先核对开盘啦同日同刻的预测量能。仅在上交所日历逐日连续且可核对时，才可用近 20 个开放日实测比例估算，注明来源与缺口。
- 核验 10:00、10:30、11:00、11:30 四档的同日时槽、完成状态和成交覆盖。只在相邻两档完整时比较行业持续性，缺档标未计算。断板只读 09:35 和 09:40 的回执，不重采、不补发。
- 按模板列出总控卡、四档节奏、主线梯队、持仓核对、午休增量与午后预案。历史回看仅用截止时可证实的观察与成交，不把当前持仓当作历史持仓，不展示账户标识。

## 场景四：交互式 HTML 复盘 × 盘前作战看板（默认自动同步交付）

每次执行盘后短线复盘或盘前完整预案时，**默认自动同步生成 1 份独立交互式 HTML 作战看板 Artifact**（与 Markdown 复盘草稿/盘前预案一并交付；用户明确说“只要文字/不用画 html”时才跳过），**必须同时读取并严格遵守 [references/html-dashboard-rules.md](references/html-dashboard-rules.md) 与 `generative_ui` 规范**：

- **首页（Tab 1）强制置顶五大灵魂模块（绝不可在压缩排版时删减）**：① **节点（本轮新周期时间轴＋前日最票反馈）**、② **当日最票（拟定 5 只＋备选＋完美交易）**、③ **跨日情绪核心（人工维护全名单＋增删筛选）**、④ **次开放日观察锚与具体条件（四大观察锚＋重点 5 股分时/收盘条件＋市场级 4 项条件）**、⑤ **5–8 个互不重叠核心主线近 7 个开放日每日向上/向下追踪矩阵**（严格取 Tushare 申万二级/同花顺概念实测，严禁堆叠 15+ 重叠板块）。
- 交付与浏览器适配统一按[看板规范](references/html-dashboard-rules.md)。原件可直接在外部浏览器打开，仅在用户明确要求内置预览时才可启动本地预览服务。
- **零写入与全红线复检**：HTML 看板仅作本地盯盘与可视化展示，不写任何业务库、不替代 `handwritten_review.py` 正式归档，生成与每次编辑后须核查 0 相对时间词、0 异动夸大词、0 原始账户 ID 与代码黑话。

---

## 参考附录与脚本

| 文件 | 用途 |
| --- | --- |
| [references/review-template-rules.md](references/review-template-rules.md) | 盘后短线复盘 15 条永久规则（含防拥挤高结构化排版规范）、标准章节与核验口径 |
| [references/premarket-plan-rules.md](references/premarket-plan-rules.md) | 盘前完整预案 6 大板块模板、盯盘作战手册排版与持仓对齐规范 |
| [references/html-dashboard-rules.md](references/html-dashboard-rules.md) | 交互式 HTML 作战看板必填清单（首页置顶节点/最票/情绪核心 + 5–8 大主线近 7 日方向追踪）与预览规范 |
| [references/midday-review-rules.md](references/midday-review-rules.md) | 午间六模块与量能来源核验 |
| [scripts/collect_review_plan.py](scripts/collect_review_plan.py) | 只读数据采集器（`post` / `pre` / `midday` 三模式，支持任意 `--date` 与防未来数据截断） |
| [scripts/lint_review_doc.py](scripts/lint_review_doc.py) | 归档前静态校验脚本（标题、相对时间词、异动夸大词、敏感字段、箭头上限） |
| [scripts/sync_review_gdrive.py](scripts/sync_review_gdrive.py) | 确认录入后 Drive 自动备份脚本（核验私有未共享与零账户 ID，原地同步 `YYYY-MM-DD.md` 与 `index.html`；另配 Notion MCP 同步零账本手机盯盘卡） |
| [scripts/sync_review_gcalendar.py](scripts/sync_review_gcalendar.py) | 确认录入后 Google Calendar 关键时间锚幂等同步脚本（硬拦截共享日历、零账本金额、按 `[ts-anchor:...]` 同步 09:10 Notion 入口、未来高优宏观/催化、出监与停牌披露截止日） |
