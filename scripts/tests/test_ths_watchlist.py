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


@pytest.fixture
def groups_only_sdk(monkeypatch):
    sdk = FakeSDK()

    def unavailable(**_):
        pytest.fail("分组模式不应调用全局自选接口")

    monkeypatch.setattr(sdk, "get_account_watchlist", unavailable)
    return sdk


def test_groups_only_lists_exact_requested_names(groups_only_sdk):
    query = args("list", "--groups-only", "--group-name", "空组", "--group-name", "观察", "--group-name", "核")
    result = cli.run_command(query, groups_only_sdk)

    assert result["scope"] == "groups"
    assert result["watchlist"] is None
    assert [(g["id"], g["name"]) for g in result["groups"]] == [(7, "观察"), (20, "空组")]
    assert [s["code"] for s in result["groups"][0]["securities"]] == [FIRST, SECOND]
    assert groups_only_sdk.calls == []


def test_groups_only_preview_confirm_and_readback(groups_only_sdk):
    operation = ("remove-from-group", "--groups-only", "--group-id", "7", "--code", FIRST, "--input-by", "USER")
    preview = cli.run_command(args(*operation), groups_only_sdk)
    assert preview["scope"] == "groups"
    assert preview["status"] == "preview"
    assert preview["in_global_watchlist"] is None
    assert preview["current_groups"] == [{"id": 7, "name": "观察"}, {"id": 9, "name": "核心"}]
    assert groups_only_sdk.calls == []

    receipt = cli.run_command(args(*operation, "--confirm", preview["confirm"]), groups_only_sdk)
    assert receipt["status"] == "verified"
    assert receipt["scope"] == "groups"
    assert receipt["in_global_after"] is None
    assert receipt["group_ids_after"] == (9,)
    assert groups_only_sdk.stocks == [FIRST, SECOND]
    assert groups_only_sdk.calls == [("group-remove", 7, [FIRST])]


def test_groups_only_preview_lapses_when_group_order_changes(groups_only_sdk):
    operation = ("remove-from-group", "--groups-only", "--group-id", "7", "--code", FIRST, "--input-by", "USER")
    preview = cli.run_command(args(*operation), groups_only_sdk)
    groups_only_sdk.groups[7][1].reverse()
    with pytest.raises(cli.WatchlistError, match="重新预览"):
        cli.run_command(args(*operation, "--confirm", preview["confirm"]), groups_only_sdk)
    assert groups_only_sdk.calls == []


def test_groups_only_rejects_duplicate_target_name(groups_only_sdk):
    groups_only_sdk.groups[20] = ("观察", [])
    operation = ("remove-from-group", "--groups-only", "--group-id", "7", "--code", FIRST, "--input-by", "USER")
    with pytest.raises(cli.WatchlistError, match="目标分组名称不唯一"):
        cli.run_command(args(*operation), groups_only_sdk)
    assert groups_only_sdk.calls == []


def test_normal_and_groups_only_confirmation_values_are_not_interchangeable():
    sdk = FakeSDK()
    operation = ("remove-from-group", "--group-id", "7", "--code", FIRST, "--input-by", "USER")
    preview = cli.run_command(args(*operation), sdk)
    with pytest.raises(cli.WatchlistError, match="重新预览"):
        cli.run_command(args(*operation, "--groups-only", "--confirm", preview["confirm"]), sdk)
    assert sdk.calls == []


def test_groups_only_does_not_certify_unexpected_group_changes(groups_only_sdk, monkeypatch):
    sdk = groups_only_sdk
    operation = ("remove-from-group", "--groups-only", "--group-id", "7", "--code", FIRST, "--input-by", "USER")
    preview = cli.run_command(args(*operation), sdk)
    remove = sdk.remove_account_watchlist_group_securities

    def inconsistent_readback(**kwargs):
        remove(**kwargs)
        sdk.groups[9][1].clear()
        raise TimeoutError

    monkeypatch.setattr(sdk, "remove_account_watchlist_group_securities", inconsistent_readback)
    monkeypatch.setattr(cli.time, "sleep", lambda _: None)
    with pytest.raises(cli.WatchlistError, match="远端结果未能核验"):
        cli.run_command(args(*operation, "--confirm", preview["confirm"]), sdk)
    assert sdk.calls == [("group-remove", 7, [FIRST])]


def test_global_removal_rejects_groups_only_option():
    with pytest.raises(SystemExit) as exc:
        args("remove-global", "--groups-only", "--code", FIRST, "--input-by", "USER")
    assert exc.value.code == 2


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


@pytest.mark.parametrize("bad", ["status", "count", "id", "truncated"])
def test_group_only_rejects_inconsistent_source(groups_only_sdk, monkeypatch, bad):
    sdk = groups_only_sdk
    snapshot = sdk.get_account_watchlist_groups(timeout=1)
    metadata = snapshot.attrs["thsdk"]["metadata"]
    if bad == "status":
        metadata["status_code"] = 1
    elif bad == "count":
        metadata["count"] += 1
    elif bad == "id":
        snapshot.rows[0].update(id=7, group_id=8)
    else:
        snapshot.index.pop()
    monkeypatch.setattr(sdk, "get_account_watchlist_groups", lambda **_: snapshot)
    with pytest.raises(cli.WatchlistError):
        cli.run_command(args("remove-from-group", "--groups-only", "--group-id", "7",
                             "--code", FIRST, "--input-by", "USER"), sdk)
    assert sdk.calls == []


SORT = ("sort-emotion", "--date", "2026-12-11", "--group-id", "9", "--input-by", "USER")


@pytest.fixture
def emotion_sdk(groups_only_sdk, monkeypatch):
    sdk = groups_only_sdk
    sdk.groups[9] = ("情绪核心", [FIRST, SECOND])
    def write(*, group_id, securities, timeout):
        sdk.calls.append((group_id, list(securities)))
        sdk.groups[group_id][1][:] = securities
    sdk.replace_account_watchlist_group_securities = write
    monkeypatch.setattr(cli, "emotion_ranking", lambda day, codes: {
        "dates": ["20261211", "20261204", "20261127", "20261113"],
        "ranking": [{"code": SECOND}, {"code": FIRST}],
    })
    return sdk


def test_emotion_only_verified_and_idempotent(emotion_sdk):
    sdk = emotion_sdk
    preview = cli.run_command(args(*SORT), sdk)
    assert preview["status"] == "preview" and sdk.calls == []
    assert preview["before"] == [FIRST, SECOND] and preview["after"] == [SECOND, FIRST]
    result = cli.run_command(args(*SORT, "--confirm", preview["confirm"]), sdk)
    assert result["status"] == "verified" and "confirm" not in result
    assert cli.run_command(args(*SORT), sdk)["status"] == "unchanged"
    assert sdk.calls == [(9, [SECOND, FIRST])]
    assert list(sdk.groups) == [7, 9, 20] and sdk.groups[7][1] == sdk.stocks == [FIRST, SECOND]


@pytest.mark.parametrize("change", ["move", "wrong", "duplicate", "new", "replace", "date", "operator"])
def test_emotion_stale_or_invalid_plan_rejected(emotion_sdk, change):
    sdk = emotion_sdk
    token = cli.run_command(args(*SORT), sdk)["confirm"]
    command = args(*SORT, "--confirm", token)
    if change == "move":
        sdk.groups[7] = sdk.groups.pop(7)
    elif change == "wrong":
        command.group_id = 7
    elif change == "duplicate":
        sdk.groups[20] = ("情绪核心", [])
    elif change == "new":
        sdk.groups[9][1].append(TEST_CODE)
    elif change == "replace":
        sdk.groups[9][1][0] = TEST_CODE
    elif change == "date":
        command.date = "2026-12-10"
    else:
        command.input_by = "other"
    with pytest.raises(cli.WatchlistError):
        cli.run_command(command, sdk)
    assert not sdk.calls


@pytest.mark.parametrize("unchanged", [True, False])
def test_emotion_drift_during_market_request(emotion_sdk, monkeypatch, unchanged):
    if unchanged:
        emotion_sdk.groups[9][1].reverse()
        command = args(*SORT)
    else:
        token = cli.run_command(args(*SORT), emotion_sdk)["confirm"]
        command = args(*SORT, "--confirm", token)
    original = cli.emotion_ranking
    def drift(day, codes):
        emotion_sdk.groups[9][1].append(TEST_CODE)
        return original(day, codes)
    monkeypatch.setattr(cli, "emotion_ranking", drift)
    with pytest.raises(cli.WatchlistError, match="名单变化"):
        cli.run_command(command, emotion_sdk)
    assert not emotion_sdk.calls


@pytest.mark.parametrize("outcome", ["timeout", "not_saved", "other_group"])
def test_emotion_ambiguous_write_never_replayed(emotion_sdk, outcome, monkeypatch):
    sdk = emotion_sdk
    token = cli.run_command(args(*SORT), sdk)["confirm"]
    monkeypatch.setattr(cli.time, "sleep", lambda _: None)
    original = sdk.replace_account_watchlist_group_securities
    def write(**kwargs):
        original(**kwargs)
        if outcome == "timeout":
            raise TimeoutError()
        sdk.groups[9 if outcome == "not_saved" else 7][1].reverse()
    sdk.replace_account_watchlist_group_securities = write
    command = args(*SORT, "--confirm", token)
    if outcome == "timeout":
        assert cli.run_command(command, sdk)["status"] == "verified"
    else:
        with pytest.raises(cli.WatchlistError, match="远端结果未能核验"):
            cli.run_command(command, sdk)
    assert len(sdk.calls) == 1


def test_emotion_adjusted_stable_ties_and_fixed_bond():
    from tools.ths_emotion_rank import rank
    days = ["20261211", "20261204", "20261127", "20261113"]
    names, quotes, factors, codes = {}, [], [], []
    for i, values in enumerate([(10, 10, 10, 10), (10, 10, 9, 10), (10, 10, 9, 9),
                                (10, 10, 9, 9), (5, 9, 20, 20)]):
        symbol = f"60000{i}.SH"
        names[symbol] = str(i)
        codes.append(f"USHA60000{i}")
        for j, value in enumerate(values):
            key = dict(ts_code=symbol, trade_date=days[j])
            quotes.append(dict(key, close=value, vol=10))
            factors.append(dict(key, adj_factor=2 if i == 4 and j == 0 else 1))
    rows = rank([codes[0], "USHD111012", *codes[1:]], days, names, quotes, factors)
    assert [r["code"] for r in rows] == [codes[4], "USHD111012", codes[2], codes[3], codes[1], codes[0]]
    assert rows[0]["pct_5_10_20"] == [11.111111, -50, -50]
    with pytest.raises(KeyError):
        rank(codes, days, names, quotes, factors[:-1])
    with pytest.raises(ValueError):
        rank(codes, days, names, quotes + quotes[:1], factors)
    quotes[0]["vol"] = 0
    with pytest.raises(ValueError):
        rank(codes, days, names, quotes, factors)


def test_emotion_calendar_open_days_only():
    from datetime import date, datetime, timedelta
    from tools.ths_emotion_rank import anchors
    now = datetime(2026, 12, 13, 19)
    dates = [now.date() - timedelta(days=i) for i in range(71)]
    rows = [{"cal_date": d.strftime("%Y%m%d"), "is_open": int(d.weekday() < 5)} for d in dates]
    pro = SimpleNamespace(trade_cal=lambda **kwargs: Frame(rows))
    day = date(2026, 12, 11)
    assert anchors(pro, day, now) == ["20261211", "20261204", "20261127", "20261113"]
    with pytest.raises(ValueError):
        anchors(pro, day - timedelta(days=1), now)
    rows.pop()
    with pytest.raises(ValueError):
        anchors(pro, day, now)


@pytest.mark.parametrize("outcome", ["ok", "timeout", "no_session", "bad_session", "unknown", "unusable"])
def test_qr_login_isolated_and_verified(tmp_path, monkeypatch, outcome):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cli, "PROFILE", tmp_path)
    old = tmp_path / "account.session"
    old.write_text("old")
    old.chmod(0o600)

    def scan():
        assert Path.cwd().parent == tmp_path
        session = Path("account.session")
        assert not session.exists()
        if outcome in ("timeout", "unknown"):
            cause = RuntimeError("private-value")
            cause.code = "timeout" if outcome == "timeout" else "private-value"
            raise RuntimeError("private-value") from cause
        if outcome != "no_session":
            session.write_text("new")
            session.chmod(0o644 if outcome == "bad_session" else 0o600)
        return True

    def verify():
        assert old.read_text() == "old"
        assert Path("account.session").read_text() == "new"
        if outcome == "unusable":
            raise cli.WatchlistError("会话无法复用")

    monkeypatch.setattr(cli, "verify_session", verify)
    if outcome == "ok":
        cli.fresh_login(SimpleNamespace(auth_qrcode=scan))
    else:
        with pytest.raises(cli.WatchlistError) as exc:
            cli.fresh_login(SimpleNamespace(auth_qrcode=scan))
        assert "private-value" not in str(exc.value)
        if outcome == "timeout":
            assert "超时" in str(exc.value)
    assert Path.cwd() == tmp_path
    assert old.read_text() == ("new" if outcome == "ok" else "old")
    assert list(tmp_path.iterdir()) == [old]


def test_refuse_login_without_terminal(monkeypatch):
    monkeypatch.setattr(cli.sys.stdin, "isatty", lambda: False)
    monkeypatch.setitem(cli.sys.modules, "thsdk", SimpleNamespace(_temporary_accounts=None))
    with pytest.raises(cli.WatchlistError, match="本地终端"):
        cli.with_account(args("login", "--input-by", "USER"))


@pytest.mark.parametrize("case", ["ok", "guest", "denied", "timeout", "early_exit", "exit_marker"])
def test_session_probe_rejects_guest_errors_and_timeouts(case, monkeypatch):
    def fake_run(command, **kw):
        assert command[:3] == [cli.sys.executable, "-I", "-c"]
        assert kw["stdin"] == kw["stdout"] == kw["stderr"] == cli.subprocess.DEVNULL
        assert set(kw["env"]) == {"PATH", "TMPDIR"}
        if case == "timeout":
            raise cli.subprocess.TimeoutExpired(command, kw["timeout"])
        temporary = SimpleNamespace(acquire_temporary_account=lambda: pytest.fail("禁止游客回退"))

        def auth():
            if case in ("early_exit", "exit_marker"):
                raise SystemExit(0 if case == "early_exit" else 42)
            if case == "guest":
                return temporary.acquire_temporary_account()
            return case == "ok"

        monkeypatch.setitem(cli.sys.modules, "thsdk", SimpleNamespace(
            auth=auth, _temporary_accounts=temporary,
        ))
        with pytest.raises(SystemExit) as stopped:
            exec(command[3], {})
        return SimpleNamespace(returncode=stopped.value.code)

    monkeypatch.setattr(cli.subprocess, "run", fake_run)
    if case == "ok":
        cli.verify_session()
    else:
        with pytest.raises(cli.WatchlistError, match="原会话未替换"):
            cli.verify_session()


def test_runtime_keeps_existing_legacy_install_and_never_falls_back_from_incomplete_new(tmp_path):
    assert cli.watchlist_runtime(tmp_path) == (tmp_path / "ths-watchlist", "2.0.2")
    latest = tmp_path / "ths-watchlist-2.0.5"
    latest.mkdir()
    assert cli.watchlist_runtime(tmp_path) == (latest, "2.0.5")
    latest.rmdir()
    latest.symlink_to(tmp_path / "missing")
    assert cli.watchlist_runtime(tmp_path) == (latest, "2.0.5")


class RecordsSDK:
    """2.0.5 的自选快照，映射顺序刻意与 group_order 不同。"""
    def __init__(self):
        self.base = FakeSDK()

    def watchlist(self, *, timeout):
        return SimpleNamespace(status_code=0, count=len(self.base.stocks), securities=list(self.base.stocks))

    def watchlist_groups(self, *, timeout):
        return SimpleNamespace(group_order=list(self.base.groups), groups={
            key: SimpleNamespace(id=key, name=name, securities=list(stocks) or None)
            for key, (name, stocks) in reversed(self.base.groups.items())
        })

    def remove_watchlist_group_securities(self, **kwargs):
        return self.base.remove_account_watchlist_group_securities(**kwargs)

    def remove_watchlist_securities(self, **kwargs):
        return self.base.remove_account_watchlist_securities(**kwargs)

    def add_watchlist_securities(self, **kwargs):
        return self.base.add_account_watchlist_securities(**kwargs)

    def add_watchlist_group_securities(self, **kwargs):
        return self.base.add_account_watchlist_group_securities(**kwargs)

    def create_watchlist_group(self, **kwargs):
        return self.base.create_account_watchlist_group(**kwargs)

    def delete_watchlist_group(self, **kwargs):
        return self.base.delete_account_watchlist_group(**kwargs)

    def replace_watchlist_group_securities(self, *, group_id, securities, timeout):
        self.base.calls.append(("replace", group_id, securities))
        self.base.groups[group_id][1][:] = securities


def test_records_sdk_preserves_order_preview_scope_and_verified_removal():
    sdk = RecordsSDK()
    adapter = cli.Watchlist205(sdk)
    data = cli.run_command(args("list", "--json"), adapter)
    assert [(item["id"], len(item["securities"])) for item in data["groups"]] == [(7, 2), (9, 1), (20, 0)]
    op = ("remove-from-group", "--code", FIRST, "--group-id", "7", "--input-by", "USER")
    preview = cli.run_command(args(*op), adapter)
    assert preview["status"] == "preview" and sdk.base.calls == []
    result = cli.run_command(args(*op, "--confirm", preview["confirm"]), adapter)
    assert result["status"] == "verified" and result["in_global_after"]
    assert result["group_ids_after"] == (9,)
    assert sdk.base.calls == [("group-remove", 7, [FIRST])]


@pytest.mark.parametrize("case", ["order", "id", "missing", "count", "repeated", "status", "unavailable"])
def test_records_sdk_fails_closed_on_inconsistent_snapshot(case, monkeypatch):
    sdk = RecordsSDK()
    snapshot = sdk.watchlist(timeout=1)
    groups = sdk.watchlist_groups(timeout=1)
    if case == "order":
        groups.group_order = [7, 7, 20]
    elif case == "id":
        groups.groups[7].id = 8
    elif case == "missing":
        del groups.groups[7].securities
    elif case == "count":
        snapshot.count += 1
    elif case == "repeated":
        groups.groups[7].securities = [FIRST, FIRST]
    elif case == "status":
        snapshot.status_code = 1
    else:
        groups.groups[7] = None
    monkeypatch.setattr(sdk, "watchlist", lambda **_: snapshot)
    monkeypatch.setattr(sdk, "watchlist_groups", lambda **_: groups)
    with pytest.raises(cli.WatchlistError, match="无法核验"):
        cli.run_command(args("remove-global", "--code", FIRST, "--input-by", "USER"), cli.Watchlist205(sdk))
    assert sdk.base.calls == []


def test_records_sdk_groups_only_never_queries_global(monkeypatch):
    sdk = RecordsSDK()
    monkeypatch.setattr(sdk, "watchlist", lambda **_: pytest.fail("不得读取全局自选"))
    snap = cli.read_snapshot(cli.Watchlist205(sdk), groups_only=True)
    assert snap.watchlist is None and len(snap.groups) == 3


@pytest.mark.parametrize("cascade", [True, False])
def test_records_sdk_temporary_group_and_global_readback(cascade):
    sdk = RecordsSDK()
    sdk.base.cascade = cascade
    adapter = cli.Watchlist205(sdk)
    before = cli.read_snapshot(adapter)
    op = ("test-removals", "--code", TEST_CODE, "--input-by", "USER")
    assert cli.run_command(args(*op), adapter)["status"] == "test_preview"
    assert not sdk.base.calls
    result = cli.run_command(args(*op, "--apply"), adapter)
    assert result["status"] == "test_verified"
    assert result["global_delete_also_removed_from_test_group"] is cascade
    assert cli.read_snapshot(adapter) == before


def test_records_runtime_dispatch_uses_authenticated_sdk_and_no_real_session(tmp_path, monkeypatch):
    sdk = RecordsSDK()
    sdk._temporary_accounts = SimpleNamespace(acquire_temporary_account=None)
    sdk.auth = lambda: True
    monkeypatch.setattr(cli, "PROFILE", tmp_path)
    monkeypatch.setattr(cli, "SDK_VERSION", "2.0.5")
    monkeypatch.setitem(cli.sys.modules, "thsdk", sdk)
    monkeypatch.setattr(cli.os, "umask", lambda _: None)
    monkeypatch.chdir(tmp_path)
    (tmp_path / "account.session").write_text("fixture")
    (tmp_path / "account.session").chmod(0o600)
    assert cli.with_account(args("list", "--json"))["groups"][0]["id"] == 7
    assert sdk.base.calls == []


def test_records_sdk_emotion_preview_and_verified_order(emotion_sdk):
    sdk = RecordsSDK()
    sdk.base = emotion_sdk
    adapter = cli.Watchlist205(sdk)
    preview = cli.run_command(args(*SORT), adapter)
    assert preview["status"] == "preview" and not sdk.base.calls
    result = cli.run_command(args(*SORT, "--confirm", preview["confirm"]), adapter)
    assert result["status"] == "verified"
    assert cli.run_command(args(*SORT), adapter)["status"] == "unchanged"
    assert sdk.base.calls == [("replace", 9, [SECOND, FIRST])]
    assert sdk.base.stocks == sdk.base.groups[7][1] == [FIRST, SECOND]
