"""Unit tests for shared CLI validators, tool helpers, and market_enrich.section_rows."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

import pytest

from api.market_enrich import section_rows
from cli._validators import iso_date_regex, positive_int, positive_int_en, strict_iso_date
from services.monthly_pattern.models import finite_number
from tools._common import emit_error, file_sha256


def test_cli_validators_accept_valid_and_reject_invalid():
    assert positive_int("3") == 3
    assert positive_int_en("7") == 7
    with pytest.raises(argparse.ArgumentTypeError, match="必须为正整数"):
        positive_int("0")
    with pytest.raises(argparse.ArgumentTypeError, match="must be a positive integer"):
        positive_int_en("abc")

    assert strict_iso_date("2026-12-26") == "2026-12-26"
    with pytest.raises(argparse.ArgumentTypeError, match="日期必须为 YYYY-MM-DD"):
        strict_iso_date("20261226")

    assert iso_date_regex("2026-12-26") == "2026-12-26"
    with pytest.raises(argparse.ArgumentTypeError, match="日期须为 YYYY-MM-DD 格式"):
        iso_date_regex("2026/12/26")
    with pytest.raises(argparse.ArgumentTypeError, match="非法日期"):
        iso_date_regex("2026-02-30")


def test_tools_common_emit_error_and_file_sha256(tmp_path: Path, capsys):
    assert emit_error("boom", as_json=True) == 2
    out, err = capsys.readouterr()
    assert json.loads(out) == {"status": "error", "error": "boom"}
    assert err == ""

    assert emit_error("boom", as_json=False) == 2
    out, err = capsys.readouterr()
    assert out == ""
    assert "[失败] boom" in err

    sample = tmp_path / "sample.bin"
    sample.write_bytes(b"tradeSystem")
    assert file_sha256(sample) == hashlib.sha256(b"tradeSystem").hexdigest()


def test_section_rows_and_finite_number():
    assert section_rows(None) == []
    assert section_rows([{"a": 1}, "bad"]) == [{"a": 1}]
    assert section_rows({"data": [{"b": 2}, 3]}) == [{"b": 2}]
    assert section_rows({"data": "bad"}) == []

    assert finite_number("12.5") == 12.5
    assert finite_number(True) is None
    assert finite_number(float("nan")) is None
    assert finite_number(float("inf")) is None
    assert finite_number("x") is None


def test_atomic_write_wrappers_preserve_content_keyword_arg(tmp_path: Path):
    from services import top20_feedback_report
    from services.macro_flash import service as macro_service
    from services.no_new_low import renderer as no_new_low_renderer
    from services.volume_record import service as volume_record_service
    from tools import sector_adjustment_risk, weekly_handwritten_audit

    wrappers = [
        ("volume_record", volume_record_service.atomic_write),
        ("top20", top20_feedback_report.atomic_write),
        ("macro_flash", macro_service._atomic_write),
        ("no_new_low", no_new_low_renderer._atomic_write),
        ("sector_risk", sector_adjustment_risk.atomic),
        ("weekly_audit", weekly_handwritten_audit._atomic_write),
    ]
    for idx, (label, fn) in enumerate(wrappers):
        target = tmp_path / f"{idx}-{label}.txt"
        fn(path=target, content=f"payload-{label}")
        assert target.read_text(encoding="utf-8") == f"payload-{label}"


def test_save_derived_facts_alias_forwards_keyword_only_first_run_id(monkeypatch):
    from services.monthly_pattern import repository

    captured = {}

    def fake_save(conn, rows, *, first_run_id):
        captured["conn"] = conn
        captured["rows"] = rows
        captured["first_run_id"] = first_run_id
        return {"inserted": len(rows), "idempotent": 0}

    monkeypatch.setattr(repository, "save_derived_month_facts", fake_save)
    assert repository.save_derived_facts("CONN", [{"id": 1}], first_run_id="run-1") == {
        "inserted": 1,
        "idempotent": 0,
    }
    assert captured == {"conn": "CONN", "rows": [{"id": 1}], "first_run_id": "run-1"}
    with pytest.raises(TypeError):
        repository.save_derived_facts("CONN", [], "positional-not-allowed")


@pytest.mark.parametrize(
    "module_name",
    (
        "scripts.tools.tradenote_prewrite_qa",
        "scripts.cli.earnings_digest",
        "scripts.cli.research_digest",
        "scripts.services.monthly_pattern.financials",
        "scripts.services.monthly_pattern.market",
        "scripts.services.monthly_pattern.repository",
        "scripts.services.monthly_pattern.valuation",
    ),
)
def test_scripts_package_path_imports_work_from_repo_root(module_name: str):
    import subprocess
    import sys

    repo_root = Path(__file__).resolve().parents[2]
    proc = subprocess.run(
        [sys.executable, "-c", f"import importlib; importlib.import_module({module_name!r})"],
        cwd=repo_root,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert proc.returncode == 0, proc.stderr
