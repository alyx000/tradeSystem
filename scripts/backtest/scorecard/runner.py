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
from ..registry import strategies, strategy, validate_scorecard_strategies
from ..reports import archive
from ..service import actor_name
from ..signals import playback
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


def run(
    source, output, day, lookback, actor, names=None, *, now=None, sync_signals=False
):
    actor = actor_name(actor)
    now = stamp(now) if now else datetime.now(TZ)
    if date.fromisoformat(day).isoformat() != day or day > now.date().isoformat():
        raise ValueError("成绩日期格式错误或尚未到来")
    if type(lookback) is not int or not 1 <= lookback <= 250:
        raise ValueError("回看开放日数需在 1 到 250 之间")
    all_names = [model.name for model in strategies()]
    if names is None:
        names = all_names
    validate_scorecard_strategies(names)
    if not names or len(set(names)) != len(names):
        raise ValueError("策略为空、重复或未接入")
    if sync_signals and (
        lookback != 36
        or names != all_names
        or Path(source).resolve() != archive.ROOT
        or Path(output).resolve() != archive.OUTPUT
    ):
        raise ValueError("信号历史库只接受本机全部模型 36 个开放日的标准成绩")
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
        "standard": False,
    }
    with storage.lock(output):
        code = archive.code_identity()
        asof = min(now, local(day, "23:59:59.999999"))

        def publish(db=None, *, expected=None, context=None, outcomes=None):
            with Market(source, days[0], day) as market:
                if market.days != days:
                    raise RuntimeError("计算期间开放日历变化")
                books = playback.load(market, names, asof=asof, db=db)
                request["standard"] = (
                    lookback == 36
                    and names == all_names
                    and market.root == archive.ROOT
                    and market.signal_source == playback.SOURCE
                    and all(
                        f"sqlite:signals:{day}:{name}:{stage}" in market.inputs
                        for name in names
                        for stage in strategy(name).stages
                    )
                )
                doc, samples = assemble(market, names, asof, books=books)
                if db is not None:
                    playback.require(doc["signals"] == expected, "与成绩单信号计数不符")
                    playback.require(doc["context"] == context, "计分期间市场环境变化")
                    for row in samples:
                        label = outcomes[row["day"], row["code"]]
                        playback.require(
                            all(
                                row[k][h] == label[k][h]
                                for k in ("returns", "states")
                                for h in row[k]
                            ),
                            "计分期间反馈行情变化",
                        )
                sources = {
                    "inputs": market.inputs,
                    "gaps": market.gaps,
                    "signal_source": market.signal_source,
                }
                if code != archive.code_identity():
                    raise RuntimeError("计算期间源码变化，未发布")
                result = storage.publish(
                    output,
                    request,
                    code,
                    sources,
                    doc,
                    samples,
                    now,
                    defer=db is not None,
                )
                return dict(result, signal_source=market.signal_source)

        if not sync_signals:
            return publish()
        from ..signals.sync import update

        return update(source, output, actor, now, asof, days, names, publish)
