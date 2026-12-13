"""盘后名单采用原始日期和原始顺序。整批候选共享最迟可用时间。"""

from __future__ import annotations

from functools import partial

from ..data.calendar import local
from ..data.sources import INVALID
from ..execution.rules import lot
from ..registry import Playback, Signal, Strategy
from .leader_audit import readiness_stop
from .post_sources import emotion, proposal, trend

VERSION = "post-replay-v2"


def _apply(m, book, meta, archive):
    day, stage, batch = meta["day"], meta["stage"], meta["batch"]
    ref = meta["evidence"]
    if archive.origin == "archived_proposal":
        ref = ref.removesuffix("receipt.json") + "proposal.json"
    if len({r.code for r in archive.items}) != len(archive.items):
        raise ValueError("盘后名单重复")
    items = []
    for r in archive.items:
        lot(r.code)
        if not isinstance(r.name, str) or not r.name.strip():
            raise ValueError("缺少证券名称")
        book.population.append(
            {
                "batch": batch,
                "day": day,
                "stage": stage,
                "code": r.code,
                "name": r.name,
                "reason": r.reason,
                "role": "candidate" if r.selected else "excluded",
                "evidence": ref + "#" + r.ref,
                "rank": r.rank,
            }
        )
        if r.selected:
            items.append(r)
    bars = {r.code: m.daily(day, r.code) for r in items}
    if not all(bars.values()):
        raise ValueError("候选收盘价缺失，整批不参与")
    made = max([archive.at, *(v.available for v in bars.values())])
    cutoff = local(day, "15:00")
    if not cutoff <= archive.at <= made or made.date().isoformat() != day:
        raise ValueError("名单发布或价格可用时间跨日")
    view = m.asof(made)
    verified = []
    for r in items:
        facts = view.features(day, r.code)
        facts.pop("index", None)
        verified.append(
            Signal(
                r.code,
                r.name,
                meta["strategy"],
                archive.version,
                day,
                cutoff,
                made,
                stage,
                bars[r.code].close,
                batch,
                ref + "#" + r.ref,
                r.reason,
                rank=r.rank,
                status=archive.status,
                origin=archive.origin,
                height=r.height,
                ai=r.role,
                model=archive.details.get("model"),
                **facts,
            )
        )
    meta.update(
        verified=True,
        status=archive.status,
        rules=archive.version,
        candidates=len(items),
        excluded=len(archive.items) - len(items),
        unverified=archive.details.get("unknown_count", 0),
        ranks=sum(r.rank is not None for r in items),
        available_at=made.isoformat(),
        cutoff=cutoff.isoformat(),
        finished_at=archive.at.isoformat(),
        delay_s=(made - cutoff).total_seconds(),
        **archive.details,
    )
    book.signals.extend(verified)


def _replay(m, *, name, stage, folder, reader):
    book = Playback()
    base = m.base / folder
    for day in m.days:
        if reader is proposal:
            paths = sorted((base / day).glob("*/receipt.json"))
        else:
            path = base / (day + (".review.json" if reader is trend else ".json"))
            paths = [path] if path.is_file() else []
        pending = []
        count = len(paths)
        for path in paths:
            batch = f"{name}-{day}" + (
                "-" + path.parent.name if reader is proposal else ""
            )
            ref = str(path.relative_to(m.base))
            meta = {
                "strategy": name,
                "stage": stage,
                "day": day,
                "batch": batch,
                "status": "source_failed",
                "verified": False,
                "evidence": ref,
            }
            book.batches.append(meta)
            try:
                d = reader(m, path, day)
                if d.status == "skipped":
                    count -= 1
                    meta.update(
                        outside_session=True,
                        status="skipped",
                        finished_at=d.at.isoformat(),
                        reason="跨日补稿不参与原日判定",
                    )
                else:
                    pending.append((meta, d))
            except INVALID as exc:
                # 归档可能含私有上下文。错误只留校验结论，不转存异常数据。
                m.missing(ref, exc if type(exc) is ValueError else type(exc).__name__)
                meta["reason"] = m.gaps[ref]
        verified = False
        for meta, d in pending:
            try:
                if count != 1:
                    raise ValueError("当天存在多份回执，无法确认当时采用版本")
                _apply(m, book, meta, d)
                verified = True
            except INVALID as exc:
                m.missing(meta["evidence"], exc)
                meta["reason"] = m.gaps[meta["evidence"]]
        if reader is proposal and not verified:
            stop = readiness_stop(m, base.parent / "readiness" / (day + ".json"), day)
            if stop:
                book.batches.append(
                    {
                        "strategy": name,
                        "stage": stage,
                        "day": day,
                        "batch": f"{name}-{day}-blocked",
                        "status": "source_failed",
                        "verified": False,
                        **stop,
                    }
                )
    return book


def strategies():
    return [
        Strategy(
            name,
            title,
            VERSION,
            (stage,),
            folder,
            partial(_replay, name=name, stage=stage, folder=folder, reader=reader),
        )
        for name, title, stage, folder, reader in (
            (
                "daily-leaders",
                "每日最票候选稿",
                "post-leaders",
                "daily-leaders/runs",
                proposal,
            ),
            ("trend-leader", "趋势主升当日启动", "post-launch", "trend-leader", trend),
            (
                "emotion-leader",
                "情绪核心新增二连板",
                "post-emotion",
                "emotion-leader",
                emotion,
            ),
        )
    ]
