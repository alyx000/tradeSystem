"""在独立目录安装后端依赖，核验通过后一次切换手工、测试和定时入口。"""
from __future__ import annotations

import fcntl
import hashlib
from importlib import metadata
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile


ROOT = Path(__file__).resolve().parents[1]
REQUIREMENTS = ROOT / "scripts/requirements.txt"
RUNTIME = ROOT / ".runtime/python"
SMOKE = """
import akshare, apscheduler, bs4, dotenv, fastapi, httpx, lxml, markdown, matplotlib
import numpy, openpyxl, pandas, PIL.Image, pydantic, pypdf, pytest, pytdx.hq
import reportlab.pdfgen.canvas, requests, tushare, uvicorn, xlrd, yaml, yfinance
from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.figure import Figure
FigureCanvasAgg(Figure()).draw()
"""


def check_version() -> str:
    version = (ROOT / ".python-version").read_text().strip()
    actual = "%d.%d" % sys.version_info[:2]
    if actual != version:
        raise RuntimeError(f"项目要求 Python {version}，实际为 {actual}。安装时可指定 PYTHON_BASE。")
    return version


def manifest_digest(version: str, contents: bytes) -> str:
    return hashlib.sha256(version.encode() + b"\n" + contents).hexdigest()


def check_pins() -> None:
    # pip check 核验包之间的关系，这里核对项目直接指定的版本。
    for line in REQUIREMENTS.read_text().splitlines():
        requirement = line.partition("#")[0].strip()
        if requirement:
            name, expected = requirement.split("==")
            try:
                actual = metadata.version(name)
            except metadata.PackageNotFoundError:
                raise RuntimeError(f"缺少依赖 {name}=={expected}") from None
            if actual != expected:
                raise RuntimeError(f"{name} 需要 {expected}，实际为 {actual}")


def verify(python: Path) -> None:
    subprocess.run([python, "-I", ROOT / "scripts/bootstrap_python.py", "--check-pins"], check=True)
    subprocess.run([python, "-Im", "pip", "check"], check=True)
    subprocess.run([python, "-I", "-c", SMOKE], check=True)


def bootstrap() -> None:
    version = check_version()
    RUNTIME.mkdir(parents=True, exist_ok=True)
    current = RUNTIME / "current"
    with (RUNTIME / "install.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        contents = REQUIREMENTS.read_bytes()
        digest = manifest_digest(check_version(), contents)
        stamp = current / ".requirements-sha256"
        if current.is_symlink() and stamp.is_file() and stamp.read_text().strip() == digest:
            try:
                verify(current / "bin/python")
            except (OSError, subprocess.CalledProcessError):
                print("已启用环境校验失败，正在新建环境。", file=sys.stderr)
            else:
                (RUNTIME / "legacy-system-python").unlink(missing_ok=True)
                print(f"Python {version} 环境已就绪：{current.resolve()}", flush=True)
                return

        # venv 内的脚本带有绝对路径。创建后保留原目录，仅原子替换 current 链接。
        candidate = Path(tempfile.mkdtemp(prefix="env-", dir=RUNTIME))
        link = RUNTIME / (candidate.name + ".link")
        try:
            subprocess.run([sys.executable, "-Im", "venv", candidate], check=True)
            python = candidate / "bin/python"
            pinned = candidate / "requirements.txt"
            pinned.write_bytes(contents)
            subprocess.run([python, "-Im", "pip", "install", "-r", pinned], check=True)
            verify(python)
            if manifest_digest(check_version(), REQUIREMENTS.read_bytes()) != digest:
                raise RuntimeError("安装期间 Python 版本或依赖清单发生变化，请重试。")
            (candidate / ".requirements-sha256").write_text(digest + "\n")
            link.symlink_to(candidate.name)
            os.replace(link, current)
        finally:
            link.unlink(missing_ok=True)
            if not current.is_symlink() or os.readlink(current) != candidate.name:
                shutil.rmtree(candidate)
        (RUNTIME / "legacy-system-python").unlink(missing_ok=True)
        print(f"项目 Python 已启用：{candidate}", flush=True)


def main() -> None:
    args = sys.argv[1:]
    if not args:
        bootstrap()
    elif args in (["--check-pins"], ["--check-ready"]):
        version = check_version()
        if args == ["--check-ready"]:
            stamp = Path(sys.prefix) / ".requirements-sha256"
            if not stamp.is_file() or stamp.read_text().strip() != manifest_digest(version, REQUIREMENTS.read_bytes()):
                raise RuntimeError("当前依赖清单已有变化，请重新执行 make bootstrap-python。")
        check_pins()
    elif args == ["--verify"]:
        verify(Path(sys.executable))
    else:
        raise SystemExit("用法：bootstrap_python.py [--verify | --check-ready | --check-pins]")


if __name__ == "__main__":
    try:
        main()
    except (OSError, RuntimeError, subprocess.CalledProcessError) as exc:
        raise SystemExit(f"项目环境未就绪。{exc}") from None
