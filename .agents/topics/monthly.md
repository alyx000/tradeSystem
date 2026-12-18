# 完成月模式与回补

按[协作入口](../../AGENTS.md)的现行运行、写入与推送约束执行。下文路径以仓库根目录为基准，旧例中的 `python3 main.py` 统一用 `scripts/project-python scripts/main.py`。

## 日报、评分与历史顺序

- `python3 main.py monthly-pattern daily|pool|monitor|monitor-daily|backfill|facts-backfill ...`（完成月月线模式观察池：全市场月线 + `adj_factor` 前复权，只在月末完成后扫描“基本面月线趋势 / 题材月线进攻 / 月线再加速”三策略；每个完成月以股票基础资料 `L/D/P` 全状态按 `list_date/delist_date` 做历史 as-of 外部宇宙覆盖认证，只有带 `monthly_pattern_bar_manifests` certified 收据的月线事实可扫描；供应商新旧证券影子代码重复仅在同交易所、完整且有效的月线九字段与复权因子一致、唯一对应宇宙内 canonical code 且窗口内无角色反转/链式映射时抑制并留版本化 manifest 收据，缓存复用校验九字段摘要并将持久化六字段+复权逐项对照 canonical bar，schema/摘要/计数/事实损坏即 cache miss，否则 fail-closed，不拼接分段行情或迁移旧 episode；`daily` / `backfill` 必须显式带 `--input-by`；财务按公告日 as-of，同公告日修订按内容哈希追加保存，无法证明独立公开日的版本只能从首次观测日起可见；年报可标 `fundamental_verified`、中报只作 `pre_screen`，财务源缺失时保守停在技术候选层；基本面 verified 只有后续严格下一完成月仍满足条件才转 active；active 转弱进入 risk，risk 仅在完成月技术严格重新转强且对应财务/主线资格恢复后回 active；最近两个严格相邻完成月均收于月 MA5 下方后进入 episode 终态 exited，后续重新命中另开新 episode；历史行业映射无 as-of 能力时题材策略 fail-closed，不以当前行业穿越回放；主线仅取申万二级成交额稳定前排并明确标 `[判断]`；原始五表[`monthly_pattern_bars` / `monthly_pattern_bar_manifests` / `monthly_pattern_financial_snapshots` / `monthly_pattern_runs` / `monthly_pattern_pool`]与 `data/reports/monthly-pattern/` 保持原契约，另有两张独立派生事实/审计表；默认落库+报告+钉钉，`--no-push` 落库报告不推，`--dry-run` 内存副本不落不推；每月 2 日 23:10 per-task launchd 单次运行，休眠错过可接受，不进 `schedule`/APScheduler；不写 `TradeDraft` / `TradePlan` / 关注池，不给买卖建议）
  - 日报重点漏斗：全量技术候选只保留后台计数；只有 `fundamental_verified` / `active` 且财务证据 verified 的股票进入固定 100 分综合评分（技术30、主线25、基本面20、行业估值10、分行业合同负债/研发投入10、数据完整度5）。估值只读目标日前最近成功 `daily_basic`，最多 7 天且市场覆盖≥90%；金融行业优先 PB，其他行业优先正 PE(TTM)，缺失回退 PS(TTM)/PB，只在同申万二级+同指标、样本≥5 的组内算分位。日报按申万二级聚合展示板块内降序 Top10，并从无 risk、行业明确、数据完整度≥4 的股票中给全局 Top3；评分只改变报告重点层，不写回池状态、不生成计划或买卖建议。
  - 历史顺序硬门：扫描日早于现有 `monthly_pattern_runs` 或 pool episode 的最大状态日期时必须 fail-closed；历史更正只能从可信检查点重建完整后缀，禁止在 live pool 上把未来状态回灌旧月份。

## 手工观察与定时监控

  - 手工 `monitor` 为无状态只读影子任务：只复用已有 certified 完成月，最新月 as-of 宇宙须与 manifest 分母精确对账后排除合法退出代码，其余每票必须覆盖全局最新完成月且整窗无 bar 也计缺失；筛“前序连续阳月≥5 + 回踩月 MA5/10/20 多头且 low≤MA5≤close”，再用 T 日统一前复权日线以前四个连续自然月月末收盘 + 当前 T 日收盘计算动态 MA5，`close>=dynamic_ma5` 才进入当前主清单，失守的历史种子单列等待且不得晋级日/周共振，动态 MA5 无法判定的单列不可判并将运行标为 `partial`；目标月 as-of 值不用于新增完成月种子。等待桶仅为同一目标月的无状态日频快照，月度翻页后按新完成月重建，不持久化没有失效期限定义的旧等待项。随后计算日/周 MACD；默认日期遵守上海 15:30 收盘安全线，目标日 ST 身份独立于简称/可选行业源且空/非法结果 fail-closed；5/13 均量只作现有系统辅助事实，板块只作 `[判断]` 背景。默认只打印，`--save-report` 才落本地 Markdown；不写月线五表/池，不推送、不挂定时、不要求 `--input-by`。RSR/RSI、9/9/9、60 分钟背离、牛熊硬门和“低位”未确认前不得自动化。
  - `monitor-daily` 是独立自动编排：per-task launchd 每 15 分钟轻量 tick，runner 只在上海工作日 19:10（含）至 19:25（不含）执行一次重任务，避免 Mac 切换本机时区后漂移；只在最近已收盘开放日等于上海自然日今天时运行。生产禁截断；显式历史日期默认仅预览且永不推送，只有同时带 `--no-push` 才保存并推进基线。日期文件是 latest 摘要，每次调用另追加不可覆盖的 planned/delivery/final 审计记录；文件型 pending/sent 账本只落 `data/runs/monthly-pattern-monitor/` 和 `data/reports/monthly-pattern-monitor/`。只有同完成月的 `complete→complete` 比较个股，`partial/blocked` 不推进股票基线，健康指纹含所有缺口身份/原因，首次完整快照与完成月翻页只建基线；交易日历/初始化故障也落 blocked 健康收据，日历未确认时只落本地并挂 pending、不推送。动态 5 月线、日/周 MACD 与观察阶段变化才推钉钉，发送成功才记 sent，失败下次 at-least-once 重试；不写 SQLite 七表、月线池、关注池、TradeDraft 或 TradePlan，不进 schedule/APScheduler。

  - 完成月种子采用 AND 三态短路：结构损坏、非法 close、月份缺口仍优先 `blocked`；月内复权形态未知时，若任一其他可信硬门已明确失败则归 `not_matched` 并计 `shape_short_circuited_not_matched`，只有没有已知失败且最终结论仍依赖未知形态时才计 `blocked_price_shape`，且不得因此扩大 `matched` 种子集合。

## 手工审计回补

  - `facts-backfill` 仅手工审计回补：`--dry-run` 从严格只读连接复制到内存副本，同票合并真正 blocked 的缺口与已知形态异常并生成 `receipt_hash`，partial 也给信息性预览；收据绑定 raw/manifest/既有派生事实输入水位，真实写入必须显式带相同 `--expect-receipt-hash`，且 unresolved、截断和事实漂移均为 0，并在 `BEGIN IMMEDIATE` 写锁内再次复核。A 股选股宇宙显式排除并审计 `200/201/900` 沪深 B 股，五个主分类与种子数须守恒；日线手/千元换算为月线股/元后做交叉验签，raw 月末复权因子也须一致；全市场月线源通过 as-of 覆盖门后才可认证 `certified_no_trade`，证据哈希绑定全市场月线与历史宇宙完整排序行摘要。确认后只在同一事务运行派生两表专用 schema ensure，表、索引、防改触发器按 SQL 指纹验签，DDL 与事实共同提交或回滚，禁止调用全库 migrate；只追加 `monthly_pattern_derived_month_facts` 与 `monthly_pattern_derived_fact_runs`，不覆盖 raw 五表，不伪造月 K，不挂 launchd、不推送。
