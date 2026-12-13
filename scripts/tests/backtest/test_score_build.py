from backtest.data.calendar import local
from backtest.data.point_in_time import Market
from backtest.registry import Playback, Signal
from backtest.scorecard.build import assemble, scope_title, series

from .conftest import DAYS, A, B
from .test_scanners import volume


def test_partial_empty_vs_absent_and_day_cutoff(source):
    a, b = DAYS[-2:]
    volume(source, a)
    volume(source, b)
    with Market(source, DAYS[0], b) as m:
        report, stocks = assemble(
            m, ["volume-buildup", "limit-shrink", "course-yin-live"], local(b, "23:00")
        )
        assert report["status"] == "partial"
        assert len(report["rows"]) == 4 and len(stocks) == 2
        s = report["rows"][0]
        assert s["daily"][-1]["n"] == 1 and s["daily"][0]["n"] is None
        assert s["daily"][-1]["horizons"]["1"]["state"] == "pending"
        assert s["scopes"]["observed"]["horizons"]["1"]["n"] == 1
        assert s["scopes"]["strict"]["horizons"]["1"]["n"] == 0
        assert s["scopes"]["partial"]["horizons"]["1"]["mean"] == 0
        assert s["scopes"]["observed"]["windows"]["5"]["n"] == 1
        assert report["rows"][1]["daily"][-1]["state"] == "partial"
        assert report["rows"][1]["daily"][-1]["n"] == 0
        assert report["rows"][2]["daily"][-1]["state"] == "unarchived"
        assert report["rows"][2]["daily"][-1]["n"] is None
        assert stocks[0]["available_at"] == s["daily"][-2]["available_at"]
        assert stocks[0]["batch"] == s["daily"][-2]["batch"]
        assert (
            stocks[0]["strategy"] == s["strategy"] and stocks[0]["stage"] == s["stage"]
        )
        assert stocks[0]["cutoff"] <= stocks[0]["available_at"]
        assert stocks[0]["day"] == a and stocks[0]["returns"]["1"] == 0
    with Market(source, DAYS[0], b) as m:
        report, stocks = assemble(m, ["volume-buildup"], local(b, "19:00"))
        assert report["rows"][0]["daily"][-1]["state"] == "unverified"
        assert len(stocks) == 1 and stocks[0]["returns"]["1"] is None


def book_add(
    book, d, stage="open-review", codes=(A,), ranks=(1,), version="v1", **overrides
):
    key = d + stage + str(len(book.batches))
    at = local(d, "10:00")
    meta = {
        "strategy": "board-break",
        "day": d,
        "stage": stage,
        "batch": key,
        "status": "complete",
        "verified": True,
        "available_at": at.isoformat(),
        "candidates": len(codes),
        "rules": version,
        "opening_price_rule": version,
        "ranks": len(ranks),
        "rank_status": "complete",
        "policy": "pk-ver",
        "rank_version": "abc001",
    }
    meta.update(overrides)
    book.batches.append(meta)
    for i, c in enumerate(codes):
        book.signals.append(
            Signal(
                c,
                "甲",
                "board-break",
                version,
                d,
                local(d, "09:40"),
                at,
                stage,
                11,
                key,
                "ref",
                "说明",
                rank=ranks[i] if i < len(ranks) else None,
            )
        )


def test_no_rule_change_pooling_or_duplicated_slot_credit(source):
    b = Playback()
    book_add(b, DAYS[0])
    book_add(b, DAYS[1], version="v2")
    book_add(b, DAYS[2])
    book_add(b, DAYS[2])
    book_add(b, DAYS[3], codes=(A, B), ranks=(1,))
    book_add(b, DAYS[4], candidates=3)
    with Market(source, DAYS[0], DAYS[-1]) as m:
        samples = []
        result = series(
            m, "board-break", "open-review", b, local(DAYS[-1], "23:00"), samples
        )
        full = [r for r in result if r["cohort"] == "all"]
        assert len(full) == 2
        assert all(
            r["daily"][2]["state"] == "ambiguous"
            and r["daily"][4]["state"] == "unverified"
            for r in full
        )
        stock_sets = [s["n"] for r in full for s in r["daily"] if s["n"] is not None]
        assert sorted(stock_sets) == [1, 1, 2] and len(samples) == 4
        top = [r for r in result if r["cohort"] == "pk3"]
        assert top and all(r["daily"][3]["n"] is None for r in top)


def test_slots_kept_apart_and_top3_ties(source):
    b = Playback()
    book_add(b, DAYS[1], codes=(A, B), ranks=(3, 3))
    book_add(b, DAYS[1], stage="tail", codes=(A, B), ranks=(1, 4))
    with Market(source, DAYS[0], DAYS[-1]) as m:
        stocks = []
        pair = series(
            m, "board-break", "open-review", b, local(DAYS[-1], "23:00"), stocks
        )
        assert pair[1]["daily"][1]["n"] == 2 and len(stocks) == 2
        assert all(
            s["price"] == 11 and s["base"] == [10, 1] and s["returns"]["1"] == 0
            for s in stocks
        )


def test_empty_and_gap_are_independent(source):
    with Market(source, DAYS[0], DAYS[-1]) as m:
        data, samples = assemble(
            m, ["monthly-focus", "tail-scan"], local(DAYS[-1], "23:00")
        )
        assert not samples and data["status"] == "missing_data"
        assert data["rows"][0]["daily"][1]["state"] == "skipped"
        assert data["rows"][1]["daily"][1]["state"] == "unarchived"


def test_all_registered_labels_are_localized():
    from backtest.registry import strategies

    for st in strategies():
        for slot in st.stages:
            assert slot not in scope_title(st.name, slot)


def test_same_selector_different_rank_versions_keep_one_full_population(source):
    b = Playback()
    book_add(b, DAYS[0])
    book_add(b, DAYS[1], rank_version="def002")
    book_add(b, DAYS[2], rank_version=None)
    book_add(
        b, DAYS[3], codes=(), ranks=(), rank_status="not_needed", rank_version="def002"
    )
    book_add(
        b, DAYS[4], codes=(), ranks=(), rank_status="not_needed", rank_version=None
    )
    with Market(source, DAYS[0], DAYS[-1]) as m:
        stocks = []
        rows = series(
            m, "board-break", "open-review", b, local(DAYS[-1], "23:00"), stocks
        )
        assert len(stocks) == 3
        assert len([r for r in rows if r["cohort"] == "all"]) == 1
        top = [r for r in rows if r["cohort"] == "pk3"]
        assert len({r["id"] for r in top}) == 2
        assert {r["rank_version"] for r in top} == {"abc001", "def002"}
        assert all(r["daily"][2]["state"] == "unverified" for r in top)
        assert {r["rank_version"]: r["daily"][3]["state"] for r in top} == {
            "def002": "complete",
            "abc001": "other_version",
        }
        assert all(r["daily"][4]["state"] == "unverified" for r in top)
        assert all(sum(d["n"] or 0 for d in r["daily"]) == 1 for r in top)


def test_slot_coverage_grouped_once_across_versions(source, monkeypatch):
    from types import SimpleNamespace

    b = Playback()
    book_add(b, DAYS[0])
    book_add(b, DAYS[1], version="v2")
    model = SimpleNamespace(stages=["open-review"])
    monkeypatch.setattr("backtest.scorecard.build.strategy", lambda _: model)
    with Market(source, DAYS[0], DAYS[-1]) as m:
        doc, stocks = assemble(
            m, ["board-break"], local(DAYS[-1], "23:00"), books={"board-break": b}
        )
        assert len(stocks) == 2
        assert doc["today_states"] == {"unarchived": 1}
        assert doc["counts"] == {"unarchived": len(DAYS) - 2, "complete": 2}
