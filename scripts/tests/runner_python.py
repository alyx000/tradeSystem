"""为临时仓库里的假采集器接入当前测试解释器。"""
from pathlib import Path
import shlex
import sys


def install_project_python(scripts: Path) -> None:
    launcher = scripts / "project-python"
    launcher.write_text(f'#!/bin/sh\nexec {shlex.quote(sys.executable)} "$@"\n')
    launcher.chmod(0o700)
