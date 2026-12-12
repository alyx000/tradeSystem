"""盘前环境仅用两个相邻开放日的独立证据。"""

import hashlib
import json
import sqlite3

import pytest
from backtest.data.point_in_time import Market
from backtest.scorecard.context import environment, sentiment

from .conftest import DAYS


def update(source, d, volume, rising, late=None):
    with sqlite3.connect(source / "data/trade.db") as db:
        raw, at = db.execute(
            "select raw_data,created_at from daily_market where date=?", (d,)
        ).fetchone()
        env = json.loads(raw)
        env["raw_data"]["breadth"].update(advance=rising, decline=5000 - rising, flat=0)
        env["raw_data"]["total_volume"].update(
            shanghai_billion=volume / 2,
            shenzhen_billion=volume / 2,
            total_billion=volume,
        )
        db.execute(
            "update daily_market set raw_data=?,created_at=? where date=?",
            (json.dumps(env), late or at, d),
        )


def add_themes(source, d, rank=1, pct=1, bad=None):
    codes = ["88" + str(1000 + i) + ".TI" for i in range(20)]
    if rank:
        codes[0], codes[rank - 1] = codes[rank - 1], codes[0]
    else:
        codes[0] = "889999.TI"
    rows = [
        {
            "rank": str(i),
            "ts_code": c,
            "name": c,
            "trade_date": d.replace("-", ""),
            "up_nums": 20,
            "cons_nums": 5,
            "pct_chg": pct,
        }
        for i, c in enumerate(codes, 1)
    ]
    if bad == "identity":
        rows[-1]["ts_code"] = rows[0]["ts_code"]
    if bad == "date":
        rows[0]["trade_date"] = "20261211"
    if bad == "rank":
        rows[1]["rank"] = "1"
    if bad == "cons":
        rows[0]["cons_nums"] = 22
    if bad == "tied":
        rows.append(dict(rows[1], ts_code="882000.TI", up_nums=19))
    if bad == "valid_tie":
        rows.append(dict(rows[1], ts_code="882000.TI"))
    if bad == "short":
        rows.pop()
    payload = json.dumps(
        {
            "interface_name": "limit_cpt_list",
            "provider": "tushare:limit_cpt_list",
            "biz_date": d,
            "params": {"trade_date": d.replace("-", "")},
            "rows": rows,
            "summary": {"row_count": len(rows)},
        }
    )
    digest = hashlib.sha256(payload.encode()).hexdigest() if bad != "hash" else "0" * 64
    with sqlite3.connect(source / "data/trade.db") as db:
        db.execute(
            "insert into raw_interface_payloads values(?,?,?,?,?,?,?,?,?)",
            (
                "limit_cpt_list",
                d,
                payload,
                digest,
                (DAYS[-1] if bad == "late" else d) + " 12:00:00",
                "success",
                "tushare:limit_cpt_list",
                len(rows),
                DAYS[-1] if bad == "biz" else d,
            ),
        )


@pytest.mark.parametrize(
    ("value", "base", "want"),
    [
        (0.2, None, "冰点"),
        (0.8, None, "高潮"),
        (0.4, 0.55, "退潮"),
        (0.41, 0.45, "分化"),
        (0.4, None, None),
        (None, 0.4, None),
    ],
)
def test_emotion(value, base, want):
    assert sentiment(value, base) == want


@pytest.mark.parametrize(
    ("rank", "pct", "strength"),
    [
        (1, 0.2, "主线强"),
        (3, 0.1, "主线强"),
        (4, 0.4, "主线分化"),
        (2, -0.1, "主线弱"),
        (0, 0.7, "主线弱"),
    ],
)
def test_fixed_prior_theme_one_per_day(source, rank, pct, strength):
    a, b, d = DAYS[:3]
    update(source, a, 12000, 3900)
    update(source, b, 13200, 1800)
    update(source, d, 8000, 4200)
    add_themes(source, a)
    add_themes(source, b, rank, pct)
    with Market(source, d, DAYS[-1]) as m:
        r = environment(m, d)
        assert r["previous"] == b and r["base"] == a and r["volume"] == "放量"
        assert r["change"] == pytest.approx(0.1) and r["emotion"] == "退潮"
        assert r["lead"] == strength and r["theme"]["code"] == "881000.TI"
        assert r["theme"]["rank"] == (rank or None)
        assert r["advance_share"] == pytest.approx(0.36)
        assert "sqlite:theme_top:" + b in m.inputs
        assert not any(d in k and "daily_market" in k for k in m.inputs)


@pytest.mark.parametrize(
    "bad", ["identity", "hash", "date", "late", "rank", "short", "cons", "tied", "biz"]
)
def test_no_theme_inference_from_incomplete_mismatched_or_late_ranking(source, bad):
    a, b, d = DAYS[:3]
    add_themes(source, a)
    add_themes(source, b, bad=bad)
    with Market(source, d, d) as m:
        result = environment(m, d)
        assert result["lead"] is None and result["volume"] == "平量"


def test_delayed_breadth_never_replaced_by_future_or_previous_nonadjacent(source):
    _a, b, d = DAYS[:3]
    update(source, b, 10000, 500, DAYS[-1] + " 05:00:00")
    with Market(source, d, d) as m:
        env = environment(m, d)
        assert env["volume"] is env["emotion"] is env["lead"] is None
        assert env["gaps"]


def test_theme_matching_tie_allowed(source):
    a, b, d = DAYS[:3]
    add_themes(source, a)
    add_themes(source, b, bad="valid_tie")
    with Market(source, d, d) as m:
        assert environment(m, d)["lead"] == "主线强"


@pytest.mark.parametrize(
    ("flag", "value"),
    [
        ("success", False),
        ("_error", "失败"),
        ("_status", "source_failed"),
        ("_success", False),
        ("partial", True),
        ("source_failed", True),
    ],
)
def test_failed_blocks_cannot_supply_environment_or_benchmark(source, flag, value):
    _a, b, d = DAYS[:3]
    update(source, b, 20000, 4500)
    with sqlite3.connect(source / "data/trade.db") as db:
        raw = db.execute(
            "select raw_data from daily_market where date=?", (b,)
        ).fetchone()[0]
        doc = json.loads(raw)
        data = doc["raw_data"]
        for block in (
            data["breadth"],
            data["total_volume"],
            data["indices"]["shanghai"],
        ):
            block[flag] = value
        db.execute(
            "update daily_market set raw_data=? where date=?", (json.dumps(doc), b)
        )
    with Market(source, d, d) as m:
        r = environment(m, d)
        assert r["volume"] is r["emotion"] is m.benchmark(b) is None
