"""只消费同一次正式收尾的回执。计分 CLI 和网页保持离线，出口只有钉钉。"""

from __future__ import annotations

import json
import logging
import os
import stat
import sys
import tempfile
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if __name__ == "__main__":
    sys.path.insert(0, str(ROOT / "scripts"))

from backtest.config import parse_json
from backtest.data.calendar import TZ, local, stamp
from backtest.registry import strategies
from backtest.reports import archive
from backtest.scorecard import storage
from backtest.scorecard.brief import render_brief
from backtest.scorecard.runner import window

SERVICE = "com.alyx.tradesystem.no-new-low"


def _now():
    return datetime.now(TZ)


def _current(day):
    now = _now()
    return day == now.date().isoformat() and now >= local(day, "23:20")


def _private(path, directory=True):
    info = path.lstat()
    check_type = stat.S_ISDIR if directory else stat.S_ISREG
    if (
        not check_type(info.st_mode)
        or info.st_uid != os.geteuid()
        or info.st_mode & 0o022
        or path.resolve() != path
    ):
        raise ValueError("日报路径类型、属主或权限异常")
    return info


def _verified(output, day, result):
    key = result["score_id"]
    info = storage.load(output, key)
    folder = storage.root(output) / key
    names = [s.name for s in strategies()]
    expected = {
        "input_by": "launchd",
        "date": day,
        "lookback": 36,
        "standard": True,
        "strategies": names,
    }
    if (
        result.get("local_only") is not True
        or result.get("standard") is not True
        or result.get("report") != str(folder / "index.html")
        or info["request"] != expected
        or not local(day, "23:20") <= stamp(info["created_at"]) <= _now()
        or any(result.get(k) != v for k, v in storage._brief(info).items())
    ):
        raise ValueError("仅接收本次正式日更的完整回执")
    doc = parse_json(storage.read(output, key, "scorecard.json"))
    if (
        doc["days"] != window(ROOT, day, 36)
        or doc["strategies"] != names
        or info["count"] != len(names)
        or any(
            doc[k] != info[k]
            for k in (
                "date",
                "schema",
                "status",
                "today_status",
                "today_signals",
                "signals",
                "start",
            )
        )
    ):
        raise ValueError("成绩、日期与档案不一致")
    return render_brief(doc)


def _save(stream, data):
    with stream:
        json.dump(data, stream, ensure_ascii=False, allow_nan=False)
        stream.flush()
        os.fsync(stream.fileno())


def _reserve(path, evidence):
    """一次事实日仅一个名额。崩溃后保留 sending，避免重试造成重复消息。"""
    try:
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
    except FileExistsError:
        _private(path, directory=False)
        try:
            old = parse_json(path.read_bytes())
        except ValueError:
            return "unconfirmed"
        if (
            isinstance(old, dict)
            and old.get("date") == evidence["date"]
            and old.get("status") == "sent"
        ):
            return "duplicate"
        return "unconfirmed"
    _save(os.fdopen(fd, "w", encoding="utf-8"), evidence)
    return None


def deliver(day, result):
    if (
        os.environ.get("TRADESYSTEM_SCORECARD_SERVICE") != SERVICE
        or not _current(day)
        or result.get("status") == "skipped"
    ):
        return "skipped"
    flag = ROOT / ".runtime/backtest-scorecard.dingtalk"
    if not flag.exists():
        return "skipped"
    for path in (ROOT, ROOT / ".git", flag.parent):
        _private(path)
    if _private(flag, directory=False).st_size != 0:
        raise ValueError("日报开关需为空文件")
    output = ROOT / "data/reports/backtest"
    _private(output)
    body = _verified(output, day, result)
    if result.get("view_errors"):
        body = body.replace("详情见桌面「回测看板」。", "看板更新异常，请核对日期。")
    from pushers.dingtalk_pusher import DingTalkPusher

    sender = DingTalkPusher()
    if not sender.initialize():
        return "unconfigured"
    folder = output / "dingtalk"
    folder.mkdir(mode=0o700, exist_ok=True)
    _private(folder)
    path = folder / f"{day}.json"
    evidence = {
        "date": day,
        "score_id": result["score_id"],
        "channel": "dingtalk",
        "status": "sending",
        "started_at": _now().isoformat(),
        "text_sha256": archive.sha(body.encode()),
    }
    if not _current(day):
        return "skipped"
    blocked = _reserve(path, evidence)
    if blocked:
        return blocked
    # 共享推送器可能记录服务端原文。本进程只保留固定状态和内容摘要。
    logger = logging.getLogger("pushers.dingtalk_pusher")
    disabled, logger.disabled = logger.disabled, True
    try:
        ok = sender.send_markdown(f"策略日报 · {day}", body) is True
    except Exception:  # noqa: BLE001 仅留送达状态，不传播含凭据的异常
        ok = False
    finally:
        logger.disabled = disabled
    evidence.update(status="sent" if ok else "failed", finished_at=_now().isoformat())
    with tempfile.TemporaryDirectory(dir=folder) as temp:
        final = Path(temp) / path.name
        _save(
            os.fdopen(
                os.open(final, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600),
                "w",
                encoding="utf-8",
            ),
            evidence,
        )
        os.replace(final, path)
    return evidence["status"]


def main():
    try:
        if len(sys.argv) != 2 or ROOT != Path.home() / "tradeSystem":
            raise ValueError("日报仅用于主项目自动收尾")
        status = deliver(sys.argv[1], parse_json(sys.stdin.buffer.read(65537)))
    except Exception as exc:  # noqa: BLE001 命令行不输出归档内容和令牌
        print(f"[scorecard] 日报核验或送达异常，{type(exc).__name__}", file=sys.stderr)
        return 2
    print(f"[scorecard] 钉钉日报 {status}")
    return 0 if status in {"sent", "duplicate", "skipped"} else 4


if __name__ == "__main__":
    sys.exit(main())
