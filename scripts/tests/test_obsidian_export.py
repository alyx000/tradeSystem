"""ObsidianExporter 隔离单测（替代早期依赖固定日期与 VPS 路径的旧集成测试）。"""
from __future__ import annotations

import importlib
import sys
from pathlib import Path

import dotenv
import yaml


def _write_sample_review(ts_dir: Path, date_str: str) -> Path:
    day_dir = ts_dir / "daily" / date_str
    day_dir.mkdir(parents=True, exist_ok=True)
    payload = {
        "date": date_str,
        "market_overview": {
            "direction": {"trend": "震荡上行", "ma5w_position": "线上"},
            "node": {"current": "分歧转一致", "expectation": "观察承接"},
            "indices": {"shanghai": {"close": 3300.5, "change_pct": 0.85}},
            "total_volume": {"amount_billion": 12800, "vs_yesterday": "+800亿"},
        },
        "sectors": {
            "main_theme": {"name": "机器人", "status": "主升", "node": "分歧回流"},
            "strongest_today": [{"name": "算力", "reason": "放量领涨"}],
        },
        "emotion_cycle": {"phase": "修复"},
        "style_analysis": {},
        "leaders": {},
        "nodes": {},
        "positions": [],
        "next_day_plan": {"key_factor": "主线承接"},
        "summary": {"one_sentence": "复盘摘要样本"},
    }
    yaml_path = day_dir / "review.yaml"
    yaml_path.write_text(yaml.safe_dump(payload, allow_unicode=True), encoding="utf-8")
    return yaml_path


def test_export_daily_review_and_export_all(tmp_path: Path, monkeypatch):
    ts_dir = tmp_path / "repo"
    ob_dir = tmp_path / "vault"
    date_str = "2026-04-15"
    _write_sample_review(ts_dir, date_str)

    # 隔离模块级 load_dotenv，避免加载本机真实 scripts/.env。
    monkeypatch.setattr(dotenv, "load_dotenv", lambda *args, **kwargs: False)
    monkeypatch.delenv("OBSIDIAN_DIR", raising=False)
    mod = sys.modules.get("generators.obsidian_export")
    if mod is None:
        mod = importlib.import_module("generators.obsidian_export")
    else:
        mod = importlib.reload(mod)

    exporter = mod.ObsidianExporter(tradesystem_dir=str(ts_dir), obsidian_dir=str(ob_dir))
    md_path = exporter.export_daily_review(date_str)

    assert md_path is not None
    exported = Path(md_path)
    assert exported == ob_dir / "daily-reviews" / "2026" / f"{date_str}.md"
    content = exported.read_text(encoding="utf-8")
    assert f"# {date_str} 复盘笔记" in content
    assert "## 一、大盘分析" in content
    assert "- **趋势**: 震荡上行" in content
    assert "## 二、板块梳理" in content
    assert "## 三、情绪周期" in content
    assert "## 七、持仓检视" in content
    assert "## 八、次日计划" in content
    assert "复盘摘要样本" in content
    assert "| 上证指数 | 3300.5 | +0.85% |" in content

    results = exporter.export_all(date_str)
    assert results["date"] == date_str
    assert results["review"] == str(exported)
    assert results["post_market"] is None
