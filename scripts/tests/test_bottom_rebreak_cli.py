"""bottom-rebreak CLI 的 incomplete 退出码与告警语义。"""
from __future__ import annotations

from types import SimpleNamespace


class _Conn:
    def execute(self, *_args, **_kwargs):
        return self

    def fetchone(self):
        return (1,)

    def close(self):
        return None


class _Registry:
    def initialize_all(self):
        return None


def test_partial_writes_report_pushes_warning_and_exits_nonzero(monkeypatch, tmp_path):
    import main
    from cli import bottom_rebreak

    partial = {
        "status": "partial", "date": "2026-08-04", "candidates": [],
        "source_errors": ["stock_history_unavailable:1/126"],
    }
    pushed: list[tuple[str, str]] = []
    monkeypatch.setattr(bottom_rebreak, "get_readonly_connection", lambda: _Conn())
    monkeypatch.setattr(main, "setup_providers", lambda _config: _Registry())
    monkeypatch.setattr(bottom_rebreak.scanner, "run_daily", lambda *_args, **_kwargs: partial)
    monkeypatch.setattr(bottom_rebreak.renderer, "render_daily", lambda _result: "partial report")
    monkeypatch.setattr(
        bottom_rebreak.renderer, "write_report",
        lambda *_args, **_kwargs: tmp_path / "2026-08-04.md",
    )
    monkeypatch.setattr(
        bottom_rebreak, "_push_to_dingtalk",
        lambda title, markdown: pushed.append((title, markdown)) or True,
    )
    args = SimpleNamespace(
        date="2026-08-04", min_pct=0.0, min_amount=0.0,
        dry_run=False, no_push=False,
    )

    exit_code = bottom_rebreak._run_daily({}, args)

    assert exit_code == 1
    assert pushed == [("低位换手再突破数据不完整 · 2026-08-04", "partial report")]
