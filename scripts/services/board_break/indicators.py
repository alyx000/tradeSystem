"""断板反包打分层指标纯函数：前复权 / MACD DIF / 近10日涨幅 / 250日区间分位。

口径写死保证可复现（spec 打分层设计，v4 D12/D13 增量）：
- 前复权：以候选 bars 末根（T 日）为基准归一，`price * factor / factor_T`；
  factors 缺 T 日、或存在 bars 日期在 factors 中找不到对应因子（对不齐）→ 返回 None，
  不得用未复权价硬算（spec「复权因子获取失败→该票涨幅/MACD/位置三维度整体标缺失」）。
- MACD：下沉为 `utils.pattern.macd_state` 的薄封装（EMA12/EMA26 手写循环，seed=首根 close，
  对齐 pandas `adjust=False` 语义，不引入 pandas 依赖）；`len < MIN_BARS_INDICATOR`（120）标缺失。
- 近10日涨幅：含断板日 `close[T]/close[T-10]-1`，`len < 11` 标缺失。
- 250日区间分位：末 250 根 `min(low)/max(high)`，`range_high<=range_low` 或任一关键值
  非有限数 → missing；样本 120-249 根为降级样本（`state="degraded"`），<120 为缺失。
"""
from __future__ import annotations

import math

from services.board_break import constants as C
from utils.pattern import macd_state
from utils.qfq import apply_qfq  # noqa: F401  （下沉到 utils 供三个服务共用，此处 re-export 保持既有 import 路径）


def macd_dif(closes: list[float]) -> float | None:
    """DIF = EMA12 - EMA26，EMA seed=首根 close（`adjust=False` 语义）。

    形态篇（teacher_notes#444）引入 pattern-scan 后，MACD 下沉到 `utils.pattern.macd_state`
    统一持有：两处各写一份 EMA 递推必然口径漂移，而 DIF 是 board-break 的打分输入。
    本地 `C.MIN_BARS_INDICATOR` 门槛保留不动——它同时约束 `position_250d` 的分位样本，
    语义不止 MACD warm-up。与 `pattern.MIN_BARS_MACD` 当前同为 120；将来若分叉，
    两道门槛叠加即取更严者，只会多标缺失，不会把样本不足当成有效 DIF（fail-closed）。
    """
    if len(closes) < C.MIN_BARS_INDICATOR:
        return None
    return macd_state(closes)["dif"]


def gain_10d(closes: list[float]) -> float | None:
    """(close[T] / close[T-10] - 1) * 100，含断板日，需 >= 11 根。"""
    if len(closes) < 11:
        return None
    base = closes[-11]
    if base is None or base == 0:
        return None
    result = (closes[-1] / base - 1) * 100
    # 派生除法溢出守卫（门2 S2 R3）：有限输入也可能溢出为 inf，宁缺失不出伪 ok
    return result if math.isfinite(result) else None


def ma_bias(closes: list[float], n: int) -> float | None:
    """close_T 相对末 n 根均线的乖离率（%）；样本不足 / 均线非正 / 溢出 → None。

    [事实] 展示项不入模计分（constants.BIAS_MA_* 注释有回看依据）；
    输入应为前复权 close（apply_qfq 产物，已保证有限正数），此处守卫为纯函数容错契约。
    """
    if len(closes) < n:
        return None
    ma = sum(closes[-n:]) / n
    if not math.isfinite(ma) or ma <= 0:
        return None
    result = (closes[-1] / ma - 1) * 100
    return result if math.isfinite(result) else None


def position_250d(bars: list[dict]) -> dict:
    """250日区间分位：`(close_T - min(low)) / (max(high) - min(low))`（末250根）。"""
    n = len(bars)
    if n < C.MIN_BARS_INDICATOR:
        return {"value": None, "state": "missing", "bar_count": n}

    window = bars[-C.POSITION_BARS:]
    lows = [b.get("low") for b in window if b.get("low") is not None]
    highs = [b.get("high") for b in window if b.get("high") is not None]
    close_t = bars[-1].get("close")
    if not lows or not highs or close_t is None:
        return {"value": None, "state": "missing", "bar_count": n}

    range_low = min(lows)
    range_high = max(highs)
    if not all(math.isfinite(v) for v in (range_low, range_high, close_t)):
        return {"value": None, "state": "missing", "bar_count": n}
    if range_high <= range_low:
        return {"value": None, "state": "missing", "bar_count": n}

    value = (close_t - range_low) / (range_high - range_low)
    if not math.isfinite(value):
        return {"value": None, "state": "missing", "bar_count": n}  # 派生除法溢出守卫（门2 S2 R3）
    state = "full" if n >= C.POSITION_BARS else "degraded"
    return {"value": value, "state": state, "bar_count": n}


# 原 _ema 随 macd_dif 一并下沉到 utils/pattern.py（`_ema_series`，本文件已无调用者）。
# 原 _to_float 随 apply_qfq 一并下沉到 utils/qfq.py（本文件已无调用者）。
# 留在这里会让人以为 board_break 还有一套独立的数值清洗，改 utils 那份时误判影响面。
