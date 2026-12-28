"""定时课程扫描隔离验收。禁止访问外网和真实运行目录。"""

import hashlib
import json
from datetime import datetime, timedelta
from unittest.mock import Mock

import pytest
import requests
from automations import course_models_daily as job
from providers.base import DataResult
from services import course_model_delivery as delivery
from services.board_break_intraday.data import expected_minutes
from services.course_model_card import render

DAY = "2026-12-11"
PREV = "2026-12-10"
STOCK = {
    "ts_code": "300859.SZ",
    "name": "测试",
    "tight_close": True,
    "price": 10,
    "pct_chg": 2,
    "amplitude_pct": 10,
    "pre_close": 9.8,
    "low": 9.5,
    "high": 10.48,
}


@pytest.fixture(autouse=True)
def local(monkeypatch, tmp_path):
    monkeypatch.setattr(job, "ROOT", tmp_path / "course-models")
    monkeypatch.setattr(job, "_run_yin_break_tracker", Mock(return_value={"status": "complete"}))
    monkeypatch.setattr(job.shape_review, "request", Mock(side_effect=AssertionError("不允许外部请求")))
    monkeypatch.setenv("TRADE_SLOT_SERVICE", "com.alyx.tradesystem.course-models")
    monkeypatch.setenv("TRADE_SLOT_DAY", DAY)
    monkeypatch.setenv("TRADE_SLOT_KEY", "1450")
    monkeypatch.setattr(job.course_0823, "run", Mock(return_value={"status": "complete"}))
    monkeypatch.setattr(job.course_0811, "run", Mock(return_value={"status": "partial"}))
    monkeypatch.setattr(job, "load_dotenv", lambda *_: None)
    monkeypatch.setattr(job, "_init_tushare_provider", Mock(return_value=object()))
    monkeypatch.setattr(job, "_init_sina_provider", Mock())
    monkeypatch.setattr(
        job.scanner, "load_verified_calendar_map", lambda *_: {DAY: True, PREV: True}
    )
    monkeypatch.setattr(job, "shanghai_now", lambda: clock("1450"))
    monkeypatch.setattr(delivery, "shanghai_now", lambda: clock("1450"))
    monkeypatch.setenv("DINGTALK_WEBHOOK_TOKEN", "test")
    monkeypatch.setenv("DINGTALK_WEBHOOK_SECRET", "test")
    post = Mock(return_value=Mock(status_code=200, json=lambda: {"errcode": 0}))
    monkeypatch.setattr(requests.Session, "request", lambda *a, **kw: pytest.fail("意外的外部请求"))
    monkeypatch.setattr(requests.Session, "post", post)
    return post


def clock(slot):
    return datetime.strptime(DAY + slot + "10", "%Y-%m-%d%H%M%S").replace(
        tzinfo=job.SHANGHAI_TZ
    )


def amp():
    return {
        "model": "amp-20cm",
        "prev_trade_date": PREV,
        "status": "complete",
        "hits": [STOCK],
        "params": {},
        "summary": {"evaluated_count": 1, "candidate_count": 1},
    }


def test_minute_guard(monkeypatch):
    quotes = job.SlotQuotes(clock("1450").replace(second=6))
    rows = [
        {"quote_date": DAY, "quote_time": t}
        for t in ("14:49:59", "14:50:02", "14:51:01")
    ]
    quotes.provider.get_realtime_quotes.return_value = DataResult(rows, "mock")
    assert [r["quote_time"] for r in quotes.get_realtime_quotes([]).data] == [
        "",
        "14:50:02",
        "",
    ]
    monkeypatch.setattr(job, "shanghai_now", lambda: clock("1451"))
    assert not quotes.get_realtime_quotes([]).success


def test_sample_minutes_ignore_close():
    code = STOCK["ts_code"]
    tp = Mock()
    tp.get_market_daily_quotes.return_value = DataResult(
        [
            {
                "ts_code": code,
                "trade_date": DAY,
                "open": 10,
                "high": 12,
                "low": 9,
                "close": 12,
                "pre_close": 10,
            }
        ],
        "mock",
    )
    quotes = job.ReplayQuotes(tp, DAY)
    bars = [
        {
            "ts_code": code,
            "trade_time": t,
            "open": 10,
            "high": 11,
            "low": 9,
            "close": 10,
            "vol": 10,
            "amount": 100,
        }
        for t in expected_minutes(DAY, "15:00")
    ]
    bars[-1].update(close=12, high=12)
    quotes.provider.get_stock_minutes.return_value = DataResult(bars, "mock")
    assert quotes.get_realtime_quotes([code]).data[0]["high"] == 11
    bars.pop(3)
    assert not quotes.get_realtime_quotes([code]).data


@pytest.mark.parametrize(
    "opts",
    [
        ["--slot", "1450", "--push"],
        ["--sample-date", DAY, "--push", "--save", "--input-by", "USER"],
        ["--slot", "0935", "--send-sample", "--save", "--input-by", "USER"],
        [
            "--sample-date",
            PREV,
            "--send-sample",
            "--save",
            "--input-by",
            "codex_automation",
        ],
        ["--seed", "--save", "--input-by", "USER", "--push"],
    ],
)
def test_forbidden_combinations(opts, local):
    with pytest.raises(SystemExit):
        job.main(opts)
    local.assert_not_called()


ARGS = ["--slot", "1450", "--save", "--input-by", "launchd", "--push"]


def test_closed_late_and_missing_calendar(monkeypatch, local):
    monkeypatch.setenv("TRADE_SLOT_KEY", "0935")
    assert job.main(["--slot", "0935", *ARGS[2:]]) == 2
    job._init_tushare_provider.assert_not_called()
    monkeypatch.setenv("TRADE_SLOT_KEY", "1450")
    for cal, expected in [({DAY: False}, 0), ({}, 2)]:
        monkeypatch.setattr(
            job.scanner, "load_verified_calendar_map", Mock(return_value=cal)
        )
        assert job.main(ARGS) == expected
    local.assert_not_called()


@pytest.mark.parametrize(
    "failure,expected", [(None, "sent"), ("timeout", "unknown"), ("reject", "failed")]
)
def test_once_per_slot_even_on_timeout(monkeypatch, local, failure, expected):
    if failure == "timeout":
        local.side_effect = requests.Timeout("secret")
    if failure == "reject":
        local.return_value.json = lambda: {"errcode": 310000}
    fn = Mock(return_value=amp())
    monkeypatch.setattr(job.scanner, "scan_20cm_amplitude", fn)
    assert job.main(ARGS) == 2  # 前日归档缺失
    assert job.main(ARGS) == (0 if expected == "sent" else 2)
    assert local.call_count == fn.call_count == 1
    assert fn.call_args.kwargs["max_gain"] == 3
    folder = job.ROOT / "runs" / DAY / "1450"
    data = (folder / "receipt.json").read_text()
    receipt = json.loads(data)
    assert receipt["status"] == expected and "secret" not in data
    assert receipt["input_by"] == "launchd"
    assert "未计算" in (folder / "card.md").read_text()


def test_expired(tmp_path, local):
    assert (
        delivery.deliver(tmp_path, "test", "test", "USER", clock("1400"))["status"]
        == "expired"
    )
    local.assert_not_called()


def test_sample_isolated(monkeypatch, local):
    monkeypatch.setattr(job, "shanghai_now", lambda: clock("1450") + timedelta(days=1))
    monkeypatch.setattr(job, "ReplayQuotes", Mock())
    monkeypatch.setattr(job.scanner, "scan_20cm_amplitude", Mock(return_value=amp()))
    args = ["--sample-date", DAY, "--save", "--input-by", "USER"]
    assert job.main(args) == 0
    local.assert_not_called()
    assert job.main([*args, "--send-sample"]) == 0
    assert "历史回放" in local.call_args.kwargs["json"]["markdown"]["title"]
    assert not (job.ROOT / "runs").exists()
    assert job.main([*args, "--send-sample"]) == 0
    local.assert_called_once()


@pytest.mark.parametrize("slot", ["0935", "1400"])
def test_intraday(monkeypatch, slot, local):
    monkeypatch.setenv("TRADE_SLOT_KEY", slot)
    monkeypatch.setattr(job, "shanghai_now", lambda: clock(slot))
    monkeypatch.setattr(delivery, "shanghai_now", lambda: clock(slot))
    monkeypatch.setattr(
        job,
        "load_parent",
        lambda _: {"report": {"status": "complete"}, "content_sha256": "abc"},
    )
    check = Mock(return_value={"status": "empty", "items": [], "prev_trade_date": PREV})
    monkeypatch.setattr(job.scanner, "scan_macd_cyq_intraday", check)
    monkeypatch.setattr(job, "scan_yin_break", Mock(side_effect=RuntimeError("secret")))
    assert job.main(["--slot", slot, *ARGS[2:]]) == 2
    assert job.scan_yin_break.call_args.kwargs["history_root"] == job.ROOT.parent / ".cache"
    assert job.scan_yin_break.call_args.kwargs["history_actor"] == "launchd"
    assert (
        check.call_args.kwargs["slot"] == slot
        and not check.call_args.kwargs["auto_scan_prev"]
    )
    assert "secret" not in str(local.call_args)
    job.course_0823.run.assert_called_once()
    assert job.course_0823.run.call_args.args[3] == slot
    job.course_0811.run.assert_not_called()
    assert "0823" not in local.call_args.kwargs["json"]["markdown"]["text"]
    local.assert_called_once()


def test_save_parent_and_tamper(monkeypatch, local):
    monkeypatch.setenv("HTTPS_PROXY", "http://example.invalid")
    monkeypatch.setenv("TRADE_SLOT_KEY", "2015")
    monkeypatch.setattr(job, "shanghai_now", lambda: clock("2015"))
    monkeypatch.setattr(delivery, "shanghai_now", lambda: clock("2015"))
    r = {
        "model": "macd-cyq",
        "trade_date": DAY,
        "schema": "course-model-macd-cyq-v1",
        "hits": [],
        "status": "empty",
        "params": job.PARENT_PARAMS,
        "summary": {"hit_count": 0},
    }
    monkeypatch.setattr(job.scanner, "scan_macd_cyq_limit_up", Mock(return_value=r))
    monkeypatch.setattr(
        job,
        "scan_yin_break",
        Mock(
            return_value={
                "status": "empty",
                "mode": "post",
                "new_entries": [],
                "breakouts": [],
                "variants": [],
                "pullback_dojis": [],
            }
        ),
    )
    job.course_0823.run.side_effect = RuntimeError("private")
    assert job.main(["--slot", "2015", *ARGS[2:]]) == 0
    assert job.scan_yin_break.call_args.kwargs["history_root"] == job.ROOT.parent / ".cache"
    assert job.scan_yin_break.call_args.kwargs["history_actor"] == "launchd"
    job.course_0823.run.assert_called_once()
    assert job.course_0823.run.call_args.kwargs["actor"] == "launchd"
    assert job.course_0823.run.call_args.kwargs["astra_network"]["HTTPS_PROXY"] == "http://example.invalid"
    job.course_0811.run.assert_called_once()
    assert job.course_0811.run.call_args.args == (DAY, "2015")
    assert job.course_0811.run.call_args.kwargs["live"] is True
    assert "0811" not in local.call_args.kwargs["json"]["markdown"]["text"]
    local.assert_called_once()
    assert job.load_parent(DAY)["report"] == r
    path = job.ROOT / job.PARENT_DIR / "macd-cyq" / (DAY + ".json")
    path.write_text(path.read_text().replace('"empty"', '"partial"'))
    with pytest.raises(ValueError):
        job.load_parent(DAY)
    local.assert_called_once()


@pytest.mark.parametrize(
    "change",
    [{"factor_verifications": [{}]}, {"params": dict(job.PARENT_PARAMS, decay=0.5)},
     {"params": {k: v for k, v in job.PARENT_PARAMS.items() if k != "first_wave"}}],
)
def test_reject_nonstandard_parent(change, monkeypatch):
    r = {
        "status": "empty",
        "summary": {"hit_count": 0},
        "hits": [],
        "params": job.PARENT_PARAMS,
    }
    monkeypatch.setattr(
        job.scanner,
        "load_archived_course_model_report",
        lambda *a, **kw: {"report": {**r, **change}},
    )
    with pytest.raises(ValueError):
        job.load_parent(PREV)


def test_wave_card_includes_streak_and_window():
    report = {
        "status": "complete", "params": job.PARENT_PARAMS,
        "hits": [dict(STOCK, limit_times=3, cyq={"profit_ratio_pct": 98})],
    }
    _, card = render(DAY, "2015", {"macd-cyq": report})
    assert "前 20 根日 K" in card and "3 板" in card and "60 日" in card
    report["hits"][0]["limit_times"] = None
    assert "板数待核" in render(DAY, "2015", {"macd-cyq": report})[1]


def test_missing_credentials_no_attempt(monkeypatch, local):
    monkeypatch.delenv("DINGTALK_WEBHOOK_SECRET")
    monkeypatch.setattr(job.scanner, "scan_20cm_amplitude", Mock(return_value=amp()))
    assert job.main(ARGS) == 2
    folder = job.ROOT / "runs" / DAY / "1450"
    assert not (folder / "receipt.json").exists()
    assert (
        json.loads((folder / "not-sent.json").read_text())["status"] == "missing_config"
    )
    local.assert_not_called()


def test_slow_yin_does_not_block(monkeypatch, local):
    monkeypatch.setenv("TRADE_SLOT_KEY", "0935")
    monkeypatch.setattr(job, "shanghai_now", lambda: clock("0935"))
    monkeypatch.setattr(delivery, "shanghai_now", lambda: clock("0935"))
    monkeypatch.setattr(job, "Thread", Mock())
    queue = Mock()
    queue.get.side_effect = job.Empty
    monkeypatch.setattr(job, "Queue", Mock(return_value=queue))
    monkeypatch.setattr(
        job,
        "intraday",
        Mock(return_value={"status": "empty", "items": [], "prev_trade_date": PREV}),
    )
    assert job.main(["--slot", "0935", *ARGS[2:]]) == 2
    card = local.call_args.kwargs["json"]["markdown"]["text"]
    assert "历史池或行情超时" in card and "盘中状态" in card
    assert 0 < queue.get.call_args.kwargs["timeout"] <= 75


def test_missing_breakout_proof(monkeypatch, local):
    monkeypatch.setenv("TRADE_SLOT_KEY", "2015")
    monkeypatch.setattr(job, "shanghai_now", lambda: clock("2015"))
    monkeypatch.setattr(delivery, "shanghai_now", lambda: clock("2015"))
    monkeypatch.setattr(
        job.scanner,
        "scan_macd_cyq_limit_up",
        Mock(return_value={"status": "empty", "hits": []}),
    )
    monkeypatch.setattr(
        job,
        "scan_yin_break",
        Mock(
            return_value={
                "status": "complete",
                "mode": "post",
                "new_entries": [],
                "breakouts": [],
                "variants": [],
                "pullback_dojis": [
                    dict(STOCK, breakout_is_shrink=None, breakout_is_lu=True)
                ],
            }
        ),
    )
    assert job.main(["--slot", "2015", *ARGS[2:]]) == 2
    report = json.loads((job.ROOT / "runs" / DAY / "2015" / "scan.json").read_text())
    assert report["status"] == "partial" and report["breakout_gap"]
    assert "未核全" in report["card"]


def test_seed_never_replaces_parent(monkeypatch, local):
    monkeypatch.setattr(
        job.scanner, "resolve_open_dates_ending_at", lambda *_: ([PREV], {})
    )
    fn = Mock(
        return_value={
            "model": "macd-cyq",
            "status": "empty",
            "hits": [],
            "trade_date": PREV,
            "params": job.PARENT_PARAMS,
            "schema": "course-model-macd-cyq-v1",
            "summary": {"candidate_count": 0, "evaluated_count": 0, "hit_count": 0},
        }
    )
    monkeypatch.setattr(job.scanner, "scan_macd_cyq_limit_up", fn)
    args = ["--seed", "--save", "--input-by", "USER"]
    assert job.main(args) == 0
    assert job.load_parent(PREV)["report"]["origin"] == "initial_rebuild"
    assert job.main(args) == 2
    fn.assert_called_once()
    local.assert_not_called()


@pytest.mark.parametrize("error", ["wrong_day", "live_yin", "no_hits", "no_pair", None])
def test_combined_sample_requires_three_verified_models(monkeypatch, local, error):
    monkeypatch.setattr(job, "shanghai_now", lambda: clock("1450") + timedelta(days=1))
    monkeypatch.setattr(job, "ReplayQuotes", Mock())
    amp_report = dict(amp(), trade_date=DAY)
    monkeypatch.setattr(
        job.scanner, "scan_20cm_amplitude", Mock(return_value=amp_report)
    )
    hit = dict(STOCK, macd={"dif": 0.8}, cyq={"profit_ratio_pct": 98})
    parent = dict(amp_report, trade_date=PREV, model="macd-cyq", hits=[hit])
    pool = dict(parent, trade_date=DAY)
    monkeypatch.setattr(
        job.scanner, "scan_macd_cyq_limit_up", Mock(side_effect=[parent, pool])
    )
    monkeypatch.setattr(job.scanner, "archive_course_model_report", Mock())
    monkeypatch.setattr(
        job.scanner, "render_macd_cyq_markdown", Mock(return_value="test")
    )
    yin = {
        "trade_date": PREV if error == "wrong_day" else DAY,
        "mode": "live" if error == "live_yin" else "post",
        "status": "complete",
        "pullback_dojis": [],
        "breakouts": []
        if error == "no_hits"
        else [dict(STOCK, close=13, yin_date=PREV, yin_high_adj=12,
                   yin_body_pct=4.1, days_since_yin=1,
                   vol_vs_yin=1.23, volume_metric="turnover_rate",
                   breakout_amount_yi=2.37, breakout_total_mv_yi=88.33,
                   is_shrink_vol=False, is_expand_vol=True, is_limit_up=False,
                   yin_vol_ratio=2.456, yin_volume_metric="vol")],
    }
    monkeypatch.setattr(job, "scan_yin_break", Mock(return_value=yin))
    item = dict(STOCK, comparison_gap=None, bucket_label="核验")
    morning = dict(amp_report, items=[item], params={})
    afternoon = dict(amp_report, items=[] if error == "no_pair" else [item], params={})
    check = Mock(side_effect=[morning, afternoon])
    monkeypatch.setattr(job.scanner, "scan_macd_cyq_intraday", check)
    args = [
        "--sample-date",
        DAY,
        "--all-models",
        "--save",
        "--input-by",
        "USER",
        "--send-sample",
    ]
    result = job.main(args)
    if error:
        assert result == 2
        local.assert_not_called()
    else:
        assert result == job.main(args) == 0
        local.assert_called_once()
        assert not (job.ROOT / "close").exists()
        card = (job.ROOT / "samples" / DAY / "all" / "card.md").read_text()
        assert all(
            key in card
            for key in (
                "历史回放",
                "MACD＋筹码涨停",
                "20cm 高振幅",
                "涨停次日放量大阴线突破",
                f"大阴线 {PREV}｜实体跌幅 4.10%｜相隔 1 个交易日",
                "复权最高价 12.00 元｜放量 2.46 倍（成交量对比涨停日）",
                "突破日收盘价 13.00 元｜总换手率为大阴线日的 1.23 倍",
                "突破日成交额 2.37 亿元｜总市值 88.33 亿元",
                "+2.00%｜放量突破｜收盘未涨停",
                "09:35",
                "14:00",
                "14:50",
            )
        )
        assert [c.kwargs["now"].strftime("%H%M") for c in check.call_args_list] == [
            "0935",
            "1400",
        ]


@pytest.mark.parametrize("bad_slot", [False, True])
def test_non_tail_sample_one_card(monkeypatch, local, bad_slot):
    monkeypatch.setattr(job, "shanghai_now", lambda: clock("1450") + timedelta(days=1))
    args = [
        "--sample-date",
        DAY,
        "--non-tail",
        "--save",
        "--input-by",
        "USER",
        "--send-sample",
    ]
    check = {
        "mode": "replay",
        "status": "complete",
        "trade_date": DAY,
        "prev_trade_date": PREV,
        "items": [dict(STOCK, bucket_label="正常")],
    }
    yin = {
        "params": {"first_close_only": True},
        "status": "complete",
        "trade_date": DAY,
        "new_entries": [],
        "pullback_dojis": [],
        "variants": [],
        "breakouts": [STOCK],
    }
    reports = {
        "0935": dict(check, slot="0935"),
        "1400": dict(check, slot="1400"),
        "yin-0935": dict(yin, mode="replay", observed_slot="0935"),
        "yin-1400": dict(
            yin, mode="replay", observed_slot="0935" if bad_slot else "1400"
        ),
        "yin-break": dict(yin, mode="post"),
        "macd-cyq": {"trade_date": DAY, "status": "empty", "hits": []},
    }
    parent = {"trade_date": PREV, "status": "complete"}
    replay = Mock(return_value=(reports, parent))
    monkeypatch.setattr(job, "replay_models", replay)
    monkeypatch.setattr(job, "scan", Mock(side_effect=AssertionError))
    with pytest.raises(SystemExit):
        job.main(args)
    replay.assert_not_called()
    if bad_slot:
        assert job.main([*args[:-1], "--no-push"]) == 2
        reports["yin-1400"]["observed_slot"] = "1400"
        reports["yin-break"]["mode"] = "live"
        assert job.main([*args[:-1], "--no-push"]) == 2
        local.assert_not_called()
        return
    assert job.main([*args[:-1], "--no-push"]) == 0
    preview = job.ROOT / "samples" / DAY / "non-tail" / "scan.json"
    digest = hashlib.sha256(preview.read_bytes()).hexdigest()
    assert job.main([*args, "--preview-sha256", "a" * 64]) == 2
    local.assert_not_called()
    confirmed = [*args, "--preview-sha256", digest]
    assert job.main(confirmed) == job.main(confirmed) == 0
    local.assert_called_once()
    replay.assert_called_once()
    job.scan.assert_not_called()
    body = local.call_args.kwargs["json"]["markdown"]["text"]
    for slot in ("09:35", "14:00", "20:15"):
        assert f"{slot} · 历史回放" in body
    assert "14:50" not in body and "盘中快照 · 未收盘" not in body
    assert body.count("突破日收盘价") == 1
    assert body.count("突破日成交额") == 1
    assert body.count("量能待核｜涨停状态待核") == 1
    assert (
        body.count("盘中突破大阴线最高价（待收盘确认）") == 2
        and body.count("收盘首次突破大阴线最高价") == 1
    )
    assert not (job.ROOT / "close").exists()


@pytest.mark.parametrize(
    "args",
    [
        ["--slot", "1400", "--non-tail", "--input-by", "USER"],
        ["--sample-date", DAY, "--non-tail", "--input-by", "codex_automation"],
        ["--sample-date", DAY, "--non-tail", "--all-models", "--input-by", "USER"],
    ],
)
def test_non_tail_manual_only(args, local):
    with pytest.raises(SystemExit):
        job.main(args)
    local.assert_not_called()


@pytest.mark.parametrize("slot", ["0935", "1400", "2015"])
def test_astra_only_after_live_screening_with_shared_delivery_guard(slot, monkeypatch, local):
    from utils.course_models import evaluate_first_wave

    private_marker = "only-local-0811-observation"
    job.course_0811.run.return_value = {"status": "partial", "path": private_marker}
    monkeypatch.setenv("TRADE_SLOT_KEY", slot)
    monkeypatch.setattr(job, "shanghai_now", lambda: clock(slot))
    monkeypatch.setattr(delivery, "shanghai_now", lambda: clock(slot))
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.invalid")
    live = slot != "2015"
    yin = {
        "status": "complete", "mode": "live" if live else "post",
        "params": {"first_close_only": True, "min_limit_times": 1, "max_limit_times": 3,
                   "min_body_pct": 3., "min_vol_ratio": 2., "min_break_pct": 5., "watch_days": 40},
        "new_entries": [], "pullback_dojis": [], "variants": [],
        "breakouts": [dict(STOCK, days_since_yin=1, first_close_confirmed=None if live else True,
                           breakout_path=[[-1, 99, 100, 80, 90], [0, 98, 106, 97, 103]],
                           yin_vol_ratio=2.3, yin_volume_metric="vol", prev_limit_times=1,
                           pct_chg=6.5, pct_chg_raw=6.5, prior_high_cross_count=0, breakout_margin_pct=3.)],
    }
    reports = {"yin-break": yin}
    parent = {"report": {"status": "complete"}, "content_sha256": "old"} if live else None
    if not live:
        days = [str(i) for i in range(141)]
        bars = [{"trade_date": d, "close": 10, "high": 10.1} for d in days]
        bars[-1].update(high=11, close=11)
        reports["macd-cyq"] = {
            "status": "complete", "model": "macd-cyq", "trade_date": DAY,
            "schema": "course-model-macd-cyq-v1", "params": job.PARENT_PARAMS,
            "summary": {"hit_count": 1},
            "hits": [dict(STOCK, board="20cm", industry="", is_one_word=False, first_time="", limit_times=1,
                          macd=evaluate_first_wave(bars, days), close=11., amount_billion=2.,
                          ma_strict_55=True, cyq={"profit_ratio_pct": 100, "concentration_70_pct": 10,
                                                "peak_diff_pct": 3, "single_peak_dense": True})],
        }
    monkeypatch.setattr(job, "scan", Mock(return_value=(reports, parent)))

    def respond(prompt, timeout, network):
        assert network["HTTPS_PROXY"] == "http://proxy.invalid"
        if "MACD" in prompt:
            raise RuntimeError("sensitive-upstream-text")
        return json.dumps({"verdict": "成立", "reason": "阳线首次越过整根阴线", "witness": -1})

    request = Mock(side_effect=respond)
    monkeypatch.setattr(job.shape_review, "request", request)
    args = ["--slot", slot, *ARGS[2:]]
    assert job.main(args) == (0 if live else 2)
    assert job.main(args) == 0
    assert request.call_count == (1 if live else 2)
    assert local.call_count == 1 and job.scan.call_count == 1
    assert job.course_0811.run.call_count == (0 if live else 1)
    assert private_marker not in str(request.call_args_list) + str(local.call_args_list)
    folder = job.ROOT / "runs" / DAY / slot
    batch = json.loads((folder / "scan.json").read_text())
    assert private_marker not in str(batch)
    assert batch["shape_reviews"]["yin-break"]["confirmed"] == 1
    assert "GPT-6.3 Astra" in batch["card"] and "sensitive-upstream-text" not in str(batch)
    if live:
        assert "候选成立" in batch["card"] and "待收盘" in batch["card"]
    else:
        assert batch["shape_reviews"]["macd-cyq"]["unchecked"] == 1
        assert "Astra 待核" in batch["card"]
        assert job.load_parent(DAY)["report"]["hits"][0]["ts_code"] == STOCK["ts_code"]
        assert batch["models"]["macd-cyq"] == "complete" and batch["status"] == "partial"


@pytest.mark.parametrize("slot,remaining,expected_budget", [
    ("0935", 100, 45), ("1400", 27, 7), ("2015", 160, 120), ("2015", 8, 0),
])
def test_slow_shape_review_does_not_postpone_other_collection_slots(
    monkeypatch, local, slot, remaining, expected_budget,
):
    from threading import Event

    started = Event()
    monkeypatch.setenv("TRADE_SLOT_KEY", slot)
    now = clock(slot)
    expiry = now.replace(second=0) + timedelta(minutes=30 if slot == "2015" else 5)
    monkeypatch.setattr(job, "shanghai_now", lambda: now)
    monkeypatch.setattr(delivery, "shanghai_now", lambda: now)
    observations = []

    def scan(*_):
        nonlocal now
        now = expiry - timedelta(seconds=remaining)
        parent = {"report": {"status": "complete"}, "content_sha256": "orig"}
        return {}, parent if slot != "2015" else None

    def observe(*_, **kw):
        kw["before_review"]()
        observations.append((now, job.course_0811.run.call_count))
        started.set()
        return {"status": "complete"}

    def slow_review(_, *, budget, network):
        nonlocal now
        assert budget == expected_budget
        assert started.wait(1), "独立采集不能等新增模型返回"
        now += timedelta(seconds=budget)

    job.course_0823.run.side_effect = observe
    monkeypatch.setattr(job, "scan", scan)
    monkeypatch.setattr(job.shape_review, "review_batch", slow_review)
    assert job.main(["--slot", slot, *ARGS[2:]]) == 0
    assert observations == [(expiry - timedelta(seconds=remaining), int(slot == "2015"))]
    assert now < expiry
    local.assert_called_once()
