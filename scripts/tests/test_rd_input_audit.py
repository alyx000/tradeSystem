"""用本地列表和模拟 Reader 验证正式任务派读及发布前的审计边界。"""
import hashlib
import json
import os
import shutil
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from services.research_digest import huibo
from tests.runner_python import install_project_python


WORKFLOW = Path(__file__).resolve().parents[1] / "workflows" / "research-digest-workflow.mjs"


@pytest.fixture
def local_run(tmp_path, monkeypatch):
    day = "2026-11-22"
    project = tmp_path / "project"
    flows = project / "scripts/workflows"
    flows.mkdir(parents=True)
    install_project_python(flows.parent)
    for file in (WORKFLOW.name, "huibo_helper.py", "antigravity_diagnostics.mjs", "huibo_input_audit.mjs"):
        shutil.copy2(WORKFLOW.parent / file, flows / file)
    monkeypatch.setenv("PYTHONPATH", os.pathsep.join([str(WORKFLOW.parents[1]), os.environ.get("PYTHONPATH", "")]))
    archive = project / "data/reports/huibo/downloaded" / day
    archive.mkdir(parents=True)
    source = tmp_path / "hot.html"
    titles = ["甲证券-算力行业深度报告", "乙证券-银行行业深度报告"]
    html = "".join(
        f"<tr><td>{i}</td><td>{title}</td><td></td><td></td><td></td>"
        f"<td>作者</td><td></td><td>20页</td><td>{day}</td></tr>"
        for i, title in enumerate(titles, 1)
    )
    source.write_text(html)
    selected = huibo.prescreen_candidates(huibo.parse_hot_report_html(html), reader_cap=10)
    assert len(selected) == 2
    rows = []
    for item in selected:
        c = item.candidate
        pdf = archive / (c.report_id + ".pdf")
        pdf.write_bytes(b"%PDF-1.4\n" + c.report_id.encode())
        rows.append({"report_id": c.report_id, "title": c.title, "archived_pdf": str(pdf),
                     "status": "verified", "sha256": hashlib.sha256(pdf.read_bytes()).hexdigest()})
    receipt = {"date": day, "download_validation_pass": True, "verified_downloaded_count": 2,
               "missing_pdf_count": 0, "prescreened_count": 2, "rows": rows}
    calls = tmp_path / "calls"
    executable = tmp_path / "reader"
    executable.write_text(
        "#!/usr/bin/env python3\n"
        "import hashlib, json, pathlib, sys\n"
        "pdf = pathlib.Path(sys.argv[-1].rsplit('@', 1)[1])\n"
        f"with pathlib.Path({str(calls)!r}).open('a') as f:\n"
        "    print(hashlib.sha256(pdf.read_bytes()).hexdigest(), file=f)\n"
        "print(json.dumps({'industry':'电子','viewpoint':'行业证据','key_points':['行业覆盖']}))\n"
    )
    executable.chmod(0o755)
    monkeypatch.setenv("ANTIGRAVITY_BIN", str(executable))
    monkeypatch.setenv("HUIBO_HOT_REPORT_URL", source.as_uri())
    monkeypatch.setenv("HUIBO_REPORT_PDF_DIR", str(archive))
    # 正式模式须忽略旧列表覆盖、全局 raw 缓存、UI 抓址及直连开关。
    monkeypatch.setenv("HUIBO_HOT_REPORT_JSON", str(tmp_path / "stale.json"))
    monkeypatch.setenv("HUIBO_RAW_DIR", str(tmp_path / "stale-raw"))
    monkeypatch.setenv("HUIBO_REFRESH_URL_FROM_APP", "1")
    monkeypatch.setenv("HUIBO_ALLOW_DIRECT_PDF_DOWNLOAD", "1")
    manifest = tmp_path / "download_validation.json"
    run_dir = tmp_path / "runs" / day

    def run(*extra):
        manifest.write_text(json.dumps(receipt, ensure_ascii=False))
        return subprocess.run([
            "node", str(flows / WORKFLOW.name), "daily", "--date", day, "--download-validation", str(manifest),
            "--run-root", str(run_dir.parent), "--summary-dir", str(tmp_path / "summaries"),
            "--llm-input-dir", str(tmp_path / "inputs"), "--reader-max-attempts", "1",
            "--no-aggregate-llm", "--publish", "--publish-no-push",
            "--publish-out-root", str(tmp_path / "reports"), *extra,
        ], text=True, capture_output=True)
    return run, receipt, run_dir, calls, executable


@pytest.mark.parametrize("failure", ["order", "title", "hash", "duplicate", "date", "wrong_path", "unapproved_partial"])
def test_failed_audit_never_dispatches_reader_or_publishes(local_run, failure):
    run, receipt, run_dir, calls, _ = local_run
    first, second = receipt["rows"]
    if failure == "order":
        receipt["rows"].reverse()
    elif failure == "title":
        second["title"] += "（另一篇）"
    elif failure == "hash":
        Path(second["archived_pdf"]).write_bytes(b"%PDF-1.4\nreplacement")
    elif failure == "duplicate":
        Path(second["archived_pdf"]).write_bytes(Path(first["archived_pdf"]).read_bytes())
        second["sha256"] = first["sha256"]
    elif failure == "date":
        receipt["date"] = "2026-11-21"
    elif failure == "wrong_path":
        second["archived_pdf"] = first["archived_pdf"]
    else:
        receipt.update(download_validation_pass=False, verified_downloaded_count=1, missing_pdf_count=1)
        second.update(status="missing", reason="duplicate_current_report")
    assert run().returncode != 0
    assert not calls.exists() and not (run_dir / "published.json").exists()
    audit = json.loads((run_dir / "workflow_input_audit.json").read_text())
    assert audit["workflow_input_audit_pass"] is False and audit["blocking_reasons"]


def test_dispatches_audited_bytes_and_replaces_old_reader_success_on_failure(local_run):
    run, receipt, run_dir, calls, executable = local_run
    for row in receipt["rows"]:
        os.utime(row["archived_pdf"], (1, 1))
    first_run = run()
    assert first_run.returncode == 0, first_run.stderr
    expected = sorted(row["sha256"] for row in receipt["rows"])
    assert sorted(calls.read_text().splitlines()) == expected
    audit = json.loads((run_dir / "workflow_input_audit.json").read_text())
    assert audit["workflow_input_audit_pass"] and audit["verified_input_count"] == 2
    assert sorted(row["sha256"] for row in audit["rows"]) == expected
    assert all(Path(row["archived_pdf"]).is_file() for row in receipt["rows"])
    assert not json.loads((run_dir / "published.json").read_text())["pushed"]

    executable.write_text("#!/bin/sh\necho unreadable-output\n")
    second_run = run()
    assert second_run.returncode == 0, second_run.stderr
    state = json.loads((run_dir / "state.json").read_text())
    assert state["stages"]["finalize"]["result"]["reader_success_count"] == 0
    assert all(row["attempts"] == 1 for row in state["reports"].values())

    last_published = (run_dir / "published.json").read_bytes()
    assert json.loads(last_published)["invocation_id"] == state["currentInvocation"]["id"]
    receipt["rows"][1]["sha256"] = "0" * 64
    assert run().returncode != 0
    blocked = json.loads((run_dir / "state.json").read_text())
    assert blocked["currentInvocation"]["id"] != state["currentInvocation"]["id"]
    assert blocked["stages"]["verify_downloads"]["status"] == "failed"
    assert "publish" not in blocked["stages"]
    assert (run_dir / "published.json").read_bytes() == last_published


def test_partial_dispatches_only_explicitly_verified_subset(local_run):
    run, receipt, run_dir, calls, _ = local_run
    receipt.update(download_validation_pass=False, verified_downloaded_count=1, missing_pdf_count=1)
    receipt["rows"][1].update(status="missing", reason="duplicate_current_report")
    outcome = run("--allow-partial-downloads")
    assert outcome.returncode == 0, outcome.stderr
    assert calls.read_text().splitlines() == [receipt["rows"][0]["sha256"]]
    audit = json.loads((run_dir / "workflow_input_audit.json").read_text())
    assert audit["download_validation_pass"] is False and audit["missing_pdf_count"] == 1
    summary = json.loads((run_dir / "summary.json").read_text())
    excluded = next(r for r in summary["reader_results"] if r["report_id"] == receipt["rows"][1]["report_id"])
    assert excluded["reader"]["error"] == "duplicate_current_report"


def test_summary_counts_reader_results_after_quality_checks(local_run):
    run, _, run_dir, _, executable = local_run
    executable.write_text("#!/usr/bin/env python3\nimport json\nprint(json.dumps({'viewpoint':'目标价'}))\n")
    result = run()
    assert result.returncode == 0, result.stderr
    events = [json.loads(line) for line in (run_dir / "events.jsonl").read_text().splitlines()]
    summary, = (event for event in events if event["event"] == "workflow_summary")
    assert summary["reader_success_count"] == 0 and summary["reader_failed_count"] == 2
    assert "reader_success_count | 0" in (run_dir / "run_report.md").read_text()


def test_checks_last_staged_copy_before_releasing_batch(local_run, tmp_path):
    _, receipt, _, _, _ = local_run
    manifest = tmp_path / "receipt.json"
    manifest.write_text(json.dumps(receipt))
    archive = Path(receipt["rows"][0]["archived_pdf"]).parent
    audit_module = WORKFLOW.with_name("huibo_input_audit.mjs")
    script = """
        import fs from 'node:fs';
        import path from 'node:path';
        const [module, file, archiveDir, work] = process.argv.slice(1);
        const {openInputAudit} = await import(module);
        let audit;
        const gate = openInputAudit({date:'2026-11-22', invocationId:'test', validationFile:file,
          archiveDir, save: (result) => { audit = result; }});
        const rows = JSON.parse(fs.readFileSync(file)).rows;
        const items = rows.map(r => ({candidate:{...r, pdf_path:r.archived_pdf}}));
        try {
          gate.prepareInputs(items, c => {
            const dest = path.join(work, c.report_id + '.pdf');
            fs.copyFileSync(c.pdf_path, dest);
            if (c.report_id === rows[1].report_id) fs.appendFileSync(dest, 'changed-after-copy');
            return dest;
          });
        } catch (error) { if (!error.message.includes('reader_input_sha256_mismatch')) throw error; }
        console.log(JSON.stringify(audit));
    """
    result = subprocess.run(["node", "--input-type=module", "-e", script, audit_module.as_uri(),
                             str(manifest), str(archive), str(tmp_path)], capture_output=True, text=True, check=True)
    audit = json.loads(result.stdout)
    assert audit["workflow_input_audit_pass"] is False and audit["verified_input_count"] == 1
    assert "reader_input_sha256_mismatch" in audit["blocking_reasons"][0]


def test_overlapping_runs_cannot_mix_reader_outputs(local_run, tmp_path):
    run, _, run_dir, _, executable = local_run
    entered = tmp_path / "entered-reader"
    release = tmp_path / "release-reader"
    delay = (
        "import pathlib, time\n"
        f"pathlib.Path({str(entered)!r}).touch()\n"
        "deadline = time.monotonic() + 20\n"
        f"while not pathlib.Path({str(release)!r}).exists() and time.monotonic() < deadline: time.sleep(.02)\n"
    )
    executable.write_text(executable.read_text().replace("import hashlib", delay + "import hashlib"))
    with ThreadPoolExecutor(max_workers=1) as pool:
        first = pool.submit(run)
        try:
            deadline = time.monotonic() + 15
            while not entered.exists() and not first.done() and time.monotonic() < deadline:
                time.sleep(.02)
            assert entered.exists()
            active_id = json.loads((run_dir / "state.json").read_text())["currentInvocation"]["id"]
            other = run()
            assert other.returncode != 0 and "workflow_already_running" in other.stderr
            assert json.loads((run_dir / "state.json").read_text())["currentInvocation"]["id"] == active_id
        finally:
            release.touch()
        assert first.result(timeout=30).returncode == 0
    assert json.loads((run_dir / "published.json").read_text())["invocation_id"] == active_id
