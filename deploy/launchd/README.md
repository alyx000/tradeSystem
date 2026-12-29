# macOS launchd 部署（盘前/盘后 + 行业推荐定时推送）

## 周日存储维护

同一入口附带复盘临时文件比对和容量趋势，外部应用缓存只统计。手工只记录巡检可用 `scripts/project-python -B scripts/automations/storage_maintenance.py --inspect-only --input-by USER`。周日的 plist 和调用参数不变。

单独安装 `com.alyx.tradesystem.storage-maintenance.plist`，调用主项目 `storage-maintenance-runner.sh`。上海周日 14:10 运行，15:00 起不再启动新的文件交换。见[压缩范围、巡检与异常恢复](../../docs/storage-maintenance.md)。只在有异常时申请本机通知。安装后查自然触发的 `/tmp/tradesystem-storage-maintenance.log`，不手工触发或重装其他任务。

### 运行入口与推送设置（2026-12-12）

使用 `scripts/project-python`。盘后主报告、涨停溢价回填、严重异动反馈、关注池日报、两融与指数联动、板块相关性、宏观快讯、盘前简报均暂停钉钉自动推送，继续原有采集和本地归档。观察池异动提醒暂停，核心关注的到价提醒保留。手动补跑遵守相同偏好。两日及每周交易复盘仅在本地交付，账本明细不外发。相关配置优先于下方历史说明。

工作日 09:15、09:20、09:21、09:24 的竞价采样与正常交易时段分开。十分钟时槽保留封开板与题材扩散证据，盘后按事实日核对。盘中指数监控沿用各自的行情源、时段和回执。手动回验不补发历史。

[0408 弱转强](../../docs/course-0408.md)复用主工作区的三个入口。22:45 `pattern-scan-runner.sh` 在原扫描后独立准备下一开放日并核对当日，07:00 `today-runner.sh pre` 在原盘前步骤后复核名单，已有名单不重新选股。原 `intraday-events-runner.sh` 在四个竞价槽合并采样，09:32 继续复核终值，09:42 单独归档 09:35、09:40 的价格对照。三个入口保留原任务退出码，0408 的记录另查本地报告及各入口日志。无需新增或重载 plist。历史补取不得伪装成实时结果。

同一组入口另调用 `course_0408_monitor.py`。07:00 核对四模式名单，09:42 至 14:52 读取原十分钟快照，夜间生成次日名单并滚动核验 20 个开放日。只有 09:42 和夜间原六组处理后可调用 Astra。共用一把锁和 40 美元月度限额。设 `COURSE_0408_ASTRA_DISABLED=1` 仅暂停 0408 付费复核，`SHAPE_PILOT_DISABLED=1` 同时暂停三处付费。采样、计算与本地记录保留。核对 `data/reports/course-models/0408/monitor/index.html`，不手工触发正式任务。

2026-12-12 [盘面跟踪](../../docs/market-followup.md)使用 `com.alyx.tradesystem.market-followup.plist` 和 `market-followup-runner.sh`，工作日 21:55 仅生成本地报告。日志为 `/tmp/tradesystem-market-followup.log`。休市跳过，错过时仅能补最近开放日的实时来源。

2026-09-15 推送偏好：关闭「盘后数据报告」「涨停板次日溢价率回填」「严重异动反馈观察」「宏观快讯速读」四类钉钉自动推送，采集、计算与本地归档照常。`cmd_post` 主报告及 `cmd_evening` 溢价回填仅排除 dingtalk 渠道；`shock_feedback.run_for_post` 固定 `push=False`（含失败报告）；宏观快讯定时 runner 固定带 `--no-push`。其他报告、告警与其他渠道不变；手工 CLI 的显式推送能力保留，但 Agent 补跑上述报告须使用不推送模式，除非用户重新明确要求发送。此条优先于下文旧的自动推送说明。

盘中价位登记与回执复用当前 180 秒 runner，无新任务。请保留共享数据目录中的 `price-rules.json` 和既有 `state.json`；正式检查才累计观测。操作见[盘中价位规则](../../docs/intraday-price-rules.md)。

适用：用户本机长期开机的 macOS。如果在 VPS 上跑，看仓库 `deploy/systemd/`。

## 午间半场数据包

工作日上海时间 12:10，`com.alyx.tradesystem.midday-review-sync.plist` 通过 `midday-review-sync-runner.sh` 处理当天 11:30 截点。仅在本地上交所开放日和 11:30–12:45 窗口内运行。与普通只读午间复盘分开，不触发模型或钉钉。

原任务只允许原地同步本人私有目录中的 `midday-snapshot-latest.md`。日历、登录状态或权限无法核实时停止。先查 `/tmp/tradesystem-midday-review-sync.log`，分别核对本机缓存、目标身份、私有权限和内容。本地缓存与云端送达分别核验。不得为验收重启或补跑。

## 盘后六组形态复核

`pattern-scan-runner.sh` 在工作日 22:45 原扫描结束后复用同一时钟，单独执行[盘后六组复核](../../docs/shape-pilot.md)。保留原扫描退出码和发送逻辑，复核不推送。2026-12-14 起最多 20 个 SSE 开放日，`SHAPE_PILOT_DISABLED=1` 可暂停。密钥沿用 `OPENAI_API_KEY`。核对 `/tmp/tradesystem-pattern-scan.log` 及 `data/reports/shape-pilot/scheduled/日期/report.json`，不为验证而重启原任务。

[0323 六项监控](../../docs/course-0323.md)在 `intraday-summary-runner.sh` 既有每分钟时钟中等待 10:30 扫描归档，14:30、14:50、14:55 并行取价。原 `pattern-scan-runner.sh` 主扫描结束后并行做本日六项盘后核对，沿用现有 Tushare 环境取财报。`data/reports/course-models/0323/scheduled/日期/` 分盘中时点、`all/` 原筛选和 `astra/` 复核页。当天原六组与 0408 处理完后，由原入口在 23:55 前复核周线、完成月和 MA4，费用回执在 `data/reports/shape-pilot/0323/close/日期/`。`COURSE_0323_ASTRA_DISABLED=1` 仅停 0323 付费，保留采集。用 `scripts/project-python -B scripts/tools/course_0323.py --status --json` 核对，日志查 `[course-0323]`。不新增时钟，不重载 plist，不改原退出码。手工及历史禁用定时参数。

## 盘中异动采样

盘中异动的 24 个工作日槽位并行运行 A 股盘中采样、前夜题材快讯、外盘报价和宽基 ETF 的 5 分钟行情。各项使用同一上海计划时刻，保留各自实际取得时间和退出状态。涨跌停盘口复用本批新浪行情，只落观察样本。工作日正常 20:00 宏观快讯归档完成后，复用原始归档登记题材催化的可见时间。详见[技术课盘面采集说明](../../docs/course-market-collection.md)。

`com.alyx.tradesystem.intraday-events.plist` 调用同目录的 `intraday-events-runner.sh`。系统时区使用上海时间，周一至周五每半场 12 槽。runner 传入计划时点，采样 CLI 核验当日 SSE 日历。使用本机 LaunchAgent 时停用其他自动采样入口，登录用户的 Mac 在采样时保持唤醒。

部署时核对 plist 中的仓库路径以及 runner 的执行权限。可用 `plutil -lint deploy/launchd/com.alyx.tradesystem.intraday-events.plist` 和 `bash -n deploy/launchd/intraday-events-runner.sh` 检查模板。已安装状态用 `launchctl print gui/$(id -u)/com.alyx.tradesystem.intraday-events` 查看。实际采样查当日批次回执，实际发送查投递回执，runner 日志在 `/tmp/tradesystem-intraday-events.log`。见[采样、关键位与提醒口径](../../docs/intraday-events.md)。

## 文件

工作日 22:45 原 `pattern-scan-runner.sh` 同时启动[低位分型监控](../../docs/julei-fractal.md)，与原扫描隔离。首阴、二阴各自去重，重点二阴逐日跟踪 10 个交易日。保留原扫描退出码，另看分组回执。手工预览不启动包装脚本。

- `recommend-runner.sh` — 包装脚本：cd 仓库根 → source 项目 env → 调 `python3 main.py recommend`
- `calendar-sync-runner.sh` — 包装脚本：每天预取未来 14 日宏观事件，原子更新 `tracking/calendar_auto.yaml` 并幂等同步 `calendar_events`
- `com.alyx.tradesystem.calendar-sync.plist` — 每天 06:30 触发，早于 07:00 盘前任务；未来 7 日覆盖不足时非零退出并写 `/tmp/tradesystem-calendar-sync.log`
- `com.alyx.tradesystem.recommend.plist` — 工作日 07:10 日报，周日 20:00 周报
- `volume-watch-runner.sh` — 包装脚本：cd 仓库根 → source `scripts/.env`(TUSHARE_TOKEN) + `~/.config/tradeSystem.env`(钉钉) → 调 `python3 main.py volume-watch daily --input-by launchd`
- `com.alyx.tradesystem.volume-watch.plist` — 工作日 21:00 触发（成交额 Top20 板块集中度日报；非交易日无数据自动跳过）
- `string-yang-runner.sh` — 包装脚本：cd 仓库根 → source `scripts/.env`(TUSHARE_TOKEN) + `~/.config/tradeSystem.env`(钉钉/ANTIGRAVITY) → 调 `python3 main.py string-yang daily`
- `com.alyx.tradesystem.evening-scans.plist` — 工作日 21:30 趋势主升、21:45 价值观察、21:50 串阳首阴
- `today-runner.sh` — 包装脚本：cd 仓库根 → source 项目 env → 调 `python3 main.py pre|post`
- `com.alyx.tradesystem.today-pre.plist` — 工作日 07:00 采集并归档《盘前简报》，该报告已关闭钉钉推送。
- `com.alyx.tradesystem.today-post.plist` — 工作日 20:00 触发（盘后报告，含钉钉推送）
- `com.alyx.tradesystem.cognition-digest.plist` — 工作日 18:30 近三日汇总、周日 20:00 周报、每月 1 日 09:00 月报
- `board-break-runner.sh` — 包装脚本：cd 仓库根 → source `scripts/.env`(TUSHARE_TOKEN) + `~/.config/tradeSystem.env`(钉钉/ANTIGRAVITY) → 调 `python3 main.py board-break daily`
- `com.alyx.tradesystem.board-break.plist` — 工作日 21:20 触发（断板反包盘后扫描：昨日连板≥2 断板→八维度加权打分+LLM两两PK→双排序观察清单；日志 `/tmp/tradesystem-board-break.log`）
- `sector-crowding-runner.sh` — 包装脚本：cd 仓库根 → source `scripts/.env`(TUSHARE_TOKEN) + `~/.config/tradeSystem.env`(钉钉,仅手动 `--push` 场景需要) → 调 `python3 main.py sector-crowding daily`
- `com.alyx.tradesystem.market-indicators.plist` — 工作日 21:15 板块相关性、21:30 板块拥挤度、21:40 大盘择时。周日仅 21:40 大盘择时。
- `ma-breakout-runner.sh` — 包装脚本：cd 仓库根 → source `scripts/.env`(TUSHARE_TOKEN) + `~/.config/tradeSystem.env`(钉钉) → 调 `python3 main.py ma-breakout daily`
- `com.alyx.tradesystem.ma-breakout.plist` — 工作日 14:50 触发（4日均线二波尾盘实时快照；CLI 仅允许上海当日 14:45～15:00，休眠补触发会跳过；日志 `/tmp/tradesystem-ma-breakout.log`）
- `value-watch-runner.sh` — 包装脚本：cd 仓库根 → source `~/.config/tradeSystem.env`(钉钉；TUSHARE_TOKEN 由 `scripts/.env` 在 Python 侧加载) → 调 `python3 main.py value-watch daily`
- `daily-leaders-runner.sh` — 包装脚本：cd 仓库根 → source `~/.config/tradeSystem.env`(钉钉/LLM) → 调 `/usr/bin/python3 scripts/main.py daily-leaders propose --push --wait-ready --input-by launchd`
- `com.alyx.tradesystem.daily-leaders.plist` — 工作日 21:00 触发（每日最票候选确认稿；stdout `/tmp/tradesystem-daily-leaders.out.log`，stderr `/tmp/tradesystem-daily-leaders.err.log`）
- `monthly-pattern-runner.sh` — 包装脚本：设置 PATH、cd 仓库根、source `scripts/.env` + `~/.config/tradeSystem.env`、打印脱敏环境诊断 → 调 `/usr/bin/python3 scripts/main.py monthly-pattern daily --input-by launchd`
- `com.alyx.tradesystem.monthly-pattern.plist` — 每月 2 日 23:10 单次触发（只使用带 certified 覆盖收据的完成月前复权月线 + 公告日 as-of 财务，维护三策略观察池；休眠错过可接受；日志 `/tmp/tradesystem-monthly-pattern.log`）
- `monthly-pattern-monitor-runner.sh` — 包装脚本：source 行情/钉钉 env → 调 `/usr/bin/python3 scripts/main.py monthly-pattern monitor-daily`
- `com.alyx.tradesystem.monthly-pattern-monitor.plist` — 工作日 19:10 定点唤醒，上海 19:25 前放行，日志见 `/tmp/tradesystem-monthly-pattern-monitor.log`
- `morning-brief-runner.sh` — 包装脚本：cd 仓库根 → source `~/.config/tradeSystem.env`(钉钉；TUSHARE_TOKEN 由 `scripts/.env` 在 Python 侧加载) → 调 `python3 main.py morning-brief daily`
- `com.alyx.tradesystem.morning-brief.plist` — 工作日 08:00 触发（盘前早报：隔夜行情+海外/国内要闻[金十]；非交易日 CLI 内守卫跳过；日志 `/tmp/tradesystem-morning-brief.log`；Sleep policy: 错过可接受——可手动 `morning-brief daily` 补跑）
- 在实际运行目录执行 `python3 scripts/main.py intraday-monitor status` 可读取当前有效期内的阈值规则。每条列出最近成功计算时间和当时采用的行情时间；失败批次不会刷新这两个时间。缺证据显示“未核验”。`--all` 包含配置内已过期和尚未开始的规则，`--json` 提供结构化结果。
- `intraday-monitor-runner.sh` — 每3分钟tick；上海09:30～11:35/13:00～15:05进入Python，新增11:30指数成交额收盘窗口发布宽限；价格服务原有时段守卫不变。
- `com.alyx.tradesystem.intraday-monitor.plist` — 单标的阈值 + 09:30～10:00（不含10:00）百亿成交额涨停板横截面监控；除相对 180 秒节拍外固定 09:59 做最后补扫，日志 `/tmp/tradesystem-intraday-monitor.log`
- `intraday-summary-runner.sh` — 原半小时扫描保留各时段的五分钟重试窗。每分钟时钟另供 0811、[0812](../../docs/course-0812.md) 五分钟复核和 0323 采样共用。
- `com.alyx.tradesystem.intraday-summary.plist` — 全市场半小时快照差分摘要并推钉钉，日志 `/tmp/tradesystem-intraday-summary.log`

## 前置条件

- `~/.config/tradeSystem.env` 已存在且含 `DINGTALK_WEBHOOK_TOKEN` + `DINGTALK_WEBHOOK_SECRET`（盘前/盘后/行业推荐共用同一对凭据）
- `python3` 在 `/usr/bin/python3`（或修改 runner 内的绝对路径）
- `agy` 在 PATH 中，或通过 `ANTIGRAVITY_BIN` 指向 Antigravity CLI

宏观日历模板不会自动安装或首次同步。确认业务数据写入后再执行：

```bash
chmod +x deploy/launchd/calendar-sync-runner.sh
cp deploy/launchd/com.alyx.tradesystem.calendar-sync.plist ~/Library/LaunchAgents/
launchctl load ~/Library/LaunchAgents/com.alyx.tradesystem.calendar-sync.plist
launchctl list | grep tradesystem.calendar-sync
```

## 行业推荐、交易认知与月线日监控的定时入口

三个独立服务分别为 `recommend`、`cognition-digest` 和 `monthly-pattern-monitor`，标签前缀为 `com.alyx.tradesystem.`。每个服务的 plist 通过项目解释器调用 `report_slot.py`，再按上海时间调用原 runner。每个时点从计划分钟起放行 15 分钟。月初同时遇到周日或工作日时，早晚两期分别运行。系统日历按本机时区唤醒，主机时区偏移与上海不一致时返回 2。独占建档后和启动日志刷新后都要复核时区、上海日期及原报告周期。等待期间过窗、跨日或换期时保留原占用记录并返回 2，不启动、不补发，也不占用下一期。

1. 备份运行文件及已安装 plist，确认原服务空闲。先卸载并移出旧的行业日、周报和认知三期共五个 plist，卸载旧月线日监控。保留备份，不并行加载新旧入口。
2. 同步三个 runner、调度脚本和三个同名 plist。对每个 plist 执行 `plutil -lint` 后复制到 `~/Library/LaunchAgents/`，用 `launchctl bootstrap "gui/$(id -u)" <plist路径>` 加载。比对 `launchctl print` 的参数、全部日历时点，并确认旧标签已卸载。切换失败先卸载新入口，再恢复备份和原加载状态。
3. 窗口外仅核验跳过。下次正常触发后检查 `/tmp/tradesystem-<服务名>.log`、原业务产物和发送回执。`data/runs/report-slots/<服务名>/` 按上海日期和周期原子登记启动及退出码，不能证明送达。失败也保留记录，不自动重发。

韭研公社、QQ 课程归档仍由原 Codex 任务分别管理，计划每天 20:25、20:35 唤醒，保留原日历和来源边界，不增加 launchd 服务。

## 今日盘前/盘后定时（工作日 07:00 / 20:00）

### 盘后全市场日线复用

仅 20:00 盘后主进程、成交榜、趋势主升、择时和业绩摘要的定时包装脚本开启 `TRADE_POST_QUOTES_JOB`。上海工作日晚间 20:00 起只复用本机 SSE 日历确认的当日数据。主进程后续专项步骤、手工 CLI、盘中行情、历史回看、每日最票就绪重试与独立复查继续走原路径。

固定镜像 `tushare.xyz` 的 `daily` 整表必须先通过原始分页、上市名单与停牌核验，并满足沪深北覆盖、逐股身份、日期、量价及字段检查。仅在请求参数、接口和核验版本相同、原取得时间未满 60 分钟时复用。单份快照 `data/cache/post-close-daily.json` 使用 SHA-256 校验、原子替换，保留原取得时间。空、失败、不完整与其他来源不写缓存。文件损坏、过期、锁冲突或目录不可用时直接按原流程请求一次，保留每个消费者自身的校验和失败处理。

`scripts/trade_system.log` 中 `[post-close-quotes]` 按日期、任务和动作记录。只有 `hit` 计入已避免的整表调用。一次整表可能有多页，命中数不等于节省的 HTTP 请求数。缓存未写入和未观测到日志分开统计。

工作日 20:00 的 `today-runner.sh post` 先运行常规盘后采集，归档炸板明细和前夜重点题材的同花顺成分。随后依次运行核心股全天分钟、09:25 最终竞价、题材盘中扩散、外盘三品种回放、宽基 ETF 分钟回放、境内股指期货和银行券商盘中对照。各步使用启动时的上海日期，分别记录退出状态，前一步失败后继续运行，最后返回首个非零状态。核心股分钟任务会再试严格上一开放日已留档的缺口。各项的来源、日档与重试命令见[技术课采集说明](../../docs/course-market-collection.md)。

行业推荐之外，独立挂载工作日盘前/盘后任务。两者共用同一 `~/.config/tradeSystem.env`、同一钉钉 webhook。

```bash
# 1. 包装脚本可执行
chmod +x deploy/launchd/today-runner.sh

# 2. 复制 plist
cp deploy/launchd/com.alyx.tradesystem.today-pre.plist  ~/Library/LaunchAgents/
cp deploy/launchd/com.alyx.tradesystem.today-post.plist ~/Library/LaunchAgents/

# 3. 加载
launchctl load ~/Library/LaunchAgents/com.alyx.tradesystem.today-pre.plist
launchctl load ~/Library/LaunchAgents/com.alyx.tradesystem.today-post.plist

# 4. 验证
launchctl list | grep tradesystem.today

# 5. 真触发立即测试（周末仅看 launchd 链路；钉钉抵达需等工作日自然触发）
launchctl start com.alyx.tradesystem.today-pre
tail -f /tmp/tradesystem-today-pre.log
launchctl start com.alyx.tradesystem.today-post
tail -f /tmp/tradesystem-today-post.log

# 卸载
launchctl unload ~/Library/LaunchAgents/com.alyx.tradesystem.today-pre.plist
launchctl unload ~/Library/LaunchAgents/com.alyx.tradesystem.today-post.plist
rm ~/Library/LaunchAgents/com.alyx.tradesystem.today-{pre,post}.plist
```

**时段冲突说明**：与 `recommend daily`（07:10）间隔 10 分钟；与 `recommend weekly`（周日 20:00）不撞工作日。SQLite 用 WAL，10 分钟通常够 pre 跑完；若观察到 `/tmp/tradesystem-today-pre.log` 出现 `database is locked` / `SQLITE_BUSY`，把 today-pre 改为 06:55（提前 5 分钟）即可。

**盘前不可错过 → 必须配套唤醒**：

```bash
# 工作日 06:55 唤醒，给 today-pre 07:00 留 5 分钟缓冲
sudo pmset repeat wakeorpoweron MTWRF 06:55:00
pmset -g sched   # 验证：含 "wakepoweron at 6:55AM MTWRF"

# 取消（如需）
sudo pmset repeat cancel
```

## 已知限制

- **macOS 休眠时 launchd 不触发**。若 07:00/07:10 Mac 在睡眠，错过本次推送，下次启动不补跑（plist 未配 `RunAtLoad`，避免每次开机骚扰）。盘前任务务必配 `sudo pmset repeat wakeorpoweron MTWRF 06:55:00`；盘后 20:00 通常机器在线，不必额外配。
- `launchctl load`/`unload` 在 macOS 13+ 标为 deprecated（仍向后兼容）。新写法：`launchctl bootstrap gui/$(id -u) <plist>` 安装、`launchctl bootout gui/$(id -u) <plist>` 卸载。本仓库统一沿用 `load/unload`，避免风格分裂；如未来 `load` 真被移除再迁。

## 排障

- 日志：`/tmp/tradesystem-recommend.log`、`/tmp/tradesystem-today-{pre,post}.log`
- 立即重载：`launchctl unload ... && launchctl load ...`
- 看 launchd 自身是否报错：`log show --predicate 'process == "launchd"' --info --last 1h | grep tradesystem`
- 钉钉凭据未注入：`today-runner.sh` 在 log 头打 `[env] DINGTALK_WEBHOOK_TOKEN=set DINGTALK_WEBHOOK_SECRET=set`；若任一为空 → 检查 `~/.config/tradeSystem.env` 路径、权限、行尾 CRLF

## 最近 4 个交易日交易复盘（已迁出 launchd）

该任务统一由 Codex `automation-2` 在工作日 22:30 调度，唯一业务实现为
`scripts/automations/four_trading_day_review.py`。本目录不再提供第二套 launchd 入口；
调整运行时间或任务说明时应更新现有 Codex 自动化，不要新增并行调度。

2026-11-23 暂停四交易日复盘钉钉推送。22:30 调度继续生成本地 Markdown。脚本的
`DINGTALK_PUSH_PAUSED` 开关会拦截定时命令中的 `--push`，并返回 `push_paused: true`。

## 成交额 Top20 板块集中度（工作日 21:00）

盘后 20:00 任务之后、tushare 日线落地后,出当日 top20 板块集中度 + 趋势,推钉钉。
runner 同时 source `scripts/.env`(TUSHARE_TOKEN,`index_member_all` 申万成分需积分)与
`~/.config/tradeSystem.env`(钉钉);非交易日无成交额数据时任务内自动跳过,不写库不推送。

```bash
# 1. 包装脚本可执行
chmod +x deploy/launchd/volume-watch-runner.sh

# 2. 复制 plist
cp deploy/launchd/com.alyx.tradesystem.volume-watch.plist ~/Library/LaunchAgents/

# 3. 加载
launchctl load ~/Library/LaunchAgents/com.alyx.tradesystem.volume-watch.plist

# 4. 验证
launchctl list | grep tradesystem.volume-watch

# 5. 真触发立即测试（非交易日仅验 launchd 链路 + 凭据注入,无数据则跳过不推送）
launchctl start com.alyx.tradesystem.volume-watch
tail -f /tmp/tradesystem-volume-watch.log   # 看 [env] 三凭据 =set + 运行结果
```

卸载：

```bash
launchctl unload ~/Library/LaunchAgents/com.alyx.tradesystem.volume-watch.plist
rm ~/Library/LaunchAgents/com.alyx.tradesystem.volume-watch.plist
```

**时段**：21:00 在 today-post(20:00)之后、sector-correlation(21:15)之前，无冲突。

## 断板反包盘中复核

工作日由 `com.alyx.tradesystem.board-break-intraday` 在 09:28、09:33、14:43 分别启动计时器。见[正式时点与批次](../../docs/board-break-intraday.md)。盘后 `board-break` 仍独立运行。备份、核对空闲并暂停旧三条 Codex 任务后才加载新服务，回滚先卸载新入口。窗口外只查跳过，窗口内禁止强制重启或验证实发。分发日志为 `/tmp/tradesystem-board-break-intraday.log`。独立记录见 `data/runs/report-slots/board-break-intraday/`，原始清单和回执仍在 `data/reports/board-break-intraday/`。

## 课程三模式

工作日由 `com.alyx.tradesystem.course-models` 提前 7 分钟唤醒。09:28、13:53、14:43、20:08 分别对应 09:35、14:00、14:50、20:15。只由匹配的本机服务调用 `scripts/automations/course_models_daily.py` 的指定槽，保留 SSE 日历、收盘基准、0823、0811 和过大阴跨日跟踪。请求者用 `launchd`，兼容历史 `codex_automation` 的同口径归档。原生产首波基准仍用 `close/first-wave-v2`，非首波版本只用 `close/macd-v1`，不得混用或自行初始化。

切换前先备份、暂停原四条 Codex 定时任务并核实空闲，再安装新 plist。回滚先卸载新服务，恢复原程序和任务配置，禁止同时启动。仅在窗外验证跳过。分发日志为 `/tmp/tradesystem-course-models.log`，独立运行记录见 `data/runs/report-slots/course-models/`。按 `data/reports/course-models/scheduled/runs/日期/时点/` 回读 `scan.json`、`card.md` 和 `receipt.json`，缺源、休市、未发送和送达分别核实。未确认时不重推。

## 盘后市场指标

`market-indicators` 的 16 个日历时点共用 `slot-group-runner.sh` 和 `slot_group.py`。服务校验原 launchd 标签和上海时区，按当日时窗独立启动原脚本。前项未结束时仍检查后续时点。每个子进程最多运行一小时，跨日或超时终止并保留记录，不重试。时间左闭右开，休眠错过不补跑。三项保留各自的交易日检查、落库和不推送设置。

| 上海时窗 | 任务 | 原入口 |
| --- | --- | --- |
| 工作日 21:15 至 21:30 | 板块相关性 | `sector-correlation daily --no-push --input-by launchd` |
| 工作日 21:30 至 21:40 | 板块拥挤度 | `sector-crowding daily`，默认不推送 |
| 工作日和周日 21:40 至 21:55 | 大盘择时 | `market-timing daily --no-push` |

部署前备份并核验旧服务空闲，移出三个旧 plist 后再加载合并服务。核对 `launchctl print` 的标签、参数及全部时点。恢复旧配置前先卸载合并服务，不能同时运行。仅窗口外验证跳过，不补发。分发日志为 `/tmp/tradesystem-market-indicators.log`。各子任务的输出和启动占用记录改存 `data/runs/report-slots/market-indicators/日期-任务.log`，同日同任务不重复启动。还须核对各自数据表的日期、覆盖与状态，不能用退出码代替。

## 晚间选股共用时钟

`evening-scans` 入口沿用分时调度器和原有三个业务脚本。上海工作日 21:30 运行趋势主升，21:45 运行价值观察，21:50 运行串阳首阴。每个时点独立占用当天名额，各有 15 分钟唤醒窗口，不提前、不跨日、不追补过窗任务。前项仍在执行也检查下一时点。保留原有行情缓存、LLM 降级、价值观察事件去重和各自发送条件。21:55 盘面跟踪仍独立运行。

在所有相关任务空闲且窗口之外，先备份并卸载三个原服务和安装文件，再安装唯一 `com.alyx.tradesystem.evening-scans.plist`。核对 15 个计划时点与实际加载状态。窗口外触发只验证静默跳过。调度日志在 `/tmp/tradesystem-evening-scans.log`，各任务日志在 `data/runs/report-slots/evening-scans/YYYY-MM-DD-任务名.log`。切回前须停止新服务，核对当日占用，避免同日重复，保留原回执。

## 串阳首阴股票池（工作日 21:50）

排在 volume-watch(21:00)、sector-correlation(21:15)、trend-leader(21:30)、market-timing(21:40)之后，读取当日成交额集中度、同花顺概念分支和老师观点，由 LLM 只裁决主线申万二级/概念分支（失败降级成交额 Top-K），再扫描“连续五阳后第一根阴线”的确认票，落 `data/reports/string-yang/YYYY-MM-DD.md` 并推钉钉。报告全标 `[判断]`，不出价位、不写交易计划层、不自动入关注池。

**时段**：21:50 在 market-timing(21:40)之后、research-digest/earnings-digest(22:00)之前，避免与主线板块和趋势扫描高峰并发。

## 4日均线二波尾盘观察池（中国时间工作日 14:50）

近 60 自然日人工确认历史龙头/最票宇宙 → 目标日前 9 个完成交易日日线 + 目标日 14:50 实时价/累计成交额临时 bar → MA4 重新拐头向上 + 累计成交额同时突破 5/10 日均额线 + 快照时未涨停 → 尾盘只读观察清单落 `data/reports/ma-breakout/YYYY-MM-DD.{md,json}` + 钉钉。实时价尚未收盘确认；新浪累计成交额从元换算到 Tushare 日线的千元量纲后再进入原检测器。

runner source `scripts/.env`(TUSHARE_TOKEN)+`~/.config/tradeSystem.env`(钉钉)。CLI 只允许上海当日 14:45～15:00，非交易日、非当日或时间窗外均跳过且不落盘不推送；行情日期必须为当日且最多陈旧 10 分钟。plist 仅列周一至周五 14:50，不再配置周日或 21:35 收盘版。Mac 休眠错过可接受；launchd 合并补触发会被 CLI 时间窗安全拦截。

```bash
# 1. 包装脚本可执行
chmod +x deploy/launchd/ma-breakout-runner.sh

# 2. 复制 plist
cp deploy/launchd/com.alyx.tradesystem.ma-breakout.plist ~/Library/LaunchAgents/

# 3. 加载
launchctl load ~/Library/LaunchAgents/com.alyx.tradesystem.ma-breakout.plist

# 4. 验证
launchctl list | grep tradesystem.ma-breakout

# 5. launchd 链路检查（仅在上海 14:45～15:00 的交易日会真跑，其余时间安全跳过）
launchctl start com.alyx.tradesystem.ma-breakout
tail -f /tmp/tradesystem-ma-breakout.log

# 6. 尾盘时间窗内手工验证真实扫描链路（--dry-run 不推送）
deploy/launchd/ma-breakout-runner.sh --dry-run
```

卸载：

```bash
launchctl unload ~/Library/LaunchAgents/com.alyx.tradesystem.ma-breakout.plist
rm ~/Library/LaunchAgents/com.alyx.tradesystem.ma-breakout.plist
```

**时段**：目标业务时间为中国时间 14:50，晚间不再重复运行。macOS launchd 按系统时区触发，本机应保持 Asia/Shanghai；runner 同时显式设置 `TZ=Asia/Shanghai`，CLI 再以该时区校验当日与 14:45～15:00 时间窗。

## 每日最票候选确认稿（工作日 21:00）

21:00先检查当日关键数据，未就绪每5分钟重试至当晚23:00，超过截止不推送；成功后发送精简稿。手工`--push`也必须通过检查。详见[数据就绪与重试](../../docs/daily-leaders-readiness.md)。

读取复盘预填、当日行情与历史最票上下文 → 生成复盘第 5 步「龙头 / 最票」候选确认稿（未接入断板报告或趋势池） → 落本地 Markdown/JSON → 推送钉钉 Markdown。v1 只支持钉钉草稿 + Codex/CLI 确认；钉钉按钮 callback / 直接写回 deferred 到 v2。

```bash
# 1. 包装脚本可执行
chmod +x deploy/launchd/daily-leaders-runner.sh

# 2. 复制 plist
cp deploy/launchd/com.alyx.tradesystem.daily-leaders.plist ~/Library/LaunchAgents/

# 3. 加载
launchctl load ~/Library/LaunchAgents/com.alyx.tradesystem.daily-leaders.plist

# 4. 验证
launchctl list | grep tradesystem.daily-leaders

# 5. 真触发立即测试（会执行 propose --push；确认当前允许推送再运行）
rm -f /tmp/tradesystem-daily-leaders.out.log /tmp/tradesystem-daily-leaders.err.log
launchctl start com.alyx.tradesystem.daily-leaders
tail -f /tmp/tradesystem-daily-leaders.out.log
tail -f /tmp/tradesystem-daily-leaders.err.log
```

卸载：

```bash
launchctl unload ~/Library/LaunchAgents/com.alyx.tradesystem.daily-leaders.plist
rm ~/Library/LaunchAgents/com.alyx.tradesystem.daily-leaders.plist
```

**时段**：每个工作日 21:00（本机 Asia/Shanghai），使用届时可用资料生成精简确认稿；`board-break`(21:20)、`trend-leader`(21:30)、`market-timing`(21:40) 当晚稍后执行。供用户在 Codex 中确认后执行 `python3 main.py daily-leaders confirm --date YYYY-MM-DD --input-by codex`。本任务不自动写复盘、不写交易计划、不提供买卖建议或价位目标。

## 完成月月线模式观察池（每月 2 日 23:10）

全市场完成月月线 + `adj_factor` 前复权 → 外部历史 as-of 宇宙覆盖认证 → 三策略检测 → 公告日 as-of 财务校验 → 维护月线观察状态 → 落 `data/reports/monthly-pattern/YYYY-MM-DD.md` + 钉钉。外部宇宙取股票基础资料 `L/D/P` 全状态并按 `list_date/delist_date` 还原目标月，只有写入 `monthly_pattern_bar_manifests` certified 收据的月线事实才参与扫描；供应商因证券代码迁移同时返回新旧影子代码时，仅在同交易所、完整且有效的月线九字段与复权因子一致、唯一对应宇宙内 canonical code 且窗口内无角色反转/链式映射时抑制重复并留版本化 manifest 收据，缓存复用校验九字段摘要并将持久化六字段+复权逐项对照 canonical bar，schema/摘要/计数/事实损坏即 cache miss，其他情况继续 fail-closed，本层不拼接分段行情或迁移旧 episode；历史行业映射没有 as-of 能力时题材策略 fail-closed。财务同公告日修订按内容哈希追加，无法证明修订独立公开日时从本机首次观测日起才可见；最近法定到期报告期与最近法定年报的三组件必须分别覆盖达标，年报才可形成 verified，中报仅作 pre_screen。基本面 verified 需后续严格下一完成月仍满足条件才可转 active；active 转弱进入 risk，risk 仅在技术严格重新转强且对应财务/主线资格恢复后回 active；从未 active 的基本面 episode 从 risk 恢复时先回 verified 重走下一完成月确认。最近两个严格相邻完成月均收于月 MA5 下方后进入 episode 终态 exited，后续重新命中另开新 episode。扫描日早于既有 run/pool 状态水位时 fail-closed，历史更正须从可信检查点重建完整后缀。共落 `monthly_pattern_bars` / `monthly_pattern_bar_manifests` / `monthly_pattern_financial_snapshots` / `monthly_pattern_runs` / `monthly_pattern_pool` 五表；主线只是申万二级成交额稳定前排 `[判断]`。不写 `TradeDraft` / `TradePlan` / 关注池，不给买卖建议。

仓库只提供以下 launchd 模板，本次代码变更不会自动复制到 `~/Library/LaunchAgents` 或调用 `launchctl`：

```bash
# 安装前先验证格式与 dry-run 业务链路
plutil -lint deploy/launchd/com.alyx.tradesystem.monthly-pattern.plist
python3 scripts/main.py monthly-pattern daily --input-by codex --dry-run

# 确认后人工安装
chmod +x deploy/launchd/monthly-pattern-runner.sh
cp deploy/launchd/com.alyx.tradesystem.monthly-pattern.plist ~/Library/LaunchAgents/
launchctl load ~/Library/LaunchAgents/com.alyx.tradesystem.monthly-pattern.plist
launchctl list | grep tradesystem.monthly-pattern

# 真触发会执行默认 daily（落库、报告并推钉钉）
launchctl start com.alyx.tradesystem.monthly-pattern
tail -f /tmp/tradesystem-monthly-pattern.log
```

卸载：

```bash
launchctl unload ~/Library/LaunchAgents/com.alyx.tradesystem.monthly-pattern.plist
rm ~/Library/LaunchAgents/com.alyx.tradesystem.monthly-pattern.plist
```

**时段**：每月 2 日 23:10 单次运行，在当月第一个自然日后的晚间处理上一个完成月，避免原工作日频率对同一完成月重复刷新和推送。它是低频观察任务，休眠错过可接受，不配 pmset 唤醒；`RunAtLoad=false`，不做开机补跑。**调度唯一入口=per-task launchd**，不进 `main.py schedule` / APScheduler。

## 月线指标日频变化监控（工作日 19:10）

`monthly-pattern monitor-daily` 与上面的月度业务池任务完全独立：它用 SQLite `mode=ro` 调用手工 `monitor` 的事实计算，生产禁止 `max_seeds` 截断；默认仅在“最近已收盘开放日=上海自然日今天”时运行，周末、节假日和盘中不回退重跑上一开放日。初始化、交易日历或只读库故障也会落 `blocked` 健康收据，而不是只留 launchd 日志；日历未确认时只落本地并把健康事件保留在 pending，绝不越过交易日推送闸门。完整 latest 快照保存到 `data/runs/monthly-pattern-monitor/snapshots/YYYY-MM-DD.json`，latest 报告保存到 `data/reports/monthly-pattern-monitor/YYYY-MM-DD.md`；每次实际写入另在 `data/runs/monthly-pattern-monitor/attempts/YYYY-MM-DD/` 原子追加不可覆盖的 `planned`、逐批 `delivery` 和 `final` JSON，保留完整事件、发送状态与失败原因。`state.json` 只保存通知基线与 pending/sent/suppressed 水位，不是业务数据库或观察池。

只有同一完成月的两次 `complete` 快照才比较个股状态。`partial/blocked` 只产生运行健康事件且不推进股票基线；健康指纹包含所有导致 partial 的缺口股票身份与原因（含 `insufficient_history`），等量换票也不会静默。首次完整运行只初始化基线，完成月翻页只报 rollover 并重建基线，避免把整批种子变化误报为进出。动态 5 月线收复/失守、日/周 MACD 双线零上与零上运行、日线重回和日周共振等状态变化才进入通知候选。事件先原子写入 pending，钉钉成功后才记 sent；失败保留下次按事件流 at-least-once 重试。显式 `--date` 默认是零写入预览且永不推送；只有同时带 `--no-push` 才保存、推进本地基线并明确抑制本轮新通知；`--dry-run` 同样不写任何文件。

安装与回滚见上方三个服务的定时入口。先检查项目解释器、`report_slot.py` 和原 runner 的执行权限。仅在窗口外且服务空闲时验证跳过，不强制重启，不用历史写入验证部署。

```bash
plutil -lint deploy/launchd/com.alyx.tradesystem.monthly-pattern-monitor.plist
bash -n deploy/launchd/monthly-pattern-monitor-runner.sh
launchctl print "gui/$(id -u)/com.alyx.tradesystem.monthly-pattern-monitor"
```

**时段**：工作日 19:10 本机日历唤醒，按上述上海时窗去重。该窗口距 18:30 cognition-digest 至少 40 分钟、距 20:00 today-post 至少 35 分钟，避开 21:00 后的密集派生任务。休眠错过可接受；下次完整运行会与最近完整基线比较，未发送 pending 继续重试。该任务不写 SQLite 七表、月线池、关注池、TradeDraft 或 TradePlan，不进 `main.py schedule` / APScheduler。

## 研报速读（已迁移到 Codex 自动化）

研报速读不再使用 macOS launchd。生产定时入口是 Codex 自动化「每日慧博研报速读（Computer Use）」：每天 22:00 触发，自动化先按 A 股交易日/交易日前一天判断是否继续，然后必须通过 Computer Use 操作慧博终端进入「热点研报追踪」、获取当前 HotReport URL、按预筛候选在慧博终端下载 PDF 到本地目录，再运行 JS workflow 读取这些本地 PDF 并发布。正式自动化不使用旧 `HUIBO_HOT_REPORT_URL` 兜底，也不走裸 URL 直连下载 PDF。

旧 `com.alyx.tradesystem.research-digest` launchd 已停用并从仓库移除。若本机仍残留旧任务，按以下方式卸载：

```bash
launchctl unload ~/Library/LaunchAgents/com.alyx.tradesystem.research-digest.plist
rm ~/Library/LaunchAgents/com.alyx.tradesystem.research-digest.plist
```

排障时可以手工运行 JS workflow，但必须显式提供当天通过 Computer Use 获取的 HotReport URL，并把 `HUIBO_REPORT_PDF_DIR` 指向慧博终端实际下载的 PDF 目录；正式排障也应保持 `HUIBO_ALLOW_DIRECT_PDF_DOWNLOAD=0`，只有定位 404/token 问题时才临时打开直连下载。

## 交易认知沉淀汇总（recent3d 工作日 18:30 / weekly 周日 20:00 / monthly 每月1号 09:00）

共用一个日历入口，调用 `cognition-digest-runner.sh`，分别传入 `recent3d`、`weekly` 或 `monthly`。只读认知三表，保留各周期原有的空窗口和发送规则。与周日 20:00 的行业周报相互独立。详见上方安装与回滚步骤，不启用 APScheduler。

## 盘中实时阈值监控（每 3 分钟）

2026-11-25 新增工商银行A股（601398.SH）`icbc-below-8-88-20261125-1201`：11月25日至12月1日（含，5个SSE开放日），12月2日起停用。沿用每3分钟检查新浪新鲜实时价及钉钉；严格低于8.88元提醒，等于不触发。每日首次已跌破提醒，持续命中去重、恢复至8.88元或以上后再次跌破可重推；其他监控和调度不变。

2026-11-25 新增通达信平均股价（880003.TDX）`avg-price-below-20-40-20261125-26`：仅11月25、26日（2个SSE开放日），11月27日起停用。沿用每3分钟检查新鲜1分钟K线最新收盘价，严格低于20.40元才发钉钉，等于不触发；每日首次已跌破提醒、持续在阈值下去重、恢复至20.40元或以上后再次跌破可重推。提示保留分钟价三位精度；旧26元±1%规则仍独立运行到11月27日，其他规则及调度不变。

2026-11-23 安图生物（603658.SH）新增独立动态前复权五个月均线监控：`antu-bio-near-monthly-ma5-20261123-1218`，11月23日至12月18日（20个SSE开放日），12月19日起停用；盘中每3分钟，最新价进入均线±1%（含边界）时钉钉提醒，持续命中去重、离开后重新进入可再提醒。按完整SSE日历取前4个已完成自然月最后开放日的前复权收盘价，与本月最新价一起平均；Tushare日线/因子须齐全，按新浪实时昨收锚定当前价格坐标，缺日历、数据或新鲜行情时不触发。本月不另计已发生的日收盘；原五周线和39.44元规则不变。

2026-11-17盘中新增顺钠股份（000533.SZ）涨停炸板提醒：`shunna-board-break-20261117`，仅11月17日一个开放日有效，18日起停用。沿用每3分钟新浪行情和钉钉；日内最高价触及按当日昨收和板型计算的涨停价、且最新价严格低于该价时提醒，持续炸板去重，观察到回封后再炸可重推。缺失、陈旧或矛盾行情不告警；其他监控、调度不变。

2026-11-15 提前下线汇顶科技（603160.SH）突破60.90元、昭衍新药（603127.SH）跌破动态前复权MA5、钧达股份（002865.SZ）突破42.15元三条盘中规则。上述规则退出默认监控及真实测试入口，不再为这些规则抓取行情或推送；历史定义、原有效期和正式账本保留，其他规则及每3分钟调度不变。

2026-11-12收盘后新增恒玄科技（688608.SH）触及或跌破动态前复权MA20：`bestechnic-touch-ma20-20261113-16`，仅11月13日和16日两个开放日有效，11月17日起停用。以前19个开放日的Tushare日线和复权因子、按新浪昨收锚定，加当日最新价计算；到达或低于均线（含等于）才提醒。沿用盘中每3分钟及钉钉，首次已命中可提醒，持续去重，回到线上后再触及可重推；缺失或陈旧行情不生成新告警。其他监控和调度不变。

2026-11-12开盘前新增科创50（000688.SH）跌破动态20日均线：`star50-below-ma20-20261112-1209`，11月12日至12月9日首尾包含，共20个开放日，12月10日起停用。前19个开放日的Tushare指数原始收盘点位加新浪当日最新点位求平均，不做股票复权；严格低于才提醒，等于不触发。沿用盘中每3分钟检查和钉钉，当日首次已在线下可提醒、持续去重、恢复后再跌破可重推；历史、日历或新鲜行情缺失不生成新告警。既有科创50动态5日均线规则不变，两条规则独立判断。

2026-11-11新增日出东方（603366.SH）涨停炸板提醒：`richu-board-break-20261111-12`，11月11日、12日两个开放日有效，13日起停用。沿用每3分钟新浪行情与钉钉；按当日昨收和板型计算涨停价，日内最高价等于涨停价且最新价严格低于才提醒。无需采样正好看到涨停，持续炸板去重，观察到回封后再炸可重推；收盘快照可首次识别，不重复确认；缺失、陈旧或不一致行情不生成新告警。其他规则、调度不变。

2026-11-10收盘后新增昭衍新药A股（603127.SH）严格跌破动态前复权MA5：`joinn-below-ma5-20261111-17`，11月11～17日含首尾5个开放日（11、12、13、16、17日），11月18日起停用。用前4个开放日Tushare日线与复权因子、按新浪昨收锚定，再加当日最新价计算；严格低于才提醒，等于不触发。每3分钟检查，首次新鲜行情已在线下可提醒、持续去重、恢复后再跌破可重推；缺数据不生成新告警。沿用钉钉与三账本，不改其他规则或调度，不发送真实测试消息。

2026-11-10收盘后新增登康口腔（001328.SZ）触及或跌破动态前复权MA20：`dengkang-touch-ma20-20261111-24`，11月11～24日含首尾10个开放日，11月25日起停用。用前19个开放日Tushare日线及复权因子、按新浪昨收锚定，再加当日最新价计算；股价到达或低于均线时提醒（含等于，不设附近带）。每3分钟检查，首次已命中提醒、持续去重、回到线上后再触发可重推；缺历史、日历或新鲜行情不告警。沿用钉钉与三账本，不改其他规则或调度，不发送真实测试消息。

2026-11-10追加创业板指（399006.SZ）跌破动态5日均线：`chinext-below-ma5-20261110-16`，11月10～16日含首尾5个开放日（10、11、12、13、16日），11月17日起停用。沿用科创50动态MA5口径：前4个开放日Tushare指数原始收盘点位加新浪当日最新点位除以5，不做股票复权；严格低于才提醒，等于不触发。每3分钟检查，首次新鲜行情已在线下提醒，持续命中去重、恢复后再跌破可重推，缺数据不告警。其他规则及调度不变，保留三账本，不发送真实测试消息。

2026-11-10盘中规则调整（优先于此前瑞芯微有效期说明）：瑞芯微603893.SH的`rockchip-below-209-47-20261109-13`已移出默认监控及真实测试选择，历史定义和账本保留；顺灏股份10.41元规则不变。新增科创50（000688.SH）`star50-below-ma5-20261110-1207`，2026-11-10～12-07含首尾20个开放日，12月8日起停用。新浪最新点位严格低于动态MA5时提醒，MA5=(Tushare前4个开放日指数原始收盘点位之和+当日最新点位)/5，不复权，等于不触发。复用盘中每3分钟、每日首次已在线下提醒、持续去重、恢复后再跌破可重推及钉钉；缺日历、历史或新鲜行情不告警。现有15/30分钟指数成交额监控不变，切换保留三份状态账本，不发送真实测试消息。

2026-11-08追加顺灏股份（002565.SZ）严格突破10.41元监控：`shunhao-breakout-10-41-20261109-13`，2026-11-09～11-13首尾包含，共5个开放交易日，11月14日起停用。新浪实时价格严格>10.41元，等于不触发；盘中每3分钟、每个交易日首次已在线上提醒、持续命中去重、回落至相等或线下后再突破可重推。与瑞芯微209.47元跌破规则独立，不改通用服务、行情源、调度或其他规则；沿用日历/新鲜度/到期pending保护，保留三账本历史和SHA，不写业务库/池/计划、不发送真实测试消息。

2026-11-08新增瑞芯微603893.SH严格跌破209.47元规则`rockchip-below-209-47-20261109-13`，下一开放日起2026-11-09～11-13（含首尾5个交易日）有效，11月14日起停用。新浪实时、等于不触发、当日首次已在线下提醒、持续命中去重、恢复后再跌破可重推；独立规则身份，不覆盖已过期的203.90/219.02元历史规则。复用现有日历/新鲜度/到期pending守卫和钉钉，不改服务、来源或调度；切换前后核对三份状态SHA，不发真实测试消息。

长春燃气均线附近监控：`changchun-gas-near-ma20-20260914-22`，新浪实时 `600333.SH` 价格进入动态前复权 MA20 的 ±1% 区间（含边界）时提醒。MA20=(前19个已收盘开放日的前复权收盘价之和+当日最新价)/20，历史数据按实时昨收锚定到当前价格坐标；同日缓存复用历史、每次最新价更新均线，样本日期或昨收锚变化重新取数，日历/日线/因子/实时行情缺证据 fail-closed。有效期为 2026-09-14～09-22 的7个交易日（14、15、16、17、18、21、22日），盘中每3分钟检查；首次已在区间内提醒、持续在区间内去重、离开后再次进入提醒，9月23日起停止此规则。复用现有 pending/sent 状态与钉钉，不写持仓、关注池或计划层。

长春燃气 MA5 重新站上监控：`changchun-gas-reclaim-ma5-20260914-22`，与上述 MA20 规则独立并存；动态前复权 MA5=(前4个已收盘开放日收盘价之和+当日最新价)/5，沿用相同复权锚与缺源守卫。仅同日观测从价格≤MA5转为价格>MA5时推钉钉，相等不触发；每天首次有效采样只建基线，已在线上或隔夜跳空站上不补报，持续在线上去重，回落至不高于均线后再上穿可重推。有效期2026-09-14～09-22（7个交易日），沿用盘中每3分钟检查，9月23日起停止。

福龙马临时突破监控：`fulongma-breakout-14-36-20260916-24`，新浪实时 `603686.SH >14.36元`（严格大于，等于不触发）；有效期2026-09-16～09-24首尾包含，共7个开放交易日（16、17、18、21、22、23、24日），9月25日起停止。沿用盘中每3分钟、首次已突破提醒、同日持续命中去重、回落至阈值或下方后再次突破提醒；复用原有日历/新鲜度守卫与钉钉，其他监控不变。 2026-09-16将阈值从14.15调整为14.36，使用新规则身份避免继承旧命中状态；旧规则退出默认监控，原有效期不延期。

2026-09-16：有研硅（688432.SH）旧46.14元监控已按用户要求下线，`youyan-silicon-breakout-46-14-20260916-30` 从 `DEFAULT_RULES` 移除，不再为该规则取数、告警或提供 `e2e-test` 选择。历史规则定义与状态仅供审计，监控能力与其他规则保留。

欣旺达7个交易日临时监控：`sunwoda-breakout-19-94-20260917-28`，新浪实时 `300207.SZ >19.94元`，严格大于、等于不触发。有效期2026-09-17～09-28首尾包含，共7个开放交易日（17、18、21、22、23、24、28日），周末与中秋休市不计入，9月29日起停止该规则取数与推送。沿用盘中每3分钟、首次已突破提醒、同日持续命中去重、回落至阈值或下方后再次突破提醒，复用日历/新鲜度守卫与钉钉；其他监控、历史状态不变，不写持仓、关注池或计划层。

双星新材一个月临时监控：`shuangxing-materials-breakout-12-98-20260917-1016`，新浪实时 `002585.SZ >12.98元`，严格大于、等于不触发。用户于9月16日收盘后新增，按下一交易日9月17日起至2026年10月16日（首尾包含，30自然日）有效，10月17日起停止该规则取数与推送；交易日盘中每3分钟检查，首次已突破提醒、同日持续命中去重、回落至阈值或下方后再次突破提醒。复用日历/新鲜度门禁、pending/sent状态和钉钉，福龙马14.36与有研硅旧46.14元规则下线状态不变，不写持仓、关注池或计划层。

2026-09-17大金重工阈值替换：旧35.95元规则退出默认监控与真实测试入口，历史定义及状态仅供审计。新规则 `dajin-heavy-breakout-41-96-20260917-28` 监控新浪实时 `002487.SZ >41.96元`（严格大于，等于不触发），使用独立规则标识避免继承旧命中状态。有效期重新设为2026-09-17～09-28首尾包含的7个交易日（17、18、21、22、23、24、28日），周末及中秋休市不计入，9月29日起停止此规则取数与推送。沿用盘中每3分钟、首次已突破提醒、同日持续命中去重、回落至阈值或下方后再次突破提醒；其他监控不变。

飞龙股份10个交易日临时监控：`feilong-breakout-57-16-20260917-1008`，新浪实时 `002536.SZ >57.16元`（严格大于，等于不触发）。有效期2026-09-17～10-08首尾包含，共10个开放交易日（9月17、18、21、22、23、24、28、29、30日和10月8日），周末、中秋及国庆休市不计入，10月9日起停止该规则取数与推送。沿用盘中每3分钟、首次已突破提醒、同日持续命中去重、回落至阈值或下方后再次突破提醒，复用日历/新鲜度守卫与钉钉；其他监控及历史状态不变。

飞龙股份3个交易日均线上穿监控：`feilong-reclaim-ma5-20260921-23`，新浪实时 `002536.SZ` 从不高于动态前复权MA5变为严格高于时提醒，等于不触发；MA5=(前4个已收盘开放日的前复权收盘价之和+当日最新价)/5，Tushare日线及复权因子按实时昨收锚定当前价格坐标。有效期2026-09-21～09-23首尾包含，共3个交易日，9月24日起停止该均线规则的历史取数与推送。每日首次有效采样只建基线，已在线上或隔夜跳空不补报；持续在线上去重，回落至不高于均线后再次上穿可重推。原57.16元突破监控继续独立运行至10月8日，同股行情复用；沿用盘中每3分钟、日历/新鲜度/历史覆盖守卫及钉钉，缺证据不建基线、不发提醒，不改历史状态和其他监控。

2026-09-23：科翔股份（300903.SZ）108.30元监控已按用户要求提前下线，`kexiang-below-108-30-20260922-1008` 从 `DEFAULT_RULES` 移除，不再为该规则取数、告警或提供真实 `e2e-test` 选择。原有效期9月22日至10月8日仅作历史审计，规则定义与历史状态保留，不再表示启用；监控能力、每3分钟调度及其他标的保持不变。

中材科技3个交易日临时监控：`zhongcai-tech-below-59-00-20260924-29`，新浪实时 `002080.SZ <59.00元`（严格小于，等于不触发）。9月24日开盘前新增，有效期2026-09-24～09-29首尾包含，覆盖9月24、28、29日三个开放日，中秋及周末休市不计入；9月30日起停止该规则取数与推送。沿用盘中每3分钟、首次已跌破提醒、同日持续命中去重、回升至阈值或上方后再次跌破提醒，复用日历/新鲜度守卫与钉钉；科翔股份保持下线，其他监控及历史状态不变。

气派科技7个交易日临时监控：`chipower-reach-37-11-20260929-1014`，新浪实时 `688216.SH <=37.11元`（等于也触发）。9月29日开盘前新增，有效期2026-09-29～10-14首尾包含，覆盖9月29、30日和10月8、9、12、13、14日七个开放日，国庆及周末休市不计入；10月15日起停止该规则取数与推送。沿用盘中每3分钟、首次已到线或线下提醒、同日持续命中去重、回升至严格高于37.11元后再次跌至该价或以下提醒，复用日历/新鲜度守卫与钉钉；其他规则与历史状态不变。

瑞芯微3个交易日临时监控：`rockchip-below-203-90-20260929-1008` 与 `rockchip-above-219-02-20260929-1008`，新浪实时 `603893.SH <203.90元` 或 `>219.02元`（两条独立规则，严格比较，等于不触发）。9月29日开盘前新增，有效期2026-09-29～10-08首尾包含，覆盖9月29、30日和10月8日三个开放日，国庆休市不计入；10月9日起停止该规则取数与推送。沿用盘中每3分钟、首次已命中提醒、同日持续命中去重、退出各自命中区间后再次进入提醒，复用日历/新鲜度守卫与钉钉；气派科技等其他规则及历史状态不变。

先导基电3个交易日临时监控：`xiandao-breakout-49-72-20260929-1008`，新浪实时 `600641.SH >49.72元`（严格大于，等于不触发）。9月29日盘中新增，启用后开始观察，不追补此前行情；有效期2026-09-29～10-08首尾包含，覆盖9月29、30日和10月8日三个开放日，国庆休市不计入；10月9日起停止该规则取数与推送。沿用盘中每3分钟、首次已突破提醒、同日持续命中去重、回落至阈值或以下后再次突破提醒，复用日历/新鲜度守卫与钉钉；瑞芯微等其他规则与历史状态不变。

圣邦股份10个交易日临时监控：`sgmicro-breakout-103-41-20261009-22`，新浪实时 `300661.SZ >103.41元`（严格大于，等于不触发）。10月8日收盘后新增，从下一开放日10月9日起计满10天；有效期2026-10-09～10-22首尾包含，覆盖10月9、12、13、14、15、16、19、20、21、22日，周末不计入；10月23日起停止该规则取数与推送。沿用盘中每3分钟、首次已突破提醒、同日持续命中去重、回落至阈值或以下后再次突破提醒，复用日历/新鲜度守卫与钉钉；其他规则与历史状态不变。

指数压力位7个交易日监控（2026-10-12盘前按用户截图新增）：新浪实时上证指数 `000001.SH >3870点` / `>3930点` 两档独立提醒、创业板指 `399006.SZ >3140点`、科创200 `000699.SH >1400点`、中证1000 `000852.SH >7340点`，全部严格大于，等于不触发。规则分别为 `sse-composite-breakout-3870-20261012-20`、`sse-composite-breakout-3930-20261012-20`、`chinext-breakout-3140-20261012-20`、`star200-breakout-1400-20261012-20`、`csi1000-breakout-7340-20261012-20`；有效期2026-10-12～10-20首尾包含，覆盖10月12、13、14、15、16、19、20日，周末不计入，10月21日起停止这五条规则取数与推送。沿用盘中每3分钟、首次新鲜行情已突破提醒、同日持续命中去重、回落至压力位或以下后再次突破提醒；同一上证行情复用，不改变既有3955点站上规则。截图仅提供用户指定阈值，不据此预测价格或发送推广信息。

方盛制药延长7个交易日（2026-10-12新增）：原 `fangsheng-reach-11-11-20260921-1012` 与历史状态保持，10月12日仍按原规则执行；新增接续规则 `fangsheng-reach-11-11-20261013-21`，新浪实时 `603998.SH >=11.11元`（保持达到或高于，等于也触发）。新增有效期2026-10-13～10-21首尾包含，覆盖10月13、14、15、16、19、20、21日，10月22日起停止该标的当前两条规则取数与推送；新旧窗口无重叠、无空档，沿用盘中每3分钟、首次命中提醒、同日去重与回落后再达标提醒；不重置今天去重记录、不更改旧定义或历史账本，其他规则不变。

伊利股份跌破27.31元（2026-10-13新增）：默认规则 `yili-below-27-31-20261013-26`，新浪实时 `600887.SH <27.31元`，严格跌破、等于不触发；有效期2026-10-13～10-26首尾包含，覆盖10月13、14、15、16、19、20、21、22、23、26日共10个交易日，周末不计，10月27日起停止该规则取数与推送。沿用盘中每3分钟、首次已跌破提醒、同日持续命中去重，恢复到27.31元或以上后再次跌破可重推；正式状态与历史账本不重置，其他规则不变。

旋极信息与有研新材3个交易日监控（2026-10-14盘前新增）：默认规则 `xuanji-breakout-3-76-20261014-16` 监控新浪实时旋极信息 `300324.SZ >3.76元`；`grinm-materials-below-42-40-20261014-16` 监控有研新材 `600206.SH <42.40元`，分别为严格突破/跌破，等于各自阈值不触发。有效期2026-10-14～10-16首尾包含，覆盖10月14、15、16日共3个开放交易日，10月17日起停止两条规则取数与推送。沿用盘中每3分钟与钉钉，首次新鲜行情已命中提醒、同日持续命中去重，恢复至各自未命中区间后再命中可重推；两条独立状态，同批行情复用，缺日历或陈旧行情不误报，正式状态、历史账本及其他规则不变。有研新材600206与有研硅688432是不同标的，不恢复已退役规则。

2026-10-14气派科技（688216.SH）37.11元监控按用户要求下线：`chipower-reach-37-11-20260929-1014` 从 `DEFAULT_RULES` 与真实 `e2e-test` 选择中移除，不再为该规则取数或推送。原定义、9月29日至10月14日的历史窗口及状态保留供审计，不再表示当前启用；不得重置正式账本。发布前检查两份状态的 pending 安全性，旧规则待发送事件不得随其他监控误推；其他监控和每3分钟检查能力保留。

襄阳轴承7个交易日突破监控（2026-10-14盘前新增）：默认规则 `xiangyang-bearing-breakout-11-97-20261014-22`，新浪实时 `000678.SZ >11.97元`，严格突破、等于不触发。有效期2026-10-14～10-22首尾包含，覆盖10月14、15、16、19、20、21、22日共7个开放交易日，周末不计，10月23日起停止该规则取数与推送。沿用盘中每3分钟及钉钉，首次新鲜行情已突破提醒、同日持续命中去重、回落至阈值或以下后再次突破可重推；复用日历/新鲜度守卫、缺证据不误报，其他规则及正式状态、历史账本不变，气派科技保持下线。

2026-10-25伊利股份与方盛制药各延长10个交易日：伊利原 `yili-below-27-31-20261013-26` 保留至10月26日，新增 `yili-below-27-31-20261027-1109`，新浪实时 `600887.SH <27.31元`（等于不触发），追加窗口2026-10-27～11-09首尾包含，开放日为10月27、28、29、30日及11月2、3、4、5、6、9日，11月10日起停用。已到期方盛不追补10月22、23日空档，新增 `fangsheng-reach-11-11-20261026-1106` 从下一开放日10月26日恢复，新浪实时 `603998.SH >=11.11元`（等于触发），窗口2026-10-26～11-06首尾包含，开放日为10月26、27、28、29、30日及11月2、3、4、5、6日，11月7日起停用。两条各10个交易日、周末不计；各自新旧窗口不重叠，原定义与历史账本不改、不重置正式状态。沿用盘中每3分钟与钉钉，首次新鲜行情已命中提醒、同日持续命中去重、恢复后再命中可重推，缺日历或陈旧行情不误报；其他监控与退役状态不变。

2026-10-26新增云汉芯城5个交易日监控：`yunhan-below-105-49-20261026-30` 使用新浪实时 `301563.SZ <105.49元`，严格跌破，等于不触发；窗口2026-10-26～10-30首尾包含，覆盖10月26、27、28、29、30日，10月31日起不再为该规则取数或推送。沿用盘中每3分钟、首次新鲜行情已跌破提醒、同日持续跌破去重、恢复至监控线或以上后再跌破可重推、日历及行情新鲜度fail-closed守卫与钉钉；独立规则身份，原监控及历史账本不改、不重置正式状态，不发送真实测试消息。

2026-10-26收盘后新增科创50跌破1257点监控：独立规则 `star50-below-1257-20261027-1109` 使用新浪实时 `000688.SH <1257点`，严格低于、等于不触发。从下一开放日2026-10-27起计满10个交易日，至2026-11-09首尾包含，开放日为10月27、28、29、30日及11月2、3、4、5、6、9日；11月10日起停止该规则取数与推送。沿用盘中每3分钟与钉钉，首次新鲜行情已跌破提醒、同日持续命中去重、恢复到1257或以上后再跌破可重推；缺日历或陈旧行情fail-closed。历史科创50的1572/1582/1700规则不恢复，不继承旧命中与待发送状态，其他监控及正式历史账本不改、不重置；不发送真实测试消息。

2026-10-30盘前新增中证2000跌破2585.35点监控：`csi2000-below-2585-35-20261030-1109` 使用 `932000.CSI <2585.35点`，严格小于，等于不触发；有效期2026-10-30～11-09首尾包含，共7个开放日（10月30日及11月2、3、4、5、6、9日），11月10日起停止该规则取数与推送。新增 `EastmoneyProvider` 经 `setup_providers` 注册为 `eastmoney`，沿用既有 `providers.eastmoney.enabled/priority`（缺省启用、类默认优先级5）；仅接受显式注册的 `932000.CSI`，请求东方财富HTTPS `api/qt/stock/get` 的 `secid=2.932000`、`fltt=2`，不使用ETF或其他指数代理。代码与名称严格核验，点位不二次缩放，量由手转股、额为元，`f86`行情时间戳转换为上海时区，绝不以抓取时间代替；请求8秒超时、最多2次，使用不继承环境代理的独立会话。缺身份/量价/时间、非有限数、过期或未来行情均fail-closed，不把失败报成未触发。沿用每3分钟、首次已跌破提醒、持续命中去重、恢复后再跌破可重推、pending/sent及钉钉；不改变新浪股票源优先顺序，不重置两份正式账本，不发送真实测试消息。数据源解析、生产注册及规则/服务集成测试分别见 `test_eastmoney_provider.py`、`test_intraday_monitor_csi2000.py`。

有研硅7个交易日新阈值监控：`youyan-silicon-breakout-57-96-20260922-1008`，新浪实时 `688432.SH >57.96元`（严格大于，等于不触发）。9月21日收盘后新增，从下一交易日起计满7天：有效期2026-09-22～10-08首尾包含（9月22、23、24、28、29、30日和10月8日），周末、中秋及国庆休市不计入，10月9日起停止该规则取数与推送。沿用盘中每3分钟、首次已突破提醒、同日持续命中去重、回落至阈值或下方后再次突破提醒，复用日历/新鲜度守卫与钉钉；旧46.14元规则仍不在默认监控或真实E2E选择中，历史定义与状态保留，其他监控不变。

南华生物单日断板监控：`nanhua-bio-board-break-20260923`，新浪实时 `000504.SZ`，仅2026-09-23一个交易日有效，9月24日起停止该规则取数与推送。复用 `threshold_mode=daily_up_limit`：依据实时昨收及证券板型计算当日涨停价（分位四舍五入，不写死价位），最新价严格低于该线时提醒，等于不触发；首次未封板提醒，持续未封板去重，回封后再开板可重推。盘中仅标注“当前未封涨停，最终是否断板以收盘为准”；收盘仍未封板另发一次断板确认，必须取得不早于15:00的终态行情，可由既有15:01～15:05补采窗口完成。沿用盘中每3分钟、日历/新鲜度守卫及钉钉；昨收或终态行情缺失不误报，其他监控和历史状态不变，已下线的金健米业/红四方/京粮控股不恢复。

新增三条两周临时规则：好想你 `002582.SZ >11.24元`、品渥食品 `300892.SZ >25.89元`、良品铺子 `603719.SH >10.17元`，均在 2026-09-09～09-22（首尾包含，共14自然日）有效。新浪实时行情；三条均为严格突破，等于不触发、首次已命中提醒、同日持续命中去重、回落后重新突破提醒；9月23日起不再为对应规则取数或推送。沿用下面的独立 runtime 与双状态切换 guard，调度统一为180秒，不新增任务。

新增临时规则：美迪西 `688202.SH <87.65元`，2026-09-07～10-06（首尾包含，共30自然日）有效。新浪实时行情；等于不触发、首次已命中提醒、同日持续命中去重、恢复后重新跌破提醒；10月7日起不再为该规则取数或推送。沿用下面的独立 runtime、双状态切换 guard 与180秒调度，不新增任务。

2026-09-20方盛制药监控续期：旧规则 `fangsheng-reach-11-11-20260903-16` 已到期并退出默认监控与真实测试入口，历史定义和状态保留供审计。新规则 `fangsheng-reach-11-11-20260921-1012` 从下一交易日2026-09-21重新计满10个交易日，至2026-10-12（首尾包含；9月21、22、23、24、28、29、30日及10月8、9、12日），不追补9月17、18日。仍监控新浪实时 `603998.SH >=11.11元`，等于触发；首次已命中提醒、同日持续命中去重、回落线下再触达提醒。10月13日起停止该规则取数与推送；使用独立规则标识，不修改旧命中记录，沿用盘中每3分钟及现有钉钉、日历、新鲜度守卫，其他监控不变。

监控引擎、CLI、launchd 与状态机继续保留。长期生产规则包括：新浪实时 `000001.SH` 上证指数从 3955 点下方站上 3955 点（等于 3955 即命中）；同花顺官方 `realhead_v6` 实时 `883421.THS` 同花顺全A（沪深）相对昨收的单日涨跌幅严格 `<-4.00%`（等于不触发）。后者由同一回包的最新点位和昨收自行计算，要求 `updateTime` 为上海当天且不超过 10 分钟，布局漂移、昨收非法或行情陈旧均 fail-closed。当前临时生产规则包括：仅 2026-08-31 生效的 `300285.SZ` 国瓷材料严格跌破 67.22 元，以及 2026-08-31～09-02 生效的 `688361.SH` 中科飞测严格跌破前 5 个已收盘交易日的前复权 MA5；两者等于阈值均不触发、首次已在阈值下方会推送、持续命中去重，恢复后再次跌破可重推。MA5 样本由生产 SQLite 只读交易日历锁定，日线和复权因子必须逐日完整对齐，并用实时 `pre_close` 锚到当日盘口价格坐标；日历、行情、因子、实时前收盘或样本不足均 fail-closed，不推伪信号。历史科创50/凯莱英临时规则保留审计，金健米业、红四方、京粮控股及旧科创50跌破/收复规则保持下线；新规则均使用独立 rule id，不继承旧状态。

```bash
RUNTIME_ROOT=/Users/alyx/tradeSystem/.worktrees/intraday-monitor-runtime
REVIEWED_COMMIT=<REVIEWED_COMMIT>
set -euo pipefail

# 停任务前先验证 commit 存在，并确认既有 runtime 没有代码改动。
git -C /Users/alyx/tradeSystem rev-parse --verify "$REVIEWED_COMMIT^{commit}" >/dev/null
if [ -e "$RUNTIME_ROOT/.git" ]; then
  test -z "$(git -C "$RUNTIME_ROOT" status --porcelain --untracked-files=no)"
fi
# 切换前必须确认目标提交认识所有未送达事件。旧 runtime 尚无 guard 时仅允许
# pending 为空；一旦部署本版本，后续回滚也会被同一检查机械阻断，避免旧代码
# 把新规则发送失败的 pending 当成退役事件永久丢弃。
STATE_PATH=/Users/alyx/tradeSystem/data/runs/intraday-monitor/state.json
MARKET_SCAN_STATE_PATH=/Users/alyx/tradeSystem/data/runs/intraday-monitor/market-scan-state.json
INDEX_VOLUME_STATE_PATH=/Users/alyx/tradeSystem/data/runs/intraday-monitor/index-volume-state.json
# 停任务后再读pending，避免核验完成至切换之间新写入事件；失败时恢复任务。
MONITOR_PLIST="$HOME/Library/LaunchAgents/com.alyx.tradesystem.intraday-monitor.plist"
if launchctl print "gui/$(id -u)/com.alyx.tradesystem.intraday-monitor" >/dev/null 2>&1; then
  launchctl bootout "gui/$(id -u)" "$MONITOR_PLIST"
  trap 'launchctl bootstrap "gui/$(id -u)" "$MONITOR_PLIST"' EXIT
fi
TRANSITION_GUARD="$RUNTIME_ROOT/deploy/launchd/intraday_monitor_transition_guard.py"
if [ -f "$TRANSITION_GUARD" ]; then
  # 分三次调用，兼容首次升级前只接受单个 --state-path 的旧 guard；新 guard
  # 同样支持。不得合成一次重复参数调用，否则旧 argparse 只保留最后一路。
  /usr/bin/python3 "$TRANSITION_GUARD" \
    --repo /Users/alyx/tradeSystem \
    --target-commit "$REVIEWED_COMMIT" \
    --state-path "$STATE_PATH"
  /usr/bin/python3 "$TRANSITION_GUARD" \
    --repo /Users/alyx/tradeSystem \
    --target-commit "$REVIEWED_COMMIT" \
    --state-path "$MARKET_SCAN_STATE_PATH"
  /usr/bin/python3 "$TRANSITION_GUARD" \
    --repo /Users/alyx/tradeSystem \
    --target-commit "$REVIEWED_COMMIT" \
    --state-path "$INDEX_VOLUME_STATE_PATH"
else
  /usr/bin/python3 -c 'import json, pathlib, sys; ps=[pathlib.Path(x) for x in sys.argv[1:]]; bad=[str(p) for p in ps if p.exists() and (json.loads(p.read_text()).get("pending_events") or [])]; assert not bad, f"旧 runtime 无切换 guard，pending 非空，禁止切换: {bad}"' "$STATE_PATH" "$MARKET_SCAN_STATE_PATH" "$INDEX_VOLUME_STATE_PATH"
fi
trap - EXIT # 仅guard阶段失败可恢复原任务；切换后失败须保持停机，禁止启动未验收版本。
if [ -e "$RUNTIME_ROOT/.git" ]; then
  git -C "$RUNTIME_ROOT" switch --detach "$REVIEWED_COMMIT"
else
  git worktree add --detach "$RUNTIME_ROOT" "$REVIEWED_COMMIT"
  ln -s /Users/alyx/tradeSystem/data "$RUNTIME_ROOT/data"
fi
test "$(git -C "$RUNTIME_ROOT" rev-parse HEAD)" = "$REVIEWED_COMMIT"
test -z "$(git -C "$RUNTIME_ROOT" status --porcelain --untracked-files=no)"
test "$(readlink "$RUNTIME_ROOT/data")" = /Users/alyx/tradeSystem/data

# 均线规则依赖 Tushare；复用主仓库既有凭据文件，不复制凭据或提交到 Git。
# 若 runtime 已有独立 .env，须先核对其 TUSHARE_TOKEN 配置，不覆盖。
if [ ! -e "$RUNTIME_ROOT/scripts/.env" ] && [ ! -L "$RUNTIME_ROOT/scripts/.env" ]; then
  test -f /Users/alyx/tradeSystem/scripts/.env
  ln -s /Users/alyx/tradeSystem/scripts/.env "$RUNTIME_ROOT/scripts/.env"
fi
test -r "$RUNTIME_ROOT/scripts/.env"

chmod +x "$RUNTIME_ROOT/deploy/launchd/intraday-monitor-runner.sh"
plutil -lint "$RUNTIME_ROOT/deploy/launchd/com.alyx.tradesystem.intraday-monitor.plist"
bash -n "$RUNTIME_ROOT/deploy/launchd/intraday-monitor-runner.sh"

cp "$RUNTIME_ROOT/deploy/launchd/com.alyx.tradesystem.intraday-monitor.plist" \
  ~/Library/LaunchAgents/
launchctl enable gui/$(id -u)/com.alyx.tradesystem.intraday-monitor
trap - EXIT
launchctl bootstrap gui/$(id -u) \
  ~/Library/LaunchAgents/com.alyx.tradesystem.intraday-monitor.plist
launchctl list | grep tradesystem.intraday-monitor

# 手工启动一次 tick；仅在盘中、开放交易日且行情新鲜时检查
launchctl kickstart -k gui/$(id -u)/com.alyx.tradesystem.intraday-monitor
tail -f /tmp/tradesystem-intraday-monitor.log
```

以上步骤使用 `set -euo pipefail`，任何验签、切换、lint 或加载失败都会立即停止，禁止带错继续。若失败发生在 `bootout` 之后，应先修复报错并从 `git switch --detach "$REVIEWED_COMMIT"` 继续完成加载；不得在未通过 HEAD、干净状态、data 链接、plist 与 shell 语法校验时恢复任务。

卸载：

```bash
launchctl unload ~/Library/LaunchAgents/com.alyx.tradesystem.intraday-monitor.plist
launchctl disable gui/$(id -u)/com.alyx.tradesystem.intraday-monitor
rm ~/Library/LaunchAgents/com.alyx.tradesystem.intraday-monitor.plist
```

模板固定把 `ProgramArguments` 指向 `.worktrees/intraday-monitor-runtime`。该目录必须是从已审查 commit 创建的 detached worktree，并把生产 `data/` 目录链接进去，以复用只读交易日历和正式 pending/sent 状态。runner 会从自身文件位置推导代码根目录，不能把模板改回仍含未提交代码的主工作区。`launchctl enable` 用于清除 macOS 持久化的 disabled 覆盖，仅执行 `load` 不足以证明任务已启用。

`data/runs/intraday-monitor/state.json`用于价格，`market-scan-state.json`用于横截面；这两类发送失败沿用同日重试/跨日过期。第三份 `index-volume-state.json` 用于四指数5/15分钟较上一交易日同窗增加≥50%的长期监控（2026-11-30收紧门槛），独立报告先落盘再pending；仅在当前完成窗口后1～5分钟内重试，过期不补发。再次切换门槛须在北京时间15:06起停任务，核对三份账本待发项均为空，再用新版本transition guard逐个检查三份状态，目标提交必须认识全部pending；上面首次升级若旧guard尚无第三类能力，仅允许其pending为空。切换前后核对三份SHA256（不存在则保持不存在），不能删状态绕过守卫。见[详细口径](../../docs/index-volume-monitor.md)。全链路不写SQLite、持仓、关注池或计划层。**Mac休眠时launchd不执行**，需要覆盖整个交易时段须配置盘中唤醒或迁VPS。

注册新的生产规则并经用户授权做真实链路验收时，只在交易时段执行一次：

```bash
python3 scripts/main.py intraday-monitor e2e-test --rule-id RULE_ID \
  --input-by USER --confirm-real-push --json
```

该命令只在用户明确授权后执行，并要求一次性显式参数 `--confirm-real-push`；缺少确认时在初始化行情源前返回 `authorization_required`，不会访问日历、行情或钉钉。授权后使用当日新鲜真实行情和仅本次测试线发送醒目标注“测试”的钉钉消息，且不读写正式状态。只有退出码为 0、`status=complete` 且 `pushed=true` 才能视为真实链路验收成功。

## 全市场盘中半小时扫描

0812 随原时钟运行，无需额外安装或重载。与 0811 共用闭合时点，独立进程并行核对，保留半小时扫描的退出码和原有通知。只查 `scripts/project-python -B scripts/tools/course_0812.py --status --json`、本地 `data/reports/course-models/0812/live/` 和原日志中 `[course-0812]` 行。定时身份为 `launchd`，禁止手工调用定时分支或补发。

09:30 与 13:00 保存基线；10:00、10:30、11:00、11:30、13:30、14:00、14:30、15:00 用两点全市场实时快照生成最近半小时摘要并推钉钉。任务只认本地只读交易日历中的开放日；股票清单少于 4000、实时覆盖低于 95% 或行情陈旧时 fail-closed。缺少上一槽位时只发当前快照并明确标 `partial / 最近半小时未计算`。

```bash
chmod +x deploy/launchd/intraday-summary-runner.sh
plutil -lint deploy/launchd/com.alyx.tradesystem.intraday-summary.plist
bash -n deploy/launchd/intraday-summary-runner.sh

cp deploy/launchd/com.alyx.tradesystem.intraday-summary.plist \
  ~/Library/LaunchAgents/
launchctl load ~/Library/LaunchAgents/com.alyx.tradesystem.intraday-summary.plist
launchctl list | grep tradesystem.intraday-summary
tail -f /tmp/tradesystem-intraday-summary.log
```

滚动状态/outbox 为 `data/runs/intraday-summary/state.json`，报告为 `data/reports/intraday-summary/YYYY-MM-DD/HHMM.md/.html`。钉钉失败会在同槽位 5 分钟窗口内重试；成功后同槽位不重复抓取或推送。Mac 休眠或错过 5 分钟窗口时不补发陈旧摘要。 本地 HTML 展开完整明细，钉钉精简版附个股波动榜。HTML 报告依赖 `scripts/requirements.txt` 中的 Markdown 包。

## 断板反包盘后扫描（工作日 21:20）

昨日连板≥2 只当日断板（≤6%未跌停，10cm主板剔ST）→ 八维度加权打分（主线/增减持/定增/公告/业绩/近10日涨幅/MACD，全 [判断] 附依据明细）+ LLM 两两 PK 循环赛（`--no-llm` 关）→ 双排序观察清单 MD 落盘 `data/reports/board-break/` + 推钉钉。
runner source `scripts/.env`(TUSHARE_TOKEN) + `~/.config/tradeSystem.env`(钉钉/ANTIGRAVITY)；非交易日任务内自动跳过（不落盘、不推送）；核心源失败（`source_failed`）不产出正常候选清单，落失败报告 + 推告警 + 非零退出。

```bash
# 1. 包装脚本可执行
chmod +x deploy/launchd/board-break-runner.sh

# 2. 复制 plist
cp deploy/launchd/com.alyx.tradesystem.board-break.plist ~/Library/LaunchAgents/

# 3. 加载
launchctl load ~/Library/LaunchAgents/com.alyx.tradesystem.board-break.plist

# 4. 验证
launchctl list | grep tradesystem.board-break

# 5. 真触发立即测试（非交易日仅验 launchd 链路 + 凭据注入，无候选则跳过不推送）
rm -f /tmp/tradesystem-board-break.log
launchctl start com.alyx.tradesystem.board-break
tail -f /tmp/tradesystem-board-break.log   # 看 [env] 三凭据 =set + 运行结果
```

卸载：

```bash
launchctl unload ~/Library/LaunchAgents/com.alyx.tradesystem.board-break.plist
rm ~/Library/LaunchAgents/com.alyx.tradesystem.board-break.plist
```

**时段**：21:20 在 sector-correlation(21:15) 与 trend-leader(21:30) 之间，主线板块归属取 `daily_volume_concentration` 当日快照，无冲突。断板反包是盘后只读观察清单（非交易决策），错过可接受，不配 pmset 唤醒。**调度唯一入口=per-task launchd**，不进 `main.py schedule`/APScheduler。

## 月线派生事实回补（仅手工，不挂 launchd）

`monthly-pattern facts-backfill` 是针对历史月线事实缺口的审计修复入口，不是日常定时任务。必须先运行 `--dry-run`，核对严格只读真实库所生成的内存逐项收据、未决计数和 `receipt_hash`；只有用户确认该批收据后，才可在不带 `--dry-run` 的命令中显式传入相同 `--expect-receipt-hash`。真实执行会重新拉取并重算，哈希绑定 raw/manifest/既有派生事实水位，`certified_no_trade` 还绑定全市场月线与历史宇宙的完整排序行摘要；事实水位、未决项、截断或 A 股分类守恒任一不一致即不写派生事实。确认后只在 `BEGIN IMMEDIATE` 同一事务内运行派生两表专用 schema ensure，并按 SQL 指纹验证表、索引和防改触发器，禁止调用全库 migrate；DDL、运行收据与事实行共同提交或回滚。`monitor_preview` 仅作信息性预览，不属于事实写入确认哈希。

该入口只允许写 `monthly_pattern_derived_month_facts` 和追加式 `monthly_pattern_derived_fact_runs`，不覆盖原始月线五表、不修改观察池/关注池/计划层、不推送。A 股选股宇宙中的缺口才进入回补；沪深 B 股代码 `200/201/900` 单列审计，不当作 A 股缺口。日线 `vol=手`、`amount=千元` 统一换算为月线 `股`、`元` 后才允许交叉验签。`certified_no_trade` 是“在册但整月两层行情均无成交记录”的证据，不得转换为平盘月 K。由于其运行依赖人工确认且可能耗时数分钟，禁止配置 launchd、APScheduler 或其他自动重试。

## 盘前与收尾检查

按[本机检查口径](../../docs/operations-health.md#盘前与收尾检查)安装。只有工作日 08:45 新增 `com.alyx.tradesystem.system-preflight.plist`。使用同目录 `system-preflight-runner.sh`，登录用户与上海时区核对通过才运行。确认脚本可执行、模板通过 `plutil -lint` 后，将 plist 复制到登录用户 LaunchAgents，首次使用 `launchctl bootstrap`，核对加载入口、五个时点和 `/tmp/tradesystem-system-preflight.log`。不使用开机补跑。停用时只卸载此标签并移出其配置。

23:20 复用 `no-new-low-runner.sh` 原末尾，月报之后独立调用 `scripts/tools/system_health.py --phase close`，单独限时 90 秒。保留原任务身份、无参数、信号中止和日期限制。原扫描、成绩单、投递、月报与系统检查的结果相互独立。仅替换同路径脚本，无需重载或启动原扫描。回滚时先撤回新增调用，再撤回依赖。日志沿用 `/tmp/tradesystem-no-new-low.log`。实际触发以对应日期的正式检查页和回执为准。

## 七天横盘不创新低

### 定时任务本机月报

运行健康按所选日期列示异常。独立 Bash 入口在匹配 launchd 身份时，按上海日把启动和实际退出写入 `data/runs/schedule/`。已有分时服务复用 `data/runs/report-slots/` 首末标记。盘中监控和午间同步保留原运行环境，只展示加载状态与计划。停机或记录缺失只能标未核验。汇总统一镜像、模型和钉钉适配器的计数，不记录提示词、消息、请求参数、凭据或持仓。正常退出不等于已发送，专用渠道仍以自身回执为准。

原服务 23:20 收尾完成计分和发送处理后，在清空凭据的独立进程中更新当月截至当日的 `data/reports/schedule-audit/YYYY-MM-DD.html`。保留初始服务、无参数、时窗和信号退出限制。月报单独限时 60 秒，结果不影响原扫描退出码，不新增时钟或通知。手工用 `scripts/project-python -B scripts/tools/schedule_audit.py --date YYYY-MM-DD --input-by USER --no-push` 只读预览，加 `--save` 仅保存本机 HTML。

按 SSE 已核实开放日核对课程、断板盘中、每日最票、形态试点、情绪、堆量、宽幅和标准成绩单。旧身份回执单列，缺收据、上线前和未接入时段均不得推断漏跑。当前登记范围按本项目已知的本机 plist 和活跃自动化名称识别，和历史触发分开。仅汇总已核验送达批次及形态试点可核算用量，未知费用、阅读量与其他渠道保留未核验。下游使用只计最近标准成绩单中的原始归档批次，排除历史复算。严格分组 T+1 按日统计，不合并重叠样本。

钉钉摘要显示命中数、机械排序前三只的名次和总振幅，并提示板块数据缺口。全量候选和前 12 只详见本地报告。

- `scripts/project-python scripts/main.py no-new-low daily` 按 `teacher_notes#548` 观察最近 8 根有效 K 线。后 7 根前复权最低价均不低于首根基准，允许相等，停牌日不计。总振幅 ≤12%、收盘相对锚点最大偏离 ≤8%、期末净漂移绝对值 ≤5%。核验日线与复权因子的唯一性、有效行、联结率和目标日宇宙覆盖，剔除 ST、退市及沪深 B 股。
- 全量合格名单按板块展示，板块内按代码查找。申万二级取当前成分快照，仅供展示，缺失或失败标 `partial` 或 `source_failed`。按总振幅、最大收盘偏离、期末净漂移绝对值、量比与 1 的距离从小到大排序，最后按当日成交额从大到小破平。全部相同则并列，代码只稳定展示顺序。单列机械排序前 12 只，不调用模型。
- 工作日 23:20 由独立 launchd 启动，不进 `schedule` 或 APScheduler。先原子写入 `data/reports/no-new-low/YYYY-MM-DD.md/.json/.html`，再发钉钉摘要。核心行情 `source_failed` 发告警并非零退出。`--no-push` 只落盘，`--dry-run` 只打印。扫描不写业务库、持仓、关注池、认知或计划，不给买卖建议。

2026-10-29 七天横盘不创新低故障修复：Tushare 镜像客户端固定向根地址按请求体接口名路由，兼容 SDK 1.4.25 追加接口路径的变化；HTTP/协议错误不得降成空表，初始化须返回有效目标日历。证券宇宙、日线和复权接口失败保留来源错误（隐藏上游账户链接），不再被 `rows:0` 覆盖；真实空结果仍接受原数量/覆盖硬门。手工补跑使用 `no-new-low daily --date YYYY-MM-DD --no-push --input-by USER`，定时入口请求者默认 `launchd`，报告记录 `input_by`。

模板 `com.alyx.tradesystem.no-new-low.plist` 调用 `no-new-low-runner.sh`，工作日23:20执行；日志 `/tmp/tradesystem-no-new-low.log`。

日历窗口按自然日核验完整性，行情与复权代码在数值过滤前独立查重。

2026-11-02平均股价临近26元监控：`avg-price-near-26-20261102-27` 使用通达信独立身份 `880003.TDX`，固定26元±1%（25.74～26.26元，含边界），不是均线或同花顺全A；有效期2026-11-02～11-27首尾包含，共20个开放日，11月28日起停用。沿用盘中每3分钟、首次已在区间内提醒、持续在区间内去重、离开后再进入可重推及钉钉。`TdxProvider.get_realtime_quotes` 仅接受该身份，显式请求 `get_index_bars(8,1,'880003',0,2)`，验证两根升序唯一、交易时段原始日期时间及有限正数OHLC；采用最新1分钟K线close而非逐笔价，pytdx已还原价格、不再缩放，不将分钟量额冒充当日累计量额，不伪造昨收或以抓取时间代替行情时间。保留原日/周线能力与有限节点fallback；服务仍严格执行当日/10分钟新鲜度与未来时间守卫，缺源为source_failed（其他来源正常时partial）、不产生该规则基线或告警，不把失败解释为未临近。不改现有其他规则与两份状态账本，不写业务库、持仓、关注池或计划，不发送真实测试消息；模拟测试不代表真实源或钉钉送达已验证。

平均股价发布审查补充：分钟节点验收与监控服务共享 `utils.realtime_quote` 的同一当日/10分钟/未来2分钟策略；陈旧或超前首节点必须关闭并继续尝试后续节点，全部失败不出快照。盘中单socket操作超时不超过1秒、节点尝试软预算5秒（已在途握手可能略跨预算，不是强制杀进程硬期限），日/周线原策略不变；统一入口先跑10:00即关闭的横截面扫描，避免新增慢源吞掉09:59补扫。原`guards`导出保持兼容；未取得真实分钟回包前，不猜测09:30/09:31或午休开盘标签并增加相邻分钟硬门，该契约风险与真实源/推送验收仍须如实说明。

2026-11-02收盘后新增安图生物（603658.SH）临近五周均线监控：`antu-bio-near-weekly-ma5-20261103-30`，有效期2026-11-03～11-30首尾包含，下一开放日起计满20个交易日，12月1日起停用。`threshold_mode=intraday_ma`扩展`threshold_period=week`（旧规则默认day不变）：动态五周均线=(前4个已完成交易周的前复权收盘价+本周最新价)/5，价格进入均线±1%（含边界）时推钉钉，盘中每3分钟，首次已在区间内提醒、持续在区间内去重、离开后再进入可重推。`weekly_history_dates`只读完整SSE日历按ISO周锁定周内最后开放日，节假日短周不写死周五、整周休市跳过、本周不冒充完成周；日线及因子从最早样本周起覆盖至严格上一开放日，100%日期对齐后统一前复权，并以实时昨收锚定当前价格坐标，不把周五价误当周中昨收。周末样本同周可缓存但跨日/跨周/昨收锚变化须重验，最新价每次刷新均线；日历/历史价/因子/实时行情缺失或陈旧均fail-closed，不用未复权或残缺样本硬算。仅新增该规则与通用周取样能力，保留其他规则、日均线语义和两份历史账本，不写业务库、持仓、关注池或计划，不发送真实测试消息。

2026-11-02收盘后新增通达信研究行业银行（881385.TDX）跌破五周均线监控：`bank-below-weekly-ma5-20261103-16`，下一开放日2026-11-03至11-16首尾包含，共10个交易日，11月17日起停用。盘中每3分钟检查，最新1分钟K线close严格低于动态五周均线时推钉钉，等于不触发；首次新鲜行情已在线下提醒、当日持续在线下去重、恢复后再跌破可重推；下一交易日首次新鲜行情仍在线下可再次提醒。均线=(前4个已完成ISO交易周最后开放日的指数收盘点位+本周最新分钟价)/5，复用完整SSE日历及跨日/周刷新；`threshold_history_mode=index`只取同一指数日线，不调用股票复权因子、不按昨收重缩放、不替换为同花顺881155、通达信880471或申万801780。旧规则默认stock_qfq不变，告警注明指数原始点位。TdxProvider白名单新增881385.TDX分钟及日线，支持与880003.TDX同批请求、单指数失败隔离；分钟保留原始行情时间、同日/10分钟/未来2分钟守卫，800根日线深度与完整目标区间校验，银行日线采用与分钟相同的5秒节点软预算和单socket最多1秒超时（在途操作非硬期限）。缺源/缺周末样本/陈旧行情fail-closed，不报未跌破或成功，不写业务库/持仓/关注池/计划，保留两份正式状态账本。真实只读取数与计算核对不代表盘中钉钉端到端送达验证。

2026-11-03收盘后新增泛亚微透（688386.SH）临近46.56元监控：`fanya-micro-near-46-56-20261104-10`，从下一开放日2026-11-04至11-10首尾包含，共5个交易日，11月11日起停用。沿用固定价格附近口径46.56元±1%（46.0944～47.0256元，含边界），不是均线，也不要求只从上方接近。新浪实时取数，盘中每3分钟检查、触发推钉钉；每个交易日首次新鲜行情已在区间内提醒，当日持续在区间内去重，离开后再进入可重推。复用现有当日/10分钟/未来2分钟新鲜度与只读交易日历守卫，缺源/陈旧不建立该规则基线、不伪装为未临近；失败pending同交易日重试，到期不补发。仅追加规则、导出、默认注册、CLI说明及隔离测试，不改通用服务、其他规则或调度，不写SQLite/持仓/关注池/计划，部署保留两份状态账本；只读真实行情核对不等于盘中钉钉端到端验证，不发送真实测试消息。

2026-11-04开盘前新增汇顶科技（603160.SH）突破60.90元监控：`goodix-breakout-60-90-20261104-17`，2026-11-04至11-17首尾包含，共10个交易日，11月18日起停用。新浪实时价格严格高于60.90元才触发，等于不触发；沿用盘中每3分钟检查和钉钉，每个交易日首次新鲜行情已在线上提醒，当日持续在线上去重，回落至线下或相等后再次突破可重推。复用现有只读交易日历、当日/10分钟/未来2分钟新鲜度门，缺源或陈旧不建立该规则基线、不伪装为未突破；失败pending同交易日重试、到期不补发。仅追加规则、导出、默认注册、CLI说明及隔离测试，不改通用服务/行情源/其他规则/调度，不写SQLite、持仓、关注池或计划；部署保留两份正式状态账本。真实证券身份核对不等于盘中钉钉送达验证，不发送真实测试消息。

2026-11-04收盘后监控调整（优先于此前泛亚有效期说明）：泛亚微透688386.SH的`fanya-micro-near-46-56-20261104-10`已移出DEFAULT_RULES，生产不再取数或触发该规则；保留历史常量/导出/显式隔离回归及正式历史状态，不重写账本，下线前守卫须确认没有该规则待发送事件；既有服务在下次有效检查会将已停用规则pending标过期、不补发。新增钧达股份A股002865.SZ的`junda-breakout-42-15-20261105-18`：严格>42.15元，2026-11-05～11-18含首尾共10个交易日、11月19日起停用。新增安图生物603658.SH的`antu-bio-breakout-39-44-20261105-1202`：严格>39.44元，2026-11-05～12-02含首尾共20个交易日、12月3日起停用；不替换或延长原动态五周均线附近规则，两规则独立身份/状态，同股合批取价。两条新价格规则均新浪实时、盘中每3分钟检查及钉钉；等于不触发，每个交易日首次已在线上提醒、当日持续在线上去重、回落至线下或相等后再突破可重推。复用现有完整交易日历、当日/10分钟/未来2分钟新鲜度及失败重试/到期保护，不改服务/行情源/调度/其它规则定义，不写SQLite/持仓/关注池/计划；部署保留两份正式状态账本，不发送真实测试消息。

2026-11-04收盘后追加春立医疗A股（688236.SH）突破14.04元监控：`chunli-medical-breakout-14-04-20261105-18`，从下一开放日2026-11-05至11-18首尾包含，共10个交易日，11月19日起停用。新浪实时价格严格>14.04元，等于不触发；沿用盘中每3分钟检查及钉钉，每个交易日首次新鲜行情已在线上提醒、当日持续在线上去重、回落至相等或线下后再突破可重推。复用既有只读交易日历、新鲜度、失败重试及到期保护，不改服务/行情源/调度、不发送真实测试消息。泛亚下线、钧达及安图新价格规则和安图原五周均线规则保持；其它规则定义、正式两份账本、SQLite、持仓、关注池和计划不改。参数化测试同表追加春立，覆盖10开放日、严格边界、缺源/陈旧、去重/重入、失败重试和过期待发取消；不以模拟测试冒充实盘送达。

### 策略成绩单收尾步骤

[策略成绩单](../../docs/backtest/scorecard.md)复用工作日 23:20 的 `com.alyx.tradesystem.no-new-low`。保留原 plist、原扫描参数、原推送策略和退出码。启动时固定服务标识和上海时间，只有原服务、无手工参数、23:20 至 23:59 启动且扫描未被信号中止，才会继续。手动补跑、系统休眠及错过时窗均不补发。

1. `scorecard_after_close.py` 只使用主项目 `/Users/alyx/tradeSystem` 的代码、解释器、数据与输出目录。要求主仓目录及入口归运行用户所有，不允许组或其他用户写入，不用软链接替换入口。版本指针和共享目录标记已停用。运行版本按本次归档指纹核对。仅离线计分进程清空继承环境，固定 `backtest scorecard --lookback 36 --input-by launchd --no-push --sync-signals --json`。先导入新增批次，再从[统一信号历史库](../../docs/backtest/signals.md)读回计分。核对 `signal_source=signals.sqlite3`、`signal_history` 回执与成绩 `score_id`。提交后更新首页。最长 600 秒，超时或取消回收独立进程组。休市跳过，跨日只核原事实日。
2. 日报由主项目 `scripts/automations/scorecard_dingtalk.py` 单独发送。仅显式启用时接收本轮标准 JSON，核验服务标识、同日时窗、请求者、SSE 日历、模型目录及归档摘要。计分返回 3 时仍需有有效的同日标准归档，按真实缺口汇报。无有效回执绝不取旧报告。计分 CLI、API、模拟组合和手工回放都不发送。
3. 启用需本机用户所有的空普通文件 `.runtime/backtest-scorecard.dingtalk`，权限建议 0600。沿用原任务的钉钉机器人环境变量。投递子进程只保留钉钉凭据和必需的运行环境，行情、模型令牌与代理不转交。停发时将文件改名为 `backtest-scorecard.dingtalk.disabled`，保留本地日更。无需更改或重载服务。
4. 核对 `/tmp/tradesystem-no-new-low.log` 中的 `scorecard`、`view_errors`、日期、覆盖和 `data/reports/backtest/scorecards/` 下的对应清单。按日排他创建 `data/reports/backtest/dingtalk/YYYY-MM-DD.json`，记录成绩 ID、正文摘要、时间与状态。`sent` 表示钉钉接口确认，`sending` 表示开始后尚未确认，`failed` 表示未获成功回执。重复运行不重发，送达不明先核查。`skipped`、`unconfigured` 等跳过原因查运行日志。原扫描返回值不代表摘要送达。

手工验证只运行主项目的收尾入口。用实际日期替换示例，不触发原扫描或钉钉。

```sh
scripts/project-python -I -B deploy/launchd/scorecard_after_close.py 2026-12-11 USER
```

## 低位换手再突破观察（工作日 20:45）

模板 `com.alyx.tradesystem.bottom-rebreak.plist` 调用 `bottom-rebreak-runner.sh`，运行
`python3 scripts/main.py bottom-rebreak daily`。它安排在 20:00 盘后任务之后运行，并依赖目标日 `daily_basic` / `adj_factor`；若事实尚未就绪则 `source_failed`、非零退出并告警，不把未完成扫描写成空池。全市场行情与证券宇宙两个全局硬源遇到瞬时失败各重试 1 次并记录次数。从命令起点计算的总预算为 10 分钟，超时保留已完成部分、标 `partial` 并非零退出，报告分别展示短名单数、逐票处理已返回数与行情/复权不可判项，避免无界占用 21:00 任务窗口。程序只读扫描，不写数据库、持仓池、关注池或计划层；
默认把 Markdown 报告落在 `data/reports/bottom-rebreak/` 并推送钉钉，`--no-push` 可只落本地报告。

首次安装或加载前须由用户确认；仓库仅提供模板，不自动复制到 `~/Library/LaunchAgents`。

确认后可按以下步骤安装与验证：

```bash
chmod +x deploy/launchd/bottom-rebreak-runner.sh
bash -n deploy/launchd/bottom-rebreak-runner.sh
plutil -lint deploy/launchd/com.alyx.tradesystem.bottom-rebreak.plist
cp deploy/launchd/com.alyx.tradesystem.bottom-rebreak.plist ~/Library/LaunchAgents/
launchctl load ~/Library/LaunchAgents/com.alyx.tradesystem.bottom-rebreak.plist
launchctl list | grep tradesystem.bottom-rebreak
launchctl start com.alyx.tradesystem.bottom-rebreak
tail -100 /tmp/tradesystem-bottom-rebreak.log
```

卸载：

```bash
launchctl unload ~/Library/LaunchAgents/com.alyx.tradesystem.bottom-rebreak.plist
rm ~/Library/LaunchAgents/com.alyx.tradesystem.bottom-rebreak.plist
```

## 严重异动后续反馈观察（无独立 launchd）

`shock-feedback` **不挂独立定时任务**，已折进 `main.py post`（工作日 20:00）末尾随盘后采集一并执行，
与 `margin-index-correlation` 同一模式。这样安排是因为它的事件源 `stk_high_shock` 就在同一次
`cmd_post` 的 `post_extended` 里落库——同批运行天然满足目标日新鲜度要求，比靠「定时点排在 post 之后」
的隐式约定更可靠，也避免了 launchd + cmd_post 双入口重复触发。

失败与主盘后流程隔离（`run_for_post` 内部不抛 `SystemExit`，只落报告并记日志）。
需要手工补跑或历史校准时用 CLI：`python3 main.py shock-feedback daily --date YYYY-MM-DD [--dry-run|--no-push]`。

2026-10-29 七天横盘不创新低故障修复：Tushare 镜像客户端固定向根地址按请求体接口名路由，兼容 SDK 1.4.25 追加接口路径的变化；HTTP/协议错误不得降成空表，初始化须返回有效目标日历。证券宇宙、日线和复权接口失败保留来源错误（隐藏上游账户链接），不再被 `rows:0` 覆盖；真实空结果仍接受原数量/覆盖硬门。手工补跑使用 `no-new-low daily --date YYYY-MM-DD --no-push --input-by USER`，定时入口请求者默认 `launchd`，报告记录 `input_by`。
