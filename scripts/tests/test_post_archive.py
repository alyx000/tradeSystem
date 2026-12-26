"""utils.post_archive.atomic_text 原子写与中断清理回归测试。"""
from __future__ import annotations

import os
from pathlib import Path
from unittest.mock import patch

import pytest

from utils.post_archive import atomic_text


def test_atomic_text_writes_utf8_and_cleans_tmp(tmp_path: Path):
    target = tmp_path / "nested" / "report.md"
    atomic_text(target, "测试内容\n")
    assert target.read_text(encoding="utf-8") == "测试内容\n"
    assert [p.name for p in target.parent.iterdir()] == ["report.md"]


def test_atomic_text_uses_tmp_suffix_and_preserves_existing_on_interrupt(tmp_path: Path):
    target = tmp_path / "snapshot.json"
    target.write_text('{"old": true}\n', encoding="utf-8")
    observed_src: list[Path] = []

    def interrupt_replace(src, dst):
        observed_src.append(Path(src))
        raise KeyboardInterrupt("simulated interrupt")

    with patch.object(os, "replace", side_effect=interrupt_replace):
        with pytest.raises(KeyboardInterrupt):
            atomic_text(target, '{"new": true}\n')

    assert len(observed_src) == 1
    assert observed_src[0].name.startswith(".snapshot.json.")
    assert observed_src[0].suffix == ".tmp"
    assert not observed_src[0].exists()
    assert target.read_text(encoding="utf-8") == '{"old": true}\n'
    assert [p.name for p in tmp_path.iterdir()] == ["snapshot.json"]


def test_atomic_text_cleans_tmp_on_early_fsync_interrupt(tmp_path: Path):
    target = tmp_path / "early.txt"
    target.write_text("original", encoding="utf-8")

    with patch.object(os, "fsync", side_effect=SystemExit(1)):
        with pytest.raises(SystemExit):
            atomic_text(target, "updated")

    assert target.read_text(encoding="utf-8") == "original"
    assert [p.name for p in tmp_path.iterdir()] == ["early.txt"]


def test_atomic_text_accepts_str_path(tmp_path: Path):
    target = tmp_path / "as-str" / "note.txt"
    atomic_text(str(target), "hello")
    assert target.read_text(encoding="utf-8") == "hello"
