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
