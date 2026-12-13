"""只追加的本地成绩档案。写入前持锁，校验输入、明细、页面和汇总后原子发布。"""

from __future__ import annotations

import gzip
import json
import os
import re
import tempfile
from contextlib import contextmanager
from html import escape
from pathlib import Path

from ..config import parse_json
from ..data.calendar import stamp
from ..reports import archive
from ..reports.formatting import STATUS
from .build import SCHEMA
from .render import render

ID = re.compile(r"sc-\d{8}-[0-9a-f]{24}")
FILES = {"index.html", "scorecard.json", "samples.jsonl.gz", "sources.json"}


def _compact(obj):
    return json.dumps(
        obj, ensure_ascii=False, sort_keys=True, allow_nan=False, separators=(",", ":")
    ).encode()


def root(output):
    path = archive._root(output) / "scorecards"
    if path.is_symlink():
        raise ValueError("不使用软链接作为成绩目录")
    return path


@contextmanager
def lock(output):
    import fcntl

    base = root(output)
    base.mkdir(mode=0o700, parents=True, exist_ok=True)
    with os.fdopen(
        os.open(base / ".lock", os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW, 0o600), "wb"
    ) as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError("已有成绩单正在生成") from None
        yield


def _identity(info):
    data = {
        k: v for k, v in info.items() if k not in {"created_at", "score_id", "sha256"}
    }
    return (
        "sc-" + info["date"].replace("-", "") + "-" + archive.sha(_compact(data))[:24]
    )


def _check(folder, score_id, files):
    if not ID.fullmatch(score_id) or folder.is_symlink() or not folder.is_dir():
        raise ValueError("找不到成绩档案")
    try:
        info = parse_json(archive._read(folder, "manifest.json"))
        checksum = info.pop("sha256")
        if (
            checksum != archive.sha(_compact(info))
            or info["schema"] != SCHEMA
            or _identity(info) != score_id
            or info["score_id"] != score_id
            or info["request"]["date"] != info["date"]
            or type(info["count"]) is not int
            or type(info["lookback"]) is not int
            or type(info["request"]["standard"]) is not bool
            or info["status"] not in STATUS
            or info["today_status"] not in STATUS
            or info["today_signals"] is not None
            and type(info["today_signals"]) is not int
            or set(info["files"]) != FILES
            or info["date"] > stamp(info["created_at"]).date().isoformat()
        ):
            raise ValueError("档案摘要或日期异常")
        for name in files:
            if archive.sha(archive._read(folder, name)) != info["files"][name]:
                raise ValueError("成绩文件摘要不合")
        return info
    except (
        KeyError,
        TypeError,
        AttributeError,
        RecursionError,
        OSError,
        ValueError,
    ) as exc:
        raise ValueError("本地成绩档案未通过完整性校验") from exc


def load(output, score_id):
    if not isinstance(score_id, str) or not ID.fullmatch(score_id):
        raise ValueError("未知成绩标识")
    return _check(root(output) / score_id, score_id, FILES)


def read(output, score_id, name):
    if name not in FILES:
        raise ValueError("未知成绩文件")
    meta = load(output, score_id)
    data = archive._read(root(output) / score_id, name)
    if archive.sha(data) != meta["files"][name]:
        raise ValueError("读取时档案内容已变化")
    return data


def _brief(info):
    return {
        **{
            k: info[k]
            for k in (
                "score_id",
                "date",
                "start",
                "created_at",
                "status",
                "today_status",
                "signals",
                "today_signals",
                "visible_days",
                "count",
                "lookback",
            )
        },
        "standard": info["request"]["standard"],
    }


def history(output, limit=30, *, include_standard=False):
    base = root(output)
    results = []
    invalid = []
    for folder in base.glob("sc-*"):
        if not ID.fullmatch(folder.name):
            continue
        try:
            results.append(_brief(_check(folder, folder.name, ())))
        except (ValueError, KeyError, OSError):
            invalid.append(folder.name)
    results.sort(
        key=lambda r: (r["date"], r["standard"], r["created_at"], r["score_id"]),
        reverse=True,
    )
    # 仅对将要展示的每个包完整验签，不直接链接被替换的 HTML。
    verified = []
    latest = None
    for item in results:
        if len(verified) >= limit:
            if not include_standard or latest is not None:
                break
            if not item["standard"]:
                continue
        try:
            checked = _brief(load(output, item["score_id"]))
            if checked["standard"] and latest is None:
                latest = checked
            if len(verified) < limit:
                verified.append(checked)
        except (ValueError, KeyError, OSError):
            invalid.append(item["score_id"])
    result = {"items": verified, "invalid": sorted(invalid)}
    if include_standard:
        result["standard"] = latest
    return result


def _directory(output):
    base = root(output)
    index = history(output, 500, include_standard=True)
    rows = []
    for item in index["items"]:
        count = item["today_signals"]
        rows.append(
            f'<tr><td><a href="{item["score_id"]}/index.html">{escape(item["date"])}</a></td>'
            f"<td>{'标准日更' if item['standard'] else '自选范围'} · {item['count']} 项</td>"
            f"<td>{item['lookback']} 日</td><td>{count if count is not None else '—'}</td>"
            f"<td>{STATUS[item['status']]}</td><td>{escape(item['created_at'][:19].replace('T', ' '))}</td></tr>"
        )
    page = (
        '<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
        "<title>策略每日成绩单 · 历史</title><style>body{margin:5vw auto;padding:0 18px;max-width:1000px;font:16px/1.6 system-ui;color:#162b40}"
        "a{color:#03665b;font-weight:700}td,th{padding:12px;border-bottom:1px solid #d4e2ed;white-space:nowrap}table{border-collapse:collapse;text-align:left;width:100%}</style>"
        '<a href="../dashboard.html">← 回到最新成绩</a>'
        "<h1>策略每日成绩单</h1><p>按事实日倒序，点击日期查看对应版本。仅本地研究，信号数按策略和时槽计次。</p>"
        f"<p>校验异常 {len(index['invalid'])} 份。仅列最近 500 份已核档案。</p>"
        '<div style="overflow:auto"><table><thead><tr><th>日期</th><th>策略</th><th>窗口</th><th>当日已核信号</th><th>覆盖</th><th>生成于上海时间</th></tr></thead><tbody>'
        + "".join(rows)
        + "</tbody></table></div></html>"
    )
    from ..reports import home

    errors = []
    home.attempt(
        errors, "scorecards/index.html", home.write_page, base / "index.html", page
    )
    home.dashboard(output, index, errors)
    return errors


def publish(output, request, code, sources, doc, samples, now, *, defer=False):
    base = root(output)
    metadata = {
        "schema": SCHEMA,
        "request": request,
        "code": code,
        "created_at": now.isoformat(),
        "versions": {
            k: v
            for k, v in archive.frameworks().items()
            if k in ("numpy", "pandas", "python")
        },
        "count": len(request["strategies"]),
        "lookback": request["lookback"],
        **{
            k: doc[k]
            for k in (
                "status",
                "today_status",
                "date",
                "start",
                "signals",
                "today_signals",
                "visible_days",
            )
        },
    }
    files = {
        "scorecard.json": _compact(doc),
        "sources.json": _compact(sources),
        "samples.jsonl.gz": gzip.compress(
            b"".join(_compact(s) + b"\n" for s in samples), mtime=0
        ),
        "index.html": render(doc, samples).encode(),
    }
    metadata["files"] = {name: archive.sha(raw) for name, raw in files.items()}
    identifier = metadata["score_id"] = _identity(metadata)
    metadata["sha256"] = archive.sha(_compact(metadata))
    files["manifest.json"] = archive.encoded(metadata)
    path = base / identifier
    reused = path.exists() or path.is_symlink()
    # 同步时生成已校验的隐藏包。数据库提交前，目录、API 和首页均读不到新成绩。
    target = base / (".pending-" + identifier) if defer and not reused else path
    if not target.exists() and not target.is_symlink():
        with tempfile.TemporaryDirectory(dir=base, prefix=".building-") as tmp:
            stage = Path(tmp) / "report"
            stage.mkdir(mode=0o700)
            for name, raw in files.items():
                (stage / name).write_bytes(raw)
            _check(stage, identifier, FILES)
            stage.rename(target)
    checked = _check(target, identifier, FILES)
    receipt = dict(
        **_brief(checked),
        local_only=True,
        reused=reused,
        report=str(path / "index.html"),
    )
    if not defer:
        refresh(output, receipt)
    return receipt


def refresh(output, receipt, *, committed=False):
    """完成数据库提交后再切换公开目录。中断留下的同指纹暂存包可核验后重用。"""
    from ..reports import home

    if committed and not receipt["reused"]:
        identifier = receipt["score_id"]
        base = root(output)
        pending = base / (".pending-" + identifier)
        path = base / identifier
        if path.exists() or path.is_symlink():
            raise ValueError("提交期间成绩路径被占用")
        _check(pending, identifier, FILES)
        pending.rename(path)
    errors = []
    failed = home.attempt(errors, "scorecards/index.html", _directory, output)
    errors.extend(failed or [])
    if errors:
        receipt["view_errors"] = errors
