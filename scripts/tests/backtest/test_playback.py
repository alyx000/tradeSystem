from dataclasses import replace

import pytest
from backtest.data.point_in_time import Market, stamp
from backtest.registry import shortlist, strategy
from services.board_break_intraday import llm, store

from .conftest import DAYS, A, B
from .fixture_board import make_tail, minute


def test_matches_production_without_live_side_effects(source, monkeypatch):
    d, _ = make_tail(source)

    def fail(*args, **kwargs):
        pytest.fail("禁止调用生产副作用")

    monkeypatch.setattr(store, "deliver", fail)
    monkeypatch.setattr(llm, "evaluate", fail, raising=False)
    with Market(source, DAYS[0], DAYS[-1]) as m:
        book = strategy("board-break").replay(m)
        assert book.batches[0]["verified"] is True, m.gaps
        assert len(book.matches) == 1 and len(book.population) == 2
        assert {s.code: s.rank for s in book.signals} == {
            r["code"]: r["rank"] for r in d["pk"]["rows"]
        }
        a, b = book.signals
        assert a.observed and a.ai == "观察" and b.observed is False
        assert a.available_at == stamp(DAYS[2] + "T14:51:30.12+08:00")
        assert a.available_at > a.cutoff
        assert len(m.asof(a.available_at).minutes(a.day, A)) == 230
        assert m.asof(a.cutoff).minutes(a.day, A) is None
        assert m.after(a.day, A, a.available_at) is None
        assert shortlist(book.signals, "pk", 1) == [a]
        assert shortlist(book.signals, "ranked", 1) == [a, b]
        assert shortlist([a, replace(b, rank=None)], "ranked", 1) == []
        assert len(shortlist([a, replace(b, rank=1)], "pk", 1)) == 2
        assert shortlist([a, replace(b, rank=None)], "pk", 1) == []
        assert shortlist(book.signals, "observed", 1) == [a]
        assert shortlist(book.signals, "rejected", 1) == [b]
        assert (
            shortlist([replace(a, ai="证据不足", observed=False)], "rejected", 1) == []
        )


@pytest.mark.parametrize(
    "bad",
    [
        "sha",
        "match",
        "partial",
        "delay",
        "future",
        "missing",
        "rules",
        "universe",
        "closed",
    ],
)
def test_quarantine_incomplete_or_changed_evidence(source, bad):
    def corrupt(d):
        if bad == "match":
            d["pk"]["matches"] = []
        if bad == "partial":
            d["candidate_coverage"] = False
        if bad == "delay":
            d["evaluation"]["finished_at"] = DAYS[2] + "T15:01:00+08:00"
        if bad == "future":
            d["context"]["as_of"] = DAYS[-1]
        if bad == "missing":
            d["candidates"][0]["minute"]["rows"].pop()
        if bad == "rules":
            d["rules_sha256"] = "0" * 64
        if bad == "universe":
            d["universe_codes"] = [A]
        if bad == "closed":
            d["previous_trade_day"] = "2026-12-06"

    _, folder = make_tail(source, mutate=corrupt)
    if bad == "sha":
        (folder / "report.md").write_bytes(b"modify")
    with Market(source, DAYS[0], DAYS[-1]) as m:
        book = strategy("board-break").replay(m)
        assert not book.signals and not book.batches[0]["verified"]
        assert m.gaps


def test_delay_missing_minutes_and_no_clock_leak(source):
    with Market(source, DAYS[0], DAYS[-1]) as m:
        d = DAYS[2]
        t = stamp(d + "T09:36:30+08:00")
        m.add_minutes(
            d, B, minute(d, "09:40"), stamp(d + "T09:41:00+08:00"), "ref", "09:40"
        )
        window = m.first_minute(d, B, t)
        assert window.begin.strftime("%H:%M") == "09:37"
        assert window.end.strftime("%H:%M") == "09:38"
        assert m.first_minute(d, A, t) is None
        block = minute(d, "09:40")
        block["rows"].pop(6)
        with pytest.raises(ValueError):
            m.add_minutes(d, A, block, stamp(d + "T09:41:00+08:00"), "ref", "09:40")
        assert m.opening(d, A).volume == 100000
        assert m.opening(d, A).price == 10


def test_no_downgrade_from_bad_ai_to_production(source):
    make_tail(source, mutate=lambda d: d["evaluation"].update(response_sha256="f" * 64))
    with Market(source, DAYS[0], DAYS[-1]) as m:
        book = strategy("board-break").replay(m)
        assert not book.signals and book.population and m.gaps


def test_price_gate_tracks_archived_version():
    from backtest.strategies.board_break import _gate

    limits = {"up_limit": 5.27, "down_limit": 4.31, "pre_close": 4.79}
    assert not _gate("open-review", "2026-12-03", None, 5.27, limits, None)
    assert _gate(
        "open-review",
        "2026-12-04",
        "exclude_cutoff_limit_up_or_down",
        5.27,
        limits,
        None,
    )
    assert _gate("open-review", "2026-12-03", None, 4.31, limits, None)
    with pytest.raises(ValueError):
        _gate("open-review", "2026-12-10", None, 5.27, limits, None)


def test_legacy_snapshot_locator_uses_hash_checked_report(source):
    import hashlib
    import json

    day = DAYS[2]
    folder = source / "data/reports/intraday-events" / day
    for path in folder.glob("*/report.json"):
        doc = json.loads(path.read_bytes())
        doc.pop("scheduled_at")
        doc.pop("started_at")
        raw = json.dumps(doc).encode()
        path.write_bytes(raw)
        receipt = {
            "batch": path.parent.name,
            "input_by": "test",
            "trade_date": day,
            "sha256": hashlib.sha256(raw).hexdigest(),
        }
        path.with_name("receipt.json").write_text(json.dumps(receipt))
    with Market(source, DAYS[0], DAYS[-1]) as m:
        assert m.opening(day, A).price == 10.0
    path.write_bytes(b"{}")
    with Market(source, DAYS[0], DAYS[-1]) as m:
        assert m.opening(day, A) is None


def test_unverified_orderbook_cannot_supply_prices(source):
    make_tail(source, mutate=lambda d: d["evaluation"].update(response_sha256="f" * 64))
    with Market(source, DAYS[0], DAYS[-1]) as m:
        book = strategy("board-break").replay(m)
        assert len(book.population) == 2 and not book.signals
        assert m.minute_series(DAYS[2], A) is None


@pytest.mark.parametrize("skipped", [True, False])
def test_preserves_duplicate_batches_and_only_ignores_verified_skips(source, skipped):
    import json

    doc, folder = make_tail(source)
    other = folder.with_name(folder.name[:-8] + "12345678")
    other.mkdir()
    manifest = json.loads((folder / "manifest.json").read_bytes())
    manifest["run_id"] = other.name
    if skipped:
        doc.update(
            status="skipped",
            candidates=[],
            excluded=[],
            unverified=[],
            pk={},
            candidate_count=None,
            candidate_coverage=False,
            selected_codes=[],
            universe_codes=[],
            evaluation={"status": "not_run"},
        )
    raw = store.encode(doc)
    (other / "report.json").write_bytes(raw)
    (other / "report.md").write_bytes(b"test")
    manifest["files"]["report.json"] = store.sha(raw)
    (other / "manifest.json").write_bytes(store.encode(manifest))
    with Market(source, DAYS[0], DAYS[-1]) as m:
        book = strategy("board-break").replay(m)
        assert len(book.population) == (2 if skipped else 4)
        assert len(book.signals) == (2 if skipped else 0)


@pytest.mark.parametrize(
    "bad",
    [
        "sha",
        "parent_model",
        "parent_time",
        "early_model",
        "dates",
        "parent_selection",
        None,
    ],
)
def test_morning_revalidates_parent_even_before_experiment_start(source, bad):
    def parent(report):
        if bad == "parent_model":
            report["evaluation"]["response_sha256"] = "a" * 64
        if bad == "parent_time":
            report["started_at"] = DAYS[2] + "T09:31:00+08:00"
        if bad == "parent_selection":
            report["selected_codes"] = []

    _, folder = make_tail(source, mutate=parent)

    def opening(report):
        if bad == "early_model":
            report["evaluation"]["started_at"] = DAYS[3] + "T09:35:01+08:00"
        if bad == "sha":
            report["parent"]["sha256"] = "b" * 64
        if bad == "dates":
            report["parent"]["baseline_date"] = DAYS[2]

    make_tail(
        source,
        i=3,
        stage="open-review-5m",
        parent_path=folder / "manifest.json",
        mutate=opening,
    )
    with Market(source, DAYS[3], DAYS[-1]) as m:
        book = strategy("board-break").replay(m)
        assert len(book.signals) == (0 if bad else 2), m.gaps
        assert len(book.batches) == 1 and bool(book.batches[0]["verified"]) == (
            bad is None
        )
        if not bad:
            assert book.signals[0].observed
            assert book.signals[0].parent == store.load(folder / "manifest.json")[1]


def test_later_copy_cannot_remove_original_tail_or_open_review(source):
    import json
    import shutil

    _, folder = make_tail(source)
    make_tail(source, 3, stage="open-review-5m", parent_path=folder / "manifest.json")
    other = folder.with_name(DAYS[4].replace("-", "") + folder.name[8:])
    shutil.copytree(folder, other)
    p = other / "manifest.json"
    p.write_bytes(store.encode({**json.loads(p.read_bytes()), "run_id": other.name}))
    with Market(source, DAYS[2], DAYS[3]) as m:
        b = strategy("board-break").replay(m)
        assert len(b.signals) == 4 and len(b.population) == 4
        assert sum(bool(x.get("outside_session")) for x in b.batches) == 1


def test_unavailable_opening_contrast_cannot_cancel_0940_signal(source):
    _, folder = make_tail(source)
    make_tail(source, 3, stage="open-review-5m", parent_path=folder / "manifest.json")
    make_tail(
        source,
        3,
        stage="open-review",
        parent_path=folder / "manifest.json",
        mutate=lambda x: x.update(opening_comparison={"sha256": "f" * 64}),
    )
    with Market(source, DAYS[2], DAYS[3]) as m:
        book = strategy("board-break").replay(m)
        assert len(book.signals) == 6
        comparison = next(x for x in book.batches if x["stage"] == "open-review")
        assert (
            comparison["opening_comparison"] == "unavailable"
            and comparison["opening_changes"] is None
        )


@pytest.mark.parametrize("bound", [True, False])
def test_archive_compare_excludes_postdated_0935_but_preserves_production(
    source, bound
):
    import json
    import shutil

    from services.board_break_intraday import opening_comparison

    _, parent = make_tail(source)
    _, five = make_tail(
        source, 3, stage="open-review-5m", parent_path=parent / "manifest.json"
    )

    def bind(d):
        if bound:
            d["opening_comparison"] = opening_comparison.compare(
                source / "data/reports/board-break-intraday", d
            )

    ten, _ = make_tail(
        source,
        3,
        stage="open-review",
        parent_path=parent / "manifest.json",
        mutate=bind,
    )
    root = source / "data/reports/board-break-intraday"
    before = opening_comparison.compare(root, ten)
    assert before["status"] == "complete" and before["compared"] == 10
    other = five.with_name(DAYS[4].replace("-", "") + five.name[8:])
    shutil.copytree(five, other)
    manifest = other / "manifest.json"
    manifest.write_bytes(
        store.encode({**json.loads(manifest.read_bytes()), "run_id": other.name})
    )
    assert opening_comparison.compare(root, ten)["status"] == "unavailable"
    with Market(source, DAYS[2], DAYS[3]) as m:
        book = strategy("board-break").replay(m)
        comparison = next(x for x in book.batches if x["stage"] == "open-review")
        assert comparison["opening_compared"] == 10
        assert comparison["opening_reference_sha"] == before["sha256"]
        assert comparison["opening_changes"] == len(before["changes"])


@pytest.mark.parametrize('stage', ['tail', 'open-review-5m', 'open-review'])
@pytest.mark.parametrize('legacy', [False, True])
def test_turnover_keeps_original_astra_rank_and_blocks_observation(source, monkeypatch, stage, legacy):
    import json
    from services.board_break import turnover
    from services.board_break_intraday import astra_api, astra_duels, data, pk, pk_evidence

    def reply(prompt, *, schema, **kwargs):
        # 甲公司代码排在乙公司后，走势更强，但换手超过上限。
        return json.dumps(dict(evidence_sha256=schema['properties']['evidence_sha256']['enum'][0],
                               matches=[dict(id=1, winner=2, basis='走势')]))

    def rank(d):
        d['analysis_version'] = astra_duels.VERSION
        d['pk'] = pk.run_model(pk_evidence.build_evidence(d))

    def apply_rule(d):
        policy = turnover.LEGACY_POLICY if legacy else turnover.POLICY
        d['context']['turnover_policy'] = policy
        for row in d['candidates']:
            basic = dict(date=d['previous_trade_day'], ts_code=row['code'], status='success',
                         source='daily_basic', turnover_rate=55 if row['code']==A else 15,
                         float_share_wan=400 if row['code']==A else 900)
            row['turnover'] = turnover.assess(basic, minute=row['minute'], opening=stage != 'tail', policy=policy)
        rank(d)
        ev = d['evaluation']
        ev['response']['evidence_sha256'] = ev['evidence_sha256'] = data.digest(d['model_input'])
        ev['response_sha256'] = data.digest(ev['response'])
        d['selected_codes'] = []

    monkeypatch.setattr(astra_api, 'generate', reply)
    if stage == 'tail':
        make_tail(source, mutate=apply_rule)
        start = DAYS[2]
    else:
        _, folder = make_tail(source, mutate=rank)
        make_tail(source, i=3, stage=stage, parent_path=folder / 'manifest.json', mutate=apply_rule)
        start = DAYS[3]
    monkeypatch.setattr(astra_api, 'generate', lambda *a, **kw: pytest.fail('回放禁止重新请求模型'))
    with Market(source, start, DAYS[-1]) as market:
        book = strategy('board-break').replay(market)
        assert book.batches[0]['verified'] is True, market.gaps
        assert len(book.signals) == 2 and len(book.matches) == 1
        leader = next(s for s in book.signals if s.code == A)
        assert leader.rank == 1 and leader.ai == '观察' and leader.observed is False
