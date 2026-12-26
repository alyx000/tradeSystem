"""只用临时封存文件验证课程输入，不依赖实时扫描或模型服务。"""

import hashlib

import pytest
from backtest.data.calendar import local
from backtest.signals import course_archives as receipts
from services.course_model_scanner import _canonical_json_sha256 as checksum

from .conftest import DAYS
from .test_scanners import save

PREV, DAY = DAYS[-2:]


def signed(path, payload):
    record = {"trade_date": DAY, **payload}
    save(path, {**record, "sha256": checksum(record)}, DAY)
    return checksum(record)


def test_plan_link_and_slot_provenance(tmp_path):
    folder = tmp_path / "course-models/0408/monitor/prepared" / DAY
    selections = {
        "version": "0408-monitor-v1",
        "signal": {"date": PREV, "status": "partial"},
        "prepared_at": local(DAY, "08:43").isoformat(),
        "auction_sha256": None,
    }
    key = signed(folder / "selection.json", selections)
    link = {
        "version": "0408-monitor-v1",
        "selection_sha256": key,
        "auction_sha256": "fixture",
        "linked_at": local(DAY, "09:14").isoformat(),
    }
    signed(folder / "auction-link.json", link)
    plan = receipts.read_plan(tmp_path, DAY, PREV)
    assert plan["auction_sha256"] == "fixture"
    slot = tmp_path / "0942.json"
    row = {
        "version": "0408-monitor-v1",
        "selection_sha256": checksum(plan),
        "input_by": "launchd",
        "observed_at": local(DAY, "09:43").isoformat(),
        "slot": "09:42",
    }
    signed(slot, row)
    assert receipts.read_slot(slot, DAY, checksum(plan))["slot"] == "09:42"
    with pytest.raises(ValueError):
        receipts.read_slot(slot, DAY, key)
    signed(slot, dict(row, observed_at=local(DAY, "09:50").isoformat()))
    with pytest.raises(ValueError):
        receipts.read_slot(slot, DAY, checksum(plan))
    signed(
        folder / "auction-link.json",
        dict(link, linked_at=local(DAY, "09:15").isoformat()),
    )
    with pytest.raises(ValueError):
        receipts.read_plan(tmp_path, DAY, PREV)


def test_0323_sealed_summary_requires_same_day_html_and_scheduler(tmp_path):
    page = tmp_path / "index.html"
    page.write_text("已核")
    doc = {
        "date": DAY,
        "days": [{"date": DAY}],
        "live": True,
        "input_by": "launchd",
        "schema": "course-0323-v1",
        "slot": "all",
    }
    for change in (
        {},
        {"input_by": "USER"},
        {"days": [{"date": PREV}]},
        {"live": False},
        {"slot": "close"},
    ):
        report = doc | change
        save(
            tmp_path / "report.json",
            {
                "report": report,
                "sha256": checksum(report),
                "html_sha256": hashlib.sha256(page.read_bytes()).hexdigest(),
            },
            DAY,
        )
        if change:
            with pytest.raises(ValueError):
                receipts.read_six(tmp_path, DAY)
        else:
            assert receipts.read_six(tmp_path, DAY) == (report, checksum(report))
            page.write_text("变更")
            with pytest.raises(ValueError):
                receipts.read_six(tmp_path, DAY)


def test_0823_approved_hits_must_match_checked_records(tmp_path):
    signal = {
        "window": 120,
        "peak_date": "2026-08-01",
        "retest_date": "2026-10-12",
        "age": 80,
    }
    review = {
        "version": "0823-shape-v1",
        "model": "gpt-6.3-astra",
        "status": "complete",
        "verdict": "成立",
        "reason": "长期区间内多轮独立试压且下沿相对稳定",
        "peak_date": signal["peak_date"],
        "window": 120,
        "input_sha256": "a" * 64,
        "count": 150,
        "touch": -21,
        "start": "2026-07-01",
        "touch_date": "2026-11-05",
        "end": DAY,
    }
    for change in (
        {},
        {"status": "partial"},
        {"end": PREV},
        {"input_sha256": "broken"},
        {"version": "old"},
    ):
        item = {"signals": [signal], "review": review | change}
        doc = {
            "date": DAY,
            "live": True,
            "slot": "2015",
            "input_by": "codex_automation",
            "schema": "course-0823-v3-astra",
            "status": "complete",
            "records": [item],
            "hits": [item],
        }
        save(
            tmp_path / DAY / "2015.json", {"report": doc, "sha256": checksum(doc)}, DAY
        )
        if change:
            with pytest.raises(ValueError):
                receipts.read_platform(tmp_path, DAY)
        else:
            assert receipts.read_platform(tmp_path, DAY) == (doc, checksum(doc))


@pytest.mark.parametrize(
    "volume,reexpand,expected,n",
    [
        ("source_failed", "source_failed", "source_failed", None),
        ("complete", "source_failed", "partial", 0),
        ("source_failed", "complete", "partial", 0),
        ("partial", "complete", "partial", 0),
        ("complete", "complete", "complete", 0),
    ],
)
def test_0408_volume_combines_independent_source_statuses(
    source, volume, reexpand, expected, n
):
    from backtest.data.point_in_time import Market
    from backtest.signals import courses

    plan = {
        "version": "0408-monitor-v1",
        "trade_date": DAY,
        "input_by": "launchd",
        "prepared_at": local(DAY, "08:00").isoformat(),
        "signal": {
            "date": PREV,
            "status": "partial",
            "models": {"volume": [], "string": [], "weak": []},
            "coverage": {
                "volume": {"status": volume},
                "reexpand": {"status": reexpand},
                "weak": {"status": "complete"},
                "string": {"status": "complete"},
            },
        },
    }
    path = (
        source
        / "data/reports/course-models/0408/monitor/prepared"
        / DAY
        / "selection.json"
    )
    save(path, plan | {"sha256": checksum(plan)}, DAY, "08:02")
    with Market(source, PREV, DAY) as market:
        weak, combined, string = courses.prepared(market, DAY, local(DAY, "23:20"))
    assert weak["n"] == string["n"] == 0
    assert (combined["state"], combined["n"]) == (expected, n)


def test_interrupted_0812_slot_is_not_missing_or_empty(source):
    from backtest.data.point_in_time import Market
    from backtest.signals import courses

    marker = {
        "trade_date": DAY,
        "schema": "course-0812-v1",
        "input_by": "launchd",
        "started_at": local(DAY, "09:35:07").isoformat(),
        "slot": "0935",
    }
    path = source / "data/reports/course-models/0812/live" / DAY / "started/0935.json"
    save(path, marker | {"sha256": checksum(marker)}, DAY, "09:35:07")
    with Market(source, PREV, DAY) as market:
        batch = courses.events(market, DAY, local(DAY, "23:20"), "0812")
        assert (
            batch["slots"]["0935"] == "interrupted"
            and batch["slots"]["0940"] == "unarchived"
        )
        assert (
            "中断" in batch["reason"]
            and batch["state"] == "source_failed"
            and batch["n"] is None
        )
        save(path, marker | {"sha256": "incorrect"}, DAY, "09:35:07")
        assert (
            courses.events(market, DAY, local(DAY, "23:20"), "0812")["slots"]["0935"]
            == "source_failed"
        )


@pytest.mark.parametrize(
    "stage,started,accepted",
    [
        ("morning", "09:42", True),
        ("morning", "09:50", False),
        ("close", "15:20", False),
        ("close", "22:45", True),
        ("close", "23:55", False),
    ],
)
def test_0408_opinion_requires_on_time_start(source, stage, started, accepted):
    from backtest.data.point_in_time import Market
    from backtest.signals import courses

    path = source / "data/reports/shape-pilot/0408" / stage / DAY / "report.json"
    end = "10:01" if stage == "morning" else "23:56"
    group = {
        "signal_date": PREV if stage == "morning" else DAY,
        "items": [],
        "opinions": [],
        "total": 0,
        "selected": 0,
        "source_status": "complete",
    }
    doc = {
        "date": DAY,
        "run_day": DAY,
        "input_by": "launchd",
        "model": courses.review.MODEL,
        "version": "0408-astra-v1",
        "mode": stage,
        "started_at": local(DAY, started).isoformat(),
        "finished_at": local(DAY, end).isoformat(),
        "rows": [group | {"kind": k} for k in receipts.OPINION_STAGES[stage]],
    }
    save(path, {"data": doc, "sha256": courses.pilot.checksum(doc)}, DAY, end)
    with Market(source, PREV, DAY) as market:
        if accepted:
            assert all(
                b["n"] == 0
                for b in courses.opinions(market, DAY, local(DAY, "23:58"), stage)
            )
        else:
            with pytest.raises(ValueError):
                courses.opinions(market, DAY, local(DAY, "23:58"), stage)


@pytest.mark.parametrize("actor", ["USER", "launch", "", "codex_automation", "launchd"])
@pytest.mark.parametrize("course,slot", [("0811", "2015"), ("0811", "0935"), ("0823", "2015")])
def test_only_formal_actors_for_course_archives(tmp_path, actor, course, slot):
    doc = dict(input_by=actor, live=True, slot=slot, date=DAY, status="complete",
               schema=receipts.LADDER_SCHEMA if course == "0811" else receipts.PLATFORM_SCHEMA,
               records=[], hits=[], seeds=[])
    save(tmp_path / DAY / f"{slot}.json", {"report": doc, "sha256": checksum(doc)}, DAY)

    def read():
        if course == "0811":
            return receipts.read_ladder(tmp_path, DAY, slot)
        return receipts.read_platform(tmp_path, DAY)

    if actor == "launchd" or (slot == "2015" and actor == "codex_automation"):
        assert read()[0] == doc
    else:
        with pytest.raises(ValueError):
            read()
