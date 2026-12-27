# 选股信号历史库

从本机 `data/reports/backtest/dashboard.html` 顶部进入“信号历史库”，或直接打开 `data/reports/backtest/signals.html`。默认查看最近信号日的原始选股。选择“全部日期”，输入股票代码或简称查看历次入选。点一行展开原始依据、版本、市场环境和时间。选“批次和缺口”检查无结果的原因。

## 回测怎样取数

本机工作台、`backtest inspect` 的区间查询、`run`、`optimize` 和 `scorecard` 共用 [读库入口](../../scripts/backtest/signals/playback.py)。名单来自 `data/reports/backtest/signals.sqlite3`。查看 `inspect` 的 `coverage.signal_source` 或实验、成绩回执的 `signal_source`，应为 `signals.sqlite3`。实验包和成绩来源文件保留各日、策略、时槽的批次摘要。

- 每次在同一快照内核对当前索引、导入回执、内容摘要、规则版本、批次时间和人数。只恢复截止时点前可用的名单、原排名、候选和排除记录、逐场 PK 与已核分钟证据。展示页后来补充的行业和复核不改变原策略输入。
- 成交、复权、估值、环境和到期反馈继续读取本地行情及 SSE 开放日历。选股和优化不读取库中 `outcomes` 的未来收益。提前结束回测时，未到期反馈仍是 `pending`。
- 主项目缺库、库损坏或回测凭据不符时停止。某一天缺批次时保留缺口，不重新读原件选股。仅在 `--source-root` 显式指向未建库的其他项目时，原有策略可兼容旧档并标记 `legacy_archives`。已有库的目录不混读旧档。
- R14 课程二 20cm 收盘复算（`course-amp-close`）仅用于历史回测与离线复算，`standard_scorecard=false`。R07 的 14:50 正式名单仍按原时点选股、过滤和通知。两者缺档均不互补。已有库只读封存的复算批次。需要从行情复算时，在未建库的独立旧档上用 `--source-root` 和 `--strategy course-amp-close`，核验上一开放日非一字 20cm 涨停、当日真实限价和收盘行情。要求振幅大于 8%，涨跌幅大于 −5% 且不超过 3%，剔除收盘涨停，按证据可用时间执行原风险过滤。
- R16 板后高量再缩量收盘复算（`limit-contraction-close`）保留原策略编号和复算器，`standard_scorecard=false`。在主项目显式选择时只读取已封存的复算批次。新日期缺批次仍列缺口，不会用 R15 正式 C 组补齐。需要从行情离线复算时，在上文所述的未建库独立旧档上用 `--source-root` 和 `--strategy limit-contraction-close`，按当时可见的 29 个开放日及最近 9 日涨跌停价核验，来源为 `legacy_archives`。不传 `--sync-signals`，结果不写入日更信号库。
- R06 课程一次日状态（`course-macd-next`）退出独立选股。R05 仍在 20:15 正式选股。次一开放日 09:35、14:00 沿用原名单和通知，核对上一开放日名单摘要后按时点归档。用 `backtest signals --strategy course-macd-next` 查询，新增观察（`monitor`）不计入原始选股、多模型重合或成绩单。旧选股（`archive`）保持原样，离线 CLI 可显式指定原编号进行 `inspect`、`run` 和 `optimize`。已有库只回放已封存的选股批次，未建库的独立旧档可用 `--source-root` 按原规则核验两个时点。
- R17 当日新增待突破名单复算（`course-yin-pool`）退出独立选股和成绩单。23:20 原任务继续按当时可见的行情和风险证据复算。用 `backtest signals --strategy course-yin-pool` 查询，新增批次归入“观察与事件”（`monitor`），可按阴线日和股票代码与课程三 20:15 原始观察池的 `new_entries` 交叉核验。双方缺口分别保留，互不补齐。已封存的复算批次（`recomputed`）仍可回放。需要离线复算时，用 `--source-root` 指向未建库的独立旧档并显式指定 `--strategy course-yin-pool`。
- R18 突破、反包与回踩复算（`course-yin-close`）退出独立选股和成绩单。原 23:20 任务继续复算三个分支，保留原风险过滤和证据缺口。用 `backtest signals --strategy course-yin-close --date YYYY-MM-DD --json` 或在信号历史库选择“观察与事件”查新增核验记录（`monitor`）。按交易日、股票代码和分支核对 20:15 正式名单，`yin-first` 对应 R08 收盘首破，`yin-variant` 对应 R10 收盘反包，`yin-doji` 对应 R11 缩量十字星。R09 和 R10 的盘中跟踪单列。差异不改写正式名单，缺档、失败、部分覆盖和已核空名单分开。已有库只回放原先封存的复算选股（`recomputed`）。原编号仍可用于离线 `inspect`、`run` 和 `optimize`，从行情复算需用 `--source-root` 指向未建库的独立旧档。
- R31 前复权历史新高（`new-high`）退出独立选股和计分。20:00 原任务继续维护个股历史最高价、每日统计、行业分布和完整名单。23:20 按原风险过滤时点导入观察记录（`monitor`），不计入原始选股和多模型重合。`backtest signals --strategy new-high` 可查新旧记录，完整未过滤名单见 `data/reports/new-high/YYYY-MM-DD.json` 的 `stocks`。`new-high trend` 继续查询原始趋势。离线 `inspect`、`run` 和 `optimize` 显式指定原编号时，仅回放已封存的补充选股（`supplement`）。
- R35 弱转强事前名单（`course-0408-weak`）退出独立选股。新名单仅作观察，继续为次日集合竞价、09:42 确认与复核提供候选，不计入原始选股或多模型重合。用 `backtest signals --strategy course-0408-weak` 可查新旧记录，按 `origin` 区分观察（`monitor`）和已封存的补充选股（`supplement`）。离线 CLI 显式指定旧编号时，`inspect`、`run` 和 `optimize` 只回放原补充选股。
- R37 0408 串阳首阴事前名单（`course-0408-string`）退出独立选股和计分。用 `backtest signals --strategy course-0408-string` 查询。新记录（`monitor`）保留原始候选、基准日和准备时点，不计入原始选股或多模型重合。次日继续核对相邻两次采样、个股与行业及对照对象联动，原风险过滤和 Astra 复核不变。显式指定原编号时，离线 `inspect`、`run` 和 `optimize` 仍可回放已封存的补充选股（`supplement`）。R25 主线板块串阳首阴（`string-yang`）独立选股，不与事前名单合并。
- `backtest list` 中 `standard_scorecard=true` 为标准日更策略。补充选股可单独指定 `board-break-close`、`course-0811`、`course-0823`、`course-0323`、`course-0408-volume`。只用正式选股，按同日收盘与名单可用时间较晚者开始研究，组合从次日窗口开始。观察、预览和独立复核不进入选股样本。默认只纳入完整批次，明确查看部分覆盖时用 `--include-partial`，网格评分仍要求完整时间窗。

```sh
scripts/project-python -B scripts/main.py backtest inspect --strategy board-break --start 2026-12-01 --end 2026-12-11 --json
scripts/project-python -B scripts/main.py backtest run --strategy new-high --start 2026-12-01 --end 2026-12-11 --engine vectorbt --include-partial --input-by USER --no-push --json
```

## 选股风险

[低位分型](../julei-fractal.md)的 `julei-fractal-first`、`julei-fractal-second` 分别从正式日档导入当日新增信号。只读名单和时点证据，不将逐日跟踪当作新增候选。首阴和二阴分别核验，不依赖钉钉发送结果。

[入库策略的过滤时点与证据](../selection-risk.md#选股信号入库)适用于周线回撤、课程三待突破核验和突破复算、宽幅震荡及前复权历史新高。R14 和 R16 离线复算沿用各自原有的过滤时点。查批次规则的 `selection-risk-v1` 标记。已封存的旧版信号和相应原件不变。风险来源缺口与技术数据缺口分开核对。

## 每日更新

沿用主项目工作日 23:20 七天横盘任务。原扫描收尾调用 `scorecard_after_close.py`，在成绩单锁下用 `--sync-signals` 导入新时槽，再从同一研究库事务读回计分。每次核对最近 36 个 SSE 开放日，刷新已到期反馈，**窗口外历史一直保留**。已封存时槽不重跑原适配器。同日 23:20 前手工同步留下的无可核名单时槽，在正式收尾时再核对。休眠、原进程被信号中止、错过时窗或计分失败都可能无更新，不补发消息。没有新增调度、业务库迁移、外网请求或 AI 调用。

```mermaid
flowchart LR
  subgraph 本机证据
    A[原始名单与回执]
    B[(只读行情与开放日历)]
  end
  subgraph 既有晚间任务
    C[回读计分与核对]
    D[导入新增批次]
  end
  B --> C
  A --> D
  B --> D
  D --> E[(统一信号历史库)]
  E --> C
  E --> G[信号研究、组合模拟、参数优化]
  B --> G
  E --> F[本机查询页与只读 CLI]
```

查看历史只读以下入口。无参数返回库摘要和最近 30 条记录。`--limit` 可取 1 到 500，`--date` 筛选信号日，`--overlap` 仅列同一日有多个原始模型的股票。批次覆盖按日期和策略统计，单股筛选只影响明细。缺可核批次时，查询的 `signals`、`stocks` 返回空值，查看 `coverage_status` 与 `batch_states`。部分名单显示已核记录数。

```sh
scripts/project-python -B scripts/main.py backtest signals --date 2026-12-11 --overlap --json
scripts/project-python -B scripts/main.py backtest signals --code 600749 --strategy board-break --json
```

初建或明确要求刷新时，用**最近已收盘且已有归档的开放日**替换下方示例。只读本机历史，不重新启动选股、补拉行情或触发发送。

```sh
scripts/project-python -B scripts/main.py backtest scorecard --date 2026-12-11 --lookback 36 --sync-signals --input-by USER --no-push --json
```

1. 初次把仅供查询的旧版库升级到第 2 版时，从原件补齐在用策略的回测凭据，核对已验证名单的代码、名称、日期、规则、批次、时点、价格和排名。已下线的 `trend-breakout` 及停止日更的 `course-amp-close`、`limit-contraction-close` 在旧版库中只按原批次摘要核验并保留查询，不重建名单或补造回放凭据。包含这类缺凭据旧批次的区间不能直接回测。旧批次与回执保留。已经移出 36 日窗口的旧名单一并升级，沿用原环境与反馈，不进入当期计分。自选策略、外部数据目录和非标准窗口不能写入信号库。
2. 核对 `signal_history` 的 `as_of`、`score_id`、`new_batches`、`coverage_status`、`states`、`view_errors`。成绩单的 `score_id` 必须与本轮对应。更新成功只证明本轮入库，来源可为部分覆盖。提交前的导入、计分或成绩包核验失败会回滚。若提示“信号历史库已提交，成绩包未公开”，库已生效，用相同参数重试可校验并复用隐藏的暂存包。仅派生页面失败时查询 CLI 仍可读库，旧页可能保留旧日期。
3. 核对本机 `signals.sqlite3` 和 `signals.html`。首轮写入自动创建独立文件，时间范围不得倒退。页面可再生，原件与研究库均应保留。取消 `--sync-signals` 后成绩单只读已有批次，后续新名单不会自动导入。

## 如何看数字

- 原档按回测注册表的全候选口径，排除原榜前三等重复展示行。规则复算单列。补充原档包含有正式发布凭据的盘后断板和已封存的旧版历史新高。历史新高只核对当日命中与复权证据，前期基线未独立重建，标部分覆盖。各类报告有各自起始日。无正式原档时保留缺口，不用样卡、回放、当前池填补。
- 课程部分通过 [只读归档校验](../../scripts/backtest/signals/course_archives.py) 识别外部正式采集程序留下的版本、时点、父批次和摘要。回测本身不安装或运行这些采集程序。原件不存在时保留缺档，格式变化须先更新适配并核对封存样本。
- 2026-12-14 起另查 0811 梯量与二波、0823 平台首破、0323 日线二波、周线双突破、完成月再启动及业绩拐点。0823 数值初筛保留，模型复核和次日跟踪资格单列。周内预览、成交额前百、次日状态、0408/0811/0812 分钟事件及独立形态复核的用途不同，独立观察与复核不叠加成新选股。0323 只取盘后汇总的股票项，首小时为背景字段。0408 按观察日 09:15 记录已冻结的三组股票和上一开放日基准，新导入的弱转强、串阳首阴名单以及人工准备的各组名单均归入观察，不追写基准日。均量线自动准备名单仍按补充选股归档。盘中首次条件与正式股票复核另列。指数、题材及其他非股票对象不计入。六组形态复核遵守原试行期。已配置但未实际收到批次时不能断言运行成功。
- 按“日期、策略、时槽、股票”计人次。同股多模型按“日期、代码”计股日，同模型多个时点计一次，断板盘中和盘后合并。部分名单可单独筛除。重算、独立复核、附加事件不计入多模型。并不要求同日各模型在同一时刻可见，不能把盘后确认提前到盘中使用。
- 原榜名次、评分种类、机械名次、AI 意见和是否进入观察分列。原件无评分或未完成复核时缺项，不造分。七天横盘从全量候选读取机械名次，新归档不产生 AI 名次、胜场或复核状态。历史归档带 `pk` 时只核对原始对局，场次、胜场、顺序及名次全部相符才保留原榜。行业优先原档，否则只读原时点前已可用的同日申万二级冻结证据。环境沿用信号日 09:15 可见的量能、情绪代理、主线代理和缺口。
- T+1、3、5、10 从信号日收盘计算，复权回报为 `末日收盘 × 末日因子 ÷ 信号日因子 ÷ 信号日收盘 − 1`。连续开放日任一缺证，从该日起的已到期窗口留缺。未到期为 `pending`。行情不足、日期错位、停牌不补零或顺延。原始信号时点价与反馈基准价分开。此处按信号作事实观察，不含成交假设。
- `complete` 且已核人次为 0 表示完整空名单。`partial` 只说明已核范围，失败和缺档的命中数留空。多次同步以最新一次核验结果提供当前查询，旧批次另存。

## 本地研究库

| 字段名 | 类型 | 必填 | 默认值 | 说明 |
|---|---|---|---|---|
| `runs.score_id / as_of / input_by` | TEXT | 是 | 无 | 成绩原件、截至日与请求者 |
| `environment.context` | TEXT | 是 | 无 | 信号日市场环境及缺口，保留历次快照 |
| `batches.digest / state / n` | TEXT / TEXT / INTEGER | 前两项 | 无 | 内容指纹、覆盖及已核人数 |
| `batches.detail` | TEXT | 是 | 无 | 读库格式、适配版本与可用凭据，标准策略含 `playback` |
| `history.run / revision` | INTEGER | 是 | 无 | 每轮与不可变批次的对应 |
| `heads.revision` | INTEGER | 是 | 无 | 日期、模型和时槽当前版本 |
| `signals.code / available_at / evidence` | TEXT | 是 | 无 | 股票、名单可用时间、来源定位 |
| `signals.rank / score / ai / observed` | INTEGER / REAL / TEXT / INTEGER | 否 | NULL | 原名次、分数、判断、正式观察状态 |
| `signals.detail` | TEXT | 是 | 无 | 时点特征、信号身份和原始策略字段 |
| `outcomes.t1 / t3 / t5 / t10` | REAL | 否 | NULL | 分数形式的收益，日期、原价、因子及状态在 `detail` |

当前视图为 `current_batches`、`current_signals` 和 `overlap`。仅查询用 `backtest signals`，不手改研究库。验证用 `scripts/project-python -B -m pytest scripts/tests/backtest scripts/tests/test_cli_smoke.py` 及 `make check-scripts`。

## 2026-12-13 本机切换核验

[事实] 截至 2026-12-11，历史库覆盖 36 个 SSE 开放日和 1,476 个时槽。原档 11,601 条，规则复算 7,192 条，另有 449 条补充选股。库内当前共 19,242 条记录，按日期、策略、时槽和代码核对无重复。完整性和外键检查通过。数据仍为部分覆盖，不能据此推断全部模型每天都执行过。

| 核验范围 | 样本与结果 |
| --- | --- |
| 10 月 23 日至 12 月 11 日，标准成绩 | 切换前与读库后的汇总文件、18,793 条逐股明细逐字节一致。相同版本与请求重复同步，未追加批次或回执 |
| 11 月 15 日至 12 月 11 日，断板信号研究 | 141 条信号、42 条入选、434 条候选及排除记录、480 场 PK 和反馈一致。11 月 15 日为休市日，旧明细中该日的一条跳过记录不参与开放日统计，原档仍在 |
| 12 月 1 日起，截止日和盘中时点 | 截止日从 10 日延到 11 日，此前 4,826 条信号完全相同。10 日的 433 条 T+1 反馈从待到期转为 432 条可核、1 条缺证。11 日断板读库在 09:38 可见 9 条，09:47 和 14:49 各可见 18 条，15:10 可见 27 条，按时槽计次 |
| 11 月 26 日至 12 月 11 日，组合模拟与参数实验 | 49 笔委托、38 笔模拟成交、12 个开放日的净值、48 组优化结果与原配置一致。三个断板实验均通过 `backtest_verify.py` 另读原件复核 |
| 12 月 1 日至 12 月 11 日，工作台补充策略实验 | 本机 API 显式纳入部分批次，历史新高 101 条、盘后断板 37 条，逐条对应历史库，未改变标准成绩范围 |

工作台结果页按实验回执显示名单来源。旧实验没有来源字段时保持原样。切换后 `input_sha256` 纳入读库批次摘要，比较同一配置应核对候选、入选身份和结果明细。以上均为手动本机回验，未触发消息，也未验证下一开放日的实际定时执行。
