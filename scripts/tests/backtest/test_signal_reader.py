"""历史选股作为输入，原件和结果表都不能替换当时的信号。"""

from contextlib import closing

import pytest
from backtest.data.calendar import local
from backtest.data.point_in_time import Market
from backtest.reports import archive
from backtest.scorecard import runner, storage
from backtest.service import Job, inspect
from backtest.signals import store

from .conftest import DAYS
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


def test_optional_supplement_uses_stored_names_and_cutoff(target):
    from backtest.signals import playback

    from .conftest import A
    from .test_scanners import save

    source, root = target
    path = root.parent / "new-high" / (END + ".json")
    with Market(source, DAYS[0], END) as market:
        bar = market.daily(END, A)
    save(
        path,
        {
            "date": END,
            "market_count": 2,
            "new_high_count": 1,
            "updated_at": END + " 12:30:00",
            "source": {
                "quote_source": "tushare:daily",
                "adj_factor_source": "tushare:adj_factor",
            },
            "stocks": [
                {
                    "code": A,
                    "name": "甲",
                    "prev_high_date": DAYS[-2],
                    "adj_high": bar.high * bar.factor,
                    "prev_adj_high": 1,
                }
            ],
        },
    )
    result = sync(source, root)
    assert result["signal_history"]["signals"] == result["signals"] + 1
    path.rename(source / "isolated")
    with Market(source, DAYS[0], END) as m:
        early = playback.load(m, ["new-high"], asof=local(END, "21:30"))["new-high"]
        assert not early.signals and early.batches[-1]["status"] == "unverified"
    with Market(source, DAYS[0], END) as m:
        book = playback.load(m, ["new-high"], asof=local(END, "23:20"))["new-high"]
        (s,) = book.signals
        assert s.code == A and s.price == bar.close and s.status == "partial"
        assert s.available_at == local(END, "22:00") and s.origin == "supplement"
    assert job("new-high").params.select(book.signals)[0] == []
    result = runner.run(
        source, root, END, 1, "USER", ["new-high"], now=local(END, "23:20")
    )
    assert result["signals"] == 1 and result["signal_source"] == "signals.sqlite3"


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
