# 运行、补采与发送

按[协作入口](../../AGENTS.md)的现行运行、写入与推送约束执行。下文路径以仓库根目录为基准。

> 07:00 盘前简报与 08:00 盘前早报分别执行。20:40 校验的原批次、时窗和单次修复限制见[协作入口](../../AGENTS.md#运行入口与推送设置)。

## 运行环境

2026-12-06 后端手工与定时命令统一通过仓库的 `scripts/project-python` 启动。Python 版本由 `.python-version` 指定，安装用 `make bootstrap-python`，环境核验用 `make doctor`，完整验证用 `make check-scripts`。现行 runner 的解释器以此条为准。见 [安装依赖](../../README.md#1-安装依赖)。

## 钉钉渠道与手工补跑

以[协作入口](../../AGENTS.md#运行入口与推送设置)为准。暂停报告照常采集、计算和本地归档，手工补跑不得借独立入口、显式推送选项或失败重试恢复发送。真实发送须单独明确授权。其他渠道及独立任务遵循各自原有规则。下表列明原调度与人工补跑的渠道开关。`--no-push` 不等于只读或获得写入授权。缺少 `--input-by` 的持久化命令仅列作人工说明，Agent 不执行，原定时任务保持原有身份和入口。

| 报告或提醒 | 核对点 |
| --- | --- |
| 07:00 盘前简报 | 该报告钉钉关闭，08:00 盘前早报独立 |
| 盘后主报告、溢价回填、关注池日报 | `cmd_post` 主报告、`cmd_evening` 溢价回填和关注池日报排除 `dingtalk`。保留其他渠道、行情采集与到价提醒 |
| 严重异动反馈 | `shock_feedback.run_for_post` 固定 `push=False`，含失败报告 |
| 宏观快讯 | 原定时 runner 固定 `--no-push`，手工补采 `macro-flash run --no-push` |
| 两融与指数联动 | 20:00 同批入库，手工补采 `margin-index-correlation daily --no-push` |
| 板块相关性 | 工作日 21:15 原 runner 使用 `--no-push --input-by launchd`，手工补采 `sector-correlation daily --no-push --input-by USER` |
| 观察池异动 | 晚间和手工 `watchlist` 共用 `WatchlistCollector.TIER2_SURGE_ALERT_PAUSED`，不影响核心关注的目标价、止损及涨跌停提醒 |

## 既有专项自动化

- [开盘啦避雷啦](../../docs/kaipanla-daily.md)随原 21:00 任务按自然日增量归档到 `data/reports/kaipanla-daily/risk/`。用 `scripts/project-python -B scripts/automations/kaipanla_risk.py status --date YYYY-MM-DD` 查看上次边界，`record` 须带 `--input-by`。仅本地保存，保留原四模块推送条件。
- 本地缓存清理沿用周日 15:30 的原 Codex 任务，先按[本机核对](../../docs/automation-local-checks.md)核验固定摘要和两段原预览，程序缓存成功后才核对归档。`scripts/project-python -B scripts/automations/cache_cleanup.py` 默认只预览，仅原定时执行加 `--apply --input-by codex_automation`。失败保留现场，禁止扩大目录、整目录清理或手动兜底删除。规则巡检不调用清理入口。

## 本地导出与板块观察

2026-11-28 用户已停用盘后和晚间任务的 Obsidian 自动导出。显式手工入口为 `scripts/project-python scripts/main.py obsidian`。板块节奏以所选日为截止，分别展示指数区间收益、上榜日涨幅合计、上榜天数及各自覆盖。

## 公告与两融披露

2026-11-28 已停采全市场公告。盘后原始采集和盘前早报均跳过全市场公告，已归档公告可回查，持仓和关注股仍按股票代码查询。盘后任务同时核对上一开放日的逐证券融资融券披露，按实际交易日分别显示当日和前期明细。

## 宏观日历与 08:00 盘前早报

- `scripts/project-python scripts/main.py prefetch-calendar --input-by USER [--days 14] [--from YYYY-MM-DD] [--json]`（未来宏观事件日历：provider 取数 → `tracking/calendar_auto.yaml` 同目录原子替换 → `calendar_events` 按 `(date,event)` 幂等同步；人工来源不覆盖，未来 7 日覆盖不足 `partial` 非零退出；仓库提供每天 06:30、早于盘前任务的 launchd 模板，但安装与首次真实同步须经用户确认）

- `scripts/project-python scripts/main.py morning-brief daily [--date YYYY-MM-DD] [--dry-run|--no-push]`（盘前早报：①隔夜行情快照[标普/纳指/道指+纳斯达克中国金龙(PGJ代理)+黄金/原油/铜，registry 逐标的失败隔离标缺] ②海外/国内要闻[复用 `macro_flash.collector` 金十采集器，窗口=上一交易日 20:00→今 08:00 接盘后档不重叠，`config.yaml` `morning_brief.keywords` 双主题词表归组+important「其他要闻」兜底，每主题15/其他5条] → 落 `data/reports/morning-brief/YYYY-MM-DD.md` 原子写 + 钉钉[18KB 整块截断复用 macro-flash formatter]；金十失败=`source_failed` 落失败报告+推告警+非零退出，单标的行情失败只降级对应段=`partial` 缺口在报告头显式列出；非交易日守卫[dry-run 豁免]；三档=裸[落报告+推]/`--no-push`[落报告不推]/`--dry-run`[仅打印]；全为转述事实层无 LLM 生成段、不扫红线关键词[红线约束生成不约束事实]，不写 SQLite 业务表/计划层/关注池、不构成买卖建议；工作日 08:00 per-task launchd[接 calendar-sync 06:30 / today-pre 07:00 之后]，不进 `schedule`/APScheduler）

## 数据命令与老师库迁移

- `scripts/project-python scripts/main.py db ...`（含 `db thesis-{open,close,fill,list,suggest,review,reopen}` 交易思路中间层 v24，半自动联动 broker_executions 与复盘；teacher_notes v40 首次启用必须停写后走 `db backup --output ... --input-by ...` → `db migrate --require-backup ... --input-by ...`，备份须 0600 且与当前源库完整快照 SHA 一致，普通 API/CLI 不隐式跨越 v39→v40）
- `scripts/project-python scripts/main.py ingest ...`
- `scripts/project-python scripts/main.py plan ...`
- `scripts/project-python scripts/main.py knowledge ...`
- `scripts/project-python scripts/main.py executions ...`（券商成交流水事实层：`import` / `list` / `audit-export`；`import` 默认严格 thesis 模式 + auto-close 联动）
