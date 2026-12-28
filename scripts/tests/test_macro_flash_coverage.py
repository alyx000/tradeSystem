"""集中回归：覆盖守恒、全量证据、归档代重推与无副作用。"""
import datetime as dt
import json

import pytest

from services.macro_flash import collector, formatter, service, summary
from services.macro_flash.filter import FlashCandidate

START = dt.datetime(2026, 7, 22, 20)
END = dt.datetime(2026, 7, 23, 20)
CONFIG = {"macro_flash": {"keywords": {"货币政策": ["央行"], "财政债券": ["国债"]}}}


def item(i, text, important=0, time="2026-07-23 10:00:00"):
    return {"id": str(i), "time": time, "important": important, "data": {"content": text}}


def plan(candidates, **kwargs):
    return formatter.build_push_plan(
        candidates, window_start=START, window_end=END, source_status="complete",
        raw_count=100, window_count=50, topic_order=["货币政策", "财政债券"],
        archive_hint="data/runs/macro-flash/2026-07-23/digest.md", **kwargs)


def run(tmp_path, items, **kwargs):
    kwargs.setdefault("no_push", True)
    return service.run(CONFIG, date_str="2026-07-23", base_dir=tmp_path,
                       collect_fn=lambda *_: collector.CollectResult(
                           status="complete", items=items, raw_count=100), **kwargs)


def test_coverage_accounts_for_caps_nonimportant_and_zero_topics():
    cands = [FlashCandidate(item(i, "央行", 1), "货币政策") for i in range(12)]
    cands += [FlashCandidate(item("ordinary", "央行"), "货币政策")]
    cands += [FlashCandidate(item(f"other{i}", "其他", 1), "其他要闻") for i in range(6)]
    md, cov = plan(cands)
    assert (cov["raw_count"], cov["window_count"], cov["matched_count"],
            cov["selected_count"], cov["omitted_count"]) == (100, 50, 19, 11, 8)
    assert cov["topics"]["财政债券"] == dict(matched_count=0, selected_count=0, omitted_count=0)
    assert cov["topics"]["其他要闻"]["selected_count"] == 3
    assert "matched=19；selected=11；omitted=8" in md


def test_budget_counts_actual_whole_blocks_even_in_fallback():
    cands = [FlashCandidate(item("small", "央行短文本"), "货币政策")]
    cands += [FlashCandidate(item(i, "国债" * 100), "财政债券") for i in range(60)]
    md, cov = plan(cands)
    assert len(md.encode()) <= 18000
    assert cov["selection_mode"] == "full_fallback"
    assert cov["selected_count"] == 1
    assert cov["omitted_count"] == cov["budget_omitted_count"] == 60
    assert "## 财政债券" not in md and "selected=1；omitted=60" in md
    assert md.count("- **") == cov["selected_count"]


def test_budget_overflow_fails_closed_without_sending(monkeypatch):
    monkeypatch.setattr(formatter, "PUSH_BODY_MAX_BYTES", 10)
    with pytest.raises(ValueError, match="拒绝发送"):
        plan([])


def test_summary_uses_all_raw_even_unmatched_unimportant_and_full_content(tmp_path):
    items = [item("m", "央行公告", 1),
             item("industry", "半导体订单增长", time="2026-07-22 23:00:00"),
             item("stock", "某公司公告 " + "说明" * 150 + " 600000.SH"),
             item("number", "成交金额600000元")]
    out = run(tmp_path, items)
    m = out.manifest
    assert m["matched_count"] == 1 and m["window_count"] == 4 and m["raw_count"] == 100
    s = m["summary"]
    assert s["input_count"] == 4 and s["input"] == "flash_raw.json.items"
    assert s["source_dates"] == ["2026-07-22", "2026-07-23"]
    industry = s["categories"]["产业趋势"]["evidence"]
    assert [(x["id"], x["source_date"], x["source"]) for x in industry] == [
        ("industry", "2026-07-22", "金十快讯")]
    stock = s["categories"]["核心个股"]["evidence"]
    assert [x["id"] for x in stock] == ["stock"]
    assert "600000.SH" in stock[0]["text"]
    assert "半导体订单增长" in out.digest_md
    assert s["optional_sources"]["research-digest"]["coverage"] == "not_collected"
    assert s["unclassified_count"] == 1


@pytest.mark.parametrize("status", ["source_failed", "partial_window_truncated", "schema_drift", "pagination_stalled"])
def test_partial_and_failed_evidence_keep_original_status_and_error(tmp_path, status):
    push = []
    out = service.run(CONFIG, date_str="2026-07-23", base_dir=tmp_path,
                      collect_fn=lambda *_: collector.CollectResult(
                          status=status, error="timeout", items=[item("i", "半导体产业消息")], raw_count=7),
                      push_fn=lambda _, md: push.append(md) or True)
    assert out.manifest["summary"]["coverage"] == status
    assert out.manifest["summary"]["categories"]["产业趋势"]["coverage"] == status
    assert out.manifest["summary"]["error"] == "timeout"
    assert status in push[0] and "timeout" in push[0]
    assert out.exit_code == service.EXIT_CODES[status]


def test_failed_source_retains_matched_but_does_not_select_detail(tmp_path):
    out = service.run(CONFIG, date_str="2026-07-23", base_dir=tmp_path, no_push=True,
                      collect_fn=lambda *_: collector.CollectResult(
                          status="source_failed", items=[item("i", "央行", 1)], error="broken"))
    cov = out.manifest["coverage"]
    assert (cov["matched_count"], cov["selected_count"], cov["omitted_count"]) == (1, 0, 1)
    assert cov["selection_mode"] == "status_only"
    raw = json.loads((tmp_path / "2026-07-23" / "flash_raw.json").read_bytes())
    assert "央行" not in raw["push_digest"] and "来源陈述" not in raw["push_digest"]
    assert out.manifest["summary"]["input_count"] == 1


def test_empty_category_is_missing_data_not_no_events():
    s = summary.build_summary([], source_status="complete")
    assert all(g["coverage"] == "missing-data" for g in s["categories"].values())
    assert "source_date=unknown" in summary.render_summary(s)
    assert "不能推断无事件" in summary.render_summary(s)


def test_overlapping_evidence_and_explicit_exchange_codes():
    s = summary.build_summary([
        item("both", "央行政策支持芯片产业 600000.sh"),
        item("bad", "成交金额600000元 000001.SH 600000.SZ"),
        item("sz", "000001.SZ"),
    ], source_status="complete")
    assert s["unclassified_count"] == 1
    assert [x["id"] for x in s["categories"]["核心个股"]["evidence"]] == ["both", "sz"]
    assert s["categories"]["产业趋势"]["count"] == s["categories"]["宏观政策/信号"]["count"] == 1


def test_repush_replays_exact_payload_and_no_push_still_records_planned_coverage(tmp_path, monkeypatch):
    first = run(tmp_path, [item("m", "央行", 1), item("i", "芯片出货")])
    day = tmp_path / "2026-07-23"
    raw_before = (day / "flash_raw.json").read_bytes()
    digest_before = (day / "digest.md").read_bytes()
    archived = json.loads(raw_before)["push_digest"]
    assert first.manifest["push_status"] == "skipped"
    assert first.manifest["selected_count"] == 1
    assert "芯片出货" in archived
    monkeypatch.setattr(formatter, "PUSH_PER_TOPIC_LIMIT", 0)
    monkeypatch.setattr(summary, "build_summary", lambda *a, **kw: pytest.fail("must not regenerate"))
    pushed = []
    out = service.run(CONFIG, date_str="2026-07-23", base_dir=tmp_path, repush=True,
                      collect_fn=lambda *_: pytest.fail("must not collect"),
                      push_fn=lambda _, md: pushed.append(md) or True)
    assert out.status == "repushed" and pushed == [archived]
    assert (day / "flash_raw.json").read_bytes() == raw_before
    assert (day / "digest.md").read_bytes() == digest_before
    assert out.manifest["coverage"] == first.manifest["coverage"]


def _convert_to_v1(day):
    raw = json.loads((day / "flash_raw.json").read_text())
    del raw["push_digest"]
    del raw["source_status"]
    raw["schema_version"] = 1
    raw_text = json.dumps(raw, ensure_ascii=False)
    (day / "flash_raw.json").write_text(raw_text)
    m = json.loads((day / "manifest.json").read_text())
    m["schema_version"] = 1
    m["files"]["flash_raw"]["sha256"] = service._sha256(raw_text)
    for key in ("coverage", "summary", "window_count", "selected_count", "omitted_count", "topic_order"):
        m.pop(key, None)
    (day / "manifest.json").write_text(json.dumps(m))


def test_legacy_repush_derives_coverage_from_archived_topics_and_raw(tmp_path):
    run(tmp_path, [item("m", "央行", 1), item("i", "产业订单")])
    day = tmp_path / "2026-07-23"
    _convert_to_v1(day)
    pushed = []
    out = service.run({"macro_flash": {"keywords": {"新主题": ["产业"]}}},
                      date_str="2026-07-23", base_dir=tmp_path, repush=True,
                      push_fn=lambda _, md: pushed.append(md) or True)
    assert out.manifest["coverage"]["topics"]["货币政策"]["selected_count"] == 1
    assert out.manifest["window_count"] == 2
    assert "新主题" not in pushed[0] and "产业订单" in pushed[0]


def test_dry_run_and_run_error_never_claim_delivery_or_zero_coverage(tmp_path):
    dry = run(tmp_path, [item("i", "产业订单")], dry_run=True)
    assert "产业订单" in dry.digest_md and not list(tmp_path.iterdir())
    def boom(*_):
        raise RuntimeError("unavailable")
    out = service.run(CONFIG, date_str="2026-07-23", base_dir=tmp_path, collect_fn=boom)
    assert out.status == "run_error"
    assert all(out.manifest[k] is None for k in
               ("raw_count", "matched_count", "selected_count", "omitted_count"))


def test_important_budget_counts_exclude_summary_references():
    cands = [FlashCandidate(item(f"{t}-{i}", "产业资讯" * 60, 1), f"主题{t}")
             for t in range(6) for i in range(10)]
    evidence = summary.build_summary([c.item for c in cands], source_status="complete")
    md, cov = plan(cands, summary_md=summary.render_summary(evidence, compact=True))
    assert len(md.encode()) <= 18000
    assert cov["eligible_count"] == 48
    assert 0 < cov["selected_count"] < 48
    assert md.count("- **") == cov["selected_count"]
    assert cov["matched_count"] == cov["selected_count"] + cov["omitted_count"]
    assert cov["budget_omitted_count"] == 48 - cov["selected_count"]
    assert "证据 60 条 · 展示 1 条" in md
    for topic, counts in cov["topics"].items():
        assert counts["matched_count"] == counts["selected_count"] + counts["omitted_count"]
        assert counts["selected_count"] in (0, 8)
        assert (f"## {topic}(8)" in md) == bool(counts["selected_count"])


def test_tampered_archived_push_cannot_be_repushed(tmp_path):
    run(tmp_path, [item("m", "央行", 1)])
    path = tmp_path / "2026-07-23" / "flash_raw.json"
    raw = json.loads(path.read_text())
    raw["push_digest"] = "changed"
    path.write_text(json.dumps(raw))
    out = service.run(CONFIG, date_str="2026-07-23", base_dir=tmp_path, repush=True,
                      push_fn=lambda *_: pytest.fail("must not send corrupt snapshot"))
    assert out.status == "archive_corrupt"


@pytest.mark.parametrize("case", ["redirect", "version", "missing", "nontext", "empty", "oversize", "day"])
def test_repush_requires_verified_same_generation_text(tmp_path, case):
    run(tmp_path, [item("m", "央行", 1)])
    day = tmp_path / "2026-07-23"
    path = day / "flash_raw.json"
    m = json.loads((day / "manifest.json").read_bytes())
    raw = json.loads(path.read_bytes())
    if case == "redirect":
        (day / "other.json").write_bytes(path.read_bytes())
        m["files"]["flash_raw"]["path"] = "other.json"
        raw["push_digest"] = "unchecked"
    elif case == "version":
        raw["schema_version"] = 1
    elif case == "missing":
        del raw["push_digest"]
    elif case == "day":
        m["run_date"] = "2026-07-22"
    else:
        raw["push_digest"] = {"nontext": 123, "empty": "  ", "oversize": "股" * 6001}[case]
    encoded = json.dumps(raw, ensure_ascii=False)
    path.write_text(encoded)
    if case != "redirect":
        m["files"]["flash_raw"]["sha256"] = service._sha256(encoded)
    (day / "manifest.json").write_text(json.dumps(m))
    sent = []
    out = service.run(CONFIG, date_str=day.name, base_dir=tmp_path, repush=True,
                      push_fn=lambda *args: sent.append(args) or True)
    assert out.status == "archive_corrupt" and not sent
    assert json.loads((day / "manifest.json").read_bytes()) == m


@pytest.mark.parametrize("no_push", [True, False])
def test_oversized_header_preserves_local_evidence_without_sending(tmp_path, monkeypatch, no_push):
    monkeypatch.setattr(formatter, "PUSH_BODY_MAX_BYTES", 10)
    out = run(tmp_path, [item("m", "央行", 1)], no_push=no_push,
              push_fn=lambda *_: pytest.fail("no valid plan"))
    assert out.status == "complete" and out.manifest["window_count"] == 1
    assert out.manifest["push_status"] == ("skipped" if no_push else "failed")
    assert out.exit_code == (0 if no_push else service.EXIT_CODES["push_failed"])
    assert out.manifest["selected_count"] is None and out.manifest["coverage"]["plan_error"]
    assert out.manifest["pushed_at"] is None
    assert "央行" in (tmp_path / "2026-07-23" / "digest.md").read_text()


def test_no_push_blocks_programmatic_repush(tmp_path):
    run(tmp_path, [item("m", "央行", 1)])
    with pytest.raises(ValueError, match="no-push"):
        service.run(CONFIG, date_str="2026-07-23", base_dir=tmp_path, no_push=True, repush=True,
                    push_fn=lambda *_: pytest.fail("no-push must hold"))


@pytest.mark.parametrize("field", ["source", "coverage", "summary", "matched", "duplicate", "time"])
def test_same_generation_required_for_replay_and_downstream(tmp_path, field):
    from services.macro_flash.archive import read_verified_raw

    day = tmp_path / "2026-07-23"
    samples = [item("m", "央行", 1), item("n", "国债")]
    service.run(CONFIG, date_str=day.name, base_dir=tmp_path, no_push=True,
                collect_fn=lambda *_: collector.CollectResult(
        status="partial_window_truncated" if field == "source" else "complete",
        items=samples, raw_count=2))
    raw = json.loads((day / "flash_raw.json").read_bytes())
    m = json.loads((day / "manifest.json").read_bytes())
    if field == "source":
        m["source_status"] = "complete"
    elif field == "coverage":
        m["coverage"]["source_status"] = "source_failed"
    elif field == "summary":
        m["summary"]["input_count"] = 0
    elif field == "matched":
        m["matched_count"] = 0
    else:
        if field == "duplicate":
            raw["items"][1]["id"] = "m"
        else:
            raw["items"][1]["time"] = "2026-07-23 20:00:01"
        data = json.dumps(raw)
        (day / "flash_raw.json").write_text(data)
        m["files"]["flash_raw"]["sha256"] = service._sha256(data)
    (day / "manifest.json").write_text(json.dumps(m))
    with pytest.raises(ValueError):
        read_verified_raw(day, m)
    out = service.run(CONFIG, date_str=day.name, base_dir=tmp_path, repush=True,
                      push_fn=lambda *_: pytest.fail("must not replay inconsistent archive"))
    assert out.status == "archive_corrupt"


@pytest.mark.parametrize("problem", ["network", "exception"])
def test_error_details_never_reach_archive_preview_or_logs(tmp_path, caplog, capsys, problem):
    message = "timeout https://name:privatePass@proxy.invalid/a?token=secretToken\nAuthorization: Bearer hiddenKey"
    def collect(*_):
        if problem == "exception":
            raise OSError(message)
        return collector.CollectResult(status="source_failed", error=message)

    sent = []
    def send(_, body):
        sent.append(body)
        return True

    if problem == "network":
        service.run(CONFIG, date_str="2026-07-23", base_dir=tmp_path,
                    dry_run=True, collect_fn=collect, push_fn=send)
    out = service.run(CONFIG, date_str="2026-07-23", base_dir=tmp_path, collect_fn=collect, push_fn=send)
    assert out.status == ("run_error" if problem == "exception" else "source_failed")
    artifacts = "".join(p.read_text() for p in tmp_path.rglob("*") if p.is_file())
    printed = capsys.readouterr()
    content = artifacts + printed.out + printed.err + caplog.text + "".join(sent)
    assert all(secret not in content for secret in ("privatePass", "proxy.invalid", "secretToken", "hiddenKey"))


def test_no_duplicate_collection_when_archive_appears_before_lock(tmp_path, monkeypatch):
    original = service._locked
    def other_run(day):
        monkeypatch.setattr(service, "_locked", original)
        run(tmp_path, [item("first", "央行")])
        return original(day)

    monkeypatch.setattr(service, "_locked", other_run)
    out = run(tmp_path, [item("second", "央行")])
    assert out.status == "skipped_existing"
    assert out.manifest["candidates"][0]["id"] == "first"


@pytest.mark.parametrize("fault", [
    "truncated", "null", "not_object", "unreadable", "raw_io", "mixed", "future", "future_partial",
    "boolean_version", "other_day", "wrong_path", "invalid_hash", "receipt_mismatch", "unknown_status",
    "missing_manifest", "symlink", "missing_content", "false_failed", "false_error",
    "missing_failed_raw", "inconsistent_and_hash", "corrupt_and_hash", "partial_hash",
])
def test_uncertain_archive_cannot_be_replaced_by_scheduled_run(tmp_path, monkeypatch, fault):
    day = tmp_path / "2026-07-23"
    run(tmp_path, [item("a", "央行")])
    path = day / "manifest.json"
    raw_path = day / "flash_raw.json"
    manifest = json.loads(path.read_bytes())
    if fault in ("missing_failed_raw", "partial_hash"):
        service.run(CONFIG, date_str="2026-07-23", base_dir=tmp_path, no_push=True, force_refresh=True,
                    collect_fn=lambda *_: collector.CollectResult(status=collector.STATUS_FAILED))
        if fault == "missing_failed_raw":
            raw_path.unlink()
        else:
            raw_path.write_bytes(raw_path.read_bytes() + b" ")
    elif fault in ("truncated", "null", "not_object"):
        path.write_text({"truncated": "{", "null": "null", "not_object": "[]"}[fault])
    elif fault in ("unreadable", "raw_io", "mixed"):
        if fault == "mixed":
            (day / "digest.md").write_text("torn")

        def denied(*args, **kwargs):
            raise PermissionError("private-source")
        monkeypatch.setattr(service, "read_manifest" if fault == "unreadable" else "read_verified_raw", denied)
    elif fault == "missing_manifest":
        path.unlink()
    elif fault == "missing_content":
        raw_path.unlink()
    elif fault == "symlink":
        path.rename(day / "saved")
        path.symlink_to(day / "saved")
    else:
        if fault.startswith("future"):
            manifest["schema_version"] = 99
            if fault == "future_partial":
                manifest["source_status"] = collector.STATUS_TRUNCATED
        elif fault == "boolean_version":
            manifest["schema_version"] = True
        elif fault == "other_day":
            manifest["run_date"] = "2026-07-22"
        elif fault == "wrong_path":
            manifest["files"]["digest"]["path"] = "other.md"
        elif fault == "invalid_hash":
            manifest["files"]["flash_raw"]["sha256"] = None
        elif fault == "receipt_mismatch":
            manifest["coverage"]["raw_count"] += 1
        elif fault == "false_failed":
            manifest["source_status"] = collector.STATUS_FAILED
        elif fault == "false_error":
            manifest["source_status"] = "run_error"
        elif fault in ("inconsistent_and_hash", "corrupt_and_hash"):
            if fault == "inconsistent_and_hash":
                manifest["coverage"]["raw_count"] += 1
            else:
                manifest.pop("coverage")
            raw_path.write_bytes(raw_path.read_bytes() + b" ")
        elif fault == "unknown_status":
            manifest["source_status"] = "unrecognized"
        path.write_text(json.dumps(manifest))

    before = {p.name: p.read_bytes() for p in day.iterdir()}
    result = service.run(CONFIG, date_str="2026-07-23", base_dir=tmp_path, no_push=True,
                         collect_fn=lambda *_: pytest.fail("不应开始采集"),
                         push_fn=lambda *_: pytest.fail("不应发送"))
    assert (result.status, result.exit_code) == ("archive_corrupt", 9)
    assert before == {p.name: p.read_bytes() for p in day.iterdir()}
    assert path.is_symlink() == (fault == "symlink")


def test_known_partial_archive_still_allows_next_normal_collection(tmp_path):
    service.run(CONFIG, date_str="2026-07-23", base_dir=tmp_path, no_push=True,
                collect_fn=lambda *_: collector.CollectResult(status=collector.STATUS_FAILED))
    assert run(tmp_path, [item("a", "央行")]).status == "complete"


def test_actual_error_without_files_can_be_retried(tmp_path):
    def failed(*args):
        raise RuntimeError("interrupted")
    out = service.run(CONFIG, date_str="2026-07-23", base_dir=tmp_path, no_push=True, collect_fn=failed)
    assert out.status == "run_error"
    assert run(tmp_path, [item("a", "央行")]).status == "complete"


def test_only_raw_checksum_mismatch_allows_normal_repair(tmp_path):
    run(tmp_path, [item("a", "央行")])
    path = tmp_path / "2026-07-23" / "flash_raw.json"
    path.write_bytes(path.read_bytes() + b" ")
    assert run(tmp_path, [item("b", "央行")]).status == "complete"


@pytest.mark.parametrize("exit_code", [0, 8, None, 3.0])
def test_legacy_status_change_alone_does_not_allow_recollection(tmp_path, exit_code):
    day = tmp_path / "2026-07-23"
    run(tmp_path, [item("a", "央行")])
    _convert_to_v1(day)
    path = day / "manifest.json"
    manifest = json.loads(path.read_bytes())
    manifest.update(source_status=collector.STATUS_FAILED, exit_code=exit_code)
    path.write_text(json.dumps(manifest))
    before = {p.name: p.read_bytes() for p in day.iterdir()}
    out = service.run(CONFIG, date_str=day.name, base_dir=tmp_path, no_push=True,
                      collect_fn=lambda *_: pytest.fail("不得覆盖旧版完整归档"))
    assert out.status == "archive_corrupt" and out.exit_code == 9
    assert before == {p.name: p.read_bytes() for p in day.iterdir()}


@pytest.mark.parametrize("status", [collector.STATUS_FAILED, collector.STATUS_TRUNCATED,
                                    collector.STATUS_STALLED, collector.STATUS_DRIFT])
def test_legacy_confirmed_failure_allows_normal_collection(tmp_path, status):
    day = tmp_path / "2026-07-23"
    service.run(CONFIG, date_str=day.name, base_dir=tmp_path, no_push=True,
                collect_fn=lambda *_: collector.CollectResult(status=status))
    _convert_to_v1(day)
    assert run(tmp_path, [item("a", "央行")]).status == "complete"


def test_force_refresh_does_not_require_readable_previous_manifest(tmp_path):
    day = tmp_path / "2026-07-23"
    day.mkdir()
    (day / "manifest.json").write_text("{")
    assert run(tmp_path, [item("a", "央行")], force_refresh=True).status == "complete"


@pytest.mark.parametrize("push_result", [True, False, None])
def test_push_receipt_preserved_on_send_or_disk_exception(tmp_path, monkeypatch, push_result):
    original = service._atomic_write
    def fail_raw(path, content):
        if path.name == "flash_raw.json" and push_result is not None:
            raise OSError("disk failure")
        original(path, content)

    def send(*_):
        if push_result is None:
            raise TimeoutError("no receipt")
        return push_result

    monkeypatch.setattr(service, "_atomic_write", fail_raw)
    out = run(tmp_path, [item("m", "央行")], no_push=False, push_fn=send)
    m = json.loads((tmp_path / "2026-07-23" / "manifest.json").read_bytes())
    assert m["push_status"] == {True: "success", False: "failed", None: "unknown"}[push_result]
    assert out.exit_code != 0 and m["pushed_at"]
    if push_result is None:
        assert out.status == "complete" and m["summary"]["input_count"] == 1


@pytest.mark.parametrize("as_json", [True, False])
def test_show_v2_refuses_stale_complete_claim(tmp_path, monkeypatch, capsys, as_json):
    from argparse import Namespace
    from cli import macro_flash

    monkeypatch.setattr(service, "BASE_DIR", tmp_path)
    args = Namespace(date="2026-07-23", json=as_json)
    run(tmp_path, [item("m", "央行公告")])
    macro_flash._show(args)
    assert "央行公告" in capsys.readouterr().out
    path = tmp_path / args.date / "manifest.json"
    m = json.loads(path.read_bytes())
    m["summary"]["coverage"] = "partial_window_truncated"
    path.write_text(json.dumps(m))
    with pytest.raises(SystemExit) as exc:
        macro_flash._show(args)
    assert exc.value.code == service.EXIT_CODES["archive_corrupt"]
    assert "央行公告" not in capsys.readouterr().out
