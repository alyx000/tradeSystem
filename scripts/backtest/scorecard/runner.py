"""成绩单 CLI 的唯一写入口。无行情客户端、推送器或业务库迁移。"""

from __future__ import annotations

from contextlib import closing
from datetime import date, datetime
from pathlib import Path
from types import SimpleNamespace

from db.connection import get_readonly_connection

from ..data.calendar import TZ, local, stamp
from ..data.history import open_days
from ..data.point_in_time import Market
from ..registry import strategies
from ..reports import archive
from ..service import actor_name
from . import storage
from .build import assemble


def window(source, day, lookback):
    dbpath = Path(source).resolve() / "data/trade.db"
    if not dbpath.is_file():
        raise ValueError("找不到本地 data/trade.db")
    with closing(get_readonly_connection(dbpath)) as db:
        db.execute("BEGIN")
        rows = list(
            db.execute(
                "SELECT is_open FROM trade_calendar WHERE exchange='SSE' AND date=?",
                (day,),
            )
        )
        if len(rows) != 1 or rows[0][0] not in (0, 1):
            raise ValueError("SSE 日历缺失、重复或状态异常")
        if rows[0][0] == 0:
            return []
        return open_days(
            SimpleNamespace(db=db, track=lambda *_a, **_kw: None), day, lookback
        )


def run(source, output, day, lookback, actor, names=None, *, now=None):
    actor = actor_name(actor)
    now = stamp(now) if now else datetime.now(TZ)
    if date.fromisoformat(day).isoformat() != day or day > now.date().isoformat():
        raise ValueError("成绩日期格式错误或尚未到来")
    if type(lookback) is not int or not 1 <= lookback <= 250:
        raise ValueError("回看开放日数需在 1 到 250 之间")
    all_names = [model.name for model in strategies()]
    if names is None:
        names = all_names
    if not names or len(set(names)) != len(names) or set(names) - set(all_names):
        raise ValueError("策略为空、重复或未接入")
    days = window(source, day, lookback)
    if not days or now < local(day, "15:00"):
        return {
            "status": "skipped",
            "date": day,
            "local_only": True,
            "reason": "当日 SSE 休市" if not days else "尚未收盘",
        }
    request = {
        "input_by": actor,
        "date": day,
        "lookback": lookback,
        "strategies": list(names),
        "standard": lookback == 36 and names == all_names,
    }
    with storage.lock(output):
        code = archive.code_identity()
        with Market(source, days[0], day) as market:
            if market.days != days:
                raise RuntimeError("计算期间开放日历变化")
            doc, samples = assemble(
                market, names, min(now, local(day, "23:59:59.999999"))
            )
            sources = {"inputs": market.inputs, "gaps": market.gaps}
        if code != archive.code_identity():
            raise RuntimeError("计算期间源码变化，未发布")
        return storage.publish(output, request, code, sources, doc, samples, now)
