"""三套形态共用的逐股匿名复核。全程隔离网络与密钥。"""

import json
import subprocess
from unittest.mock import Mock

import pytest
from services import shape_review as review
from utils.course_models import evaluate_first_wave

YIN_PARAMS = {
    "min_limit_times": 1,
    "max_limit_times": 3,
    "min_body_pct": 3.0,
    "min_vol_ratio": 2.0,
    "min_break_pct": 5.0,
    "watch_days": 40,
}


def opening():
    return {
        "status": "hit",
        "code": "600001.SH",
        "name": "绝不外发",
        "anchor": "2026-12-01",
        "upper": 8.57,
        "high": 8.9,
        "body": 0.08,
        "limit_lag": 2,
        "volume_ratio": 2.1,
        "subsequent_highest_close": 8.55,
        "window_status": "complete",
        "minute_path": [[n, 99 if n < 3 else 101, 10] for n in range(1, 11)],
    }


def macd():
    days = [str(n) for n in range(141)]
    bars = [{"trade_date": d, "high": 10.1, "close": 10} for d in days]
    bars[-1].update(high=11, close=11)
    return {
        "ts_code": "600001.SH",
        "name": "绝不外发",
        "macd": evaluate_first_wave(bars, days),
        "cyq": {"profit_ratio_pct": 99.8, "peak_diff_pct": 10.3},
    }


def yin(live=False):
    return {
        "ts_code": "600001.SH",
        "name": "绝不外发",
        "days_since_yin": 2,
        "yin_vol_ratio": 2.7,
        "prev_limit_times": 1,
        "yin_volume_metric": "turnover_rate_f",
        "volume_metric": "turnover_rate",
        "vol_vs_yin": 0.88,
        "pct_chg": 8,
        "pct_chg_raw": 8.004,
        "first_close_confirmed": None if live else True,
        "breakout_path": [[-2, 99, 100, 90, 93], [-1, 94, 101, 92, 96], [0, 97, 105, 95, 104]],
    }


def answer(kind="opening", witness=3, verdict="成立"):
    return json.dumps({"verdict": verdict, "reason": review.REASONS[kind][verdict][0], "witness": witness})


@pytest.fixture(autouse=True)
def request_mock(monkeypatch):
    stub = Mock(return_value=answer())
    monkeypatch.setattr(review, "request", stub)
    return stub


@pytest.mark.parametrize(
    "kind,field,fn,witness",
    [
        ("opening", "items", opening, 3),
        ("macd-cyq", "hits", macd, -1),
        ("yin-break", "breakouts", yin, -1),
    ],
)
def test_verified_witness_and_no_identity(kind, field, fn, witness, request_mock):
    row = fn()
    request_mock.return_value = answer(kind, witness)
    report = {field: [row], "status": "complete", "mode": "post", "params": YIN_PARAMS}
    review.review_batch({kind: report}, network={"NO_PROXY": "example.invalid"})
    prompt, timeout, network = request_mock.call_args.args
    assert "绝不外发" not in prompt and "600001" not in prompt and "2026-12-01" not in prompt
    assert "8.57" not in prompt and 0 < timeout <= 60 and network == {"NO_PROXY": "example.invalid"}
    assert row["review"]["status"] == "complete"
    assert row["review"]["model"] == "gpt-6.3-astra"
    assert len(row["review"]["input_sha256"]) == 64
    assert report["astra"]["confirmed"] == 1 and report["astra"]["completed"] == 1
    assert "成立" in review.label(row) and "Astra" in review.summary(report)


@pytest.mark.parametrize(
    "bad",
    [
        "[]",
        "secret",
        '{"verdict":"成立","verdict":"成立","reason":"x","witness":3}',
        answer(witness=4),
        answer(witness=True),
        answer("macd-cyq", 3),
        json.dumps({"verdict": "成立", "reason": "随意指令", "witness": 3}),
        RuntimeError("private"),
        subprocess.TimeoutExpired("private", 1),
        ValueError("未配置密钥"),
    ],
)
def test_errors_never_remove_signal_or_leak_content(bad, request_mock):
    row = opening()
    if isinstance(bad, Exception):
        request_mock.side_effect = bad
    else:
        request_mock.return_value = bad
    result = {"items": [row]}
    review.review_batch({"opening": result})
    assert row["status"] == "hit" and row["review"]["status"] == "source_failed"
    assert result["astra"]["status"] == "partial" and "待核" in review.label(row)
    assert not any(term in str(result) for term in ("secret", "private", "随意指令"))


@pytest.mark.parametrize("verdict", ["存疑", "不成立"])
def test_disagreement_preserves_every_candidate(verdict, request_mock):
    request_mock.return_value = answer(verdict=verdict)
    signal = opening()
    signal["minute_path"][5][1] = 99
    result = {"items": [signal, {"status": "below"}, {"status": "anchor_unknown"}]}
    review.review_batch({"opening": result})
    assert signal["review"]["verdict"] == verdict and signal["status"] == "hit"
    assert result["astra"]["confirmed"] == 0 and result["astra"]["candidates"] == 1
    request_mock.assert_called_once()


def test_matching_first_minute_does_not_excuse_a_contradictory_reason(request_mock):
    row = opening()
    row["minute_path"][-2][1] = 99
    review.review_batch({"opening": {"items": [row]}})
    assert row["review"]["status"] == "source_failed"
    assert "verdict" not in row["review"]


def test_incomplete_window_empty_pool_and_budget_are_distinct(request_mock):
    row = opening()
    row["window_status"] = "partial"
    result = {"items": [row]}
    empty = {"hits": [], "status": "empty"}
    review.review_batch({"opening": result, "macd-cyq": empty})
    assert row["review"]["status"] == "missing_data"
    assert empty["astra"]["status"] == "empty"
    row.update(opening())
    review.review_batch({"opening": result}, budget=0)
    assert row["review"]["status"] == "not_run"
    request_mock.assert_not_called()


def test_live_never_claims_a_close_or_full_day_volume(request_mock):
    row = yin(True)
    request_mock.return_value = answer("yin-break", -1)
    review.review_batch({"yin-break": {"breakouts": [row], "mode": "live", "params": YIN_PARAMS}})
    prompt = request_mock.call_args.args[0]
    assert "盘中" in prompt and "0.88" not in prompt
    assert "候选" in review.label(row) and "待收盘" in review.label(row)


def test_malformed_path_never_leaves_machine(request_mock):
    row = opening()
    row["minute_path"][2][1] = "private"
    review.review_batch({"opening": {"items": [row]}})
    assert row["review"]["status"] == "missing_data"
    request_mock.assert_not_called()


@pytest.mark.parametrize(
    "kind,field,fn,conflict",
    [
        ("yin-break", "breakouts", yin, "走势与首次突破不符"),
        ("macd-cyq", "hits", macd, "价格与DIF不同步"),
    ],
)
def test_contradiction_even_with_correct_witness_is_unchecked(kind, field, fn, conflict, request_mock):
    row = fn()
    request_mock.return_value = json.dumps({"verdict": "不成立", "reason": conflict, "witness": -1})
    review.review_batch({kind: {field: [row], "params": YIN_PARAMS}})
    assert row["review"]["status"] == "source_failed" and "verdict" not in row["review"]
    request_mock.assert_called_once()


@pytest.mark.parametrize(
    "change", ["anchor_is_red", "last_is_bearish", "bad_ohlc", "wrong_basis", "at_threshold"]
)
def test_yin_requires_verified_ohlc_and_actual_limits(change, request_mock):
    row = yin()
    if change == "anchor_is_red":
        row["breakout_path"][0][1] = 92
    elif change == "last_is_bearish":
        row["breakout_path"][-1][1] = 105
    elif change == "bad_ohlc":
        row["breakout_path"][1][2] = 90
    elif change == "wrong_basis":
        row["yin_volume_metric"] = "private"
    else:
        row["pct_chg_raw"] = 5
    review.review_batch({"yin-break": {"breakouts": [row], "params": YIN_PARAMS}})
    assert row["review"]["status"] == "missing_data"
    request_mock.assert_not_called()


def test_distinct_volume_bases_and_custom_threshold_in_prompt(request_mock):
    row = yin()
    params = dict(YIN_PARAMS, min_break_pct=7.73, user_note="private")
    review.review_batch({"yin-break": {"breakouts": [row], "params": params}})
    prompt = request_mock.call_args.args[0]
    assert "7.73" in prompt and "8.004" in prompt and "private" not in prompt
    assert "自由流通换手率" in prompt and "总换手率" in prompt and "成交量" in prompt


def test_incomplete_universe_and_empty_are_distinct(request_mock):
    result = {"status": "partial", "items": [{"status": "anchor_unknown"}]}
    review.review_batch({"opening": result})
    assert result["astra"]["status"] == "not_run" and "行情未核全" in review.summary(result)
    request_mock.assert_not_called()


def test_worker_pool_error_is_never_a_scanner_failure(monkeypatch, request_mock):
    monkeypatch.setattr(review, "ThreadPoolExecutor", Mock(side_effect=RuntimeError("private")))
    row = opening()
    r = {"status": "complete", "items": [row]}
    review.review_batch({"opening": r})
    assert r["status"] == "complete" and row["status"] == "hit"
    assert row["review"]["status"] == "source_failed" and "private" not in str(r)
    request_mock.assert_not_called()


@pytest.mark.parametrize(
    "kind,scan,render,field,signal",
    [
        ("macd-cyq", "scan_macd_cyq_limit_up", "render_macd_cyq_markdown", "hits", macd),
        ("yin-break", "scan_yin_break", "render_yin_break_markdown", "breakouts", yin),
    ],
)
def test_course_cli_only_explicit_reviews_and_archives_raw_pool(
    kind,
    scan,
    render,
    field,
    signal,
    request_mock,
    monkeypatch,
    tmp_path,
    capsys,
):
    from services.course_model_scanner import load_archived_course_model_report
    from tools import course_models as cli

    day = "2026-12-11"
    monkeypatch.setattr(cli, "_init_tushare_provider", lambda: object())
    monkeypatch.setattr(
        cli,
        scan,
        lambda *a, **kw: {
            "schema": f"course-model-{kind}-v1",
            "model": kind,
            "status": "complete",
            "trade_date": day,
            "params": YIN_PARAMS if kind == "yin-break" else {},
            field: [signal()],
        },
    )
    monkeypatch.setattr(cli, render, review.summary)
    args = [kind, "--date", day, "--archive-root", str(tmp_path), "--json"]
    assert cli.main(args) == 0
    assert "astra" not in json.loads(capsys.readouterr().out)["report"]
    assert cli.main([*args, "--astra", "--save"]) != 0
    capsys.readouterr()
    request_mock.assert_not_called()
    assert not list(tmp_path.iterdir())
    request_mock.side_effect = subprocess.TimeoutExpired("private", 1)
    assert cli.main([*args, "--astra", "--save", "--input-by", "USER"]) == 2
    request_mock.assert_called_once()
    payload = json.loads(capsys.readouterr().out)
    saved = load_archived_course_model_report(kind, day, archive_root=tmp_path)
    assert saved["report"] == payload["report"] and saved["input_by"] == "USER"
    assert saved["report"]["status"] == "complete" and saved["report"]["astra"]["unchecked"] == 1
    assert saved["report"][field][0]["review"]["reason"] == "模型超时" and "private" not in str(saved)
