# 本地选型与实测

[判断] 研究层采用 VectorBT 1.0.0，事件组合采用 RQAlpha 6.5.1。两者都以**个人本机非商业研究**为使用边界。两项许可均有额外限制，不能按标准 Apache 或宽松开源许可推定可商用。依赖不进生产清单。Qlib 仅在隔离比较中调用，不部署模型、数据服务或 RD-Agent。

## 版本和维护情况

[事实] 核实于 2026-12-12 上海时间。链接指向官方仓库、文档、许可证和 PyPI 发行历史。提交为检查时默认分支 HEAD 前 12 位，与发行包可能不同。下列仓库均未归档。更新时间不能保证兼容性。

| 候选与官方发行页 | 最新发行日 | 默认分支与提交日 | 许可核查及依赖实测 |
| --- | --- | --- | --- |
| [VectorBT 1.2.2](https://pypi.org/project/vectorbt/1.2.2/) | 2026-11-28 | [16eae937db92](https://github.com/polakowo/vectorbt/commit/16eae937db92) 11-28 | [Apache 2.0 附 Commons Clause](https://github.com/polakowo/vectorbt/blob/master/LICENSE.md) 限制基于其主要价值的有偿提供。1.0.0 wheel 同样含条款。新版要求 NumPy ≥2.4.6、Pandas ≥3.0.3，约束求解失败。独立新栈可运行。[1.0.0](https://pypi.org/project/vectorbt/1.0.0/) 可用原 NumPy、Pandas，但自动选择 Plotly 7.2.0 实测导入失败，模板仍引用 scattermapbox，锁定 6.9.0 后通过。没有使用 PRO |
| [RQAlpha 6.5.1](https://pypi.org/project/rqalpha/6.5.1/) | 2026-12-10 | [4384c20ad791](https://github.com/ricequant/rqalpha/commit/4384c20ad791) 12-10 | [项目许可证](https://github.com/ricequant/rqalpha/blob/master/LICENSE) 和源码头有非商业限制，组织及商业用途须先核实授权，PyPI Apache 标签不充分。3.12 环境使用 NumPy ≥2，Pandas <4。本机从 sdist 构建成功。无 RQData、RQAlpha Plus |
| [Qlib 0.9.7](https://pypi.org/project/pyqlib/0.9.7/) | 2025-08-15 | [8a1650373148](https://github.com/microsoft/qlib/commit/8a1650373148) 2026-12-07 | [MIT](https://github.com/microsoft/qlib/blob/main/LICENSE)。cp312 universal2。基础包可装，含重型 MLflow 等依赖，强化学习可选依赖有额外约束，本次未启用 |
| [Hikyuu 3.0.3](https://pypi.org/project/hikyuu/3.0.3/) | 2026-12-08 | [c6115eca7441](https://github.com/fasiondog/hikyuu/commit/c6115eca7441) 12-11 | [仓库许可](https://github.com/fasiondog/hikyuu/blob/master/LICENSE) 和 wheel 内 LICENSE.txt 为 Apache 2.0，PyPI 元数据 MIT 有分歧，复用前需澄清。macOS 11+ arm64 原生包。没有依赖增强插件 |
| [Backtrader 1.9.78.123](https://pypi.org/project/backtrader/1.9.78.123/) | 2023-04-19 | [b853d7c90b67](https://github.com/mementum/backtrader/commit/b853d7c90b67) 2023-04-19，最近推送 2024-08-19 | [GPLv3+](https://github.com/mementum/backtrader/blob/master/LICENSE)。纯 Python，可与现有环境同用。分发时须单独评估许可义务 |
| [NautilusTrader 1.231.0](https://pypi.org/project/nautilus_trader/1.231.0/) | 2026-08-02 | [dc22ac046773](https://github.com/nautechsystems/nautilus_trader/commit/dc22ac046773) 12-12 | [LGPLv3+](https://github.com/nautechsystems/nautilus_trader/blob/develop/LICENSE)。3.12–3.14，本次 wheel 要求 macOS 26 arm64、Pandas ≥2.3.3 和 PyArrow ≥25。老系统要重新验证 |

## 源码取舍

[事实] 六者都可接本地数据，支持多标的与分钟级表达。下表列可核查的入口及本项目需要补足的部分。未把支持频率等同于拥有历史行情。并行列为源码能力和可行路径。下方六个项目的性能数字为单进程单案例。另有[单进程与双进程网格对照](validation.md)，不推算理论加速倍数。

| 框架 | 数据、账户与多策略 | 交易限制与解释 | 参数实验 |
| --- | --- | --- | --- |
| [VectorBT Portfolio](https://vectorbt.dev/api/portfolio/base/) | [base.py](https://github.com/polakowo/vectorbt/blob/master/vectorbt/portfolio/base.py) 的 from_orders / from_signals / from_order_func 支持日分钟矩阵和分组共享资金 | [nb.py](https://github.com/polakowo/vectorbt/blob/master/vectorbt/portfolio/nb.py) 订单和记录可回读。A 股解禁、停复牌和权益需自建，限无资金竞争的信号层 | 广播、分块和进程隔离。向量化不保证多核并行 |
| [RQAlpha 数据源](https://rqalpha.readthedocs.io/zh-cn/latest/development/data_source.html) | [Executor](https://github.com/ricequant/rqalpha/blob/master/rqalpha/core/executor.py) 发布跨日与分钟事件，按策略标识共享单个现金账。进程内环境单例需隔离 | [BarMatcher](https://github.com/ricequant/rqalpha/blob/master/rqalpha/mod/rqalpha_mod_sys_simulation/matcher/bar_matcher.py) 和 [BaseMatcher](https://github.com/ricequant/rqalpha/blob/master/rqalpha/mod/rqalpha_mod_sys_simulation/matcher/base.py) 用真实证券对象、原生订单、限价、成交量、滑点、资金及 Trade 事件。自有账簿按股日核 T+1、权益、费用及退出。未运行默认 bundle、线上 mod 或完整系统账户 | 事件矩阵按参数逐个执行。单例用锁保护，扩展时可按进程分离 |
| [Qlib 策略文档](https://github.com/microsoft/qlib/blob/main/docs/component/strategy.rst) | [Exchange](https://github.com/microsoft/qlib/blob/main/qlib/backtest/exchange.py) 可覆盖 get_quote_from_qlib，Position 管现金，SimulatorExecutor 支持分层执行 | 原生限价表达式、量、整手、成本，需治理复权因子、真实卖出时点及交易规则切换。模型与执行证据路径长 | 适合多因子工作流、滚动训练和并行任务，本期信号样本不足 |
| [Hikyuu 文档](https://hikyuu.readthedocs.io/zh-cn/latest/) | [System.cpp](https://github.com/fasiondog/hikyuu/blob/master/hikyuu_cpp/hikyuu/trade_sys/system/System.cpp) 的 KData、runMoment 与多系统组合 | [TradeManager.cpp](https://github.com/fasiondog/hikyuu/blob/master/hikyuu_cpp/hikyuu/trade_manage/TradeManager.cpp) 含资金、交易清单、updateWithWeight。自定义数据与权益时点仍要适配，底层 C++ 调试边界更深 | 原生分析和多系统批跑，有潜力。当前未证明在本项目端到端更优 |
| [Backtrader Cerebro](https://www.backtrader.com/docu/cerebro/) | [cerebro.py](https://github.com/mementum/backtrader/blob/master/backtrader/cerebro.py) 绑定多个 DataFeed、策略和 Broker | [bbroker.py](https://github.com/mementum/backtrader/blob/master/backtrader/brokers/bbroker.py) 的 _try_exec_market、_execute、filler 容易跟踪，A 股限制和权益需较多扩展 | optstrategy、多进程，旧发行和 GPL 给维护及分发带来额外约束 |
| [Nautilus 回测](https://nautilustrader.io/docs/latest/concepts/backtesting/) | [引擎](https://github.com/nautechsystems/nautilus_trader/blob/develop/crates/backtest/src/engine.rs) 管交易场所、instrument、data 和多个策略 | [撮合](https://github.com/nautechsystems/nautilus_trader/blob/develop/crates/execution/src/matching_engine/orders.rs) 事件细致，需自建 A 股制度与订单流映射，本地缺成体系的逐笔、队列与盘口 | 独立引擎进程适合批跑，数据和环境成本高 |

## 真机 PoC

[事实] Python 3.12.10，macOS 26.3.1，Apple Silicon arm64。每个子进程独立 HOME、临时目录及 NumPy 线程设置，阻止 Python socket 外联。不加载用户配置。六个项目七次测试，含 VectorBT 两个版本。项目栈为 NumPy 2.0.2 和 Pandas 2.3.3，新栈 2.5.5 和 3.1.2。四个环境均通过依赖检查。

固定样本取 600000.SH 的 2026-12-01 至 12-11 九日原始报价和限价，仅用事先确定的两次开盘，12-02 的 10.17 元和 12-11 的 10.42 元各 100 股。独立计算价差 25.00 元。每案创建对象后执行一次，再重复 5 次取中位，逐次核毛差额，忽略交易成本以统一比较。计时不含父进程读盘，载入列含导入与准备，RSS 为进程最高驻留内存。启动、JIT、动态库与机器负载会影响耗时。

| 环境及测试边界 | 毛差额元 | 载入秒 | 首次毫秒 | 热中位毫秒 | 峰值 MiB |
| --- | ---: | ---: | ---: | ---: | ---: |
| VectorBT 1.0.0 矩阵下单 | 25 | 7.048 | 8565.711 | 4.261 | 381.7 |
| VectorBT 1.2.2 新栈 | 25 | 7.005 | 5876.377 | 1.711 | 385.4 |
| RQAlpha 原生事件与订单，取税费前成交价差 | 25 | 0.557 | 1.444 | 0.252 | 123.3 |
| Backtrader PandasData 次开盘 | 25 | 0.397 | 1.930 | 0.679 | 118.5 |
| Qlib 本地行情 Exchange + Position | 25 | 3.406 | 48.548 | 1.881 | 210.9 |
| Hikyuu KRecord + TradeManager，指定价记账 | 25 | 22.040 | 0.933 | 0.131 | 323.6 |
| Nautilus 引擎，真实开盘价映射为测试事件 | 25 | 2.343 | 26.958 | 0.943 | 240.7 |

[判断] 上表只能确认固定订单的兼容性和数量级，测试覆盖不同，不据此排引擎名次。Nautilus 的一手事件量只是测试协议，未宣称有对应真实逐笔。RQAlpha 的低层接口依赖版本，升级须重验。原生拒单会产生 logbook 的 warn 弃用提示，保留测试记录，无真实发送。

## 存储对照

[事实] `backtest_cache_benchmark.py` 在临时目录按九列导出 260 日、1,421,108 行认证日线，压缩后 40.52 MiB，构建 4.60 秒。按交易日统计行数及 close × adj_factor 之和，仅作数值核对，未将其作为决策价格。三路逐日相等，热运行中位分别为 SQLite 389.38 ms、PyArrow 58.84 ms、单线程 DuckDB 26.66 ms。首次为 297.60、2237.60、45.29 ms。同进程向 VectorBT 提交 10,000 对真实开收盘价独立列，首次 6013.57 ms，热中位 8.37 ms，合计进程峰值 529.4 MiB。

[判断] 反复全表汇总可考虑按来源摘要、字段、可用时点和版本构建 Parquet。逐股查询、首次建表和短窗收益并未证明会同等提速。本期不迁库，不把临时投影当作新事实源。

在已安装研究依赖的独立工作树复核选型，以下三套额外环境只用于比较。脚本不会创建生产任务。

```sh
uv pip install --python .runtime/python/current/bin/python -c scripts/requirements.txt duckdb==2.0.1 backtrader==1.9.78.123
for env in compare latest qlib; do
  uv venv --seed --python .runtime/python/current/bin/python ".runtime/python/$env"
done
uv pip install --python .runtime/python/compare/bin/python -c scripts/requirements.txt numpy pandas hikyuu==3.0.3 nautilus_trader==1.231.0
uv pip install --python .runtime/python/latest/bin/python vectorbt==1.2.2 numpy==2.5.5 pandas==3.1.2
uv pip install --python .runtime/python/qlib/bin/python -c scripts/requirements.txt numpy pandas pyqlib==0.9.7
scripts/project-python -B scripts/tools/backtest_benchmark.py --source-root /Users/alyx/tradeSystem
scripts/project-python -B scripts/tools/backtest_cache_benchmark.py --source-root /Users/alyx/tradeSystem
```
