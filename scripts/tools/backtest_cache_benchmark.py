"""在临时目录把旧日线表投影到 Parquet，对比相同逐日聚合。回测从不依赖临时缓存。"""

from __future__ import annotations

import argparse
import json
import resource
import sys
from contextlib import closing
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from time import perf_counter

import duckdb
import numpy as np
import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
from backtest.engines.vectorbt_engine import simultaneous
from db.connection import get_readonly_connection

TABLE = "weekly_dip_daily_bars"
COLUMNS = "trade_date,ts_code,open,high,low,close,vol,amount,adj_factor"


def timed(operation):
    times = []
    for _ in range(6):
        start = perf_counter()
        result = operation()
        times.append((perf_counter() - start) * 1000)
    return result, {
        "first_ms": round(times[0], 2),
        "warm_median_ms": round(median(times[1:]), 2),
    }


def compare(source):
    with (
        TemporaryDirectory() as tmp,
        closing(get_readonly_connection(source / "data/trade.db")) as db,
        duckdb.connect(":memory:") as sql,
    ):
        db.execute("BEGIN")
        sql.execute("SET threads=1")
        path = Path(tmp) / "quotes.parquet"
        schema = pa.schema(
            [
                (k, pa.string() if i < 2 else pa.float64())
                for i, k in enumerate(COLUMNS.split(","))
            ]
        )
        start = perf_counter()
        rows = 0
        with pq.ParquetWriter(path, schema, compression="zstd") as writer:
            cursor = db.execute(f"SELECT {COLUMNS} FROM {TABLE}")
            while block := cursor.fetchmany(32768):
                writer.write_table(
                    pa.Table.from_arrays(
                        [pa.array(a) for a in zip(*block)], schema=schema
                    )
                )
                rows += len(block)
        stats = {
            "rows": rows,
            "size_mib": round(path.stat().st_size / 2**20, 2),
            "build_s": round(perf_counter() - start, 2),
        }

        def arrow():
            table = pq.read_table(
                path, columns=["trade_date", "close", "adj_factor"], use_threads=False
            )
            values = table.append_column(
                "check", pc.multiply(table["close"], table["adj_factor"])
            )
            result = values.group_by("trade_date", use_threads=False).aggregate(
                [("check", "count"), ("check", "sum")]
            )
            return sorted(zip(*(c.to_pylist() for c in result.columns)))

        query = "SELECT trade_date,COUNT(close*adj_factor),SUM(close*adj_factor) FROM {} GROUP BY trade_date ORDER BY trade_date"
        baseline, stats["sqlite"] = timed(lambda: list(db.execute(query.format(TABLE))))
        for name, reader in [
            ("pyarrow", arrow),
            (
                "duckdb",
                lambda: sql.execute(
                    query.format("read_parquet(?)"), [str(path)]
                ).fetchall(),
            ),
        ]:
            result, stats[name] = timed(reader)
            if len(result) != len(baseline) or any(
                a[0] != b[0]
                or a[1] != b[1]
                or not np.isclose(a[2], b[2], rtol=1e-11, atol=1e-8)
                for a, b in zip(baseline, result)
            ):
                raise ArithmeticError(name + " 与 SQLite 聚合不一致")
        pairs = db.execute(
            f"SELECT open,close FROM {TABLE} WHERE open>0 AND close>0 ORDER BY trade_date,ts_code LIMIT 10000"
        ).fetchall()
        _, stats["vectorbt_pairs"] = timed(
            lambda: simultaneous(list(map(tuple, pairs)))
        )
        stats["signals"] = len(pairs)
        stats["days"] = len(baseline)
        stats["peak_mib"] = round(
            resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
            / (2**20 if sys.platform == "darwin" else 1024),
            1,
        )
        return stats


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-root", type=Path, default=ROOT)
    print(
        json.dumps(
            compare(parser.parse_args().source_root.resolve()), ensure_ascii=False
        )
    )
