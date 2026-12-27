"""先导入未封存时槽，再在同一事务内从历史库回读、核对、发布成绩。"""

from contextlib import closing
from itertools import groupby

from ..config import parse_json
from ..data.calendar import local
from ..data.point_in_time import Market
from ..registry import MONITOR_REPLAYS, OFFLINE_REPLAYS, strategy
from ..reports import home
from ..scorecard import storage
from ..scorecard.context import environment
from . import build, courses, playback, store, supplements


def _spans(days):
    """将相邻的首次导入日合并，已封存历史无需重算。"""
    for (_, need), group in groupby(
        enumerate(days), key=lambda p: (p[0] - p[1][0], p[1][2])
    ):
        part = [item for _, item in group]
        yield [x[1] for x in part], need


def _key(b):
    return b["day"], b["strategy"], b["stage"]


def _identity(b):
    fields = (
        "name",
        "available_at",
        "price",
        "rank",
        "score",
        "reason",
        "evidence",
        "signal_id",
        "version",
        "cutoff",
        "observed",
    )
    return (
        tuple(b.get(k) for k in ("n", "batch", "rule", "state", "origin", "source_at")),
        {r["code"]: tuple(r.get(k) for k in fields) for r in b["rows"]},
    )


def _verify_legacy_recomputed(db, batch):
    """停止日更的复算不再重新选股。旧库无回放凭据，按原批次摘要核对。"""
    digest = db.execute(
        "select digest from current_batches where day=? and strategy=? and stage=?",
        _key(batch),
    ).fetchone()[0]
    if store.fingerprint(batch) != digest:
        # 早期复算未写 score，SQLite 回读时会把该列补成 NULL。
        for row in batch["rows"]:
            if row["score"] is None:
                del row["score"]
        playback.require(store.fingerprint(batch) == digest, "旧版复算批次摘要不符")
    # 在计算反馈前封存，避免为历史名单补填行业或构造回放证据。
    playback.canonical(batch)


def _collect(source, db, days, names, asof):
    upgrade = db.execute("pragma user_version").fetchone()[0] == store.DISPLAY_ONLY
    sealed = {}
    needed = []
    previous = {}
    for idx, day in enumerate(days):
        stored = playback._day(db, day, upgrade=upgrade)
        # 当天在晚间收尾前手动执行，暂留空缺供正式收尾核对，已验证名单始终封存。
        for b, digest in stored:
            key = _key(b)
            # 本轮会重建覆盖日的索引。停更前的暂存缺口也要原样保留。
            if (
                b["strategy"] == b["stage"]
                and (b["strategy"] == "trend-breakout" or b["strategy"] in OFFLINE_REPLAYS)
                and b["origin"] == "recomputed"
            ):
                if digest is None:
                    _verify_legacy_recomputed(db, b)
                sealed[key] = b
            elif digest is None:
                if b["n"] is not None:
                    previous[key] = _identity(b)
            elif not b.get("provisional"):
                sealed[key] = b
        # 盘中跟踪和选股共用原件校验与封存，只有 names 参与成绩单和通知核对。
        missing = tuple(
            n
            for n in (*names, *MONITOR_REPLAYS)
            if any((day, n, t) not in sealed for t in strategy(n).stages)
        )
        extra = not stored or any(not sig or _key(b) not in sealed for b, sig in stored)
        if missing or extra:
            needed.append((idx, day, (missing, extra)))
    additions = []
    for span, (models, extra) in _spans(needed):
        with Market(source, span[0], span[-1]) as m:
            playback.require(m.days == span, "开放日历发生变化")
            m.legacy_selection = frozenset(previous)
            for name in models:
                model = strategy(name)
                book = model.replay(m)
                additions.extend(build.project(m, model, book, asof))
            if extra:
                additions.extend(supplements.read(m, asof))
                additions.extend(courses.read(m, asof))
    batches = list(sealed.values())
    for b in additions:
        key = _key(b)
        if key in sealed:
            continue
        if key in previous:
            playback.require(
                _identity(b) == previous.pop(key), "旧版已核名单与原件不符，保留原库"
            )
        if b["n"] is None and asof < local(b["day"], "23:20"):
            b["provisional"] = True
        batches.append(b)
    playback.require(not previous, "旧版已核名单缺少回测凭据，保留原库")
    return sorted(batches, key=_key)


def _older(source, db, days, names, asof):
    """升级时也补齐滚动窗口外的旧头。沿用原环境和反馈，不扩大本期成绩分母。"""
    if db.execute("pragma user_version").fetchone()[0] != store.DISPLAY_ONLY:
        return {}, []
    contexts = {}
    batches = []
    for (day,) in db.execute("select distinct day from heads order by day"):
        if day in days:
            continue
        playback.require(day < days[0], "旧版日期与本次开放日历不符")
        old = db.execute(
            "select context from environment where day=? order by run desc limit 1",
            (day,),
        ).fetchone()
        playback.require(old, "旧版批次缺少同日环境")
        contexts[day] = parse_json(old[0])
        part = _collect(source, db, [day], names, asof)
        with Market(source, day, day) as m:
            build.results(m, part, asof)
        batches.extend(part)
    return contexts, batches


def update(source, output, actor, now, asof, days, names, publish):
    with closing(store.connect(output, write=True)) as db, db:
        older_context, older_batches = _older(source, db, days, names, asof)
        batches = _collect(source, db, days, names, asof)
        with Market(source, days[0], days[-1]) as m:
            playback.require(m.days == days, "开放日历发生变化")
            ctx = {d: environment(m, d) for d in days}
            outcomes = build.results(m, batches, asof)
        for b in older_batches + batches:
            playback.canonical(b)
        expected = sum(
            b["n"] or 0
            for b in batches
            if b["origin"] in ("archive", "recomputed") and b["strategy"] in names
        )

        def checked_publish(connection):
            return publish(
                connection, expected=expected, context=ctx, outcomes=outcomes
            )

        # 旧库原始批次和历史回执留存。只有回读核验成功，格式标记和新索引才一起提交。
        db.execute(f"pragma user_version={store.VERSION}")
        added, receipt = store.record(
            db,
            actor=actor,
            now=now,
            day=days[-1],
            context=older_context | ctx,
            batches=older_batches + batches,
            outcomes=outcomes,
            window_start=days[0],
            publish=checked_publish,
        )
        summary = store.totals(db)
    try:
        storage.refresh(output, receipt, committed=True)
    except (OSError, ValueError) as exc:
        raise RuntimeError(
            "信号历史库已提交，成绩包未公开，请以同一参数重试并核对归档"
        ) from exc
    from . import page

    errors = []
    home.attempt(errors, "signals.html", page.render, output)
    receipt["signal_history"] = dict(
        summary,
        new_batches=added,
        status="partial" if errors else "complete",
        view_errors=errors,
        database=str(output / store.FILE),
        report=str(output / "signals.html") if not errors else None,
    )
    return receipt
