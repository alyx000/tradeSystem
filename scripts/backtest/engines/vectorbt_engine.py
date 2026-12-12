"""无资金竞争的独立信号研究。每列持有一个单位的价格相对值。"""

from __future__ import annotations

import numpy as np


def simultaneous(pairs: list[tuple[float, float]]) -> list[float]:
    """一次广播多只股票和区间。无手续费，绝不作为可执行净值。"""
    if not pairs:
        return []
    import vectorbt as vbt

    data = np.asarray(pairs, dtype=float).T
    if data.shape != (2, len(pairs)) or not np.all(np.isfinite(data) & (data > 0)):
        raise ValueError("缺价或价格无效")
    relative = data / data[0]
    orders = np.broadcast_to([[1.0], [-1.0]], relative.shape).copy()
    pf = vbt.Portfolio.from_orders(
        relative,
        size=orders,
        init_cash=1.0,
        cash_sharing=False,
        fees=0,
        slippage=0,
        allow_partial=False,
        raise_reject=True,
    )
    returns = np.atleast_1d(pf.total_return()).tolist()
    if len(pf.orders.records) != 2 * len(pairs) or not np.allclose(
        returns, relative[1] - 1, rtol=1e-10, atol=1e-12
    ):
        raise ArithmeticError("VectorBT 研究成交与独立比价不一致")
    return returns
