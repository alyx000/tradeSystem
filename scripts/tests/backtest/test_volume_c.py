import hashlib
import json

import pytest
from backtest.data.calendar import local
from backtest.registry import strategy
from backtest.scorecard.build import REBUILT
from tools.volume_buildup import stage_c

from .test_scanners import A, B, D, replay, save

LIVE, CALC = "limit-contraction", "limit-contraction-close"


def sealed(source, *, change=lambda g: None):
    folder = source / "data/reports/volume-buildup/runs" / D / "enhanced-v2"

    def event(code, day):
        return {
            "code": code,
            "date": day,
            "name": "甲",
            "limit_date": "2026-12-04",
            "high_dates": ["2026-12-07", "2026-12-08", "2026-12-09"],
            "baseline": 100,
            "volumes": [200, 180, 220, 160, 140],
            "anchor_low_qfq": 9,
            "close": 10,
            "down_limit": 9,
            "volume_ratio": 2,
            "today_ratio": 0.7,
            "pullback_bars": 2,
        }

    days = ["2026-12-07", "2026-12-08", "2026-12-09", "2026-12-10", D]
    group = stage_c.summarize(
        days,
        {
            days[-2]: ({B: "matched"}, {B: event(B, days[-2])}),
            D: ({A: "matched", B: "no_limit"}, {A: event(A, D)}),
        },
    )
    change(group)
    doc = {"date": D, "stage_c": group}
    key = hashlib.sha256(json.dumps(doc, ensure_ascii=False).encode()).hexdigest()
    path = folder / "final-comparison" / (key + ".json")
    seal = path.with_suffix(".validation.json")
    hashes = {
        str(p.relative_to(folder.parent)): save(p, v)
        for p, v in [
            (path, doc),
            (
                seal,
                {
                    "date": D,
                    "stage_c": group["counts"],
                    "evidence_sha256": key,
                    "status": "passed",
                },
            ),
        ]
    }
    save(
        folder / "run-receipt.json",
        {
            "date": D,
            "validation": "passed",
            "completed_at": D + "T21:55:00+08:00",
            "sha256": hashes,
            "stage_c": group["counts"],
        },
    )
    return path


def test_c_replay_is_available_only_on_request(source, monkeypatch):
    from backtest.registry import catalog, strategies
    from backtest.scorecard import runner
    from backtest.strategies import volume_c

    standard = [s.name for s in strategies()]
    assert LIVE in standard and CALC not in standard
    assert standard == [s.name for s in catalog() if s.describe()["standard_scorecard"]]
    assert callable(strategy(CALC).replay)

    calls = []
    original = volume_c.recompute

    def track(market, day, stage):
        calls.append((day, stage))
        return original(market, day, stage)

    monkeypatch.setattr(volume_c, "recompute", track)
    # 独立旧档目录无信号库，显式选择才会运行原复算器。历史窗口不够时保留缺口。
    root = source.parent / "offline"
    result = runner.run(source, root, D, 1, "USER", [CALC], now=local(D, "23:30"))
    assert calls == [(D, CALC)]
    assert result["signal_source"] == "legacy_archives" and not result["standard"]
    assert result["status"] == "source_failed"
    assert not (root / "signals.sqlite3").exists()


def test_independent_sources_and_only_current(source):
    assert CALC in REBUILT and LIVE not in REBUILT
    assert strategy(LIVE).stages == (LIVE,)
    assert not replay(source, LIVE).batches
    path = sealed(source)
    book = replay(source, LIVE)
    assert [s.code for s in book.signals] == [A], book.batches
    assert book.signals[0].available_at == local(D, "22:00")
    assert book.signals[0].origin == "archived_final"
    save(path, "{}")
    assert replay(source, LIVE).batches[0]["status"] == "source_failed"


@pytest.mark.parametrize(
    "change",
    [
        lambda g: g.update(version="old"),
        lambda g: g.update(date="2026-12-10"),
        lambda g: g["rows"].append(g["rows"][0]),
        lambda g: g["rows"][-1]["events"][0].update(close=9),
        lambda g: g["rows"][-1]["events"][0].update(limit_date="2026-12-12"),
        lambda g: g["counts"].update(current=0),
    ],
)
def test_bad_proof(source, change):
    sealed(source, change=change)
    assert not replay(source, LIVE).batches[0]["verified"]


def test_recalculated_uses_visible_data_only(monkeypatch):
    from datetime import date, timedelta
    from types import SimpleNamespace

    import numpy as np
    from backtest.strategies import volume_c as vc

    days = [
        (date.fromisoformat(D) - timedelta(days=i)).isoformat()
        for i in reversed(range(29))
    ]
    bars = np.array([[[10, 11, 9, 10, 100, 100, 1]] * 2] * 29, dtype=float)
    bars[-6, 0, 3] = 11
    bars[-5:, 0, 4] = [200, 180, 220, 160, 140]
    bars[-2, 0, 3] = 10.5
    bars[-1, 0, 3] = 9.5
    bars[-1, 1, 3] = np.nan
    monkeypatch.setattr(
        vc, "window", lambda *_: (local(D, "21:00"), days, {A: "甲", B: "乙"}, bars)
    )
    monkeypatch.setattr(vc, "identity_gaps", lambda *_: 0)
    packets = {d: (local(d, "21:10"), {A: (11, 9), B: (11, 9)}) for d in days[-9:]}
    m = SimpleNamespace(_packet=lambda d, kind: packets.get(d))
    _, batch = vc.recompute(m, D, CALC)
    assert batch.at == local(D, "21:10") and batch.origin == "recomputed"
    assert [x.code for x in batch.items] == [A] and batch.status == "partial"
    bars[-2, 0, 3] = 10
    _, batch = vc.recompute(m, D, CALC)
    assert not batch.items and batch.details["unknown_count"] == 1
    bars[-1, 1, 3] = bars[-1, 0, 3] = 10
    _, batch = vc.recompute(m, D, CALC)
    assert not batch.items and batch.status == "complete"
    packets.pop(D)
    with pytest.raises(ValueError):
        vc.recompute(m, D, CALC)


def test_cross_day_preview_is_never_original(source):
    import os

    path = sealed(source)
    t = local("2026-12-12", "00:01").timestamp()
    os.utime(path, (t, t))
    book = replay(source, LIVE)
    assert book.batches[0]["status"] == "source_failed" and not book.signals


@pytest.mark.parametrize("unknown", [True, False])
def test_no_verifiable_stock_is_not_a_verified_empty_pool(source, unknown):
    def empty(group):
        reason = "missing_limit" if unknown else "no_limit"
        group.update(stage_c.summarize([D], {D: ({A: reason}, {})}))

    sealed(source, change=empty)
    batch = replay(source, LIVE).batches[0]
    if unknown:
        assert batch["status"] == "source_failed" and not batch["verified"]
    else:
        assert batch["verified"] and batch["candidates"] == 0


def test_preserve_old_archive_without_relabelling(source):
    sealed(source, change=lambda g: g.update(version=stage_c.LEGACY_VERSION))
    book = replay(source, LIVE)
    assert [x.code for x in book.signals] == [A]
    assert book.batches[0]["rules"] == stage_c.LEGACY_VERSION
