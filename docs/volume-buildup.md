# 大金重工类量价观察：近五日形态

2026-11-17 用户确认回看最近 5 个交易日，并允许 A 阶段第三根为高低点同时上移的阴线。规则版本：`recent-five-raised-range-hs-no-limit-down-2026-11-17`。

## 2026-12-13 新增 C 组，涨停后高量换手与缩量整理

C 组独立于 A/B。按各开放日已验的沪深非 ST 底稿逐日扫描，取最近 5 个开放日并集，标明今日、仅历史、待核与跌停排除。成交量用于描述换手活跃程度。首版研究阈值未做样本外验证。

1. 取最近一次真实收盘涨停 L，基准为 L 前 20 个开放日原始均量。L 后紧邻 3 个开放日的量均不低于基准，三日均量至少为基准的 2 倍。第 2、3 日各自较前一日最多缩量 20%。
2. 从高量期最后一日起比较，其后连续 2 至 5 个开放日成交量严格递减。末日量不高于高量期均量 70%，收盘低于高量期最高收盘。自 L 之后每一天的最低价均不低于 L 日低点，价格按同一前复权坐标比较。新收盘涨停重新计时。缺日不平移，缺限价、行情、因子保留待核。
3. 既有日更在 `final_comparison.prepare` 读取逐日核验的归档，调用 [C 组规则](../scripts/tools/volume_buildup/stage_c.py)。正式入口沿用下节交付和审计。短卡、完整报告、逐股明细及合并回执单列 C，原 A/B 计数和名额优先不变。短卡有空位时选连续缩量最久的当日 C，再按高量倍数降序和代码升序。历史 C 只在明细与完整报告中逐股展开。
4. [回测成绩单](backtest/scorecard.md)分别列当日原档 `limit-contraction` 与历史复算 `limit-contraction-close`。重复命中按日记录，不计入原 A 组首次命中统计。历史预览命令只写按摘要命名的本地附件。

```sh
(cd scripts && ./project-python -B -m tools.volume_buildup.final_comparison --run-dir ../data/reports/volume-buildup/runs/2026-12-11 --input-by USER)
```

## 2026-12-13 钉钉短卡与量能跟踪

A/B 筛选条件不变。首屏前三行列当日 A 组的三日成交量递增只数、其中连续至少两日达 2 倍只数和 B 组的涨停后缩量只数。日量倍数为当天成交量除以各自此前 20 个开放日均量，连续天数最多核 10 日，达到上限标“至少”。统一使用最近 30 个 SSE 开放日，缺日、无效量和重复日期留缺。

- 当日最多点名三只。A 组分别展示 5 日量倍数相对申万二级中位数最高者和连续达 2 倍最久者，附板内排名和持续天数。同股合并，并列列数量。B 组展示最近涨停事件的回调量。
- 同一申万二级有至少两只 A 组股票时，列出命中最多的板块和占 A 组的比例，另列可比成分股的 5 日量倍数中位数。5 日量倍数为最近 5 日均量除以此前 20 日均量。并列板块列数量，未分类单独保留。
- 近 5 个开放日中仅历史命中且今日已核验不满足的股票，列总数和当日日量仍达 2 倍的只数。从达标者中选日量倍数前两只和连续最久者，重合时按日量倍数补至最多三只。箭头比较原始成交量与上一开放日的变化。历史 B 结构失效和待核标记继续保留。
- 上期只取严格上一开放日已核验短卡点名的 A 股，报告连续放量中断情况。退出 A 组本身不代表放量中断。上期文案失败时，仅可从唯一、已确认送达且绑定同一归档的授权预览恢复重点。证据不全时列待核。
- 反重力只在程序核验后的等义短句中选词。新文案生成失败或返回不合规时整份丢弃，使用已验证的固定模板，记录 `verified_template` 和失败类别。已有缓存漂移、事实、日期或摘要验证异常时停止发送。行情和行业部分覆盖继续显示。

完整报告另列 C 组，并保留 A/B 两个阶段的逐股名单、五日历史、同板块量能持续性对照，以及可核验的首次命中后 1／3／5 个开放日的同业相对涨幅和最大回撤。筛选口径沿用下节，阈值尚未回测。

仓库中的 `tools.volume_buildup` 使用已经采集和验证的研究底稿。当天的严格版底稿与验证须由同一版代码生成。以下命令从仓库根目录运行，`DAY` 为北京时间今天的开放日，且当日行情已归档。

```sh
(
  cd scripts || exit 1
  RUN="../data/reports/volume-buildup/runs/${DAY}"
  ./project-python -B -m tools.volume_buildup.enrich --run-dir "$RUN" --input-by codex_automation &&
  ./project-python -B -m tools.volume_buildup.verify_enriched --run-dir "$RUN" --input-by codex_automation &&
  ./project-python -B -m tools.volume_buildup.deliver_enriched --run-dir "$RUN" --input-by codex_automation &&
  ./project-python -B -m tools.volume_buildup.audit_tracking --run-dir "$RUN" --input-by codex_automation
)
```

准备阶段保存 `enhanced-v2/delivery-prepared.json`。核对 `phone_card`、`phone_card_validation` 和 `full_report` 后，经授权的当日发送在上面的 `deliver_enriched` 命令追加 `--send`。发送时锁内复核准备稿、证据及文案，按当日事实和正文摘要去重。送达未知时禁止重发。再用上面的 `audit_tracking` 命令追加 `--finalize`，合并真实发送回执、历史跟踪、完整名单和文案来源。送达未确认时只保存独立失败快照，保留原始证据。

历史本地预览用 `tools.volume_buildup.final_comparison`，同样传入 `--run-dir` 与 `--input-by`。预览使用固定措辞，不调用模型或发送消息。程序从本机可信归档读取输入，源代码不含调度配置、凭据、历史报告或一次性发送脚本。

## 2026-11-17 筛选口径与旧版展示

- 窗口按完整 SSE 日历取事实日及此前 4 个开放日；逐日从该日已核验归档的完整合格范围重新计算 A，不只合并旧候选。停牌、行情缺失和历史不足保留原因。
- A 前两根须阳线、收盘严格上升。第三根若为阳线，收盘仍须上升；若为阴线，前复权最高价和最低价均须严格高于第二根。十字星、任一高低点持平均不满足阴线例外。
- 原量能与涨停条件保留：三根量严格递增，各根不低于此前 20 根均量，三根均量至少为其 2 倍；近 10 根不得出现已核验的真实收盘涨停。缺涨停价时不能推断为无涨停。
- B 筛选不变，沿用各日已核验 v2 事件；历史 B 的原始结构低点保持固定，期间曾跌破就不会因后来反弹恢复。停牌或缺日使结构检查待核验。
- 按股票合并全部命中日期，显示阶段、最近出现距今几个开放日、今日是否满足、历史 B 结构状态。今日 A 或 B 有缺口且无已确认当前命中时标为待核验。
- 最终 A/B 与近五日历史并集统一排除北交所、事实日收盘跌停。盘中触及后打开或过去某日跌停不属于此次排除；当日收盘/跌停价缺失或矛盾单列待核验，不混入合格名单。排除明细与价格证据保存在附件。
- 手机稿只保留一行汇总与每股一行，分“今天仍满足”和“仅历史出现”，列名称代码、板块、阶段、最近形态日与倍数；已有当日 A 持续性数据附 5 日量倍数。保留必要缺口和旧 B 失效标记。原 v2 对照、逐日事件和详细持续性只在完整稿中保留，手机不再拼接旧名单。历史命中不等于今日成立。

## 可追踪入口与既有依赖

`scripts/tools/volume_buildup_recent.py` 只读取既有本地研究归档与交易日历，写入内容寻址的研究附件。它不采集行情、不发送消息、不写业务数据库，不新增调度。依赖原研究流程生成的 `report.json`、校验和回执、`enhanced-v2` 报告/逐票状态、日线/因子/行业/涨停价来源及各自 SHA。来源中的 pickle 只接受本机可信研究流程生成、被归档绑定并通过 SHA 核验的文件，不读取外来 pickle。

```sh
python3 scripts/tools/volume_buildup_recent.py \
  --run-dir /Users/alyx/tradeSystem/data/reports/volume-buildup/runs/2026-11-16 \
  --input-by USER
```

默认只读归档所属仓库的 `data/trade.db`，可用 `--db-path` 指定其他完整 SSE 日历库。目标日必须开放；目标日归档失败直接失败，历史日期失败逐日标 `source_failed`，该日既不贡献候选也不计入核验覆盖。旧合同仅在内容寻址历史快照 SHA 匹配时可复用。写出前后核对来源与程序 SHA，保留新规则版本和请求者；原封存报告不覆盖。

附件位于日期目录的 `enhanced-v2/recent-shapes/`，包括 JSON、摘要、完整稿、计算程序快照和校验回执。完整稿重定位全部相对链接。

## 2026-11-17 兼容安装入口

`scripts/tools/volume_buildup_prepare.py` 将同目录的 `recent_shapes.py` 设为正式模块的兼容入口，并在原 `deliver_enriched.py` 的每日发送前加入近期形态模块。须先将本版本正式模块部署到研究目录所属仓库的 `scripts/tools/`；安装器核对目标模块存在且 SHA 匹配，并在落盘前复查。安装前需要现有文件的精确 SHA，默认预览，`--apply` 才备份并原子替换。已有近期脚本须同时提供匹配的 SHA；未知交付结构、文件漂移和符号链接拒绝安装。

```sh
shasum -a 256 data/reports/volume-buildup/research/deliver_enriched.py
shasum -a 256 data/reports/volume-buildup/research/recent_shapes.py
shasum -a 256 data/reports/volume-buildup/recurring-contract.md
python3 scripts/tools/volume_buildup_prepare.py --input-by USER \
  --expected-delivery-sha256 DELIVERY_SHA \
  --expected-wrapper-sha256 WRAPPER_SHA \
  --expected-contract-sha256 CONTRACT_SHA
# 核对预览后，同一命令加 --apply 安装。
```

全新、尚无 `recent_shapes.py` 的环境省略 wrapper SHA 参数。提供合同 SHA 时追加最新规则并在 `contract-history/` 保留旧合同的内容寻址快照；省略该参数则不改合同。安装回执和旧脚本保留在 `data/reports/volume-buildup/runtime-installs/`。如需回退，使用该次备份恢复两个脚本及本次追加的合同；安装本身不会变更原调度、实际推送或已有发送账本。既有研究采集、持续性模块和补充稿渲染仍是运行前置依赖，不属于本次迁移范围。

每日交付的原当日/归档校验、持续性、分段、送达去重与未知送达禁止重发保持原行为。近期模块失败时终止日报发送，不以旧稿代替；补充稿模式保持原行为。手动验证只执行预览，不发送钉钉。

## 验证

```sh
python3 -m pytest scripts/tests/test_volume_buildup_*.py -q
make commands-check
make check-scripts
```

专项覆盖阴线严格边界、原量能/涨停门、复权、五个开放日、来源绑定、历史缺口、当前未知、旧 B 不复活、相对链接、安装备份/漂移/幂等，北交所与当日收盘跌停排除、缺价待核验、每股一行无旧名单重复，以及模拟交付成功去重、失败阻断和未知送达禁止重发；不以真实推送作为测试。
