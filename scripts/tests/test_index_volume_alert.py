"""在临时账本和假钉钉上跑正常指数监控入口，核验提醒用到的时点和覆盖。"""
import json
from pathlib import Path
from uuid import uuid4

import pytest

from services.index_volume_monitor import service
from services.index_volume_monitor.core import compare_window
from services.index_volume_monitor.rules import INDEX_NAMES
from services.intraday_monitor.state import save_state
from .test_index_volume_monitor import CODE, bars, calendar, moment, setup


@pytest.fixture
def rendered(monkeypatch):
    calls = []
    render_alert = service.render_alert

    def record(events, **context):
        calls.append((list(events), context))
        return render_alert(events, **context)

    monkeypatch.setattr(service, "render_alert", record)
    return calls


def run_at(registry, options, hm):
    return service.run_index_volume(registry, **{**options, "clock": lambda: moment(hm)})


def test_alert_labels_current_period_price_separately_from_volume_growth(setup):
    registry, pusher, options = setup
    for code, close in ((CODE, "99.75"), ("399001.SZ", "100"), ("399006.SZ", "100.005")):
        rows = bars(code, current="160")
        for row in rows:
            row.update(open="100", high="101", low="99", close=close)
        registry.dirty[code] = rows
    assert run_at(registry, options, "09:38")["pushed"]
    text = pusher.messages[-1]["content"]
    price = next(line for line in text.splitlines() if "窗内涨跌" in line)
    assert "上证指数 -0.25%" in price and "深证成指 持平" in price
    assert "创业板指 涨不足0.01%" in price and "已核验3/4项" in price
    assert "科创50" not in price and len(registry.calls) == 4


def test_adjacent_windows_compare_verified_values_for_each_period(setup, rendered):
    registry, pusher, options = setup
    for code in INDEX_NAMES:
        rows = bars(code, current="160")
        for row in rows:
            day, stamp = row["trade_time"].split()
            if day == "2026-11-04":
                if stamp <= "09:45":
                    row["amount"] = "180"
                elif stamp == "09:55":
                    row["amount"] = "120" if code == CODE else "140"
        registry.dirty[code] = rows

    for hm in ("09:48", "09:58", "10:03"):
        assert run_at(registry, options, hm)["pushed"]
    events, context = rendered[-1]
    assert len(events) == 8
    for event in events:
        prior = context["previous_windows"][event["event_id"]]
        assert prior["period_minutes"] == event["period_minutes"] and prior["code"] == event["code"]
        if event["period_minutes"] == 15:
            assert prior["end_time"] == "09:45" and float(prior["growth_pct"]) == 80
        else:
            assert prior["end_time"] == "09:55"
            assert float(prior["growth_pct"]) == (20 if event["code"] == CODE else 40)
            assert prior["matched"] == (event["code"] != CODE)
    message = pusher.messages[-1]
    assert "同比" not in message["title"] + message["content"]
    assert "5分钟" in message["content"] and "15分钟" in message["content"]
    assert "上证指数本窗跨过门槛" in message["content"]
    assert len(registry.calls) == 12


def test_subsequent_delivery_is_a_supplement_only_after_prior_success(setup):
    registry, pusher, options = setup
    registry.failures.add(CODE)
    first = run_at(registry, options, "09:37")
    assert first["pushed"] and first["status"] == "partial"
    text = pusher.messages[0]["content"]
    assert "3/4" in text and "待核" in text and "补充" not in text

    registry.failures.clear()
    pusher.ok = False
    assert run_at(registry, options, "09:38")["status"] == "push_failed"
    pusher.ok = True
    retry = run_at(registry, options, "09:39")
    assert retry["pushed"] and retry["events"] == []
    assert pusher.messages[-1] == pusher.messages[-2]
    text = pusher.messages[-1]["content"]
    assert "补充" in text and "4/4" in text and INDEX_NAMES[CODE] in text
    assert "待核" not in text and len(registry.calls) == 5
    assert run_at(registry, options, "09:39")["status"] == "already_checked"
    assert len(pusher.messages) == 3


def test_first_message_distinguishes_relative_and_absolute_volume_leaders(setup):
    registry, pusher, options = setup
    registry.dirty[CODE] = bars(CODE, current="170000000", previous="100000000")
    registry.dirty["399001.SZ"] = bars("399001.SZ", current="1350000000", previous="1000000000")
    registry.dirty["399006.SZ"] = bars("399006.SZ", current="131000000", previous="100000000")
    registry.dirty["000688.SH"] = bars("000688.SH", current="110")
    assert run_at(registry, options, "09:38")["pushed"]
    text = pusher.messages[-1]["content"]
    assert "3/4" in text and "待核" not in text
    assert "增幅最大" in text and "增额最多" in text
    assert "上证指数" in text and "深证成指" in text
    assert "+70.0%" in text and "3.5" in text


def test_full_continuation_quotes_both_widening_and_narrowing(setup):
    registry, pusher, options = setup
    for code, amount in zip(INDEX_NAMES, ("155", "170", "145", "135")):
        rows = bars(code, current="150")
        next(row for row in rows if row["trade_time"] == "2026-11-04 09:40")["amount"] = amount
        registry.dirty[code] = rows
    assert run_at(registry, options, "09:38")["pushed"]
    assert run_at(registry, options, "09:43")["pushed"]
    text = pusher.messages[-1]["content"]
    assert "继续达标" in text and text.count("→") >= 2
    assert "+70.0%" in text and "+35.0%" in text and "+50.0%" in text


def set_two_windows(registry, first, second):
    for code in INDEX_NAMES:
        rows = bars(code, current="100")
        for row in rows:
            if row["trade_time"] == "2026-11-04 09:35" and code in first:
                row["amount"] = "140"
            if row["trade_time"] == "2026-11-04 09:40" and code in second:
                row["amount"] = "150"
        registry.dirty[code] = rows


@pytest.mark.parametrize("before, after, expected", [
    (tuple(INDEX_NAMES), ("399001.SZ", "399006.SZ"), "放量范围收窄 4/4 → 2/4 · 深证成指、创业板指"),
    (("399001.SZ", "399006.SZ"), tuple(INDEX_NAMES), "放量范围扩大 2/4 → 4/4"),
    ((), ("399001.SZ",), "放量范围扩大 0/4 → 1/4"),
])
def test_alert_shows_change_in_number_of_qualifying_indices(setup, before, after, expected):
    registry, pusher, options = setup
    set_two_windows(registry, before, after)
    assert run_at(registry, options, "09:38")["pushed"] == bool(before)
    result = run_at(registry, options, "09:43")
    assert result["pushed"] and {event["code"] for event in result["events"]} == set(after)
    assert expected in pusher.messages[-1]["content"]
    assert len(pusher.messages) == int(bool(before)) + 1 and len(registry.calls) == 8


def test_breadth_requires_previous_evidence_even_for_current_nonmatches(setup):
    registry, pusher, options = setup
    set_two_windows(registry, tuple(INDEX_NAMES), ("399001.SZ",))
    registry.failures.add(CODE)
    assert run_at(registry, options, "09:38")["status"] == "partial"
    registry.failures.clear()
    assert run_at(registry, options, "09:43")["pushed"]
    assert "放量范围" not in pusher.messages[-1]["content"]


def test_breadth_on_supplement_uses_all_current_matches(setup):
    registry, pusher, options = setup
    set_two_windows(registry, tuple(INDEX_NAMES), ("399001.SZ", "399006.SZ"))
    assert run_at(registry, options, "09:38")["pushed"]
    registry.failures.add("399006.SZ")
    assert run_at(registry, options, "09:42")["status"] == "partial"
    assert "待核" in pusher.messages[-1]["content"] and "放量范围" not in pusher.messages[-1]["content"]
    registry.failures.clear()
    assert run_at(registry, options, "09:43")["pushed"]
    assert "补充 1 项 · 放量范围收窄 4/4 → 2/4" in pusher.messages[-1]["content"]
    assert run_at(registry, options, "09:43")["status"] == "already_checked"
    assert len(pusher.messages) == 3


def test_drop_to_no_matches_does_not_create_a_new_alert(setup):
    registry, pusher, options = setup
    set_two_windows(registry, tuple(INDEX_NAMES), ())
    assert run_at(registry, options, "09:38")["pushed"]
    assert not run_at(registry, options, "09:43")["pushed"]
    assert len(pusher.messages) == 1


def test_old_pending_first_delivery_is_not_labeled_as_supplement(setup):
    registry, pusher, options = setup
    pusher.ok = False
    assert run_at(registry, options, "09:37")["status"] == "push_failed"
    state = json.loads(options["state_path"].read_text())
    assert not state["sent_event_ids"] and len(state["pending_events"]) == 4
    # 旧账本只保留原始发送字段和金额回执，没有任何摘要或上一窗字段。
    keys = set(compare_window(CODE, 5, moment("09:35"), "2026-11-03", bars()))
    keys.update(("report_path", "captured_at", "input_by"))
    state["pending_events"] = [{k: v for k, v in item.items() if k in keys}
                               for item in state["pending_events"]]
    save_state(options["state_path"], state)
    pusher.ok = True
    assert run_at(registry, options, "09:38")["pushed"]
    assert "补充" not in pusher.messages[-1]["content"] and len(registry.calls) == 4


def test_first_success_after_expired_delivery_still_shows_amounts(setup):
    registry, pusher, options = setup
    pusher.ok = False
    assert run_at(registry, options, "09:38")["status"] == "push_failed"
    pusher.ok = True
    assert run_at(registry, options, "09:43")["pushed"]
    text = pusher.messages[-1]["content"]
    assert "继续达标" not in text and "增额最多" in text
    assert all(name in text for name in INDEX_NAMES.values())  # 同值的四只指数都保留。


@pytest.mark.parametrize("evidence", ["missing", "conflicting", "future"])
def test_unverifiable_adjacent_evidence_never_reuses_an_older_slot(setup, rendered, evidence):
    registry, pusher, options = setup
    assert run_at(registry, options, "10:03")["pushed"]  # 10:00也有达标回执，不能用它替10:05。
    previous = run_at(registry, options, "10:08")
    path = Path(previous["report_path"])
    receipt = json.loads(path.read_text())
    source = next(row for row in receipt["evaluations"] if row["code"] == CODE)
    if evidence == "missing":
        receipt["evaluations"].remove(source)
        receipt["status"] = "partial"
        save_state(path, receipt)
    elif evidence == "conflicting":
        different = compare_window(CODE, 5, moment("10:05"), "2026-11-03", bars(current="180"))
        conflict_path = path.with_name(f"1005-{uuid4().hex}.json")
        save_state(conflict_path, {**receipt, "evaluations": [{**source, **different}]})
    else:
        late = moment("10:14").isoformat()
        receipt["captured_at"] = late
        for row in receipt["evaluations"]:
            row["captured_at"] = late
        save_state(path, receipt)

    assert run_at(registry, options, "10:13")["pushed"]
    events, context = rendered[-1]
    histories = context["previous_windows"]
    for event in events:
        is_verified = evidence != "future" and event["code"] != CODE
        assert (event["event_id"] in histories) == is_verified
    assert "4/4 继续达标" not in pusher.messages[-1]["content"]
    assert "跨过门槛" not in pusher.messages[-1]["content"]


def test_first_afternoon_slot_cannot_inherit_the_morning_run(setup, rendered):
    registry, pusher, options = setup
    assert run_at(registry, options, "11:33")["pushed"]
    assert run_at(registry, options, "13:08")["pushed"]
    assert not rendered[-1][1]["previous_windows"]
    assert "继续达标" not in pusher.messages[-1]["content"]
