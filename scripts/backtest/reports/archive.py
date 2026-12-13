"""只写一次的本地研究包。校验完整性与路径，不把目录名或归档内容当作可执行指令。"""

from __future__ import annotations

import hashlib
import json
import os
import platform
import re
import stat
import subprocess
import uuid
from dataclasses import dataclass
from datetime import datetime
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path

from ..data.calendar import TZ

ROOT = Path(__file__).resolve().parents[3]


def _common_dir(root):
    result = subprocess.run(
        [
            "git",
            "--no-optional-locks",
            "-C",
            str(root),
            "rev-parse",
            "--path-format=absolute",
            "--git-common-dir",
        ],
        env={"PATH": os.defpath, "GIT_CONFIG_GLOBAL": "/dev/null"},
        capture_output=True,
        check=True,
        text=True,
        timeout=10,
    )
    return Path(result.stdout.strip())


def output_path(root):
    """仅已选择共用主目录的本机工作树使用固定报告目录，绝不从行情源推导写入位置。"""
    flag = root / ".runtime/backtest-primary"
    try:
        marker = flag.lstat()
    except FileNotFoundError:
        return root / "data/reports/backtest"
    if (
        not stat.S_ISREG(marker.st_mode)
        or marker.st_size
        or flag.resolve() != flag
        or len(root.parents) < 4
        or root.parents[1].name != "worktrees"
        or root.parents[2].name != ".codex"
        or root.name != "tradeSystem"
    ):
        raise ValueError("本机回测目录标记或工作树异常")
    primary = root.parents[3] / root.name
    if primary.resolve() != primary or _common_dir(root) != primary / ".git":
        raise ValueError("主项目与回测工作树不属于同一仓库")
    output = primary / "data/reports/backtest"
    for path in (
        flag,
        flag.parent,
        root,
        primary,
        primary / ".git",
        output.parent.parent,
        output.parent,
        output,
    ):
        try:
            info = path.lstat()
        except FileNotFoundError:
            if path in (output.parent.parent, output.parent, output):
                continue
            raise
        if (
            not (stat.S_ISREG if path == flag else stat.S_ISDIR)(info.st_mode)
            or info.st_uid != os.geteuid()
            or info.st_mode & 0o022
        ):
            raise ValueError("本机回测目录类型、属主或权限异常")
    return output


OUTPUT = ROOT / "data/reports/backtest"


def destination():
    """每次请求独立解析一次。同进程指定的隔离目录优先，行情源不决定输出位置。"""
    if OUTPUT != ROOT / "data/reports/backtest":
        return _root(OUTPUT)
    try:
        return output_path(ROOT)
    except (subprocess.SubprocessError, RuntimeError) as exc:
        raise ValueError("本机回测目录核验失败") from exc


SCHEMA = "tradesystem-backtest-v1"
IDENTITY = re.compile(r"bt-\d{8}T\d{12}-[a-f0-9]{12}")
# 空表也有可读字段，不能由第一条买入的空盈亏字段决定整列类型。
TABLES = {
    "signals": (
        "signal_id",
        "strategy",
        "version",
        "code",
        "day",
        "cutoff",
        "available_at",
        "rank",
        "direction",
        "reason",
        "status",
        "evidence",
    ),
    "labels": ("signal_id", "day", "code", "batch", "m1", "close", "t1"),
    "population": ("batch", "role", "code", "evidence"),
    "matches": ("batch", "id", "a", "b", "winner", "evidence"),
    "orders": (
        "order_id",
        "signal_id",
        "day",
        "code",
        "at",
        "side",
        "qty",
        "filled",
        "reason",
    ),
    "trades": (
        "order_id",
        "signal_id",
        "day",
        "code",
        "at",
        "side",
        "qty",
        "price",
        "amount",
        "cost",
        "realized",
    ),
    "equity": ("day", "nav", "cash", "market_value", "return", "drawdown", "benchmark"),
    "positions": ("code", "signal_id", "qty", "mark", "basis"),
    "rights": ("code", "ex_day", "old_qty", "new_qty", "receivable"),
}
TEXT = {"config", "data_coverage", "metrics", "study", "batches", "inputs"}
REQUIRED = (
    {f"{name}.json" for name in TEXT}
    | {f"{name}.parquet" for name in TABLES}
    | {"report.md", "report.html"}
)
FLOATS = {
    "amount",
    "cost",
    "mark",
    "basis",
    "price",
    "realized",
    "nav",
    "cash",
    "market_value",
    "return",
    "drawdown",
    "benchmark",
    "m1",
    "close",
    "t1",
}
INTS = {"rank", "id", "order_id", "qty", "filled", "old_qty", "new_qty"}


def encoded(data):
    return (
        json.dumps(data, ensure_ascii=False, allow_nan=False, sort_keys=True, indent=2)
        + "\n"
    ).encode()


def sha(data):
    return hashlib.sha256(data).hexdigest()


def frameworks():
    versions = {"python": platform.python_version()}
    for pkg in (
        "numpy",
        "pandas",
        "rqalpha",
        "vectorbt",
        "scipy",
        "numba",
        "pyarrow",
        "PyYAML",
        "pydantic",
        "plotly",
        "llvmlite",
    ):
        try:
            versions[pkg] = version(pkg)
        except PackageNotFoundError:
            versions[pkg] = None
    return versions


def code_identity():
    """计算隔离工作树代码摘要，便于识别未提交或运行中改动。"""

    def git(*args):
        return subprocess.run(
            ["git", "--no-optional-locks", "-C", str(ROOT), *args],
            check=True,
            capture_output=True,
            text=True,
            timeout=15,
        ).stdout.strip()

    try:
        commit = git("rev-parse", "--verify", "HEAD")
        dirty = bool(
            git("status", "--porcelain", "--untracked-files=normal", "--", "scripts")
        )
    except (subprocess.SubprocessError, OSError):
        commit, dirty = None, None
    scripts = ROOT / "scripts"
    selected = {
        scripts / "main.py",
        scripts / "cli/backtest.py",
        scripts / "requirements.txt",
        scripts / "backtest/requirements.txt",
        scripts / "backtest/reports/style.css",
    }
    for subdir in ("backtest", "analyzers", "db", "services", "utils", "tools"):
        selected.update((scripts / subdir).rglob("*.py"))
    for extension in ("*.css", "*.js", "*.html"):
        selected.update((scripts / "backtest/scorecard").glob(extension))
    digest = hashlib.sha256()
    for p in sorted(selected):
        if p.is_file() and not p.is_symlink():
            digest.update(
                str(p.relative_to(ROOT)).encode()
                + b"\0"
                + hashlib.sha256(p.read_bytes()).digest()
            )
    return {"commit": commit, "dirty": dirty, "source_sha256": digest.hexdigest()}


def _parquet(name, rows):
    import pyarrow as pa
    import pyarrow.parquet as pq

    keys = dict.fromkeys(TABLES[name])
    for r in rows:
        keys.update(dict.fromkeys(r))
    cols = {}
    for k in keys:
        values = [r.get(k) for r in rows]
        dtype = pa.float64() if k in FLOATS else pa.int64() if k in INTS else None
        if not dtype and all(v is None for v in values):
            dtype = pa.string()
        cols[k] = pa.array(values, type=dtype)
    sink = pa.BufferOutputStream()
    pq.write_table(pa.table(cols), sink, compression="zstd")
    return sink.getvalue().to_pybytes()


def check_id(run_id):
    if not isinstance(run_id, str) or not IDENTITY.fullmatch(run_id):
        raise ValueError("实验编号格式错误")
    return run_id


def _root(path):
    root = Path(path).absolute()
    # 写入口只来自程序设置。防止本地软链接悄悄把结果指向另一套归档。
    if root.is_symlink() or (root == OUTPUT and root.resolve() != root):
        raise ValueError("不使用软链接作为回测根目录")
    return root


def _target(root, run_id):
    folder = _root(root) / check_id(run_id)
    if folder.is_symlink() or not folder.is_dir():
        raise ValueError("找不到本地实验")
    return folder


def _read(folder, name):
    path = folder / name
    if path.is_symlink() or not path.is_file():
        raise ValueError(f"文件校验失败 {name}")
    return path.read_bytes()


@dataclass(frozen=True)
class Run:
    manifest: dict
    files: dict

    def rows(self, name):
        import pyarrow as pa
        import pyarrow.parquet as pq

        return (
            pq.ParquetFile(pa.BufferReader(self.files[name + ".parquet"]))
            .read()
            .to_pylist()
        )

    def json(self, name):
        return json.loads(self.files[name + ".json"])


def _manifest(folder):
    try:
        doc = json.loads(_read(folder, "manifest.json"))
        seal = doc.pop("seal")
        names = REQUIRED | (
            {"optimization.json"} if doc["operation"] == "optimize" else set()
        )
        if (
            seal != sha(encoded(doc))
            or doc["schema"] != SCHEMA
            or doc["run_id"] != folder.name
            or not isinstance(doc["files"], dict)
            or set(doc["files"]) != names
            or doc["summary"]["run_id"] != folder.name
        ):
            raise ValueError("不匹配")
        return {**doc, "seal": seal}
    except (KeyError, TypeError, AttributeError, ValueError, OSError) as exc:
        raise ValueError("实验清单校验失败") from exc


def load(root, run_id):
    folder = _target(root, run_id)
    doc = _manifest(folder)
    files = {}
    for name, checksum in doc["files"].items():
        raw = _read(folder, name)
        if sha(raw) != checksum:
            raise ValueError(f"文件校验失败 {name}")
        files[name] = raw
    return Run(doc, files)


def summary_for(doc):
    result = doc["summary"]
    if (
        doc["operation"] == "optimize"
        and result.get("score_contract") != "verified-slots-v2"
    ):
        return {
            **result,
            "status": "superseded",
            "stable": None,
            "warning": "旧版未逐槽核验，已停止使用该网格评分。",
        }
    return result


def existing_ids(root):
    folder = _root(root)
    return (
        {p.name for p in folder.iterdir() if IDENTITY.fullmatch(p.name)}
        if folder.is_dir()
        else set()
    )


def list_runs(root, limit=50):
    root = _root(root)
    rows = []
    failed = []
    if root.is_dir():
        for p in sorted(root.iterdir(), reverse=True):
            if not IDENTITY.fullmatch(p.name):
                continue
            try:
                rows.append(summary_for(_manifest(_target(root, p.name))))
            except ValueError:
                failed.append(p.name)
            if len(rows) >= limit:
                break
    return {"runs": rows, "unverified": failed, "verification": "manifest_only"}


def compare(root, ids):
    if not 2 <= len(ids) <= 12 or len(set(ids)) != len(ids):
        raise ValueError("需要 2 至 12 个不同的实验编号")
    docs = [load(root, i).manifest for i in ids]

    def same(key):
        return all(doc[key] == docs[0][key] for doc in docs[1:])

    same_universe = same("universe_sha256") and same("interval")
    return {
        "runs": [summary_for(d) for d in docs],
        "same_selected": same("selected_sha256")
        if all(d.get("selected_sha256") for d in docs)
        else None,
        "same_universe": same_universe,
        "same_inputs": same("input_sha256"),
        "same_interval": same("interval"),
        "same_execution": same("execution")
        if all(d["engine"] != "rqalpha" or "hold" in d["execution"] for d in docs)
        else None,
        "same_code": same("code"),
        "params": [d["params"] for d in docs],
        "versions": [d["strategy_versions"] for d in docs],
        "note": "核对原始信号全集、可选样本及成交假设，样本差异不解释为策略优劣。研究均值与组合净值分列。",
    }


def publish(root, documents, tables, metadata, summary):
    from .render import render

    now = datetime.now(TZ)
    run_id = now.strftime("bt-%Y%m%dT%H%M%S%f-") + uuid.uuid4().hex[:12]
    files = {k + ".json": encoded(v) for k, v in documents.items()}
    for name, rows in tables.items():
        files[name + ".parquet"] = _parquet(name, rows)
    checksums = {k: sha(v) for k, v in files.items()}
    result_sha = sha(encoded(checksums))
    summary = {
        **summary,
        "run_id": run_id,
        "created_at": now.isoformat(),
        "result_sha256": result_sha,
    }
    doc = {
        **metadata,
        "schema": SCHEMA,
        "run_id": run_id,
        "created_at": now.isoformat(),
        "summary": summary,
        "universe_sha256": checksums["signals.parquet"],
        "selected_sha256": sha(
            encoded(sorted(documents["study"]["selected"]["signal_ids"]))
        ),
        "result_sha256": result_sha,
    }
    md, html = render(doc, documents, tables)
    files["report.md"] = md.encode()
    files["report.html"] = html.encode()
    doc["files"] = {k: sha(v) for k, v in files.items()}
    doc["seal"] = sha(encoded(doc))
    if code_identity() != metadata["code"]:
        raise RuntimeError("运行期间代码发生变化，请重新检验")
    folder = _root(root) / run_id
    folder.mkdir(parents=True, mode=0o700, exist_ok=False)
    # manifest 最后发布。意外退出保留现场，读侧不会将半成品当作可用实验。
    for name, raw in files.items():
        with (folder / name).open("xb") as f:
            f.write(raw)
    with (folder / ".manifest").open("xb") as f:
        f.write(encoded(doc))
        f.flush()
        os.fsync(f.fileno())
    os.link(folder / ".manifest", folder / "manifest.json")
    (folder / ".manifest").unlink()
    result = load(root, run_id).manifest["summary"]
    if (folder.parent / "dashboard.html").is_file():
        from .home import refresh_experiments

        return refresh_experiments(folder.parent, result)
    return result
