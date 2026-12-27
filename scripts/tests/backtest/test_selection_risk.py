"""入库策略同一时点的风险证据、名单隔离和封存重放。"""

import json
from contextlib import closing

import pytest
from backtest.data.calendar import local
from backtest.data.point_in_time import Market
from backtest.registry import strategy
from backtest.signals import playback, store, supplements
from backtest.strategies.post_sources import Archive, Item
from backtest.strategies.selection import RULE, SCREENS
from services import selection_risk
from services.new_high import renderer, service
from services.selection_disclosures import HISTORY, RECENT

from .conftest import DAYS, A, B
from .test_scanners import D, save, wide
from .test_signal_reader import sync, target  # noqa: F401 - 复用隔离信号库 fixture
from .test_yin_close import T1, T2, T3, example, matches


def notices(root, *events):
    path = root / "data/reports/selection-risk/disclosures.json"
    save(
        path,
        {
            "checked_at": local(D, "23:20").isoformat(),
            "errors": {},
            "through": dict.fromkeys(HISTORY + RECENT, D),
            "events": [
                {
                    "id": str(i),
                    "code": code[:6],
                    "title": title,
                    "time": local(day, clock).isoformat(),
                }
                for i, (code, day, clock, title) in enumerate(events)
            ],
        },
    )
    return path


CASE = "关于公司收到中国证监会立案告知书"
WARNING = "关于公司股票可能被终止上市的公告"
CLEAR = "关于撤销退市风险警示的公告"


@pytest.mark.parametrize(
    "name",
    [
        "weekly-dip",
        "course-amp-close",
        "limit-contraction-close",
        "course-yin-pool",
        "course-yin-close",
        "tgb-wide-range",
    ],
)
def test_registry_filters_before_signal_projection(source, name):
    assert name in SCREENS
    notices(source, (A, D, "20:00", CASE), (B, D, "20:00:01", CASE))
    original = Archive(
        "recomputed",
        "v1",
        "complete",
        local(D, "20:00"),
        [Item(A, "甲", "命中", "0"), Item(B, "乙", "命中", "1")],
    )
    model = strategy(name)
    with Market(source, D, D) as market:
        book = model.replay(market, reader=lambda *_: ("test", original))
    assert {s.stage for s in book.signals} == set(model.stages)
    assert {s.code for s in book.signals} == {B}
    assert all(s.version.endswith(RULE) for s in book.signals)
    assert all(r.selected for r in original.items)
    assert all((r["code"] == A) == (r["role"] == "excluded") for r in book.population)
    for batch in book.batches:
        assert batch["candidates"] == batch["excluded"] == 1
        assert set(batch["selection_risk"]["excluded"]) == {A}


def test_wide_uses_verification_time_not_file_repair(source):
    folder = wide(source)
    raw = (folder / "candidates.csv").read_bytes()
    notices(source, (A, D, "20:40", CASE))
    with Market(source, D, D) as m:
        assert [x.code for x in strategy("tgb-wide-range").replay(m).signals] == [A]
    notices(source, (A, D, "20:38", CASE))
    with Market(source, D, D) as m:
        book = strategy("tgb-wide-range").replay(m)
        assert not book.signals and book.batches[0]["verified"]
        assert book.batches[0]["excluded"] == 1
    assert (folder / "candidates.csv").read_bytes() == raw


def test_yin_removed_seed_cannot_reenter_on_clear(source):
    notices(source, (A, T1, "15:00", WARNING), (A, T2, "15:00", CLEAR))
    with example(source) as m:
        assert not matches(m, "course-yin-pool")
        assert not matches(m)
        assert any(
            T1 in b.get("prior_risk", {})
            for b in strategy("course-yin-close").replay(m).batches
        )


def test_doji_cannot_reuse_excluded_break(source):
    notices(source, (A, T2, "15:00", WARNING), (A, T3, "15:00", CLEAR))
    with example(source) as m:
        assert matches(m, "course-yin-pool") == [(T1, "yin-pool", A)]
        assert not matches(m)


def high_file(source, day=D):
    with Market(source, day, day) as m:
        bar = m.daily(day, A)
    row = {
        "code": A,
        "name": "甲",
        "prev_high_date": DAYS[DAYS.index(day) - 1],
        "adj_high": bar.high * bar.factor,
        "prev_adj_high": 1,
    }
    report = {
        "date": day,
        "market_count": 2,
        "new_high_count": 1,
        "updated_at": day + " 12:30:00",
        "source": {
            "quote_source": "tushare:daily",
            "adj_factor_source": "tushare:adj_factor",
        },
        "stocks": [row],
        "sector_summary": [{"industry": "行业", "count": 1, "stocks": [row]}],
    }
    save(source / "data/reports/new-high" / (day + ".json"), report, day)
    return report


def seal_high_history(source, root, day=D, *, legacy=False):
    """在临时库封存退役前的选股凭据，旧版使用风险规则接入前的原件。"""
    at = local(day, "23:20")
    with Market(source, day, day) as m:
        if legacy:
            m.legacy_selection = frozenset({(day, "new-high", "close")})
        old = next(b for b in supplements.read(m, at) if b["strategy"] == "new-high")
    old["origin"] = "supplement"
    if not legacy:
        playback.canonical(old)
    root.mkdir(parents=True, exist_ok=True)
    store.save(
        root,
        score_id="sc-old-high",
        actor="USER",
        day=day,
        now=at,
        context={day: {}},
        batches=[old],
        outcomes={},
    )
    if legacy:
        with closing(store.connect(root, write=True)) as db, db:
            db.execute("pragma user_version=1")


@pytest.mark.parametrize("observed,expected", [("20:30:00", 0), ("20:30:01", 1)])
def test_all_eight_follow_sealed_kaipanla_without_cninfo(source, observed, expected):
    from scripts.tests.test_kaipanla_risk import book, risk

    prior = DAYS[-2]
    stamp = f"{D}T{observed}+08:00"
    risk.record(
        source / "data/reports/kaipanla-daily/risk",
        D,
        stamp,
        prior,
        f"{D}|新加入预警|甲|{A[:6]}|ST\n{prior}|新移除预警|乙||ST",
        "test",
        book(source, prior),
        counts=f"{D}:1/0,{prior}:0/1",
    )
    high_file(source)
    original = Archive(
        "recomputed", "v1", "complete", local(D, "20:30"), [Item(A, "甲", "命中", "0")]
    )
    with Market(source, D, D) as market:
        for name in sorted(SCREENS):
            result = strategy(name).replay(market, reader=lambda *_: ("test", original))
            assert len(result.signals) == expected * len(strategy(name).stages)
            for batch in result.batches:
                info = batch["selection_risk"]
                assert info["kaipanla_observed_at"] == (None if expected else stamp)
                assert info["cninfo_status"] == "missing_data"
                assert set(info["excluded"]) == (set() if expected else {A})
        high = next(
            b
            for b in supplements.read(market, local(D, "23:20"))
            if b["strategy"] == "new-high"
        )
        assert high["n"] == expected
        assert high["selection_risk"]["kaipanla_observed_at"] == (
            None if expected else stamp
        )


@pytest.mark.parametrize("clock,expected", [("20:30", 0), ("20:31", 1)])
def test_high_uses_original_sqlite_time_and_preserves_raw_count(
    source, monkeypatch, clock, expected
):
    doc = high_file(source)
    path = notices(source, (A, D, clock, CASE))
    monkeypatch.setattr(selection_risk, "PATH", path)
    view = service.with_candidates(doc)
    assert len(view["candidates"]) == view["candidate_count"] == expected
    assert view["new_high_count"] == len(doc["stocks"]) == 1
    assert (A in renderer.render_daily(view)) == bool(expected)
    with Market(source, D, D) as m:
        batch = next(
            b
            for b in supplements.read(m, local(D, "23:20"))
            if b["strategy"] == "new-high"
        )
        assert batch["n"] == expected and batch["state"] == "partial"
        assert batch["origin"] == "monitor"
        assert batch["rule"].endswith(RULE)
        assert len(batch["selection_risk"]["excluded"]) == 1 - expected


def test_sync_seals_empty_risk_selection_and_preserves_original(request):
    source, root = request.getfixturevalue("target")
    wide(source)
    high_file(source)
    path = notices(source, (A, D, "19:00", CASE))
    seal_high_history(source, root)
    sync(source, root)
    path.unlink()
    with Market(source, D, D) as m:
        before = playback.load(
            m, ["tgb-wide-range", "new-high"], asof=local(D, "18:00")
        )
        for book in before.values():
            assert not book.population and not book.signals
            assert "selection_risk" not in book.batches[-1]
            assert book.batches[-1].get("candidates") is None
            batch = book.batches[-1]
            key = f"sqlite:signals:{D}:{batch['strategy']}:{batch['stage']}"
            assert m.inputs[key]["rows"] is None
    assert sync(source, root)["signal_history"]["new_batches"] == 0
    with Market(source, D, D) as m:
        books = playback.load(m, ["tgb-wide-range", "new-high"], asof=local(D, "23:20"))
        for book in books.values():
            assert not book.signals
            assert book.batches[-1]["verified"] and book.batches[-1]["candidates"] == 0
            assert A in book.batches[-1]["selection_risk"]["excluded"]
            batch = book.batches[-1]
            key = f"sqlite:signals:{D}:{batch['strategy']}:{batch['stage']}"
            assert m.inputs[key]["rows"] == 0
    assert (
        len(
            json.loads((root.parent / "new-high" / (D + ".json")).read_text())["stocks"]
        )
        == 1
    )


def test_supplement_cutoff_precedes_missing_close(request, monkeypatch):
    source, root = request.getfixturevalue("target")
    high_file(source)
    seal_high_history(source, root)
    sync(source, root)
    with Market(source, D, D) as m:
        reads = []
        monkeypatch.setattr(m, "daily", lambda day, code: reads.append((day, code)))
        early = playback.load(m, ["new-high"], asof=local(D, "21:59:59"))["new-high"]
        assert early.batches[-1]["status"] == "unverified"
        assert "candidates" not in early.batches[-1]
        assert "selection_risk" not in early.batches[-1]
        assert not reads and not early.population and not early.signals
        key = f"sqlite:signals:{D}:new-high:close"
        assert m.inputs[key]["rows"] is None
        digest = m.inputs[key]["sha256"]

        released = playback.load(m, ["new-high"], asof=local(D, "22:00"))["new-high"]
        assert released.batches[-1]["status"] == "source_failed"
        assert released.batches[-1]["candidates"] == 1
        assert len(reads) == 1 and not released.signals
        assert m.inputs[key]["rows"] == 1 and m.inputs[key]["sha256"] == digest
        playback.load(m, ["new-high"], asof=local(D, "18:00"))
        assert m.inputs[key]["rows"] is None


@pytest.mark.parametrize(
    "source_at,row_at,asof",
    [
        ("09:15", "09:15", "14:59:59"),
        ("20:00", "20:01", "20:00"),
        ("20:01", "20:00", "20:00"),
    ],
)
def test_supplemental_missing_bar_does_not_reveal_future_count(source_at, row_at, asof):
    from types import SimpleNamespace

    batch = dict(
        strategy="new-high", stage="close", batch="sample", day=D, state="partial",
        n=1, reason="部分覆盖", source_at=local(D, source_at).isoformat(),
        rows=[dict(code=A, available_at=local(D, row_at).isoformat())],
    )
    book = playback.Playback()
    playback.supplemental(SimpleNamespace(daily=lambda *_: None), batch, book, local(D, asof))
    assert book.batches[0]["status"] == "unverified"
    assert "candidates" not in book.batches[0]


def test_supplement_missing_and_late_close_hide_count_until_last_known_bar():
    from types import SimpleNamespace

    batch = dict(
        strategy="new-high", stage="close", batch="sample", day=D, state="partial",
        n=2, reason="部分覆盖", source_at=local(D, "20:00").isoformat(),
        rows=[dict(code=c, available_at=local(D, "20:00").isoformat()) for c in (A, B)],
    )
    late_bar = SimpleNamespace(available=local(D, "21:00"))
    market = SimpleNamespace(daily=lambda day, code: late_bar if code == B else None)
    book = playback.Playback()
    playback.supplemental(market, batch, book, local(D, "20:59:59"))
    assert book.batches[-1]["status"] == "unverified"
    assert "candidates" not in book.batches[-1]
    playback.supplemental(market, batch, book, local(D, "21:00"))
    assert book.batches[-1]["status"] == "source_failed"
    assert book.batches[-1]["candidates"] == 2
    assert not book.signals


def test_subsecond_alert_cutoff_and_source_isolation(source, tmp_path, monkeypatch):
    from backtest.strategies.selection import gate_at

    other = tmp_path / "external"
    path = notices(other, (B, D, "08:00", CASE))
    monkeypatch.setattr(selection_risk, "PATH", path)
    notices(source, (A, D, "20:30:00.250", CASE))
    with Market(source, D, D) as m:
        early, _ = gate_at(m, D, local(D, "20:30:00.249"))
        release, _ = gate_at(m, D, local(D, "20:30:00.250"))
        assert not early.excludes(A)
        assert release.excludes(A) and not release.excludes(B)
        with pytest.raises(ValueError, match="跨日"):
            gate_at(m, D, local(T1, "20:30"))


def test_legacy_replay_hides_reasons_before_publication(source):
    wide(source)
    notices(source, (A, D, "19:00", CASE))
    with Market(source, D, D) as m:
        early = playback.load(m, ["tgb-wide-range"], asof=local(D, "18:00"))
        book = early["tgb-wide-range"]
        assert book.batches[0]["status"] == "unverified"
        assert "selection_risk" not in book.batches[0]
        assert not book.population and not book.signals
