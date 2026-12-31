import csv
import hashlib
import io
import json
import math
import sys
import textwrap

import pandas as pd
import pytest

from tools import tgb_wide_range_notify as notify
from tools import tgb_wide_range_prepare as prepare


def csv_bytes(columns, rows):
    stream = io.StringIO(newline="")
    writer = csv.writer(stream)
    writer.writerow(columns)
    writer.writerows(rows)
    return stream.getvalue().encode()


def seal(run, *, rows=None, daily=None, candidate_fields=(), attachments=None, **receipt):
    run.mkdir(parents=True, exist_ok=True)
    if rows is not None:
        receipt["candidates"] = len(rows)
    artifacts = {
        "report.md": "测试归档\n".encode(),
        "verification.txt": "".join(f"{key}={value}\n" for key, value in receipt.items()).encode(),
    }
    if rows is not None:
        artifacts["candidates.csv"] = csv_bytes(
            ["code", "name", "close_qfq", "ma30_qfq", "ma30_pass", *candidate_fields], rows,
        )
    artifacts.update(attachments or {})
    if daily is not None:
        buffer = io.BytesIO()
        daily.to_pickle(buffer)
        artifacts["daily.pkl"] = buffer.getvalue()
    for name, content in artifacts.items():
        (run / name).write_bytes(content)
    (run / "SHA256SUMS").write_text("".join(
        f"{hashlib.sha256(content).hexdigest()}  {name}\n" for name, content in artifacts.items()
    ))


def test_prepare_changes_match_and_finalization_reasons():
    collector = textwrap.dedent('''
        import math
        screened, result, reason = [], [], {'calculated':0}
        for g, amp in scenarios:
         ok=amp>=10
         screened.append(dict(match=ok))
         reason['calculated']+=1
         if not ok:continue
         result.append(dict(code='candidate'))
        x=pd.DataFrame(result) if result else pd.DataFrame(columns=['code','name','amp5'])
    ''')
    patched = prepare.collection_script(collector)
    assert patched == prepare.collection_script(patched)
    finalizer = prepare.finalization_script(
        "def why(z):\n reasons=[]\n return '；'.join(reasons)\np=r/'report.md';pass\n"
    )
    assert finalizer == prepare.finalization_script(finalizer)
    reason = {}
    exec(finalizer[:finalizer.index("\nma30_only")], {"pd": pd}, reason)
    for close, amp, expected in [(9, 12, False), (10, 12, True), (11, 12, True), (11, 8, False),
                                 (math.inf, 12, False)]:
        g = pd.DataFrame({"close": [10] * 29 + [close]})
        namespace = {"scenarios": [(g, amp)], "pd": pd}
        exec(compile(patched, "collect.py", "exec"), namespace)
        row = namespace["screened"][0]
        assert row["match"] is expected
        assert len(namespace["x"]) == int(expected)
        if close == 9:
            assert reason["why"](type("Result", (), row)) == "收盘低于30日均线"


def test_prepare_does_not_edit_a_started_run(tmp_path, monkeypatch):
    monkeypatch.setattr(prepare, "RUNS", tmp_path)
    monkeypatch.setattr(sys, "argv", ["prepare", "--run-date", "2026-11-16", "--input-by", "test"])
    run = tmp_path / "2026-11-16"
    run.mkdir()
    (run / "collect.log").touch()
    collector = run / "collect.py"
    collector.write_text("unchanged\n")
    with pytest.raises(SystemExit):
        prepare.main()
    assert collector.read_text() == "unchanged\n"


def test_missing_coverage_notice_only_uses_validated_counts_and_code(tmp_path):
    run = tmp_path / "2026-12-31"
    receipt = dict(run_date=run.name, market_date_target=run.name, status="source_failed",
                   failed_interface="get_adj_factor", error="missing_factor_for_quoted_security",
                   market_rows=5580, matched_rows=5579, missing_code="920316.BJ")
    seal(run, **receipt)
    event, _, body = notify.plan(run, run.name)
    assert event == ["source_failed", run.name]
    assert "5579/5580" in body and "920316.BJ" in body and "未计算" in body
    for overrides in (dict(missing_code="untrusted text"), dict(matched_rows="5581"),
                      dict(market_rows="wrong"), dict(error="another failure")):
        seal(run, **(receipt | overrides))
        _, _, message = notify.plan(run, run.name)
        assert "untrusted" not in message and "920316.BJ" not in message and "复权因子" in message


def test_listing_gap_does_not_change_the_delta_or_make_a_silent_day_eligible(tmp_path, monkeypatch):
    monkeypatch.setattr(notify, "REPORTS", tmp_path)
    monkeypatch.setattr(notify, "read_industries", lambda *a, **kw: ({}, "archive", "", "", ""))
    prev, day, code = "2026-12-30", "2026-12-31", "920316.BJ"
    old, run = tmp_path / "runs" / prev, tmp_path / "runs" / day
    seal(old, rows=[], run_date=prev, market_date=prev, status="partial", screen_rules="ma30_v1")
    fname = f"listing-gaps-{day}.csv"
    data = csv_bytes(["ts_code", "trade_date", "list_date", "status", "factor_status", "reference_status"],
                     [[code, day, day, "sample_insufficient", "missing", "empty"]])
    fields = dict(run_date=day, market_date=day, status="partial", screen_rules="ma30_v1",
                  candidates_removed=0, comparison_baseline_run=prev, comparison_baseline_market=prev,
                  market_rows=5580, matched_rows=5579, factor_coverage="partial", ipo_factor_gap_codes=code,
                  attachments={fname: data})
    seal(run, rows=[], candidates_added=0, **fields)
    assert notify.plan(run, day, require_ma30=True) is None
    assert "5579/5580" in notify.plan(run, day, report=True)
    seal(run, rows=[("000001.SZ", "示例", 10, 10, True)], candidates_added=1, **fields)
    event, _, body = notify.plan(run, day, require_ma30=True)
    assert event == ["delta", day, ["000001.SZ"], []]
    assert "5579/5580" in body and code in body and "样本不足" in body
    retry = run / "retry-203009"
    seal(retry, rows=[], candidates_added=0, **fields)
    eve = tmp_path / "runs" / "2027-01-03"
    reuse = dict(run_date=eve.name, market_date=day, screen_rules="ma30_v1", status="partial",
                 rows=[], candidates_removed=0, candidates_added=0, archive_reused="true",
                 comparison_baseline_run=day, comparison_baseline_market=day,
                 comparison_baseline_archive=f"{day}/{retry.name}")
    seal(eve, **reuse)
    assert notify.plan(eve, eve.name) is None
    body = notify.plan(eve, eve.name, report=True)
    assert "5579/5580" in body and f"../{day}/{retry.name}/{fname}" in body
    seal(eve, **reuse, matched_rows=5580)
    with pytest.raises(ValueError, match="首日新股覆盖"):
        notify.plan(eve, eve.name)
    seal(eve, **reuse)
    (retry / fname).write_text("bad")
    with pytest.raises(ValueError, match="归档校验"):
        notify.plan(eve, eve.name)
    (run / fname).write_text("bad")
    with pytest.raises(ValueError, match="归档校验"):
        notify.plan(run, day, require_ma30=True)
    for change in (dict(status="complete"), dict(matched_rows=5580), dict(ipo_factor_gap_codes="x")):
        seal(run, rows=[], candidates_added=0, **(fields | change))
        with pytest.raises(ValueError, match="首日新股"):
            notify.plan(run, day, require_ma30=True)


def test_full_notification_ma30_and_silent_branches(tmp_path, monkeypatch):
    monkeypatch.setattr(notify, "REPORTS", tmp_path)
    monkeypatch.setattr(notify, "read_industries", lambda day, allow_live: (
        {"000001.SZ": {"sw_l2": "行业甲"}, "000003.SZ": {"sw_l2": "行业丙"}}, "archive", day, "hash", "archived",
    ))
    previous, day = "2026-11-13", "2026-11-16"
    old = tmp_path / "runs" / previous
    run = tmp_path / "runs" / day
    retained = ("000001.SZ", "保留甲", 10, 10, True)
    new = ("000002.SZ", "新增乙", 11, 10, True)
    gone = ("000003.SZ", "退出丙", 11, 10, True)
    seal(old, rows=[retained, gone], run_date=previous, market_date=previous, status="partial",
         screen_rules="ma30_v1")
    fields = dict(run_date=day, market_date=day, status="partial", screen_rules="ma30_v1",
                  candidates_added=1, candidates_removed=1, comparison_baseline_run=previous,
                  comparison_baseline_market=previous)
    seal(run, rows=[retained, new], **fields)
    event, _, body = notify.plan(run, day, require_ma30=True)
    assert event == ["delta", day, [new[0]], [gone[0]]]
    assert "保留甲（000001.SZ｜行业甲）" in body and "新增乙（000002.SZ｜板块待核验） **新增**" in body
    assert "退出丙（000003.SZ｜行业丙）" in body and "30日均线" in body
    bumped = "2026-11-17"
    future = tmp_path / "runs" / bumped
    seal(future, rows=[retained, new], run_date=bumped, market_date=bumped, status="partial",
         screen_rules="ma30_v1", candidates_added=0, candidates_removed=0,
         comparison_baseline_run=day, comparison_baseline_market=day)
    assert notify.plan(future, bumped, require_ma30=True) is None
    seal(future, run_date=bumped, status="skipped")
    assert notify.plan(future, bumped, require_ma30=True) is None
    seal(future, run_date=bumped, status="source_failed", failed_interface="get_adj_factor")
    assert "复权因子" in notify.plan(future, bumped, require_ma30=True)[2]
    (run / "candidates.csv").write_text("tampered\n")
    with pytest.raises(ValueError, match="归档校验"):
        notify.plan(run, day, require_ma30=True)
    seal(run, rows=[retained, (new[0], new[1], 9, 10, True)], **fields)
    with pytest.raises(ValueError, match="MA30"):
        notify.plan(run, day, require_ma30=True)
    seal(run, rows=[retained, new], **{**fields, "market_date": bumped})
    with pytest.raises(ValueError, match="基线"):
        notify.plan(run, day, require_ma30=True)
    seal(run, rows=[retained, new], **{**fields, "market_date": "2026-11-12"})
    with pytest.raises(ValueError, match="基线"):
        notify.plan(run, day, require_ma30=True)


def test_multipart_delivery_preserves_every_stock_and_deduplicates(tmp_path, monkeypatch):
    monkeypatch.setattr(notify, "REPORTS", tmp_path)
    attempts = []

    class Pusher:
        def initialize(self):
            return True

        def send_markdown(self, title, content):
            attempts.append((title, content))
            return True

    monkeypatch.setattr(notify, "configured_pusher", Pusher)
    body = "".join(f"- 股票编号 {index}｜行业甲\n" for index in range(1000))
    request = (["delta", "test"], "测试摘要", body, "2026-11-16", "test")
    receipt = notify.deliver(*request)
    assert receipt["status"] == "sent" and len(attempts) > 1
    assert "".join(content for _, content in attempts) == body
    with open(receipt["receipt"]) as f:
        assert json.load(f)["confirmed_parts"] == list(range(1, len(attempts) + 1))
    assert notify.deliver(*request)["status"] == "already_sent"


@pytest.mark.parametrize("change", ["delta", "only_rule", "bad_archive"])
def test_ma30_transition_compares_with_rescreened_baseline(tmp_path, monkeypatch, change):
    previous, day = "2026-11-16", "2026-11-17"
    old, run = (tmp_path / "runs" / date for date in (previous, day))
    retained = ("000001.SZ", "保留甲", 10, 10, True)
    rule_only = ("000002.SZ", "规则变更过滤乙", 11, 10, True)
    exiting = ("000003.SZ", "退出丙", 11, 10, True)
    entering = ("000004.SZ", "新增丁", 11, 10, True)
    dates = pd.bdate_range(end=previous, periods=30).strftime("%Y-%m-%d")
    daily = pd.DataFrame([
        {"ts_code": code, "trade_date": date, "close": close, "adj_factor": factor}
        for code, last_close in [(retained[0], 10), (rule_only[0], 8), (exiting[0], 11)]
        for date, close, factor in zip(dates, [5] * 29 + [last_close], [2] * 29 + [1])
    ])
    seal(old, rows=[retained, rule_only, exiting], daily=daily, run_date=previous,
         market_date=previous, status="partial")
    if change == "bad_archive":
        (old / "daily.pkl").write_bytes(b"corrupted")

    actual_delta = change == "delta"
    seal(run, rows=[retained, entering if actual_delta else exiting], run_date=day, market_date=day,
         status="partial", screen_rules="ma30_v1", candidates_added=int(actual_delta),
         candidates_removed=1 + int(actual_delta), comparison_baseline_run=previous,
         comparison_baseline_market=previous)
    monkeypatch.setattr(notify, "REPORTS", tmp_path)

    def read_industries(day, *, allow_live):
        assert actual_delta and not allow_live
        return ({exiting[0]: {"sw_l2": "行业丙"}, entering[0]: {"sw_l2": "行业丁"}},
                "archive", day, "hash", "archived")

    monkeypatch.setattr(notify, "read_industries", read_industries)
    prior_events = []
    if change == "bad_archive":
        with pytest.raises(ValueError, match="归档校验"):
            notify.plan(run, day, require_ma30=True, previous_policy_events=prior_events)
        return
    payload = notify.plan(run, day, require_ma30=True, previous_policy_events=prior_events)
    if change == "only_rule":
        assert payload is None
        return

    event, _, body = payload
    assert event == ["delta", day, [entering[0]], [exiting[0]]]
    assert "上次 2 只，本次 2 只，新增 1 只，退出 1 只" in body
    assert "退出丙（000003.SZ｜行业丙）" in body
    assert "新增丁（000004.SZ｜行业丁） **新增**" in body
    assert rule_only[0] not in body
    old_event = ["delta", day, [entering[0]], [rule_only[0], exiting[0]]]
    assert prior_events == [old_event]
    archive = tmp_path / "dingtalk"
    archive.mkdir()
    old_hash = hashlib.sha256(json.dumps(old_event).encode()).hexdigest()
    receipt = archive / f"{old_hash}.json"
    saved = json.dumps({"status": "sent"})
    receipt.write_text(saved)
    monkeypatch.setattr(notify, "configured_pusher", lambda: pytest.fail("attempted a duplicate push"))
    assert notify.deliver(*payload, day, "test", previous_policy_events=prior_events) == {
        "status": "already_sent", "receipt": str(receipt),
    }
    assert receipt.read_text() == saved


def test_retry_baseline_uses_the_sealed_archive_and_keeps_failure(tmp_path, monkeypatch):
    monkeypatch.setattr(notify, "REPORTS", tmp_path)
    old, day = "2026-11-18", "2026-11-19"
    failed, run = (tmp_path / "runs" / date for date in (old, day))
    seal(failed, run_date=old, status="source_failed", market_date_target=old)
    original = (failed / "verification.txt").read_bytes()
    before = [(str(i), f"原候选{i}", 11, 10, True) for i in range(14)]
    after = before[:2] + [(str(i), f"新候选{i}", 11, 10, True) for i in range(14, 24)]
    retry = failed / "retry-230739"
    seal(retry, rows=before, run_date=old, market_date=old, status="partial", screen_rules="ma30_v1")
    fields = dict(run_date=day, market_date=day, status="partial", screen_rules="ma30_v1",
                  candidates_added=10, candidates_removed=12, comparison_baseline_run=old,
                  comparison_baseline_market=old, comparison_baseline_archive=f"{old}/retry-230739")
    seal(run, rows=after, **fields)
    event, _, body = notify.plan(run, day, require_ma30=True)
    assert event == ["delta", day, sorted(r[0] for r in after[2:]), sorted(r[0] for r in before[2:])]
    assert "上次 14 只，本次 12 只，新增 10 只，退出 12 只" in body
    assert "保留 2 只" in body and (failed / "verification.txt").read_bytes() == original

    (failed / "outside").symlink_to(run, target_is_directory=True)
    for wrong in (f"{old}/outside", f"{old}/../{day}", str(retry), day, old):
        seal(run, rows=after, **{**fields, "comparison_baseline_archive": wrong})
        with pytest.raises(ValueError, match="基线"):
            notify.plan(run, day)
    seal(run, rows=after, **{**fields, "comparison_baseline_market": "2026-11-17"})
    with pytest.raises(ValueError, match="基线"):
        notify.plan(run, day)
    seal(run, rows=after, **fields)
    (retry / "candidates.csv").write_text("corrupt\n")
    with pytest.raises(ValueError, match="归档校验"):
        notify.plan(run, day)


def test_summary_explains_changes_and_reentry_without_filtering_candidates(tmp_path, monkeypatch):
    monkeypatch.setattr(notify, "REPORTS", tmp_path)
    first, middle, previous, day = "2026-11-20", "2026-11-22", "2026-11-26", "2026-11-27"
    runs = tmp_path / "runs"
    rules = dict(status="partial", screen_rules="ma30_v1")
    back = ("A", "重新入选甲", 12, 10, True)
    held = ("B", "保留乙", 12, 10, True)
    fresh = ("C", "新增丙", 12, 10, True)
    out = ("D", "退出丁", 12, 10, True)
    suspended = ("E", "停牌戊", 12, 10, True)
    seal(runs / first, rows=[back, held], run_date=first, market_date=first, **rules)
    seal(runs / middle, rows=[back, held], run_date=middle, market_date=first,
         comparison_baseline_run=first, comparison_baseline_market=first, **rules)
    columns = ["code", "match", "drift", "ma30_pass", "exclusion_reason"]
    seal(runs / previous, rows=[held, out, suspended], run_date=previous, market_date=previous,
         comparison_baseline_run=middle, comparison_baseline_market=first, **rules, attachments={
             "full-screen.csv": csv_bytes(columns, [["A", False, 0, False, "收盘低于30日均线；修复不足2次"],
                                                    ["C", False, -23, True, "20日涨跌超出±20%"]]),
         })
    seal(runs / day, rows=[(*back, first, False, "4.0"), (*held, previous, True, 2),
                           (*fresh, previous, False, 1)], candidate_fields=["onset", "left_censored", "post_rebounds"],
         run_date=day, market_date=day, comparison_baseline_run=previous, comparison_baseline_market=previous,
         candidates_added=2, candidates_removed=2, **rules, attachments={
             "full-screen.csv": csv_bytes(columns, [["D", False, 25, True, "20日涨跌超出±20%"]]),
             "exits.csv": csv_bytes(["code", "reason"], [["D", "20日涨跌超出±20%"],
                                                         ["E", "suspend_d_reported_no_daily_quote"]]),
         })
    event, _, body = notify.plan(runs / day, day, require_ma30=True)
    assert event == ["delta", day, ["A", "C"], ["D", "E"]]
    lines = {code: next(line for line in body.splitlines() if f"（{code}｜" in line) for code in "ABCDE"}
    assert f"重新入选（上次 {first}）" in lines["A"] and "新增" in lines["A"]
    assert "堆量后修复 4 次" in lines["A"] and "收盘低于MA30" in lines["A"]
    assert "堆量起点待核" in lines["B"] and "修复 2 次" not in lines["B"]
    assert "堆量后修复 1 次" in lines["C"] and "20日跌幅超过20%" in lines["C"]
    assert "20日涨幅超过20%" in lines["D"] and "停牌" in lines["E"]
    assert "收盘低于MA30 0只" not in body  # One exit has no quote.
    assert "修复至少2次 1只" in body and "修复1次 1只" in body and "起点待核 1只" in body
    (runs / previous / "full-screen.csv").write_text("bad\n")
    with pytest.raises(ValueError, match="归档校验"):
        notify.plan(runs / day, day)


def test_preview_industries_use_only_matching_verified_evidence(tmp_path, monkeypatch):
    day = "2026-11-27"
    monkeypatch.setattr(notify, "REPORTS", tmp_path)
    industry = tmp_path / "industry"
    industry.mkdir()
    columns = ["market_date", "fetched_at", "status", "source", "code", "sw_l2"]
    valid = [day, day + "T20:00:00+08:00", "verified", "tushare:index_member_all"]
    for rows in (
        [[*valid, "A", "行业甲"], [*valid, "B", "行业乙"],
         ["2026-11-28", *valid[1:], "C", "跨日标签"],
         [day, *valid[1:2], "unverified", valid[3], "D", "待核验"],
         [day, "2026-11-28T08:00:00+08:00", *valid[2:], "E", "错日取数"]],
        [[*valid, "B", "行业丙"]],
    ):
        raw = csv_bytes(columns, rows)
        (industry / f"{day}-{hashlib.sha256(raw).hexdigest()[:16]}.csv").write_bytes(raw)
    (industry / f"{day}-0000000000000000.csv").write_bytes(csv_bytes(columns, [[*valid, "A", "损坏附件"]]))
    assert notify.saved_industries(day, day) == {"A": ("行业甲", (valid[3], valid[1], "", ""))}
    previous = "2026-11-26"
    old, run = (tmp_path / "runs" / date for date in (previous, day))
    seal(old, rows=[], run_date=previous, market_date=previous, status="partial", screen_rules="ma30_v1")
    seal(run, rows=[("A", "甲", 10, 10, True), ("F", "己", 10, 10, True)], run_date=day, market_date=day,
         status="partial", screen_rules="ma30_v1", comparison_baseline_run=previous,
         comparison_baseline_market=previous, candidates_added=2, candidates_removed=0)
    new_source = ("同日全市场归档", day + "T21:00:00+08:00", "other-hash", "archived")
    monkeypatch.setattr(notify, "read_industries", lambda *a, **kw: ({"F": {"sw_l2": "行业己"}}, *new_source))
    before = set(industry.iterdir())
    event = notify.plan(run, day)
    assert set(industry.iterdir()) == before and "A｜行业甲" in event[2]
    assert notify.plan(run, day, archive_industry_by="test") == event
    saved, = set(industry.iterdir()) - before
    with saved.open() as f:
        rows = {r["code"]: r for r in csv.DictReader(f)}
    assert rows["A"]["source"] == valid[3] and rows["A"]["fetched_at"] == valid[1]
    assert rows["F"]["source"] == new_source[0] and rows["F"]["source_sha256"] == new_source[2]


def test_entry_exit_coverage_and_partial_repair_evidence(tmp_path):
    columns = ["code", "match", "drift", "ma30_pass", "exclusion_reason"]
    seal(tmp_path, attachments={"full-screen.csv": csv_bytes(columns, [
        ["D", False, 25, True, "20日涨跌超出±20%；收盘处于前15根范围外"],
        ["E", False, -23, True, "20日涨跌超出±20%"],
    ])})
    notes, summary = notify.change_evidence(tmp_path, ["D", "E"], additions=False, ma30=True)
    assert summary.count("收盘低于MA30 0只") == 1
    assert notes == {"D": "20日涨幅超过20%、收盘处于前15根范围外", "E": "20日跌幅超过20%"}
    notes, summary = notify.change_evidence(tmp_path, ["A", "X"], additions=True, ma30=True, legacy_filtered={"A"})
    assert notes == {"A": "收盘低于MA30", "X": "原因待核"} and "原因待核 1只" in summary

    row = dict(onset="2026-11-20", left_censored="False", post_rebounds="0.0")
    assert notify.repair_count(row, "2026-11-27") == 0
    for missing in ("", "NaN", "-1", "1.5"):
        assert notify.repair_count(dict(row, post_rebounds=missing), "2026-11-27") == "修复次数待核"
    assert notify.repair_count(dict(row, onset="2026-11-28"), "2026-11-27") == "起点待核"


def test_reentry_replays_the_first_comparable_ma30_baseline(tmp_path, monkeypatch):
    monkeypatch.setattr(notify, "REPORTS", tmp_path)
    first, middle, previous = "2026-11-16", "2026-11-17", "2026-11-26"
    runs = tmp_path / "runs"
    dates = pd.bdate_range(end=first, periods=30).strftime("%Y-%m-%d")
    prices = pd.DataFrame([
        (code, day, last if day == first else 10, 1)
        for code, last in (("A", 11), ("B", 9)) for day in dates
    ], columns=["ts_code", "trade_date", "close", "adj_factor"])
    rows = [("A", "甲", 11, 10, True), ("B", "乙", 9, 10, False)]
    seal(runs / first, run_date=first, market_date=first, rows=rows, daily=prices, status="partial")
    seal(runs / middle, run_date=middle, market_date=middle, rows=[], status="partial", screen_rules="ma30_v1",
         comparison_baseline_run=first, comparison_baseline_market=first)
    baseline = dict(run_date=previous, market_date=previous, comparison_baseline_run=middle,
                    comparison_baseline_market=middle)
    reentries, coverage = notify.previous_appearances(baseline, ["A", "B"], "ma30_v1")
    assert reentries == {"A": first} and first in coverage
    (runs / first / "daily.pkl").write_bytes(b"corrupt")
    reentries, coverage = notify.previous_appearances(baseline, ["A", "B"], "ma30_v1")
    assert reentries == {} and "缺少可核验归档" in coverage


def test_repairs_keep_window_count_separate_from_unverified_onset():
    from tools.tgb_wide_range_evidence import repair_text

    row = dict(onset="2026-10-12", left_censored="True", rebounds="2", post_rebounds="2.0")
    assert repair_text(row, "2026-12-04") == "近20日修复 2 次，堆量起点待核"
    for onset in ("", "2026-12-07"):
        assert repair_text(dict(row, onset=onset, left_censored="False"), "2026-12-04") == repair_text(row, "2026-12-04")
    assert "次数待核" in repair_text(dict(row, rebounds=""), "2026-12-04")
    assert repair_text(dict(row, left_censored="False", post_rebounds="0"), "2026-12-04") == "堆量后修复 0 次"
    assert "次数待核" in repair_text(dict(row, left_censored="False", post_rebounds="3"), "2026-12-04")


def test_metric_transitions_use_chronological_ends_and_separate_overlap(tmp_path):
    old, new = tmp_path / "old", tmp_path / "new"
    fields = ["code", "match", "drift", "amp5", "ma30_pass", "close_qfq", "ma30_qfq", "exclusion_reason"]
    seal(old, attachments={"full-screen.csv": csv_bytes(fields, [
        ["A", False, 20.544, 12, True, 20, 20, "20日涨跌超出±20%"],
        ["B", True, -1, 13.8588, True, 21, 20, ""],
    ])})
    seal(new, attachments={"full-screen.csv": csv_bytes(fields, [
        ["A", True, 18.467, 12, True, 21, 20, ""],
        ["B", False, 0, 9.8175, False, 19, 20, "均振幅低于10%；收盘低于30日均线"],
        ["C", False, 0, 9, False, 19, 20, "均振幅低于10%"],
    ])})
    notes, _ = notify.change_evidence(old, ["A"], additions=True, ma30=True, other_run=new)
    assert "20.54% → 18.47%" in notes["A"]
    notes, total = notify.change_evidence(new, ["B", "C"], additions=False, ma30=True, other_run=old)
    assert "13.86% → 9.82%" in notes["B"] and "距MA30 5.00% → -5.00%" in notes["B"]
    assert "待核 → 9.00%" in notes["C"] and "均振幅低于10% 2只" in total
    (old / "full-screen.csv").write_text("incorrect")
    with pytest.raises(ValueError, match="归档校验"):
        notify.change_evidence(new, ["B"], additions=False, ma30=True, other_run=old)


@pytest.mark.parametrize(("reason", "field", "old", "new", "expected"), [
    ("均振幅低于10%", "amp5", "9.9999", "10", "9.9999% → 10.00%"),
    ("均量比低于1.5", "volratio", "1.2", "1.7", "1.20倍 → 1.70倍"),
    ("持续放量天数不足", "high_days", "4.0", "5", "4日 → 5日"),
    ("修复不足2次", "rebounds", "2", "1", "2次 → 1次"),
    ("方向效率超过0.35", "efficiency", "0.39", "0.3499", "0.39 → 0.3499"),
    ("收盘处于前15根范围外", "inside", "False", "True", "区间外 → 区间内"),
    ("20日涨跌超出±20%", "drift", "-21", "-19", "-21.00% → -19.00%"),
])
def test_display_units_and_cutoffs(reason, field, old, new, expected):
    from tools.tgb_wide_range_evidence import transition

    assert expected in transition(reason, {field: old}, {field: new})


def test_attendance_uses_open_days_retry_and_counts_full_streak(tmp_path, monkeypatch):
    from tools.tgb_wide_range_evidence import open_dates

    monkeypatch.setattr(notify, "REPORTS", tmp_path)
    runs = tmp_path / "runs"
    history = [(f"2026-11-{d:02}", int(d not in (21, 22))) for d in range(19, 28)]
    calendar = csv_bytes(["date", "is_open"], history)
    rules = dict(status="partial", screen_rules="ma30_v1")
    listings = {"A": ["A", "甲", 10, 10, True], "B": ["B", "乙", 10, 10, True]}
    last = None
    for path, market, codes in [
        ("2026-11-19", "2026-11-19", ""), ("2026-11-20", "2026-11-20", "A"),
        ("2026-11-22", "2026-11-20", "A"), ("2026-11-23", "2026-11-23", "AB"),
        ("2026-11-24/retry", "2026-11-24", "A"), ("2026-11-25", "2026-11-25", "AB"),
        ("2026-11-26", "2026-11-26", "AB"), ("2026-11-27", "2026-11-27", "AB"),
    ]:
        pointers = {} if last is None else dict(comparison_baseline_archive=last[0],
                                               comparison_baseline_run=last[0][:10], comparison_baseline_market=last[1])
        seal(runs / path, run_date=path[:10], market_date=market, rows=[listings[c] for c in codes],
             attachments={"history-calendar.csv": calendar}, **pointers, **rules)
        last = path, market
    seal(runs / "2026-11-24", run_date="2026-11-24", status="source_failed")
    cur, base = runs / "2026-11-27", runs / "2026-11-26"
    def ages():
        return notify.membership_durations(cur, notify.read_receipt(cur), notify.read_candidates(cur),
                                           notify.read_candidates(base), notify.read_receipt(base))
    assert ages() == {"A": "连续入选6日 · 近5日入选5日", "B": "连续入选3日 · 近5日入选4日"}
    (runs / "2026-11-24/retry/candidates.csv").write_text("invalid receipt")
    assert ages()["A"] == "连续入选至少3日 · 近5日已核4日，其中入选4日"
    flags = [{"date": d, "is_open": str(f)} for d, f in history if d != "2026-11-26"]
    assert open_dates(flags, "2026-11-27") == ["2026-11-27"]


def test_local_report_new_run_and_historical_preview_share_evidence(tmp_path, monkeypatch):
    monkeypatch.setattr(notify, "REPORTS", tmp_path)
    old, run = (tmp_path / "runs" / d for d in ("2026-12-03", "2026-12-04"))
    header = ["onset", "left_censored", "rebounds", "post_rebounds"]
    held = ("A", "甲", 10, 10, True, "2026-10-12", True, 2, 2)
    report = ("|股票|板型|堆量起点后修复|状态|\n|---|---|---|---|\n|甲 A|20cm|左截断|待核|\n\n"
              "|股票|起点代理|起点后近20日修复|低于成本代理收盘天数|当前相对代理|\n"
              "|---|---|---|---|---|\n|甲|2026-10-12|2.0|36|-34%|\n\n[判断] 甲：当前相对成本代理-34%。\n")
    seal(old, rows=[held], candidate_fields=header, run_date=old.name, market_date=old.name,
         screen_rules="ma30_v1", status="partial")
    seal(run, rows=[held], candidate_fields=header, run_date=run.name, market_date=run.name, screen_rules="ma30_v1",
         status="partial", candidates_added=0, candidates_removed=0, comparison_baseline_run=old.name,
         comparison_baseline_market=old.name, attachments={"report.md": report.encode(), "history-calendar.csv":
             csv_bytes(["date", "is_open"], [(old.name, 1), (run.name, 1)])})
    assert notify.plan(run, run.name) is None
    expected = notify.plan(run, run.name, report=True)
    assert expected.count("近20日修复 2 次，堆量起点待核") == 3
    assert "2026-10-12" not in expected and "-34%" not in expected and "连续入选至少2日" in expected
    with pytest.raises(ValueError, match="尚未封存"):
        notify.finalize_local_report(run, "tester")
    (run / "SHA256SUMS").unlink()
    notify.finalize_local_report(run, "tester")
    assert (run / "report.md").read_text() == expected
    notify.finalize_local_report(run, "tester")
    assert (run / "report.md").read_text() == expected


def test_prepare_audit_inserts_before_hash_and_survives_reuse():
    audit = ("(r / 'verification.txt').write_text(meta)\n"
             "(r / 'SHA256SUMS').write_text(digest)\n")
    prepared = prepare.audit_script(audit, "user")
    assert prepared.index("verification.txt") < prepared.index("finalize_local_report(_run,") < prepared.index("SHA256SUMS")
    assert prepare.audit_script(prepared, "user") == prepared
    assert "finalize_local_report(_run, 'retry')" in prepare.audit_script(prepared, "retry")
    with pytest.raises(ValueError, match="位置"):
        prepare.audit_script(audit.splitlines()[0], "user")


def test_damaged_prior_metrics_keep_verified_local_delta_and_current_values(tmp_path, monkeypatch):
    monkeypatch.setattr(notify, "REPORTS", tmp_path)
    old, run = (tmp_path / "runs" / d for d in ("2026-12-03", "2026-12-04"))
    fields = ["code", "match", "amp5", "exclusion_reason"]
    evidence = csv_bytes(fields, [("A", False, 9.3, "均振幅低于10%"), ("B", True, 11.2, "")])
    seal(old, rows=[("B", "乙", 10, 10, True)], run_date=old.name, market_date=old.name,
         status="partial", screen_rules="ma30_v1", attachments={"full-screen.csv": evidence})
    seal(run, rows=[("A", "甲", 10, 10, True)], run_date=run.name, market_date=run.name, status="partial",
         screen_rules="ma30_v1", candidates_added=1, candidates_removed=1, comparison_baseline_run=old.name,
         comparison_baseline_market=old.name, attachments={"full-screen.csv": csv_bytes(
             fields, [("A", True, 10.2, ""), ("B", False, 9.82, "均振幅低于10%")])})
    (old / "full-screen.csv").write_text("corrupt")
    with pytest.raises(ValueError, match="归档校验"):
        notify.plan(run, run.name, require_ma30=True)
    preview = notify.plan(run, run.name, report=True)
    assert "新增 甲（A） · 上期未入选，原因待核" in preview and "退出 乙（B） · 均振幅低于10%（待核 → 9.82%）" in preview
    assert preview.count("上期附件 full-screen.csv 校验失败") == 1
    (run / "SHA256SUMS").unlink()
    notify.finalize_local_report(run, "tester")
    assert (run / "report.md").read_text() == preview


def test_calendar_receipts_distinguish_missed_eve_reuse_and_retry(tmp_path):
    import sqlite3
    from datetime import date
    from tools.tgb_wide_range_archive import audit_calendar

    db = tmp_path / "calendar.sqlite"
    with sqlite3.connect(db) as conn:
        conn.execute("CREATE TABLE trade_calendar (date TEXT, exchange TEXT, is_open INTEGER)")
        data = [("2026-11-20", 1), ("2026-11-21", 0), ("2026-11-22", 0), ("2026-11-23", 1),
                ("2026-11-24", 1), ("2026-11-25", 1), ("2026-11-26", 1), ("2026-11-27", 1),
                ("2026-11-28", 0), ("2026-11-29", 0), ("2026-11-30", 1)]
        conn.executemany("INSERT INTO trade_calendar VALUES(?, 'SSE', ?)", data)
    reports = tmp_path / "reports"
    runs = reports / "runs"
    row = ("A", "甲", 10, 10, True)
    rules = dict(status="partial", screen_rules="ma30_v1")
    seal(runs / "2026-11-20", rows=[row], run_date="2026-11-20", market_date="2026-11-20", **rules)
    seal(runs / "2026-11-22", rows=[row], run_date="2026-11-22", market_date="2026-11-20",
         archive_reused="true", comparison_baseline_run="2026-11-20", comparison_baseline_market="2026-11-20", **rules)
    seal(runs / "2026-11-23", status="source_failed", run_date="2026-11-23", market_date_target="2026-11-23")
    seal(runs / "2026-11-23/retry", rows=[row], run_date="2026-11-23", market_date="2026-11-23", **rules)
    seal(runs / "2026-11-24", run_date="2026-11-24", status="source_failed")
    seal(runs / "2026-11-25", run_date="2026-11-25", market_date="2026-11-24", rows=[row], **rules)
    seal(runs / "2026-11-28", run_date="2026-11-28", status="skipped")
    start, end = date(2026, 11, 20), date(2026, 11, 30)

    def check():
        from pathlib import Path
        result = audit_calendar(reports, db, start, end, "test")
        with Path(result["file"]).open() as stream:
            return result, {r["run_date"]: r for r in csv.DictReader(stream)}

    first, rows = check()
    assert rows["2026-11-22"]["status"] == "reused" and rows["2026-11-22"]["receipt_market_date"] == "2026-11-20"
    assert rows["2026-11-23"]["status"] == "collected" and rows["2026-11-23"]["archive"].endswith("/retry")
    assert "source_failed" in rows["2026-11-23"]["attempts"] and rows["2026-11-24"]["status"] == "source_failed"
    assert rows["2026-11-25"]["status"] == "invalid_receipt" and rows["2026-11-28"]["status"] == "skipped"
    assert rows["2026-11-25"]["receipt_market_date"] == "2026-11-24"
    assert rows["2026-11-24"]["receipt_market_date"] == ""
    eve = rows["2026-11-29"]
    assert (eve["status"], eve["expected_market_date"], eve["receipt_market_date"]) == ("missing_receipt", "2026-11-27", "")
    assert not (runs / "2026-11-29").exists() and rows["2026-11-30"]["status"] == "calendar_missing"
    assert check()[0] == first
    (runs / "2026-11-20/candidates.csv").write_text("damaged")
    second, rows = check()
    assert rows["2026-11-22"]["status"] == "invalid_receipt" and second["file"] != first["file"]
    assert rows["2026-11-20"]["status"] == "invalid_receipt"
    seal(runs / "2026-11-23/retry-2", rows=[], run_date="2026-11-23", market_date="2026-11-23", **rules)
    _, rows = check()
    assert rows["2026-11-23"]["status"] == "ambiguous_retries" and rows["2026-11-23"]["archive"] == ""
    assert "retry-2=collected" in rows["2026-11-23"]["attempts"]


def test_scheduled_skipped_run_audits_without_sending(tmp_path, monkeypatch, capsys):
    reports = tmp_path / "data/reports/tgb-wide-range"
    today = notify.datetime.now(notify.SHANGHAI).date().isoformat()
    seal(reports / "runs" / today, status="skipped", run_date=today)
    monkeypatch.setattr(notify, "REPORTS", reports)
    monkeypatch.setattr(notify, "configured_pusher", lambda: pytest.fail("无事件不得推送"))
    from tools.tgb_wide_range_archive import audit_calendar
    calls = []
    def do_audit(root, db, start, end, actor):
        calls.append((root, db, end.isoformat(), actor))
        return {"counts": {"skipped": 1}}
    monkeypatch.setattr(notify, "audit_calendar", do_audit)
    monkeypatch.setattr(sys, "argv", ["notify", "--run-date", today, "--input-by", "test", "--send"])
    assert notify.main() == 0
    assert calls == [(reports, tmp_path / "data/trade.db", today, "test")]
    assert json.loads(capsys.readouterr().out)["status"] == "not_eligible"
    monkeypatch.setattr(notify, "audit_calendar", audit_calendar)
    assert notify.main() != 0
    result = json.loads(capsys.readouterr().out)
    assert result["status"] == "not_eligible" and result["calendar_audit"]["status"] == "source_failed"


def test_missing_same_day_receipt_still_reconciles_when_notification_is_blocked(tmp_path, monkeypatch, capsys):
    import sqlite3
    from datetime import timedelta
    from pathlib import Path
    reports = tmp_path / "data/reports/tgb-wide-range"
    reports.mkdir(parents=True)
    class Clock(notify.datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 12, 4, 20, tzinfo=tz)

    monkeypatch.setattr(notify, "datetime", Clock)
    today = Clock.now().date()
    with sqlite3.connect(tmp_path / "data/trade.db") as con:
        con.execute("create table trade_calendar (date text, exchange text, is_open integer)")
        con.executemany("insert into trade_calendar values (?, 'SSE', ?)",
                        [(today.isoformat(), 1), ((today + timedelta(days=1)).isoformat(), 0)])
    monkeypatch.setattr(notify, "REPORTS", reports)
    monkeypatch.setattr(notify, "configured_pusher", lambda: pytest.fail("缺收据不得生成名单或发送"))
    monkeypatch.setattr(sys, "argv", ["notify", "--run-date", today.isoformat(), "--input-by", "test", "--send"])
    assert notify.main() != 0
    parsed = json.loads(capsys.readouterr().out)
    assert parsed["status"] == "blocked"
    with Path(parsed["calendar_audit"]["file"]).open() as stream:
        record = list(csv.DictReader(stream))[-1]
    assert (record["run_date"], record["status"], record["receipt_market_date"]) == (today.isoformat(), "missing_receipt", "")


def test_legacy_ma30_replay_supplies_previous_value_for_exit(tmp_path, monkeypatch):
    previous, day = "2026-11-16", "2026-11-17"
    old, run = (tmp_path / "runs" / d for d in (previous, day))
    days = pd.bdate_range(end=previous, periods=30).strftime("%Y-%m-%d")
    prices = pd.DataFrame([("A", date, 11 if date == previous else 10, 1) for date in days],
                          columns=["ts_code", "trade_date", "close", "adj_factor"])
    seal(old, rows=[("A", "甲", "", "", "")], run_date=previous, market_date=previous, daily=prices, status="partial")
    columns = ["code", "match", "ma30_pass", "close_qfq", "ma30_qfq", "exclusion_reason"]
    seal(run, rows=[], run_date=day, market_date=day, status="partial", screen_rules="ma30_v1",
         candidates_added=0, candidates_removed=1, comparison_baseline_run=previous, comparison_baseline_market=previous,
         attachments={"full-screen.csv": csv_bytes(columns, [("A", False, False, 9, 10, "收盘低于30日均线")])})
    monkeypatch.setattr(notify, "REPORTS", tmp_path)
    assert "距MA30 9.63% → -10.00%" in notify.plan(run, day)[2]


def test_same_market_changed_reuse_fails_before_industry_or_delivery(tmp_path, monkeypatch):
    old, run = (tmp_path / "runs" / d for d in ("2026-11-27", "2026-11-29"))
    common = dict(status="partial", screen_rules="ma30_v1", market_date=old.name)
    seal(old, run_date=old.name, rows=[("A", "甲", 10, 10, True)], **common)
    seal(run, run_date=run.name, rows=[("B", "乙", 10, 10, True)], candidates_added=1, candidates_removed=1,
         archive_reused="true", comparison_baseline_run=old.name, comparison_baseline_market=old.name, **common)
    monkeypatch.setattr(notify, "REPORTS", tmp_path)
    monkeypatch.setattr(notify, "read_industries", lambda *a, **k: pytest.fail("同日名单不同应停止"))
    with pytest.raises(ValueError, match="同一行情日"):
        notify.plan(run, run.name)


def test_preview_resolves_verified_retry_after_failure(tmp_path, monkeypatch, capsys):
    from pathlib import Path
    day = "2026-11-18"
    previous = "2026-11-17"
    run, base = tmp_path / "runs" / day, tmp_path / "runs" / previous
    seal(base, rows=[], run_date=previous, market_date=previous, status="partial", screen_rules="ma30_v1")
    seal(run, run_date=day, status="source_failed", market_date_target=day)
    fields = dict(rows=[("A", "补采甲", 10, 10, True)], run_date=day, market_date=day, status="partial",
                  screen_rules="ma30_v1", candidates_added=1, candidates_removed=0,
                  comparison_baseline_run=previous, comparison_baseline_market=previous)
    seal(run / "retry-one", **fields)
    monkeypatch.setattr(notify, "REPORTS", tmp_path)
    monkeypatch.setattr(sys, "argv", ["notify", "--run-date", day, "--input-by", "test", "--preview-report"])
    assert notify.main() == 0 and "补采甲" in capsys.readouterr().out
    seal(run / "retry-two", **fields)
    with pytest.raises(ValueError, match="多个"):
        notify.run_archive(tmp_path, day)
    assert notify.run_archive(tmp_path, day, Path("retry-two")) == run / "retry-two"
    with pytest.raises(ValueError, match="本运行日"):
        notify.run_archive(tmp_path, day, Path("..") / previous)


def test_no_comparison_baseline_keeps_current_facts_local(tmp_path, monkeypatch):
    from tools.tgb_wide_range_evidence import local_report
    run = tmp_path / "runs/2026-12-04"
    held = ("A", "甲", 10, 10, True, 2, "True", "2026-10-12")
    seal(run, run_date=run.name, market_date=run.name, status="partial", screen_rules="ma30_v1", rows=[held],
         candidate_fields=["rebounds", "left_censored", "onset"])
    monkeypatch.setattr(notify, "REPORTS", tmp_path)
    report = notify.plan(run, run.name, report=True)
    assert "堆量起点待核" in report and "基线待核" in report and "两期名单相同" not in report
    with pytest.raises(KeyError):
        notify.plan(run, run.name)
    rows = notify.read_candidates(run, require_ma30=True)
    notes = "[判断] 甲：同板块有三只上涨。\n[判断] 甲：板块同涨。当前相对成本代理-34.36%，起点后36.0个收盘日低于代理。\n"
    rendered = local_report(notes, rows, run.name, {"A": "待核"}, {}, {}, {}, comparison_missing=True)
    assert "甲：同板块有三只上涨。" in rendered and "板块同涨。" in rendered and "-34.36%" not in rendered


def test_real_delivery_gate_checks_market_day_before_industry(tmp_path, monkeypatch):
    import sqlite3
    from tools.tgb_wide_range_archive import verify_delivery_date
    run, old = (tmp_path / "runs" / d for d in ("2026-11-25", "2026-11-23"))
    seal(old, rows=[], run_date=old.name, market_date=old.name, status="partial", screen_rules="ma30_v1")
    seal(run, rows=[("A", "甲", 10, 10, True)], run_date=run.name, market_date="2026-11-24",
         candidates_added=1, candidates_removed=0, status="partial", screen_rules="ma30_v1",
         comparison_baseline_run=old.name, comparison_baseline_market=old.name)
    db = tmp_path / "local.sqlite"
    with sqlite3.connect(db) as con:
        con.execute("create table trade_calendar (date text, exchange text, is_open integer)")
        con.executemany("insert into trade_calendar values (?, 'SSE', ?)",
                        [("2026-11-25", 1), ("2026-11-26", 1), ("2026-11-27", 1),
                         ("2026-11-28", 0), ("2026-11-29", 0), ("2026-11-30", 1)])
    monkeypatch.setattr(notify, "REPORTS", tmp_path)
    monkeypatch.setattr(notify, "read_industries", lambda *a, **kw: pytest.fail("错日不能取行业或推送"))
    with pytest.raises(ValueError, match="SSE"):
        notify.plan(run, run.name, require_ma30=True, delivery_calendar=db)
    verify_delivery_date(db, "2026-11-25", "2026-11-25")
    verify_delivery_date(db, "2026-11-29", "2026-11-27")
    with pytest.raises(ValueError, match="SSE"):
        verify_delivery_date(db, "2026-11-28", "2026-11-27")


def test_review_latest_repair_and_groups():
    from tools.tgb_wide_range_review import Bar, observe
    row = dict(onset="2026-11-30", left_censored="False", post_rebounds="2", rebounds="3", anchor="90")
    days = pd.bdate_range(end="2026-12-11", periods=25).strftime("%Y-%m-%d").tolist()

    def sample(prices, **changes):
        bars = {d: Bar(110, 90, p, 1) for d, p in zip(days, [100] * (25-len(prices)) + prices)}
        return observe(bars, days[-1], dict(row, close_qfq=prices[-1], **changes))

    assert sample([97]).group == "B"
    assert sample([97, 98, 99]).latest == "等待修复2日"
    assert sample([97, 98, 99, 100]).group == "A"
    assert sample([97, 98, 99, 99, 100]).latest == "超过3日未修复"
    assert sample([97, 100, 96]).latest == "等待修复0日"
    assert sample([97, 100], left_censored="True").group == "C"
    assert sample([97, 100], post_rebounds="1").group == "C"
    assert sample([97, 100], anchor="101").group == "C"
    assert sample([97, 100], anchor="nan").group == "C"
    assert sample([95]).band == "接近下沿"
    assert sample([105]).band == "接近上沿"
    assert sample([100]).band == "箱体中部"
    assert sample([100]).touches == (15, 15)
    assert sample([100]).latest == "近20日无此下跌"
    assert observe({}, days[-1], row).band == "待核"


def test_review_tracking_never_skips_holes_or_uses_a_later_close():
    from tools.tgb_wide_range_review import Bar, outcome, recovery
    bars = [Bar(v + 1, v - 1, v, 1) for v in [100, 110, 100, 106, 108, 110]]
    assert outcome(bars, 3) == pytest.approx((6, 11, -100/11))
    assert outcome(bars[:3], 3) == "待观察"
    assert outcome([bars[0], None, *bars[2:]], 3) == "缺数"
    assert recovery(bars[:4]) == "待观察"
    assert recovery([bars[1], bars[2], bars[1]]) == "待观察"
    assert recovery([bars[1], bars[2], bars[1], None, bars[1]]) == "缺数"
    assert recovery(bars) == "已修复"
    assert recovery([*bars[:5], bars[4], bars[5]]) == "未修复"
    assert recovery([bars[0], None, *bars[2:]]) == "缺数"
    assert recovery([bars[0]] * 6) == "无下跌触发"


def test_review_direction_and_overlapping_exit_reasons(tmp_path):
    from tools.tgb_wide_range_review import Bar
    days = pd.bdate_range(end="2026-12-11", periods=16).strftime("%Y-%m-%d").tolist()
    outside = "收盘处于前15根范围外"
    narrow = "均振幅低于10%"
    fields = ["code", "match", "close_qfq", "exclusion_reason"]
    rows = [["A", False, 12, outside], ["B", False, 8, outside+"；"+narrow],
            ["C", False, 8, outside], ["D", False, 10, narrow],
            ["E", False, 10, "均量比低于1.5；持续放量天数不足；修复不足2次"]]
    seal(tmp_path, attachments={"full-screen.csv": csv_bytes(fields, rows)})
    data = {c: {d: Bar(11, 9, 10, 1) for d in days[:-1]} for c in "AB"}
    # Today's full range envelops both prior edges. A split makes raw A look below yesterday's low.
    data["A"][days[-1]] = Bar(26, 6, 24, 2)
    data["B"][days[-1]] = Bar(13, 6, 8, 1)
    notes, summary = notify.change_evidence(tmp_path, "ABCDE", additions=False, ma30=True,
                                            exit_data=data, market=days[-1])
    assert "向上突破箱体" in notes["A"] and "向下跌破箱体" in notes["B"] and narrow in notes["B"]
    assert "方向待核" in notes["C"] and "振幅收窄 2只（仅此项 1只）" in summary
    assert "成交量衰减 1只" in summary and "修复次数不足 1只" in summary


def test_review_frozen_labels_on_unchanged_list_and_missing_snapshot(tmp_path, monkeypatch):
    monkeypatch.setattr(notify, "REPORTS", tmp_path)
    runs = tmp_path / "runs"
    dates = pd.bdate_range(end="2026-12-11", periods=22).strftime("%Y-%m-%d").tolist()
    old, new = dates[-2:]
    calendar = csv_bytes(["date", "is_open"], [(d, 1) for d in dates[-2:]])
    common = dict(status="partial", screen_rules="ma30_v1", candidates_added=0, candidates_removed=0,
                  candidate_fields=["onset", "left_censored", "post_rebounds", "anchor", "rebounds"],
                  attachments={"history-calendar.csv": calendar})
    def bars(prices):
        return pd.DataFrame(dict(ts_code="A", trade_date=dates[:len(prices)], high=110, low=90,
                                 close=prices, adj_factor=1))
    seal(runs / old, run_date=old, market_date=old, rows=[("A", "甲", 100, 99, True, dates[0], False, 2, 90, 2)],
         daily=bars([100]*19 + [96, 100]), **common)
    # The newer snapshot revises the earlier drop away. The earlier A label must stay fixed.
    seal(runs / new, run_date=new, market_date=new, comparison_baseline_run=old, comparison_baseline_market=old,
         rows=[("A", "甲", 96, 95, True, dates[0], False, 2, 90, 2)], daily=bars([100]*21+[96]), **common)
    assert notify.plan(runs / new, new) is None
    report = notify.plan(runs / new, new, report=True)
    assert "|A组|1|1/0/0 -4.00%" in report and "|B组|1|0/1/0 未计算" in report
    assert "|全部|2|1/1/0" in report and report.count("## 入选后跟踪") == 1
    (runs / old / "daily.pkl").write_bytes(b"damaged")
    report = notify.plan(runs / new, new, report=True)
    assert "|分组待核|1|1/0/0 -4.00%" in report and "|C组|0|" in report
    assert "|位置待核|1|" in report and "|全部|2|1/1/0" in report
    (runs / new / "daily.pkl").write_bytes(b"damaged")
    report = notify.plan(runs / new, new, report=True)
    assert "日线待核" in report and "两期名单相同" in report and "未计算" in report


def test_history_oldest_day_follows_reuse_to_the_actual_signal(tmp_path, monkeypatch):
    monkeypatch.setattr(notify, "REPORTS", tmp_path)
    runs = tmp_path / "runs"
    friday, sunday, monday = "2026-12-04", "2026-12-06", "2026-12-07"
    common = dict(status="partial", screen_rules="ma30_v1", rows=[("A", "甲", 10, 9, True)])
    seal(runs / friday, market_date=friday, run_date=friday, **common)
    seal(runs / sunday, market_date=friday, run_date=sunday, comparison_baseline_run=friday,
         comparison_baseline_market=friday, archive_reused="true", **common)
    calendar = csv_bytes(["date", "is_open"], [(friday, 1), ("2026-12-05", 0), (sunday, 0), (monday, 1)])
    run = runs / monday
    seal(run, market_date=monday, run_date=monday, comparison_baseline_run=sunday,
         comparison_baseline_market=friday, attachments={"history-calendar.csv": calendar}, **common)
    days, history = notify.observation_history(run, notify.read_receipt(run), notify.read_candidates(run), False)
    assert days == [friday, monday] and len(history) == 2 and history[friday][0] == runs / friday
