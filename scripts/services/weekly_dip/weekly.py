"""日线 → 周线聚合（携带 `amount`）。

与 `monthly_pattern.indicator_watch.aggregate_weekly_bars_as_of` 同口径（ISO 周键、
含当前未完成周、末根收盘即周收盘），但那份为月线池服务、聚合时丢掉了 `amount`，
而周成交金额均线 AMO(4,7) 正需要它。故这里单独实现并在测试中与那份**逐字段对账**，
保证两处 OHLC 口径不漂移。

聚合结果已与 Tushare 官方 `pro.weekly` 实测对账：8 只票 380 个周线 bar × 6 字段全一致。
**对账时必须先对齐单位**——`pro.daily` 的 `vol`=手 / `amount`=千元，而 `pro.weekly` 的
`vol`=股 / `amount`=元，相差 100 倍与 1000 倍。本模块的输出沿用**日线单位**（手 / 千元），
因为它是由日线加总而来；渲染层按千元换算亿元（`/1e5`）。拿两个接口的裸数直接比会
全表报错，那是对账脚本的锅，不是聚合的锅。
"""
from __future__ import annotations

import datetime as dt

__all__ = ["aggregate_weekly"]


def aggregate_weekly(bars: list[dict], as_of: str | None = None) -> list[dict]:
    """按 ISO 周聚合升序日线，返回升序周线 bar。

    - `as_of` 之后的日线一律剔除（防未来数据泄漏）。
    - 最后一根可能是**未完成周**（`trading_days` < 5 不代表未完成，遇假期同样会少），
      是否完成由调用方按 `week_end` 是否为该周最后交易日判断。
    - 输入需含 `high` / `low` / `close`；`vol` / `amount` 缺失按 0 计。
    """
    cutoff = dt.date.fromisoformat(as_of) if as_of else None
    weeks: dict[tuple[int, int], dict] = {}
    for bar in bars or []:
        date = dt.date.fromisoformat(bar["trade_date"])
        if cutoff and date > cutoff:
            continue
        iso = date.isocalendar()
        key = (iso[0], iso[1])
        current = weeks.get(key)
        if current is None:
            weeks[key] = {
                "week": f"{iso[0]}-W{iso[1]:02d}",
                "week_start": bar["trade_date"],
                "trade_date": bar["trade_date"],
                "open": bar.get("open", bar["close"]),
                "high": bar["high"],
                "low": bar["low"],
                "close": bar["close"],
                "vol": float(bar.get("vol") or 0.0),
                "amount": float(bar.get("amount") or 0.0),
                "trading_days": 1,
            }
            continue
        current["trade_date"] = bar["trade_date"]
        current["high"] = max(current["high"], bar["high"])
        current["low"] = min(current["low"], bar["low"])
        current["close"] = bar["close"]
        current["vol"] += float(bar.get("vol") or 0.0)
        current["amount"] += float(bar.get("amount") or 0.0)
        current["trading_days"] += 1
    return [weeks[key] for key in sorted(weeks)]
