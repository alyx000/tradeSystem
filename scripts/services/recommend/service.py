"""行业推荐服务编排：aggregator → llm_commentary → formatter → pusher。

CLI / API / scheduler 都调这一层。
"""
from __future__ import annotations

import logging
import sqlite3
from dataclasses import dataclass

from utils import raindrop_tracing as tracing

from .aggregator import AggregateResult, aggregate
from .formatter import render_daily
from .llm_commentary import comment
from .market_views import excerpt_options, selection_prompt

logger = logging.getLogger(__name__)


@dataclass
class RenderedRecommendation:
    title: str
    markdown: str
    result: AggregateResult


def run_recommend(
    conn: sqlite3.Connection,
    *,
    lookback_days: int,
    top_k: int,
    skip_llm: bool = False,
) -> RenderedRecommendation:
    """生成观察榜与有出处的观点摘录。dry-run 使用本地原句选择。"""
    # 工具边界：板块/大盘观点聚合（SQLite 查询）。
    with tracing.tool_span("aggregate_sectors") as agg_span:
        agg_span.record_input({"lookback_days": lookback_days, "top_k": top_k})
        result = aggregate(conn, lookback_days=lookback_days, top_k=top_k)
        agg_span.record_output(
            {
                "sectors": len(result.sectors),
                "market_views": len(result.market_views),
                "top_sectors": [s.sector_name for s in result.sectors[:top_k]],
            }
        )

    options = excerpt_options(result.market_views)
    commentary: str | None = None
    if not skip_llm and options:
        payload = selection_prompt(options)
        # 模型边界：Antigravity CLI 子进程点评（非 SDK 调用，手动建 span 记录 prompt/输出）。
        with tracing.tool_span("antigravity_commentary") as llm_span:
            llm_span.record_input(payload)
            commentary = comment(payload)
            llm_span.record_output(
                commentary if commentary is not None else "(LLM 降级：无输出)"
            )
        if commentary is None:
            logger.info("LLM 不可用，大盘判断降级展示原始观点")

    title, markdown = render_daily(result, commentary, options=options)
    return RenderedRecommendation(title=title, markdown=markdown, result=result)
