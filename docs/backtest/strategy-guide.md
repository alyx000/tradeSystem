# 接入一项历史策略

**入口**　[注册与信号](../../scripts/backtest/registry.py) · [断板适配器](../../scripts/backtest/strategies/board_break.py) · [盘后适配器](../../scripts/backtest/strategies/post.py) · [回放一致性测试](../../scripts/tests/backtest/test_playback.py)

## 每次新增选股模型时

已有程序，提供名称或脚本路径即可。若是新规则，写清候选范围、入选条件和信号何时可以确认。多个名单需说明是全候选、固定名次还是人工复核通过项。模拟组合再另定可成交时点、持有期、资金、仓位与成本。

> 把「模型名或脚本路径」接入回测和每日成绩单。核对原名单、确认时间与数据覆盖，验证后更新本机看板。

**开发者验收步骤**

1. 依下文显式注册、复用生产规则，设置不冲突的策略编号、适配版本、时槽与中文显示名。原始生产名单、事后规则复算和人工或模型复核分开。缺档时从首个可核批次起跟踪。
2. 用 `scripts/project-python -B scripts/main.py backtest list --json` 核实目录，在[标准同步](signals.md#每日更新)导入新模型的已有历史后执行 `backtest inspect --strategy <编号> --start <起日> --end <止日> --source-root <数据根> --json`。在本机按事实日、时槽和代码逐一核对原名单及信号可用时间。无正式历史时不捏造回测。
3. 测试重复、缺档、空池、时点、换版和未来数据防护。运行 `scripts/project-python -B -m pytest scripts/tests/backtest scripts/tests/test_cli_smoke.py`，按改动范围完成全量检查和所需的独立审查。用单策略成绩单验证适配，原有标准首页不随单模型试验切换。
4. 将验收通过的模型同步到主项目，核对主项目策略目录、回放、看板和摘要，避免只更新开发分支。标准日更读取 `strategies()` 中的模型，使用默认 36 个开放日且不传 `--strategy`。补充选股在 `catalog()` 注册，使用独立研究入口。沿用现有晚间任务和统一钉钉摘要。验证只在本机进行，不额外调度或补发。看板上的“模型接入”应能找到该编号，“日期与覆盖”应能区分原档、待到期与缺证。首次可计分日期根据交易日历和数据完整性确认。

## 先确定是哪一种证据

| 证据 | 允许的产出 | 限制 |
| --- | --- | --- |
| 当时已产出的生产报告 | 还原原名单、排除、待核、原排名、真实计算和可用时间 | 必须有可查身份和日期，不能用重新运行生产扫描补证 |
| 原始模型输入和响应 | 校验原提示证据、输入摘要、响应摘要、结构、名单和模型完成时间，保留原判断 | 盘中正式观察还要核父批。没有原判或判断未完成时留空，模型明确不纳入与未核实分开 |
| 当时已有价格和候选，今天采用新规则计算 | 独立版本的研究排名、指标或重算信号 | 标记重算来源，保留原榜和旧规则。不得用新模型或今天的成分补写历史 |
| 部分名单、事后补稿或可变池 | 保留批次和不能确认的范围，证据足够的部分可单列 | 批次不完整默认不选，跨日补稿不得遮蔽当时的原批。人工确认缺失时不能假定已确认 |

`board-break` 的 `rank` 来自已完成的原始 PK，`mechanical_rank` 来自同一候选的纯量价重算。两者共用真实可用时间，后者不冒充更早可知。没有历史 PK 的批次可能仍可重算，两组对比必须另核相同候选范围和日期。生产采用竞赛名次，例 1、1、3 中 Top1 取两人、Top2 仍取两人。全候选 PK 未完成不得发布部分榜或用加权分顶替。没有完整行业证据的原榜不能用于验证行业的增量。禁止把 `ai == "观察"` 直接当成 `observed is True`。

## 适配步骤

1. **写验收样本。** 固定原报告、回执、依赖时点和期望信号，写一组成功样本和坏日期、延迟、重复、冲突、空样本、失效、跨日补稿反例。真实历史只能从已有归档取得，测试夹具放临时目录。
2. **复用生产纯函数。** 从既有 detector、证据构建、校验函数和排名器读取同一规则。生产入口若会访问网络、持仓、人工确认、调度、写库或外发，先抽纯函数。改动时用两侧相同夹具和生产测试证明行为保持。此次仅抽出 `opening_comparison.compare_reports`，让生产入口仍按原方式找档，历史适配器按原时点先选定五分钟报告再比较。
3. **限制输入。** 适配器负责编排、验签、记录状态。业务判断只接收经 `market.asof(截止时间)` 过滤后的数据和当时已知的记录。实际可用时间取全部必要依赖中的最晚时间。有原始文件用 `market.read` 或 `track` 登记相对路径、摘要、可用时刻及行数。原价和复权价分开，成交层与回报标签不得成为策略输入。
4. **返回 `Playback`。** `batches` 逐份记录原件和验证结论，`population` 存候选、排除与待核，`matches` 保存逐场依据，`signals` 只收通过该策略必要核验的候选。程序根据日历和 `Strategy.stages` 补齐缺档格。未调度、缺档、跳过、失败、部分、完整空名单必须可区分。正式零候选必须能核对完整归档。
5. **显式注册。** 在 `strategies()` 增加固定名称、中文标题、适配版本、时槽、目录和回放函数。不要用配置动态导入脚本。新增盘后或跨策略实验使用 `all` 和次日窗口。原件适配器只负责入库。按时槽检查 [project](../../scripts/backtest/signals/build.py) 保存的原始证据，在 [playback](../../scripts/backtest/signals/playback.py) 读回后对照原信号、名次、可见时间和缺档状态。不同版本不能互相覆盖。若要增加排序语义或盘中入场，须同步修改 `Request.valid`、`shortlist`、`Scope.check`、报告、API 和表单，并补充单独的同样本检验。
6. **核对选中身份和参数。** 使用 `params.select` 统一处理时段、入选群组、过滤及缺失。若分析对象是行业或指数，没有可直接成交的股票身份，先做市场状态或分组变量。未经定义的开平仓和仓位保留为显式实验假设。
7. **核对历史。** 使用 `inspect` 先看缺口，再运行一次研究和一次带约束的组合。对相同配置延长结束日，检查前段信号、委托、成交、净值和到期反馈未改变。用原始价格、股数和费用独立复算。生产调用方或共享契约发生变更时执行项目规定的审查与回归。

## 最小记录

以下为适配器内的结构示意。`receipt`、`row` 均已经过该策略业务校验。单个批次完全通过后一次性并入 `Playback`，避免后序失败留下半榜。

```python
from backtest.registry import Playback, Signal

def checked_batch(receipt, rows, market):
    view = market.asof(receipt.cutoff)
    signals = []
    population = []
    for row in rows:
        ref = f"{receipt.ref}#candidate/{row.code}"
        population.append(dict(
            batch=receipt.batch, day=receipt.day, stage=receipt.stage,
            role="candidate", code=row.code, evidence=ref,
        ))
        features = view.features(receipt.day, row.code)
        features.pop("index", None)
        signals.append(Signal(
            strategy=receipt.strategy, version=receipt.rule_version,
            day=receipt.day, stage=receipt.stage, batch=receipt.batch,
            code=row.code, name=row.name, direction="long",
            cutoff=receipt.cutoff, available_at=receipt.available_at,
            rank=row.rank, price=row.raw_price, reason=row.reason,
            status=receipt.status, origin="live_archive", evidence=ref,
            **features,
        ))
    return Playback(
        signals=signals, population=population,
        batches=[dict(
            strategy=receipt.strategy, batch=receipt.batch, day=receipt.day,
            stage=receipt.stage, status=receipt.status, verified=True,
            evidence=receipt.ref, candidates=len(signals),
        )],
    )
```

- 唯一键是 `strategy/batch/code`。`batch` 应包含足以跨日期唯一定位原报告的身份。`cutoff` 和 `available_at` 均须带时区，截止日与事实日一致。`price` 只允许正的原始参考价。当前协议只支持多头候选。名次未知用空值，绝不自行排列缺榜。
- 敏感内容不复制到结果。不得写入凭据、持仓、交易流水、模型全文或人工笔记。仅输出最小调查所需的公有字段、原因、引用和哈希。新入口不读取线上模型配置。
- [离线因子边界](../../scripts/backtest/research.py) 仅提供 `FactorSpec`、`QlibAdapter` 和 `RDAgentAdapter` 类型协议。`feature_frame` 按原信号可用时刻提取前日特征，只取完整批次，三重索引保留同股多信号。特征白名单不含事后标签。未加载 Qlib、RD-Agent、远端模型或训练任务。未来使用时需先定义跨批次聚合、时间切分及因子版本。

## 必测边界

```sh
scripts/project-python -B -m pytest -q scripts/tests/backtest scripts/tests/test_cli_smoke.py scripts/tests/test_agent_symlinks.py
make commands-check
make check
```

验证时使用隔离目录、只读源库和禁网夹具。至少分别构造排名并列或缺失、截止之后才到达的事实、晚到的模型、跨日父批、缺分钟、不利限价、停牌和权益事件，核对末端未成熟反馈。真实采样中没有发生的制度事件应注明仅有夹具验证。

## 成绩单验收

新增名单应同步核对 `strategies/scanners.py` 的固定注册、`reports/formatting.py` 与工作台的中文时段、API 目录测试和[模型说明](scorecard.md)。复算模型还须标入 `scorecard/build.py` 的 `REBUILT`。每天每个时槽只允许一个有效正式批次，版本变化单独分行。不能把可变当前池、预览、跨日补稿、未核实排名或重算的收盘结果当作当时发布的名单。

为名单补齐日期错位、同日重复、来源失败、部分名单、可确认空池和窗口末尾未到期用例。对照报告三种覆盖范围、日期切换和环境未知项，核对明细分母与汇总。真实研究附上有效日数和异常原因。项目标准 Python 必须能在不安装可选引擎、没有外部凭据时生成成绩单。
