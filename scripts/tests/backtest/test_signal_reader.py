"""历史选股作为输入，原件和结果表都不能替换当时的信号。"""

from contextlib import closing

import pytest
from backtest.data.calendar import local
from backtest.data.point_in_time import Market
from backtest.reports import archive
from backtest.scorecard import runner, storage
from backtest.service import Job, inspect
from backtest.signals import store

from .conftest import A, DAYS
from .fixture_board import make_tail
from .test_scanners import volume

END = DAYS[-1]


@pytest.fixture
def target(source, monkeypatch):
    root = source / "data/reports/backtest"
    monkeypatch.setattr(archive, "ROOT", source)
    monkeypatch.setattr(archive, "OUTPUT", root)
    monkeypatch.setattr(archive, "code_identity", lambda: {"commit": "test"})
    monkeypatch.setattr(
        runner, "window", lambda _, day, n: DAYS[: DAYS.index(day) + 1][-n:]
    )
    return source, root


def sync(source, root, end=END):
    return runner.run(
        source, root, end, 36, "USER", now=local(END, "23:20"), sync_signals=True
    )


def job(*names, start=DAYS[0], end=END):
    return Job(start=start, end=end, strategies=names or ("board-break",))


def test_main_no_db_not_silently_replayed(target):
    source, root = target
    make_tail(source)
    with pytest.raises(ValueError, match="历史库"):
        inspect(source, job())
    assert not (root / store.FILE).exists()


@pytest.mark.parametrize("legacy", [False, True])
def test_macd_next_tracks_both_slots_without_selecting_again(target, legacy, monkeypatch):
    from backtest.registry import strategy
    from backtest.signals import build, playback, query

    from .test_course_screens import macd, macd_child

    source, root = target
    name = "course-macd-next"
    model = strategy(name)
    previous = DAYS[-2]
    for parent, day in zip(DAYS[-3:-1], DAYS[-2:]):
        _, _, sha = macd(source, parent)
        for slot in ("0935", "1400"):
            macd_child(source, parent, day, slot, sha)
    volume(source, END)  # 同一天另一个正式模型也选中 A，不能因此形成多模型重合。
    with monkeypatch.context() as offline:
        offline.setattr(archive, "ROOT", source.parent)
        raw = inspect(source, job(name, start=previous))
        assert raw["signal_source"] == "legacy_archives" and raw["verified_signals"] == 4
    with Market(source, previous, previous) as m:
        old = list(build.project(m, model, model.replay(m), local(previous, "23:20")))
    for b in old:
        b["origin"] = "archive"
        if legacy:
            b.pop("playback")
            b["rows"][0].pop("original_fields")
        else:
            playback.canonical(b)
    root.mkdir(parents=True, exist_ok=True)
    store.save(
        root,
        score_id="sc-old-macd",
        actor="USER",
        day=previous,
        now=local(previous, "23:20"),
        context={previous: {}},
        batches=old,
        outcomes={},
    )
    if legacy:
        with closing(store.connect(root, write=True)) as db, db:
            db.execute("pragma user_version=1")
    result = sync(source, root)
    assert result["standard"] and result["signals"] == 3
    names = storage.load(root, result["score_id"])["request"]["strategies"]
    assert "course-macd-cyq" in names and name not in names
    for file in ("scorecard.json", "sources.json"):
        assert name.encode() not in storage.read(root, result["score_id"], file)
    assert name not in (root / "models.html").read_text()
    assert sync(source, root)["signal_history"]["new_batches"] == 0
    assert query.search(root, strategy="course-macd-cyq")["signals"] == 2
    assert not query.search(root, day=END, overlap=True)["items"]
    rows = query.search(root, strategy=name)["items"]
    assert len(rows) == 4
    assert {(r["day"], r["origin"], r["stage"], r["reason"]) for r in rows} == {
        (day, origin, stage, reason)
        for day, origin in ((previous, "archive"), (END, "monitor"))
        for stage, reason in (
            ("macd-next-0935", "收复开盘"),
            ("macd-next-1400", "午后收回"),
        )
    }
    assert inspect(source, job(name, start=previous))["verified_signals"] == 2
    assert inspect(source, job(name, start=END))["status"] == "missing_data"
    with pytest.raises(ValueError, match="仅历史研究"):
        runner.run(source, root, END, 36, "USER", [name], now=local(END, "23:20"))


def test_macd_next_keeps_failed_and_missing_tracking_separate(target):
    from backtest.signals import query

    from .test_course_screens import macd, macd_child

    source, root = target
    macd(source, DAYS[-2])
    macd_child(source, DAYS[-2], END, "0935", "0" * 64)
    sync(source, root)
    name = "course-macd-next"
    latest = query.search(root, day=END, strategy=name)
    assert latest["batch_states"] == {"source_failed": 1, "unarchived": 1}
    assert latest["signals"] is None
    assert not query.search(root, day=END, strategy=name, overlap=True)["batch_states"]


@pytest.mark.parametrize("legacy", [False, True])
@pytest.mark.parametrize(
    "name,reader", [("course-yin-pool", "_new_pool"), ("course-yin-close", "_track")]
)
def test_yin_replays_keep_old_recomputations_and_monitor_new_days(
    target, monkeypatch, legacy, name, reader
):
    from backtest.registry import strategy
    from backtest.signals import build, playback, query
    from backtest.strategies import yin_close
    from backtest.strategies.course_screens import YIN
    from backtest.strategies.post_sources import Archive, Item
    from backtest.strategies.selection import RULE

    from .conftest import B
    from .test_course_screens import course
    from .test_selection_risk import CASE, notices

    source, root = target
    previous = DAYS[-2]
    model = strategy(name)

    def recompute(m, day, stage="yin-pool"):
        if day < previous:
            raise ValueError("缺行情")
        items = [Item(A, "甲", stage, "0")]
        if day == END:
            items.append(Item(B, "乙", stage, "1"))
        return Archive("recomputed", "v1", "complete", local(day, "20:00"), items)

    monkeypatch.setattr(yin_close, reader, recompute)
    # 正式收盘名单为空，核验记录不能补入正式名单，未归档的盘中时槽仍须留缺。
    course(
        source,
        END,
        "yin-break",
        "2015",
        dict(YIN),
        {"breakout_count": 0, "variant_hit_count": 0, "pullback_doji_count": 0},
        breakouts=[],
        variants=[],
        pullback_dojis=[],
    )
    notices(source, (B, END, "20:00", CASE))
    with Market(source, previous, previous) as m:
        if legacy:
            m.legacy_selection = frozenset((previous, name, s) for s in model.stages)
        old = list(build.project(m, model, model.replay(m), local(previous, "23:20")))
    for batch in old:
        batch["origin"] = "recomputed"
        if legacy:
            batch.pop("playback")
            batch["rows"][0].pop("original_fields")
        else:
            playback.canonical(batch)
    root.mkdir(parents=True, exist_ok=True)
    store.save(
        root,
        score_id="sc-old-yin",
        actor="USER",
        day=previous,
        now=local(previous, "23:20"),
        context={previous: {}},
        batches=old,
        outcomes={},
    )
    if legacy:
        with closing(store.connect(root, write=True)) as db, db:
            db.execute("pragma user_version=1")
    result = sync(source, root)
    assert result["standard"]
    names = storage.load(root, result["score_id"])["request"]["strategies"]
    assert name not in names
    assert {n for n in names if n.startswith("course-yin-")} == {
        "course-yin-break",
        "course-yin-live",
        "course-yin-variant",
        "course-yin-doji",
    }
    for file in ("scorecard.json", "sources.json"):
        assert name.encode() not in storage.read(root, result["score_id"], file)
    assert name not in (root / "models.html").read_text()
    page = storage.read(root, result["score_id"], "index.html").decode()
    assert "当日新增待突破名单仅作交叉核验，不计分" in page
    assert "首破、反包和回踩的收盘复算只用于排查差异" in page
    assert "分别统计当天新增" not in page
    history = query.search(root, strategy=name)
    assert len(history["items"]) == 2 * len(model.stages)
    observed = {
        (r["day"], r["stage"], r["origin"], r["code"]) for r in history["items"]
    }
    assert observed == {
        (day, stage, origin, A)
        for day, origin in ((END, "monitor"), (previous, "recomputed"))
        for stage in model.stages
    }
    assert all(RULE in r["rule"] for r in history["items"] if r["day"] == END)
    for formal in ("course-yin-break", "course-yin-variant", "course-yin-doji"):
        assert query.search(root, day=END, strategy=formal)["signals"] == 0
    assert query.search(root, day=END, strategy="course-yin-live")["signals"] is None
    assert not query.search(root, day=END, strategy=name, overlap=True)["batch_states"]
    assert query.search(root, day=DAYS[-3], strategy=name)["signals"] is None
    replay = inspect(source, job(name, start=previous))
    assert replay["verified_signals"] == len(model.stages)
    assert inspect(source, job(name, start=END))["status"] == "missing_data"
    assert sync(source, root)["signal_history"]["new_batches"] == 0


@pytest.mark.parametrize(
    "names",
    [
        ["course-yin-pool"],
        ["course-yin-close"],
        ["course-yin-break", "course-yin-pool"],
        ["course-yin-variant", "course-yin-close"],
    ],
)
def test_yin_replays_reject_new_scorecards_even_with_explicit_books(target, names):
    from backtest.scorecard.build import assemble

    source, root = target
    now = local(END, "23:20")
    with pytest.raises(ValueError, match="仅历史研究"):
        runner.run(source, root, END, 36, "USER", names, now=now)
    with Market(source, END, END) as m, pytest.raises(ValueError, match="仅历史研究"):
        assemble(m, names, now, books={})
    assert not root.exists()


@pytest.mark.parametrize("legacy", [False, True])
def test_0408_preserves_old_picks_and_monitors_new_weak_and_string_lists(
    target, monkeypatch, legacy
):
    from backtest.signals import courses, playback, query
    from services.shape_pilot.additional import STRING_TABLE

    from .conftest import B
    from .test_scanners import save

    source, root = target
    weak, string = "course-0408-weak", "course-0408-string"
    previous = DAYS[-2]
    monkeypatch.setattr(courses, "START", previous)
    for prior, day in zip(DAYS[-3:-1], DAYS[-2:]):
        plan = {
            "trade_date": day,
            "version": courses.PLAN_VERSION,
            "input_by": "launchd",
            "prepared_at": local(day, "08:40").isoformat(),
            "signal": {
                "date": prior,
                "status": "complete",
                "coverage": {
                    k: {"status": "complete"}
                    for k in ("weak", "volume", "reexpand", "string")
                },
                "models": {
                    "weak": [{"code": A, "name": "甲"}],
                    "volume": [{"code": A, "name": "甲"}],
                    "string": [{"code": A, "name": "甲"}, {"code": B, "name": "乙"}],
                },
            },
        }
        path = root.parent / "course-models/0408/monitor/prepared" / day
        signed = dict(plan, sha256=store.fingerprint(plan))
        save(path / "selection.json", signed, day, "08:50")
    # R37 的两只观察股分别与 R36、R25 同日重合，不能替代或增加正式选股。
    save(
        root.parent / "string-yang" / f"{END}.md",
        f"# 串阳首阴股票池 · {END}  [判断]\n## 今日结果\n- 命中数量：1\n"
        f"## 首阴确认池（只列已出现第一根阴线）[判断]\n{STRING_TABLE}\n|---|\n"
        f"| {B[:6]} | 乙 | 行业 | 5 | 3.00% | 9.00% | -1.00% | 1.20x | 1.30x |"
        f" {DAYS[-6]}~{previous} |\n",
    )
    with Market(source, previous, previous) as m:
        old = courses.prepared(m, previous, local(previous, "23:20"))
    for batch in old:
        batch["origin"] = "supplement"
        if not legacy:
            playback.canonical(batch)
    root.mkdir(parents=True, exist_ok=True)
    store.save(
        root,
        score_id="sc-old-0408",
        actor="USER",
        day=previous,
        now=local(previous, "23:20"),
        context={previous: {}},
        batches=old,
        outcomes={},
    )
    if legacy:
        with closing(store.connect(root, write=True)) as db, db:
            db.execute("pragma user_version=1")
    result = sync(source, root)
    assert result["standard"]
    names = storage.load(root, result["score_id"])["request"]["strategies"]
    assert "string-yang" in names and string not in names
    page = (root / "models.html").read_text()
    assert "string-yang" in page and "course-0408-volume" in page
    assert sync(source, root)["signal_history"]["new_batches"] == 0
    for name, codes in ((weak, {A}), (string, {A, B})):
        assert name not in page
        rows = query.search(root, strategy=name)["items"]
        assert len(rows) == 2 * len(codes)
        assert {(r["day"], r["origin"], r["code"]) for r in rows} == {
            (day, origin, code)
            for day, origin in ((previous, "supplement"), (END, "monitor"))
            for code in codes
        }
        replay = inspect(source, job(name, start=previous))
        assert replay["verified_signals"] == len(codes)
        assert inspect(source, job(name, start=END))["verified_signals"] == 0
    assert not query.search(root, day=END, overlap=True)["items"]
    for name, code, origin in (
        ("course-0408-volume", A, "supplement"),
        ("string-yang", B, "archive"),
    ):
        rows = query.search(root, day=END, strategy=name)["items"]
        assert [(r["code"], r["origin"]) for r in rows] == [(code, origin)]


@pytest.mark.parametrize(
    "names",
    [["course-0408-weak"], ["course-0408-string"], ["string-yang", "course-0408-string"]],
)
def test_0408_monitor_scorecards_rejected_before_writes(target, names):
    from backtest.scorecard.build import assemble

    source, root = target
    now = local(END, "23:20")
    with pytest.raises(ValueError, match="仅历史研究"):
        runner.run(source, root, END, 36, "USER", names, now=now)
    with Market(source, END, END) as m, pytest.raises(ValueError, match="仅历史研究"):
        assemble(m, names, now, books={})
    assert not root.exists()


@pytest.mark.parametrize("state", ["complete", "unarchived"])
def test_retired_breakout_stays_queryable_without_new_batches_or_scores(target, state):
    from backtest.signals import playback, query

    from .test_signal_history import record, write

    source, root = target
    root.mkdir(parents=True, exist_ok=True)
    name = "trend-breakout"
    codes = (A,) if state == "complete" else ()
    old = record(name, codes, state, "trend-30-launch-1", name)
    old["origin"] = "recomputed"
    if state == "unarchived":
        old["provisional"] = True
    write(root, [playback.canonical(old)])
    volume(source, END)
    result = sync(source, root)
    assert result["standard"] and result["signals"] == 1
    meta = storage.load(root, result["score_id"])
    assert name not in meta["request"]["strategies"]
    assert "trend-leader" in meta["request"]["strategies"]
    assert name not in (root / "models.html").read_text()
    assert name.encode() not in storage.read(root, result["score_id"], "scorecard.json")
    assert sync(source, root)["signal_history"]["new_batches"] == 0
    history = query.search(root, strategy=name)
    assert history["batch_states"] == {state: 1}
    assert history["signals"] == old["n"]
    assert [row["day"] for row in history["items"]] == [DAYS[0]] * len(codes)
    with pytest.raises(ValueError, match="未知策略"):
        runner.run(source, root, END, 36, "USER", [name], now=local(END, "23:20"))


@pytest.mark.parametrize("codes", [(A,), ()])
@pytest.mark.parametrize(
    "name", ["trend-breakout", "limit-contraction-close", "course-amp-close"]
)
def test_inactive_replays_preserve_verified_display_only_lists(target, codes, name):
    from backtest.signals import query

    from .test_signal_history import record, write

    source, root = target
    root.mkdir(parents=True, exist_ok=True)
    old = record(name, codes, "partial", "old-rule", name)
    old["origin"] = "recomputed"
    for row in old["rows"]:
        row.update(
            price=10.0, rank=None, industry=None, ai=None, model=None, observed=None
        )
    write(root, [old])
    with closing(store.connect(root, write=True)) as db, db:
        db.execute("pragma user_version=1")
    if codes:
        with closing(store.connect(root, write=True)) as db, db:
            db.execute("update signals set name='被篡改'")
        with pytest.raises(ValueError, match="摘要"):
            sync(source, root)
        with closing(store.connect(root, write=True)) as db, db:
            assert db.execute("pragma user_version").fetchone()[0] == 1
            db.execute("update signals set name='甲'")
    sync(source, root)
    assert sync(source, root)["signal_history"]["new_batches"] == 0
    history = query.search(root, strategy=name)
    assert history["batch_states"] == {"partial": 1}
    assert history["signals"] == old["n"]
    if name in ("limit-contraction-close", "course-amp-close"):
        # v1 存量只有展示字段，不能把它当成有完整回放凭据的名单。
        with pytest.raises(ValueError, match="回测凭据"):
            inspect(source, job(name))


@pytest.mark.parametrize("live", [True, False])
def test_amp_close_stays_offline_and_never_replaces_1450(target, monkeypatch, live):
    from backtest.registry import strategy
    from backtest.signals import build, playback, query
    from backtest.strategies import derived

    from .test_course_screens import amp_live
    from .test_derived import amp_close_sample
    from .test_selection_risk import CASE, notices

    source, root = target
    close, tail = "course-amp-close", "course-amp-20cm"
    previous = DAYS[-2]
    codes = ["300001.SZ", "300002.SZ"]
    amp_close_sample(source, DAYS[-3], previous, codes)
    notices(source, (codes[1], previous, "20:00", CASE))
    if live:
        amp_live(source)
    with monkeypatch.context() as offline:
        offline.setattr(archive, "ROOT", source.parent)
        with Market(source, previous, previous) as market:
            model = strategy(close)
            book = playback.load(market, [close])[close]
            assert market.signal_source == "legacy_archives"
            assert [s.code for s in book.signals] == codes[:1]
            assert set(book.batches[0]["selection_risk"]["excluded"]) == {codes[1]}
            (old,) = build.project(market, model, book, local(previous, "23:20"))
    root.mkdir(parents=True, exist_ok=True)
    store.save(
        root,
        score_id="sc-old-amp",
        actor="USER",
        day=previous,
        now=local(previous, "23:20"),
        context={previous: {}},
        batches=[playback.canonical(old)],
        outcomes={},
    )
    revision = query.search(root, strategy=close)["items"][0]["revision"]
    monkeypatch.setattr(derived, "amplitude", lambda *_: pytest.fail("日更不得复算 R14"))
    result = sync(source, root)
    assert result["standard"] and result["signals"] == int(live)
    names = storage.load(root, result["score_id"])["request"]["strategies"]
    assert tail in names and close not in names
    for file in ("scorecard.json", "sources.json"):
        assert close.encode() not in storage.read(root, result["score_id"], file)
    assert sync(source, root)["signal_history"]["new_batches"] == 0
    saved = query.search(root, strategy=close)
    assert saved["batch_states"] == {"complete": 1}
    assert saved["items"][0]["revision"] == revision
    assert inspect(source, job(close, start=previous))["verified_signals"] == 1
    assert inspect(source, job(close, start=END))["status"] == "missing_data"
    formal = query.search(root, strategy=tail, day=END)
    if live:
        assert formal["signals"] == 1 and formal["items"][0]["stage"] == "amp-20cm-1450"
    else:
        assert formal["signals"] is None and formal["batch_states"] == {"unarchived": 1}


@pytest.mark.parametrize(
    "names", [["course-amp-close"], ["course-amp-20cm", "course-amp-close"]]
)
def test_amp_close_cannot_publish_scorecards(target, names):
    source, root = target
    with pytest.raises(ValueError, match="course-amp-close.*成绩单"):
        runner.run(source, root, END, 36, "USER", names, now=local(END, "23:20"))
    assert not root.exists()


def test_daily_import_uses_only_final_c_and_keeps_old_replays(target, monkeypatch):
    from backtest.registry import strategy
    from backtest.signals import build, playback, query
    from backtest.strategies import volume_c
    from backtest.strategies.post_sources import Archive, Item

    from .test_volume_c import CALC, LIVE, sealed

    source, root = target
    sealed(source)
    previous = DAYS[-2]

    def historical(market, day, stage):
        return "old-c", Archive(
            "recomputed",
            "old-c",
            "partial",
            local(day, "21:30"),
            [Item(A, "甲", "旧 C 复算", "C/" + A)],
        )

    monkeypatch.setattr(volume_c, "recompute", historical)
    model = strategy(CALC)
    with Market(source, previous, previous) as m:
        (batch,) = build.project(m, model, model.replay(m), local(previous, "23:20"))
    assert batch["n"] == 1
    pending = dict(
        batch,
        day=DAYS[0],
        n=None,
        rows=[],
        state="unarchived",
        batch=None,
        source_at=None,
        provisional=True,
        playback={"batches": [], "matches": [], "minutes": [], "population": []},
    )
    root.mkdir(parents=True)
    store.save(
        root,
        score_id="sc-old-c",
        actor="USER",
        day=previous,
        now=local(previous, "23:20"),
        context={DAYS[0]: {}, previous: {}},
        batches=[playback.canonical(b) for b in (pending, batch)],
        outcomes={},
    )
    monkeypatch.setattr(volume_c, "recompute", lambda *_: pytest.fail("日更不应复算 C"))
    old = query.search(root, strategy=CALC)
    result = sync(source, root)
    assert result["standard"] and result["signals"] == 1
    info = storage.load(root, result["score_id"])
    assert LIVE in info["request"]["strategies"]
    assert CALC not in info["request"]["strategies"]
    for file in ("scorecard.json", "sources.json"):
        assert CALC.encode() not in storage.read(root, result["score_id"], file)
    assert query.search(root, strategy=LIVE)["signals"] == 1
    kept = query.search(root, strategy=CALC)
    assert kept["batch_states"] == old["batch_states"] == {"partial": 1, "unarchived": 1}
    assert kept["items"][0]["revision"] == old["items"][0]["revision"]
    assert sync(source, root)["signal_history"]["new_batches"] == 0
    assert "仅离线复算" in (root / "models.html").read_text()
    manual = runner.run(source, root, END, 2, "USER", [CALC], now=local(END, "23:20"))
    assert manual["signals"] == 1 and not manual["standard"]
    assert manual["signal_source"] == "signals.sqlite3"
    with pytest.raises(ValueError, match="标准成绩"):
        runner.run(source, root, END, 36, "USER", [CALC], sync_signals=True)


def test_direct_after_removing_reports_keeps_pk_and_minutes(target, monkeypatch):
    from backtest.service import _replay
    from backtest.strategies import board_break

    source, root = target
    _, folder = make_tail(source)
    for stage in ("open-review-5m", "open-review"):
        make_tail(source, 3, stage=stage, parent_path=folder / "manifest.json")
    with Market(source, DAYS[0], END) as m:
        raw = board_break.replay(m)
        minutes = m._minutes.copy()
    result = sync(source, root)
    assert result["signal_source"] == "signals.sqlite3"
    (root.parent / "board-break-intraday").rename(source / "isolated")
    monkeypatch.setattr(
        board_break, "replay", lambda *_: pytest.fail("不应再从原件选股")
    )
    with Market(source, DAYS[0], END) as m:
        book = _replay(m, job())
        assert book.signals == sorted(
            raw.signals, key=lambda s: (s.available_at, s.strategy, s.batch, s.code)
        )
        assert m._minutes == minutes
        assert book.matches == raw.matches and book.population == raw.population
        assert book.batches == raw.batches
    coverage = inspect(source, job())
    assert coverage["verified_signals"] == 6 and coverage["opening_compared"] == 10
    assert coverage["signal_source"] == "signals.sqlite3"
    replay = runner.run(source, root, END, 36, "USER", now=local(END, "23:20"))
    assert replay["score_id"] == result["score_id"]
    assert sync(source, root)["signal_history"]["new_batches"] == 0


def test_ignore_future_feedback_and_filter_dates(target):
    source, root = target
    for d in DAYS[-3:]:
        volume(source, d)
    sync(source, root)
    with closing(store.connect(root, write=True)) as db, db:
        db.execute("update outcomes set t1=555,detail='corrupted'")
    d = DAYS[-2]
    r = inspect(source, job("volume-buildup", start=d, end=d))
    assert r["verified_signals"] == 1
    s = runner.run(
        source, root, d, 1, "USER", ["volume-buildup"], now=local(END, "23:20")
    )
    import gzip
    import json

    sample = json.loads(
        gzip.decompress(storage.read(root, s["score_id"], "samples.jsonl.gz"))
    )
    assert sample["states"]["1"] == "pending" and sample["returns"]["1"] is None
    assert sample["day"] == d


@pytest.mark.parametrize(
    "sql",
    [
        "update signals set price=price+1",
        "delete from signals",
        "update batches set state='complete' where strategy='volume-buildup'",
        "delete from heads where strategy='volume-buildup'",
    ],
)
def test_bad_snapshot_never_falls_back_to_raw(target, sql):
    source, root = target
    volume(source, END)
    sync(source, root)
    with closing(store.connect(root, write=True)) as db, db:
        db.execute(sql)
    with pytest.raises(ValueError):
        inspect(source, job("volume-buildup"))


def test_sync_failure_preserves_existing_heads(target, monkeypatch):
    source, root = target
    volume(source, DAYS[-2])
    sync(source, root, DAYS[-2])
    volume(source, END)

    def abort(*args, **kwargs):
        raise RuntimeError("模拟发布失败")

    monkeypatch.setattr(storage, "publish", abort)
    with pytest.raises(RuntimeError):
        sync(source, root)
    with closing(store.connect(root)) as db:
        assert store.totals(db)["end"] == DAYS[-2]
        assert db.execute("select count(*) from runs").fetchone()[0] == 1
        assert db.execute("pragma integrity_check").fetchone()[0] == "ok"


def test_new_day_incremental_and_early_sync(target, monkeypatch):
    from backtest.strategies import board_break

    source, root = target
    make_tail(source)
    first = sync(source, root, DAYS[-2])
    real = board_break.replay

    def last_day_only(m):
        assert m.days == [END]
        return real(m)

    monkeypatch.setattr(board_break, "replay", last_day_only)
    (root.parent / "board-break-intraday").rename(source / "isolated")
    runner.run(
        source, root, END, 36, "USER", now=local(END, "18:00"), sync_signals=True
    )
    volume(source, END)
    result = sync(source, root)
    assert result["signals"] == first["signals"] + 1
    assert inspect(source, job())["verified_signals"] == 2
    assert inspect(source, job("volume-buildup", start=END))["verified_signals"] == 1
    assert sync(source, root)["signal_history"]["new_batches"] == 0


@pytest.mark.parametrize("legacy", [False, True])
def test_new_high_only_replays_old_picks_and_keeps_new_observations(target, legacy):
    from backtest.signals import playback, query
    from backtest.strategies.selection import RULE

    from .test_selection_risk import high_file, seal_high_history

    source, root = target
    name, previous = "new-high", DAYS[-2]
    high_file(source, previous)
    seal_high_history(source, root, previous, legacy=legacy)
    high_file(source)
    volume(source, END)  # 正式模型也命中 A，不能让新高观察变成第二票。
    result = sync(source, root)
    assert result["standard"] and result["signals"] == 1
    assert name not in storage.load(root, result["score_id"])["request"]["strategies"]
    assert name.encode() not in storage.read(root, result["score_id"], "scorecard.json")
    page = (root / "models.html").read_text()
    assert name not in page and "board-break-close" in page and "volume-record" in page
    rows = query.search(root, strategy=name)["items"]
    assert [(r["day"], r["origin"], r["code"]) for r in rows] == [
        (END, "monitor", A),
        (previous, "supplement", A),
    ]
    assert rows[0]["state"] == "partial" and rows[0]["rule"].endswith(RULE)
    assert not query.search(root, day=END, overlap=True)["items"]
    assert not query.search(root, strategy=name, day=END, overlap=True)["batch_states"]
    (root.parent / "new-high").rename(source / "isolated")
    assert sync(source, root)["signal_history"]["new_batches"] == 0
    with Market(source, previous, END) as m:
        early = playback.load(m, [name], asof=local(previous, "21:30"))[name]
        assert not early.signals and early.batches[-1]["status"] == "unverified"
    with Market(source, previous, END) as m:
        book = playback.load(m, [name], asof=local(END, "23:20"))[name]
        (s,) = book.signals
        assert s.day == previous and s.code == A and s.price == m.daily(previous, A).close
        assert s.status == "partial" and s.origin == "supplement"
        assert s.available_at == local(previous, "22:00")
    assert job(name).params.select(book.signals)[0] == []
    assert inspect(source, job(name, start=previous))["verified_signals"] == 1
    assert inspect(source, job(name, start=END))["verified_signals"] == 0


@pytest.mark.parametrize("state", ["unarchived", "source_failed", "partial"])
def test_new_high_observation_distinguishes_gaps_from_filtered_list(target, state):
    import json

    from backtest.signals import playback, query

    from .test_scanners import save
    from .test_selection_risk import CASE, high_file, notices

    source, root = target
    path = root.parent / "new-high" / (END + ".json")
    if state == "source_failed":
        save(path, {"date": DAYS[-2]})
    if state == "partial":
        original = high_file(source)
        notices(source, (A, END, "19:00", CASE))
    sync(source, root)
    with closing(store.connect(root)) as db:
        ((batch, _),) = playback._day(db, END, {"new-high"})
    assert batch["origin"] == "monitor" and batch["state"] == state
    assert batch["n"] == (0 if state == "partial" else None)
    if state == "partial":
        assert A in batch["selection_risk"]["excluded"]
        assert json.loads(path.read_text()) == original
    board = query.search(root, day=END, strategy="board-break-close", overlap=True)
    assert board["batch_states"] == {"unarchived": 1}


@pytest.mark.parametrize("names", [["new-high"], ["volume-record", "new-high"]])
def test_new_high_rejects_new_scores_before_writes(target, names):
    from backtest.scorecard.build import assemble

    source, root = target
    now = local(END, "23:20")
    with pytest.raises(ValueError, match="仅历史研究"):
        runner.run(source, root, END, 36, "USER", names, now=now)
    with Market(source, END, END) as m, pytest.raises(ValueError, match="仅历史研究"):
        assemble(m, names, now, books={})
    assert not root.exists()


def test_missing_day_is_gap_not_empty_or_raw(target):
    source, root = target
    sync(source, root, DAYS[-2])
    volume(source, END)
    data = inspect(source, job("volume-buildup", start=END))
    assert data["status"] == "missing_data" and data["by_slot"][0]["candidates"] is None
    assert data["unarchived"] == 1 and data["signal_source"] == "signals.sqlite3"
    assert any(k.startswith("sqlite:signals:") for k in data["data_gaps"])


def test_missing_format_never_upgrades_damaged_current_db(target):
    source, root = target
    volume(source, END)
    sync(source, root)
    with closing(store.connect(root, write=True)) as db, db:
        db.execute("update batches set detail='{}' where strategy='volume-buildup'")
    with pytest.raises(ValueError, match="回测凭据"):
        sync(source, root)


def test_display_library_upgrade_validates_original_list(target):
    from backtest.registry import strategy
    from backtest.signals import build

    source, root = target
    volume(source, END)
    model = strategy("volume-buildup")
    with Market(source, END, END) as m:
        (batch,) = build.project(m, model, model.replay(m), local(END, "23:20"))
    batch.pop("playback")
    batch["rows"][0].pop("original_fields")
    root.mkdir(parents=True)
    store.save(
        root,
        score_id="sc-display-only",
        actor="USER",
        now=local(END, "23:20"),
        day=END,
        context={END: {}},
        batches=[batch],
        outcomes={},
    )
    with closing(store.connect(root, write=True)) as db, db:
        db.execute("pragma user_version=1")
        db.execute("update signals set name='同数量的另一份名单'")
    with pytest.raises(ValueError, match="回测凭据"):
        inspect(source, job("volume-buildup", start=END))
    with pytest.raises(ValueError, match="旧版已核名单"):
        sync(source, root)
    with closing(store.connect(root, write=True)) as db, db:
        assert db.execute("pragma user_version").fetchone()[0] == 1
        assert db.execute("select count(*) from runs").fetchone()[0] == 1
        db.execute("update signals set name=?", (batch["rows"][0]["name"],))
    assert sync(source, root)["signal_source"] == "signals.sqlite3"
    with closing(store.connect(root)) as db:
        assert db.execute("pragma user_version").fetchone()[0] == store.VERSION
        assert db.execute("select count(*) from runs").fetchone()[0] == 2
        assert (
            db.execute("select count(*) from signals where revision=1").fetchone()[0]
            == 1
        )


def test_both_engines_and_grid_run_without_raw_selection_files(target, monkeypatch):
    from backtest.service import execute
    from backtest.strategies import board_break
    from tools.backtest_verify import verify

    from .test_service import job as experiment
    from .test_service import optional

    optional()
    source, root = target
    for i in range(1, 6):
        make_tail(source, i)
    params = {"hold": 1, "stages": ["tail"]}
    experiments = [
        experiment(params=params),
        experiment(engine="rqalpha", params=params),
        experiment(
            operation="optimize",
            params=params,
            grid={"axes": {"top_k": [1, 3]}, "train_days": 4, "test_days": 3},
        ),
    ]
    # 先在独立旧目录计算同一批原件作对照，再移走全部原件，禁用原适配器。
    with monkeypatch.context() as legacy:
        legacy.setattr(archive, "ROOT", source.parent)
        original = [
            archive.load(root, execute(source, root, p, "USER")["run_id"])
            for p in experiments
        ]
    sync(source, root)
    (root.parent / "board-break-intraday").rename(source / "isolated")
    monkeypatch.setattr(
        board_break, "replay", lambda *_: pytest.fail("回测不应重新选股")
    )
    for p, ref in zip(experiments, original, strict=True):
        info = execute(source, root, p, "USER")
        current = archive.load(root, info["run_id"])
        assert (
            info["signal_source"]
            == current.manifest["signal_source"]
            == "signals.sqlite3"
        )
        assert current.json("data_coverage")["signal_source"] == "signals.sqlite3"
        assert current.json("study") == ref.json("study")
        assert current.json("metrics") == ref.json("metrics")
        if p.operation == "optimize":
            assert current.json("optimization") == ref.json("optimization")
        for key in archive.TABLES:
            assert current.rows(key) == ref.rows(key)
    # 回测已经完成。独立对账工具仍可使用实验包留存的原清单指纹核对原件。
    (source / "isolated").rename(root.parent / "board-break-intraday")
    assert verify(source, root, info["run_id"])["status"] == "verified"


def test_rollover_upgrades_days_outside_window_without_rescoring(target, monkeypatch):
    from backtest.registry import strategy
    from backtest.signals import build

    source, root = target
    old = DAYS[-3:-1]
    for day in DAYS[-3:]:
        volume(source, day)
    model = strategy("volume-buildup")
    with Market(source, *old) as m:
        original = list(build.project(m, model, model.replay(m), local(END, "23:20")))
    for b in original:
        b.pop("playback")
        b["rows"][0].pop("original_fields")
    root.mkdir(parents=True)
    store.save(
        root,
        score_id="sc-display",
        actor="USER",
        now=local(old[-1], "23:20"),
        day=old[-1],
        context={d: {"old": True} for d in old},
        batches=original,
        outcomes={},
    )
    with closing(store.connect(root, write=True)) as db, db:
        db.execute("pragma user_version=1")
    monkeypatch.setattr(runner, "window", lambda *_: DAYS[-2:])
    receipt = sync(source, root)
    assert receipt["signals"] == 2 and receipt["signal_history"]["signals"] == 3
    assert inspect(source, job("volume-buildup", start=old[0]))["verified_signals"] == 3
    assert sync(source, root)["signal_history"]["new_batches"] == 0
    with closing(store.connect(root)) as db:
        assert db.execute("select count(*) from runs").fetchone()[0] == 2


def test_commit_failure_keeps_only_prior_dashboard_and_retry_recovers(
    target, monkeypatch
):
    source, root = target
    volume(source, DAYS[-2])
    previous = sync(source, root, DAYS[-2])
    volume(source, END)
    before = (root / "dashboard.html").read_bytes()
    with monkeypatch.context() as fail:

        def after_staging(db):
            assert list(storage.root(root).glob(".pending-sc-*"))
            raise RuntimeError("提交前失败")

        fail.setattr(store, "totals", after_staging)
        with pytest.raises(RuntimeError, match="提交前失败"):
            sync(source, root)
    assert [x["score_id"] for x in storage.history(root)["items"]] == [
        previous["score_id"]
    ]
    assert (root / "dashboard.html").read_bytes() == before
    with closing(store.connect(root)) as db:
        assert store.totals(db)["end"] == DAYS[-2]
    current = sync(source, root)
    assert storage.history(root)["items"][0]["score_id"] == current["score_id"]
    assert not list(storage.root(root).glob(".pending-sc-*"))


def test_missing_data_in_supplement_is_not_source_failure(target, monkeypatch):
    from backtest.signals import courses

    source, root = target

    def incomplete(*_):
        yield courses.packet(
            END, "course-0323", "0323 · MA4 二波", "wave", None, state="missing_data"
        )

    monkeypatch.setattr(courses, "read", incomplete)
    sync(source, root)
    data = inspect(source, job("course-0323", start=END))
    assert (
        data["status"] == "missing_data"
        and data["by_slot"][0]["state"] == "missing_data"
    )
    result = runner.run(
        source, root, END, 1, "USER", ["course-0323"], now=local(END, "23:20")
    )
    assert result["status"] == "missing_data" and result["today_signals"] is None


def test_no_standard_home_from_outside_project_or_missing_date(target, monkeypatch):
    source, root = target
    volume(source, DAYS[-2])
    old = sync(source, root, DAYS[-2])
    result = runner.run(source, root, END, 36, "USER", now=local(END, "23:20"))
    assert old["standard"] and not result["standard"]
    assert old["score_id"] in (root / "dashboard.html").read_text()
    monkeypatch.setattr(archive, "ROOT", source.parent)
    result = runner.run(source, root, DAYS[-2], 36, "USER", now=local(END, "23:20"))
    assert not result["standard"]
    assert old["score_id"] in (root / "dashboard.html").read_text()


def test_post_commit_publication_error_can_reuse_checked_package(target, monkeypatch):
    source, root = target
    volume(source, END)
    with monkeypatch.context() as fail:

        def error(*args, **kwargs):
            raise OSError("模拟暂存包移动失败")

        fail.setattr(storage, "refresh", error)
        with pytest.raises(RuntimeError, match="已提交"):
            sync(source, root)
    assert not storage.history(root)["items"]
    with closing(store.connect(root)) as db:
        previous = store.totals(db)
    retry = sync(source, root)
    assert (
        retry["score_id"] == previous["score_id"]
        and retry["signal_history"]["id"] == previous["id"]
    )
    assert storage.history(root)["items"][0]["score_id"] == retry["score_id"]
