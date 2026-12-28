# 公众号、推荐、快讯与日历

先按[市场任务](../SKILL.md)核对授权、事实日与发送范围。以下按子命令查阅，各节独立。

## 微信公众号白名单采集（wechat-teacher-feed）

固定白名单为安静拆主线、股痴流沙河、爱在冰川，数据源是只绑定 loopback 的本机 WeRSS，不使用微信 Mac 客户端。`post-market` 仅在 run_date 本身为开放日运行；`pre-trading-eve` 仅在 run_date 的下一自然日为开放日运行；日历表/日期缺失返回 blocked，不做工作日猜测。

只读快捷入口为 `make wechat-teacher-should-run PHASE=post-market DATE=YYYY-MM-DD`、`make wechat-teacher-doctor` 和 `make wechat-teacher-show DATE=YYYY-MM-DD`。

```bash
scripts/project-python scripts/main.py wechat-teacher-feed should-run --phase post-market --date YYYY-MM-DD --json
scripts/project-python scripts/main.py wechat-teacher-feed doctor --json
scripts/project-python scripts/main.py wechat-teacher-feed collect --phase post-market --date YYYY-MM-DD \
  --input-by codex_automation --json
scripts/project-python scripts/main.py wechat-teacher-feed show --date YYYY-MM-DD --json
```

`collect` 只写 `data/runs/wechat-teacher-feed/` 的原文、index 与 manifest，不写 `teacher_notes`、计划层或关注池。`--dry-run` 不写文件且不触发刷新；`--cached-only` 只恢复 journal、重查 pending 并读缓存。WeRSS v1.5.2 无可验证的刷新终态，因此 `refresh_unverified`/`recent_or_inflight` 不能称为 `empty`。真正录入必须切换到 [`record-notes`](../../record-notes/SKILL.md) 的结构化确认流程。

## 行业推荐定时推送（recommend）

日报覆盖含报告日在内的最近 3 个上海自然日，周报覆盖 7 日。两者都与紧邻的前一等长窗口对照，按生成时已录入的笔记和产业资料统计。

- **行业关注榜**按有板块标签的署名老师人数排序，每位老师在同一方向只计一次。同人数时优先列出有同名、注明来源的同期产业资料的方向，再比较各老师最近一次提及的平均日期。匿名提及仅计篇数，完全同档共享名次，达到展示上限时标记余下并列数。
- **两期对照**列出提及人数和各期有标签的署名老师总数。人数、占比同向才标注扩大或收窄，前期无署名样本或任一期标签不完整时省去变化判断。首位方向列出最多两位老师的笔记编号。
- **产业资料和老师观点**附标注日期、记录编号。同名资料列在对应方向下，另摘最多两条其他记录。模型只能选择候选原句编号，最多两条，每位老师一条。模型不可用或选句无效时使用本地笔记原文。

定时入口共用 `com.alyx.tradesystem.recommend`，不与 APScheduler 并行启动。

- 日报：工作日 07:10（与盘前 07:00 错峰 10 分钟）
- 周报：每周日 20:00（独占周日，与盘后 mon-fri 20:00 不冲突）

手动入口（CLI 优先用 `make`）：

```bash
# 仅打印不推送
make recommend-daily-dry      # 等价 scripts/project-python scripts/main.py recommend daily --dry-run
make recommend-weekly-dry     # 等价 scripts/project-python scripts/main.py recommend weekly --dry-run
```

环境变量：

| 变量 | 默认 | 说明 |
|---|---|---|
| `DINGTALK_WEBHOOK_TOKEN` | — | 钉钉机器人 webhook access_token（必填，不入 git） |
| `DINGTALK_WEBHOOK_SECRET` | — | 钉钉机器人加签 secret（必填，不入 git） |
| `ANTIGRAVITY_BIN` | `agy` | Antigravity CLI 可执行路径 |
| `LLM_TIMEOUT_SECONDS` | `90` | LLM 调用超时（硬上限 180s） |
| `LLM_MODEL` | 空 | 指定模型，留空走 Antigravity 默认 |

## 宏观快讯速读（macro-flash）

金十快讯 API 直采（service 级，不进 provider registry）→ 按 `scripts/config.yaml` 的 `macro_flash.keywords`（货币政策/财政债券/贸易外交/产业监管/海外宏观五类，`important` 条目强制入选）筛宏观/政策类快讯 → 归档 `data/runs/macro-flash/YYYY-MM-DD/`（`manifest.json` 为唯一 run receipt + `flash_raw.json` 全量原文 + `digest.md` 速读正文）。现行 runner 与补跑均用 `--no-push`，只归档。显式授权发送时才用钉钉（18KB 预算整块截断，同 `tail_scan/renderer.py`）。**只归档不入库**：入库须用户阅读速读后走 [`record-notes`](../../record-notes/SKILL.md) 确认再执行 `db add-macro`，本命令不直接写 `macro_info`。

```bash
scripts/project-python scripts/main.py macro-flash show --date YYYY-MM-DD --json
scripts/project-python scripts/main.py macro-flash doctor --json
# 人工补跑示例。此命令仍会持久化且不支持 --input-by，Agent 不执行。原调度不变。
scripts/project-python scripts/main.py macro-flash run --date YYYY-MM-DD --no-push
```

可选 `--lookback-hours` 控制回看，`--dry-run` 预览。`--repush` 需要明确发送授权。

独立 launchd `com.alyx.tradesystem.macro-flash` 按上海时间周一至周五 20:00 回溯 24 小时，周日 22:00 回溯 54 小时。节假日照常归档，未接入 `main.py schedule`。工作日后续的题材催化任务从同一天通过校验的 `flash_raw.json.items` 读取原文。

v2 清单的 `coverage` 区分翻页返回总数、窗口内去重数、命中数与各主题预算裁剪后的计划展示数和省略数。`important` 每主题最多 8 条，其他要闻最多 3 条，无重要条目时回退全量，再按 18,000 字节整主题截断。即使禁推也保留计划，`selected_count` 不含归纳引用。计划无法生成时数量为 `null`，保留本地归档。实际发送看 `push_status`。获准重推时 v2 仅用同代校验通过的封存文本，v1 根据当时的主题和原文重建。

`summary` 扫描本次窗口内取得的所有去重原文，记录宏观、产业和明确标注证券代码的来源证据。分类可重叠，不能据此认定产业趋势或核心地位。没有命中证据标 `missing-data`，未接入的研报和趋势来源标 `not_collected`。采集不完整时保留原状态。

`source_failed` 表示源不可达，`partial_window_truncated` 表示采集预算耗尽时尚未覆盖完整窗口，`pagination_stalled` 表示翻页停滞，`schema_drift` 表示字段漂移。`push_failed` 和 `run_error` 分别表示发送失败和编排异常。未取得发送回执时 `push_status` 为 `unknown`，不得自动重发。同日完整归档通过校验后默认跳过。仅在已识别的同日完整清单中文件哈希明确不符时自动重采修复。清单不可读、版本未知、归档缺件或统计不一致时，普通运行保留原件并返回 `archive_corrupt`（退出码 9）。先核实原因，未经授权不强制刷新。`show` 仅在状态为 `complete` 且正文哈希与清单记录一致时展示正文。v2 声明完整时还要核对原文、采集状态和覆盖统计，校验失败时两种展示方式都返回退出码 9。

## 盘前早报（morning-brief）

每交易日 08:00 生成早报并推钉钉（launchd `com.alyx.tradesystem.morning-brief`）：

1. **隔夜行情**：标普/纳指/道指 + 纳斯达克中国金龙（PGJ 代理）+ 黄金/原油/铜（registry `get_global_index` / `get_us_tickers_overnight` / `get_commodity`，逐标的失败隔离标缺）；
2. **海外/国内要闻**：复用 `macro_flash.collector` 金十采集器，窗口=上一交易日 20:00 → 今 08:00（接 macro-flash 盘后档之后不重叠），按 `scripts/config.yaml` 的 `morning_brief.keywords` 双主题词表归组，未命中但金十标 `important` 的归「其他要闻」兜底；每主题 15 条/其他 5 条。

```bash
scripts/project-python scripts/main.py morning-brief daily --dry-run
scripts/project-python scripts/main.py morning-brief daily --date YYYY-MM-DD --no-push
```

报告落 `data/reports/morning-brief/YYYY-MM-DD.md`（原子写），推送体 18KB 预算整块截断（复用 macro-flash formatter）。三档=裸[落报告+推]/`--no-push`[落报告不推]/`--dry-run`[仅打印不落不推，豁免非交易日守卫]。`--date` 补跑窗口终点固定取该日 08:00（金十仅近期可回翻）。

失败语义：金十失败=`source_failed`（落失败报告+推告警+非零退出）；金十窗口不完整（截断/停滞/漂移）、任一隔夜标的失败=`partial`（正常推送，缺口在报告头 `> ⚠️` 显式列出）。非交易日守卫复用 `utils.trade_date.is_non_trading_day`。全部为转述事实层，无 LLM 生成段；不写 SQLite 业务表/计划层/关注池，不构成买卖建议。

## 宏观事件日历同步（prefetch-calendar）

每天 06:30 的 per-task launchd 模板 `com.alyx.tradesystem.calendar-sync` 在 07:00 盘前任务前拉取未来 14 个自然日：

```bash
scripts/project-python scripts/main.py prefetch-calendar --days 14 --input-by manual --json
scripts/project-python scripts/main.py prefetch-calendar --from 2026-07-29 --days 14 --input-by manual --json
```

流程是 provider 取数 → 原子更新 `tracking/calendar_auto.yaml` → 按 `(date,event)` 幂等同步 `calendar_events`。自动来源允许刷新，人工同名事件不覆盖；所有写入必须显式 `--input-by`。未来 7 日覆盖不足返回 `status=partial` 且非零退出，不能把一次 API 成功伪装成完整事件窗。launchd 模板只随仓库提供，安装/首次真实同步属于业务数据写入，须经用户确认。
