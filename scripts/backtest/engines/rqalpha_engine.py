"""RQAlpha 6.5.1 原生事件循环、证券、订单、成交回报和撮合器。无行情客户端。"""

from __future__ import annotations

import warnings
from collections.abc import Callable
from datetime import datetime, timedelta
from decimal import ROUND_CEILING, ROUND_FLOOR, Context, Decimal, localcontext
from functools import lru_cache
from threading import RLock
from types import SimpleNamespace

from backtest.execution.rules import Fees, Fill, Quote, lot, money, units

# 6.5.1 的 api_stock 在导入时会把当前 Decimal 精度设成 10。
# 不能影响调用方、其它 API 请求或独立对账器。
with localcontext():
    from rqalpha.const import INSTRUMENT_TYPE, MATCHING_TYPE, POSITION_EFFECT, SIDE
    from rqalpha.core.events import EVENT, Event
    from rqalpha.core.executor import Executor
    from rqalpha.environment import Environment
    from rqalpha.interface import TransactionCost
    from rqalpha.mod.rqalpha_mod_sys_simulation.matcher.bar_matcher import (
        DefaultBarMatcher,
    )
    from rqalpha.model.instrument import Instrument
    from rqalpha.model.order import MarketOrder, Order

_LOCK = RLock()
Match = Callable[[Quote, str, int, float], Fill]


@lru_cache(maxsize=6000)
def _instrument(code):
    minimum, _, board = lot(code)
    return Instrument(
        {
            "type": "CS",
            "order_book_id": code,
            "board_type": board,
            "round_lot": minimum,
            "contract_multiplier": 1,
        }
    )


class _Source:
    """已闭合的原始可成交区间。预先向下取整参与率上限，余量由原生 matcher 逐单扣减。"""

    def __init__(self, clock, participation):
        self.clock = clock
        self.participation = Decimal(str(participation))
        self.previous = {}
        self.quotes = {}

    def events(self, start_date, end_date, frequency):
        last = None
        for now in self.clock:
            if not last or last.date() != now.date():
                if last:
                    yield Event(EVENT.AFTER_TRADING, calendar_dt=last, trading_dt=last)
                self.previous[now.date()] = last
                yield Event(EVENT.BEFORE_TRADING, calendar_dt=now, trading_dt=now)
            yield Event(EVENT.BAR, calendar_dt=now, trading_dt=now)
            last = now
        yield Event(EVENT.AFTER_TRADING, calendar_dt=last, trading_dt=last)

    def get_previous_trading_date(self, dt):
        return self.previous[dt.date()]

    def update_dt(self, dt):
        self.quotes.clear()

    def get_active_instrument(self, code, dt):
        return _instrument(code)

    def instrument_not_none(self, code):
        return _instrument(code)

    def get_tick_size(self, code):
        return 0.01

    def get_limit_up(self, code):
        return self.quotes[code].up

    def get_limit_down(self, code):
        return self.quotes[code].down

    def get_last_price(self, code):
        return self.quotes[code].price

    def get_bar(self, code, dt, frequency):
        q = self.quotes[code]
        return SimpleNamespace(close=q.price, volume=int(q.volume * self.participation))


class _Matcher(DefaultBarMatcher):
    def _get_execution_price(self, order, deal_price, open_auction):
        raw = super()._get_execution_price(order, deal_price, open_auction)
        rounding = ROUND_CEILING if order.side == SIDE.BUY else ROUND_FLOOR
        return float(
            Decimal(str(round(raw, 10))).quantize(Decimal("0.01"), rounding=rounding)
        )


class _Broker:
    def __init__(self, env, source, fees, slippage_bps):
        self.env = env
        self.source = source
        self.fees = fees
        self.report = None
        settings = SimpleNamespace(
            matching_type=MATCHING_TYPE.CURRENT_BAR_CLOSE,
            price_limit=True,
            inactive_limit=True,
            volume_limit=True,
            volume_percent=1.0,
            slippage_model="PriceRatioSlippage",
            slippage=slippage_bps / 10000,
        )
        self.matcher = _Matcher(env, settings, partial_fill_on_insufficient_cash=True)
        env.set_transaction_cost_decider(INSTRUMENT_TYPE.CS, self)
        env.event_bus.add_listener(EVENT.TRADE, self.capture)

    def calc(self, args):
        side = "buy" if args.side == SIDE.BUY else "sell"
        day = self.env.trading_dt.date().isoformat()
        return TransactionCost(
            *self.fees.calculate(day, side, args.price * args.quantity)
        )

    def capture(self, event):
        self.report = event.trade

    def match(self, quote, side, quantity, cash):
        code = quote.code
        if (
            quantity <= 0
            or side not in ("buy", "sell")
            or (side == "buy" and units(code, quantity) != quantity)
        ):
            raise ValueError("订单股数或方向无效")
        if self.source.quotes.setdefault(code, quote) != quote:
            raise ValueError("同一时刻同一证券必须共享行情和成交上限")
        direction, effect = (
            (SIDE.BUY, POSITION_EFFECT.OPEN)
            if side == "buy"
            else (SIDE.SELL, POSITION_EFFECT.CLOSE)
        )
        order = Order.__from_create__(code, quantity, direction, MarketOrder(), effect)
        order.active()
        # 不冻结两次。调用方已核对可卖昨仓数量，禁止平今。
        account = SimpleNamespace(cash=cash, calc_close_today_amount=lambda *args: 0)
        self.report = None
        # RQAlpha 6.5.1 内部两处 logbook.warn 已弃用，仅忽略这条上游兼容提示。
        # 真实拒单和部分成交原因仍由 Order.message 原样保留。
        with warnings.catch_warnings():
            warnings.filterwarnings(
                "ignore",
                r"^Use warning instead$",
                DeprecationWarning,
                module=r"^rqalpha\.model\.order$",
            )
            self.matcher.match(account, order, False)
        trade = self.report
        if not trade:
            if order.filled_quantity:
                raise ArithmeticError("缺少原生成交事件")
            return Fill(reason=order.message or "未成交")
        if (
            trade.last_quantity != order.filled_quantity
            or trade.last_quantity > quantity
        ):
            raise ArithmeticError("订单与回报不符")
        fee = money(trade.transaction_cost - trade.commission - trade.tax)
        return Fill(
            int(trade.last_quantity),
            trade.last_price,
            trade.commission,
            trade.tax,
            fee,
            order.message or "",
        )


def replay(
    clock: list[datetime],
    on_bar: Callable[[datetime, Match], None],
    fees: Fees,
    participation: float,
    slippage_bps: float,
) -> None:
    if (
        not clock
        or clock != sorted(set(clock))
        or any(t.utcoffset() != timedelta(hours=8) for t in clock)
    ):
        raise ValueError("事件时钟必须为上海时间且严格递增")
    if not 0 < participation <= 1 or not 0 <= slippage_bps <= 1000:
        raise ValueError("参与率或滑点无效")
    base = SimpleNamespace(
        start_date=clock[0].date(),
        end_date=clock[-1].date(),
        frequency="1m",
        round_price=False,
    )
    with _LOCK, localcontext(Context(prec=34)):
        old = Environment._env
        try:
            env = Environment(
                SimpleNamespace(base=base, extra=SimpleNamespace(is_hold=False)), False
            )
            source = _Source(clock, participation)
            env.set_data_proxy(source)
            env.set_price_board(source)
            env.set_event_source(source)
            broker = _Broker(env, source, fees, slippage_bps)

            def dispatch(event):
                broker.matcher.update(event)
                on_bar(event.calendar_dt, broker.match)

            env.event_bus.add_listener(EVENT.BAR, dispatch)
            Executor(env).run(source)
        finally:
            Environment._env = old
