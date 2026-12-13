"""自包含中文页面。公开字段独立投影，脚本不含外来文本或远程资源。"""

from __future__ import annotations

import base64
import hashlib
import json
from html import escape
from pathlib import Path

from ..reports.formatting import STATUS, pct
from .metrics import (
    MIN_DAYS,
    MIN_SIGNALS,
    MIN_TREND_DAYS,
    MIN_TREND_PICKS,
    RESAMPLES,
    SCOPES,
    trend_options,
)

HERE = Path(__file__).resolve().parent


def security_policy(script):
    sha = base64.b64encode(hashlib.sha256(script.encode()).digest()).decode("ascii")
    return (
        "default-src 'none'; style-src 'unsafe-inline'; "
        f"script-src 'sha256-{sha}'; object-src 'none'; base-uri 'none'; form-action 'none'"
    )


def public_samples(samples):
    # 在单文件中保留检索必需的字段，逐条路径和因子仍在同包的明细中。
    rows = {}
    for s in samples:
        rows.setdefault(s["row_id"], {}).setdefault(s["day"], []).append(
            [
                s["code"],
                s["name"],
                s["rank"],
                s["reason"],
                s["base"],
                s["returns"],
                s["gap_day"],
                s["gap_reason"],
            ]
        )
    return rows


def _data(obj):
    text = json.dumps(
        obj, ensure_ascii=False, allow_nan=False, separators=(",", ":"), sort_keys=True
    )
    return text.replace("&", r"\u0026").replace("<", r"\u003c").replace(">", r"\u003e")


def fallback(doc):
    rows = []
    for series in doc["rows"]:
        t1 = series["scopes"]["observed"]["horizons"]["1"]
        rows.append(
            f"<tr><th>{escape(series['title'])}</th><td>{t1['days']}</td><td>{t1['n']}</td>"
            f"<td>{pct(t1['rate'])}</td><td>{pct(t1['mean_daily'])}</td><td>{pct(t1['drawdown'])}</td></tr>"
        )
    return (
        "<table><tr><th>策略</th><th>天数</th><th>人次</th><th>上涨占比</th><th>日均</th><th>回撤</th></tr>"
        + "".join(rows)
        + "</table>"
    )


def render(doc, samples):
    # 趋势仅供展示，保持原成绩单、样本文件和对外 JSON 不变。
    trends = [
        {key: trend_options(row["daily"], scope=key) for key in SCOPES}
        for row in doc["rows"]
    ]
    template = (HERE / "page.html").read_text()
    css = (HERE / "style.css").read_text()
    script = (HERE / "page.js").read_text()
    return (
        template.replace("%%POLICY%%", security_policy(script))
        .replace("%%DATE%%", escape(doc["date"]))
        .replace("%%START%%", escape(doc["start"]))
        .replace("%%STATUS%%", STATUS[doc["status"]])
        .replace("%%STRATEGIES%%", str(len(doc["strategies"])))
        .replace("%%DAYS%%", str(len(doc["days"])))
        .replace("%%MIN_DAYS%%", str(MIN_DAYS))
        .replace("%%MIN_SIGNALS%%", str(MIN_SIGNALS))
        .replace("%%TREND_DAYS%%", str(MIN_TREND_DAYS))
        .replace("%%TREND_PICKS%%", str(MIN_TREND_PICKS))
        .replace("%%RESAMPLES%%", str(RESAMPLES))
        .replace("%%STYLE%%", css)
        .replace("%%SCRIPT%%", script)
        .replace("%%FALLBACK%%", fallback(doc))
        .replace(
            "%%PAYLOAD%%",
            _data({"doc": doc, "stocks": public_samples(samples), "trends": trends}),
        )
    )
