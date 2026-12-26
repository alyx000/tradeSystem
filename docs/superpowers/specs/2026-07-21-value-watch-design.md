# value-watch 价值监控

本文整理 2026-07-21 的 v8 设计及后续实现，按 2026-12-12 的代码核对。观察框架出自鞠磊的价值投资课程（`teacher_notes#391`）。回撤、持仓涨幅和周线条件用于记录观察事件，不自动交易或修改持仓、关注池、计划。

**状态从行情和持仓重新计算，发送历史只决定哪些事件需要通知。** 同样的输入重放应得到同样的事件键。报告分列行情事实和条件判断。

## 入口与运行范围

[既有脚本](../../../deploy/launchd/value-watch-runner.sh)调用 `value-watch daily`。按[调度说明](../../../deploy/launchd/README.md)核对当前入口，实际执行与送达分别查运行记录和发送回执。

从仓库根目录使用 `scripts/project-python scripts/main.py value-watch`，下表列出[子命令](../../../scripts/cli/value_watch.py)的业务行为。`daily` 默认取当天，`report` 默认取最新快照，均可指定 `--date YYYY-MM-DD`。

| 子命令 | 行情与快照 | 发送行为 |
| --- | --- | --- |
| `report` | 只渲染已存快照，不重新采集 | 不发送 |
| `daily --dry-run` | 采集并在内存重算，读取已有账本，不保存快照。允许非交易日预览 | 只展示候选，不发送、不记账 |
| `daily --no-push` | 采集、重算并保存当日快照 | 只展示候选，不发送、不记账 |
| `daily` | 采集、重算并保存当日快照 | 通过日期和事件校验后才尝试发送 |

`daily` 的持久化模式会先检查非交易日。预览仍会访问行情源，两个命令入口连接数据库时均调用 `migrate`。离线核验使用文末测试，无需启动实际任务。

## 数据范围和缺口

- [采集层](../../../scripts/services/value_watch/collector.py)从 `2024-01-02` 固定起算，持仓建仓日更早时该持仓向前扩展。行情截到目标日，避免移动起点改变穿越日或周线指标。持仓来自运行时 `holdings` 的 `active` 行，**指定历史日期只会截断行情，不能还原当时的持仓**。
- 申万银行指数直连 `sw_daily`。空返回、异常或恰好 2,000 行的疑似截断都视为来源不可用。个股通过 `get_stock_daily_range` 获取日线。单个标的失败时单独降级，`source_status` 保留 `source_failed`。日历已确认开放而末根行情早于目标日时标为 `stale_source`。
- 快照按 `drawdown`、`ladder`、`scarcity` 分组。缺少行情、持仓身份或足够历史时保留缺口，不能解释为条件未触发。

## 三类监控条件

阈值和适用范围见[配置](../../../scripts/services/value_watch/config.py)，计算和重放见[事件引擎](../../../scripts/services/value_watch/engine.py)。

### 红利回撤

申万银行指数（`801780.SI`）分别观察 10%、15% 两档，长江电力（`600900.SH`）只观察 10% 档。每档独立计算。基准取含当日在内最近 120 根有效日线的最高收盘价，历史不足时取已有序列。回撤率为 `(基准价 - 当日收盘价) / 基准价 × 100%`。

```mermaid
stateDiagram-v2
    [*] --> Outside
    state "档外" as Outside
    state "本轮回撤中" as Inside
    Outside --> Inside: 回撤率从低于档位升至档位或以上
    Inside --> Outside: 回撤率低于档位减两个百分点且基准高点日期已变
```

进入事件以标的、档位和穿越日标识，恢复事件关联同一轮穿越。以 10% 档为例，回撤降到 8% 整仍在本轮内。即使低于 8%，若滚动高点日期仍与进入时相同，也不结束本轮。两项都满足后再次穿越才产生新事件。

### 持仓涨幅阶梯与审计

监控范围为工商银行、建设银行、农业银行、中国银行和长江电力中的有效持仓。按建仓日起的原始收盘价与 `entry_price` 计算价格涨幅，不另计分红或复权收益。

1. 持仓键为标准证券代码与 `holdings.id` 的组合。修正建仓日期、成本或关联逻辑不更换身份。关闭后重开使用新行 ID。缺建仓日期或没有有效正成本时标记 `insufficient_identity`，不生成通知。建仓后无可用日线时保留 `insufficient_data`。
2. 10%、15%、20% 各档记录持仓期首次达到或超过的日期。首触是已发生的事实。触及 20% 后首次严格跌回 20% 以下另记一次回落，后续反弹不会抹掉该事件。
3. 持仓写入另需授权。`db holdings-add` 要求 `--input-by`，省略 `--entry-date` 时新增行默认当天，更新已有行保留原日期。`holdings-remove` 和 [API 删除](../../../scripts/api/routes/crud.py)都保留已关闭记录。重复关闭不覆盖首次关闭者。见[持仓审计测试](../../../scripts/tests/test_holdings_audit.py)。

### 稀缺价值周线

片仔癀（`600436.SH`）按 [ISO 自然周](../../../scripts/services/value_watch/weekly.py)聚合，使用该周最后一根有效日线的日期与收盘价。目标周仍有开放日或剩余自然日的交易日历不完整时，剔除目标周。少于 35 个完成周标记 `insufficient_history`。

满足以下全部条件的首个完成周由 `watching` 进入 `signaled`。随后连续两个完成周不满足才失效，期间重新满足会清零连续未满足周数。

1. 周 MA5、MA10、MA20 的 `(最大值 - 最小值) / 最小值 ≤ 3%`。
2. 本周 MA5 严格高于上周 MA5。
3. 周 MACD 的 `DIF > 0` 且 `DEA > 0`。`DIF` 为 EMA12 与 EMA26 之差，`DEA` 为 DIF 的 EMA9。

## 快照、去重和发送

[服务编排](../../../scripts/services/value_watch/service.py)先重放历史，再按[候选规则](../../../scripts/services/value_watch/notify.py)核对账本。`value_watch_daily` 每日一行，[同日重算](../../../scripts/services/value_watch/repo.py)刷新快照并保留 `sent_events_json`。全历史已发键取各日账本的并集。

- **进入事件**需要仍然有效且未发送。未经提醒就已结束的短暂条件不补发。持仓首触事件持续有效。
- **解除事件**需要自身未发送，且对应的进入事件已成功发送或本轮已入选。同轮先判断进入再判断解除，[同标的合并发送](../../../scripts/services/value_watch/formatter.py)。
- **日期校验**比较运行目标日与已确认的最新收盘交易日。两者不一致或日历无法确认时不发送。事件发生日可以早于运行目标日。
- **成功才记账**。发送失败不写入已发键。若已送达但记账失败，下次可能重复发送，应结合回执核对。
- `LOGIC_VERSION=2` 标明快照口径。事件键按类别独立版本化，回撤为 `v2`，阶梯和稀缺周线为 `v1`。调整一类口径时须评估该类重发风险，保持其他类别的去重键稳定。

## 离线验证

在仓库根目录运行以下测试，覆盖采集、完成周、阈值边界、回放、持仓审计、快照、推送限制和失败重试。

```sh
scripts/project-python -B -m pytest -q scripts/tests/test_value_watch_*.py \
  scripts/tests/test_holdings_audit.py
```
