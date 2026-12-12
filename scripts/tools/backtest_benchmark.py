"""隔离引擎在同一经校验日线样本的固定订单。仅用于选型，非交易策略。"""

from __future__ import annotations

import argparse
import json
import os
import platform
import resource
import statistics
import subprocess
import sys
import tempfile
import time
from datetime import datetime
from importlib.metadata import version
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
CASES = {
    "vectorbt": ("current", "vectorbt"),
    "latest": ("latest", "vectorbt"),
    "rqalpha": ("current", "rqalpha"),
    "backtrader": ("current", "backtrader"),
    "qlib": ("qlib", "pyqlib"),
    "hikyuu": ("compare", "hikyuu"),
    "nautilus": ("compare", "nautilus_trader"),
}
CODE = "600000.SH"


def sample(root):
    from services.dated_market_archive import read_source

    result = []
    for i in (1, 2, 3, 4, 7, 8, 9, 10, 11):
        day = f"2026-12-{i:02}"
        folder = root / "data/reports/volume-buildup/runs" / day
        manifest = json.loads((folder / "report.json").read_bytes())

        def one(file, method, source, folder=folder, manifest=manifest, day=day):
            rows, _ = read_source(
                folder, manifest, day, file, method, "tushare:" + source
            )
            (row,) = [r for r in rows if r["ts_code"] == CODE]
            if row["trade_date"] != day.replace("-", ""):
                raise ValueError("行情日期错位")
            return row

        bar = one("cache/market.pkl", "get_market_daily_quotes", "daily")
        limit = one(f"limits-{day}.pkl", "get_stock_limit_prices", "stk_limit")
        result.append(
            dict(
                day=day,
                amount=bar["amount"] * 1000,
                volume=round(100 * bar["vol"]),
                up=limit["up_limit"],
                down=limit["down_limit"],
                **{k: bar[k] for k in ("open", "close", "high", "low")},
            )
        )
    return result


def prepare(case, rows):
    import pandas as pd

    df = pd.DataFrame(rows).set_index("day")
    df.index = pd.to_datetime(df.index)
    n = len(rows)
    if case in ("vectorbt", "latest"):
        import vectorbt as vbt

        def run():
            orders = pd.Series(0.0, index=df.index)
            orders.iloc[1], orders.iloc[-1] = 100, -100
            pf = vbt.Portfolio.from_orders(
                df.close,
                size=orders,
                price=df.open,
                init_cash=10000,
                cash_sharing=False,
                raise_reject=True,
            )
            return float(pf.total_profit())

        return run
    if case == "rqalpha":
        from backtest.engines.rqalpha_engine import replay
        from backtest.execution.rules import Fees, Quote

        clock = [
            datetime.fromisoformat(r["day"] + "T09:30:00").replace(
                tzinfo=ZoneInfo("Asia/Shanghai")
            )
            for r in rows
        ]

        def run():
            pnl = []

            def trade(ts, match):
                i = clock.index(ts)
                if i not in (1, n - 1):
                    return
                r = rows[i]
                f = match(
                    Quote(CODE, r["open"], r["volume"], r["down"], r["up"]),
                    "buy" if i == 1 else "sell",
                    100,
                    10000,
                )
                pnl.append(f.price * f.filled * (-1 if i == 1 else 1))

            replay(clock, trade, Fees(), 0.01, 0)
            return sum(pnl)

        return run
    if case == "backtrader":
        import backtrader as bt

        class Fixed(bt.Strategy):
            def next(self):
                if len(self) == 1:
                    self.buy(size=100)
                if len(self) == n - 1:
                    self.sell(size=100)

        def run():
            engine = bt.Cerebro(stdstats=False)
            engine.adddata(bt.feeds.PandasData(dataname=df))
            engine.addstrategy(Fixed)
            engine.run()
            return engine.broker.getvalue() - 10000

        return run
    if case == "qlib":
        from qlib.backtest.decision import Order
        from qlib.backtest.exchange import Exchange
        from qlib.backtest.high_performance_ds import PandasQuote
        from qlib.backtest.position import Position
        from qlib.config import C

        C.set_region("cn")

        class Local(Exchange):
            def get_quote_from_qlib(self):
                self.trade_w_adj_price = False
                q = df[["open", "close", "volume"]].add_prefix("$")
                q["$factor"] = 1.0
                q["limit_buy"] = df.open >= df.up
                q["limit_sell"] = df.open <= df.down
                self.quote_df = pd.concat({CODE: q}, names=["instrument", "datetime"])

        def run():
            ex = Local(
                codes=[CODE],
                deal_price="$open",
                open_cost=0,
                close_cost=0,
                min_cost=0,
                quote_cls=PandasQuote,
                limit_threshold=0.10,
            )
            position = Position(cash=10000)
            for i, side in ((1, Order.BUY), (-1, Order.SELL)):
                t = df.index[i]
                ex.deal_order(Order(CODE, 100, side, t, t), position=position)
            return position.get_cash() - 10000

        return run
    if case == "hikyuu":
        import hikyuu as hku

        stock = hku.Stock("SH", "600000", "浦发银行")
        stock.min_trade_number = 100
        records = [
            hku.KRecord(
                hku.Datetime(int(r["day"].replace("-", ""))),
                r["open"],
                r["high"],
                r["low"],
                r["close"],
                r["amount"],
                r["volume"],
            )
            for r in rows
        ]
        stock.set_krecord_list(records)

        def run():
            tm = hku.crtTM(records[0].datetime, 10000, hku.TC_Zero())
            tm.buy(records[1].datetime, stock, records[1].open, 100)
            tm.sell(records[-1].datetime, stock, records[-1].open, 100)
            return tm.current_cash - 10000

        return run
    if case == "nautilus":
        from nautilus_trader.backtest.engine import BacktestEngine
        from nautilus_trader.config import BacktestEngineConfig, LoggingConfig
        from nautilus_trader.model.currencies import CNY
        from nautilus_trader.model.data import TradeTick
        from nautilus_trader.model.enums import (
            AccountType,
            AggressorSide,
            OmsType,
            OrderSide,
        )
        from nautilus_trader.model.identifiers import InstrumentId, Symbol, TradeId
        from nautilus_trader.model.instruments import Equity
        from nautilus_trader.model.objects import Money, Price, Quantity
        from nautilus_trader.trading.strategy import Strategy

        iid = InstrumentId.from_str("600000.XSHG")
        stock = Equity(
            iid,
            Symbol("600000"),
            CNY,
            2,
            Price.from_str("0.01"),
            Quantity.from_int(100),
            0,
            0,
        )
        ticks = []
        # 仅映射日线开盘价到固定一手的测试事件，未声称观察到逐笔成交量。
        for i, r in enumerate(rows):
            ts = int(pd.Timestamp(r["day"] + "T09:30:00+08:00").value)
            ticks.append(
                TradeTick(
                    iid,
                    Price(r["open"], 2),
                    Quantity.from_int(100),
                    AggressorSide.NO_AGGRESSOR,
                    TradeId(str(i)),
                    ts,
                    ts,
                )
            )

        class Fixed(Strategy):
            def on_start(self):
                self.amounts = []
                self.subscribe_trade_ticks(iid)

            def on_trade_tick(self, tick):
                i = int(str(tick.trade_id))
                if i in (1, n - 1):
                    side = OrderSide.BUY if i == 1 else OrderSide.SELL
                    self.submit_order(
                        self.order_factory.market(
                            instrument_id=iid,
                            order_side=side,
                            quantity=Quantity.from_int(100),
                        )
                    )

            def on_order_filled(self, event):
                sign = -1 if event.order_side == OrderSide.BUY else 1
                self.amounts.append(sign * float(event.last_px) * float(event.last_qty))

        def run():
            engine = BacktestEngine(
                BacktestEngineConfig(
                    logging=LoggingConfig(bypass_logging=True), run_analysis=False
                )
            )
            try:
                engine.add_venue(
                    iid.venue,
                    OmsType.NETTING,
                    AccountType.CASH,
                    [Money(10000, CNY)],
                    base_currency=CNY,
                )
                engine.add_instrument(stock)
                engine.add_data(ticks)
                strategy = Fixed()
                engine.add_strategy(strategy)
                engine.run()
                return sum(strategy.amounts)
            finally:
                engine.dispose()

        return run
    raise ValueError(case)


def worker(case):
    def block(event, args):
        if event in ("socket.connect", "socket.getaddrinfo", "socket.sendto"):
            raise PermissionError("回测禁止外联")

    sys.addaudithook(block)
    rows = json.load(sys.stdin)
    started = time.perf_counter()
    run = prepare(case, rows)
    load = time.perf_counter() - started
    times = []
    expected = round((rows[-1]["open"] - rows[1]["open"]) * 100, 2)
    for _ in range(6):
        t = time.perf_counter()
        pnl = round(float(run()), 4)
        times.append((time.perf_counter() - t) * 1000)
        if pnl != expected:
            raise ArithmeticError(f"{pnl} vs {expected}")
    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / (
        1024**2 if sys.platform == "darwin" else 1024
    )
    print(
        "BENCH",
        json.dumps(
            {
                "case": case,
                "version": version(CASES[case][1]),
                "python": platform.python_version(),
                "machine": platform.machine(),
                "numpy": version("numpy"),
                "pandas": version("pandas"),
                "gross": pnl,
                "setup_s": round(load, 3),
                "first_ms": round(times[0], 3),
                "warm_ms": round(statistics.median(times[1:]), 3),
                "rss_mib": round(rss, 1),
            }
        ),
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-root", type=Path, default=ROOT)
    parser.add_argument("--cases", nargs="+", choices=CASES, default=list(CASES))
    parser.add_argument("--worker", choices=CASES)
    args = parser.parse_args()
    if args.worker:
        worker(args.worker)
        return
    rows = sample(args.source_root.resolve())
    failures = 0
    for case in args.cases:
        envname = CASES[case][0]
        python = ROOT / ".runtime/python" / envname / "bin/python"
        if not python.exists():
            raise FileNotFoundError(f"缺选型环境 {envname}")
        with tempfile.TemporaryDirectory(prefix="backtest-probe-") as tmp:
            env = {
                "PATH": os.environ["PATH"],
                "HOME": tmp,
                "HKU_START_SPOT": "0",
                "MPLBACKEND": "Agg",
                "NUMBA_CACHE_DIR": tmp,
                "MPLCONFIGDIR": tmp,
                "OPENBLAS_NUM_THREADS": "1",
                "OMP_NUM_THREADS": "1",
                "LANG": "en_US.UTF-8",
            }
            p = subprocess.run(
                [str(python), "-IB", __file__, "--worker", case],
                input=json.dumps(rows),
                cwd=tmp,
                env=env,
                text=True,
                check=False,
                capture_output=True,
                timeout=240,
            )
            output = [
                line for line in p.stdout.splitlines() if line.startswith("BENCH ")
            ]
            if p.returncode or not output:
                print(case, "failed", p.returncode, p.stderr[-1200:], file=sys.stderr)
                failures += 1
            else:
                print(output[-1][6:], flush=True)
    if failures:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
