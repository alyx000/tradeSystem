"""信号后新增风险只影响对应证券。历史和实采不再按过滤前行号配对。"""

import pytest
from services import course_0408_auction as auction
from services.course_0408_monitor import (
    DIRECTORY,
    VERSION,
    billing,
    dashboard,
    display,
    facts,
    history,
    observe,
    sessions,
    statistics,
)
from services.selection_risk import SelectionRisk
from services.shape_pilot import pilot

from .test_course_0408_monitor_astra import inputs
from .test_course_0408_monitor_facts import CODES, A, B, C, D, T, at, quote


@pytest.fixture
def case(monkeypatch):
    plan, weak = inputs()
    for mode in ("weak", "volume", "string"):
        seed = plan["models"][mode][0]
        plan["models"][mode].extend(dict(seed, code=k, name=k) for k in (B, C))
    weak[B] = dict(weak[A], code=B)
    weak[C] = dict(weak[A], code=C)
    quotes = {k: quote() for k in CODES}
    bars = {k: {"trade_date": D, "open": 10, "close": 10.4, "pre_close": 10, "adj_factor": 1} for k in CODES}

    def risk(self, day, slot=None):
        assert (day, slot) == (D, "09:42")
        self.blocked = {B[:6]: {"reason": "历史立案"}}
        self.audit = {"status": "ok", "excluded": {}}

    monkeypatch.setattr(SelectionRisk, "__init__", risk)
    monkeypatch.setattr(facts, "snapshot", lambda *a: (quotes, {"status": "complete"}))
    monkeypatch.setattr(facts, "core_roster", lambda *a: ({C}, "test"))
    monkeypatch.setattr(facts, "calendar", lambda *a: {"is_open": True, "previous": T})
    monkeypatch.setattr(history, "calendar", lambda *a: {"is_open": True, "history": [T]})
    monkeypatch.setattr(facts, "signal", lambda c, r, d: (dict(plan, date=d), bars))
    monkeypatch.setattr(
        observe, "auction_rows", lambda *a, **kw: (weak, {"status": "complete", "sha256": "p"})
    )
    return plan, weak, bars


def test_replay_keeps_signal_outcomes_and_never_turns_exclusion_into_loss(case, tmp_path):
    plan, _, _ = case
    h = history.build(None, tmp_path, D, 1, lambda: at("17:00"))
    assert h["observed"] == 1 and h["sessions"][0]["source"] == "replay"
    assert h["sessions"][0]["proof"]["selection_risk"]["excluded"][B[:6]]["reason"] == "历史立案"
    for mode in ("weak", "volume", "string"):
        items = [e for e in h["events"] if e["mode"] == mode]
        assert [it["code"] for it in items] == [A, B, C]
        assert items[1]["flags"]["condition"] is None
        assert items[1]["outcomes"]["1"]["ret"] == 4 and items[1]["outcomes"]["1"]["after"] is None
        assert items[2]["outcomes"]["1"]["after"] == pytest.approx(1.9608)
    assert len(plan["models"]["volume"]) == 3 and h["aggregate"]["mainline"]["horizons"]["1"]["known"] == 1
    page = display._history({"trade_date": D, "report": h})
    assert "历史重建 1 日" in page and "实采 0 日" in page and "风险过滤 3 项" in page


def test_live_exclusion_filters_alerts_and_same_anonymous_batch_when_read_back(case, tmp_path, monkeypatch):
    plan, weak, bars = case
    now = lambda: at("09:43")
    doc = {
        "version": VERSION,
        "trade_date": D,
        "signal": plan,
        "prepared_at": at("20:10", T).isoformat(),
        "input_by": "launchd",
        "auction_sha256": None,
    }
    auction.publish(tmp_path / DIRECTORY / "prepared" / D / "selection.json", doc)
    first, eligible = sessions.track(None, tmp_path, D, "09:42", "launchd", True, now)
    assert set(eligible) == {A, C} and set(weak) == {A, B, C}
    assert all(it["code"] != B for it in first["first"] + first["alerts"])
    draft, _ = billing.preview("morning", None, plan, eligible)
    assert [it["code"] for it in draft[0]["items"]] == [A, C]
    assert draft[0]["total"] == 3
    batch = {"mode": "morning", "date": D, "identity": pilot.checksum(draft), "rows": draft}
    view = {"slots": {"09:42": first}, "reviews": [batch]}
    monkeypatch.setattr(dashboard.audit, "details", lambda rows, day: [{"code": c} for c in rows])
    monkeypatch.setattr(dashboard.audit, "attach_ticks", lambda *a: None)
    monkeypatch.setattr(SelectionRisk, "__init__", lambda *a: pytest.fail("回读时不得重取最新风险名单"))
    dashboard._attach_morning(tmp_path, view, now)
    assert view["auction_detail"][1]["verdict"] == "风险剔除"
    close = sessions.feedback(tmp_path, D, T, bars)
    assert close["summary"]["volume"]["horizons"]["1"]["known"] == 3
    assert close["summary"]["volume"]["groups"]["condition"]["unknown"]["total"] == 1
    assert display._close({"trade_date": D, "feedback": close}).count("09:42 风险剔除") == 3
    h = history.build(None, tmp_path, D, 1, lambda: at("17:00"))
    assert h["observed"] == 1 and h["sessions"][0]["source"] == "live"


@pytest.mark.parametrize("bad", ["no-proof", "no-reason", "order", "extra", "wrong-code", "missing", "theme"])
def test_exclusion_cannot_hide_unrelated_matrix_errors(case, tmp_path, bad):
    plan, _, bars = case
    matrix, evidence, _ = observe.window(tmp_path, {"signal": plan}, D, "09:42", lambda: at("09:43"))
    if bad == "no-proof":
        evidence.pop("selection_risk")
    elif bad == "no-reason":
        evidence["selection_risk"]["excluded"][B[:6]] = {}
    elif bad == "order":
        matrix["volume"].reverse()
    elif bad == "extra":
        matrix["volume"].append(matrix["volume"][0])
    elif bad == "wrong-code":
        matrix["volume"][0]["code"] = B
    elif bad == "missing":
        matrix["volume"].pop()
    else:
        matrix["mainline"].clear()
    with pytest.raises(ValueError):
        statistics.measure(plan, matrix, [(D, bars)], proof=evidence)
