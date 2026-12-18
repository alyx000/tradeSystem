# 运行、补采与发送

按[协作入口](../../AGENTS.md)的现行运行、写入与推送约束执行。下文路径以仓库根目录为基准，旧例中的 `python3 main.py` 统一用 `scripts/project-python scripts/main.py`。

> 07:00 盘前简报与 08:00 盘前早报分别执行。20:40 校验的原批次、时窗和单次修复限制见[协作入口](../../AGENTS.md#运行入口与推送设置)。

## 运行环境

2026-12-06 后端手工与定时命令统一通过仓库的 `scripts/project-python` 启动。文中已有的 `python3` 示例可在激活项目环境后执行。Python 版本由 `.python-version` 指定，安装用 `make bootstrap-python`，环境核验用 `make doctor`，完整验证用 `make check-scripts`。现行 runner 的解释器以此条为准。见 [安装依赖](../../README.md#1-安装依赖)。

## 钉钉渠道与手工补跑

2026-09-15 推送偏好：关闭「盘后数据报告」「涨停板次日溢价率回填」「严重异动反馈观察」「宏观快讯速读」四类钉钉自动推送，采集、计算与本地归档照常。`cmd_post` 主报告及 `cmd_evening` 溢价回填仅排除 dingtalk 渠道；`shock_feedback.run_for_post` 固定 `push=False`（含失败报告）；宏观快讯定时 runner 固定带 `--no-push`。其他报告、告警与其他渠道不变；手工 CLI 的显式推送能力保留，但 Agent 补跑上述报告须使用不推送模式，除非用户重新明确要求发送。此条优先于下文旧的自动推送说明。

2026-11-28 推送偏好：07:00《盘前简报》继续采集并归档，钉钉关闭该报告的推送。

2026-11-08 推送偏好：关闭20:00盘后／晚间任务的「关注池日报」钉钉自动推送，`cmd_evening` 对该报告排除 `dingtalk`。关注池采集、到价提醒与其他渠道保持原行为；独立手工 `watchlist` 入口保留。Agent 不得借手工入口恢复发送，除非用户明确要求。

2026-11-24 推送偏好：暂停「观察池异动」提醒（`tier2_surge`）。晚间任务与手工 `watchlist` 共用 `WatchlistCollector` 的 `TIER2_SURGE_ALERT_PAUSED` 开关。关注池行情继续更新，核心关注的目标价、止损及涨跌停提醒照常。

2026-12-11 推送偏好：暂停「两融 × 指数联动」的钉钉自动推送。20:00 盘后任务继续采集、计算与入库，复盘仍可查看。Agent 手工补采使用 `margin-index-correlation daily --no-push`，仅经用户明确授权才可发送。此条优先于下文旧推送说明。

2026-09-21 推送偏好：关闭「板块相关性」钉钉自动推送，工作日 21:15 采集、计算、落库与本地日志照常。`sector-correlation-runner.sh` 固定带 `--no-push --input-by launchd`；Agent 补跑也须使用 `--no-push --input-by USER`，除非用户重新明确要求发送。此条优先于下文旧的板块相关性推送说明。

## 本地导出与板块观察

2026-11-28 用户已停用盘后和晚间任务的 Obsidian 自动导出。显式手工入口为 `python3 scripts/main.py obsidian`。板块节奏以所选日为截止，分别展示指数区间收益、上榜日涨幅合计、上榜天数及各自覆盖。

## 公告与两融披露

2026-11-28 已停采全市场公告。盘后原始采集和盘前早报均跳过全市场公告，已归档公告可回查，持仓和关注股仍按股票代码查询。盘后任务同时核对上一开放日的逐证券融资融券披露，按实际交易日分别显示当日和前期明细。

## 宏观日历与 08:00 盘前早报

- `python3 main.py prefetch-calendar --input-by USER [--days 14] [--from YYYY-MM-DD] [--json]`（未来宏观事件日历：provider 取数 → `tracking/calendar_auto.yaml` 同目录原子替换 → `calendar_events` 按 `(date,event)` 幂等同步；人工来源不覆盖，未来 7 日覆盖不足 `partial` 非零退出；仓库提供每天 06:30、早于盘前任务的 launchd 模板，但安装与首次真实同步须经用户确认）

- `python3 main.py morning-brief daily [--date YYYY-MM-DD] [--dry-run|--no-push]`（盘前早报：①隔夜行情快照[标普/纳指/道指+纳斯达克中国金龙(PGJ代理)+黄金/原油/铜，registry 逐标的失败隔离标缺] ②海外/国内要闻[复用 `macro_flash.collector` 金十采集器，窗口=上一交易日 20:00→今 08:00 接盘后档不重叠，`config.yaml` `morning_brief.keywords` 双主题词表归组+important「其他要闻」兜底，每主题15/其他5条] → 落 `data/reports/morning-brief/YYYY-MM-DD.md` 原子写 + 钉钉[18KB 整块截断复用 macro-flash formatter]；金十失败=`source_failed` 落失败报告+推告警+非零退出，单标的行情失败只降级对应段=`partial` 缺口在报告头显式列出；非交易日守卫[dry-run 豁免]；三档=裸[落报告+推]/`--no-push`[落报告不推]/`--dry-run`[仅打印]；全为转述事实层无 LLM 生成段、不扫红线关键词[红线约束生成不约束事实]，不写 SQLite 业务表/计划层/关注池、不构成买卖建议；工作日 08:00 per-task launchd[接 calendar-sync 06:30 / today-pre 07:00 之后]，不进 `schedule`/APScheduler）

## 数据命令与老师库迁移

- `python3 main.py db ...`（含 `db thesis-{open,close,fill,list,suggest,review,reopen}` 交易思路中间层 v24，半自动联动 broker_executions 与复盘；teacher_notes v40 首次启用必须停写后走 `db backup --output ... --input-by ...` → `db migrate --require-backup ... --input-by ...`，备份须 0600 且与当前源库完整快照 SHA 一致，普通 API/CLI 不隐式跨越 v39→v40）
- `python3 main.py ingest ...`
- `python3 main.py plan ...`
- `python3 main.py knowledge ...`
- `python3 main.py executions ...`（券商成交流水事实层：`import` / `list` / `audit-export`；`import` 默认严格 thesis 模式 + auto-close 联动）
