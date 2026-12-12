"""日收盘净值、完整平仓和明确拒单。未完成估值不公布区间收益。"""

from __future__ import annotations

import math
from collections import defaultdict
from statistics import mean, stdev

from ..execution.rules import money

SESSIONS = 242
RISK_MIN = 20
ANNUAL_MIN = 120


def _returns(nav, initial, period):
    grouped = defaultdict(list)
    for row in nav:
        d = row["day"]
        key = {
            "months": d[:7],
            "quarters": f"{d[:4]} Q{(int(d[5:7]) - 1) // 3 + 1}",
            "years": d[:4],
        }[period]
        grouped[key].append(row)
    out = []
    last = initial
    for key, rows in grouped.items():
        out.append(
            {
                "period": key,
                "days": len(rows),
                "start": rows[0]["day"],
                "end": rows[-1]["day"],
                "return": rows[-1]["nav"] / last - 1 if last else None,
            }
        )
        last = rows[-1]["nav"]
    return out


def _closed(trades):
    pnl = defaultdict(float)
    closed = []
    for t in trades:
        if t["side"] == "sell":
            pnl[t["signal_id"]] += t["realized"]
            if t["closed"]:
                closed.append((money(pnl.pop(t["signal_id"])), t["hold"]))
    wins = [v for v, _ in closed if v > 0]
    losses = [-v for v, _ in closed if v < 0]
    streak = longest = 0
    for v, _ in closed:
        streak = streak + 1 if v < 0 else 0
        longest = max(streak, longest)
    return {
        "round_trips": len(closed),
        "win_rate": len(wins) / len(closed) if closed else None,
        "profit_factor": sum(wins) / sum(losses) if wins and losses else None,
        "payoff": mean(wins) / mean(losses) if wins and losses else None,
        "max_losing_streak": longest if closed else None,
        "avg_hold": mean(d for _, d in closed) if closed else None,
    }


def evaluate(market, result, params):
    nav = result.equity
    fills = result.trades
    orders = result.orders
    capital = money(params.initial_cash)
    complete = (
        bool(nav)
        and result.status != "invalid"
        and all(row["nav"] is not None for row in nav)
    )
    supported = complete and bool(fills)
    output = {
        "status": result.status,
        "days": len(nav),
        "initial_cash": capital,
        "final_cash": nav[-1]["cash"] if complete else None,
        "final_equity": nav[-1]["nav"] if complete else None,
        "selected": result.selected,
        "pending": len(result.pending),
        "open_positions": len(result.positions),
        "orders": len(orders),
        "trades": len(fills),
        "rejected": sum(not o["filled"] for o in orders),
        "partial_fills": sum(o["status"] == "partial" for o in orders),
        "failure_rate": sum(not o["filled"] for o in orders) / len(orders)
        if orders
        else None,
        **{
            label: money(sum(t[key] for t in fills))
            for label, key in (
                ("fees", "cost"),
                ("commission", "commission"),
                ("tax", "tax"),
                ("transfer", "transfer"),
                ("slippage", "slippage"),
            )
        },
        **_closed(fills),
        **dict.fromkeys(
            (
                "total_return",
                "annualized",
                "max_drawdown",
                "sharpe",
                "sortino",
                "calmar",
                "turnover",
                "utilization",
                "excess",
                "benchmark_return",
            )
        ),
        "months": [],
        "quarters": [],
        "years": [],
        "warnings": [],
    }
    notes = output["warnings"]
    if not complete:
        notes.append(
            "持仓权益或估值不完整，停止报告区间收益。订单、费用及平仓数仅计停止前。"
        )
    if not fills:
        notes.append("没有成交，组合收益和交易统计不可计算。")
    if len(nav) < RISK_MIN:
        notes.append("不足 20 个开放日，不计算夏普和 Sortino。")
    if len(nav) < ANNUAL_MIN:
        notes.append("不足 120 个开放日，不计算年化收益和 Calmar。")
    if output["round_trips"] < 5:
        notes.append("完整平仓不足五笔，胜率和盈亏统计只作记账核对。")
    if result.positions:
        notes.append("期末仍有持仓，按可核实收盘价计值，未假设强制平仓。")
    if result.status == "partial":
        notes.append("输入有缺口，收益仅对应可核实成交，可能有选择偏差。")
    if nav:
        previous = market.shift(nav[0]["day"], -1)
        prices = [market.benchmark(previous)] + [
            market.benchmark(x["day"]) for x in nav
        ]
        if all(prices):
            output["benchmark_return"] = prices[-1] / prices[0] - 1
            for x, price in zip(nav, prices[1:], strict=True):
                x["benchmark"] = capital * price / prices[0]
        else:
            notes.append("上证指数缺严格同窗收盘价，基准及超额留空。")
    if not supported:
        return output
    returns = [x["return"] for x in nav]
    final = nav[-1]["nav"]
    drawdown = min(x["drawdown"] for x in nav)
    output.update(
        total_return=final / capital - 1,
        max_drawdown=drawdown,
        utilization=mean(x["exposure"] for x in nav)
        if all(x["exposure"] is not None for x in nav)
        else None,
        turnover=sum(t["amount"] for t in fills) / mean(x["nav"] for x in nav)
        if mean(x["nav"] for x in nav) > 0
        else None,
    )
    if output["benchmark_return"] is not None:
        output["excess"] = output["total_return"] - output["benchmark_return"]
    if len(nav) >= ANNUAL_MIN:
        annual = (final / capital) ** (SESSIONS / len(nav)) - 1
        output.update(
            annualized=annual, calmar=annual / abs(drawdown) if drawdown < 0 else None
        )
    if len(nav) >= RISK_MIN:
        risk = stdev(returns)
        downside = math.sqrt(mean(min(0, r) ** 2 for r in returns))
        scale = mean(returns) * math.sqrt(SESSIONS)
        output.update(
            sharpe=scale / risk if risk else None,
            sortino=scale / downside if downside else None,
        )
    for period in ("months", "quarters", "years"):
        output[period] = _returns(nav, capital, period)
    return output
