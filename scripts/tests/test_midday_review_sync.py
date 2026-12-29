"""午间同步仅使用临时缓存及模拟 Drive。"""
import hashlib
import importlib.util
import json
import plistlib
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
DEPLOY = ROOT / "deploy/launchd"


def owner_only():
    return {
        "owners": [{"me": True, "permissionId": "self"}],
        "permissions": [{"type": "user", "role": "owner", "id": "self"}],
    }


@pytest.fixture
def sync(tmp_path, monkeypatch):
    path = ROOT / ".agents/skills/review-and-plan/scripts/sync_midday_gdrive.py"
    spec = importlib.util.spec_from_file_location("midday", path)
    mod = importlib.util.module_from_spec(spec)
    monkeypatch.setattr(sys, "path", sys.path.copy())
    spec.loader.exec_module(mod)
    monkeypatch.setattr(sys, "argv", [str(path), "--input-by", "launchd"])
    mod.LOCAL_CACHE_PATH = tmp_path / "latest.md"
    mod._today_shanghai = lambda: "2026-12-23"
    mod._in_midday_window = lambda day: True
    mod._check_is_trading_day = lambda day: (True, "sqlite_trade_calendar")
    mod._collect_midday_packet = lambda day, slot: f"目标日 {day} (切片 {slot})"
    mod._verify_private_folder = lambda *a, **kw: {**owner_only(), "name": mod.DEFAULT_FOLDER_NAME}
    mod._list_folder_files = lambda *a, **kw: {mod.DEFAULT_REMOTE_NAME: [{"id": "existing"}]}
    mod._run_cli = lambda *a, **kw: pytest.fail("unexpected metadata read")
    mod._sync_one_drive_file = lambda **kw: pytest.fail("unexpected upload")
    return mod


def test_schedule():
    cfg = plistlib.loads((DEPLOY / "com.alyx.tradesystem.midday-review-sync.plist").read_bytes())
    assert cfg["RunAtLoad"] is False
    assert cfg["StartCalendarInterval"] == [dict(Weekday=d, Hour=12, Minute=10) for d in range(1, 6)]
    runner = (DEPLOY / "midday-review-sync-runner.sh").read_text()
    assert "antigravity/plugin_bin/gdrive" in runner and "--input-by launchd" in runner


@pytest.mark.parametrize("guard,rc", [((False, "sqlite_trade_calendar"), 0), ((True, "weekday_fallback"), 1)])
def test_calendar(sync, guard, rc):
    sync._check_is_trading_day = lambda day: guard
    sync._collect_midday_packet = lambda *a: pytest.fail("unexpected collection")
    assert sync.main() == rc


@pytest.mark.parametrize("packet", ["目标日 2026-12-22 (切片 11:30)", "目标日 2026-12-23 (切片 11:30) fundKey"])
def test_reject_invalid_packet(sync, packet):
    sync._collect_midday_packet = lambda *a: packet
    assert sync.main() == 1
    assert not sync.LOCAL_CACHE_PATH.exists()


def test_local(sync, capsys):
    sys.argv[2:] = ["USER", "--skip-drive"]
    sync._verify_private_folder = lambda *a, **kw: pytest.fail("unexpected Drive access")
    assert sync.main() == 0
    assert json.loads(capsys.readouterr().out)["input_by"] == "USER"
    assert "2026-12-23 11:30" in sync.LOCAL_CACHE_PATH.read_text()
    assert sync.LOCAL_CACHE_PATH.stat().st_mode & 0o777 == 0o600


def test_late_wake(sync):
    sync._in_midday_window = lambda day: False
    sync._verify_private_folder = lambda *a, **kw: pytest.fail("late Drive access")
    assert sync.main() == 1
    assert not sync.LOCAL_CACHE_PATH.exists()


def test_private_folder_required(sync):
    sync._verify_private_folder = lambda *a, **kw: {"name": sync.DEFAULT_FOLDER_NAME}
    assert sync.main() == 1
    assert not sync.LOCAL_CACHE_PATH.exists()


def test_window_ends_during_collection(sync):
    checks = iter([True, False])
    sync._in_midday_window = lambda day: next(checks)
    sync._list_folder_files = lambda *a, **kw: {}
    assert sync.main() == 1
    assert sync.LOCAL_CACHE_PATH.exists()


def metadata(sync):
    b = sync.LOCAL_CACHE_PATH.read_bytes()
    return {**owner_only(), "id": "existing", "name": sync.DEFAULT_REMOTE_NAME, "trashed": False,
            "mimeType": "text/markdown", "parents": [sync.DEFAULT_FOLDER_ID],
            "size": str(len(b)), "sha256Checksum": hashlib.sha256(b).hexdigest()}


def test_update_same_id(sync, monkeypatch):
    helper = sys.modules["sync_review_gdrive"]
    calls = []

    def fake_cli(binary, args, **kw):
        calls.append(args[:3])
        return json.dumps(metadata(sync))

    sync._run_cli = fake_cli
    monkeypatch.setattr(helper, "_run_cli", fake_cli)
    sync._sync_one_drive_file = helper._sync_one_drive_file
    assert sync.main() == 0
    assert calls == [["readonly", "info", "existing"], ["mutate", "update", "existing"], ["readonly", "info", "existing"]]


@pytest.mark.parametrize("shared", [None, True, False])
def test_update_private_only(sync, shared):
    sync._run_cli = lambda *a, **kw: json.dumps(dict(metadata(sync), shared=shared))
    calls = []
    sync._sync_one_drive_file = lambda **kw: calls.append(kw) or {"file_id": "existing"}
    assert sync.main() == (0 if shared is False else 1)
    assert len(calls) == int(shared is False)
    if calls:
        assert calls[0]["existing_by_name"][sync.DEFAULT_REMOTE_NAME] == [{"id": "existing"}]


@pytest.mark.parametrize("change", [
    {"shared": True}, {"shared": None}, {"permissions": []}, {"owners": []},
    {"owners": [{"me": False, "permissionId": "self"}]},
    {"owners": [{"me": True, "permissionId": "another"}]},
    {"permissions": [{"id": "self", "role": "writer", "type": "user"}]},
    {"shared": False, "permissions": owner_only()["permissions"] + [{"type": "anyone", "role": "reader"}]},
    {"permissions": [{"id": "self", "type": "user", "role": "owner", "deleted": True}]},
])
def test_unverified_access_denied(sync, change):
    assert not sync._private_to_me({**owner_only(), **change})


@pytest.mark.parametrize("change", [{"sha256Checksum": None}, {"size": "0"}, {"id": "other"},
                                    {"shared": True}, {"parents": []}, {"trashed": True}])
def test_post_write_requires_matching_private_content(sync, change, capsys):
    written = []
    sync._sync_one_drive_file = lambda **kw: written.append(True) or {"file_id": "existing"}
    sync._run_cli = lambda *a, **kw: json.dumps({**metadata(sync), **(change if written else {})})
    assert sync.main() == 1 and written == [True]
    assert '"synced"' not in capsys.readouterr().out


def test_local_cache_rejects_link(sync, tmp_path):
    target = tmp_path / "keep"
    target.write_text("original")
    sync.LOCAL_CACHE_PATH.symlink_to(target)
    assert sync.main() == 1
    assert target.read_text() == "original"


def test_private_cache_refuses_a_symbolic_link(sync, tmp_path):
    sys.argv[2:] = ["USER", "--skip-drive"]
    original = tmp_path / "previous.md"
    original.write_text("saved")
    sync.LOCAL_CACHE_PATH.parent.mkdir(exist_ok=True, parents=True)
    sync.LOCAL_CACHE_PATH.symlink_to(original)
    sync._verify_private_folder = lambda *a, **kw: pytest.fail("unexpected Drive access")
    assert sync.main() == 1
    assert original.read_text() == "saved"


def test_duplicate_names_block_before_lookup_or_upload(sync):
    sync._list_folder_files = lambda *a, **kw: {
        sync.DEFAULT_REMOTE_NAME: [{"id": "existing"}, {"id": "duplicate"}],
    }
    assert sync.main() == 1


@pytest.mark.parametrize("change", [{"id": "other"}, {"trashed": None}, {"shared": True}])
def test_file_identity_checked_before_update(sync, change):
    sync._run_cli = lambda *a, **kw: json.dumps({**metadata(sync), **change})
    assert sync.main() == 1


def test_mismatched_update_receipt_never_reports_success(sync, capsys):
    written = []
    sync._run_cli = lambda *a, **kw: json.dumps(metadata(sync))
    sync._sync_one_drive_file = lambda **kw: written.append(True) or {"file_id": "other"}
    assert sync.main() == 1 and written == [True]
    assert '"synced"' not in capsys.readouterr().out


@pytest.mark.parametrize("listing", ["", "null", "{}", '{"files":[]}', "[null]", "[{}]",
                                     '[{"name":"other","trashed":null}]'])
def test_invalid_directory_never_starts_an_upload(sync, monkeypatch, listing):
    helper = sys.modules["sync_review_gdrive"]
    sync._list_folder_files = helper._list_folder_files
    monkeypatch.setattr(helper, "_run_cli", lambda *a, **kw: listing)
    assert sync.main() == 1


@pytest.mark.parametrize("reply", ["", "{}", "null", '{"id":null}', '{"id":false}', "unreadable"])
def test_empty_update_receipt_cannot_reuse_the_old_id(sync, monkeypatch, reply, capsys):
    helper = sys.modules["sync_review_gdrive"]
    sync._run_cli = lambda *a, **kw: json.dumps(metadata(sync))
    calls = []
    def fake_update(binary, args, **kw):
        calls.append(args[:3])
        return reply
    monkeypatch.setattr(helper, "_run_cli", fake_update)
    sync._sync_one_drive_file = helper._sync_one_drive_file
    assert sync.main() == 1
    assert calls == [["mutate", "update", "existing"]]
    assert '"synced"' not in capsys.readouterr().out


def test_verified_empty_directory_allows_one_upload(sync, monkeypatch):
    helper = sys.modules["sync_review_gdrive"]
    calls = []
    def fake_cli(binary, args, **kw):
        calls.append(args[1])
        if args[1] == "ls":
            return "[]"
        return json.dumps(metadata(sync))
    monkeypatch.setattr(helper, "_run_cli", fake_cli)
    sync._run_cli = fake_cli
    sync._list_folder_files = helper._list_folder_files
    sync._sync_one_drive_file = helper._sync_one_drive_file
    assert sync.main() == 0
    assert calls == ["ls", "upload", "info"]
