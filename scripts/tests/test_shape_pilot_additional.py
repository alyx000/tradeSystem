"""增补三组的原榜、收盘确认、匿名复核及本地证据。"""

import hashlib
import json
from datetime import date, timedelta
from unittest.mock import Mock

import pandas as pd
import pytest
from services.shape_pilot import additional as a
from services.shape_pilot import evidence, pilot, report, review, sources

DATES = [(date(2026, 12, 11) - timedelta(days=i)).isoformat() for i in reversed(range(60))]
DAY, PREV = DATES[-1], DATES[-2]
CODE = "600001.SH"


def bars():
    return [
        {
            "ts_code": CODE,
            "trade_date": d,
            "open": 10,
            "high": 10.5,
            "low": 9,
            "close": 10,
            "pct_chg": 0.0,
            "adj_factor": 1,
            "amount": 100,
            "vol": 25,
        }
        for d in DATES
    ]


def write(root, filename, text):
    path = root / filename
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text if isinstance(text, str) else json.dumps(text))


def string_file(root, count=1):
    body = f"""# 串阳首阴股票池 · {DAY}  [判断]

## 今日结果
- 主线来源：LLM融合判断；置信度：0.72
- 命中数量：{count}

## 主线判断证据
- 私有观点

## 首阴确认池（只列已出现第一根阴线）[判断]
| 代码 | 名称 | 申万二级 | 连阳数 | 最大阳线 | 串阳累计 | 今日涨跌 | 今日额/前5最大 | 今日额/昨日 | 串阳区间 |
| --- | --- | --- | ---: | ---: | ---: | ---: | ---: | --- |
| 600001 | 私有名称 | 私有板块 | 5 | +1.00% | +1.00% | -0.99% | 1.20x | 1.20x | {DATES[-6]}~{PREV} |

## 过滤与数据提示
- 过滤计数：bar_missing:2"""
    write(root, f"string-yang/{DAY}.md", body)
    return body


def string_signal(root):
    string_file(root)
    group = a.strings(root, DATES)
    assert group["status"] == "partial"
    row = group["rows"][0]
    seq = bars()
    for b in seq[-6:-1]:
        b.update(close=10.1, pct_chg=1.0)
    seq[-1].update(open=10.2, pct_chg=-0.99, amount=120)
    return row, seq


def test_string_yang_confirmed_empty_failed_and_count_mismatch(tmp_path):
    row, seq = string_signal(tmp_path)
    assert row["code"] == CODE
    sources.attach(row, seq, DATES)
    seq[-1]["amount"] = 115
    with pytest.raises(ValueError):
        sources.attach(row, seq, DATES)
    body = string_file(tmp_path, 0)
    with pytest.raises(ValueError):
        a.strings(tmp_path, DATES)
    clean = body[: body.index("| 代码")] + "今日无命中。\n\n## 过滤与数据提示\n- 过滤计数：today_not_yin:2"
    write(tmp_path, f"string-yang/{DAY}.md", clean)
    assert a.strings(tmp_path, DATES)["status"] == "complete"
    for broken in (clean.replace(DAY, PREV), clean.replace("今日无命中。", "未完成扫描"), clean + clean):
        write(tmp_path, f"string-yang/{DAY}.md", broken)
        with pytest.raises(ValueError):
            a.strings(tmp_path, DATES)


def board_signal(root, monkeypatch, repeat=True, stamp=None, actor="launchd", wrong=False, close="10.00"):
    chain = " → ".join(DATES[-4:])
    text = (
        f"## 候选清单（按PK排名；加权分仅供参考）\n| 代码 | 名称 | 连板 | 断板日涨幅 | 收盘 |\n"
        f"| --- | --- | --- | --- | --- |\n| 600001 | 私有名称 | 1 | -1.20% | {close} |\n"
        f"## 脚注二：数据完整性\n- 反包后再断板分支：complete；日期链：{chain}"
    )
    digest = hashlib.sha256(text.encode()).hexdigest()
    write(
        root,
        f"board-break/published/{DAY}.json",
        {
            "date": DAY,
            "input_by": actor,
            "created_at": stamp or DAY + "T21:20:00+08:00",
            "text": text,
            "sha256": "0" * 64 if wrong else digest,
        },
    )
    item = {
        "code": "600001",
        "name": "私有名称",
        "change": "-1.20%",
        "height": "1" if repeat else "2",
        "branch": "反包后再断板（前段2板）" if repeat else "连续板断板",
        "pk_rank": 8,
    }
    parsed = {"prev_date": PREV, "state": "v1", "status": "partial", "digest": digest, "rows": [item]}
    monkeypatch.setattr(a.rank_feedback, "_parse", lambda: lambda text, day: parsed)
    seq = bars()
    seq[-1]["pct_chg"] = -1.2
    return a.breaks(root, DATES)["rows"][0], seq


@pytest.mark.parametrize(
    "kwargs",
    [
        {"wrong": True},
        {"actor": "USER"},
        {"stamp": DAY + "T14:51:00+08:00"},
        {"stamp": PREV + "T22:00:00+08:00"},
    ],
)
def test_original_board_freeze_required(tmp_path, monkeypatch, kwargs):
    with pytest.raises(ValueError):
        board_signal(tmp_path, monkeypatch, **kwargs)


def test_board_cannot_accept_same_change_but_wrong_close(tmp_path, monkeypatch):
    row, seq = board_signal(tmp_path, monkeypatch, close="99.00")
    monkeypatch.setattr(
        a.pk_context, "board_path", lambda *args: {"status": "complete", "denominator_status": "verified"}
    )
    monkeypatch.setattr(a, "not_limit", lambda *args: True)
    with pytest.raises(ValueError):
        sources.attach(row, seq, DATES, object())


@pytest.mark.parametrize("repeat", [False, True])
def test_board_paths_validate_both_breaks_and_only_verified_streaks(tmp_path, monkeypatch, repeat):
    row, seq = board_signal(tmp_path, monkeypatch, repeat)
    verify = Mock(return_value={"status": "complete", "denominator_status": "verified"})
    monkeypatch.setattr(a.pk_context, "board_path", verify)
    monkeypatch.setattr(a, "not_limit", lambda *args: True)
    sources.attach(row, seq, DATES, object())
    assert verify.call_args.args[1]["limit_times"] == (1 if repeat else 2)
    assert "pk_rank" not in row
    if repeat:
        seq[-3]["pct_chg"] = 6.01
        with pytest.raises(ValueError):
            sources.attach(row, seq, DATES, object())
        seq[-3]["pct_chg"] = 0
    verify.return_value = {"status": "partial", "denominator_status": "missing"}
    with pytest.raises(ValueError):
        sources.attach(row, seq, DATES, object())


def snapshot(root, d, hit=False, **changes):
    row = {
        "code": "600001",
        "ts_code": CODE,
        "name": "私有名称",
        "quote_time": "14:50:12",
        "ma4_prev": 9.75,
        "ma4_today": 9.85,
        "pct_chg": 4.0,
        "today_amount": 120,
        "amount_mas": {"5": 104, "13": 101.53846153846},
    }
    item = {
        "date": d,
        "status": "ok",
        "snapshot_at": d + "T14:50:05+08:00",
        "data_scope": "intraday_snapshot",
        "windows": [5, 13],
        "candidates": [row] if hit else [],
        "source_errors": [],
        "leader_lookback_days": 60,
        "realtime_requested_count": 4,
        "realtime_valid_count": 4,
        "leader_universe_count": 4,
        "leader_unresolved_count": 0,
        "scanned_count": 4,
        "matched_count": int(hit),
        "insufficient_count": 0,
        "truncated": False,
    }
    item.update(changes)
    write(root, f"ma-breakout/{d}.json", item)
    return item


def pullback_signal(root, age=2):
    for i in (1, 2, 3):
        snapshot(root, DATES[-1 - i], i == age)
    seq = bars()
    idx = len(seq) - 1 - age
    for j, close in enumerate((11.4, 11.2, 10, 10, 9, 10, 10.6), idx - 6):
        seq[j].update(close=close, high=12)
    seq[idx].update(amount=140, pct_chg=6.0, pre_close=10)
    for bar in seq[idx + 1 : -1]:
        bar.update(low=10.9, open=11, close=11, high=12)
    return a.pullbacks(root, DATES)["rows"][0], seq


@pytest.mark.parametrize("age", [1, 2, 3])
def test_ma_only_first_touch_after_confirmed_close(tmp_path, age):
    row, seq = pullback_signal(tmp_path, age)
    assert row["anchor"] == DATES[-1 - age]
    sources.attach(row, seq, DATES)
    assert row["ma4"] == sum(x["close"] for x in seq[-4:]) / 4
    seq[-1 - age]["close"] = 9.5
    reject, _ = pullback_signal(tmp_path, age)
    sources.attach(reject, seq, DATES)
    assert reject["_exclude"] == "unconfirmed_close"
    if age > 1:
        repeat, seq = pullback_signal(tmp_path, age)
        seq[-2]["low"] = 9
        sources.attach(repeat, seq, DATES)
        assert repeat["_exclude"] == "earlier_touch"


def test_ma_missing_anchor_stale_snapshot_and_last_signal_wins(tmp_path):
    pullback_signal(tmp_path, 3)
    item = snapshot(tmp_path, PREV, True)
    assert [x["anchor"] for x in a.pullbacks(tmp_path, DATES)["rows"]] == [PREV]
    for change in (
        {"date": DAY},
        {"status": "source_failed"},
        {"snapshot_at": PREV + "T22:50:00+08:00"},
        {"windows": [5, 10]},
        {"matched_count": 2},
        {"data_scope": "closing"},
    ):
        snapshot(tmp_path, PREV, True, **change)
        with pytest.raises(ValueError):
            a.pullbacks(tmp_path, DATES)
    item["candidates"][0]["quote_time"] = "14:20:00"
    write(tmp_path, f"ma-breakout/{PREV}.json", item)
    with pytest.raises(ValueError):
        a.pullbacks(tmp_path, DATES)
    with pytest.raises(FileNotFoundError):
        a.pullbacks(tmp_path / "other", DATES)


@pytest.mark.parametrize("age", [1, 2])
def test_exact_ma_touch_is_inclusive_even_when_mean_rounds_down(tmp_path, age):
    row, seq = pullback_signal(tmp_path, age)
    seq[-1 - age].update(close=10.4)
    seq[-age].update(low=9.88, open=10.1, close=10.12, high=10.5)
    sources.attach(row, seq, DATES)
    if age == 2:
        assert row["_exclude"] == "earlier_touch"
    else:
        assert row["ma4"] == pytest.approx(9.88)
        row["ma4"] = 10.120000000000001
        assert not review.consistent(row, "收盘未能收回均线")


@pytest.mark.parametrize(
    "field,value", [("ma4_today", 10.0), ("ma4_prev", 9.7), ("today_amount", 180), ("pct_chg", 3)]
)
def test_ma_snapshot_must_match_quotes(tmp_path, field, value):
    row, seq = pullback_signal(tmp_path)
    row["_snapshot"][field] = value
    with pytest.raises(ValueError):
        sources.attach(row, seq, DATES)


def test_filter_counts_are_not_missing_or_paid(tmp_path, monkeypatch):
    _row, seq = pullback_signal(tmp_path)
    seq[-1].update(open=11, close=11, low=10.9, high=12)
    monkeypatch.setattr(sources, "ranges", lambda *a: sources.group(["complete"], [], ["a"]))
    monkeypatch.setattr(sources, "quote_groups", lambda *a: {CODE: seq})
    batch = sources.collect(tmp_path, DATES)
    assert batch["sources"]["ma_pullback"]["filtered"] == {"no_touch": 1}
    assert batch["sources"]["ma_pullback"]["selected"] == 0 and not batch["rows"]
    assert not pilot.prepare_batch(batch, "scheduled")[1]
    seq[-1]["amount"] = float("nan")
    batch = sources.collect(tmp_path, DATES)
    assert batch["sources"]["ma_pullback"]["status"] == "partial"
    assert batch["rows"][0]["status"] == "missing_data"
    assert not pilot.prepare_batch(batch, "scheduled")[1]


@pytest.mark.parametrize(
    "issue", ["unrelated_baseline", "wrong_date", "failed", "tampered_quote", "bad_receipt"]
)
def test_new_candidates_only_use_verified_same_day_quotes_when_range_diff_unavailable(tmp_path, issue):
    _, seq = pullback_signal(tmp_path)
    folder = tmp_path / "tgb-wide-range" / "runs" / DAY
    folder.mkdir(parents=True)
    market = PREV if issue == "wrong_date" else DAY
    status = "source_failed" if issue == "failed" else "partial"
    receipt = folder / "verification.txt"
    receipt.write_text(
        f"run_date={DAY}\nmarket_date={market}\nstatus={status}\ncomparison_baseline_market={PREV}\n"
    )
    path = folder / "daily.pkl"
    pd.DataFrame(seq).to_pickle(path)
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    (folder / "SHA256SUMS").write_text(
        f"{digest}  daily.pkl\n{hashlib.sha256(receipt.read_bytes()).hexdigest()}  verification.txt\n"
    )
    if issue == "tampered_quote":
        path.write_bytes(path.read_bytes() + b"tampered")
    if issue == "bad_receipt":
        receipt.write_text(receipt.read_text() + "\n")
    result = sources.collect(tmp_path, DATES)
    assert result["sources"]["range"]["status"] not in sources.VALID
    if issue == "unrelated_baseline":
        assert result["rows"][0]["quote_sha256"] == digest
        assert result["rows"][0]["quote_source"] == "range_daily"
        assert len(pilot.prepare_batch(result, "scheduled")[1]) == 1
    else:
        assert result["rows"][0]["status"] == "missing_data"
        assert not pilot.prepare_batch(result, "scheduled")[1]


@pytest.mark.parametrize("kind", ["string_yang", "board_break", "ma_pullback"])
def test_new_blind_prompts_witnesses_and_local_pages(tmp_path, monkeypatch, kind):
    if kind == "string_yang":
        row, seq = string_signal(tmp_path)
    elif kind == "ma_pullback":
        row, seq = pullback_signal(tmp_path)
    else:
        row, seq = board_signal(tmp_path, monkeypatch)
        monkeypatch.setattr(
            a.pk_context,
            "board_path",
            lambda *args: {"status": "complete", "denominator_status": "verified"},
        )
        monkeypatch.setattr(a, "not_limit", lambda *args: True)
    sources.attach(row, seq, DATES, object())
    prompt, expected = review.prepare(row)
    assert all(s not in prompt for s in ("私有", "600001", "2026-", "pk_rank", "14:50"))
    assert all(len(x) == 7 and all(type(n) is int for n in x) for x in json.loads(prompt.splitlines()[-1]))
    choice = {"verdict": "存疑", "reason": review.REASONS[kind]["存疑"][0], "witness": expected}
    with pytest.raises(ValueError):
        review.parse(row, json.dumps(dict(choice, witness=expected - 1)), expected)
    row.update(review.parse(row, json.dumps(choice), expected))
    page = evidence.page(row, row["_bars"], "sample")
    assert sources.LABELS[kind] in page and evidence.PROOFS[kind] in page
    assert "私有名称" in report._html_row(row)


def test_board_without_dates_cannot_be_substituted_by_later_pk(tmp_path, monkeypatch):
    row, seq = board_signal(tmp_path, monkeypatch)
    chain = [*DATES[:-4], DATES[-5], *DATES[-3:]]
    partial = a.breaks(tmp_path, chain)
    assert partial["status"] == "partial" and partial["unknown"] == 1 and not partial["rows"]
    monkeypatch.setattr(
        a.pk_context, "board_path", lambda *args: {"status": "complete", "denominator_status": "verified"}
    )
    monkeypatch.setattr(a, "not_limit", lambda *args: True)
    monkeypatch.setattr(sources, "load_suspensions", lambda conn, d: {CODE: {"date": d}})
    sources.attach(row, seq[1:], DATES, object())
    assert row["suspensions"] == [{"date": DATES[0]}] and row["_bars"][0]["offset"] == -58
    with pytest.raises(ValueError):
        sources.attach(row, seq[:-4] + seq[-3:], DATES, object())


def test_break_limit_lists_must_prove_absence():
    up = {"_source": "tushare:limit_list_d", "count": 0, "stocks": []}
    down = {
        "status": "complete",
        "count": 1,
        "_source": "tushare:daily+stk_limit",
        "trade_date": DAY,
        "stocks": [{"code": "600001"}],
    }

    def load(day):
        return {"limit_down": down, "limit_up": up}

    assert not a.not_limit(load, DAY, "600001")
    assert a.not_limit(load, DAY, "000001")
    with pytest.raises(ValueError):
        a.not_limit(load, PREV, "000001")
    for invalid in (
        {"status": "partial"},
        {"success": False},
        {"error": "failed"},
        {"errors": ["bad"]},
        {"_error": "bad"},
        {"count": True},
        {"count": 0},
        {"trade_date": None},
    ):
        with pytest.raises(ValueError):
            a.not_limit(
                lambda d, patch=invalid: {"limit_up": up, "limit_down": dict(down, **patch)}, DAY, "000001"
            )
    del up["count"]
    with pytest.raises(ValueError):
        a.not_limit(load, DAY, "000001")


def test_reject_clear_contradictions_and_stale_rebuild(tmp_path):
    row, seq = pullback_signal(tmp_path)
    sources.attach(row, seq, DATES)
    row.update(quote_source="range", quote_sha256="original")
    prompt, expected = review.prepare(row)
    assert row["ma4"] > row["_bars"][-1]["close"]
    assert not any(review.consistent(row, x) for x in review.REASONS["ma_pullback"]["成立"])
    saved_row = dict(
        row,
        input_sha256=hashlib.sha256(prompt.encode()).hexdigest(),
        status="complete",
        witness=expected,
        witness_date=DAY,
        verdict="存疑",
        reason="回踩承接尚不清晰",
    )
    saved = {
        "date": DAY,
        "mode": "sample",
        "rows": [saved_row],
        "sources": {"ma_pullback": {"sha256": ["stable"]}},
    }
    (tmp_path / "sample" / DAY).mkdir(parents=True)
    current = dict(saved, rows=[row])
    assert evidence.write_pages(tmp_path, saved, current) == 1
    assert "紫线" in (tmp_path / evidence.link(saved, saved_row)).read_text()
    row.update(quote_sha256="changed")
    assert evidence.write_pages(tmp_path, saved, current) == 0
