"""bottom-rebreak launchd 包装与调度契约。"""
from __future__ import annotations

import json
import os
import plistlib
import re
import subprocess
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
RUNNER = REPO_ROOT / "deploy/launchd/bottom-rebreak-runner.sh"
PRODUCTION_RUNNER = Path("/Users/alyx/tradeSystem/deploy/launchd/bottom-rebreak-runner.sh")
PLIST = REPO_ROOT / "deploy/launchd/com.alyx.tradesystem.bottom-rebreak.plist"


class TestRunner:
    def test_exists_and_executable(self):
        assert RUNNER.exists()
        assert os.access(RUNNER, os.X_OK)

    def test_shell_syntax(self):
        subprocess.run(["bash", "-n", str(RUNNER)], check=True)

    def test_runtime_contract(self):
        text = RUNNER.read_text(encoding="utf-8")
        assert 'export PATH="$HOME/.local/bin:' in text
        assert 'cd "$REPO_ROOT"' in text
        assert 'source "$REPO_ROOT/scripts/.env"' in text
        assert 'source "$HOME/.config/tradeSystem.env"' in text
        assert "exec ./scripts/project-python scripts/main.py bottom-rebreak daily" in text

    def test_env_is_exported_and_credentials_are_redacted(self):
        text = RUNNER.read_text(encoding="utf-8")
        start, end = text.index("set -a"), text.index("set +a")
        assert start < text.index('source "$REPO_ROOT/scripts/.env"') < end
        assert start < text.index('source "$HOME/.config/tradeSystem.env"') < end
        for variable in ("DINGTALK_WEBHOOK_TOKEN", "DINGTALK_WEBHOOK_SECRET", "TUSHARE_TOKEN"):
            assert f"${{{variable}:+set}}" in text
            assert f'echo "{variable}=${variable}"' not in text


class TestPlist:
    def _load(self) -> dict:
        return plistlib.loads(PLIST.read_bytes())

    def test_valid_and_fixed_production_path(self):
        subprocess.run(["plutil", "-lint", str(PLIST)], check=True, capture_output=True, text=True)
        data = self._load()
        assert data["Label"] == "com.alyx.tradesystem.bottom-rebreak"
        assert data["ProgramArguments"] == [str(PRODUCTION_RUNNER)]

    def test_weekdays_at_2045(self):
        intervals = self._load()["StartCalendarInterval"]
        assert sorted(item["Weekday"] for item in intervals) == [1, 2, 3, 4, 5]
        assert {(item["Hour"], item["Minute"]) for item in intervals} == {(20, 45)}

    def test_no_run_at_load_and_logs_merged(self):
        data = self._load()
        assert data["RunAtLoad"] is False
        assert data["StandardOutPath"] == data["StandardErrorPath"] == "/tmp/tradesystem-bottom-rebreak.log"
        assert re.search(r"Sleep policy:", PLIST.read_text(encoding="utf-8"))


def _load_via_plutil(path: Path) -> dict:
    output = subprocess.run(
        ["plutil", "-convert", "json", "-o", "-", str(path)],
        capture_output=True, text=True, check=True,
    )
    return json.loads(output.stdout)


def test_schedule_does_not_collide_with_siblings():
    mine = (20, 45)
    checked = 0
    for path in sorted((REPO_ROOT / "deploy/launchd").glob("com.alyx.tradesystem.*.plist")):
        if path == PLIST:
            continue
        raw = _load_via_plutil(path).get("StartCalendarInterval")
        if raw is None:
            continue
        checked += 1
        for item in raw if isinstance(raw, list) else [raw]:
            assert (item.get("Hour"), item.get("Minute")) != mine, f"{path.name} 与新任务同槽"
    assert checked > 0
