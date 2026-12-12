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


def grid_returns(columns: list[dict[str, float]]) -> list[float | None]:
    """每组参数一列，每个有结果的日期投入一个单位。无杠杆、无复利的研究对照。"""
    import vectorbt as vbt

    days = sorted({d for values in columns for d in values})
    if not days:
        return [None] * len(columns)
    prices = np.ones((len(days) * 2, len(columns)))
    orders = np.zeros_like(prices)
    for i, day in enumerate(days):
        for j, col in enumerate(columns):
            if day in col:
                prices[i * 2 + 1, j] = 1 + col[day]
                orders[i * 2 : i * 2 + 2, j] = (1, -1)
    if not np.all(np.isfinite(prices) & (prices > 0)):
        raise ValueError("网格收益窗异常")
    pf = vbt.Portfolio.from_orders(
        prices,
        size=orders,
        init_cash=len(days) + 1.0,
        fees=0,
        slippage=0,
        cash_sharing=False,
        allow_partial=False,
        raise_reject=True,
    )
    pnl = np.atleast_1d(pf.total_profit())
    if not np.allclose(pnl, [sum(c.values()) for c in columns], atol=1e-10, rtol=1e-10):
        raise ArithmeticError("VectorBT 参数列与逐日收益不符")
    return [
        float(total) / len(col) if col else None
        for total, col in zip(pnl, columns, strict=True)
    ]
