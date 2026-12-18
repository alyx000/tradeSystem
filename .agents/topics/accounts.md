# 账户、成交与交易复盘

按[协作入口](../../AGENTS.md)的现行运行、写入与推送约束执行。下文路径以仓库根目录为基准，旧例中的 `python3 main.py` 统一用 `scripts/project-python scripts/main.py`。

## 同花顺自选

2026-12-10 同花顺账号自选由独立 CLI `scripts/project-python scripts/tools/ths_watchlist.py` 管理。用户在本机终端 `login --input-by USER` 扫码，`list [--json]` 按需读取远端全局自选和各分组成员。单票移出分组与全局删除分别预览，核对后附确认值执行并回读。联调只使用不在任何名单内的测试标的和临时分组。会话保存在本机，交易系统关注池独立。见 [同花顺自选](../../README.md#同花顺自选)。

## TZZB 成交同步与待办

2026-12-09 同花顺投资账本（TZZB）成交流水自动同步与每日交易复盘提醒：`executions import` 支持 `tzzb-json`（`tzzb-money-history-v1`）快照，统一取 `feeTotal`、按同日同桶分配确定性去重键、支持单笔唯一成交 T+0→T+1 受控补写清算费用、双向跨源 1:1 匹配与跨批次 `broker_code='tzzb:<fund_key>'` 账户绑定防串账。后台 `launchd`（`com.alyx.tradesystem.tzzb-executions-sync`）调用 `scripts/automations/tzzb_executions_sync.py` 于工作日 08:35 / 21:35 / 22:20 静默同步（关闭钉钉外发），本地待办写入 `tmp/tzzb-inbox/daily-review-todo-<account>-YYYY-MM-DD.md/.json`（`0600` 权限）；提醒改由 Antigravity 工作日 21:40 定时自动化「每日交易复盘提醒」在会话内弹出，配合 `portfolio-manager` 对话录入主观思路。

## 两日及每周交易复盘

2026-12-09 Codex 工作日 22:30 交易复盘：原「每日四交易日交易复盘」的标准脚本 `scripts/automations/four_trading_day_review.py` 现以最近 2 个开放日为本期、紧邻的前 2 个开放日为上期，日表保留无流水的开放日。旧任务标题、脚本名及归档后缀可能仍有「四交易日」，只用于兼容既有入口与去重；机械验收按 2 日执行，不重跑旧归档、不补发钉钉。FIFO 历史配对回看保持不变。

2026-12-09 每周交易复盘和最近 2 交易日复盘，通过本机 Codex 已授权的 TZZB 只读查询区间总盈亏。两日脚本用 `--tzzb --input-by codex_automation` 查询本期和上期，周报用 `scripts/automations/tzzb_trade_review.py` 将最近 7 个自然日的汇总写入同日 Markdown 和 HTML。账本汇总及覆盖仅在本地报告展示，账户标识和明细留在本机，取数异常显式留缺。券商流水、FIFO 与原定时继续沿用。两项任务关闭钉钉和外部发送，Codex 定时任务结果仅交付日期、状态和本地报告入口。

2026-12-09 两日复盘的文字分析和 HTML 布局由 Antigravity CLI 生成，入口 `scripts/automations/antigravity_trade_review.py`。程序仅发送由券商事实表生成的去标识化相对方向，本机回填标准复盘和 TZZB 区间账本数据。Codex 完成通知仍只给日期、状态和本地报告入口。
