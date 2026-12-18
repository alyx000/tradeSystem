"""从独立信号库的同一只读快照复原当时的名单。任何选股路径都不读取事后收益。"""

from contextlib import closing
from dataclasses import fields
from datetime import datetime

from ..config import parse_json
from ..data.calendar import TZ, local, stamp
from ..registry import Playback, Signal, strategy
from ..reports import archive
from . import store

FORMAT = "signal-playback-1"
SOURCE = store.FILE


def require(ok, reason="身份、摘要或批次数量不符"):
    if not ok:
        raise ValueError("信号历史库" + reason)


def canonical(b):
    """固定 SQLite 的可空列和 REAL 类型，使写入前与读回后的摘要一致。"""
    for key in store.BATCH_FIELDS:
        b.setdefault(key, None)
    for row in b["rows"]:
        for key in store.ROW_FIELDS:
            row.setdefault(key, None)
        for key in ("score", "price"):
            if row[key] is not None:
                require(type(row[key]) in (int, float))
                row[key] = float(row[key])
    b["format"] = FORMAT
    return b


def _expand(row, columns):
    result = parse_json(row["detail"])
    require(isinstance(result, dict) and not result.keys() & set(columns))
    result.update({key: row[key] for key in columns})
    return result


def _day(db, day, names=None, *, upgrade=False):
    """只接受最新一次覆盖该日的索引。删除、改指旧版或损坏均不得静默跳过。"""
    owner = db.execute(
        "select max(run) from environment where day=?", (day,)
    ).fetchone()[0]
    revisions = {
        r[0] for r in db.execute("select revision from heads where day=?", (day,))
    }
    if owner is None:
        require(
            not revisions
            and db.execute(
                "select 1 from batches where day=? limit 1", (day,)
            ).fetchone()
            is None
        )
        return []
    expected = {
        r[0]
        for r in db.execute(
            "select b.id from history h join batches b on b.id=h.revision where h.run=? and b.day=?",
            (owner, day),
        )
    }
    require(revisions and revisions == expected, "当前索引与导入回执不一致")
    result = []
    for b in db.execute(
        """select b.* from batches b join heads h on h.revision=b.id
                               where h.day=? and b.day=h.day and h.strategy=b.strategy and h.stage=b.stage
                               order by b.strategy,b.stage""",
        (day,),
    ):
        revisions.remove(b["id"])
        if names is not None and b["strategy"] not in names:
            continue
        data = _expand(b, store.BATCH_FIELDS)
        legacy = upgrade and "format" not in data and "playback" not in data
        require(
            legacy or data.get("format") == FORMAT,
            "缺回测凭据，请先执行一次标准 --sync-signals",
        )
        rows = []
        for r in db.execute(
            "select * from signals where revision=? order by rowid", (b["id"],)
        ):
            row = _expand(r, store.ROW_FIELDS)
            if row["observed"] is not None:
                require(row["observed"] in (0, 1))
                row["observed"] = bool(row["observed"])
            rows.append(row)
        data["rows"] = rows
        store.validate(data)
        if legacy:
            require(all("original_fields" not in r for r in rows))
            result.append((data, None))
        else:
            require(store.fingerprint(data) == b["digest"], "记录摘要不符")
            result.append((data, b["digest"]))
    require(not revisions)
    return result


def _signal(b, r):
    # 展示页可补充行业、横盘机械名次和模型复核，但不能倒灌给旧版策略。
    item = {f.name: r[f.name] for f in fields(Signal) if f.name in r}
    item.update(r["original_fields"])
    item["cutoff"] = stamp(item["cutoff"])
    item["available_at"] = stamp(item["available_at"])
    signal = Signal(**item)
    require(
        signal.key == r["signal_id"]
        and signal.batch == b["batch"]
        and signal.day == b["day"]
        and signal.strategy == b["strategy"]
        and signal.stage == b["stage"]
        and signal.status == b["state"]
    )
    return signal


def _not_yet_available(batch):
    # 未到发布时点，候选数和排除原因也可能透露未来信息。
    identity = {k: batch.get(k) for k in ("strategy", "stage", "day", "batch")}
    return {**identity, "status": "unverified", "verified": False, "reason": "晚于回测截止时点"}


def _restore(m, b, book, asof):
    """返回截止时点可公开的名单人数，未发布或未核实为 None。"""
    proof = b["playback"]
    day = b["day"]
    model = strategy(b["strategy"])
    require(
        b["stage"] in model.stages and b["adapter"] == model.version,
        "适配版本或时槽不符",
    )
    entries = proof["batches"]
    for meta in entries:
        require(
            meta["strategy"] == model.name
            and meta["stage"] == b["stage"]
            and (meta["day"] == day or meta.get("outside_session"))
        )
    if b["state"] in store.VALID:
        active = [
            v
            for v in entries
            if not v.get("outside_session") and v["status"] != "skipped"
        ]
        require(len(active) == 1)
        x = active[0]
        require(
            x["verified"] is True
            and x["status"] == b["state"]
            and x["batch"] == b["batch"]
            and x["candidates"] == b["n"]
            and stamp(x["available_at"]).date().isoformat() == day
        )
        if stamp(x["available_at"]) > asof:
            book.batches.append(_not_yet_available(x))
            return
        picks = [_signal(b, r) for r in b["rows"]]
        require(all(s.available_at == stamp(x["available_at"]) for s in picks))
        if model.name == "board-break":
            # 从已核批次传递原清单摘要，供独立对账工具查验原件。此处不打开原路径。
            m.track(x["evidence"], x["sha256"], stamp(x["available_at"]))
        book.signals.extend(picks)
    else:
        require(not any(v.get("verified") for v in entries))
        if any(v.get("available_at") and stamp(v["available_at"]) > asof for v in entries):
            book.batches.extend(_not_yet_available(v) for v in entries)
            return
    book.batches.extend(v for v in entries if m.start <= v["day"] <= m.end)
    book.matches.extend(proof["matches"])
    book.population.extend(proof["population"])
    for code, when, ref, minutes in proof["minutes"]:
        at = stamp(when)
        require(model.name == "board-break" and at.date().isoformat() == day)
        if at <= asof and b["state"] in store.VALID:
            m._minutes.setdefault((day, code), []).append((at, ref, tuple(minutes)))
    return b["n"]


def _track_batch(m, ref, digest, count):
    # 同一快照可按不同截止时刻回放。摘要已覆盖原始人数，只有展示人数随截止时间变化。
    previous = m.inputs.get(ref)
    if previous is not None and previous["sha256"] == digest:
        m.inputs[ref] = {**previous, "rows": count}
    else:
        m.track(ref, digest, rows=count)


def read(db, m, names, asof):
    from ..scorecard.build import REBUILT

    require(db.execute("select 1 from runs limit 1").fetchone(), "尚无导入回执")
    books = {name: Playback() for name in names}
    for day in m.days:
        records = _day(db, day, books)
        seen = set()
        for b, digest in records:
            key = (b["strategy"], b["stage"])
            model = strategy(key[0])
            if key[1] not in model.stages or b["origin"] in ("review", "monitor"):
                continue
            require(key not in seen)
            seen.add(key)
            require(
                b["origin"]
                == (
                    "supplement"
                    if model.replay is None
                    else "recomputed"
                    if model.name in REBUILT
                    else "archive"
                )
            )
            if model.replay is None:
                count = supplemental(m, b, books[key[0]], asof)
            else:
                count = _restore(m, b, books[key[0]], asof)
            _track_batch(m, f"sqlite:signals:{day}:{key[0]}:{key[1]}", digest, count)
        for name in names:
            for stage in strategy(name).stages:
                if (name, stage) not in seen:
                    m.missing(
                        f"sqlite:signals:{day}:{name}:{stage}", "历史库无对应批次"
                    )
    for book in books.values():
        book.signals.sort(key=lambda s: (s.available_at, s.batch))
    m.signal_source = SOURCE
    return books


def load(m, names, *, asof=None, db=None):
    cutoff = min(asof or datetime.now(TZ), local(m.end, "23:59:59.999999"))
    root = m.base / "backtest"
    path = root / store.FILE
    if db is None and not path.exists() and not path.is_symlink():
        # 兼容显式指定、尚未建库的独立旧档目录。主项目及任何已有库都禁止回退。
        require(
            m.root != archive.ROOT
            and all(strategy(n).replay is not None for n in names),
            "不存在，请先执行标准 --sync-signals",
        )
        m.signal_source = "legacy_archives"
        books = {name: strategy(name).replay(m) for name in names}
        for book in books.values():
            late = {b["batch"] for b in book.batches
                    if b.get("selection_risk") and stamp(b["available_at"]) > cutoff}
            if late:
                book.batches = [_not_yet_available(b) if b["batch"] in late else b for b in book.batches]
                book.population = [r for r in book.population if r["batch"] not in late]
                book.signals = [s for s in book.signals if s.batch not in late]
        return books
    try:
        if db is not None:
            return read(db, m, names, cutoff)
        with closing(store.connect(root)) as conn:
            conn.execute("BEGIN")
            return read(conn, m, names, cutoff)
    except (KeyError, IndexError, TypeError, AttributeError) as exc:
        raise ValueError("信号历史库回测凭据不完整") from exc


def supplemental(m, b, book, asof):
    """补充选股以同日收盘为最早研究起点，不读取事后反馈或盘中提醒。"""
    day = b["day"]
    model = strategy(b["strategy"])
    state = b["state"]
    if state == "unarchived":
        return
    meta = {k: b[k] for k in ("day", "strategy", "stage", "batch", "reason")}
    meta.update(verified=False, status=state, rules=b.get("rule"), candidates=b["n"])
    book.batches.append(meta)
    if state not in store.VALID:
        return
    # 先核对名单自身的可用时间。缺少收盘佐证时也不能提前透露候选数。
    cutoff = local(day, "15:00")
    made = max(
        [cutoff, stamp(b["source_at"])]
        + [stamp(r["available_at"]) for r in b["rows"]]
    )
    if made > asof or made.date().isoformat() != day:
        book.batches[-1] = _not_yet_available(b)
        return
    bars = {r["code"]: m.daily(day, r["code"]) for r in b["rows"]}
    closes = [
        bar.available for bar in bars.values()
        if bar and bar.available.date().isoformat() == day
    ]
    made = max([made, *closes])
    if made > asof:
        book.batches[-1] = _not_yet_available(b)
        return
    if len(closes) != len(bars):
        meta.update(status="source_failed", reason="缺同日收盘佐证")
        return b["n"]
    if "selection_risk" in b:
        meta["selection_risk"] = b["selection_risk"]
        meta["excluded"] = len(b["selection_risk"]["excluded"])
    view = m.asof(made)
    for r in b["rows"]:
        code = r["code"]
        features = view.features(day, code)
        features.pop("index", None)
        price = bars[code].close
        if r["price"] is not None and abs(price - r["price"]) >= 0.005:
            raise ValueError("补充名单与信号日收盘不符")
        s = Signal(
            code,
            r["name"],
            model.name,
            b["rule"] or model.version,
            day,
            cutoff,
            made,
            b["stage"],
            price,
            b["batch"],
            r["evidence"],
            r["reason"],
            rank=r["rank"],
            height=r.get("height"),
            origin="supplement",
            status=state,
            industry=r["industry"],
            ai=r["ai"],
            model=r["model"],
            observed=r["observed"],
            **features,
        )
        book.signals.append(s)
        book.population.append(
            {
                "batch": s.batch,
                "day": day,
                "stage": s.stage,
                "code": code,
                "name": s.name,
                "reason": s.reason,
                "role": "candidate",
                "evidence": s.evidence,
                "rank": s.rank,
            }
        )
    meta.update(
        verified=True,
        available_at=made.isoformat(),
        cutoff=cutoff.isoformat(),
        source_at=b["source_at"],
        ranks=sum(r["rank"] is not None for r in b["rows"]),
    )
    return b["n"]
