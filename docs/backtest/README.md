# TradeSystem 本地量化回测

本地实验只消费已存在的事实，不启动采集、在线模型、消息、调度、实盘扫描或交易写入。信号收益、模拟组合与历史留出使用不同分母。参数只用于研究。参见[资产审计](audit.md)、[逐项覆盖](coverage.md)、[技术选型与性能](selection.md)、[实施与验收](plan.md)。

本机回测直接从[统一信号历史库](signals.md)获取名单。工作台、区间覆盖查询、两个研究引擎、参数优化和成绩单共用同一读库入口。日更先导入新增批次，再读库计分。交易日、成交、复权和后续反馈仍按截止日从本地行情核验。查看实验回执的 `signal_source` 和 `coverage`，缺档不能作为零候选。

## 每日成绩与环境

[操作、选股目录和指标定义](scorecard.md) · [真实样本、环境对照和局限](score-validation.md) · [实施计划](score-plan.md)

交易日晚间由主项目生成成绩，钉钉只发[当日摘要](scorecard.md#钉钉日报)。需要明细时从[固定看板](scorecard.md#固定看板)进入。打开本机 `data/reports/backtest/dashboard.html` 直达最新标准日更，点“历史日期”看单份归档。25 个标准日更策略含原归档、按原规则重算的独立版本。用 36 个 SSE 开放日跟踪 T+1、T+3、T+5，支持严格覆盖、分月和逐日剔除对照。每次按事实日留存，独立成绩单无需安装组合回测库。

```sh
scripts/project-python -B scripts/main.py backtest scorecard --date 2026-12-11 --source-root /Users/alyx/tradeSystem --input-by USER --no-push --json
```

## 交付入口

| 要核对的内容 | 文档 |
| --- | --- |
| 结论、回放、组合、滚动验证、风险 | [真实验收与性能](validation.md) |
| 来源、覆盖与污染 | [资产审计](audit.md) · [日覆盖及原始边界](coverage.md) |
| 引擎、交易限制、结构 | [技术选型](selection.md) · [架构图与数据适配](architecture.md) |
| 新增策略与字段 | [策略开发指南](strategy-guide.md) · [API 和字段](api.md) |
| 审查与处置 | [独立代码审查记录](review.md) |

历史实验、诊断和验证资料都只在本机。已验档案从主项目的 [回测实验](../../data/reports/backtest/experiments.html) 打开。各实验可用自己的 `config.json` 再执行，原件不覆盖。实验中的交易假设只用于研究。

### 周线回撤单日复算

```sh
scripts/project-python -B scripts/main.py backtest weekly-dip --date 2026-12-11 --no-push --json
```

只读当前项目已有的 SSE 日历、行情、身份、复权因子与风险资料。可用 `--source-root` 指定可信的本机项目根目录。该入口复用 `weekly-dip` 的 260 个开放日窗口和时点风险过滤，只输出复算结果。不会导入信号历史库、写报告、计分、补采或发送。

分别查看已收周 `weekly-closed` 与未收周 `weekly-forming`，未收周信号仍可能变化。两组共用同一股票范围，不累加覆盖数。每组核对 `evaluated`、`universe`、`source_gaps` 和 `selection_risk`。覆盖不全或风险资料不齐标为 `partial`，此时仅能说明已核验部分。已计算无命中显示空列表，无法计算显示 `matches=null` 并附原因。两组都失败时返回 `source_failed`，退出码为 3。

## 使用

正式日更、手工成绩单和钉钉使用主项目的标准解释器。单独运行信号研究、组合实验或工作台时，使用同一项目下的独立依赖。无需其他检出目录。参见[选型报告](selection.md)。

先确认标准解释器通过 `make doctor` 的依赖检查。在空的 `.runtime/python/backtest` 首次安装，最后一步核对成功再启用，旧环境若已存在先核实版本，避免覆盖。不要改动 `.runtime/python/current`。

```sh
set -e
research=.runtime/python/backtest
test ! -e "$research" && test ! -L "$research" || exit 1
scripts/project-python -I -B -m venv "$research"
uv pip install --python "$research/bin/python" -r scripts/requirements.txt -r scripts/backtest/requirements.txt
uv pip check --python "$research/bin/python"
cp .runtime/python/current/.requirements-sha256 "$research/.requirements-sha256"
cp scripts/backtest/requirements.txt "$research/research-requirements.txt"
scripts/project-python -B scripts/main.py backtest list --json
```

`scripts/project-python` 仅为 `scripts/main.py backtest list|inspect|run|optimize|compare` 与独立工作台、对账工具（`backtest_workbench.py` 和 `backtest_verify.py`）使用这套环境。历史选型及缓存基准另需[选型环境](selection.md)，不在日常入口内。相对路径从项目根目录运行。支持常规调用和 `-B` 前缀。未安装时仍使用原有依赖。启用后，若解释器或虚拟环境配置缺失、基础版本指纹、基础清单或研究清单不一致，研究命令会报错。移开独立环境的 `research-requirements.txt` 可停用切换。通用 API 保持标准环境，查看需 PyArrow 的组合明细或创建实验时用[独立工作台](#工作台与-http)。

数据放在其他项目时，CLI 用 `--source-root` 只读指定其根目录。默认读当前项目的 `data/reports/backtest/signals.sqlite3`。仅外部未建库目录兼容旧版原档，并标记 `legacy_archives`。输出固定写在当前项目的 `data/reports/backtest`。样例区间来自实际档案，账本和真实资金不参与。人工运行用 `USER`，代理或自动化沿用真实身份。永远不接受 `--push`。

```sh
scripts/project-python -B scripts/main.py backtest inspect --strategy board-break --start 2026-11-15 --end 2026-12-11 --source-root /Users/alyx/tradeSystem --json
scripts/project-python -B scripts/main.py backtest run --strategy board-break --start 2026-11-15 --end 2026-12-11 --engine vectorbt --source-root /Users/alyx/tradeSystem --input-by USER --no-push --json
scripts/project-python -B scripts/main.py backtest run --strategy board-break --start 2026-11-26 --end 2026-12-11 --engine rqalpha --entry next-window --cohort pk --top-k 3 --hold 2 --source-root /Users/alyx/tradeSystem --input-by USER --no-push --json
scripts/project-python -B scripts/main.py backtest optimize --config docs/backtest/grid.example.yaml --source-root /Users/alyx/tradeSystem --input-by USER --no-push --json
scripts/project-python -B scripts/main.py backtest list --runs --json
scripts/project-python -B scripts/main.py backtest compare --runs RUN_ID_1 RUN_ID_2 --json
```

- `inspect` 不指定日期时返回策略描述和默认参数。指定日期则必须同时提供起止日，核对 `coverage.signal_source`、版本和时槽。`list` 的 `standard_scorecard` 标记标准日更范围。补充选股及已停更的 20cm 收盘复算、C 组复算可单独回测。R14 仅供离线研究，不接受 `scorecard` 单独或混合计分。R06 课程一次日状态（`course-macd-next`）、R17 当日新增待突破名单复算（`course-yin-pool`）、R18 突破、反包与回踩复算（`course-yin-close`）、R31 前复权历史新高（`new-high`）、R35 弱转强事前名单（`course-0408-weak`）和 R37 串阳首阴事前名单（`course-0408-string`）退出策略目录和成绩单入口。R25 主线板块串阳首阴（`string-yang`）仍正式选股。显式查询原编号时，`inspect` 返回 `history_only=true`。详见[历史回放与观察记录](signals.md#回测怎样取数)。`list --runs` 只核对清单，`compare` 校验全部文件后比较 2 至 12 次实验。
- `run` 默认 `vectorbt`，生成独立信号研究。`rqalpha` 额外模拟共享现金组合。`optimize` 默认双引擎，在输入参数组合之外逐一模拟各网格和同窗基准。`--config` 支持本地 YAML、JSON 或相同操作的旧 `config.json`，显式命令行选项覆盖对应字段。禁止重复键、别名、路径和执行指令。`--strategy` 与 `--stage` 可重复。
- `--cohort pk|ranked|all|observed|not-observed|rejected|mechanical` 分别指定原榜前 K、同榜全体、全部候选、正式观察、正式名单外、明确不纳入、纯量价前 K。`pk` 必须有完整原榜，`mechanical` 为当前规则单独重算，并列全部保留。默认只取完整批次，`--include-partial` 可单独做敏感性实验，不能把缺失判断变成入选。
- `--entry minute` 限实际可用后第一根完整交易分钟，`next-window` 为实际可用后且信号日之后首个符合条件的开放日，使用 09:32、09:42 实际行情时点之间的累积量额差。`--hold 1|2|3|5`，`--stop-loss 0.03|0.05|0.07|off`，`--allocation equal|fixed`，`--weight`、`--max-exposure`、`--participation` 均用小数比例。`--commission-bps`、`--slippage-bps` 用基点，`--minimum-fee`、`--initial-cash` 用元。`--min-amount-yi` 用亿元，`--index-ma 0|5|20` 用严格上日上证，`--min-sector-pct` 用截止前申万二级行业剔除个股后的涨幅中位数，单位为百分点。字段未知不能通过所需过滤。详见 `backtest run --help`。
- 默认日期簇抽样种子 1212。默认 48 组参数，单次最多 128 组。`--train-days` 与 `--test-days` 分别覆盖 6、3 个连续开放日，可在配置中修改。验证不使用随机拆分。次日入场至少需要持有日数加 2 个开放日，默认 3 日验证窗只能核对持有 1 日，其他 36 组滚动窗过短。6 日训练窗也不足持有 5 日。此配置用于展示短样本的断点，充分检验全部持有期时训练和验证各至少要 7 个开放日，并额外预留充分样本。跨界、未退出、无成交和缺源单列。研究均值不扣费，组合统计计入滑点与显性费用。
- 退出码 2 为请求、依赖或文件错误。运行已归档但缺数据、来源失败或估值中断时返回 3。其他情况也须核对 `status`、`coverage`、`execution_status` 和报告。历史档案的部分覆盖不会被完整成交状态覆盖。

### 网格计分边界

每一窗都要核对用户选取的策略、时段和未跨界信号日。归档缺失、跳过、冲突、部分、缺排名或名单时不计分。核验后确实零候选可以保留。`window_too_short` 是长度不足，`signal_gap` 是原始槽位证据不足，`no_signal` 是没有入选，两者都与无成交分开。任何诊断性模拟值都不能替代 `eligible_return`。训练参数只取有至少两次平仓的完整窗，训练后固定到下一验证窗。验证后量度相邻稳定区间，不能用其结果改选当窗参数。规则等价项和成交完全相同的轴不能充当稳定性证据。首版仅核成交覆盖的历史网格如仍在本地会显示为 `superseded`，不参与结论。

## 输出

`manifest.json` 记录策略、历史规则、代码提交和摘要、框架版本、输入指纹、参数、成交假设、种子及逐文件摘要。`inputs.json` 列出相对证据路径和只读 SQLite 投影指纹。`batches.json` 保存原批次元信息，`data_coverage.json` 逐槽分列状态、来源、反馈缺口、过滤缺失、成交缺口和越界信号。`study.json` 是全量分组和本次参数入选的独立研究，`metrics.json` 区分信号与组合，`optimization.json` 仅在网格实验生成。Parquet 表包括信号、标签、候选角色、对局、订单、成交、权益、持仓与净值。`report.html` 与 `report.md` 离线可读。

同源同参重放比较 `result_sha256`。该摘要覆盖结构化结果与输入清单，不含本次编号和显示层。清单自身的 `seal` 只用于检测意外改写，无外部签名保证。历史源若已丢失或更新，指纹可以发现差异，不能替代原始数据备份。

## 盘后策略与多策略组合

`daily-leaders` 回放通过同日摘要、覆盖、输入、全量历史模型映射、角色证据降级、最终筛选和计数校验的每日最票候选稿。主名单保留原模型名次，备选仅在候选表留证。不代表老师观点、人工确认或真实交易。跨日补稿和同日多版本分别记录。另查 `daily-leaders/readiness` 的同日停发回执。

`trend-leader` 只读取趋势复盘证据中的当日启动，跟踪与失效项保留在原样本。`emotion-leader` 只读取情绪自动新增二连板，对照同日涨停表，排除前二晋级、纯人工及标记日期冲突。没有不可变发布回执时，使用同日文件最后写入与证据可用时间的较晚者。情绪名单即使核对成功仍只列部分证据。两种策略都不读当前池反推历史。

含盘后策略时默认 `--cohort all`，组合仅支持 `next-window`。相同代码不叠加预算。若显式纳入部分名单，合并结果只能作为敏感性实验。回放参数示例如下。

```sh
scripts/project-python -B scripts/main.py backtest run --strategy daily-leaders --strategy board-break --start 2026-11-26 --end 2026-12-11 --engine rqalpha --cohort all --source-root /Users/alyx/tradeSystem --input-by USER --no-push --json
```

## 工作台与 HTTP

已有 React 路由 `/backtest`，FastAPI 统一挂接至 `/api/backtest`。若只看回测工作台，可在项目根目录运行以下命令，访问 [本机工作台](http://127.0.0.1:8765/backtest)。该预览只注册回测能力，停止服务用 Ctrl+C。

```sh
npm ci --prefix web --ignore-scripts --no-audit --no-fund
npm run build --prefix web
scripts/project-python -B scripts/tools/backtest_workbench.py --source-root /Users/alyx/tradeSystem --port 8765
```

- `GET /api/backtest/strategies` 返回本地策略、回放版本、时段和安装版本。`GET /api/backtest/runs?limit=50` 返回清单列表，核验范围为清单本身。
- `POST /api/backtest/runs` 接收 `{"input_by":"USER","job":{"strategies":["board-break"],"operation":"run","start":"2026-11-26","end":"2026-12-11","engine":"rqalpha","params":{"cohort":"pk","top_k":3}}}`。`operation` 也可设为 `optimize` 并传 `grid`，此时省略 `engine` 自动选择 `rqalpha`。请求整体限 1 MiB，拒绝重复字段和非有限数值。仅服务器指定数据根。内部启动隔离标准 CLI，`--config -` 只接受 1 MiB 内的 JSON 标准输入，不接收配置路径、可执行命令、推送或目录字段。单个应用进程串行运行，忙时返回 409。收到 201 表示已核对本次新建实验、身份、配置、全部文件摘要、结果状态与退出码，须再核 `status` 和数据缺口。连接中断先查记录，避免重复提交。
- `GET /api/backtest/runs/{run_id}` 返回逐文件核验后的摘要、参数、版本、分组、覆盖、组合表和滚动验证摘要。`GET /api/backtest/runs/{run_id}/report` 打开同一份离线 HTML。`GET /api/backtest/compare?runs=ID1&runs=ID2` 使用与 CLI 相同的核验及可比性判定。
- 仅支持回环连接、本机请求域和本机页面来源。只在受信任的本机使用，不经反向代理对外发布。回测详情和 HTML 不输出请求者、原模型提示词、账户或真实账本。Agent 执行研究使用 CLI。
