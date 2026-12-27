"""仅由全量检查加载。核对实际执行结果，避免漏收集或跳过历史回归用例。"""
from pathlib import Path
import re

import pytest


INDEX = Path(__file__).with_name("tests") / "regressions.tsv"


def read_cases(path: Path) -> dict[str, str]:
    required = {}
    for line_no, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if line.startswith("#") or not line:
            continue
        revision, _, node = line.partition("\t")
        if not re.fullmatch(r"[0-9a-f]{8,40}", revision) or not node or revision in required:
            raise pytest.UsageError(f"{path}:{line_no} 缺少提交号、用例或提交号重复")
        if node in required.values():
            raise pytest.UsageError(f"{path}:{line_no} 重复计算同一用例 {node}")
        required[revision] = node
    if not required:
        raise pytest.UsageError(f"{path} 为空")
    return required


def pytest_configure(config):
    config.pluginmanager.register(RegressionChecks(read_cases(INDEX)))


class RegressionChecks:
    def __init__(self, required):
        self.required = required
        self.passed = set()

    def pytest_runtest_logreport(self, report):
        if report.when == "call" and report.passed and not hasattr(report, "wasxfail"):
            self.passed.add(report.nodeid)

    def pytest_sessionfinish(self, session, exitstatus):
        if exitstatus != pytest.ExitCode.OK:
            return  # pytest 已报告失败、中断或没有收集到用例
        missing = [(rev, node) for rev, node in self.required.items() if node not in self.passed]
        if missing:
            session.exitstatus = pytest.ExitCode.TESTS_FAILED
            print("\n历史回归用例未实际通过。若已迁移，请复验后更新 tests/regressions.tsv")
            for rev, node in missing:
                print(f"  {rev}  {node}")
