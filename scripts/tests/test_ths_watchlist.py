import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from tools import ths_watchlist as cli


FIRST = "USHA600519"
SECOND = "USZA000001"
TEST_CODE = "USHA510300"


class Frame:
    def __init__(self, rows, group_keys=None):
        self.rows = rows
        metadata = {"status_code": 0, "count": len(rows)}
        if group_keys is not None:
            metadata["group_order"] = list(map(int, group_keys))
        self.attrs = {"thsdk": {"metadata": metadata}}
        self.index = GroupIndex(group_keys if group_keys is not None else range(len(rows)))
        self.index.name = "group_key" if group_keys is not None else None

    def to_dict(self, orient):
        assert orient == "records"
        return self.rows


class GroupIndex(list):
    pass


class FakeSDK:
    def __init__(self, cascade=True):
        self.stocks = [FIRST, SECOND]
        self.groups = {7: ("观察", [FIRST, SECOND]), 9: ("核心", [FIRST]), 20: ("空组", [])}
        self.calls = []
        self.cascade = cascade

    def get_account_watchlist(self, *, timeout):
        return Frame([{"market": code[:4], "code": code[4:], "name": "示例"} for code in self.stocks])

    def get_account_watchlist_groups(self, *, timeout):
        return Frame([
            {"name": name, "securities": [dict(market=code[:4], code=code[4:]) for code in stocks] or None}
            for name, stocks in self.groups.values()
        ], group_keys=list(map(str, self.groups)))

    def remove_account_watchlist_group_securities(self, *, group_id, securities, timeout):
        self.calls.append(("group-remove", group_id, securities))
        self.groups[group_id][1].remove(securities[0])

    def remove_account_watchlist_securities(self, *, securities, timeout):
        self.calls.append(("global-remove", securities))
        code = securities[0]
        self.stocks.remove(code)
        if self.cascade:
            for _, group_stocks in self.groups.values():
                if code in group_stocks:
                    group_stocks.remove(code)

    def add_account_watchlist_securities(self, *, securities, add_to_front, timeout):
        assert add_to_front is False
        self.calls.append(("global-add", securities))
        self.stocks.extend(securities)

    def create_account_watchlist_group(self, *, name, securities, timeout):
        self.calls.append(("create-group", name))
        self.groups[32] = (name, list(securities))

    def add_account_watchlist_group_securities(self, *, group_id, securities, timeout):
        self.calls.append(("group-add", group_id, securities))
        self.groups[group_id][1].extend(securities)

    def delete_account_watchlist_group(self, *, group_id, timeout):
        self.calls.append(("delete-group", group_id))
        del self.groups[group_id]


def args(*values):
    return cli.command_parser().parse_args(values)


def test_list_returns_all_lists_including_empty_groups():
    sdk = FakeSDK()
    data = cli.run_command(args("list", "--json"), sdk)

    assert data["retrieved_at"].endswith("+08:00")
    decoded = json.loads(json.dumps(data))
    assert decoded["watchlist"] == [{"code": FIRST, "name": "示例"}, {"code": SECOND, "name": "示例"}]
    assert [(group["id"], len(group["securities"])) for group in decoded["groups"]] == [
        (7, 2), (9, 1), (20, 0),
    ]
    assert sdk.calls == []


def test_unknown_group_format_fails_instead_of_reporting_empty(monkeypatch):
    sdk = FakeSDK()
    monkeypatch.setattr(sdk, "get_account_watchlist_groups", lambda **_: Frame([{"name": "观察", "id": 7}]))
    with pytest.raises(cli.WatchlistError, match="证券列表字段缺失"):
        cli.read_snapshot(sdk)


def test_incomplete_groups_are_rejected_before_any_mutation(monkeypatch):
    sdk = FakeSDK()
    groups = sdk.get_account_watchlist_groups(timeout=1)
    groups.attrs["thsdk"]["metadata"]["group_order"].append(40)
    monkeypatch.setattr(sdk, "get_account_watchlist_groups", lambda **_: groups)
    with pytest.raises(cli.WatchlistError, match="分组顺序与返回明细不一致"):
        cli.run_command(args("test-removals", "--code", TEST_CODE, "--input-by", "USER", "--apply"), sdk)
    assert sdk.calls == []


def test_group_removal_is_scoped_and_requires_preview():
    sdk = FakeSDK()
    operation = ("remove-from-group", "--code", FIRST, "--group-id", "7", "--input-by", "USER")
    preview = cli.run_command(args(*operation), sdk)
    assert preview["status"] == "preview"
    assert [item["id"] for item in preview["current_groups"]] == [7, 9]
    assert sdk.calls == []

    result = cli.run_command(args(*operation, "--confirm", preview["confirm"]), sdk)
    assert sdk.calls == [("group-remove", 7, [FIRST])]
    assert result["status"] == "verified"
    assert result["in_global_after"] is True
    assert result["group_ids_after"] == (9,)


def test_changed_membership_invalidates_old_preview():
    sdk = FakeSDK()
    operation = ("remove-global", "--code", FIRST, "--input-by", "USER")
    preview = cli.run_command(args(*operation), sdk)
    sdk.groups[20][1].append(FIRST)

    with pytest.raises(cli.WatchlistError, match="重新预览"):
        cli.run_command(args(*operation, "--confirm", preview["confirm"]), sdk)
    assert sdk.calls == []


@pytest.mark.parametrize("cascade", [True, False])
def test_global_removal_reports_what_happened_to_group_membership(cascade):
    sdk = FakeSDK(cascade=cascade)
    operation = ("remove-global", "--code", FIRST, "--input-by", "USER")
    preview = cli.run_command(args(*operation), sdk)

    result = cli.run_command(args(*operation, "--confirm", preview["confirm"]), sdk)
    assert sdk.calls == [("global-remove", [FIRST])]
    assert result["in_global_after"] is False
    assert result["group_ids_after"] == (() if cascade else (7, 9))
    assert sdk.groups[7][1] == ([SECOND] if cascade else [FIRST, SECOND])


def test_unknown_write_outcome_does_not_repeat_the_write(monkeypatch):
    sdk = FakeSDK()
    before = cli.read_snapshot(sdk)

    def timeout_without_change(**kwargs):
        sdk.calls.append("timed out")
        raise TimeoutError

    monkeypatch.setattr(sdk, "remove_account_watchlist_securities", timeout_without_change)
    monkeypatch.setattr(cli.time, "sleep", lambda seconds: None)
    with pytest.raises(cli.WatchlistError, match="远端结果未能核验"):
        cli.execute_delete(sdk, before, "remove-global", FIRST)
    assert sdk.calls == ["timed out"]


def test_timeout_after_remote_commit_is_verified_by_reads(monkeypatch):
    sdk = FakeSDK()
    before = cli.read_snapshot(sdk)
    remove = sdk.remove_account_watchlist_securities

    def timeout_after_write(**kwargs):
        remove(**kwargs)
        raise TimeoutError

    monkeypatch.setattr(sdk, "remove_account_watchlist_securities", timeout_after_write)
    assert cli.execute_delete(sdk, before, "remove-global", FIRST).watchlist == (cli.Security(SECOND),)
    assert sdk.calls == [("global-remove", [FIRST])]


@pytest.mark.parametrize("cascade", [True, False])
def test_test_only_mutates_and_cleans_up_its_own_data(cascade):
    sdk = FakeSDK(cascade=cascade)
    before = cli.read_snapshot(sdk)
    operation = ("test-removals", "--code", TEST_CODE, "--input-by", "USER")
    assert cli.run_command(args(*operation), sdk)["status"] == "test_preview"
    assert sdk.calls == []

    result = cli.run_command(args(*operation, "--apply"), sdk)
    assert result["status"] == "test_verified"
    assert result["global_delete_also_removed_from_test_group"] is cascade
    assert cli.read_snapshot(sdk) == before
    assert [call[0] for call in sdk.calls] == [
        "global-add", "create-group", "group-remove", "group-add", "global-remove", "delete-group",
    ]
    assert sdk.calls[2] == ("group-remove", 32, [TEST_CODE])
    assert sdk.calls[4] == ("global-remove", [TEST_CODE])
    assert sdk.calls[5] == ("delete-group", 32)


def test_existing_group_member_cannot_be_used_as_test_stock():
    sdk = FakeSDK()
    sdk.groups[20][1].append(TEST_CODE)
    with pytest.raises(cli.WatchlistError, match="测试标的已在"):
        cli.run_command(args("test-removals", "--code", TEST_CODE, "--input-by", "USER", "--apply"), sdk)
    assert sdk.calls == []


def test_failed_isolated_test_cleans_only_its_fixture(monkeypatch):
    sdk = FakeSDK()
    before = cli.read_snapshot(sdk)
    monkeypatch.setattr(cli.time, "sleep", lambda seconds: None)

    def fail_group_create(**kwargs):
        raise TimeoutError

    monkeypatch.setattr(sdk, "create_account_watchlist_group", fail_group_create)
    with pytest.raises(cli.WatchlistError, match="测试数据已清理"):
        cli.run_command(args("test-removals", "--code", TEST_CODE, "--input-by", "USER", "--apply"), sdk)
    assert sdk.calls == [("global-add", [TEST_CODE]), ("global-remove", [TEST_CODE])]
    assert cli.read_snapshot(sdk) == before


def test_sdk_branch_ignores_environment_overrides(monkeypatch):
    monkeypatch.setattr(cli, "RUNTIME", Path(cli.sys.prefix))
    monkeypatch.setattr(cli.metadata, "version", lambda _: cli.SDK_VERSION)
    overrides = ("THS_USERNAME", "THS_PASSWORD", "THS_MAC", "THSDK_RUNTIME_PATH")
    for variable in overrides:
        monkeypatch.setenv(variable, "test-only")

    def inspect_env(_):
        assert all(variable not in cli.os.environ for variable in overrides)
        return {"status": "ok"}

    monkeypatch.setattr(cli, "with_account", inspect_env)
    assert cli.main(["login", "--input-by", "USER"]) == 0


def test_session_permissions_and_noninteractive_handling(tmp_path, monkeypatch):
    sdk = FakeSDK()
    temp_account = SimpleNamespace(acquire_temporary_account=lambda: pytest.fail("不得用游客账号"))
    sdk._temporary_accounts = temp_account
    sdk.auth_qrcode = lambda: pytest.fail("非交互命令不得触发扫码")
    sdk.auth = lambda: temp_account.acquire_temporary_account()
    monkeypatch.setitem(cli.sys.modules, "thsdk", sdk)
    monkeypatch.setattr(cli, "PROFILE", tmp_path)
    monkeypatch.setattr(cli.os, "chdir", lambda path: None)
    monkeypatch.setattr(cli.os, "umask", lambda mask: None)
    real_path = Path
    monkeypatch.setattr(cli, "Path", lambda name: tmp_path / name if name in (".lock", "account.session") else real_path(name))
    with pytest.raises(cli.WatchlistError, match="没有同花顺账号会话"):
        cli.with_account(args("list"))
    session = tmp_path / "account.session"
    session.write_text("fake session")
    session.chmod(0o644)
    with pytest.raises(cli.WatchlistError, match="仅当前用户"):
        cli.with_account(args("list"))
    session.chmod(0o600)
    with pytest.raises(cli.WatchlistError, match="会话已失效"):
        cli.with_account(args("list"))
    assert sdk.calls == []
