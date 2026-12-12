"""事件时钟上共享的 A 股资金账。策略看不到结果 bar、复权价或同窗卖出款。"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import timedelta
from math import isclose

from ..data.calendar import local
from ..data.intraday import minutes
from ..registry import Signal
from .actions import validate_actions
from .rules import Fees, Fill, Quote, money, units


@dataclass
class Result:
    status: str = "complete"
    orders: list[dict] = field(default_factory=list)
    trades: list[dict] = field(default_factory=list)
    equity: list[dict] = field(default_factory=list)
    positions: list[dict] = field(default_factory=list)
    rights: list[dict] = field(default_factory=list)
    gaps: dict = field(default_factory=dict)
    pending: list[str] = field(default_factory=list)
    selected: int = 0


@dataclass
class _Lot:
    signal: Signal
    day: str
    index: int
    qty: int
    basis: float
    mark: float
    factor: float | None
    dividend: float = 0
    unlock: str = ""
    due: str = ""
    stop_pending: bool = False

    def sellable(self, day):
        # 送转待上市期间不拆分原仓与未到账部分，整笔延后。
        return self.qty if day > self.day and day >= self.unlock else 0


def _clock(m, days, signals, entry, result):
    slots = defaultdict(list)
    open_at = {}
    clock = set()
    for d in days:
        start = local(d, "09:15")
        snapshot = m.snapshot(d, "09:42")
        # 缺报价只触发一条明确失败的撮合事件，不用该时刻制造价格。
        open_at[d] = snapshot.at if snapshot else local(d, "09:44")
        clock.update((start, open_at[d], local(d, "15:00")))
    for s in signals:
        if entry == "next-window":
            day = next(
                (d for d in days if d > s.day and s.available_at <= local(d, "09:30")),
                None,
            )
            target = open_at.get(day)
        else:
            target = next(
                (
                    x
                    for x in minutes(s.day)
                    if x - timedelta(minutes=1) >= s.available_at
                ),
                None,
            )
        if not target:
            result.pending.append(s.key)
            continue
        slots[target].append(s)
        clock.add(target)
    return sorted(clock), open_at, slots


class _Account:
    def __init__(self, market, params, result, actions, days):
        self.m = market
        self.p = params
        self.r = result
        self.cash = money(params.initial_cash)
        self.holdings = {}
        self.claims = []
        self.actions = validate_actions(actions, market)
        self.indices = {d: i for i, d in enumerate(days)}
        self.fees = Fees(params.commission_bps, params.minimum_fee)
        self.peak = self.cash
        self.last_nav = self.cash
        self.capacity = 0
        self.occupied = set()

    def gap(self, key, message, *, invalid=False):
        self.r.gaps[key] = message
        if invalid or self.r.status == "invalid":
            self.r.status = "invalid"
        else:
            self.r.status = "partial"

    def _rights(self, day, code, pos):
        event = self.actions.get((code, day))
        if not event:
            return
        new = pos.qty * event.multiplier
        if not isclose(new, round(new), rel_tol=0, abs_tol=1e-7) or (
            pos.unlock and day < pos.unlock
        ):
            self.gap(f"{day}/{code}", "权益碎股或重叠事件无法结算", invalid=True)
            return
        estimated = (pos.mark - event.cash_per_share) / event.multiplier
        if estimated <= 0:
            self.gap(f"{day}/{code}", "权益事件与价格因子不一致", invalid=True)
            return
        dividend = money(pos.qty * event.cash_per_share)
        if dividend:
            self.claims.append((event.pay_day, dividend))
        self.r.rights.append(
            {
                **event.model_dump(),
                "old_qty": pos.qty,
                "new_qty": round(new),
                "receivable": dividend,
            }
        )
        pos.qty = round(new)
        pos.dividend = money(pos.dividend + dividend)
        pos.mark = estimated
        if event.multiplier != 1:
            pos.unlock = event.listing_day

    def morning(self, day):
        self.windows = {}
        self.before = {code: (p.mark, p.factor) for code, p in self.holdings.items()}
        self.occupied = set(self.holdings)
        for code, pos in self.holdings.items():
            if not pos.due and self.indices[day] - pos.index >= self.p.hold:
                pos.due = "hold"
            if pos.stop_pending and not pos.due:
                pos.due = "stop"
            self._rights(day, code, pos)
            if self.r.status == "invalid":
                return
        self.cash = money(
            self.cash + sum(value for when, value in self.claims if when <= day)
        )
        self.claims = [(when, v) for when, v in self.claims if when > day]
        # 预算只用前收市值和已到款现金。同一日卖出所得不再参与新开仓。
        old = self.r.equity[-1]["market_value"] if self.r.equity else 0
        self.capacity = money(
            max(0, min(self.cash, self.last_nav * self.p.max_exposure - old))
        )

    def _fill(self, ts, match, s, side, qty, budget, window):
        day = ts.date().isoformat()
        state = self.m.status(day, s.code)
        if not state or state.suspended is None or not state.listed:
            return Fill(reason="缺同日证券状态"), True
        if state.suspended:
            return Fill(
                reason="临时停牌，时段不明" if state.partial_halt else "全天停牌"
            ), state.partial_halt
        if state.down is None or state.up is None:
            return Fill(reason="无可核实的当日限价"), True
        if side == "buy":
            prior = self.m.shift(day, -1)
            known = (
                self.m.asof(local(day, "09:15")).status(prior, s.code)
                if prior
                else None
            )
            if not known or known.st is None or not known.listed:
                return Fill(reason="缺盘前可知的上日 ST 或上市状态"), True
            if known.st:
                return Fill(reason="实验排除上一开放日 ST 开仓"), False
        if not window:
            return Fill(reason="缺可验证的成交窗口"), True
        if window.begin < s.available_at or window.end != ts:
            return Fill(reason="信号或窗口时点异常"), True
        prices = [window.start_price, window.price, window.last]
        if min(prices) < state.down - 1e-6 or max(prices) > state.up + 1e-6:
            return Fill(reason="区间价超出历史限价"), True
        if (
            side == "buy"
            and max(prices) >= state.up - 0.005
            or side == "sell"
            and min(prices) <= state.down + 0.005
            or min(prices) >= state.up - 0.005
            or max(prices) <= state.down + 0.005
        ):
            return Fill(reason="触及不利限价或一字封板"), False
        quote = Quote(s.code, window.price, window.volume, state.down, state.up)
        return match(quote, side, qty, budget), False

    def order(self, ts, match, s, side, qty, trigger, budget=0, blocked=""):
        day = ts.date().isoformat()
        minute = side == "buy" and self.p.entry == "minute"
        window = (
            self.m.first_minute(day, s.code, s.available_at)
            if minute
            else self.m.opening(day, s.code)
        )
        if blocked:
            fill, missing = Fill(reason=blocked), False
        else:
            fill, missing = self._fill(ts, match, s, side, qty, budget, window)
        oid = len(self.r.orders) + 1
        if missing:
            self.gap(f"{day}/{oid}/{s.code}", fill.reason)
        order = {
            "order_id": oid,
            "strategy": s.strategy,
            "signal_id": s.key,
            "code": s.code,
            "day": day,
            "at": ts.isoformat(),
            "available_at": s.available_at.isoformat(),
            "side": side,
            "qty": qty,
            "trigger": trigger,
            "filled": fill.filled,
            "reason": fill.reason,
            "price": fill.price,
            "cost": fill.cost,
            "status": "rejected"
            if not fill.filled
            else "partial"
            if fill.filled < qty
            else "filled",
            "window_start": window.begin.isoformat() if window else None,
            "budget": budget,
            "window_volume": window.volume if window else None,
            "base_vwap": window.price if window else None,
            "source": window.source if window else None,
        }
        self.r.orders.append(order)
        if not fill.filled:
            return
        self.windows[s.code] = (window, fill.price)
        amount = money(fill.price * fill.filled)
        realized = hold = None
        closed = False
        if side == "buy":
            cost = money(amount + fill.cost)
            if (
                cost > budget
                or cost > self.cash
                or cost > self.capacity
                or s.code in self.holdings
            ):
                raise ArithmeticError("成交超出预算或重复开仓")
            self.holdings[s.code] = _Lot(
                s,
                day,
                self.indices[day],
                fill.filled,
                cost,
                fill.price,
                None,
            )
            self.cash = money(self.cash - cost)
            self.capacity = money(self.capacity - cost)
            self.occupied.add(s.code)
        else:
            pos = self.holdings[s.code]
            if fill.filled > pos.sellable(day):
                raise ArithmeticError("超过 T+1 可卖数量")
            hold = self.indices[day] - pos.index
            fraction = fill.filled / pos.qty
            basis, dividend = (
                money(pos.basis * fraction),
                money(pos.dividend * fraction),
            )
            realized = money(amount - fill.cost - basis + dividend)
            self.cash = money(self.cash + amount - fill.cost)
            pos.basis = money(pos.basis - basis)
            pos.dividend = money(pos.dividend - dividend)
            pos.qty -= fill.filled
            closed = pos.qty == 0
            if closed:
                del self.holdings[s.code]
        if self.cash < 0:
            raise ArithmeticError("负现金")
        self.r.trades.append(
            {
                **order,
                "qty": fill.filled,
                "commission": fill.commission,
                "tax": fill.tax,
                "transfer": fill.transfer,
                "slippage": money(
                    (fill.price - window.price)
                    * fill.filled
                    * (1 if side == "buy" else -1)
                ),
                "realized": realized,
                "hold": hold,
                "amount": amount,
                "closed": closed,
                "cash_after": self.cash,
            }
        )

    def exit(self, ts, match):
        day = ts.date().isoformat()
        for code, pos in sorted(self.holdings.items()):
            if not pos.due:
                continue
            allowed = pos.sellable(day)
            self.order(
                ts,
                match,
                pos.signal,
                "sell",
                pos.qty,
                pos.due,
                blocked="" if allowed == pos.qty else "T+1 或送转股份未上市",
            )

    def enter(self, ts, match, picks):
        if not picks:
            return
        target = (
            self.capacity / len(picks)
            if self.p.allocation == "equal"
            else self.p.initial_cash * self.p.weight
        )
        # 先冻结整个窗口。拒单或只成交部分也不能影响同窗其它委托。
        remaining = self.capacity
        reserved = set(self.occupied)
        plan = []
        for s in sorted(
            picks, key=lambda s: (s.available_at, s.rank or 10**6, s.strategy, s.code)
        ):
            budget = money(min(remaining, target))
            qty = units(s.code, budget / s.price)
            blocked = (
                "当日已有该代码敞口"
                if s.code in reserved
                else "预算不足最小下单单位"
                if not qty
                else ""
            )
            if not blocked:
                remaining = money(remaining - budget)
                reserved.add(s.code)
            plan.append((s, qty, budget, blocked))
        for s, qty, budget, blocked in plan:
            self.order(ts, match, s, "buy", qty, "signal", budget, blocked)

    def _audit_day(self, day):
        # 收盘后独立核对，包含刚刚卖清的证券。不得回写或改变当日委托。
        for code in sorted(self.before.keys() | self.holdings.keys()):
            factor = self.m.factor(day, code)
            if not factor:
                self.gap(f"{day}/{code}", "权益因子缺失", invalid=True)
                return
            if code in self.before:
                mark, old = self.before[code]
                event = self.actions.get((code, day))
                if not event and not isclose(factor, old, abs_tol=1e-10, rel_tol=1e-10):
                    self.gap(
                        f"{day}/{code}",
                        "权益因子变化，缺登记与实际到账事件",
                        invalid=True,
                    )
                    return
                if event and not isclose(
                    (mark - event.cash_per_share) / event.multiplier,
                    mark * old / factor,
                    abs_tol=0.011,
                    rel_tol=0,
                ):
                    self.gap(f"{day}/{code}", "权益事件与价格因子不一致", invalid=True)
                    return
            if code in self.holdings:
                self.holdings[code].factor = factor
            state = self.m.status(day, code)
            bar = self.m.daily(day, code)
            if (
                state
                and state.suspended
                and not state.partial_halt
                and bar
                and bar.volume > 0
            ):
                self.gap(f"{day}/{code}", "全天停牌与日线正成交量矛盾", invalid=True)
                return
            if code in self.windows:
                window, price = self.windows[code]
                if (
                    not bar
                    or window.volume > bar.volume
                    or window.volume * window.price > bar.amount + 1
                    or any(
                        v < bar.low - 0.005 or v > bar.high + 0.005
                        for v in (window.start_price, window.price, window.last, price)
                    )
                ):
                    self.gap(
                        f"{day}/{code}", "成交窗口与同日日线行情无法核对", invalid=True
                    )
                    return

    def close(self, day):
        if self.r.status != "invalid":
            self._audit_day(day)
        if self.r.status == "invalid":
            self.r.equity.append(
                {
                    "day": day,
                    "nav": None,
                    "cash": None,
                    "market_value": None,
                    "receivable": None,
                    "return": None,
                    "drawdown": None,
                    "sellable": None,
                    "exposure": None,
                }
            )
            return
        for code, pos in self.holdings.items():
            bar = self.m.daily(day, code)
            if not bar:
                state = self.m.status(day, code)
                if not state or not state.suspended or state.partial_halt:
                    self.gap(
                        f"{day}/{code}", "持仓缺收盘价，无法证明全天停牌", invalid=True
                    )
                    return self.close(day)
                continue
            tomorrow = self.m.shift(day, 1)
            if tomorrow and bar.available > local(tomorrow, "09:15"):
                self.gap(
                    f"{day}/{code}", "收盘证据未及时到达，次日预算不可用", invalid=True
                )
                return self.close(day)
            pos.mark = bar.close
            if (
                tomorrow
                and self.p.stop_loss
                and pos.mark * pos.qty + pos.dividend
                <= pos.basis * (1 - self.p.stop_loss)
            ):
                pos.stop_pending = True
        value = money(sum(pos.qty * pos.mark for pos in self.holdings.values()))
        accrued = money(sum(x for _, x in self.claims))
        nav = money(value + self.cash + accrued)
        self.peak = max(nav, self.peak)
        self.r.equity.append(
            {
                "day": day,
                "nav": nav,
                "cash": self.cash,
                "receivable": accrued,
                "market_value": value,
                "return": nav / self.last_nav - 1,
                "drawdown": nav / self.peak - 1,
                "exposure": value / nav if nav else None,
                "sellable": sum(p.sellable(day) for p in self.holdings.values()),
            }
        )
        self.last_nav = nav


def simulate(market, signals, params, *, actions=(), days=None):
    from ..engines.rqalpha_engine import replay

    days = list(market.days if days is None else days)
    if not days or days != [d for d in market.days if days[0] <= d <= days[-1]]:
        raise ValueError("模拟区间必须使用连续开放日")
    selected, missing = params.select([s for s in signals if s.day in days])
    result = Result(selected=len(selected))
    account = _Account(market, params, result, actions, days)
    if missing:
        account.gap("filter", f"过滤字段不完整 {len(missing)} 人次")
    clock, opening, entries = _clock(market, days, selected, params.entry, result)

    def dispatch(ts, match):
        day = ts.date().isoformat()
        if account.r.status != "invalid":
            if ts == local(day, "09:15"):
                account.morning(day)
            if ts == opening[day]:
                account.exit(ts, match)
            account.enter(ts, match, entries[ts])
        if ts == local(day, "15:00"):
            account.close(day)

    replay(clock, dispatch, account.fees, params.participation, params.slippage_bps)
    result.positions = [
        {
            "code": s,
            "entry_day": p.day,
            "qty": p.qty,
            "basis": p.basis,
            "mark": p.mark if result.status != "invalid" else None,
            "signal_id": p.signal.key,
            "exit_pending": p.due or ("stop" if p.stop_pending else None),
        }
        for s, p in account.holdings.items()
    ]
    return result
