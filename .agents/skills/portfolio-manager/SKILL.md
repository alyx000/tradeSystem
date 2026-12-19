---
name: portfolio-manager
description: 管理持仓池、关注池、黑名单、交易记录，提供标准化的增删改查接口供 AI Agent 调用
version: "1.4"
---

# Skill: 投资组合管理

## 使用场景

当用户说：

- 「我买了 / 卖了」
- 「看一下我的持仓」
- 「加到关注池 / 从关注池移除」
- 「记录一笔交易」
- 「加入黑名单」

时激活此 skill。

## 优先入口

查询类优先使用仓库根目录：

```bash
make holdings-open
make watchlist-open
make holdings
make watchlist
```

写操作从仓库根目录使用标准入口，`--input-by` 传实际请求者。`holdings-refresh`、`add-trade` 和 `blacklist-add` 当前不支持该参数，只说明人工入口，Agent 不直接执行这些写入。

```bash
scripts/project-python scripts/main.py db holdings-add ... --entry-date 2026-07-01 --input-by manual [--thesis-id <id>]
scripts/project-python scripts/main.py db holdings-remove ... --input-by manual
scripts/project-python scripts/main.py db holdings-import-yaml --input-by manual   # 遗留 YAML 一次性导入 DB
scripts/project-python scripts/main.py db watchlist-add ... --input-by cursor
scripts/project-python scripts/main.py db watchlist-sync-from-note --note-id <teacher_notes.id> --input-by cursor
scripts/project-python scripts/main.py db watchlist-update ... --input-by cursor
```

券商成交流水（**事实层**，独立顶层组 `executions`）：

```bash
scripts/project-python scripts/main.py executions import --file <path> --input-by broker_export [--account default] [--dry-run]
scripts/project-python scripts/main.py executions list [--from YYYY-MM-DD --to YYYY-MM-DD --account ... --limit 50 --json --include-void]
# 仅人工导出（未传 --out 仍会写文件）
scripts/project-python scripts/main.py executions audit-export --from YYYY-MM-DD --to YYYY-MM-DD [--account ... --out tmp/audit-reports/<name>.md --include-void]
# 仅在隔离副本上预演，该入口会先检查并尝试迁移
scripts/project-python scripts/main.py executions repair-reconcile --from YYYY-MM-DD --to YYYY-MM-DD [--account default] --dry-run [--json]
```

## 核心流程

1. 先识别动作类型：持仓、关注池、交易记录、黑名单、**券商流水导入**。
2. 提取结构化字段：代码、名称、股数、价格、层级、方向等。
3. 对所有写操作先展示结构化确认摘要，用户确认后再执行。
4. 执行后立刻回查列表或目标记录，确认结果落库。

## 券商成交流水导入（事实层）

`db add-trade` 是单条**复盘维度**写入（写 `trades` 表 / 含 sector / role / lesson 等主观字段）；
`executions import` 是批量**事实层**写入（写 `broker_executions` 表 / 含完整费用 / 合同号 / 原始 payload）。两条链路独立、不相互派生。

### 何时用
- 用户说「把这次的成交记录导进来」「我从券商导出了一份 xls」「定期把交易记录同步」→ 用 `executions import`
- 用户说「记一笔我刚买/卖的」「这笔的复盘体会」→ 用 `db add-trade`

### 导入流程
1. 收到文件路径（券商导出 .xls / .tsv / .xlsx，目前支持 GBK/UTF-8 TSV 及同花顺投资账本 `tzzb-json` 快照；xlsx/html-table 仍为 stub）。
2. 默认先跑 `--dry-run` 预演，让用户看到 `inserted / updated / skipped / conflicts / degraded / errors` 真实数字（基于 DB 现状）。
3. 用户确认后去掉 `--dry-run` 真写库；事务 COMMIT 后自动拷贝源文件到 `tmp/imports/<ts>_<basename>` 并把路径回写 `source_archive_path`。
4. 控制台前 10 条 skipped 摘要 + 全量 markdown 写 `tmp/import-reports/<ts>.md`，重复导入自动幂等（同行命中 UNIQUE 跳过；`tzzb-json` 支持从 T+0 未清算 `total_fees=0` 受控补写为 T+1 已清算费用并计入 `updated`；非键字段其他差异仍走 `conflicts`、老值不覆盖；与历史券商 TSV 重叠日期自动跳过不双写）。
5. 导入后同事务标记语义重复流水：精确重复、或同一成交槽位的「拆单 + 汇总单」会把重复行置为 `is_void=1`，默认列表/审计/持仓同步/盈亏回填均排除作废行；原始行保留用于追溯。缺少 `exec_time` 的 `tzzb-json` 拆单不进入「拆单 + 汇总单」误作废分支。
6. 同账户多文件导入用 `--account <name>` 区分（多账户字段已预留，未传则 `'default'`）。

## 同花顺投资账本（TZZB）自动同步与「今日交易复盘」对话录入

后台 `launchd`（`com.alyx.tradesystem.tzzb-executions-sync`，工作日 08:35 / 21:35 / 22:20）调用 `scripts/automations/tzzb_executions_sync.py` 经本机已授权的 `TZZB` MCP 静默同步最近 5 个自然日流水（走标准 CLI `executions import --allow-orphan-buy`，默认关闭钉钉推送）：
- **08:35**：静默补写前一日 T+1 已清算费用。
- **21:35 / 22:20**：静默同步当日流水并更新本地 `tmp/tzzb-inbox/daily-review-todo-<account>-YYYY-MM-DD.md`（及 `.json`，默认 `account=default`）。
- **Antigravity 定时自动化（工作日 21:40，复用同一会话）**：在 Antigravity 内自动弹出「每日交易复盘提醒」，聚焦近 2 个开放日引导用户用大白话完成主观录入。

当用户说 **「今日交易复盘」「补录今天的交易思路」「同步今天交易」** 时：
1. 优先读取 `tmp/tzzb-inbox/daily-review-todo-default-<TODAY>.json`（若未生成或用户要求实时刷新，先跑 `tzzb_executions_sync.py --input-by USER` 或直调 `TZZB` MCP 核验 `lastSyncTime`）。
2. **仅聚焦最近 2 个开放日**（防止历史欠账滚雪球），用最简对话式问卷展示每笔待补项（自动带出买入价、股数、实际仓位占比、当日收盘与盈亏、所属行业）：
   - **新开仓**：只问 ① 一句话买入理由 + 交易模式 ② 失效条件（破哪走）。
   - **加减仓 / 做 T**：只确认原逻辑是否变化、是否补备注。
   - **清仓**：只问 ① 按计划执行打分（`0/1/2`）② 卖出触发点 + 一句话教训。
3. 将用户的大白话回复整理成结构化确认摘要（含拟写入的 `trade_mode`、`sector`、`planned_position_pct` 等）；用户明确确认后，按授权执行 `db thesis-open` 或 `db thesis-review`，带 `--input-by` 并回读。若流水仍待关联，报告差异，预演须满足下方隔离要求。

### 审计
- 按需审计（如周/月/季回顾、报税前对账、出问题时追溯）：`executions audit-export --from --to [--account] [--out]`（即使省略输出路径也写文件且不支持 `--input-by`，仅供人工） 生成跨批次 markdown（总览 / 各股明细 / 导入批次列表）。默认排除 `is_void=1` 作废重复流水；需要检查作废行时加 `--include-void`。无强制周期，由用户决定何时跑。
- 单次回溯：`executions list --from --to [--account --json]`；默认排除作废重复流水，追溯作废行时加 `--include-void`。
- 若历史流水先于 thesis 录入、或持仓/thesis 状态与券商余额不一致，先读现有证据。`executions repair-reconcile` 在预演前调用 `migrate(conn)`，不得假定不写库。Agent 仅可在已确认隔离的测试副本上用 `--dry-run`，不得用真实账本试跑。当前修复命令不支持 `--input-by`，`--apply` 仅供人工确认后执行。实际应用会标记语义重复流水 `is_void=1`、回填既有流水 `thesis_id`，并以券商最新 `balance_after` 修正 `holdings` 与 open thesis 状态，默认不删除原始流水。

### 禁止
- 不要把 `executions import` 输出的"事实"再手工 `db add-trade` 到 `trades` 表（重复维度，且复盘字段为空）。
- 真写库前必须 `--dry-run` 一次让用户确认 conflicts/degraded 数字。
- 不要去 `tmp/imports/` 手工删归档副本，那是审计追溯的依据。

## 交易思路（thesis 中间层 / schema v24）

`trade_thesis` 是事实层（`broker_executions`）与复盘（`thesis_review` / `trades`）之间的中间层，按**建仓周期（round-trip）**划分：同一票 `holdings` 从 0 涨到正再回到 0 = 一个 thesis。

### 创建（严格模式 / 用户必经入口）

```bash
scripts/project-python scripts/main.py db thesis-open \
  --code 600519 --name 贵州茅台 --account A001 --opened-at 2026-05-14 \
  --entry-reason "板块共振+反包" --trade-mode break \
  --failure-condition "尾盘破板" --planned-position-pct 0.15 \
  --sector 白酒 --market-region a-share --input-by alyx \
  # 可选: --target-price 1700 --stop-loss 1500 --mode-note "二连反包" --plan-id plan_1
```

**11 必填**（缺一即 argparse reject）：`--code --name --account --opened-at --entry-reason --trade-mode --failure-condition --planned-position-pct --sector --market-region --input-by`。`--trade-mode` 枚举：`break/dip/trend/scalp/swing/arbitrage/gap_jump/sentiment_relay/other`；`--market-region`：`a-share/hk/us`。

### 与 `executions import` 的联动（严格模式）

- `executions import` 默认 `enforce_strict_thesis=True`：每笔 buy 必须能匹配同账户同票当前 open thesis，否则**整批 reject** 并在错误中给出可执行 `db thesis-open` 命令模板。
- 降级：`executions import ... --allow-orphan-buy` → 允许 `thesis_id=NULL` 写入（仅用于历史回补，事后用 `db thesis-list --filter historical-orphan` 巡检）。
- 同批 `sell` 让某 thesis 累计 holdings 归零 → 自动 `status=closed` + notes 追加 `[auto-close YYYY-MM-DD] holdings 归零自动关闭`。`--no-auto-close` 反转。

### 状态变更与复盘

| 命令 | 何时用 |
|------|--------|
| `db thesis-close --id N --closed-at DATE --input-by U` | 手动关闭（auto-close 已覆盖大多数场景，手动主要用于异常）|
| `db thesis-fill --id N --notes "..."` | 仅人工入口，当前不支持 `--input-by`。closed 后补备注（主字段冻结；要改主字段先 `thesis-reopen`）|
| `db thesis-reopen --id N --reason "..." --reopened-at DATE --input-by U` | 重开 closed thesis；`reopen_count++` + notes 追加 `[reopen DATE] reason`；`>3` 在 list 自动标黄（plan R6） |
| `db thesis-review --id N --executed-as-planned {0,1,2} --input-by U [--lessons --discipline-score --exit-trigger]` | upsert thesis_review（允许多次增量更新，未传字段保留原值） |
| `db thesis-list [--status open/closed --account --code --filter placeholder --without-review --reopened --json]` | 列表查询；`--without-review` 看 closed 但无复盘的，`--reopened` 看异常重开的 |
| `db thesis-suggest [--account]` | 三类待补:待 open（非作废 broker_executions.thesis_id IS NULL）/ 待 close（open thesis 当前 holdings=0 或非作废流水净额归零）/ 待 review（closed 无 thesis_review） |

### Agent 调用边界

- **新流程不强制写 `trades` 表**：thesis_review 是周期总账，trades 是单笔卖出细颗粒；当前双轨运行 1-2 月后评估弃用 trades（plan Q4）。
- **跨账户独立**：同票在不同 `account_id`（如 `my-htf` + `my-ipo`）下可同时有独立 open thesis；半自动检测的判定范围是 `(account_id, stock_code)`。
- **`market_region` 不是隔离维度**：仅 thesis 自身属性，不影响 unique 判定（同账户跨市场场景本期不支持）。
- **关闭后主字段冻结**：`fill` closed thesis 会拒绝改 `entry_reason/failure_condition/target_price/stop_loss/trade_mode/mode_note/planned_position_pct/sector/market_region` 并提示 `Use db thesis-reopen to modify`。

## 买入原因与备注（两类文本）

`holdings` 表区分两个文本字段：

| 字段 | CLI 参数 | 语义 |
|------|----------|------|
| `entry_reason` | `--entry-reason` | **买入原因**：开仓逻辑、触发理由（一次性记录，通常在开仓时写） |
| `note` | `--note` | **备注**：持仓期间的调仓记录、观察点等（可持续补充） |

Agent 录入持仓时，若用户提到「买入原因」或「进场逻辑」，写入 `--entry-reason`；若提到「备注」或「提醒」，写入 `--note`。两者均可同时使用。

若持仓由已确认的 `trade_thesis` 或 `executions import` 补账产生，写入 `--thesis-id <id>` 保持持仓与建仓周期可追溯。

## 证券代码与简称（Agent 必查）

`db holdings-add` / `db watchlist-add` 的 CLI **同时要求** `--code` 与 `--name`。若用户**只给了股票代码**或**只给了证券简称**，Agent **不得**凭记忆编造另一半，必须先通过**已配置的数据源（Provider）**查询、核对后再写入。

**推荐做法（在仓库根目录下优先走统一 CLI `db stock-resolve`，底层会通过 `registry.call(...)` 调 Provider）：**

1. **仅有代码、缺名称**：执行 `scripts/project-python scripts/main.py db stock-resolve --code 300750 --json`，从返回的 `resolved` 里取官方简称与规范代码。
2. **仅有名称、缺代码**：执行 `scripts/project-python scripts/main.py db stock-resolve --name 天孚通信 --json`，在返回列表中按**证券简称精确命中**筛选；若进入 `ambiguous`，必须把候选列表展示给用户，**由用户选定唯一代码**后再执行 `db ...`。
3. 查询结果与用户意图一致时，把**拟写入的 code + name** 写入确认摘要，**用户明示确认**后再跑 `scripts/project-python scripts/main.py db holdings-add ...` / `watchlist-add ... --input-by cursor`。

**禁止**：在未做接口核对（或用户未从多候选中选定）时，用「猜」的名称或代码凑满 CLI 参数。

## 持仓写入审计与建仓日期

- **所有 holdings 写入口带 `input_by` 审计**：CLI（`holdings-add` / `holdings-remove` / `holdings-import-yaml`）`--input-by` 必填；API 未传时服务端缺省 `web`；系统内部路径落 `system`。
- **`--entry-date` 语义**：新建持仓未传时落当日；更新已有持仓未传时保留原值。存量 `entry_date=NULL` 的历史行**不要猜成今天**——留空等用户补录真实建仓日。
- **API DELETE = soft close**：`DELETE /api/holdings/{hid}` 置 `status='closed'`，行保留使 `input_by` 审计可落，不物理删除；closed 行不可变——`PUT` 禁改 `status`（422），改 closed 行其他字段返回 409；重新开仓走 `POST` 新行。
- **value-watch 卖出阶梯依赖持仓身份完整**：`value-watch` 按 `entry_price` + `entry_date` 计算价格涨幅与事件身份键（`canonical:entry_date:holding_id`）；两者任一缺失该持仓标 `insufficient_identity`，只在报告呈现、不推送、不猜测。

## 禁止事项

- 不要猜测股票代码、价格、股数、`tier` 或交易方向。
- 用户只提供代码或只提供简称时，必须先按上文「证券代码与简称」用 Provider 查询补全并经确认，不得只补全一半却编造另一半。
- 不要把多动作一句话直接当成一次写库，先拆分再确认。
- 不要直接写 DB，必须通过 `scripts/project-python scripts/main.py db ...`。
- 不要把关注池或持仓变更误写成计划确认流程。

## 最小验证

- 持仓 / 关注池写入后，用 `make holdings` / `make watchlist` 或对应 CLI 回查。
- 交易记录 / 黑名单写入后，至少确认命令输出成功且参数符合预期。
- 若由老师观点触发关注池动作，确认 `source-note-id` 或来源说明可回溯。

## 切换条件

- 若输入本质上是老师观点或资料记录，切到 [`record-notes/SKILL.md`](../record-notes/SKILL.md)。
- 若用户在管理持仓时开始谈次日计划，切到 [`plan-workbench/SKILL.md`](../plan-workbench/SKILL.md)。
- 若命令签名或行为异常，切到 [`repo-maintenance-workflows/SKILL.md`](../repo-maintenance-workflows/SKILL.md)。

## 结果汇报格式

1. 已执行的写操作或查询
2. 关键持仓 / 关注池 / 交易摘要
3. 验证结果
4. 剩余风险或待确认字段
