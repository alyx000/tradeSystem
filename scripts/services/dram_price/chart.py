"""DRAM 价格最近趋势图：仅消费完整可信结构化快照。"""
from __future__ import annotations

import json
import math
import os
import tempfile
from pathlib import Path
from typing import Any


DEFAULT_TREND_POINTS = 12


def load_recent_complete_snapshots(
    history_dir: Path,
    current: dict[str, Any],
    *,
    limit: int = DEFAULT_TREND_POINTS,
) -> list[dict[str, Any]]:
    """读取近期完整快照；当前快照按来源更新时间覆盖同日历史文件。"""
    if limit < 1:
        raise ValueError("趋势窗口必须至少包含 1 期")

    by_source_day: dict[str, dict[str, Any]] = {}
    for path in sorted(Path(history_dir).glob("*.json")):
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        key = _complete_snapshot_key(payload)
        if key:
            by_source_day[key[:10]] = payload

    current_key = _complete_snapshot_key(current)
    if not current_key:
        raise ValueError("趋势图只能使用完整可信快照")
    by_source_day[current_key[:10]] = current
    return [by_source_day[key] for key in sorted(by_source_day)[-limit:]]


def render_trend_chart(snapshots: list[dict[str, Any]], output_path: Path) -> None:
    """生成一张三联趋势图：综合指数、DDR4 报价、DDR5 报价。"""
    if not snapshots:
        raise ValueError("趋势图至少需要 1 期完整快照")
    if any(_complete_snapshot_key(item) is None for item in snapshots):
        raise ValueError("趋势图不得使用 partial/source_failed 快照")

    cache_dir = Path(tempfile.gettempdir()) / "tradesystem-matplotlib"
    cache_dir.mkdir(parents=True, exist_ok=True)
    os.environ.setdefault("MPLCONFIGDIR", str(cache_dir))

    import matplotlib

    matplotlib.use("Agg")
    from matplotlib import font_manager, pyplot as plt

    _configure_fonts(plt, font_manager)
    labels = [_source_label(item) for item in snapshots]
    x = list(range(len(snapshots)))
    products = _ordered_products(snapshots)
    ddr4 = [item for item in products if item[1].upper().startswith("DDR4")]
    ddr5 = [item for item in products if item[1].upper().startswith("DDR5")]
    other = [item for item in products if item not in ddr4 and item not in ddr5]
    ddr5.extend(other)

    fig, axes = plt.subplots(3, 1, figsize=(13, 11), sharex=True)
    fig.patch.set_facecolor("#F5F7FA")
    for ax in axes:
        ax.set_facecolor("white")
        ax.grid(axis="y", color="#D9DEE7", linewidth=0.8, alpha=0.75)
        ax.spines[["top", "right"]].set_visible(False)

    index_values = [_number((item.get("dram_index") or {}).get("value")) for item in snapshots]
    axes[0].plot(x, index_values, color="#2563EB", marker="o", linewidth=2.4)
    axes[0].set_title("DRAM 综合指数", loc="left", fontsize=12, fontweight="bold")
    axes[0].set_ylabel("指数点位")

    _plot_quote_group(axes[1], snapshots, x, ddr4, "DDR4 颗粒公开报价")
    lower_title = "DDR5 与其他颗粒公开报价" if other else "DDR5 颗粒公开报价"
    _plot_quote_group(axes[2], snapshots, x, ddr5, lower_title)
    axes[2].set_xticks(x, labels, rotation=35, ha="right")
    axes[2].set_xlabel("CFM 来源更新时间（月-日）")

    fig.suptitle(
        f"CFM DRAM 最近趋势（最近 {len(snapshots)} 期）",
        fontsize=18,
        fontweight="bold",
        y=0.985,
    )
    fig.text(
        0.5,
        0.955,
        "仅使用 complete 可信快照；品种未出现时断线，不补零、不插值",
        ha="center",
        fontsize=10,
        color="#4B5563",
    )
    fig.text(
        0.01,
        0.012,
        "数据来源：CFM 闪存市场公开页面｜DDR 报价单位：美元｜仅作行业观察，不构成交易建议",
        ha="left",
        fontsize=8.5,
        color="#6B7280",
    )
    fig.tight_layout(rect=(0.02, 0.045, 0.98, 0.93))

    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{output_path.name}.", suffix=".png", dir=output_path.parent
    )
    os.close(fd)
    try:
        fig.savefig(tmp_name, format="png", dpi=160, bbox_inches="tight")
        os.replace(tmp_name, output_path)
    finally:
        plt.close(fig)
        try:
            os.unlink(tmp_name)
        except FileNotFoundError:
            pass


def _plot_quote_group(
    ax: Any,
    snapshots: list[dict[str, Any]],
    x: list[int],
    products: list[tuple[str, str]],
    title: str,
) -> None:
    for product_id, product_name in products:
        values = []
        for snapshot in snapshots:
            quote_map = {
                str(item.get("product_id")): item
                for item in snapshot.get("quotes") or []
            }
            values.append(_number((quote_map.get(product_id) or {}).get("current_price_usd")))
        ax.plot(x, values, marker="o", linewidth=1.8, markersize=4, label=product_name)
    ax.set_title(title, loc="left", fontsize=12, fontweight="bold")
    ax.set_ylabel("美元")
    if products:
        ax.legend(loc="upper left", ncol=2, fontsize=8.5, frameon=False)


def _ordered_products(snapshots: list[dict[str, Any]]) -> list[tuple[str, str]]:
    ordered: dict[str, str] = {}
    for quote in snapshots[-1].get("quotes") or []:
        product_id = str(quote.get("product_id") or "")
        product_name = str(quote.get("product") or product_id)
        if product_id:
            ordered[product_id] = product_name
    return list(ordered.items())


def _complete_snapshot_key(snapshot: dict[str, Any]) -> str | None:
    if snapshot.get("status") != "complete":
        return None
    source = snapshot.get("source") or {}
    key = str(source.get("source_updated_at") or "")
    if not key or not snapshot.get("quotes") or not snapshot.get("dram_index"):
        return None
    return key


def _source_label(snapshot: dict[str, Any]) -> str:
    value = str((snapshot.get("source") or {}).get("source_updated_at") or "")
    return value[5:10] if len(value) >= 10 else value


def _number(value: Any) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return math.nan


def _configure_fonts(plt: Any, font_manager: Any) -> None:
    for font_name in ["PingFang SC", "Heiti TC", "Arial Unicode MS"]:
        try:
            font_manager.findfont(font_name, fallback_to_default=False)
        except ValueError:
            continue
        plt.rcParams["font.sans-serif"] = [font_name, "DejaVu Sans"]
        break
    plt.rcParams["axes.unicode_minus"] = False
