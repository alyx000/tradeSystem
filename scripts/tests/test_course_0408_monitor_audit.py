"""原竞价时钟的实时回执验收。仅使用隔离签名样本。"""

import pytest
from services import course_0408_auction as auction
from services.course_0408_monitor import DIRECTORY, VERSION, audit
from services.intraday_events.evidence import digest

from .test_course_0408_monitor_facts import A, B, D, T, at, signal


def primed(root, *, bad=None):
    plan = signal()
    plan["models"]["weak"][0]["open"] = 10
    packet = {"previous": T, "status": "partial", "source_sha256": "x", "candidates": plan["models"]["weak"]}
    plan["weak_packet"] = packet
    prior = dict(
        packet, trade_date=D, input_by="USER", schema=auction.SCHEMA, prepared_at=at("18:00", T).isoformat()
    )
    auction.publish(auction.roster_path(root, D), prior)
    auction.publish(
        root / DIRECTORY / "prepared" / D / "selection.json",
        {
            "trade_date": D,
            "input_by": "USER",
            "version": VERSION,
            "prepared_at": at("19:00", T).isoformat(),
            "auction_sha256": digest(prior),
            "signal": plan,
        },
    )
    source = root / "course-opening-auction/live" / D
    base = {
        "trade_date": D,
        "as_of_date": T,
        "cutoff_at": D + "T09:15:00+08:00",
        "members": [{"code": B, "core": True, "name": "乙"}],
    }
    selection = auction.merge(root, base, D, T)
    auction.publish(
        source / "selection.json", {"input_by": "launchd", "trade_date": D, "selection": selection}
    )
    for slot in ("09:15", "09:20", "09:21", "09:24"):
        observations = {
            c: {
                "received_at": at(slot).isoformat(),
                "points": [
                    {
                        "time": slot + ":04",
                        "virtual_price": 10.2,
                        "matched_lots": 11,
                        "unmatched_signed_lots": -2,
                    }
                ],
            }
            for c in (A, B)
        }
        item = {
            "input_by": "launchd",
            "trade_date": D,
            "selection_sha256": selection["sha256"],
            "schema": "auction-process-live-v1",
            "slot": slot,
            "status": "complete",
            "observations": observations,
            "attempts": [{"requested_at": D + "T" + slot + ":01+08:00", "codes": [A, B], "gaps": {}}],
            "coverage": {"expected": 2, "observed": 2},
        }
        if slot == "09:20":
            if type(bad) is int or bad == "unneeded":
                if type(bad) is int:
                    item["attempts"][0]["gaps"][A] = "无有效回执"
                    observations[A]["received_at"] = D + "T09:20:53+08:00"
                second = bad if type(bad) is int else 14
                item["attempts"].append(
                    {
                        "requested_at": f"{D}T09:20:{second:02}+08:00",
                        "codes": [A] if type(bad) is int else [],
                        "gaps": {},
                    }
                )
            if bad == "late":
                item["attempts"][0]["requested_at"] = D + "T09:20:07+08:00"
            if bad == "wrong":
                item["selection_sha256"] = "other"
            if bad == "manual":
                item["input_by"] = "USER"
            if bad == "gap":
                item["attempts"][0]["gaps"][A] = "未核"
            if bad == "day":
                observations[A]["received_at"] = at(slot, T).isoformat()
        auction.publish(source / (slot.replace(":", "") + ".json"), item)


@pytest.mark.parametrize("second,ok", [(11, False), (12, True), (44, True), (45, False), ("unneeded", False)])
def test_only_retries_for_missing_candidates_in_allowed_window(tmp_path, second, ok):
    primed(tmp_path, bad=second)
    result = audit.check(tmp_path, D, T, lambda: at("09:26"))
    assert (result["all_four"] == 1) is ok


@pytest.mark.parametrize("bad", ["wrong", "late", "manual", "gap", "day", None])
def test_real_attempt_checks(tmp_path, bad):
    primed(tmp_path, bad=bad)
    result = audit.check(tmp_path, D, T, lambda: at("09:26"))
    assert result["slots"]["09:15"]["observed"] == 1
    assert result["slots"]["09:15"]["last_received"].endswith("09:15:06+08:00")
    assert (result["slots"]["09:20"]["status"] == "complete") == (bad is None)
    assert result["expected"] == 1 and result["status"] == "partial"
    assert result["snapshot"]["status"] == "pending"
    assert result["morning"]["status"] == "pending"
    assert result["all_four"] == (1 if not bad else None)


def test_future_snapshot_and_missing_never_count_as_zero(tmp_path):
    primed(tmp_path)
    before = audit.check(tmp_path, D, T, lambda: at("09:14"))
    assert before["status"] == "pending" and before["all_four"] is None
    early = audit.check(tmp_path, D, T, lambda: at("09:18"))
    assert early["slots"]["09:15"]["status"] == "complete"
    assert early["slots"]["09:20"]["status"] == "pending" and early["all_four"] is None
    (tmp_path / "course-opening-auction/live" / D / "0924.json").unlink()
    result = audit.check(tmp_path, D, T, lambda: at("09:46"))
    assert result["slots"]["09:24"]["status"] == "missing_data" and result["all_four"] is None
    assert result["snapshot"]["status"] == "missing_data"
    assert result["morning"]["status"] == "source_failed"


def test_real_observation_binding_and_morning_review_uses_only_auction(tmp_path, monkeypatch, capsys):
    import json
    import sqlite3

    from services import course_0408_auction_run as runs
    from services import course_0408_observe as original
    from services.course_0408_monitor import facts
    from services.intraday_events.limit_down_book import _read
    from services.shape_pilot import pilot, review
    from tools import course_0408_monitor as cli

    from .test_course_0408_monitor_astra import answer
    from .test_course_0408_monitor_facts import write_snapshot
    from .test_course_0408_monitor_observe import weak
    from .test_shape_pilot_run import payload

    clock = lambda: at("09:43")
    primed(tmp_path)
    packet = auction.read_packet(tmp_path, D, T)
    facts.read_plan(tmp_path, D, T)
    for slot in ("09:32", "09:42"):
        write_snapshot(tmp_path, slot)
    monkeypatch.setattr(facts, "MIN_ROWS", 4)
    sha, _ = runs.read_core(tmp_path, D, packet, "morning", [])
    raw = tmp_path / "course-opening-auction/live" / D
    row = weak()
    row.update(close=None, name="甲")
    row["recorded"]["rising"] = False
    row["live"]["slots"] = {
        s: original._slot(_read(raw / (s.replace(":", "") + ".json"), D)["observations"][A], D, s, clock())
        for s in original.SLOTS
    }
    row["trade"]["cross_checked"] = True
    stamp = at("09:42")
    obj = {
        "schema": runs.SCHEMA,
        "trade_date": D,
        "packet": packet,
        "actual_selection_sha256": sha,
        "input_by": "launchd",
        "stage": "morning",
        "review_cutoff": stamp.isoformat(),
        "recorded_at": stamp.isoformat(),
        "status": "partial",
        "rows": [row],
    }
    auction.publish(tmp_path / auction.DIRECTORY / "live" / D / "morning.json", obj)
    results = audit.check(tmp_path, D, T, clock)
    assert results["status"] == "complete" and results["morning"]["all_four"] == 1
    assert results["morning"]["confirmed"] == 1 and results["morning"]["minute"]["0940"] == 1
    assert results["detail"][0]["prices"]["09:21"] == 10.2
    assert results["detail"][0]["conflicts"] == []
    monkeypatch.setattr(cli, "now", clock)
    monkeypatch.setattr(pilot, "now", clock)
    monkeypatch.setattr(facts, "calendar", lambda c, d: {"is_open": True, "previous": T})
    monkeypatch.setattr(cli, "REPORTS", tmp_path)
    monkeypatch.setattr(cli, "get_readonly_connection", lambda: sqlite3.connect(":memory:"))
    monkeypatch.setenv("OPENAI_API_KEY", "never-expose")
    calls = []

    def request(prompt, seconds):
        calls.append(prompt)
        response = payload()
        response["output"][0]["content"][0]["text"] = json.dumps(answer("weak", [4]))
        return response

    monkeypatch.setattr(review, "request", request)
    monkeypatch.setattr(cli.commands, "load_dotenv", lambda *a, **kw: None)
    args = [
        "intraday",
        "--date",
        D,
        "--slot",
        "09:42",
        "--save",
        "--input-by",
        "launchd",
        "--no-push",
        "--astra",
    ]
    assert cli.main(args) == 2
    result = json.loads(capsys.readouterr().out)
    assert result["proof"]["auction"]["slots"]["09:20"] == 1
    assert result["astra"]["reviews"]["weak"]["completed"] == 1
    assert cli.main(args) == 2 and len(calls) == 1 and A not in str(calls) and D not in str(calls)
    assert "never-expose" not in (tmp_path / DIRECTORY / "index.html").read_text()
    assert cli.main(["audit", "--date", D]) == 0
    from services.course_0408_monitor import dashboard

    view = dashboard.gather(tmp_path, clock)
    assert view["auction_detail"][0]["verdict"] == answer("weak", [4])["items"][0]["verdict"]
    assert view["auction_detail"][0]["condition"] == view["slots"]["09:42"]["matrix"]["weak"][0]["condition"]
    assert view["auction_detail"][0]["price_0942"] == view["slots"]["09:42"]["matrix"]["weak"][0]["price"]
    assert view["auction_detail"][0]["price_0952"] is None
    later = {"code": A, "price": 9.71, "quote_at": at("09:52").isoformat()}
    view["slots"]["09:52"] = {"matrix": {"weak": [later]}}
    dashboard._attach_morning(tmp_path, view, clock)
    assert view["auction_detail"][0]["price_0952"] is None
    dashboard._attach_morning(tmp_path, view, lambda: at("09:53"))
    assert view["auction_detail"][0]["price_0952"] == 9.71
    assert view["auction_detail"][0]["condition"] == view["slots"]["09:42"]["matrix"]["weak"][0]["condition"]
    assert "弱转强逐只核对" in (tmp_path / DIRECTORY / "index.html").read_text()
    assert len(calls) == 1


def test_minute_dispute_only_shows_two_prices_and_keeps_rule_unknown():
    from services.course_0408_monitor import display

    row = {
        "code": A,
        "name": "甲<script>",
        "live": {"slots": {"09:20": {"price": 10.1}}, "price_0935": 10.14},
        "minute": {"trade_date": D, "code": A, "rows": [{"time": D + " 09:35:00", "close": 10.13}]},
        "trade": {"price": 10, "cross_checked": True},
        "intraday": {"conflicts": ["09:35"], "price_0935": None, "price_0940": 10.2},
    }
    row["minute"]["sha256"] = digest(row["minute"]["rows"])
    detail = audit.details({A: row}, D)
    assert detail[0]["prices"]["09:15"] is None
    assert detail[0]["prices"]["09:35"] is None
    assert detail[0]["conflicts"] == [{"slot": "09:35", "original": 10.14, "minute": 10.13}]
    page = display._weak_check(detail)
    assert all(s in page for s in ("甲&lt;script&gt;", "分钟价冲突", "10.14", "10.13", "未核"))
    assert "甲<script>" not in page
    assert audit.details({A: row}, T)[0]["conflicts"][0]["minute"] is None
    row["minute"]["rows"][0]["close"] = 10.14
    assert audit.details({A: row}, D)[0]["conflicts"][0]["minute"] is None


def test_model_pairing_rejects_replay_wrong_day_and_changed_input():
    from services.course_0408_monitor import dashboard
    from services.shape_pilot import pilot

    row = {"kind": "weak", "items": [{"id": 1, "code": A}], "opinions": [{"id": 1, "verdict": "存疑"}]}
    draft = [{"items": row["items"]}]
    batch = {"date": D, "mode": "morning", "identity": pilot.checksum(draft), "rows": [row]}
    assert dashboard._opinions([batch], D, draft) == {A: "存疑"}
    assert dashboard._opinions([dict(batch, mode="sample")], D, draft) == {}
    assert dashboard._opinions([batch], T, draft) == {}
    with pytest.raises(ValueError):
        dashboard._opinions([batch], D, ["different"])
    with pytest.raises(ValueError):
        dashboard._opinions([dict(batch, rows=[dict(row, items=[])])], D, draft)


@pytest.mark.parametrize(
    "case,expected",
    [
        ("agree", "complete"),
        ("different", "complete"),
        ("duplicate", "missing_data"),
        ("gap", "missing_data"),
        ("changed", "source_failed"),
        ("wrong_day", "source_failed"),
        ("wrong_code", "source_failed"),
        ("bad_clock", "source_failed"),
        ("future", "missing_data"),
        ("incomplete", "source_failed"),
        ("absent", "missing_data"),
    ],
)
def test_boundary_comparison_is_separate_local_evidence(tmp_path, case, expected):
    import json
    from pathlib import Path

    from services import stock_ticks
    from services.course_0408_monitor import display

    from .test_tencent_ticks import _sample_payload

    body = [
        (0, "09:34:57", 5.11, 0.01, 50, 25550, "B"),
        (1 if case != "gap" else 3, "09:35:00", 5.09, -0.02, 100, 50900, "S"),
    ]
    if case == "duplicate":
        body.append((2, "09:35:00", 5.09, 0, 20, 10180, "M"))
    payload = _sample_payload(ts_code=A, symbol="sh600001", rows=body)
    payload.update(trade_date=D, granularity="level1_3s_bucket")
    if case != "absent":
        receipt = stock_ticks.archive_stock_ticks(
            payload,
            stock_ticks.summarize_ticks(payload),
            input_by="USER",
            archive_root=tmp_path / "stock-ticks",
        )
        path = Path(receipt["json_path"])
        envelope = json.loads(path.read_text())
        envelope["archived_at"] = at("18:00" if case == "future" else "16:00").isoformat()
        if case == "changed":
            envelope["payload"]["ticks"][1]["price"] = 5.22
        elif case == "wrong_day":
            envelope["payload"]["trade_date"] = T
        elif case == "wrong_code":
            envelope["payload"]["ts_code"] = B
        elif case == "bad_clock":
            envelope["payload"]["snapshot_clock"] = "164300"
        elif case == "incomplete":
            envelope["payload"]["missing_seq"] = [1]
        path.write_text(json.dumps(envelope))
    conflict = {"slot": "09:35", "original": 5.10 if case == "different" else 5.09, "minute": 5.11}
    item = {
        "code": A,
        "name": "甲",
        "conflicts": [conflict],
        "condition": None,
        "prices": {},
        "cross_checked": True,
    }
    audit.attach_ticks(tmp_path, D, [item], at("09:55"))
    assert "ticks" not in conflict
    audit.attach_ticks(tmp_path, D, [item], at("17:00"))
    assert conflict["ticks"]["status"] == expected
    assert item["condition"] is None and not item["prices"]
    if expected == "complete":
        assert conflict["ticks"]["aligned"] == (case == "agree")
        page = display._weak_check([item])
        assert "09:34:57" in page and "09:35:00" in page and "仅作事后核对" in page
    else:
        assert "aligned" not in conflict["ticks"]
