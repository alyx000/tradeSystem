"""本机同花顺账号自选查询、情绪核心排序、单票删除及隔离联调。"""
from __future__ import annotations

import argparse
from collections.abc import Mapping
from dataclasses import asdict, dataclass, field, replace
from datetime import date, datetime
import fcntl
from hashlib import sha256
from importlib import metadata
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile
import time
from uuid import uuid4
from zoneinfo import ZoneInfo


ROOT = Path(__file__).resolve().parents[2]
PROFILE = ROOT / "tmp/ths-watchlist"
TIMEOUT = 15
CODE = re.compile(r"[A-Z]{4}[A-Za-z0-9][A-Za-z0-9.\-]*", re.ASCII)


def watchlist_runtime(base: Path) -> tuple[Path, str]:
    """只在新版目录不存在时沿用旧版。损坏或未装好的新版不得悄悄切到旧协议。"""
    current = base / "ths-watchlist-2.0.5"
    try:
        current.lstat()
    except FileNotFoundError:
        return base / "ths-watchlist", "2.0.2"
    return current, "2.0.5"


RUNTIME, SDK_VERSION = watchlist_runtime(ROOT / ".runtime/python")


class WatchlistError(Exception):
    """CLI 可以安全展示的错误。"""


@dataclass(frozen=True)
class Security:
    code: str
    name: str = field(default="", compare=False)


@dataclass(frozen=True)
class Group:
    id: int
    name: str
    securities: tuple[Security, ...]


@dataclass(frozen=True)
class Snapshot:
    watchlist: tuple[Security, ...] | None
    groups: tuple[Group, ...]

    def group_ids_for(self, code):
        return tuple(group.id for group in self.groups if Security(code) in group.securities)

    def in_global(self, code):
        return None if self.watchlist is None else Security(code) in self.watchlist


def full_code(value):
    value = value.strip()
    value = value[:4].upper() + value[4:]
    if not CODE.fullmatch(value):
        raise ValueError("请从名单中使用同花顺完整证券代码，例如 USHA600519")
    return value


def security(item):
    if isinstance(item, str):
        return Security(full_code(item))
    if isinstance(item, Mapping):
        identity = item.get("security", item)
        if isinstance(identity, Mapping):
            code = identity.get("full_code")
            if not isinstance(code, str):
                market, ticker = identity.get("market"), identity.get("code")
                if isinstance(market, str) and isinstance(ticker, str):
                    code = market + ticker
        else:
            code = identity
        if isinstance(code, str):
            name = item.get("name")
            if not isinstance(name, str) and isinstance(identity, Mapping):
                name = identity.get("name")
            return Security(full_code(code), name if isinstance(name, str) else "")
    raise ValueError("无法识别证券记录")


def securities(items):
    if not isinstance(items, (list, tuple)):
        raise ValueError("证券列表字段缺失或无法识别")
    result = tuple(security(item) for item in items)
    if len(set(result)) != len(result):
        raise ValueError("证券记录重复，无法确认名单")
    return result


def positive_id(value):
    if type(value) is int and value > 0:
        return value
    if isinstance(value, str) and re.fullmatch(r"[1-9][0-9]*", value):
        return int(value)
    return None


class Watchlist205:
    """将 2.0.5 的方法名绑定到原操作，预览、确认和写后核验只保留一条链路。"""

    def __init__(self, sdk):
        self.sdk = sdk
        self.remove_account_watchlist_group_securities = sdk.remove_watchlist_group_securities
        self.remove_account_watchlist_securities = sdk.remove_watchlist_securities
        self.add_account_watchlist_securities = sdk.add_watchlist_securities
        self.create_account_watchlist_group = sdk.create_watchlist_group
        self.add_account_watchlist_group_securities = sdk.add_watchlist_group_securities
        self.delete_account_watchlist_group = sdk.delete_watchlist_group
        self.replace_account_watchlist_group_securities = sdk.replace_watchlist_group_securities


def _read_records(sdk, *, groups_only=False):
    watchlist = None if groups_only else sdk.watchlist(timeout=TIMEOUT)
    groups = sdk.watchlist_groups(timeout=TIMEOUT)
    try:
        stocks = None
        if not groups_only:
            stocks = securities(watchlist.securities)
            if (type(watchlist.status_code) is not int or watchlist.status_code != 0
                    or type(watchlist.count) is not int or watchlist.count != len(stocks)):
                raise ValueError("自选状态或数量与返回明细不一致")
        # SDK 2.0.5 以 ID 映射返回实体，只有 group_order 表示板块位置。
        order, rows = groups.group_order, groups.groups
        if (not isinstance(order, list) or not isinstance(rows, dict)
                or any(type(k) is not int or k <= 0 for k in [*order, *rows])
                or len(order) != len(rows) or set(order) != set(rows)):
            raise ValueError("分组顺序与返回明细不一致")
        status, count = getattr(groups, "status_code", 0), getattr(groups, "count", len(rows))
        if type(status) is not int or status != 0 or type(count) is not int or count != len(rows):
            raise ValueError("分组状态或数量与返回明细不一致")
        parsed = []
        for key in order:
            row = rows[key]
            if row is None or type(row.id) is not int or row.id != key:
                raise ValueError("分组 ID 与返回索引不一致")
            if not isinstance(row.name, str) or not row.name:
                raise ValueError("分组名称缺失")
            if not hasattr(row, "securities"):
                raise ValueError("证券列表字段缺失")
            members = () if row.securities is None else securities(row.securities)
            parsed.append(Group(key, row.name, members))
        return Snapshot(stocks, tuple(parsed))
    except ValueError as exc:
        raise WatchlistError(f"自选响应无法核验（{exc}）") from None
    except (AttributeError, TypeError):
        raise WatchlistError("自选响应无法核验，分组或证券数据不完整") from None


def read_snapshot(sdk, *, groups_only=False):
    if isinstance(sdk, Watchlist205):
        return _read_records(sdk.sdk, groups_only=groups_only)
    watchlist = None if groups_only else sdk.get_account_watchlist(timeout=TIMEOUT)
    groups = sdk.get_account_watchlist_groups(timeout=TIMEOUT)
    try:
        stocks = None
        if not groups_only:
            stocks = securities([
                row["value"] if set(row) == {"value"} else row
                for row in watchlist.to_dict("records")
            ])
            watchlist_metadata = watchlist.attrs.get("thsdk", {}).get("metadata", {})
            source_count = watchlist_metadata.get("count")
            if watchlist_metadata.get("status_code") != 0 or type(source_count) is not int or source_count != len(stocks):
                raise ValueError("自选数量与返回明细不一致")
        parsed = []
        rows = groups.to_dict("records")
        metadata = groups.attrs.get("thsdk", {}).get("metadata", {})
        status, count = metadata.get("status_code", 0), metadata.get("count", len(rows))
        if (type(status) is not int or status != 0 or type(count) is not int
                or count != len(rows) or len(groups.index) != len(rows)):
            raise ValueError("分组状态或数量与返回明细不一致")
        for key, row in zip(groups.index, rows):
            if "group_id" in row and "id" in row and positive_id(row["group_id"]) != positive_id(row["id"]):
                raise ValueError("分组 ID 字段冲突")
            group_id = positive_id(row.get("group_id")) or positive_id(row.get("id"))
            if groups.index.name == "group_key":
                mapping_id = positive_id(key)
                if group_id is not None and mapping_id is not None and group_id != mapping_id:
                    raise ValueError("分组 ID 与返回索引不一致")
                group_id = group_id or mapping_id
            name = row.get("name")
            if group_id is None or not isinstance(name, str) or not name:
                raise ValueError("分组 ID 或名称缺失")
            if "securities" not in row:
                raise ValueError("证券列表字段缺失")
            members = () if row["securities"] is None else securities(row["securities"])
            parsed.append(Group(group_id, name, members))
        group_ids = [group.id for group in parsed]
        order = metadata.get("group_order")
        if order != group_ids or len(set(group_ids)) != len(group_ids):
            raise ValueError("分组顺序与返回明细不一致")
        return Snapshot(stocks, tuple(parsed))
    except (AttributeError, TypeError, ValueError) as exc:
        raise WatchlistError(f"自选响应无法核验（{exc}）") from None


def delete_plan(before, operation, code, group_id, requester):
    groups = [group for group in before.groups if Security(code) in group.securities]
    in_watchlist = before.in_global(code)
    if operation == "remove-from-group":
        target = next((group for group in groups if group.id == group_id), None)
        if target is None:
            raise WatchlistError("指定证券未出现在该分组，请重新查询分组 ID 和代码")
        if before.watchlist is None and sum(group.name == target.name for group in before.groups) != 1:
            raise WatchlistError("目标分组名称不唯一，请重新查询分组")
        label = next(stock for stock in target.securities if stock.code == code)
    else:
        if not in_watchlist:
            raise WatchlistError("指定证券未出现在全局自选")
        label = next(stock for stock in before.watchlist if stock.code == code)
    plan = {
        "operation": operation,
        "security": asdict(label),
        "group_id": group_id,
        "in_global_watchlist": in_watchlist,
        "current_groups": [{"id": group.id, "name": group.name} for group in groups],
        "input_by": requester,
    }
    if before.watchlist is None:
        plan["scope"] = "groups"
    digest = sha256(json.dumps([plan, asdict(before)], sort_keys=True).encode()).hexdigest()
    return dict(plan, confirm=digest)


def without_security(items, code):
    return tuple(item for item in items if item.code != code)


def matches_delete(before, after, operation, code, group_id):
    if operation == "remove-from-group":
        expected = tuple(
            replace(group, securities=without_security(group.securities, code))
            if group.id == group_id else group
            for group in before.groups
        )
        return after == replace(before, groups=expected)

    # 全局删除是否联动各分组，由实际回读确认。其他标的及分组必须一致。
    if after.watchlist != without_security(before.watchlist, code):
        return False
    if tuple((g.id, g.name) for g in before.groups) != tuple((g.id, g.name) for g in after.groups):
        return False
    return all(
        current.securities == previous.securities
        or current.securities == without_security(previous.securities, code)
        for previous, current in zip(before.groups, after.groups)
    )


def verify_write(sdk, write, matches, stage, *, groups_only=False):
    issue = None
    try:
        write()
    except Exception as exc:
        # 远端可能已提交，回读确认，避免再次发起写入。
        issue = f"写入 {type(exc).__name__}"
        code = getattr(exc, "code", None)
        if isinstance(code, str) and re.fullmatch(r"[a-z_]{1,40}", code):
            issue += f"/{code}"
    for attempt in range(3):
        if attempt:
            time.sleep(0.5)
        try:
            actual = read_snapshot(sdk, groups_only=groups_only)
        except Exception as exc:
            if issue is None:
                issue = f"回读 {type(exc).__name__}"
            continue
        if matches(actual):
            return actual
    suffix = f"（{issue}）" if issue else ""
    raise WatchlistError(f"{stage}的远端结果未能核验{suffix}，请重新查询后处理")


def execute_delete(sdk, before, operation, code, group_id=None):
    if operation == "remove-from-group":
        def write():
            sdk.remove_account_watchlist_group_securities(
                group_id=group_id, securities=[code], timeout=TIMEOUT,
            )
    else:
        if before.watchlist is None:
            raise WatchlistError("全局删除须先核验全局自选")

        def write():
            sdk.remove_account_watchlist_securities(securities=[code], timeout=TIMEOUT)
    return verify_write(
        sdk, write, lambda after: matches_delete(before, after, operation, code, group_id),
        "分组移出" if group_id is not None else "全局删除",
        groups_only=before.watchlist is None,
    )


def exercise_removals(sdk, before, code, name):
    seeded = verify_write(
        sdk,
        lambda: sdk.add_account_watchlist_securities(
            securities=[code], add_to_front=False, timeout=TIMEOUT,
        ),
        lambda after: after == replace(before, watchlist=before.watchlist + (Security(code),)),
        "加入测试标的",
    )

    def test_group(after):
        created = tuple(group for group in after.groups if group.name == name)
        if len(created) != 1 or created[0].securities != (Security(code),):
            return None
        retained = tuple(group for group in after.groups if group.name != name)
        return created[0] if replace(after, groups=retained) == seeded else None

    grouped = verify_write(
        sdk,
        lambda: sdk.create_account_watchlist_group(name=name, securities=[code], timeout=TIMEOUT),
        test_group,
        "创建临时测试分组",
    )
    group = test_group(grouped)
    execute_delete(sdk, grouped, "remove-from-group", code, group.id)
    regrouped = verify_write(
        sdk,
        lambda: sdk.add_account_watchlist_group_securities(
            group_id=group.id, securities=[code], timeout=TIMEOUT,
        ),
        lambda after: after == grouped,
        "把测试标的放回临时分组",
    )
    removed = execute_delete(sdk, regrouped, "remove-global", code)
    return group.id not in removed.group_ids_for(code)


def clean_test(sdk, before, code, name):
    current = read_snapshot(sdk)
    temporary = tuple(group for group in current.groups if group.name == name)
    if len(temporary) > 1 or any(group.securities not in ((), (Security(code),)) for group in temporary):
        raise WatchlistError("临时分组包含意外变更")
    retained = tuple(group for group in current.groups if group.name != name)
    if Snapshot(without_security(current.watchlist, code), retained) != before:
        raise WatchlistError("正式名单有变化，请手工核对测试数据")
    if temporary:
        current = verify_write(
            sdk,
            lambda: sdk.delete_account_watchlist_group(group_id=temporary[0].id, timeout=TIMEOUT),
            lambda after: after == replace(current, groups=retained),
            "清理临时分组",
        )
    if Security(code) in current.watchlist:
        current = execute_delete(sdk, current, "remove-global", code)
    if current != before:
        raise WatchlistError("联调后正式名单比对未通过")


def test_removals(sdk, before, code, requester, apply):
    if Security(code) in before.watchlist or before.group_ids_for(code):
        raise WatchlistError("测试标的已在全局自选或某个分组，操作取消")
    if not apply:
        return {"status": "test_preview", "code": code, "input_by": requester}
    name = "CLI联调-" + uuid4().hex[:10]
    print(f"测试标的 {code}，临时分组 {name}", file=sys.stderr, flush=True)
    try:
        removed_from_group = exercise_removals(sdk, before, code, name)
    except WatchlistError as exc:
        try:
            clean_test(sdk, before, code, name)
        except Exception:
            raise WatchlistError(f"{exc}。请按测试代码和临时分组名回查，清理未能核验") from None
        raise WatchlistError(f"{exc}。测试数据已清理，正式名单核对一致") from None
    try:
        clean_test(sdk, before, code, name)
    except Exception:
        raise WatchlistError("两种删除已回读，请按测试分组名回查，清理未能核验") from None
    return {
        "status": "test_verified", "code": code, "input_by": requester,
        "verified": ["remove-from-group", "remove-global", "original_lists_restored"],
        "global_delete_also_removed_from_test_group": removed_from_group,
    }


def emotion_ranking(day, codes):
    # 仅给项目行情环境传递证券代码和事实日，不传同花顺会话。
    try:
        result = subprocess.run(
            [str(ROOT / "scripts/project-python"), "-B", "scripts/tools/ths_emotion_rank.py",
             "--date", day, "--codes", *codes],
            cwd=ROOT, capture_output=True, text=True, timeout=120, check=True,
        )
        return json.loads(result.stdout)
    except (OSError, ValueError, subprocess.SubprocessError):
        raise WatchlistError("无法核实交易日、股票身份或区间行情，取消排序") from None


def sort_emotion(sdk, before, args):
    targets = [g for g in before.groups if g.name == "情绪核心"]
    if len(targets) != 1 or targets[0].id != args.group_id:
        raise WatchlistError("情绪核心组名或 ID 不匹配，取消排序")
    target = targets[0]
    codes = [item.code for item in target.securities]
    day = date.fromisoformat(args.date)
    data = emotion_ranking(day.isoformat(), codes)
    order = [row["code"] for row in data["ranking"]]
    if sorted(order) != sorted(codes) or data["dates"][0] != day.strftime("%Y%m%d"):
        raise WatchlistError("排序结果与原名单或事实日不一致")
    plan = dict(scope="groups", operation=args.command, group_id=target.id, group_name=target.name,
                input_by=args.input_by, before=codes, after=order, dates=data["dates"], ranking=data["ranking"])
    token = sha256(json.dumps([plan, asdict(before)], sort_keys=True).encode()).hexdigest()
    if args.confirm is not None and args.confirm != token:
        raise WatchlistError("排序预览已变化，请重新核查")
    if codes != order and args.confirm is None:
        return dict(plan, status="preview", confirm=token)
    # 行情查询期间名单可能已变化。写入或认定无需更新前再次核对全部分组。
    if read_snapshot(sdk, groups_only=True) != before:
        raise WatchlistError("名单变化，取消排序，请重新核查")
    if codes == order:
        return dict(plan, status="unchanged")
    expected = replace(before, groups=tuple(
        replace(g, securities=securities(order)) if g.id == target.id else g for g in before.groups
    ))
    verify_write(
        sdk, lambda: sdk.replace_account_watchlist_group_securities(
            group_id=target.id, securities=order, timeout=TIMEOUT,
        ), lambda actual: actual == expected, "情绪核心排序", groups_only=True,
    )
    return dict(plan, status="verified")


def command_parser():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("login", help="在本地终端扫码登录").add_argument("--input-by", required=True)
    list_command = sub.add_parser("list", help="实时读取自选分组，可仅查询分组")
    list_command.add_argument("--json", action="store_true")
    list_command.add_argument("--groups-only", action="store_true", help="仅查询分组")
    list_command.add_argument("--group-name", action="append", default=[], help="按完整组名筛选返回结果，可重复")
    sub.add_parser("check", help="检查独立 SDK 的版本和原生运行库")
    sort = sub.add_parser("sort-emotion", help="仅按 5、10、20 日涨幅降序排列情绪核心股票")
    sort.set_defaults(groups_only=True)
    sort.add_argument("--group-id", type=int, required=True)
    sort.add_argument("--date", required=True, help="最新已收盘交易日 YYYY-MM-DD")
    sort.add_argument("--input-by", required=True)
    sort.add_argument("--confirm", help="本次排序预览返回的确认值")
    for operation, help_text in (
        ("remove-from-group", "从指定分组移出一只证券"),
        ("remove-global", "从全局自选删除一只证券"),
        ("test-removals", "用当前名单中不存在的测试标的验证两种删除"),
    ):
        command = sub.add_parser(operation, help=help_text)
        command.add_argument("--code", required=True)
        command.add_argument("--input-by", required=True)
        if operation == "remove-from-group":
            command.add_argument("--group-id", type=int, required=True)
            command.add_argument(
                "--groups-only", action="store_true", help="预览、确认和回读仅使用分组快照",
            )
        if operation == "test-removals":
            command.add_argument("--apply", action="store_true", help="执行隔离测试并清理测试数据")
        else:
            command.add_argument("--confirm", help="使用同一操作预览返回的确认值")
    return parser


def list_result(snapshot, group_names):
    timestamp = datetime.now(ZoneInfo("Asia/Shanghai")).isoformat(timespec="seconds")
    if group_names:
        groups = tuple(group for group in snapshot.groups if group.name in group_names)
        snapshot = replace(snapshot, groups=groups)
    result = dict(asdict(snapshot), retrieved_at=timestamp)
    if snapshot.watchlist is None:
        result["scope"] = "groups"
    return result


def run_command(args, sdk):
    before = read_snapshot(sdk, groups_only=getattr(args, "groups_only", False))
    if args.command == "list":
        return list_result(before, args.group_name)
    if args.command == "sort-emotion":
        return sort_emotion(sdk, before, args)
    if args.command == "test-removals":
        return test_removals(sdk, before, args.code, args.input_by, args.apply)
    group_id = getattr(args, "group_id", None)
    plan = delete_plan(before, args.command, args.code, group_id, args.input_by)
    if not args.confirm:
        return dict(plan, status="preview")
    if args.confirm != plan["confirm"]:
        raise WatchlistError("名单或操作参数已变化，请重新预览")
    after = execute_delete(sdk, before, args.command, args.code, group_id)
    plan.pop("confirm")
    return dict(
        plan, status="verified",
        in_global_after=after.in_global(args.code),
        group_ids_after=after.group_ids_for(args.code),
    )


def session_exists(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    if not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) & 0o077 or info.st_uid != os.getuid():
        raise WatchlistError("账号会话必须为仅当前用户可读写的普通文件")
    return True


def require_scan():
    raise WatchlistError("会话已失效，请在本地终端重新运行 login")


def verify_session():
    # 单独进程验证磁盘会话。当前进程已认证，直接调用 auth 会命中内存状态。
    probe = """
import sys
def stop():
    sys.exit(3)
try:
    import thsdk
    from thsdk import _temporary_accounts
    _temporary_accounts.acquire_temporary_account = stop
    verified = bool(thsdk.auth())
except SystemExit:
    sys.exit(3)
# 普通退出 0 也可能是 SDK 中途退出。仅在明确复验成功后发送约定状态。
sys.exit(42 if verified else 3)
"""
    try:
        result = subprocess.run(
            [sys.executable, "-I", "-c", probe], timeout=70, stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            env={"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "TMPDIR": "/tmp"},
        )
    except (OSError, subprocess.TimeoutExpired):
        raise WatchlistError("新会话复验未完成，原会话未替换") from None
    if result.returncode != 42:
        raise WatchlistError("新会话无法在独立进程复用，原会话未替换")


def fresh_login(sdk):
    # 显式 login 从空目录开始，避免旧会话干扰扫码。只在复验成功后原子替换。
    with tempfile.TemporaryDirectory(dir=PROFILE) as staging:
        os.chdir(staging)
        try:
            try:
                ok = sdk.auth_qrcode()
            except Exception as exc:
                # APIError 及其上下文可能含有登录链接或账号，只返回固定文案。
                cause = exc.__cause__ or exc
                code = getattr(cause, "code", None)
                message = str(cause).lower()
                if code in ("timeout", "deadline_exceeded") or any(
                        k in message for k in ("超时", "timed out", "timeout", "deadline exceeded")):
                    reason = "认证超时"
                elif code == "rate_limited":
                    reason = "请求过于频繁，请稍后再试"
                elif any(k in message for k in ("dial tcp", "connection", "network", "no such host", "tls handshake")):
                    reason = "认证服务连接失败"
                elif any(k in message for k in ("expired", "过期", "失效")):
                    reason = "二维码或授权已过期"
                elif any(k in message for k in ("cancel", "取消", "拒绝")):
                    reason = "授权取消或被拒绝"
                else:
                    reason = "认证未完成，未取得可用会话"
                raise WatchlistError(f"同花顺扫码失败（{reason}），原会话未替换") from None
            session = Path("account.session")
            if not ok or not session_exists(session) or not session.stat().st_size:
                raise WatchlistError("扫码未生成可复用会话")
            verify_session()
            if not session_exists(session) or not session.stat().st_size:
                raise WatchlistError("新会话复验后不可用")
            session.replace(PROFILE / "account.session")
        finally:
            os.chdir(PROFILE)


def with_account(args):
    import thsdk
    from thsdk import _temporary_accounts

    if args.command == "login" and not (sys.stdout.isatty() and sys.stdin.isatty()):
        raise WatchlistError("请在本地终端执行 login，扫码信息只在终端显示")
    os.umask(0o077)
    PROFILE.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = PROFILE.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) & 0o077:
        raise WatchlistError("同花顺会话目录必须由当前用户独占")
    os.chdir(PROFILE)
    with Path(".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        session = Path("account.session")
        exists = session_exists(session)
        if args.command == "login":
            fresh_login(thsdk)
            return {"status": "logged_in", "input_by": args.input_by}
        if not exists:
            raise WatchlistError("没有同花顺账号会话，请先运行 login")
        # 固定版本在会话不可用时会借用临时账号，这里中止该分支。
        _temporary_accounts.acquire_temporary_account = require_scan
        if not thsdk.auth():
            require_scan()
        return run_command(args, Watchlist205(thsdk) if SDK_VERSION == "2.0.5" else thsdk)


def main(argv=None):
    parser = command_parser()
    args = parser.parse_args(argv)
    try:
        if hasattr(args, "input_by") and not args.input_by.strip():
            raise ValueError("--input-by 不能为空")
        if hasattr(args, "code"):
            args.code = full_code(args.code)
        if getattr(args, "group_id", 1) <= 0:
            raise ValueError("--group-id 必须是正整数")
        if Path(sys.prefix) != RUNTIME:
            python = RUNTIME / "bin/python"
            if not python.is_file():
                raise WatchlistError("同花顺专用 Python 环境未安装，见 README 的同花顺自选说明")
            environment = {"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "TMPDIR": "/tmp"}
            os.execve(python, [str(python), "-I", str(Path(__file__).resolve()), *(argv or sys.argv[1:])], environment)

        if metadata.version("thsdk") != SDK_VERSION:
            raise WatchlistError(f"请安装已核验的 thsdk {SDK_VERSION}")
        for variable in ("THS_USERNAME", "THS_PASSWORD", "THS_MAC", "THSDK_RUNTIME_PATH"):
            os.environ.pop(variable, None)
        if args.command == "check":
            from thsdk._runtime import _RuntimeBridge

            _RuntimeBridge()
            result = {"status": "ready", "thsdk": SDK_VERSION}
        else:
            result = with_account(args)
    except (WatchlistError, ValueError) as exc:
        print(str(exc), file=sys.stderr)
        return 2
    except Exception as exc:
        # SDK 原始异常可能带会话信息，CLI 只展示类别。
        print(f"同花顺操作未完成（{type(exc).__name__}），请检查连接、权限和登录会话", file=sys.stderr)
        return 2
    if args.command == "list" and not args.json:
        print(f"拉取时间 {result['retrieved_at']}")
        if result["watchlist"] is not None:
            print(f"全局自选（{len(result['watchlist'])}）")
            for stock in result["watchlist"]:
                print(f"  {stock['code']} {stock['name']}".rstrip())
        for group in result["groups"]:
            print(f"[{group['id']}] {group['name']}（{len(group['securities'])}）")
            for stock in group["securities"]:
                print(f"  {stock['code']} {stock['name']}".rstrip())
    else:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
