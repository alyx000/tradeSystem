"""低位分型 K 线。只用合成输入和临时归档，不访问真实通知。"""

from datetime import date, timedelta
import json
import os
from types import SimpleNamespace

import pytest

from backtest.data.calendar import local
from services.board_break_intraday.data import digest
from services.julei_fractal import FOLDER, STAGES, VERSION, feedback, job, scanner
from services.julei_fractal.archive import validate
from services.julei_fractal.pattern import Bar, evaluate
from tools import julei_fractal


def series():
    # 两次反弹、三次抬高的波谷，五连阳首次过第二高点，后两天依次缩量。
    def day(o, h, low, c, v):
        return Bar(o, h, low, c, v, 0.02, 15.0)

    return [day(11, 12, 10, 10.5, 60)] * 48 + [
        day(8.1, 8.9, 8, 8.8, 140),
        day(8.9, 9.3, 8.8, 9, 130),
        day(9.0, 9.2, 8.6, 8.7, 70),
        day(8.7, 8.8, 8.2, 8.4, 60),
        day(8.5, 9.3, 8.4, 9.1, 130),
        day(9.1, 10.05, 9, 9.95, 180),
        day(9.6, 9.9, 9.2, 9.3, 85),
        day(8.8, 9.1, 8.6, 9, 90),
        day(9, 9.3, 8.9, 9.1, 100),
        day(9.1, 9.6, 9, 9.5, 105),
        day(9.5, 9.8, 9.4, 9.7, 115),
        day(9.7, 10.3, 9.6, 10.11, 170),
        day(10.16, 10.35, 9.77, 9.82, 130),
        day(9.82, 9.85, 9.5, 9.65, 90),
    ]


def test_signal_is_as_of_and_below_h2_retest_allowed():
    bars = series()
    first = evaluate(bars[:-1], 1)
    second = evaluate(bars, 2)
    assert first["pivots"] == [48, 49, 51, 53, 55]
    assert second["streak"] == first["streak"] == 5
    assert first["vol_ratio"] == pytest.approx(130 / 170)
    assert second["vol_ratio"] == pytest.approx(90 / 130)
    assert not evaluate(bars[1:], 1)


@pytest.mark.parametrize(
    "index,change",
    [
        (-1, {"vol": 130}),
        (-2, {"vol": 170}),
        (-1, {"close": 9.83}),
        (-2, {"open": 9.8}),
        (-3, {"vol": 50}),
        (-3, {"gain": 0.071}),
        (-3, {"up": 10.11}),
        (-4, {"open": 9.7}),
        (51, {"low": 7.95}),
        (55, {"low": 8.2}),
        (49, {"high": 10.05}),
        (53, {"high": 10.11}),
        (54, {"vol": 2000}),
    ],
)
def test_reject_wrong_order_or_volume(index, change):
    from dataclasses import replace

    bars = series()
    bars[index] = replace(bars[index], **change)
    assert evaluate(bars, 2) is None


def test_gap_in_history_is_not_a_zero():
    bars = series()
    bars[52] = None
    with pytest.raises(ValueError):
        evaluate(bars, 2)


DAY = "2026-12-18"
DAYS = [
    (date.fromisoformat(DAY) - timedelta(days=n)).isoformat() for n in range(61, -1, -1)
]
CODE = "600000.SH"


def report(day=DAY, leg=2, empty=False):
    tag = dict(theme="机器人", code="885517.TI", rank=1, count=12)
    record = dict(
        name="样本",
        code=CODE,
        breakout="2026-12-15",
        themes=[tag],
        streak=5,
        pivots=DAYS[20:25],
        vs5=1.2,
        vs13=1.3,
        vol_ratio=0.8,
        vs_break=0.6,
        base_close=10,
    )
    data = dict(
        input_by="launchd",
        created_at=day + "T22:45:00+08:00",
        date=day,
        previous=DAYS[-2],
        stage=STAGES[leg],
        version=VERSION,
        status="complete",
        rows=[] if empty else [record],
        count=0 if empty else 1,
        breakout=record["breakout"],
        universe=1,
        unknown=0,
        gaps=[],
        board=dict(active=[tag]),
        feedback=dict(missing=[], partial=[], updates=[], summary={}),
    )
    return dict(data, sha256=digest(data))


def history_source(root, path):
    at = local(DAY, "22:46").timestamp()
    os.utime(path, (at, at))
    return SimpleNamespace(base=root, shift=lambda d, n: "2026-12-15")


def test_delivery_gate_requires_task_clock_and_production(monkeypatch, tmp_path):
    monkeypatch.setattr(job, "PRODUCTION", job.Path(job.__file__).resolve().parents[3])
    monkeypatch.setattr(job, "shanghai_now", lambda: local(DAY, "22:46"))
    monkeypatch.delenv("XPC_SERVICE_NAME", raising=False)
    assert not job.live(job.PRODUCTION, DAY)
    monkeypatch.setenv("XPC_SERVICE_NAME", job.SERVICE)
    assert job.live(job.PRODUCTION, DAY)
    assert not job.live(tmp_path, DAY)
    assert not job.live(job.PRODUCTION, "2026-12-17")
    for when in ["22:44", "23:20"]:
        monkeypatch.setattr(job, "shanghai_now", lambda: local(DAY, when))
        assert not job.live(job.PRODUCTION, DAY)


def test_isolated_receipts_and_zero(monkeypatch, tmp_path):
    sent = []

    def fake(folder, title, card, actor, expires):
        sent.append((folder.name, title, card))
        assert (folder / "report.json").is_file() and actor == "launchd"
        return {"status": "failed" if len(sent) == 1 else "sent"}

    monkeypatch.setattr(job, "live", lambda *_: True)
    monkeypatch.setattr(job, "deliver", fake)
    assert job.save_and_push(tmp_path, report(), 2) == "failed"
    assert job.save_and_push(tmp_path, report(leg=1), 1) == "sent"
    assert job.save_and_push(tmp_path, report(), 2) == "failed"
    assert [s[0] for s in sent] == [STAGES[2], STAGES[1]]
    assert "重点" in sent[0][1] and "首阴" in sent[1][1]
    assert job.save_and_push(tmp_path, report("2026-12-17", 1, True), 1) == "silent"
    assert len(sent) == 2


def test_gap_message_is_not_an_empty_result():
    doc = report(empty=True)
    assert not feedback.notify(doc)
    doc.update(status="source_failed", count=None, rows=None, gaps=["缺题材"])
    assert feedback.notify(doc)
    title, text = job.render(doc, 2, compact=True)
    assert "重点" in title and "缺题材" in text and "新增 0" not in text


@pytest.mark.parametrize(
    "leg,age,wanted",
    [
        (1, 1, True),
        (1, 2, False),
        (1, 3, True),
        (1, 5, True),
        (1, 10, True),
        (2, 2, True),
        (2, 4, True),
        (2, 9, True),
        (2, 10, True),
        (2, 11, False),
    ],
)
def test_daily_tracking_and_maturity(monkeypatch, tmp_path, leg, age, wanted):
    axis = [
        (date.fromisoformat(DAY) + timedelta(days=n)).isoformat()
        for n in range(age + 1)
    ]
    folder = tmp_path / FOLDER / DAY / STAGES[leg]
    folder.mkdir(parents=True)
    (folder / "report.json").write_text(json.dumps(report(leg=leg)))
    monkeypatch.setattr(
        feedback,
        "continuous",
        lambda m, ds, c: [SimpleNamespace(close=10 + i) for i in range(len(ds))],
    )
    f = feedback.follow(history_source(tmp_path, folder / "report.json"), axis, leg)
    assert bool(f["updates"]) == wanted
    assert f["summary"]["1"]["mean"] == pytest.approx(0.1)
    assert f["summary"]["10"]["pending"] == int(age < 10)
    assert feedback.notify(dict(report(empty=True), feedback=f)) == wanted
    if wanted:
        assert f["updates"][0]["change"] == pytest.approx(age / 10)


def test_no_crossing_gap_and_no_wrong_stage(tmp_path, monkeypatch):
    folder = tmp_path / FOLDER / DAY / STAGES[2]
    folder.mkdir(parents=True)
    raw = json.dumps(report())
    (folder / "report.json").write_text(raw)
    with pytest.raises(ValueError):
        validate(raw, DAY, 1)
    with pytest.raises(ValueError):
        validate(raw.replace(CODE, "600001.SH"), DAY, 2)
    q = SimpleNamespace(close=10)
    monkeypatch.setattr(feedback, "continuous", lambda *a: [q, q, None, q])
    f = feedback.follow(
        history_source(tmp_path, folder / "report.json"), [DAY, "d1", "d2", "d3"], 2
    )
    assert f["summary"]["1"]["wins"] == 0 and f["summary"]["1"]["n"] == 1
    assert f["summary"]["3"]["gaps"] == 1 and f["summary"]["3"]["mean"] is None
    assert f["updates"][0]["change"] == "gap"


def test_preview_cannot_send(monkeypatch, tmp_path):
    monkeypatch.setattr(
        job, "scheduled_run", lambda *a: pytest.fail("不能调用定时入口")
    )
    monkeypatch.setattr(job, "run", lambda *a: dict(status="skipped"))
    opts = ["--date", DAY, "--source-root", str(tmp_path)]
    assert julei_fractal.main([*opts, "--input-by", "USER", "--no-push"]) == 0
    assert not list(tmp_path.iterdir())
    for actor in ["USER", "launchd"]:
        with pytest.raises(SystemExit):
            julei_fractal.main([*opts, "--input-by", actor, "--push"])


def test_raw_price_and_factor_must_agree(monkeypatch):
    def prices(m, d):
        return (
            {CODE: dict(open=9, high=11, low=8, close=10, vol=100, pre_close=10)},
            {CODE: 1 if d == DAY else 2},
            {},
        )

    monkeypatch.setattr(scanner, "quotes", prices)
    assert scanner.continuous(None, DAYS[-2:], CODE)[1] is None


def test_active_theme_as_of_and_overlap(monkeypatch):
    board = scanner.theme_launch

    def ranks(n):
        return [
            dict(
                code=str(k),
                rank=k + 1,
                name=str(k),
                member_count=1,
                counts={"10+20": 10 if k < 2 else 9},
                limit_stocks=[],
            )
            for k in range(n)
        ]

    rows = ranks(10)
    baseline = dict(
        limit_cpt_list=1,
        limit_up=2,
        theme_launch=dict(
            schema=board.SCHEMA,
            trade_date=DAY,
            previous_date=DAYS[-2],
            rows=rows,
            evidence=dict(ranking=1, limit_up=2, membership={}),
        ),
    )
    monkeypatch.setattr(scanner, "envelope", lambda *a: baseline)
    monkeypatch.setattr(board, "rankings", lambda *a: rows)
    monkeypatch.setattr(board, "calculate", lambda *a, **kw: dict(rows=rows))
    monkeypatch.setattr(
        board, "_members", lambda *a: {CODE: "样本", "920001.BJ": "北证"}
    )
    m, info = scanner.themes(None, DAYS[-2], DAY)
    assert list(m) == [CODE] and len(m[CODE]) == len(info["active"]) == 2
    for r in rows:
        r["counts"] = None
    with pytest.raises(scanner.Gap):
        scanner.themes(None, DAYS[-2], DAY)


def test_nearest_three_lows_cannot_be_replaced_by_an_older_five_yang():
    # 低点 19、41、52、56。最近一次第三低点后仅四阳，老形态本可命中。
    def candle(lo, hi, c=9.4, yang=False):
        return Bar(
            c - 0.05 if yang else c + 0.05, hi, lo, c, 100 if yang else 20, 0.01, 14
        )

    bars = [candle(9, 12) for _ in range(60)]
    bars[19] = candle(6, 10)
    bars[25] = candle(9, 12.1)
    bars[41] = candle(7, 11)
    bars[48] = candle(9, 12.5)
    bars[52] = candle(8, 11)
    bars[53] = candle(9, 12.8)
    bars[55] = candle(9, 11, yang=True)
    bars[56] = candle(8.5, 11, yang=True)
    bars[57] = candle(9, 11, yang=True)
    bars[58] = candle(9, 11, yang=True)
    bars[59] = Bar(12.4, 13.2, 12.3, 13, 160, 0.05, 14)
    bars.append(Bar(13, 13, 12, 12.5, 80, -0.03, 14))
    assert evaluate(bars, 1) is None
    bars[56] = candle(9, 11, yang=True)
    assert evaluate(bars, 1)["pivots"] == [19, 25, 41, 48, 52]


def test_missing_history_calendar_reports_gap_without_candidates():
    d = job.build(SimpleNamespace(fingerprint=lambda: "id"), DAY, [], 1, False)
    assert d["status"] == "source_failed" and d["count"] is None
    assert feedback.notify(d) and "日历" in d["gaps"][0]


def test_yaml_failure_does_not_cancel_tracking(tmp_path, monkeypatch):
    m = SimpleNamespace(
        root=tmp_path, _cache={}, missing=lambda *_: None, fingerprint=lambda: "id"
    )
    monkeypatch.setattr(
        scanner,
        "read_archive",
        lambda *_: (_ for _ in ()).throw(scanner.yaml.YAMLError()),
    )
    monkeypatch.setattr(job, "follow", lambda *_: {"updates": ["保留反馈"]})
    d = job.build(m, DAY, DAYS, 2, False)
    assert d["status"] == "source_failed" and d["feedback"]["updates"] == ["保留反馈"]


def test_replaced_history_is_not_a_signal(monkeypatch, tmp_path):
    p = tmp_path / FOLDER / DAY / STAGES[2] / "report.json"
    p.parent.mkdir(parents=True)
    p.write_text(json.dumps(report()))
    m = history_source(tmp_path, p)
    stamp = local("2026-12-21", "10:00").timestamp()
    os.utime(p, (stamp, stamp))
    f = feedback.follow(m, [DAY, "2026-12-21"], 2)
    assert f["missing"] == [DAY] and not f["updates"]


def test_missing_or_interrupted_delivery_is_not_successful(tmp_path, monkeypatch):
    monkeypatch.setattr(job, "live", lambda *_: True)
    monkeypatch.setattr(job, "deliver", lambda *a: dict(status="missing_config"))
    assert job.save_and_push(tmp_path, report(), 2) == "missing_config"
    path = tmp_path / "data/reports" / FOLDER / DAY / STAGES[2] / "delivery.json"
    assert json.loads(path.read_text())["status"] == "missing_config"
    path.write_text("{")
    assert job.save_and_push(tmp_path, report(), 2) == "unknown"


@pytest.mark.parametrize(
    ("automatic", "extra", "count"),
    [(True, [], 1), (True, ["--no-push"], 0), (False, [], 0)],
)
def test_pattern_runner_isolates_fractal_task(tmp_path, automatic, extra, count):
    import subprocess
    from pathlib import Path

    repo = Path(__file__).resolve().parents[2]
    template = (repo / "deploy/launchd/pattern-scan-runner.sh").read_text()
    sandbox = tmp_path / "mock"
    (sandbox / "scripts").mkdir(parents=True)
    stub = sandbox / "scripts/project-python"
    stub.write_text("""#!/bin/bash
echo "$*" >> calls
case "$*" in
  *julei_fractal.py*) exit 3 ;;
  *"pattern-scan daily"*) exit 7 ;;
esac
exit 0
""")
    stub.chmod(0o700)
    runner = sandbox / "run.sh"
    runner.write_text(template.replace("/Users/alyx/tradeSystem", str(sandbox)))
    env = dict(HOME=str(tmp_path), SHAPE_PILOT_DISABLED="1")
    if automatic:
        env["XPC_SERVICE_NAME"] = job.SERVICE
    r = subprocess.run(["/bin/bash", str(runner), *extra], env=env, capture_output=True)
    assert r.returncode == 7
    lines = [
        l
        for l in (sandbox / "calls").read_text().splitlines()
        if "julei_fractal.py" in l
    ]
    assert len(lines) == count
    assert all("--input-by launchd --push" in l for l in lines)
