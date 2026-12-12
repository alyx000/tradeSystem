"""严重异常波动反馈观察的阈值与口径常量。

事件源是交易所严重异常波动公告（Tushare `stk_high_shock`，由 `cmd_post` 的
`post_extended` 每日落进 `raw_interface_payloads`）。本模块只做「触发之后走成什么样」
的事实统计，不判断成因、不给操作建议。调口径只改这里，analyzer / collector 不内联魔法数。
"""

RAW_INTERFACE_NAME = "stk_high_shock"

# 默认只看「10 个交易日累计涨幅偏离 100%」这一类。交易所同一接口下还有跌幅类
# （-50% / -70%）与「N 次同向异动」类，语义完全不同，混在一张表里统计会把
# 涨出来的和跌出来的样本平均掉，故默认单一 reason，需要时用 --reason 显式切换。
DEFAULT_REASON = "连续10个交易日内收盘价格涨幅偏离值累计达100%"

# 回看窗口：60 个自然日 ≈ 40 个交易日，既能覆盖「刚触发还没走完」的增量样本，
# 也能让最早那批走满 T+10 后仍留在统计里，两类同时可见。
DEFAULT_LOOKBACK_DAYS = 60

# 反馈观察的收盘口径地平线（触发日之后的第 N 个**交易日**，停牌不计入）。
HORIZONS = (1, 3, 5, 10)

# 窗口对齐统计只用走满 max(HORIZONS) 的样本，避免「才走 1 天」的样本
# 把「窗口内最低收盘」拉成接近 0 的假象。
FULL_WINDOW = max(HORIZONS)

# 逐票行情取数范围：需覆盖触发日往前若干根（定位触发日 bar）与触发日之后 FULL_WINDOW
# 根。lookback 窗口最长 + 触发后 10 个交易日，取 lookback + 40 自然日缓冲足够；
# 起点再往前留 30 自然日，保证触发日本身一定落在序列内（含长假）。
QUOTE_LEAD_DAYS = 30
QUOTE_TAIL_DAYS = 0

REPORT_DIR = "data/reports/shock-feedback"
