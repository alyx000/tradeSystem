# 课程模式三 · 过大阴突破跨日跟踪机制

跟踪范围限定于课程模式三「涨停次日放量大阴线突破（过整根最高价）」盘后确认的**标准突破**与**一字板大阴次日反包变体**。纯本地研究跟踪与交互式看板，不写 SQLite 业务表、不推送钉钉、不入关注池或交易计划、不构成买卖建议。

## 核心口径

### 五条前复权关键位 `[事实]`

观察日 `D` 所有参考位均按复权因子严格前复权至当日坐标（缺因子、缺日线或停牌严格 `fail-closed` 留缺，不退回未复权价）：

| 关键位 | 字段 | 口径 |
| --- | --- | --- |
| 大阴最高价 | `yin_high` | `yin_high * yin_adj_factor / cur_adj_factor` |
| 阴线实体上沿 | `yin_open` | `yin_open * yin_adj_factor / cur_adj_factor` |
| 突破日最低价 | `breakout_low` | `breakout_low * breakout_adj_factor / cur_adj_factor` |
| 5 日均线 | `ma5` | 截至 `D` 最近 5 个有效交易日前复权收盘均值（跳过已核全天停牌） |
| 10 日均线 | `ma10` | 截至 `D` 最近 10 个有效交易日前复权收盘均值（跳过已核全天停牌） |

单日守破五态：`above`（全天上方）、`at`（收盘贴线）、`intraday_touch_hold`（非 `T+0` 日盘中回踩触及或短暂跌破后收盘收回上方）、`below`（收盘跌破）、`missing`（待核）。

### 阶段与退出规则

- **阶段 `[判断]`**：`new_breakout`（`T+0` 今日入池）→ `strong_trend`（强势延续，要求已知 `MA5` 守住）/ `pullback_watch`（回踩蓄势，要求已知 `MA10` 守住；组合②严格对齐原课程「标准突破 + 涨停突破 + 缩量突破 + 5日内首次真实回踩缩量十字星」口径且每条跟踪仅触发一次）/ `relaunch`（回踩后二次启动，触发后重置回踩标志避免连续日重复标注）/ `weak_warning`（单日破位预警）/ `unverified`（缺失均线暂不判强）。
- **自动退出**：
  1. 连续 **2 个有效交易日**收盘严格低于大阴线实体上沿（`lost_yin_open_2d`）；
  2. 连续 **2 个有效交易日**收盘同时低于 `MA10` 与大阴最高价（`lost_ma10_below_yin_high_2d`）；任一已知条件收复或出现未经核实的行情/均线缺口即清零连破计数，杜绝跨缺口合并非连续破位；
  3. 满 **15 个有效交易日**到期核验：若收盘仍同时站稳大阴最高价与 `MA10`，则进入**强势顺延**直至跌破 `MA10`/阴高（`extended_lost_ma10`，任一明确跌破立即退出不受另一线缺失阻断）或达到 **30 个有效交易日**上限（`expired_extended`）；否则直接到期归档（`expired`）；
  4. 观察日命中 [选股风险过滤](selection-risk.md)（含当日最新证券简称 ST/*ST 核验）立即移出（`risk_excluded`）；
  5. 同股票出现新的大阴线突破时，旧条目以单条当日日志归档为 `superseded`，新突破独立建池。
- **停牌、缺口与不可变链保护**：已核实全天停牌保持连续计数与活跃状态，不消耗有效交易日，且当日五线与涨跌均标待核不沿用昨日行情；同日快照不可变（相同语义幂等复用、冲突拒绝覆盖）；已有历史池但严格前驱快照缺失时自动阻断写入，保留原最新有效快照。

## 自动运行与手工 CLI

- **盘后自动更新**：复用既有 `scripts/automations/course_models_daily.py` 的 `20:15` 正式推送槽位（仅 `slot=2015` 且 `--save --push --input-by codex_automation`），延迟导入并在独立守护线程内限时运行（45s），异常完全隔离、不影响原卡片与发送回执，不新增调度。
- **本地归档路径**：`data/reports/course-models/yin-break-tracker/`
  - 交互式离线看板：`index.html` 与按日 `views/YYYY-MM-DD.html`
  - 盘后汇总报告：`reports/YYYY-MM-DD.md`
  - 不可变快照与指针：`snapshots/YYYY-MM-DD.json`（含 SHA-256 校验）与 `latest.json`

历史补写和重跑只在目标日不早于现有最新日档及有效指针时更新首页。若写完日档后指针更新中断，`status` 在指针缺失或滞后时核验最新日档及其前驱链，查询本身不写盘。损坏的指针或日档会报错。按原参数重试最新日可修复缺失的首页和异常指针，原快照保持不变。

```sh
# 离线冷启动 / 区间回放重建（不带 --save 仅预览）
scripts/project-python -B scripts/tools/yin_break_tracker.py rebuild --end-date 2026-12-22 --days 15 --save --input-by USER --no-push

# 单日盘后增量更新（复用前一日快照与当日 20:15/yin-break 突破结果）
scripts/project-python -B scripts/tools/yin_break_tracker.py update --date 2026-12-23 --save --input-by USER --no-push

# 纯只读查询当前活跃池或单股五线轨迹（不联网、不写文件）
scripts/project-python -B scripts/tools/yin_break_tracker.py status
scripts/project-python -B scripts/tools/yin_break_tracker.py status --code 603069.SH --json
```

## 验证与回退

```sh
scripts/project-python -B -m pytest -q scripts/tests/test_yin_break_tracker.py scripts/tests/test_course_model*.py
make check-scripts
```

回退仅需移除 `scripts/automations/course_models_daily.py` 收尾处对 `run_scheduled_post_update` 的调用，原有课程三模式与已生成本地归档不受影响。
