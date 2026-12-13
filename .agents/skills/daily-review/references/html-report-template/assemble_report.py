#!/usr/bin/env python3
"""组装并校验每日多 Agent 盘后复盘 HTML（compact-v2）。

用法：
    python3 assemble_report.py <TMP目录> <YYYY-MM-DD> [--output PATH]

TMP 必须包含 7 个正式 chunk：
    b<DATE>_{head,s0,s1,s2,s456,s7t,s8ops}.html

新版正式报告不再生成「仓位环境与纪律参考（影子）」和「次日推演」。
组装器仍可以校验已归档的旧版 8-chunk HTML，但新生成默认走 7-chunk 布局。

默认输出 ``data/reports/复盘_<DATE>.html``；``--output`` 可用于生成不覆盖正式
档案的验收样例。组装器只做确定性校验，不会在超限时自动删字或截表。
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import math
import os
import re
import sqlite3
import sys
import tempfile
import unicodedata
from dataclasses import dataclass, field
from datetime import date as date_type, datetime, timedelta
from html import escape
from html.parser import HTMLParser
from pathlib import Path
from statistics import median
from typing import Mapping, Sequence
from urllib.parse import urlparse

import yaml


REPORT_SCHEMA = "compact-v2"
CAPACITY_MANIFEST_SCHEMA = "capacity-health-v1"
NEW_HIGH_MANIFEST_SCHEMA = "rolling-new-high-structure-v1"
INDEX_INTRADAY_MANIFEST_SCHEMA = "index-intraday-structure-v1"
STYLE_MARKET_EFFECT_SCHEMA = "style-market-effect-v1"
CAPACITY_MIN_UNIVERSE = 4_000
CAPACITY_MAX_REPORT_LAG_DAYS = 10
CAPACITY_MAX_TRADE_GAP_DAYS = 10
NEW_HIGH_MAX_TRADE_GAP_DAYS = 14
CHUNK_ORDER = ("head", "s0", "s1", "s2", "s456", "s7t", "proj", "s8ops")
ANCHOR_MAP = {
    "head": ("tldr", "factor"),
    "s0": ("s0",),
    "s1": ("s1",),
    "s2": ("s2",),
    "s456": ("s3", "s4", "s5", "s6"),
    "s7t": ("s7", "teachers", "industry", "cognition", "exposure"),
    "proj": ("proj",),
    "s8ops": ("s8", "ops"),
}
REQUIRED_ANCHORS = tuple(anchor for chunk in CHUNK_ORDER for anchor in ANCHOR_MAP[chunk])
NAV_LABELS = {
    "tldr": "速览",
    "s0": "判分",
    "s1": "大盘",
    "s2": "板块",
    "s3": "情绪",
    "s4": "风格",
    "s5": "龙头",
    "s6": "节点",
    "s7": "持仓",
    "teachers": "老师",
    "industry": "行业",
    "cognition": "认知",
    "exposure": "仓位",
    "factor": "因子",
    "proj": "推演",
    "s8": "计划",
    "ops": "缺口",
}
NAV = tuple((anchor, NAV_LABELS[anchor]) for anchor in REQUIRED_ANCHORS)

CURRENT_REPORT_LAYOUT = "without-exposure-proj"
CURRENT_CHUNK_ORDER = ("head", "s0", "s1", "s2", "s456", "s7t", "s8ops")
CURRENT_ANCHOR_MAP = {
    "head": ("tldr", "factor"),
    "s0": ("s0",),
    "s1": ("s1",),
    "s2": ("s2",),
    "s456": ("s3", "s4", "s5", "s6"),
    "s7t": ("s7", "teachers", "industry", "cognition"),
    "s8ops": ("s8", "ops"),
}
CURRENT_REQUIRED_ANCHORS = tuple(
    anchor
    for chunk in CURRENT_CHUNK_ORDER
    for anchor in CURRENT_ANCHOR_MAP[chunk]
)
CURRENT_NAV = tuple(
    (anchor, NAV_LABELS[anchor]) for anchor in CURRENT_REQUIRED_ANCHORS
)

TLDR_CHAR_LIMIT = 500
VISIBLE_CHAR_TARGET = 6_000
VISIBLE_CHAR_LIMIT = 10_500
VISIBLE_TABLE_LIMIT = 12
VISIBLE_ROW_LIMIT = 80
EVIDENCE_CHAR_LIMIT = 40_000
EVIDENCE_TABLE_LIMIT = 60
EVIDENCE_ROW_LIMIT = 400
FACTOR_MODES = frozenset({"formal", "rule_only", "shadow", "no_data"})
FACTOR_STATUS_TEXTS = {
    "formal": frozenset({"[事实]状态：正式factor-score已完成"}),
    "rule_only": frozenset({"[事实]状态：rule_only结果，仅作只读引用"}),
    "shadow": frozenset(
        {
            "[事实]状态：本日未运行正式factor-score；本日仅影子口径，不写库",
            "[事实]状态：本日尚未评分；本日仅影子口径，不写库",
            "[事实]状态：正式factor-score完成条件未满足；本日仅影子口径，不写库",
        }
    ),
}
FACTOR_SHADOW_STALE_STATUS_RE = re.compile(
    r"\A\[事实\]状态：正式factor-score停在(?:\d{4}|\d{4}-\d{2}-\d{2})；"
    r"本日仅影子口径，不写库\Z"
)
FACTOR_NO_DATA_STATEMENTS = frozenset(
    {"[事实]本日无可判数据", "[事实]本日无新增"}
)
FACTOR_NO_DATA_INLINE_TAGS = frozenset(
    {"b", "code", "em", "i", "p", "span", "strong"}
)
FACTOR_DETAIL_KEYS = (
    "market_node",
    "sector_rhythm",
    "style_regime",
    "leader_signal",
)
EXPOSURE_MODES = frozenset({"shadow", "fallback", "conflicted", "no_data"})
EXPOSURE_TIERS = {
    "defensive": "防守档",
    "cautious": "谨慎档",
    "neutral": "中性档",
    "constructive": "偏积极档",
    "undetermined": "不可判",
}
EXPOSURE_SOURCES = ("market", "cognition", "teacher")
EXPOSURE_EVIDENCE_ITEMS = (*EXPOSURE_SOURCES, "portfolio")
EXPOSURE_SOURCE_STATUSES = frozenset(
    {"complete", "conflicted", "missing", "stale"}
)
EXPOSURE_BOUNDARY = "read-only-environment-rating"
EXPOSURE_CONDITION_TEXTS = {
    "confirm-if": {
        "market-structure-holds": "[判断]上行门:次日指数结构与市场节点维持。",
        "volume-breadth-improves": "[判断]上行门:次日量能与涨跌家数改善。",
        "risk-signals-ease": "[判断]上行门:次日跌停与高位负反馈缓和。",
        "sources-remain-aligned": (
            "[判断]上行门:次日市场事实继续与认知、老师观点一致。"
        ),
    },
    "invalidate-if": {
        "market-structure-weakens": (
            "[判断]下行门:次日指数结构或市场节点转弱。"
        ),
        "volume-breadth-deteriorates": (
            "[判断]下行门:次日缩量且下跌家数扩散。"
        ),
        "risk-signals-worsen": (
            "[判断]下行门:次日跌停或高位负反馈扩散。"
        ),
        "source-conflict-emerges": (
            "[判断]下行门:次日市场事实与认知、老师观点出现实质冲突。"
        ),
    },
}
EXPOSURE_PORTFOLIO_EVIDENCE_NOT_READ_TEXT = (
    "[事实]对账留痕:本次未读取组合事实层。"
)
EXPOSURE_REVIEW_DATE_MAX_DAYS = 10
EXPOSURE_RETRY_REVIEW_DATE_MAX_DAYS = 20
EXPOSURE_COGNITION_STATUSES = frozenset(
    {"active", "candidate", "none"}
)
EXPOSURE_COGNITION_AVAILABILITY = frozenset(
    {"active", "candidate_only", "none"}
)
EXPOSURE_TIER_TEXTS = frozenset(EXPOSURE_TIERS.values())
EXPOSURE_FALLBACK_TIERS = frozenset({"defensive", "cautious", "neutral"})
EXPOSURE_FALLBACK_MARKET_STATE_KEYS = (
    "data-market-breadth-state",
    "data-market-volume-state",
    "data-market-structure-state",
)
EXPOSURE_FALLBACK_MARKET_STATES = {
    "data-market-breadth-state": frozenset({"weak", "improving", "stable"}),
    "data-market-volume-state": frozenset({"weak", "stable", "improving"}),
    "data-market-structure-state": frozenset(
        {"weak", "unconfirmed", "stable"}
    ),
}
EXPOSURE_FALLBACK_GENERIC_CONDITIONS = {
    "confirm-if": frozenset(
        {
            "market-structure-holds",
            "volume-breadth-improves",
            "risk-signals-ease",
        }
    ),
    "invalidate-if": frozenset(
        {
            "market-structure-weakens",
            "volume-breadth-deteriorates",
            "risk-signals-worsen",
        }
    ),
}
EXPOSURE_VISIBLE_ALLOWED_TAGS = frozenset(
    {
        "a",
        "b",
        "br",
        "code",
        "details",
        "em",
        "h2",
        "i",
        "li",
        "p",
        "section",
        "span",
        "strong",
        "ul",
    }
)
EXPOSURE_FORBIDDEN_TAGS = frozenset(
    {"button", "form", "input", "option", "select", "textarea"}
)
EXPOSURE_EMPTY_EVIDENCE_VALUES = frozenset(
    {"", "none", "missing", "unknown", "placeholder", "占位"}
)
EXPOSURE_EVIDENCE_ID_RES = {
    "market": re.compile(
        r"^(?:market_facts|market_timing_signal):\d{4}-\d{2}-\d{2}$"
    ),
    "cognition": re.compile(
        r"^trading_cognitions:cog_[0-9a-f]{8}"
        r"(?:,cog_[0-9a-f]{8})*$"
    ),
    "teacher": re.compile(r"^teacher_notes:[1-9]\d*(?:,[1-9]\d*)*$"),
    "portfolio": re.compile(r"^portfolio_reconciliation:\d{4}-\d{2}-\d{2}$"),
}
EXPOSURE_EVIDENCE_LOOKUP_RES = {
    "market": re.compile(r"^lookup:market:\d{4}-\d{2}-\d{2}$"),
    "cognition": re.compile(
        r"^lookup:trading_cognitions:\d{4}-\d{2}-\d{2}$"
    ),
    "teacher": re.compile(r"^lookup:teacher_notes:\d{4}-\d{2}-\d{2}$"),
    "portfolio": re.compile(r"^lookup:portfolio:\d{4}-\d{2}-\d{2}$"),
}
# 2026-07-25 用户裁定：**「不给仓位建议」红线全系统删除**，`exposure` 可以直接给档位与比例
# （五成 / 七成 / 动态满仓 / 加仓 / 减仓 / 风险预算升降档 …）。
#
# 但顶层红线清单里「不做具体买卖建议」用户未要求删除，故本门**只收窄不拆除**：仓位族全部移出，
# 买卖动作族（买入 / 卖出 / 增持 / 减持 / 清仓 / 建仓 …）保留。两条红线原先混在同一个正则里，
# 整个删掉会连买卖门一起失守——这是收窄而非拆除的唯一理由，改动此处前请先确认是哪条红线要动。
EXPOSURE_DISALLOWED_VISIBLE_RE = re.compile(
    r"(?:买入|卖出|买进|抛出|持有|增持|减持|增配|减配|降配|"
    r"加码|减码|进场|离场|介入|退出|回避|"
    r"清仓|建仓|补仓)"
)
EXPOSURE_FALLBACK_CARD_VISIBLE_MARKERS = (
    "[判断]上行门(六项全满足):",
    "[判断]下行门(任一成立):",
    "[事实]缺口/复核:",
)
EXPOSURE_HEADING_TEXTS = frozenset(
    {
        "仓位环境与纪律参考(影子)",
        "🧭仓位建议与收盘验证门(影子)",
    }
)

VOID_TAGS = {
    "area",
    "base",
    "br",
    "col",
    "embed",
    "hr",
    "img",
    "input",
    "link",
    "meta",
    "param",
    "source",
    "track",
    "wbr",
}
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
SCRIPT_NETWORK_RE = re.compile(
    r"(?:\bfetch\s*\(|\bXMLHttpRequest\b|\bWebSocket\s*\(|\bEventSource\s*\(|"
    r"\bsendBeacon\s*\(|\bimport\s*\()",
    re.IGNORECASE,
)
CSS_IMPORT_RE = re.compile(r"@import\b", re.IGNORECASE)
CSS_URL_RE = re.compile(r"url\s*\(\s*(['\"]?)(.*?)\1\s*\)", re.IGNORECASE)
RESOURCE_ATTRIBUTES = {
    "audio": ("src",),
    "base": ("href",),
    "embed": ("src",),
    "feimage": ("href", "xlink:href"),
    "iframe": ("src",),
    "img": ("src", "srcset"),
    "image": ("href", "xlink:href"),
    "input": ("src",),
    "link": ("href",),
    "object": ("data",),
    "script": ("src",),
    "source": ("src", "srcset"),
    "track": ("src",),
    "use": ("href", "xlink:href"),
    "video": ("src", "poster"),
}
ACTIVE_RESOURCE_TAGS = {"base", "embed", "iframe", "link", "object", "script"}
CAPACITY_NONE_TEXT = "[事实]本日无可确认容量中军"
CAPACITY_MISSING_TEXT = "[事实]容量排名数据不完整，本日无法判定"
CAPACITY_SOURCE_STATUSES = frozenset({"complete", "partial", "failed"})
CAPACITY_CODE_RE = re.compile(r"^\d{6}\.(?:SH|SZ|BJ)$")
STRUCTURED_CONTRACT_ATTRIBUTES = (
    "data-teacher-core-anchors",
    "data-teacher-index-levels",
    "data-incremental-capital",
    "data-big-picture",
    "data-cross-asset-context",
    "data-rmb-fx-observation",
    "data-rmb-fx-chart",
    "data-index-intraday-verdict",
    "data-index-intraday-structure",
    "data-emotion-leader",
    "data-emotion-change",
    "data-emotion-height-chart",
    "data-shock-feedback",
    "data-board-break-feedback",
    "data-board-feedback-trend",
    "data-core-feedback-trend",
    "data-sector-adjustment-risk",
    "data-sector-increment",
    "data-trend-review-evidence",
    "data-strong-stock-feedback",
    "data-strong-feedback-history",
    "data-sector-core-linkage",
    "data-index-repair",
    "data-theme-launch",
    "data-theme-feedback",
    "data-board-break-ranking",
    "data-wave-evidence",
    "data-market-strength",
    "data-zhong-prefix-effect",
    "data-style-board-break-feedback",
    "data-style-market-effect",
    "data-style-low-price-effect",
    "data-style-shock-feedback",
    "data-emotion-node",
    "data-sector-concentration",
    "data-sector-labels",
    "data-rising-recognition",
    "data-falling-recognition",
    "data-new-high-structure",
    "data-event-window",
)
BIG_PICTURE_REQUIRED_TERM_GROUPS = (
    ("大势",),
    ("大类资产", "跨资产"),
    ("外汇", "人民币即期", "USD/CNY"),
    ("掉期", "C-Swap"),
)
CROSS_ASSET_MISSING_TEXT = "[事实]大类资产数据不完整，本日无法判定"
CROSS_ASSET_SOURCE_STATUSES = frozenset({"complete", "partial"})
CROSS_ASSET_ROW_STATUSES = frozenset({"ok", "latest_available"})
CROSS_ASSET_CLASSES = frozenset(
    {
        "global-equity",
        "china-risk",
        "commodity",
        "volatility",
        "rates",
    }
)
RMB_FX_MISSING_TEXT = "[事实]人民币即期与1YC-Swap数据不完整，本日无法判定"
RMB_FX_SOURCE_STATUSES = frozenset({"complete", "partial"})
RMB_FX_AVAILABLE_ROW_STATUSES = frozenset({"ok", "latest_available"})
RMB_FX_ROW_STATUSES = frozenset(
    {*RMB_FX_AVAILABLE_ROW_STATUSES, "missing"}
)
RMB_FX_CHART_MISSING_TEXT = (
    "[事实]USD/CNY即期与1YC-Swap可用汇率观测不足8个日期，暂不绘制趋势图"
)
RMB_FX_CHART_MIN_POINTS = 8
RMB_FX_CHART_MAX_POINTS = 15
# CFETS / SHCH, 中汇交发（2025）469号, CNY only (not USD settlement holidays).
# Unknown years remain conservative weekday gaps. Valid observations always win.
RMB_FX_CNY_HOLIDAY_SOURCE = (
    "https://www.shclearing.cn/qsywzq/whzq/202512/t20251218_1695073.html"
)
RMB_FX_CNY_HOLIDAYS = frozenset(
    "2026-" + day for day in (
        "01-01", "01-02", "02-16", "02-17", "02-18", "02-19", "02-20",
        "02-23", "04-06", "05-01", "05-04", "05-05", "06-19", "09-25",
        "10-01", "10-02", "10-05", "10-06", "10-07",
    )
)
INDEX_INTRADAY_EXPECTED_ROWS = 18
INDEX_INTRADAY_PERIODS = ("15m", "30m", "60m")
INDEX_INTRADAY_INDEXES = {
    "shanghai": ("上证", 1, "000001", ""),
    "shenzhen": ("深成", 0, "399001", ""),
    "chinext": ("创业板", 0, "399006", ""),
    "star50": ("科创50", 1, "000688", ""),
    "cni2000-proxy": ("国证2000代理", 0, "399303", "中证2000近似代理"),
    "average-price": ("平均股价", 1, "880003", "通达信平均股价"),
}
INDEX_INTRADAY_PERIOD_META = {
    "15m": (1, 400),
    "30m": (2, 300),
    "60m": (3, 240),
}
INDEX_INTRADAY_MISSING_TEXT = (
    "[事实]指数15/30/60分钟结构数据不完整，本日无法判定"
)
INDEX_INTRADAY_OPS_MARKER = "指数15/30/60分钟结构数据不完整"
EMOTION_LEADER_MISSING_TEXT = (
    "[事实]情绪核心生命周期报告缺失或不可解析，本日无法完成该模块"
)
EMOTION_LEADER_NONE_TEXT = "[事实]本日情绪核心生命周期活跃池为空"
EMOTION_LEADER_MAX_ROWS = 12
EMOTION_LEADER_CODE_RE = re.compile(r"^\d{6}\.(?:SH|SZ|BJ)$")
EMOTION_LEADER_STATUSES = frozenset({"ok", "partial", "source_failed"})
EMOTION_LEADER_WAVE_LABELS = frozenset(
    {"单波", "二波", "多波", "二波候选", "多波候选", "未计算"}
)
EMOTION_HEIGHT_CHART_MISSING_TEXT = (
    "[事实]非ST最高连板高度可用历史不足2个交易日，暂不绘制趋势图"
)
EMOTION_HEIGHT_CHART_MIN_POINTS = 2
EMOTION_HEIGHT_CHART_MAX_SAMPLES = 20
EMOTION_NODE_NONE_TEXT = (
    "[事实]今日非ST连板最高高度未超过近20个开放日高度,"
    "未触发情绪启动日节点联动"
)
EMOTION_NODE_MISSING_TEXT = (
    "[事实]情绪高度节点证据不完整,本日无法判定启动日节点联动"
)
EMOTION_NODE_LOOKBACK_OPEN_DAYS = 20
EMOTION_NODE_LAUNCH_METHODS = frozenset({"limit_chain", "calendar_inferred"})
SHOCK_FEEDBACK_NONE_TEXT = "[事实]异动监管反馈回看窗口内无事件"
SHOCK_FEEDBACK_MISSING_TEXT = "[事实]异动监管反馈数据不完整，本日无法判定"
BOARD_BREAK_FEEDBACK_NONE_TEXT = "[事实]本日无断板股次日反馈样本"
BOARD_BREAK_FEEDBACK_MISSING_TEXT = "[事实]断板股次日反馈数据不完整，本日无法判定"
STYLE_BOARD_BREAK_FEEDBACK_NONE_TEXT = "[事实]本日无断板股次日赚钱效应样本"
STYLE_BOARD_BREAK_FEEDBACK_MISSING_TEXT = (
    "[事实]断板股次日赚钱效应数据不完整，本日无法判定"
)
STYLE_MARKET_EFFECT_MISSING_TEXT = (
    "[事实]涨停宽度、连板延续与北交所数据不完整，本日无法判定"
)
STYLE_LOW_PRICE_EFFECT_MISSING_TEXT = (
    "[事实]低价股赚钱效应数据不完整，本日无法判定"
)
STYLE_LOW_PRICE_EFFECT_OPS_MARKER = "低价股赚钱效应数据不完整"
STYLE_LOW_PRICE_BANDS = (
    ("price_le_5", "le5", "≤5元"),
    ("price_5_to_10", "5to10", "5～10元"),
)
STYLE_SHOCK_FEEDBACK_NONE_TEXT = "[判断]严重异动反馈回看窗口内无事件"
STYLE_SHOCK_FEEDBACK_MISSING_TEXT = (
    "[判断]严重异动反馈数据不完整，本日无法判定"
)
STYLE_MARKET_EFFECT_MAX_SAMPLES = 5
STYLE_MARKET_EFFECT_MAX_BSE_DISPLAY = 8
STYLE_BOARD_WIDTHS = (10, 20, 30)
STYLE_SHOCK_HORIZONS = (1, 3, 5, 10)
FEEDBACK_CODE_RE = re.compile(r"^\d{6}(?:\.(?:SH|SZ|BJ))?$")
SECTOR_CONCENTRATION_NONE_TEXT = "[事实]本日无可用板块集中度数据"
SECTOR_CONCENTRATION_MISSING_TEXT = "[事实]板块集中度数据不完整，本日无法判定"
SECTOR_LABELS_NONE_TEXT = "[事实]本日半年线、年线与近期价量共振标签均无命中板块"
SECTOR_LABELS_MISSING_TEXT = "[事实]板块趋势标签数据不完整，本日无法判定"
SECTOR_LABELS_CODE_RE = re.compile(r"^\d{6}\.SI$")
SECTOR_LABELS_WINDOW_ATTRS = {
    "data-half-year-window": "144",
    "data-year-window": "233",
    "data-resonance-lookback": "10",
    "data-resonance-breakout-window": "20",
}
SECTOR_LABELS_VERDICT_RE = re.compile(
    r"\A\[事实\]半年线上(?P<half>\d+)、年线上(?P<year>\d+)；"
    r"\[判断\]近期价量共振(?P<resonance>\d+)，"
    r"年线\+共振(?P<year_resonance>\d+)"
    r"(?P<coverage>；(?:当前为)?部分覆盖|；板块趋势标签数据不完整)?[。.;；]?\Z"
)
SECTOR_LABELS_MISSING_VERDICT_RE = re.compile(
    r"\A\[事实\].*(?:半年线|年线).*数据不完整；"
    r"\[判断\].*近期价量共振.*无法判定[。.;；]?\Z"
)
RISING_RECOGNITION_NONE_TEXT = "[事实]本日无符合规则的主升辨识度个股"
RISING_RECOGNITION_MISSING_TEXT = "[事实]主升辨识度矩阵数据不完整，本日无法判定"
FALLING_RECOGNITION_NONE_TEXT = "[事实]本日无符合规则的主跌辨识度个股"
FALLING_RECOGNITION_MISSING_TEXT = "[事实]主跌辨识度矩阵数据不完整，本日无法判定"
NEW_HIGH_STRUCTURE_NONE_TEXT = "[事实]本日无符合60/120/250日滚动新高口径的个股"
NEW_HIGH_STRUCTURE_MISSING_TEXT = "[事实]滚动新高结构数据不完整，本日无法判定"
EVENT_WINDOW_NONE_TEXT = "[事实]未来7个自然日无影响次日验证的新增事件"
EVENT_WINDOW_MISSING_TEXT = "[事实]未来7个自然日事件窗数据不完整，本日无法判定"
CSS_HIDDEN_CLASSES = frozenset(
    {
        "toc",
        "mobile-chapters",
        "back-to-top",
        "reader-sidebar",
        "reader-brand",
        "reader-search",
        "evidence-toggle",
    }
)


@dataclass
class SectionMetrics:
    visible_chars: int = 0
    visible_tables: int = 0
    visible_rows: int = 0
    evidence_chars: int = 0
    evidence_tables: int = 0
    evidence_rows: int = 0


@dataclass
class ReportMetrics:
    tldr_chars: int
    visible_chars: int
    visible_tables: int
    visible_rows: int
    evidence_chars: int
    evidence_tables: int
    evidence_rows: int
    sections: dict[str, SectionMetrics] = field(default_factory=dict)
    visible_target_exceeded: bool = False

    @property
    def appendix_chars(self) -> int:
        """兼容文档中的“附录”命名；与 evidence_chars 为同一预算。"""

        return self.evidence_chars

    @property
    def appendix_tables(self) -> int:
        return self.evidence_tables

    @property
    def appendix_rows(self) -> int:
        return self.evidence_rows


@dataclass(frozen=True)
class ExposureValidationContext:
    """来自只读事实库的仓位建议外部校验上下文。"""

    report_date: str
    market_turnover_yiyuan: str
    trade_calendar: Mapping[str, bool]
    active_holdings: int | None = None
    unlinked_holdings: int | None = None
    open_theses: int | None = None
    linked_executions: int | None = None
    latest_broker_biz_date: str | None = None


class ReportValidationError(ValueError):
    """带稳定错误码和责任章节的报告校验异常。"""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        section: str | None = None,
        metrics: ReportMetrics | None = None,
    ) -> None:
        self.code = code
        self.section = section
        self.metrics = metrics
        super().__init__(message)

    def __str__(self) -> str:
        location = f" section={self.section}" if self.section else ""
        return f"[{self.code}]{location} {super().__str__()}"


@dataclass
class _Evidence:
    section: str | None
    as_of: str
    items: str
    kind: str = ""
    explicit_hidden: bool = False
    summary_count: int = 0
    summary_text: list[str] = field(default_factory=list)
    summary_visible_text: list[str] = field(default_factory=list)
    first_child_is_summary: bool = True
    child_elements: int = 0
    body_chars: int = 0
    body_artifacts: int = 0
    body_text: list[str] = field(default_factory=list)


@dataclass
class _Claim:
    claim_id: str
    kind: str
    source: str
    as_of: str
    section: str | None
    in_evidence_body: bool
    default_hidden: bool
    text: list[str] = field(default_factory=list)
    visible_text: list[str] = field(default_factory=list)


@dataclass
class _FactorItem:
    default_hidden: bool
    visible_text: list[str] = field(default_factory=list)


@dataclass
class _ExposureSource:
    source: str
    attrs: dict[str, str]
    default_hidden: bool
    explicit_hidden: bool
    in_evidence_body: bool
    text: list[str] = field(default_factory=list)
    visible_text: list[str] = field(default_factory=list)


@dataclass
class _ExposureEvidence:
    attrs: dict[str, str]
    explicit_hidden: bool
    text: list[str] = field(default_factory=list)
    visible_text: list[str] = field(default_factory=list)


@dataclass
class _CapacityCell:
    tag: str
    text: list[str] = field(default_factory=list)


@dataclass
class _CapacityRow:
    attrs: dict[str, str]
    text: list[str] = field(default_factory=list)
    cells: list[_CapacityCell] = field(default_factory=list)


@dataclass
class _CapacityTable:
    section: str | None
    attrs: dict[str, str]
    rows: list[_CapacityRow] = field(default_factory=list)


@dataclass
class _CapacityNoData:
    section: str | None
    attrs: dict[str, str]
    text: list[str] = field(default_factory=list)


@dataclass
class _StructuredRow:
    attrs: dict[str, str]
    text: list[str] = field(default_factory=list)
    rendered_text: list[str] = field(default_factory=list)


@dataclass
class _StructuredContract:
    name: str
    value: str
    tag: str
    section: str | None
    attrs: dict[str, str]
    default_hidden: bool
    text: list[str] = field(default_factory=list)
    rendered_text: list[str] = field(default_factory=list)
    rows: list[_StructuredRow] = field(default_factory=list)
    evidence_metadata: list[dict[str, str]] = field(default_factory=list)


@dataclass(frozen=True)
class _FxChartPoint:
    source_date: str
    spot_mid: float | None
    forward_rate: float | None
    swap_point_pips: float | None
    quote_source: str = "报价数据"
    recovered_at: str = ""


@dataclass(frozen=True)
class _EmotionHeightPoint:
    source_date: str
    height: int | None
    source_status: str
    source: str = ""
    recovered_at: str = ""


@dataclass
class _Frame:
    tag: str
    element_id: str | None = None
    chunk: str | None = None
    evidence: _Evidence | None = None
    evidence_summary: bool = False
    claim: _Claim | None = None
    default_hidden: bool = False
    explicit_hidden: bool = False
    factor_role: str | None = None
    factor_item: _FactorItem | None = None
    exposure_role: str | None = None
    exposure_source: _ExposureSource | None = None
    exposure_evidence: _ExposureEvidence | None = None
    heading_text: list[str] | None = None
    capacity_table: _CapacityTable | None = None
    capacity_row: _CapacityRow | None = None
    capacity_cell: _CapacityCell | None = None
    capacity_none: _CapacityNoData | None = None
    capacity_tbody: bool = False
    structured_contract: _StructuredContract | None = None
    structured_row: _StructuredRow | None = None


def _compact_char_count(value: str) -> int:
    return sum(1 for char in value if not char.isspace())


def _normalize_guardrail_text(value: str) -> str:
    normalized = (
        unicodedata.normalize("NFKC", value)
        .replace("⁄", "/")
        .replace("∕", "/")
    )
    without_format_chars = "".join(
        char
        for char in normalized
        if unicodedata.category(char) not in {"Cf", "Mc", "Me", "Mn"}
    )
    return re.sub(r"\s+", "", without_format_chars)


def _fallback_tier_from_market_state(attrs: Mapping[str, str]) -> str | None:
    states = {
        key: attrs.get(key, "") for key in EXPOSURE_FALLBACK_MARKET_STATE_KEYS
    }
    if any(
        value not in EXPOSURE_FALLBACK_MARKET_STATES[key]
        for key, value in states.items()
    ):
        return None
    breadth = states["data-market-breadth-state"]
    volume = states["data-market-volume-state"]
    structure = states["data-market-structure-state"]
    if breadth == "weak" and structure == "weak":
        return "defensive"
    if breadth != "weak" and volume != "weak" and structure == "stable":
        return "neutral"
    return "cautious"


def _expected_exposure_claim_text(mode: str, tier: str) -> str:
    tier_text = EXPOSURE_TIERS.get(tier, "")
    if not tier_text:
        return ""
    if mode == "fallback" and tier == "cautious":
        return (
            "[判断]结论:谨慎档(低置信);"
            "单日修复不足,上行门全过前不升级。"
        )
    if mode == "fallback":
        return f"[判断]结论:{tier_text}(低置信);按收盘验证门复核。"
    if mode == "shadow":
        return f"[判断]结论:{tier_text};按收盘验证门复核。"
    if mode == "conflicted":
        return "[判断]结论:不可判;证据存在冲突。"
    if mode == "no_data":
        return "[判断]结论:不可判;证据不足。"
    return ""


def _bounded_int_attr(
    attrs: Mapping[str, str],
    key: str,
    *,
    minimum: int,
    maximum: int,
) -> int | None:
    raw_value = attrs.get(key, "")
    if not re.fullmatch(r"(?:0|[1-9]\d{0,5})", raw_value):
        return None
    value = int(raw_value)
    if value < minimum or value > maximum:
        return None
    return value


def _expected_exposure_condition_text(
    role: str,
    attrs: Mapping[str, str],
) -> str:
    condition_key = attrs.get("data-exposure-condition", "")
    static_text = EXPOSURE_CONDITION_TEXTS.get(role, {}).get(
        condition_key, ""
    )
    if static_text:
        return static_text

    if role == "confirm-if" and condition_key == "full-close-upside-gate":
        turnover_floor = attrs.get("data-turnover-floor-yiyuan", "")
        universe_size = _bounded_int_attr(
            attrs,
            "data-index-universe-size",
            minimum=3,
            maximum=12,
        )
        ma20_recovery_min = _bounded_int_attr(
            attrs,
            "data-ma20-recovery-min",
            minimum=1,
            maximum=12,
        )
        ma5_hold_min = _bounded_int_attr(
            attrs,
            "data-ma5-hold-min",
            minimum=1,
            maximum=12,
        )
        limit_down_max = _bounded_int_attr(
            attrs,
            "data-limit-down-max",
            minimum=0,
            maximum=100,
        )
        if (
            not re.fullmatch(r"[1-9]\d{3,5}(?:\.\d{1,2})?", turnover_floor)
            or universe_size is None
            or ma20_recovery_min is None
            or ma5_hold_min is None
            or limit_down_max is None
            or ma20_recovery_min > universe_size
            or ma5_hold_min > universe_size
            or attrs.get("data-require-portfolio-reconciled") != "true"
        ):
            return ""
        return (
            f"[判断]上行门(六项全满足):成交额≥{turnover_floor}亿元、"
            "上涨家数占优、"
            f"至少{ma20_recovery_min}个核心宽基收回MA20、"
            f"{universe_size}个观察指数中至少{ma5_hold_min}个站上MA5、"
            f"跌停≤{limit_down_max}、组合完成对账。"
        )

    if role == "invalidate-if" and condition_key == "full-close-downside-gate":
        universe_size = _bounded_int_attr(
            attrs,
            "data-index-universe-size",
            minimum=3,
            maximum=12,
        )
        ma5_break_min = _bounded_int_attr(
            attrs,
            "data-ma5-break-min",
            minimum=1,
            maximum=12,
        )
        limit_down_min = _bounded_int_attr(
            attrs,
            "data-limit-down-min",
            minimum=1,
            maximum=100,
        )
        if (
            universe_size is None
            or ma5_break_min is None
            or limit_down_min is None
            or ma5_break_min > universe_size
        ):
            return ""
        return (
            "[判断]下行门(任一成立):上涨家数不多于下跌家数且"
            f"跌停≥{limit_down_min},或{universe_size}个观察指数中"
            f"至少{ma5_break_min}个收盘低于MA5。"
        )

    return ""


def _expected_exposure_portfolio_evidence_text(
    attrs: Mapping[str, str],
    report_date: date_type,
) -> str:
    status = attrs.get("data-portfolio-evidence-status", "")
    if status == "not-read":
        return EXPOSURE_PORTFOLIO_EVIDENCE_NOT_READ_TEXT
    if status != "unreconciled":
        return ""
    active_holdings = _bounded_int_attr(
        attrs,
        "data-active-holdings",
        minimum=0,
        maximum=100_000,
    )
    unlinked_holdings = _bounded_int_attr(
        attrs,
        "data-unlinked-holdings",
        minimum=0,
        maximum=100_000,
    )
    open_theses = _bounded_int_attr(
        attrs,
        "data-open-theses",
        minimum=0,
        maximum=100_000,
    )
    linked_executions = _bounded_int_attr(
        attrs,
        "data-linked-executions",
        minimum=0,
        maximum=1_000_000,
    )
    latest_biz_date = attrs.get("data-latest-broker-biz-date", "")
    if (
        active_holdings is None
        or unlinked_holdings is None
        or open_theses is None
        or linked_executions is None
        or unlinked_holdings > active_holdings
        or not _valid_date(latest_biz_date)
        or date_type.fromisoformat(latest_biz_date) > report_date
    ):
        return ""
    return (
        f"[事实]对账留痕:{active_holdings}条activeholdings中"
        f"{unlinked_holdings}条未关联thesis;"
        f"{open_theses}条openthesis截至{report_date.isoformat()}关联"
        f"{linked_executions}条非作废券商成交;"
        f"券商事实层最新业务日为{latest_biz_date}。"
    )


def _strict_next_open_from_calendar_span(
    value: str,
    *,
    start_date: date_type,
    max_days: int,
) -> date_type | None:
    parts = value.split(",")
    if not parts or len(parts) > max_days:
        return None
    expected_date = start_date
    parsed: list[tuple[date_type, str]] = []
    for part in parts:
        match = re.fullmatch(r"(\d{4}-\d{2}-\d{2}):(open|closed)", part)
        if not match:
            return None
        try:
            current_date = date_type.fromisoformat(match.group(1))
        except ValueError:
            return None
        status = match.group(2)
        if current_date != expected_date:
            return None
        parsed.append((current_date, status))
        expected_date += timedelta(days=1)
    if any(status != "closed" for _, status in parsed[:-1]):
        return None
    if parsed[-1][1] != "open":
        return None
    return parsed[-1][0]


def _expected_exposure_review_text(
    attrs: Mapping[str, str],
    report_date: date_type,
    portfolio_attrs: Mapping[str, str],
) -> str:
    review_date_raw = attrs.get("data-review-date", "")
    retry_date_raw = attrs.get("data-retry-review-date", "")
    if not _valid_date(review_date_raw) or not _valid_date(retry_date_raw):
        return ""
    review_date = date_type.fromisoformat(review_date_raw)
    retry_date = date_type.fromisoformat(retry_date_raw)
    calendar_review_date = _strict_next_open_from_calendar_span(
        attrs.get("data-calendar-span", ""),
        start_date=report_date + timedelta(days=1),
        max_days=EXPOSURE_REVIEW_DATE_MAX_DAYS,
    )
    calendar_retry_date = _strict_next_open_from_calendar_span(
        attrs.get("data-retry-calendar-span", ""),
        start_date=review_date + timedelta(days=1),
        max_days=EXPOSURE_RETRY_REVIEW_DATE_MAX_DAYS,
    )
    if (
        attrs.get("data-calendar-status") != "complete"
        or attrs.get("data-calendar-source") != "trade_calendar"
        or attrs.get("data-calendar-as-of") != report_date.isoformat()
        or calendar_review_date != review_date
        or calendar_retry_date != retry_date
    ):
        return ""
    portfolio_status = portfolio_attrs.get(
        "data-portfolio-evidence-status", ""
    )
    if portfolio_status == "not-read":
        gap_text = "组合事实未读取"
    elif portfolio_status == "unreconciled":
        active_holdings = _bounded_int_attr(
            portfolio_attrs,
            "data-active-holdings",
            minimum=0,
            maximum=100_000,
        )
        unlinked_holdings = _bounded_int_attr(
            portfolio_attrs,
            "data-unlinked-holdings",
            minimum=0,
            maximum=100_000,
        )
        open_theses = _bounded_int_attr(
            portfolio_attrs,
            "data-open-theses",
            minimum=0,
            maximum=100_000,
        )
        linked_executions = _bounded_int_attr(
            portfolio_attrs,
            "data-linked-executions",
            minimum=0,
            maximum=1_000_000,
        )
        latest_biz_date = portfolio_attrs.get(
            "data-latest-broker-biz-date", ""
        )
        if (
            active_holdings is None
            or unlinked_holdings is None
            or open_theses is None
            or linked_executions is None
            or unlinked_holdings > active_holdings
            or not _valid_date(latest_biz_date)
            or date_type.fromisoformat(latest_biz_date) > report_date
        ):
            return ""
        gap_text = (
            f"{active_holdings}条activeholdings中{unlinked_holdings}条"
            f"未关联thesis,{open_theses}条openthesis关联"
            f"{linked_executions}条非作废券商成交;券商事实至{latest_biz_date}"
        )
    else:
        return ""
    return (
        f"[事实]缺口/复核:{gap_text};{review_date_raw}收盘复核,"
        f"数据或对账未齐则顺延至{retry_date_raw};盘中不判。"
    )


def _has_labeled_content(parts: Sequence[str]) -> bool:
    compact = "".join("".join(parts).split())
    has_label = "[事实]" in compact or "[判断]" in compact
    substantive = compact.replace("[事实]", "").replace("[判断]", "")
    return has_label and bool(substantive)


def _valid_factor_status(mode: str, value: str) -> bool:
    normalized = re.sub(r"\s+", "", value).rstrip("。.;；")
    if normalized in FACTOR_STATUS_TEXTS.get(mode, frozenset()):
        return True
    return bool(
        mode == "shadow" and FACTOR_SHADOW_STALE_STATUS_RE.fullmatch(normalized)
    )


def _valid_date(value: str) -> bool:
    if not DATE_RE.fullmatch(value):
        return False
    try:
        date_type.fromisoformat(value)
    except ValueError:
        return False
    return True


def _parse_local_datetime(value: str) -> datetime | None:
    if not re.fullmatch(
        r"\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}(?:\.\d+)?",
        value,
    ):
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo is None else None


def _cell_text(cell: _CapacityCell) -> str:
    return re.sub(r"\s+", "", "".join(cell.text))


def _capacity_visible_fields(row: _CapacityRow) -> dict[str, str]:
    """读取容量表的两种受支持列布局，并返回页面真正可见的资格字段。"""

    cells = [_cell_text(cell) for cell in row.cells]
    if len(cells) == 7:
        return {
            "code": cells[0].upper(),
            "name": cells[1],
            "direction": cells[2],
            "tier": cells[3],
            "market_rank": cells[4],
            "direction_rank": cells[5],
            "top50_days": cells[6],
            "amount_text": "",
        }
    if len(cells) >= 9:
        ranks = cells[3].split("/")
        top50 = cells[4].split("/")
        return {
            "code": row.attrs.get("data-code", "").upper(),
            "name": cells[2],
            "direction": cells[1],
            "tier": cells[0],
            "market_rank": ranks[0] if len(ranks) == 2 else "",
            "direction_rank": ranks[1] if len(ranks) == 2 else "",
            "top50_days": top50[0] if len(top50) == 2 and top50[1] == "5" else "",
            "amount_text": cells[5],
        }
    return {}


def _is_embedded_resource(value: str) -> bool:
    normalized = value.strip().lower()
    return not normalized or normalized.startswith(("data:", "#"))


def _has_external_css(css: str) -> bool:
    if CSS_IMPORT_RE.search(css):
        return True
    return any(
        not _is_embedded_resource(match.group(2)) for match in CSS_URL_RE.finditer(css)
    )


class _ReportParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.stack: list[_Frame] = []
        self.errors: list[tuple[str, str, str | None]] = []
        self.sections = {anchor: SectionMetrics() for anchor in REQUIRED_ANCHORS}
        self.unscoped = SectionMetrics()
        self.ids: dict[str, int] = {}
        self.anchor_chunks: dict[str, list[str | None]] = {
            anchor: [] for anchor in REQUIRED_ANCHORS
        }
        self.anchors_seen: list[str] = []
        self.chunks: list[str] = []
        self.schema_hosts: list[tuple[str, str, str | None, str, str]] = []
        self.evidences: list[_Evidence] = []
        self.claims: dict[str, _Claim] = {}
        self.claim_refs: list[tuple[str, str, str | None]] = []
        self.visible_document_text: list[str] = []
        self.factor_hosts: list[tuple[str, frozenset[str]]] = []
        self.factor_modes: list[str] = []
        self.factor_items: list[_FactorItem] = []
        self.factor_statuses = 0
        self.factor_no_data_statements = 0
        self.factor_section_hidden = False
        self.factor_hidden_contract_elements = 0
        self.factor_no_data_forbidden_elements = 0
        self.factor_other_elements = 0
        self.factor_status_text: list[str] = []
        self.factor_no_data_text: list[str] = []
        self.factor_other_text: list[str] = []
        self.exposure_hosts: list[tuple[str, frozenset[str]]] = []
        self.exposure_modes: list[str] = []
        self.exposure_tiers: list[str] = []
        self.exposure_boundaries: list[str] = []
        self.exposure_sources: list[_ExposureSource] = []
        self.exposure_roles: dict[str, list[list[str]]] = {
            "confirm-if": [],
            "invalidate-if": [],
            "review-rule": [],
        }
        self.exposure_role_attrs: dict[str, list[dict[str, str]]] = {
            "confirm-if": [],
            "invalidate-if": [],
            "review-rule": [],
        }
        self.exposure_evidence_sources: list[_ExposureEvidence] = []
        self.exposure_heading_text: list[str] = []
        self.exposure_section_hidden = False
        self.exposure_hidden_contract_elements = 0
        self.exposure_all_text: list[str] = []
        self.document_text: list[str] = []
        self.section_text: dict[str, list[str]] = {
            anchor: [] for anchor in REQUIRED_ANCHORS
        }
        self.capacity_tables: list[_CapacityTable] = []
        self.capacity_none_states: list[_CapacityNoData] = []
        self.capacity_heading_pending = False
        self.structured_contracts: dict[str, list[_StructuredContract]] = {
            name: [] for name in STRUCTURED_CONTRACT_ATTRIBUTES
        }

    def _error(self, code: str, message: str, section: str | None = None) -> None:
        self.errors.append((code, message, section))

    def _current_chunk(self) -> str | None:
        for frame in reversed(self.stack):
            if frame.chunk:
                return frame.chunk
        return None

    def _current_section(self) -> str | None:
        for frame in reversed(self.stack):
            if frame.element_id in REQUIRED_ANCHORS:
                return frame.element_id
        return None

    def _inside_report_document(self) -> bool:
        return any(frame.element_id == "report-document" for frame in self.stack)

    def _metrics_bucket(self, section: str | None) -> SectionMetrics:
        return self.sections[section] if section else self.unscoped

    def _current_evidence(self) -> _Evidence | None:
        for frame in reversed(self.stack):
            if frame.evidence:
                return frame.evidence
        return None

    def _in_evidence_summary(self) -> bool:
        return any(frame.evidence_summary for frame in self.stack)

    def _in_evidence_body(self) -> bool:
        return self._current_evidence() is not None and not self._in_evidence_summary()

    def _current_claim(self) -> _Claim | None:
        for frame in reversed(self.stack):
            if frame.claim:
                return frame.claim
        return None

    def _in_default_hidden(self) -> bool:
        return any(frame.default_hidden for frame in self.stack)

    def _current_factor_role(self) -> str | None:
        for frame in reversed(self.stack):
            if frame.factor_role:
                return frame.factor_role
        return None

    def _inside_tag(self, tag: str) -> bool:
        return any(frame.tag == tag for frame in self.stack)

    def _current_factor_item(self) -> _FactorItem | None:
        for frame in reversed(self.stack):
            if frame.factor_item:
                return frame.factor_item
        return None

    def _current_exposure_role(self) -> str | None:
        for frame in reversed(self.stack):
            if frame.exposure_role:
                return frame.exposure_role
        return None

    def _current_exposure_source(self) -> _ExposureSource | None:
        for frame in reversed(self.stack):
            if frame.exposure_source:
                return frame.exposure_source
        return None

    def _current_exposure_evidence(self) -> _ExposureEvidence | None:
        for frame in reversed(self.stack):
            if frame.exposure_evidence:
                return frame.exposure_evidence
        return None

    def _current_capacity_table(self) -> _CapacityTable | None:
        for frame in reversed(self.stack):
            if frame.capacity_table:
                return frame.capacity_table
        return None

    def _current_capacity_row(self) -> _CapacityRow | None:
        for frame in reversed(self.stack):
            if frame.capacity_row:
                return frame.capacity_row
        return None

    def _current_capacity_cell(self) -> _CapacityCell | None:
        for frame in reversed(self.stack):
            if frame.capacity_cell:
                return frame.capacity_cell
        return None

    def _inside_capacity_tbody(self) -> bool:
        return any(frame.capacity_tbody for frame in self.stack)

    def _current_structured_contract(self) -> _StructuredContract | None:
        for frame in reversed(self.stack):
            if frame.structured_contract:
                return frame.structured_contract
        return None

    def _current_structured_row(self) -> _StructuredRow | None:
        for frame in reversed(self.stack):
            if frame.structured_row:
                return frame.structured_row
        return None

    def handle_starttag(self, tag: str, attrs_list: list[tuple[str, str | None]]) -> None:
        tag = tag.lower()
        attr_names = [name.lower() for name, _ in attrs_list]
        duplicate_attr = next(
            (name for name in attr_names if attr_names.count(name) > 1), None
        )
        if duplicate_attr:
            self._error(
                "duplicate_attribute",
                f"<{tag}> 属性重复：{duplicate_attr}",
                self._current_section(),
            )
        attrs = {name.lower(): (value or "") for name, value in attrs_list}
        compact_style = re.sub(r"\s+", "", attrs.get("style", "").lower())
        classes = set(attrs.get("class", "").split())
        explicit_hidden = (
            "hidden" in attrs
            or attrs.get("aria-hidden", "").strip().lower() == "true"
            or "display:none" in compact_style
            or "visibility:hidden" in compact_style
            or bool(classes & CSS_HIDDEN_CLASSES)
        )
        explicit_hidden_path = explicit_hidden or any(
            frame.explicit_hidden for frame in self.stack
        )
        default_hidden = (
            self._in_default_hidden()
            or explicit_hidden
            or (tag == "details" and "open" not in attrs)
        )
        inside_document_scope = self._inside_report_document() or (
            attrs.get("id") == "report-document"
        )
        if inside_document_scope and (
            tag in {"embed", "form", "iframe", "object", "script", "style"}
        ):
            self._error(
                "external_dependency",
                f"report-document 内不允许活动内容或内联样式：<{tag}>",
                self._current_section(),
            )
        for resource_attr in RESOURCE_ATTRIBUTES.get(tag, ()):
            value = attrs.get(resource_attr, "")
            if value and (
                tag in ACTIVE_RESOURCE_TAGS
                or resource_attr == "srcset"
                or not _is_embedded_resource(value)
            ):
                self._error(
                    "external_dependency",
                    f"<{tag}> 的 {resource_attr} 引用了外部资源",
                    self._current_section(),
                )
        if tag == "iframe" and "srcdoc" in attrs:
            self._error(
                "external_dependency",
                "iframe srcdoc 不允许出现在单文件报告中",
                self._current_section(),
            )
        if tag == "meta" and attrs.get("http-equiv", "").strip().lower() == "refresh":
            self._error(
                "external_dependency",
                "meta refresh 不允许出现在单文件报告中",
                self._current_section(),
            )
        for attr_name, attr_value in attrs.items():
            if attr_name.startswith("on") and (
                inside_document_scope or SCRIPT_NETWORK_RE.search(attr_value)
            ):
                self._error(
                    "external_dependency",
                    f"<{tag}> 的 {attr_name} 包含网络运行时调用",
                    self._current_section(),
                )
            if (
                attr_name in {"href", "action", "formaction"}
                and attr_value.strip().lower().startswith("javascript:")
                and (inside_document_scope or SCRIPT_NETWORK_RE.search(attr_value))
            ):
                self._error(
                    "external_dependency",
                    f"<{tag}> 的 {attr_name} 包含网络运行时调用",
                    self._current_section(),
                )
        if _has_external_css(attrs.get("style", "")):
            self._error(
                "external_dependency",
                f"<{tag}> 的 style 引用了外部资源",
                self._current_section(),
            )
        parent = self.stack[-1] if self.stack else None
        element_id = attrs.get("id") or None
        section_for_element = self._current_section()
        if element_id in REQUIRED_ANCHORS:
            section_for_element = element_id
        if (
            section_for_element == "exposure"
            and tag in EXPOSURE_FORBIDDEN_TAGS
        ):
            self._error(
                "invalid_exposure_contract",
                f"exposure 不允许交互式 <{tag}> 标签",
                section="exposure",
            )
        if section_for_element == "exposure" and "style" in attrs:
            self._error(
                "invalid_exposure_contract",
                "exposure 内禁止内联 style",
                section="exposure",
            )
        if (
            section_for_element == "exposure"
            and tag == "details"
            and (
                "evidence" not in classes
                or attrs.get("data-evidence-kind") != "exposure-detail"
            )
        ):
            self._error(
                "invalid_exposure_contract",
                "exposure 只允许唯一 exposure-detail 折叠块",
                section="exposure",
            )
        if (
            section_for_element == "exposure"
            and not self._in_evidence_body()
            and tag not in EXPOSURE_VISIBLE_ALLOWED_TAGS
        ):
            self._error(
                "invalid_exposure_contract",
                f"exposure 默认可见内容不允许 <{tag}> 标签",
                section="exposure",
            )
        if section_for_element == "exposure":
            rendered_attrs = "".join(
                attrs.get(name, "")
                for name in (
                    "alt",
                    "aria-label",
                    "data-evidence-boundary",
                    "placeholder",
                    "title",
                    "value",
                )
            )
            if EXPOSURE_DISALLOWED_VISIBLE_RE.search(
                _normalize_guardrail_text(rendered_attrs)
            ):
                self._error(
                    "invalid_exposure_contract",
                    "exposure 全部属性不得携带买卖动作指令（仓位比例已于 2026-07-25 解禁）",
                    section="exposure",
                )

        if self.capacity_heading_pending and section_for_element == "s5":
            if tag == "table" and attrs.get("data-capacity-health") == "v1":
                self.capacity_heading_pending = False
            else:
                self._error(
                    "invalid_capacity_health",
                    "中军健康度标题后必须立即放置结构化容量表",
                    section="s5",
                )
                self.capacity_heading_pending = False

        capacity_table: _CapacityTable | None = None
        capacity_none: _CapacityNoData | None = None
        capacity_health = attrs.get("data-capacity-health")
        if capacity_health is not None:
            if section_for_element != "s5":
                self._error(
                    "invalid_capacity_health",
                    "容量健康度契约只能位于 s5",
                    section=section_for_element,
                )
            elif tag == "table" and capacity_health == "v1":
                capacity_table = _CapacityTable(
                    section=section_for_element,
                    attrs=attrs,
                )
                self.capacity_tables.append(capacity_table)
            elif tag == "p" and capacity_health in {"none", "missing-data"}:
                capacity_none = _CapacityNoData(
                    section=section_for_element,
                    attrs=attrs,
                )
                self.capacity_none_states.append(capacity_none)
            else:
                self._error(
                    "invalid_capacity_health",
                    "容量健康度仅允许 table[v1]、p[none] 或 p[missing-data]",
                    section="s5",
                )

        structured_names = [
            name for name in STRUCTURED_CONTRACT_ATTRIBUTES if name in attrs
        ]
        structured_contract: _StructuredContract | None = None
        if len(structured_names) > 1:
            self._error(
                "invalid_structured_contract",
                f"<{tag}> 不得同时承载多份结构契约",
                section=section_for_element,
            )
        elif structured_names:
            structured_name = structured_names[0]
            structured_contract = _StructuredContract(
                name=structured_name,
                value=attrs[structured_name],
                tag=tag,
                section=section_for_element,
                attrs=attrs,
                default_hidden=default_hidden,
            )
            self.structured_contracts[structured_name].append(structured_contract)

        current_structured_contract = self._current_structured_contract()
        structured_row: _StructuredRow | None = None
        if tag == "tr" and current_structured_contract:
            structured_row = _StructuredRow(attrs=attrs)
            current_structured_contract.rows.append(structured_row)

        current_capacity_table = self._current_capacity_table()
        capacity_row: _CapacityRow | None = None
        if tag == "tr" and current_capacity_table and self._inside_capacity_tbody():
            capacity_row = _CapacityRow(attrs=attrs)
            current_capacity_table.rows.append(capacity_row)
        current_capacity_row = self._current_capacity_row()
        capacity_cell: _CapacityCell | None = None
        if tag in {"td", "th"} and current_capacity_row:
            capacity_cell = _CapacityCell(tag=tag)
            current_capacity_row.cells.append(capacity_cell)
        capacity_tbody = bool(tag == "tbody" and current_capacity_table)
        heading_text = [] if tag in {"h1", "h2", "h3", "h4", "h5", "h6"} else None
        if element_id == "factor":
            self.factor_hosts.append((tag, frozenset(classes)))
            self.factor_modes.append(attrs.get("data-factor-mode", ""))
            self.factor_section_hidden = default_hidden
        factor_role = attrs.get("data-factor-role") or None
        factor_item: _FactorItem | None = None
        if (
            tag == "li"
            and self._current_section() == "factor"
            and not self._in_evidence_body()
        ):
            factor_item = _FactorItem(default_hidden=default_hidden)
            self.factor_items.append(factor_item)
        if element_id == "exposure":
            self.exposure_hosts.append((tag, frozenset(classes)))
            self.exposure_modes.append(attrs.get("data-exposure-mode", ""))
            self.exposure_tiers.append(attrs.get("data-exposure-tier", ""))
            self.exposure_boundaries.append(
                attrs.get("data-exposure-boundary", "")
            )
            self.exposure_section_hidden = default_hidden
        exposure_role = attrs.get("data-exposure-role") or None
        exposure_source: _ExposureSource | None = None
        exposure_source_name = attrs.get("data-exposure-source")
        if exposure_source_name is not None:
            current_exposure_evidence = self._current_evidence()
            if (
                tag != "p"
                or self._current_section() != "exposure"
                or not self._in_evidence_body()
                or current_exposure_evidence is None
                or current_exposure_evidence.kind != "exposure-detail"
                or attrs.get("data-exposure-evidence")
                != exposure_source_name
            ):
                self._error(
                    "invalid_exposure_contract",
                    "仓位来源必须与同名 evidence 合并并置于 exposure-detail 正文",
                    section="exposure",
                )
            else:
                exposure_source = _ExposureSource(
                    source=exposure_source_name,
                    attrs=attrs,
                    default_hidden=default_hidden,
                    explicit_hidden=explicit_hidden_path,
                    in_evidence_body=True,
                )
                self.exposure_sources.append(exposure_source)

        exposure_evidence: _ExposureEvidence | None = None
        exposure_evidence_source = attrs.get("data-exposure-evidence")
        if exposure_evidence_source is not None:
            current_exposure_evidence = self._current_evidence()
            if (
                tag != "p"
                or self._current_section() != "exposure"
                or not self._in_evidence_body()
                or current_exposure_evidence is None
                or current_exposure_evidence.kind != "exposure-detail"
            ):
                self._error(
                    "invalid_exposure_contract",
                    "data-exposure-evidence 必须位于 exposure-detail 证据正文",
                    section="exposure",
                )
            exposure_evidence = _ExposureEvidence(
                attrs=attrs,
                explicit_hidden=explicit_hidden_path,
            )
            self.exposure_evidence_sources.append(exposure_evidence)

        current_evidence = self._current_evidence()
        if (
            current_evidence
            and self._in_evidence_body()
            and (
                tag == "table"
                or (
                    tag in {"audio", "img", "source", "track", "video"}
                    and any(attrs.get(name) for name in RESOURCE_ATTRIBUTES[tag])
                )
            )
        ):
            current_evidence.body_artifacts += 1
        if current_evidence and parent and parent.evidence is current_evidence:
            current_evidence.child_elements += 1
            if current_evidence.child_elements == 1 and tag != "summary":
                current_evidence.first_child_is_summary = False

        chunk = attrs.get("data-report-chunk") or None
        if chunk:
            self.chunks.append(chunk)
        schema = attrs.get("data-report-schema")
        if schema is not None:
            self.schema_hosts.append(
                (
                    schema,
                    tag,
                    element_id,
                    attrs.get("data-report-date", ""),
                    attrs.get("data-report-layout", ""),
                )
            )

        if element_id:
            self.ids[element_id] = self.ids.get(element_id, 0) + 1

        evidence: _Evidence | None = None
        if tag == "details" and "evidence" in classes:
            owner = self._current_structured_contract()
            if owner is not None:
                owner.evidence_metadata.append(dict(attrs))
            if current_evidence:
                self._error("nested_evidence", "evidence 不允许嵌套", self._current_section())
            # 兼容已核验的旧版默认展开老师表；现行渲染使用摘要和折叠完整表。
            teacher_default_open = (
                self._current_section() == "teachers"
                and attrs.get("data-evidence-kind") in {"teacher-anchor", "teacher-level"}
            )
            if "open" in attrs and not teacher_default_open:
                self._error(
                    "evidence_default_open",
                    "evidence 必须默认收起，不得带 open 属性",
                    self._current_section(),
                )
            evidence = _Evidence(
                section=self._current_section(),
                as_of=attrs.get("data-as-of", ""),
                items=attrs.get("data-items", ""),
                kind=attrs.get("data-evidence-kind", ""),
                explicit_hidden=explicit_hidden_path,
            )
            self.evidences.append(evidence)

        is_summary = bool(
            tag == "summary" and parent and parent.evidence is not None
        )
        if is_summary and parent and parent.evidence:
            parent.evidence.summary_count += 1

        section_for_claim = self._current_section()
        if element_id in REQUIRED_ANCHORS:
            section_for_claim = element_id

        claim: _Claim | None = None
        if element_id and element_id.startswith("claim-"):
            claim = _Claim(
                claim_id=element_id,
                kind=attrs.get("data-claim-kind", ""),
                source=attrs.get("data-source", ""),
                as_of=attrs.get("data-as-of", ""),
                section=section_for_claim,
                in_evidence_body=self._in_evidence_body(),
                default_hidden=default_hidden,
            )
            if element_id in self.claims:
                self._error("duplicate_claim", f"claim owner 重复：{element_id}", section_for_claim)
            else:
                self.claims[element_id] = claim

        claim_ref = attrs.get("data-claim-ref")
        href = attrs.get("href", "")
        if href.startswith("#claim-") and claim_ref is None:
            self._error(
                "invalid_claim_ref",
                f"claim 链接必须带 data-claim-ref：{href}",
                section_for_claim,
            )
        if claim_ref is not None:
            self.claim_refs.append((claim_ref, href, section_for_claim))

        frame = _Frame(
            tag=tag,
            element_id=element_id,
            chunk=chunk,
            evidence=evidence,
            evidence_summary=is_summary,
            claim=claim,
            default_hidden=default_hidden,
            explicit_hidden=explicit_hidden,
            factor_role=factor_role,
            factor_item=factor_item,
            exposure_role=exposure_role,
            exposure_source=exposure_source,
            exposure_evidence=exposure_evidence,
            heading_text=heading_text,
            capacity_table=capacity_table,
            capacity_row=capacity_row,
            capacity_cell=capacity_cell,
            capacity_none=capacity_none,
            capacity_tbody=capacity_tbody,
            structured_contract=structured_contract,
            structured_row=structured_row,
        )
        if tag not in VOID_TAGS:
            self.stack.append(frame)

        inside_document = self._inside_report_document()
        if chunk and not inside_document:
            self._error(
                "invalid_chunk_host",
                f"chunk {chunk} 必须位于 article#report-document 内",
                self._current_section(),
            )
        if element_id in REQUIRED_ANCHORS and not inside_document:
            self._error(
                "invalid_anchor",
                f"锚点 {element_id} 必须位于 article#report-document 内",
                element_id,
            )

        if element_id in REQUIRED_ANCHORS:
            self.anchor_chunks[element_id].append(self._current_chunk())
            self.anchors_seen.append(element_id)

        section = self._current_section()
        if section == "factor" and not self._in_evidence_body():
            current_role = self._current_factor_role()
            in_heading = self._inside_tag("h2")
            if (
                element_id != "factor"
                and not in_heading
                and current_role != "no-data"
            ):
                self.factor_other_elements += 1
            if current_role == "no-data" and tag not in FACTOR_NO_DATA_INLINE_TAGS:
                self.factor_no_data_forbidden_elements += 1
            if not self._in_default_hidden() and factor_role == "status":
                self.factor_statuses += 1
            if not self._in_default_hidden() and factor_role == "no-data":
                self.factor_no_data_statements += 1
            if self._in_default_hidden() and (
                tag == "li"
                or factor_role in {"status", "no-data"}
                or claim is not None
            ):
                self.factor_hidden_contract_elements += 1
        if section == "exposure" and not self._in_evidence_body():
            if exposure_role and exposure_role not in self.exposure_roles:
                self._error(
                    "invalid_exposure_contract",
                    f"未知 data-exposure-role：{exposure_role}",
                    section="exposure",
                )
            elif exposure_role and not self._in_default_hidden():
                self.exposure_roles[exposure_role].append([])
                self.exposure_role_attrs[exposure_role].append(attrs)
            if self._in_default_hidden() and (
                claim is not None
                or exposure_source is not None
                or exposure_role is not None
            ):
                self.exposure_hidden_contract_elements += 1
        if self._inside_report_document() and tag in {"table", "tr"}:
            metrics = self._metrics_bucket(section)
            if self._in_evidence_body():
                if tag == "table":
                    metrics.evidence_tables += 1
                else:
                    metrics.evidence_rows += 1
            elif tag == "table":
                metrics.visible_tables += 1
            else:
                metrics.visible_rows += 1

    def handle_startendtag(
        self, tag: str, attrs_list: list[tuple[str, str | None]]
    ) -> None:
        self.handle_starttag(tag, attrs_list)
        if tag.lower() not in VOID_TAGS:
            self.handle_endtag(tag)

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if tag in VOID_TAGS:
            return
        if not self.stack:
            self._error("unbalanced_tag", f"多余闭合标签 </{tag}>")
            return
        if self.stack[-1].tag != tag:
            self._error(
                "unbalanced_tag",
                f"标签嵌套不配平：期望 </{self.stack[-1].tag}>，实际 </{tag}>",
                self._current_section(),
            )
            for index in range(len(self.stack) - 1, -1, -1):
                if self.stack[index].tag == tag:
                    del self.stack[index:]
                    return
            return
        frame = self.stack.pop()
        if frame.heading_text is not None and frame.element_id is None:
            heading = re.sub(r"\s+", "", "".join(frame.heading_text))
            if self._current_section() == "s5" and "中军健康度" in heading:
                self.capacity_heading_pending = True

    def handle_data(self, data: str) -> None:
        if self.stack and self.stack[-1].tag == "script":
            if SCRIPT_NETWORK_RE.search(data):
                self._error(
                    "external_dependency",
                    "script 包含网络运行时调用",
                    self._current_section(),
                )
            return
        if self.stack and self.stack[-1].tag == "style":
            if _has_external_css(data):
                self._error(
                    "external_dependency",
                    "style 包含外部资源",
                    self._current_section(),
                )
            return
        claim = self._current_claim()
        if claim:
            claim.text.append(data)
            if not self._in_default_hidden():
                claim.visible_text.append(data)
        factor_item = self._current_factor_item()
        if factor_item and not self._in_default_hidden():
            factor_item.visible_text.append(data)
        exposure_source = self._current_exposure_source()
        if exposure_source:
            exposure_source.text.append(data)
            if not any(frame.explicit_hidden for frame in self.stack):
                exposure_source.visible_text.append(data)
        exposure_evidence = self._current_exposure_evidence()
        if exposure_evidence:
            exposure_evidence.text.append(data)
            if not any(frame.explicit_hidden for frame in self.stack):
                exposure_evidence.visible_text.append(data)
        exposure_role = self._current_exposure_role()
        if (
            exposure_role in self.exposure_roles
            and not self._in_default_hidden()
            and self.exposure_roles[exposure_role]
        ):
            self.exposure_roles[exposure_role][-1].append(data)
        evidence = self._current_evidence()
        if evidence and self._in_evidence_summary():
            evidence.summary_text.append(data)
            if not any(frame.explicit_hidden for frame in self.stack):
                evidence.summary_visible_text.append(data)
        for frame in reversed(self.stack):
            if frame.heading_text is not None:
                frame.heading_text.append(data)
                break
        capacity_row = self._current_capacity_row()
        if capacity_row:
            capacity_row.text.append(data)
        capacity_cell = self._current_capacity_cell()
        if capacity_cell:
            capacity_cell.text.append(data)
        for frame in reversed(self.stack):
            if frame.capacity_none:
                frame.capacity_none.text.append(data)
                break
        structured_row = self._current_structured_row()
        if structured_row:
            structured_row.text.append(data)
            if not any(frame.explicit_hidden for frame in self.stack):
                structured_row.rendered_text.append(data)
        structured_contract = self._current_structured_contract()
        if structured_contract:
            structured_contract.text.append(data)
            if not any(frame.explicit_hidden for frame in self.stack):
                structured_contract.rendered_text.append(data)

        section = self._current_section()
        if section == "exposure":
            self.exposure_all_text.append(data)
            if self._inside_tag("h2"):
                self.exposure_heading_text.append(data)
        count = _compact_char_count(data)
        if not count:
            return
        if (
            section == "exposure"
            and not self._in_evidence_body()
            and not self._in_default_hidden()
            and not self._inside_tag("h2")
            and claim is None
            and exposure_source is None
            and exposure_role is None
            and not (evidence and self._in_evidence_summary())
        ):
            self._error(
                "invalid_exposure_contract",
                "exposure 默认可见正文必须归属 Claim、三类来源或受控 role",
                section="exposure",
            )
        if evidence and self._in_evidence_body():
            evidence.body_chars += count
            evidence.body_text.append(data)
        if (
            section == "factor"
            and not self._in_evidence_body()
            and self._in_default_hidden()
            and (
                claim is not None
                or factor_item is not None
                or self._current_factor_role() in {"status", "no-data"}
            )
        ):
            self.factor_hidden_contract_elements += 1
        if (
            section == "exposure"
            and not self._in_evidence_body()
            and self._in_default_hidden()
            and (
                claim is not None
                or exposure_source is not None
                or exposure_role is not None
            )
        ):
            self.exposure_hidden_contract_elements += 1
        if self._inside_report_document():
            self.document_text.append(data)
            if section and not self._in_default_hidden() and not self._in_evidence_body():
                self.section_text[section].append(data)
            metrics = self._metrics_bucket(section)
            if self._in_evidence_body():
                metrics.evidence_chars += count
            else:
                metrics.visible_chars += count
        if self._inside_report_document() and not self._in_evidence_body():
            self.visible_document_text.append(data)
        if section == "factor" and not self._in_evidence_body():
            role = self._current_factor_role()
            if self._inside_tag("h2"):
                return
            if role == "status" and not self._in_default_hidden():
                self.factor_status_text.append(data)
            elif role == "no-data" and not self._in_default_hidden():
                self.factor_no_data_text.append(data)
            else:
                self.factor_other_text.append(data)

    def _validate_factor_contract(self) -> None:
        if (
            len(self.factor_hosts) != 1
            or self.factor_hosts[0][0] != "section"
            or "blk" not in self.factor_hosts[0][1]
        ):
            raise ReportValidationError(
                "invalid_factor_contract",
                "factor 必须使用 section.blk 作为默认可见章节容器",
                section="factor",
            )

        mode = self.factor_modes[0] if len(self.factor_modes) == 1 else ""
        if mode not in FACTOR_MODES:
            raise ReportValidationError(
                "invalid_factor_contract",
                "factor 必须声明 data-factor-mode=formal|rule_only|shadow|no_data",
                section="factor",
            )

        visible_claims = [
            claim
            for claim in self.claims.values()
            if claim.section == "factor"
            and not claim.in_evidence_body
            and not claim.default_hidden
        ]
        factor_evidence = [
            evidence for evidence in self.evidences if evidence.section == "factor"
        ]
        visible_items = [
            item for item in self.factor_items if not item.default_hidden
        ]

        if mode == "no_data":
            no_data_text = re.sub(
                r"\s+", "", "".join(self.factor_no_data_text)
            ).rstrip("。.;；")
            has_analysis_content = bool(
                visible_claims
                or self.factor_items
                or self.factor_statuses
                or factor_evidence
            )
            if (
                self.factor_no_data_statements != 1
                or no_data_text not in FACTOR_NO_DATA_STATEMENTS
                or _compact_char_count("".join(self.factor_other_text)) != 0
                or self.factor_other_elements != 0
                or self.factor_no_data_forbidden_elements != 0
                or self.factor_section_hidden
                or self.factor_hidden_contract_elements != 0
                or has_analysis_content
            ):
                raise ReportValidationError(
                    "invalid_factor_contract",
                    "no_data 因子节只能有唯一可见的 [事实] 本日无新增/无可判数据",
                    section="factor",
                )
            return

        if self.factor_section_hidden or self.factor_hidden_contract_elements:
            raise ReportValidationError(
                "invalid_factor_contract",
                "factor 的裁决、证据和状态必须默认可见，不得放入折叠或 hidden 子树",
                section="factor",
            )
        if len(visible_claims) != 1 or visible_claims[0].kind != "judgment":
            raise ReportValidationError(
                "invalid_factor_contract",
                "有分析的 factor 必须且只能有 1 条可见 judgment Claim",
                section="factor",
            )
        if not _has_labeled_content(visible_claims[0].visible_text):
            raise ReportValidationError(
                "invalid_factor_contract",
                "factor judgment Claim 必须有默认可见的标签和实质正文",
                section="factor",
            )
        if not 1 <= len(visible_items) <= 3:
            raise ReportValidationError(
                "invalid_factor_contract",
                "有分析的 factor 必须有 1 至 3 条可见证据",
                section="factor",
            )
        if not all(_has_labeled_content(item.visible_text) for item in visible_items):
            raise ReportValidationError(
                "invalid_factor_contract",
                "factor 每条可见证据必须有 [事实]/[判断] 标签和实质正文",
                section="factor",
            )
        if self.factor_statuses != 1:
            raise ReportValidationError(
                "invalid_factor_contract",
                "有分析的 factor 必须且只能有 1 条 data-factor-role=status",
                section="factor",
            )
        detail_evidence = [
            evidence for evidence in factor_evidence if evidence.kind == "factor-detail"
        ]
        if len(detail_evidence) != 1:
            raise ReportValidationError(
                "invalid_factor_contract",
                "有分析的 factor 必须保留唯一 data-evidence-kind=factor-detail 折叠证据",
                section="factor",
            )
        detail_text = "".join(detail_evidence[0].body_text)
        if not all(key in detail_text for key in FACTOR_DETAIL_KEYS):
            raise ReportValidationError(
                "invalid_factor_contract",
                "factor-detail 必须包含四个重点因子的完整对账",
                section="factor",
            )
        status_text = "".join(self.factor_status_text)
        if not _valid_factor_status(mode, status_text):
            raise ReportValidationError(
                "invalid_factor_contract",
                f"factor 可见状态不符合 data-factor-mode={mode} 的规范模板",
                section="factor",
            )

    def _validate_exposure_contract(self, report_date: date_type) -> None:
        if (
            len(self.exposure_hosts) != 1
            or self.exposure_hosts[0][0] != "section"
            or "blk" not in self.exposure_hosts[0][1]
        ):
            raise ReportValidationError(
                "invalid_exposure_contract",
                "exposure 必须使用 section.blk 作为默认可见章节容器",
                section="exposure",
            )

        mode = self.exposure_modes[0] if len(self.exposure_modes) == 1 else ""
        tier = self.exposure_tiers[0] if len(self.exposure_tiers) == 1 else ""
        boundary = (
            self.exposure_boundaries[0]
            if len(self.exposure_boundaries) == 1
            else ""
        )
        if (
            mode not in EXPOSURE_MODES
            or tier not in EXPOSURE_TIERS
            or boundary != EXPOSURE_BOUNDARY
        ):
            raise ReportValidationError(
                "invalid_exposure_contract",
                "exposure 必须声明合法 mode、tier 与只读环境评级边界",
                section="exposure",
            )
        if self.exposure_section_hidden or self.exposure_hidden_contract_elements:
            raise ReportValidationError(
                "invalid_exposure_contract",
                "exposure 的裁决与验证条件必须默认可见",
                section="exposure",
            )
        if (
            _normalize_guardrail_text("".join(self.exposure_heading_text))
            not in EXPOSURE_HEADING_TEXTS
        ):
            raise ReportValidationError(
                "invalid_exposure_contract",
                "exposure 标题必须使用受控影子参考模板",
                section="exposure",
            )

        visible_claims = [
            claim
            for claim in self.claims.values()
            if claim.section == "exposure"
            and not claim.in_evidence_body
            and not claim.default_hidden
        ]
        if len(visible_claims) != 1 or visible_claims[0].kind != "judgment":
            raise ReportValidationError(
                "invalid_exposure_contract",
                "exposure 必须且只能有 1 条可见 judgment Claim",
                section="exposure",
            )
        if visible_claims[0].as_of != report_date.isoformat():
            raise ReportValidationError(
                "invalid_exposure_contract",
                "exposure Claim 的 data-as-of 必须严格等于报告日",
                section="exposure",
            )
        claim_text = _normalize_guardrail_text(
            "".join(visible_claims[0].visible_text)
        )
        expected_tier_text = EXPOSURE_TIERS[tier]
        tier_mentions = [
            label for label in EXPOSURE_TIER_TEXTS if label in claim_text
        ]
        expected_claim_text = _expected_exposure_claim_text(mode, tier)
        if (
            claim_text != expected_claim_text
            or tier_mentions != [expected_tier_text]
            or claim_text.count(expected_tier_text) != 1
        ):
            raise ReportValidationError(
                "invalid_exposure_contract",
                "exposure Claim 必须使用报告日唯一规范定性档位模板",
                section="exposure",
            )

        all_exposure_text = _normalize_guardrail_text(
            "".join(self.exposure_all_text)
        )
        if EXPOSURE_DISALLOWED_VISIBLE_RE.search(all_exposure_text):
            raise ReportValidationError(
                "invalid_exposure_contract",
                "exposure 全部内容不得给具体买卖指令（仓位比例已于 2026-07-25 解禁）",
                section="exposure",
            )
        if (mode, tier) != ("fallback", "cautious") and any(
            marker in all_exposure_text
            for marker in EXPOSURE_FALLBACK_CARD_VISIBLE_MARKERS
        ):
            raise ReportValidationError(
                "invalid_exposure_contract",
                "谨慎档专用验证文案只允许出现在 fallback+cautious 的受控角色中",
                section="exposure",
            )

        sources_by_name: dict[str, _ExposureSource] = {}
        for source in self.exposure_sources:
            if (
                source.source not in EXPOSURE_SOURCES
                or source.source in sources_by_name
                or not source.default_hidden
                or source.explicit_hidden
                or not source.in_evidence_body
            ):
                raise ReportValidationError(
                    "invalid_exposure_contract",
                    "exposure 必须在折叠留痕中各保留唯一 market/cognition/teacher 来源",
                    section="exposure",
                )
            sources_by_name[source.source] = source
        if tuple(sources_by_name) != EXPOSURE_SOURCES:
            raise ReportValidationError(
                "invalid_exposure_contract",
                "exposure 来源必须按 market、cognition、teacher 顺序各出现一次",
                section="exposure",
            )

        source_statuses: dict[str, str] = {}
        for source_name, source in sources_by_name.items():
            attrs = source.attrs
            source_status = attrs.get("data-source-status", "")
            as_of = attrs.get("data-as-of", "")
            if (
                source_status not in EXPOSURE_SOURCE_STATUSES
                or not _valid_date(as_of)
                or date_type.fromisoformat(as_of) > report_date
            ):
                raise ReportValidationError(
                    "invalid_exposure_contract",
                    "exposure 来源必须带合法状态和不晚于报告日的 data-as-of",
                    section="exposure",
                )
            source_statuses[source_name] = source_status
            compact_text = re.sub(
                r"\s+", "", "".join(source.visible_text)
            )
            if source_status in {"complete", "conflicted"}:
                required_label = {
                    "market": "[事实]",
                    "cognition": "[历史认知]",
                    "teacher": "[老师观点]",
                }[source_name]
            else:
                required_label = "[事实]"
            if required_label not in compact_text or compact_text == required_label:
                raise ReportValidationError(
                    "invalid_exposure_contract",
                    f"exposure 的 {source_name} 来源缺少规范标签或实质正文",
                    section="exposure",
                )
            if (
                source_status == "missing"
                and as_of != report_date.isoformat()
            ) or (
                source_name in {"market", "teacher"}
                and (
                    (
                        source_status in {"complete", "conflicted"}
                        and as_of != report_date.isoformat()
                    )
                    or (
                        source_status == "stale"
                        and as_of >= report_date.isoformat()
                    )
                )
            ):
                raise ReportValidationError(
                    "invalid_exposure_contract",
                    f"{source_name} 的缺失查询须归属报告日；市场/老师完整来源归属报告日，陈旧来源早于报告日",
                    section="exposure",
                )
            if (
                source_name == "teacher"
                and attrs.get("data-teacher-date-field") != "date"
            ):
                raise ReportValidationError(
                    "invalid_exposure_contract",
                    "老师观点必须按 teacher_notes.date 归属，不得使用 created_at 替代",
                    section="exposure",
                )
            if source_name == "cognition":
                cognition_availability = attrs.get(
                    "data-cognition-availability", ""
                )
                cognition_status = attrs.get("data-cognition-status", "")
                cognition_category = attrs.get("data-cognition-category", "")
                if (
                    cognition_availability
                    not in EXPOSURE_COGNITION_AVAILABILITY
                    or cognition_status not in EXPOSURE_COGNITION_STATUSES
                ):
                    raise ReportValidationError(
                        "invalid_exposure_contract",
                        "历史认知必须分别声明可用性与真实生命周期",
                        section="exposure",
                    )
                if (
                    source_status in {"complete", "conflicted"}
                    and cognition_availability != "active"
                ) or (
                    source_status == "missing"
                    and cognition_availability == "active"
                ) or (
                    source_status == "stale"
                    and cognition_availability == "none"
                ):
                    raise ReportValidationError(
                        "invalid_exposure_contract",
                        "candidate 或缺失认知不得冒充可用于仓位参考的 active 认知",
                        section="exposure",
                    )
                if (
                    cognition_availability == "active"
                    and (
                        cognition_status != "active"
                        or cognition_category != "sizing"
                    )
                ) or (
                    cognition_availability == "candidate_only"
                    and (
                        cognition_status != "candidate"
                        or cognition_category != "sizing"
                    )
                ) or (
                    cognition_availability == "none"
                    and cognition_status != "none"
                ):
                    raise ReportValidationError(
                        "invalid_exposure_contract",
                        "仓位参考只接受 category=sizing 且 lifecycle 与 availability 一致的历史认知",
                        section="exposure",
                    )

        confirm_blocks = self.exposure_roles["confirm-if"]
        invalidate_blocks = self.exposure_roles["invalidate-if"]
        for role, blocks in (
            ("confirm-if", confirm_blocks),
            ("invalidate-if", invalidate_blocks),
        ):
            role_attrs = self.exposure_role_attrs[role]
            if blocks:
                expected_condition_text = _expected_exposure_condition_text(
                    role,
                    role_attrs[0] if len(role_attrs) == 1 else {},
                )
                actual_condition_text = (
                    _normalize_guardrail_text("".join(blocks[0]))
                    if len(blocks) == 1
                    else ""
                )
                if (
                    not expected_condition_text
                    or actual_condition_text != expected_condition_text
                ):
                    raise ReportValidationError(
                        "invalid_exposure_contract",
                        "exposure 确认/失效条件必须使用受控市场事实模板",
                        section="exposure",
                    )
        expected_visible_blocks = (
            4
            if (mode, tier) == ("fallback", "cautious")
            else 3
            if mode in {"shadow", "fallback"}
            else 1
        )
        actual_visible_blocks = 1 + sum(
            len(blocks) for blocks in self.exposure_roles.values()
        )
        if actual_visible_blocks != expected_visible_blocks:
            raise ReportValidationError(
                "invalid_exposure_contract",
                "exposure 默认可见区只能保留结论、验证门与必要的缺口/复核",
                section="exposure",
            )
        cognition_attrs = sources_by_name["cognition"].attrs
        fallback_inputs_eligible = (
            source_statuses["market"] == "complete"
            and source_statuses["cognition"] == "missing"
            and cognition_attrs.get("data-cognition-availability")
            == "candidate_only"
            and cognition_attrs.get("data-cognition-status") == "candidate"
            and cognition_attrs.get("data-cognition-category") == "sizing"
            and source_statuses["teacher"] in {"complete", "conflicted"}
        )
        portfolio_evidence_items = [
            evidence
            for evidence in self.exposure_evidence_sources
            if evidence.attrs.get("data-exposure-evidence") == "portfolio"
        ]
        portfolio_evidence_attrs = (
            portfolio_evidence_items[0].attrs
            if len(portfolio_evidence_items) == 1
            else {}
        )
        if (
            (mode, tier) != ("fallback", "cautious")
            and self.exposure_roles["review-rule"]
        ):
            raise ReportValidationError(
                "invalid_exposure_contract",
                "缺口/复核行只允许用于满足精确资格的 cautious fallback",
                section="exposure",
            )
        if mode == "shadow":
            if (
                tier == "undetermined"
                or any(status != "complete" for status in source_statuses.values())
                or len(confirm_blocks) != 1
                or len(invalidate_blocks) != 1
                or not _has_labeled_content(confirm_blocks[0])
                or not _has_labeled_content(invalidate_blocks[0])
            ):
                raise ReportValidationError(
                    "invalid_exposure_contract",
                    "shadow 仓位环境须有三类完整来源、定性档位及各一条确认/失效条件",
                    section="exposure",
                )
        elif mode == "fallback":
            expected_fallback_tier = _fallback_tier_from_market_state(
                sources_by_name["market"].attrs
            )
            confirm_condition = (
                self.exposure_role_attrs["confirm-if"][0].get(
                    "data-exposure-condition", ""
                )
                if len(confirm_blocks) == 1
                else ""
            )
            invalidate_condition = (
                self.exposure_role_attrs["invalidate-if"][0].get(
                    "data-exposure-condition", ""
                )
                if len(invalidate_blocks) == 1
                else ""
            )
            review_blocks = self.exposure_roles["review-rule"]
            confirm_attrs = (
                self.exposure_role_attrs["confirm-if"][0]
                if len(confirm_blocks) == 1
                else {}
            )
            review_attrs = self.exposure_role_attrs["review-rule"]
            portfolio_evidence_text = (
                _normalize_guardrail_text(
                    "".join(portfolio_evidence_items[0].visible_text)
                )
                if len(portfolio_evidence_items) == 1
                else ""
            )
            expected_portfolio_evidence_text = (
                _expected_exposure_portfolio_evidence_text(
                    portfolio_evidence_attrs,
                    report_date,
                )
                if portfolio_evidence_attrs
                else ""
            )
            portfolio_evidence_status = (
                portfolio_evidence_attrs.get(
                    "data-portfolio-evidence-status", ""
                )
                if portfolio_evidence_attrs
                else ""
            )
            review_text = (
                _normalize_guardrail_text("".join(review_blocks[0]))
                if len(review_blocks) == 1
                else ""
            )
            expected_review_text = (
                _expected_exposure_review_text(
                    review_attrs[0],
                    report_date,
                    portfolio_evidence_attrs,
                )
                if len(review_attrs) == 1
                else ""
            )
            cautious_card_invalid = tier == "cautious" and (
                confirm_condition != "full-close-upside-gate"
                or invalidate_condition != "full-close-downside-gate"
                or confirm_attrs.get("data-turnover-floor-yiyuan", "")
                != sources_by_name["market"].attrs.get(
                    "data-market-turnover-yiyuan", ""
                )
                or portfolio_evidence_status
                not in {"unreconciled", "not-read"}
                or not expected_portfolio_evidence_text
                or portfolio_evidence_text
                != expected_portfolio_evidence_text
                or not expected_review_text
                or review_text != expected_review_text
            )
            generic_condition_invalid = tier != "cautious" and (
                confirm_condition
                not in EXPOSURE_FALLBACK_GENERIC_CONDITIONS["confirm-if"]
                or invalidate_condition
                not in EXPOSURE_FALLBACK_GENERIC_CONDITIONS["invalidate-if"]
            )
            if (
                not fallback_inputs_eligible
                or tier not in EXPOSURE_FALLBACK_TIERS
                or tier != expected_fallback_tier
                or len(confirm_blocks) != 1
                or len(invalidate_blocks) != 1
                or not _has_labeled_content(confirm_blocks[0])
                or not _has_labeled_content(invalidate_blocks[0])
                or cautious_card_invalid
                or generic_condition_invalid
            ):
                raise ReportValidationError(
                    "invalid_exposure_contract",
                    "fallback 须满足精确来源资格、受控市场状态到档位映射及精简收盘验证契约",
                    section="exposure",
                )
            ops_text = re.sub(r"\s+", "", "".join(self.section_text["ops"]))
            if not all(
                marker in ops_text
                for marker in (
                    "仓位建议置信度较低",
                    "市场事实主导",
                    "候选认知只作约束",
                )
            ):
                raise ReportValidationError(
                    "invalid_exposure_contract",
                    "fallback 必须披露低置信原因，并声明市场事实主导、候选认知只作约束",
                    section="ops",
                )
        elif mode == "conflicted":
            if (
                tier != "undetermined"
                or "conflicted" not in source_statuses.values()
                or any(
                    status in {"missing", "stale"}
                    for status in source_statuses.values()
                )
                or confirm_blocks
                or invalidate_blocks
            ):
                raise ReportValidationError(
                    "invalid_exposure_contract",
                    "conflicted 模式只能并列冲突，不得给档位或验证指令",
                    section="exposure",
                )
            ops_text = re.sub(r"\s+", "", "".join(self.section_text["ops"]))
            if "仓位参考存在冲突" not in ops_text:
                raise ReportValidationError(
                    "invalid_exposure_contract",
                    "conflicted 仓位参考必须在数据缺口章节保持可见",
                    section="ops",
                )
        else:
            if (
                tier != "undetermined"
                or not any(
                    status in {"missing", "stale"}
                    for status in source_statuses.values()
                )
                or confirm_blocks
                or invalidate_blocks
                or fallback_inputs_eligible
            ):
                raise ReportValidationError(
                    "invalid_exposure_contract",
                    "no_data 模式必须有无法降级的缺失或陈旧来源，且不得给档位或验证指令",
                    section="exposure",
                )
            ops_text = re.sub(r"\s+", "", "".join(self.section_text["ops"]))
            if "仓位参考证据不足" not in ops_text:
                raise ReportValidationError(
                    "invalid_exposure_contract",
                    "no_data 仓位参考必须在数据缺口章节保持可见",
                    section="ops",
                )

        detail_evidence = [
            evidence
            for evidence in self.evidences
            if evidence.section == "exposure"
            and evidence.kind == "exposure-detail"
        ]
        evidence_source_names = tuple(
            evidence.attrs.get("data-exposure-evidence", "")
            for evidence in self.exposure_evidence_sources
        )
        if (
            len(detail_evidence) != 1
            or detail_evidence[0].explicit_hidden
            or detail_evidence[0].as_of != report_date.isoformat()
            or detail_evidence[0].items != "4"
            or _normalize_guardrail_text(
                "".join(detail_evidence[0].summary_visible_text)
            )
            != (
                "仓位证据与对账留痕·"
                f"{report_date.isoformat()}·4项"
            )
            or evidence_source_names != EXPOSURE_EVIDENCE_ITEMS
        ):
            raise ReportValidationError(
                "invalid_exposure_contract",
                "exposure 必须保留报告日唯一 exposure-detail，并按三类来源及组合对账完整留痕",
                section="exposure",
            )
        evidence_ids: list[str] = []
        cognition_availability = sources_by_name["cognition"].attrs.get(
            "data-cognition-availability", ""
        )
        for exposure_evidence in self.exposure_evidence_sources:
            evidence_attrs = exposure_evidence.attrs
            source_name = evidence_attrs["data-exposure-evidence"]
            if exposure_evidence.explicit_hidden:
                raise ReportValidationError(
                    "invalid_exposure_contract",
                    "exposure-detail 展开后的四项证据不得再被 hidden",
                    section="exposure",
                )
            evidence_id = evidence_attrs.get("data-evidence-id", "").strip()
            evidence_as_of = evidence_attrs.get("data-as-of", "")
            boundary = evidence_attrs.get("data-evidence-boundary", "").strip()
            evidence_text = _normalize_guardrail_text(
                "".join(exposure_evidence.visible_text)
            )
            if source_name == "portfolio":
                portfolio_status = evidence_attrs.get(
                    "data-portfolio-evidence-status", ""
                )
                typed_id = bool(
                    EXPOSURE_EVIDENCE_ID_RES[source_name].fullmatch(
                        evidence_id
                    )
                    and evidence_id.endswith(f":{evidence_as_of}")
                )
                lookup_id = bool(
                    EXPOSURE_EVIDENCE_LOOKUP_RES[source_name].fullmatch(
                        evidence_id
                    )
                    and evidence_id.endswith(f":{evidence_as_of}")
                )
                expected_portfolio_text = (
                    _expected_exposure_portfolio_evidence_text(
                        evidence_attrs,
                        report_date,
                    )
                )
                if (
                    evidence_id.lower() in EXPOSURE_EMPTY_EVIDENCE_VALUES
                    or boundary.lower() in EXPOSURE_EMPTY_EVIDENCE_VALUES
                    or len(_normalize_guardrail_text(boundary)) < 4
                    or evidence_as_of != report_date.isoformat()
                    or (
                        portfolio_status == "unreconciled"
                        and not typed_id
                    )
                    or (portfolio_status == "not-read" and not lookup_id)
                    or not expected_portfolio_text
                    or evidence_text != expected_portfolio_text
                ):
                    raise ReportValidationError(
                        "invalid_exposure_contract",
                        "exposure 组合对账必须保留受控状态、日期、正文与类型化留痕",
                        section="exposure",
                    )
                evidence_ids.append(evidence_id)
                continue
            source_status = source_statuses[source_name]
            typed_id = bool(
                EXPOSURE_EVIDENCE_ID_RES[source_name].fullmatch(evidence_id)
            )
            if typed_id and source_name == "market":
                typed_id = evidence_id.endswith(f":{evidence_as_of}")
            if typed_id and source_name in {"cognition", "teacher"}:
                record_ids = evidence_id.split(":", 1)[1].split(",")
                typed_id = len(record_ids) == len(set(record_ids))
            lookup_id = bool(
                EXPOSURE_EVIDENCE_LOOKUP_RES[source_name].fullmatch(evidence_id)
                and evidence_id.endswith(f":{evidence_as_of}")
            )
            if source_name in {"market", "teacher"}:
                id_matches_status = (
                    lookup_id if source_status == "missing" else typed_id
                )
            elif cognition_availability == "none":
                id_matches_status = lookup_id
            else:
                id_matches_status = typed_id
            fallback_market_state_matches = (
                mode != "fallback"
                or source_name != "market"
                or all(
                    evidence_attrs.get(key)
                    == sources_by_name["market"].attrs.get(key)
                    for key in EXPOSURE_FALLBACK_MARKET_STATE_KEYS
                )
            )
            cautious_market_metric_matches = (
                (mode, tier) != ("fallback", "cautious")
                or source_name != "market"
                or evidence_attrs.get("data-market-turnover-yiyuan", "")
                == sources_by_name["market"].attrs.get(
                    "data-market-turnover-yiyuan", ""
                )
            )
            if (
                evidence_id.lower() in EXPOSURE_EMPTY_EVIDENCE_VALUES
                or boundary.lower() in EXPOSURE_EMPTY_EVIDENCE_VALUES
                or len(_normalize_guardrail_text(boundary)) < 4
                or len(evidence_text) < 4
                or not _valid_date(evidence_as_of)
                or evidence_as_of
                != sources_by_name[source_name].attrs.get("data-as-of", "")
                or not id_matches_status
                or not fallback_market_state_matches
                or not cautious_market_metric_matches
            ):
                raise ReportValidationError(
                    "invalid_exposure_contract",
                    "exposure 三类证据必须逐项保留类型化真实/查询 ID、来源日期、正文与适用/失效边界",
                    section="exposure",
                )
            evidence_ids.append(evidence_id)
        if len(set(evidence_ids)) != len(EXPOSURE_EVIDENCE_ITEMS):
            raise ReportValidationError(
                "invalid_exposure_contract",
                "exposure 三类证据 ID 不得重复",
                section="exposure",
            )

    def _validate_capacity_health_contract(self, report_date: date_type) -> None:
        document_text = re.sub(r"\s+", "", "".join(self.document_text))
        if "旧池中军" in document_text:
            raise ReportValidationError(
                "invalid_capacity_health",
                "禁止使用“旧池中军”；历史趋势池身份必须与容量资格分开",
                section="s5",
            )

        contract_count = len(self.capacity_tables) + len(self.capacity_none_states)
        if contract_count != 1:
            raise ReportValidationError(
                "invalid_capacity_health",
                "s5 必须且只能包含一份容量表、无合格项或数据缺失状态",
                section="s5",
            )

        if self.capacity_none_states:
            state = self.capacity_none_states[0]
            if state.section != "s5":
                raise ReportValidationError(
                    "invalid_capacity_health",
                    "容量状态必须归属 s5",
                    section="s5",
                )
            as_of = state.attrs.get("data-as-of", "")
            source_status = state.attrs.get("data-source-status", "")
            if (
                not _valid_date(as_of)
                or date_type.fromisoformat(as_of) > report_date
                or source_status not in CAPACITY_SOURCE_STATUSES
            ):
                raise ReportValidationError(
                    "invalid_capacity_health",
                    "容量状态必须带不晚于报告日的 data-as-of 和合法 data-source-status",
                    section="s5",
                )
            mode = state.attrs.get("data-capacity-health", "")
            compact_text = re.sub(r"\s+", "", "".join(state.text)).rstrip("。.;；")
            if mode == "none":
                valid = source_status == "complete" and compact_text == CAPACITY_NONE_TEXT
            else:
                valid = (
                    mode == "missing-data"
                    and source_status in {"partial", "failed"}
                    and compact_text == CAPACITY_MISSING_TEXT
                    and "容量排名数据不完整" in "".join(self.section_text["ops"])
                )
            if not valid:
                raise ReportValidationError(
                    "invalid_capacity_health",
                    "none 仅表示完整数据下无合格项；partial/failed 必须使用 missing-data 并在 ops 展示缺口",
                    section="s5",
                )
            return

        table = self.capacity_tables[0]
        attrs = table.attrs
        as_of = attrs.get("data-as-of", "")
        source_status = attrs.get("data-source-status", "")
        universe_text = attrs.get("data-universe-count", "")
        if (
            table.section != "s5"
            or not _valid_date(as_of)
            or date_type.fromisoformat(as_of) > report_date
            or source_status != "complete"
            or attrs.get("data-rank-source") != "daily.amount"
            or not universe_text.isdigit()
            or int(universe_text) < 50
        ):
            raise ReportValidationError(
                "invalid_capacity_health",
                "容量表必须声明完整 daily.amount 全市场排名、有效来源日和 universe 数量",
                section="s5",
            )
        if not table.rows:
            raise ReportValidationError(
                "invalid_capacity_health",
                "容量表不得为空；无合格项必须使用结构化 none 状态",
                section="s5",
            )

        universe_count = int(universe_text)
        seen_codes: set[str] = set()
        for row in table.rows:
            row_attrs = row.attrs
            required = (
                "data-code",
                "data-direction",
                "data-tier",
                "data-market-rank",
                "data-direction-rank",
                "data-top50-days",
            )
            if any(not row_attrs.get(key, "").strip() for key in required):
                raise ReportValidationError(
                    "invalid_capacity_health",
                    "容量表每行必须带 code、direction、tier 和完整排名元数据",
                    section="s5",
                )
            code = row_attrs["data-code"].strip().upper()
            if not CAPACITY_CODE_RE.fullmatch(code) or code in seen_codes:
                raise ReportValidationError(
                    "invalid_capacity_health",
                    "容量表 data-code 必须是唯一规范 ts_code",
                    section="s5",
                )
            seen_codes.add(code)
            tier = row_attrs["data-tier"].strip()
            market_text = row_attrs["data-market-rank"].strip()
            direction_text = row_attrs["data-direction-rank"].strip()
            top50_text = row_attrs["data-top50-days"].strip()
            if not all(value.isdigit() for value in (market_text, direction_text, top50_text)):
                raise ReportValidationError(
                    "invalid_capacity_health",
                    "容量排名和 Top50 天数必须是整数",
                    section="s5",
                )
            market_rank = int(market_text)
            direction_rank = int(direction_text)
            top50_days = int(top50_text)
            qualified = (
                tier == "core"
                and 1 <= market_rank <= 30
                and 1 <= direction_rank <= 2
            ) or (
                tier == "candidate"
                and 31 <= market_rank <= 50
                and 1 <= direction_rank <= 2
            )
            if (
                not qualified
                or market_rank > universe_count
                or not 0 <= top50_days <= 5
            ):
                raise ReportValidationError(
                    "invalid_capacity_health",
                    "core 仅限全市场 1-30，candidate 仅限 31-50；方向排名须 1-2，Top50 天数须 0-5",
                    section="s5",
                )
            if _compact_char_count("".join(row.text)) == 0:
                raise ReportValidationError(
                    "invalid_capacity_health",
                    "容量表数据行不得为空",
                    section="s5",
                )
            visible = _capacity_visible_fields(row)
            expected_visible = {
                "code": code,
                "direction": row_attrs["data-direction"].strip(),
                "tier": tier,
                "market_rank": str(market_rank),
                "direction_rank": str(direction_rank),
                "top50_days": str(top50_days),
            }
            if (
                not visible
                or not visible.get("name")
                or any(visible.get(key) != value for key, value in expected_visible.items())
            ):
                raise ReportValidationError(
                    "invalid_capacity_health",
                    "容量表可见代码、方向、层级或排名必须与结构化元数据一致",
                    section="s5",
                )

    def _valid_contract_as_of(
        self, contract: _StructuredContract, report_date: date_type
    ) -> bool:
        as_of = contract.attrs.get("data-as-of", "")
        return bool(
            _valid_date(as_of) and date_type.fromisoformat(as_of) <= report_date
        )

    def _validate_data_contract_state(
        self,
        contract: _StructuredContract,
        *,
        report_date: date_type,
        section: str,
        none_text: str,
        missing_text: str,
        missing_marker: str,
        error_code: str,
    ) -> None:
        if contract.section != section or not self._valid_contract_as_of(
            contract, report_date
        ):
            raise ReportValidationError(
                error_code,
                "结构化数据块必须归属固定章节并带不晚于报告日的 data-as-of",
                section=section,
            )
        source_status = contract.attrs.get("data-source-status", "")
        compact_text = re.sub(r"\s+", "", "".join(contract.rendered_text)).rstrip("。.;；")
        if contract.value == "v1":
            valid = (
                contract.tag == "table"
                and source_status == "complete"
                and bool(compact_text)
                and len(contract.rows) >= 2
                and all(
                    _compact_char_count("".join(row.text)) > 0
                    for row in contract.rows
                )
            )
        elif contract.value == "none":
            valid = (
                contract.tag == "p"
                and source_status == "complete"
                and compact_text == none_text
            )
        elif contract.value == "missing-data":
            valid = (
                contract.tag == "p"
                and source_status in {"partial", "failed"}
                and compact_text == missing_text
                and missing_marker in "".join(self.section_text["ops"])
            )
        else:
            valid = False
        if not valid:
            raise ReportValidationError(
                error_code,
                "结构化数据块必须使用完整 v1、complete none 或带 ops 缺口的 missing-data",
                section=section,
            )

    def _validate_incremental_capital(self, report_date: date_type) -> None:
        """校验推断的可审阅结构；不把 Agent 的判断包装成确定性资金识别。"""
        blocks = self.structured_contracts["data-incremental-capital"]
        if not blocks:  # 保留旧归档校验能力；新生成必经 render_report 的缺口兜底。
            return

        def fail(message: str) -> None:
            raise ReportValidationError("invalid_incremental_capital", message, section="s1")

        day = report_date.isoformat()
        summaries = [b for b in blocks if b.value in {"verdict", "missing-data"}]
        if len(summaries) != 1:
            fail("增量资金推断必须有唯一摘要")
        summary = summaries[0]
        text = re.sub(r"\s+", "", "".join(summary.rendered_text))
        if (summary.section != "s1" or summary.tag != "p" or summary.default_hidden
                or summary.attrs.get("data-reviewed-through") != day
                or summary.attrs.get("data-as-of") != day
                or "[判断]" not in text or "增量资金" not in text):
            fail("增量资金摘要须在①默认可见，标注报告日和[判断]")
        status = summary.attrs.get("data-source-status")
        ops = "".join(self.section_text["ops"])
        if summary.value == "missing-data":
            if (len(blocks) != 1 or status not in {"partial", "source_failed", "missing-data"}
                    or "无法识别" not in text or "增量资金推断" not in ops):
                fail("增量资金缺证必须明确无法识别并进入数据缺口")
            return
        candidates = {"etf": "ETF申赎渠道", "margin": "融资渠道", "institution": "机构席位局部买盘",
                      "rotation": "存量轮动", "mixed": "多渠道迹象", "unknown": "无法识别"}
        candidate = summary.attrs.get("data-candidate")
        confidence = summary.attrs.get("data-confidence")
        if (candidate not in candidates or candidates[candidate] not in text
                or confidence not in {"low", "medium"} or status not in {"complete", "partial"}
                or ("低" if confidence == "low" else "中") + "可信度" not in text
                or (candidate == "unknown" and confidence != "low")):
            fail("推断须明示候选及中/低可信度；渠道不得冒充最终资金身份")
        evidence = [b for b in blocks if b.value == "evidence"]
        if len(blocks) != 2 or len(evidence) != 1:
            fail("有推断必须提供唯一证据表")
        table = evidence[0]
        if (table.tag != "table" or table.section != "s1" or not table.default_hidden
                or table.attrs.get("data-as-of") != day):
            fail("增量资金证据表须归属①折叠证据并标注报告日")
        rows = table.rows[1:]  # 第一行为固定可见表头。
        headers = "".join(table.rows[0].rendered_text) if table.rows else ""
        if any(term not in headers for term in ("作用", "来源", "日期", "依据", "局限")) or not 3 <= len(rows) <= 8:
            fail("证据表须有作用/来源/日期/依据/局限，保留3至8条关键证据")
        supports, roles, degraded = set(), set(), False
        source_labels = {"etf": "ETF", "margin": "融资", "institution": "机构席位",
                         "turnover": "成交额", "style": "风格", "fund-issuance": "公募募集"}
        for row in rows:
            attrs = row.attrs
            role, source = attrs.get("data-role"), attrs.get("data-source")
            row_status = attrs.get("data-source-status")
            start, end = attrs.get("data-window-start", ""), attrs.get("data-as-of", "")
            visible = re.sub(r"\s+", "", "".join(row.rendered_text))
            if (role not in {"support", "counter", "gap"} or source not in source_labels
                    or row_status not in {"complete", "partial", "source_failed", "missing-data"}
                    or not _valid_date(start) or not _valid_date(end) or not start <= end <= day
                    or start not in visible or end not in visible or source_labels[source] not in visible
                    or {"support": "支持", "counter": "反证", "gap": "缺口"}[role] not in visible
                    or "[事实]" not in visible or "[判断]" not in visible):
                fail("每条依据须显示作用、来源、窗口、事实与推断局限；禁止未来数据")
            if row_status != "complete":
                degraded = True
                if row_status not in visible or (row_status in {"source_failed", "missing-data"} and role != "gap"):
                    fail("失败/缺源必须作为缺口且显示原状态")
            elif role != "gap":
                # 排除日期数字，不能只用“上涨/放量”等形容词充当具体依据。
                if not re.search(r"\d", visible.replace(start, "").replace(end, "")):
                    fail("有效支持/反证须列出具体数值与口径")
            if role == "support" and row_status == "complete" and end == day:
                supports.add(source)
            roles.add(role)
        if not {"counter", "gap"} <= roles:
            fail("必须给出反证或替代解释，以及覆盖局限")
        if candidate != "unknown":
            required = {"etf": {"etf"}, "margin": {"margin"}, "institution": {"institution"},
                        "rotation": {"turnover"}, "mixed": set()}[candidate]
            if len(supports) < 2 or not required <= supports:
                fail("具体候选须有两类当日完整支持，含对应渠道直接证据；滞后数据仅作背景")
            if candidate == "mixed" and len(supports & {"etf", "margin", "institution"}) < 2:
                fail("多渠道迹象须有至少两种渠道直接证据")
        if degraded and status != "partial":
            fail("证据不完整不能标为complete")
        if status == "partial" and "增量资金推断" not in ops:
            fail("增量资金推断partial必须登记数据缺口")

    def _validate_big_picture_contract(self, report_date: date_type) -> None:
        """确保 s1 不会再静默丢失大类资产、人民币即期与外汇掉期。"""

        verdicts = self.structured_contracts["data-big-picture"]
        cross_asset_blocks = self.structured_contracts[
            "data-cross-asset-context"
        ]
        fx_blocks = self.structured_contracts["data-rmb-fx-observation"]
        if (
            len(verdicts) != 1
            or len(cross_asset_blocks) != 1
            or len(fx_blocks) != 1
        ):
            raise ReportValidationError(
                "invalid_big_picture",
                "s1 必须且只能包含一句大势摘要、一份大类资产证据和一份人民币即期/1Y C-Swap 证据",
                section="s1",
            )

        verdict = verdicts[0]
        verdict_text = re.sub(
            r"\s+", "", "".join(verdict.rendered_text)
        )
        if (
            verdict.value != "verdict"
            or verdict.tag != "p"
            or verdict.section != "s1"
            or verdict.default_hidden
            or not self._valid_contract_as_of(verdict, report_date)
            or "[判断]" not in verdict_text
            or any(
                not any(term in verdict_text for term in group)
                for group in BIG_PICTURE_REQUIRED_TERM_GROUPS
            )
            or verdict.attrs.get("data-reviewed-through")
            != report_date.isoformat()
        ):
            raise ReportValidationError(
                "invalid_big_picture",
                "大势摘要必须是 s1 默认可见、日期有效且同时点明大势/大类资产/外汇/掉期的判断句",
                section="s1",
            )

        cross_asset = cross_asset_blocks[0]
        fx = fx_blocks[0]
        if (
            not cross_asset.default_hidden
            or not fx.default_hidden
            or cross_asset.attrs.get("data-as-of")
            != verdict.attrs.get("data-as-of")
            or fx.attrs.get("data-as-of")
            != verdict.attrs.get("data-as-of")
            or cross_asset.attrs.get("data-reviewed-through")
            != report_date.isoformat()
            or fx.attrs.get("data-reviewed-through")
            != report_date.isoformat()
        ):
            raise ReportValidationError(
                "invalid_big_picture",
                "大类资产与外汇掉期明细必须进入 s1 折叠证据并与可见摘要使用同一观察日",
                section="s1",
            )

        self._validate_cross_asset_context(cross_asset, report_date)
        self._validate_rmb_fx_observation(fx, report_date)

    def _validate_cross_asset_context(
        self,
        contract: _StructuredContract,
        report_date: date_type,
    ) -> None:
        if (
            contract.section != "s1"
            or not self._valid_contract_as_of(contract, report_date)
        ):
            raise ReportValidationError(
                "invalid_cross_asset_context",
                "大类资产证据必须归属 s1 并带不晚于报告日的 data-as-of",
                section="s1",
            )

        source_status = contract.attrs.get("data-source-status", "")
        compact_text = re.sub(
            r"\s+", "", "".join(contract.rendered_text)
        ).rstrip("。.;；")
        ops_text = re.sub(r"\s+", "", "".join(self.section_text["ops"]))
        if contract.value == "missing-data":
            if (
                contract.tag != "p"
                or source_status not in {"partial", "failed"}
                or compact_text != CROSS_ASSET_MISSING_TEXT
                or "大类资产数据不完整" not in ops_text
            ):
                raise ReportValidationError(
                    "invalid_cross_asset_context",
                    "大类资产缺失态必须显式标记 partial/failed 并在 ops 保持可见",
                    section="s1",
                )
            return

        if (
            contract.value != "v1"
            or contract.tag != "table"
            or source_status not in CROSS_ASSET_SOURCE_STATUSES
            or len(contract.rows) < 4
            or not compact_text
        ):
            raise ReportValidationError(
                "invalid_cross_asset_context",
                "大类资产仅允许至少三项有效资产线索的 v1 表或显式 missing-data",
                section="s1",
            )
        if (
            source_status == "partial"
            and "大类资产数据不完整" not in ops_text
        ):
            raise ReportValidationError(
                "invalid_cross_asset_context",
                "大类资产 partial 状态必须在 ops 披露数据不完整",
                section="s1",
            )

        as_of = date_type.fromisoformat(contract.attrs["data-as-of"])
        seen_instruments: set[str] = set()
        seen_classes: set[str] = set()
        seen_fetch_only = False
        for row in contract.rows[1:]:
            asset_class = row.attrs.get("data-asset-class", "").strip()
            instrument = row.attrs.get("data-instrument", "").strip()
            source = row.attrs.get("data-source", "").strip()
            date_kind = row.attrs.get("data-date-kind", "").strip()
            source_date = row.attrs.get("data-source-date", "").strip()
            observed_at = row.attrs.get("data-observed-at", "").strip()
            status = row.attrs.get("data-status", "").strip()
            primary_value = row.attrs.get("data-primary-value", "").strip()
            visible = re.sub(r"\s+", "", "".join(row.rendered_text))
            observed_datetime = _parse_local_datetime(observed_at)
            source_day = (
                date_type.fromisoformat(source_date)
                if _valid_date(source_date)
                else None
            )
            valid_observed_at = (
                observed_datetime is not None
                and observed_datetime.date() <= as_of
            )
            valid_source_date = (
                date_kind == "source-date"
                and source_day is not None
                and source_day <= as_of
                and observed_datetime is not None
                and source_day <= observed_datetime.date()
            )
            valid_fetch_only = date_kind == "fetch-only" and not source_date
            valid_status_date = (
                status == "ok"
                and valid_source_date
                and source_day == as_of
            ) or (
                status == "latest_available"
                and (valid_source_date or valid_fetch_only)
            )
            if (
                asset_class not in CROSS_ASSET_CLASSES
                or not instrument
                or not source
                or instrument in seen_instruments
                or status not in CROSS_ASSET_ROW_STATUSES
                or not valid_observed_at
                or not (valid_source_date or valid_fetch_only)
                or not valid_status_date
                or not re.fullmatch(
                    r"[+-]?\d+(?:,\d{3})*(?:\.\d+)?(?:%|bp)?",
                    primary_value,
                )
                or re.sub(r"\s+", "", instrument) not in visible
                or "[事实]" not in visible
                or primary_value not in visible
                or (valid_source_date and source_date not in visible)
                or (valid_fetch_only and "源交易日缺失" not in visible)
            ):
                raise ReportValidationError(
                    "invalid_cross_asset_context",
                    "大类资产行必须带唯一品种、受控资产类、可见主数值、来源日或 fetch-only 语义及严格时间边界",
                    section="s1",
                )
            seen_instruments.add(instrument)
            seen_classes.add(asset_class)
            seen_fetch_only = seen_fetch_only or valid_fetch_only

        if (
            source_status == "complete"
            and (
                seen_classes != CROSS_ASSET_CLASSES
                or seen_fetch_only
            )
        ) or (
            source_status == "partial"
            and (
                len(seen_classes) < 3
                or (
                    seen_classes == CROSS_ASSET_CLASSES
                    and not seen_fetch_only
                )
            )
        ):
            raise ReportValidationError(
                "invalid_cross_asset_context",
                "大类资产 complete 必须覆盖五类且来源日完整；partial 至少保留三类并真实存在类别或来源日缺口",
                section="s1",
            )

    def _validate_rmb_fx_observation(
        self,
        contract: _StructuredContract,
        report_date: date_type,
    ) -> None:
        if (
            contract.section != "s1"
            or not self._valid_contract_as_of(contract, report_date)
        ):
            raise ReportValidationError(
                "invalid_rmb_fx_observation",
                "人民币即期与外汇掉期证据必须归属 s1 并带有效观察日",
                section="s1",
            )

        source_status = contract.attrs.get("data-source-status", "")
        compact_text = re.sub(
            r"\s+", "", "".join(contract.rendered_text)
        ).rstrip("。.;；")
        ops_text = re.sub(r"\s+", "", "".join(self.section_text["ops"]))
        if contract.value == "missing-data":
            if (
                contract.tag != "p"
                or source_status not in {"partial", "failed"}
                or compact_text != RMB_FX_MISSING_TEXT
                or "人民币即期与1YC-Swap数据不完整" not in ops_text
            ):
                raise ReportValidationError(
                    "invalid_rmb_fx_observation",
                    "外汇掉期缺失态必须显式标记 partial/failed 并在 ops 保持可见",
                    section="s1",
                )
            return

        if (
            contract.value != "v1"
            or contract.tag != "table"
            or source_status not in RMB_FX_SOURCE_STATUSES
            or len(contract.rows) != 3
            or not compact_text
        ):
            raise ReportValidationError(
                "invalid_rmb_fx_observation",
                "人民币外汇 v1 表必须固定包含表头、USD/CNY 即期和 1Y C-Swap 两行",
                section="s1",
            )
        if (
            source_status == "partial"
            and "人民币即期与1YC-Swap数据不完整" not in ops_text
        ):
            raise ReportValidationError(
                "invalid_rmb_fx_observation",
                "人民币外汇 partial 状态必须在 ops 披露数据不完整",
                section="s1",
            )

        rows = {
            row.attrs.get("data-fx-instrument", "").strip(): row
            for row in contract.rows[1:]
        }
        if set(rows) != {"spot", "c-swap-1y"}:
            raise ReportValidationError(
                "invalid_rmb_fx_observation",
                "人民币外汇表必须且只能包含 spot 与 c-swap-1y",
                section="s1",
            )

        as_of = date_type.fromisoformat(contract.attrs["data-as-of"])
        expected_sources = {
            "spot": (
                "chinamoney:rfx-sp-quot",
                {"www.chinamoney.com.cn"},
                "rfx-sp-quot.json",
            ),
            "c-swap-1y": (
                "chinamoney:fx-c-swap-fixing",
                {"www.chinamoney.com.cn", "www.chinamoney.org.cn"},
                "fx-c-sw-curv-USD.CNY.json",
            ),
        }
        missing_instruments: set[str] = set()
        for instrument, row in rows.items():
            attrs = row.attrs
            row_status = attrs.get("data-status", "")
            visible = re.sub(r"\s+", "", "".join(row.rendered_text))
            if row_status == "missing":
                prohibited_keys = (
                    "data-source",
                    "data-source-url",
                    "data-source-date",
                    "data-observed-at",
                    "data-fetched-at",
                    "data-bid",
                    "data-ask",
                    "data-mid",
                    "data-swap-point-pips",
                    "data-forward-rate",
                    "data-quote-source",
                )
                valid_missing_identity = (
                    "USD/CNY" in visible
                    and "[事实]" in visible
                    and "数据缺失" in visible
                    and (
                        instrument == "spot"
                        and "即期" in visible
                        and not attrs.get("data-tenor")
                        or instrument == "c-swap-1y"
                        and "C-Swap" in visible
                        and attrs.get("data-tenor") == "1Y"
                    )
                )
                if (
                    source_status != "partial"
                    or attrs.get("data-pair") != "USD/CNY"
                    or attrs.get("data-price-kind") != "missing"
                    or not valid_missing_identity
                    or any(attrs.get(key, "").strip() for key in prohibited_keys)
                ):
                    raise ReportValidationError(
                        "invalid_rmb_fx_observation",
                        "人民币外汇 partial 缺失腿必须显式可见且不得伪造来源、日期或数值",
                        section="s1",
                    )
                missing_instruments.add(instrument)
                continue

            source_date = attrs.get("data-source-date", "")
            observed_at = attrs.get("data-observed-at", "")
            fetched_at = attrs.get("data-fetched-at", "")
            source, expected_hosts, url_suffix = expected_sources[instrument]
            source_url = urlparse(attrs.get("data-source-url", ""))
            observed_datetime = _parse_local_datetime(observed_at)
            fetched_datetime = _parse_local_datetime(fetched_at)
            source_day = (
                date_type.fromisoformat(source_date)
                if _valid_date(source_date)
                else None
            )
            if (
                attrs.get("data-pair") != "USD/CNY"
                or row_status not in RMB_FX_AVAILABLE_ROW_STATUSES
                or attrs.get("data-source") != source
                or source_url.scheme != "https"
                or source_url.hostname not in expected_hosts
                or not source_url.path.endswith(url_suffix)
                or source_day is None
                or source_day > as_of
                or observed_datetime is None
                or observed_datetime.date() != source_day
                or fetched_datetime is None
                or fetched_datetime.date() != source_day
                or fetched_datetime < observed_datetime
                or (
                    row_status == "ok"
                    and source_day != as_of
                )
                or source_date not in visible
                or "中国货币网" not in visible
            ):
                raise ReportValidationError(
                    "invalid_rmb_fx_observation",
                    "人民币即期/掉期行的品种、来源、日期或观察时间不合法",
                    section="s1",
                )

        if (
            source_status == "complete"
            and missing_instruments
        ) or (
            source_status == "partial"
            and len(missing_instruments) != 1
        ):
            raise ReportValidationError(
                "invalid_rmb_fx_observation",
                "人民币外汇 complete 必须两腿完整；partial 必须保留一腿有效事实并显式标记另一腿缺失",
                section="s1",
            )

        if "spot" not in missing_instruments:
            spot_attrs = rows["spot"].attrs
            try:
                bid = float(spot_attrs.get("data-bid", ""))
                ask = float(spot_attrs.get("data-ask", ""))
                mid = float(spot_attrs.get("data-mid", ""))
            except ValueError:
                bid = ask = mid = math.nan
            spot_visible = re.sub(
                r"\s+", "", "".join(rows["spot"].rendered_text)
            )
            if (
                spot_attrs.get("data-price-kind") != "computed_bid_ask_mid"
                or not all(
                    math.isfinite(value) and value > 0
                    for value in (bid, ask, mid)
                )
                or bid > ask
                or not bid <= mid <= ask
                or not math.isclose(mid, (bid + ask) / 2, abs_tol=1e-8)
                or "USD/CNY" not in spot_visible
                or "即期" not in spot_visible
                or any(
                    term not in spot_visible
                    for term in ("买", "卖", "算术中值")
                )
                or any(
                    spot_attrs[key] not in spot_visible
                    for key in ("data-bid", "data-ask", "data-mid")
                )
            ):
                raise ReportValidationError(
                    "invalid_rmb_fx_observation",
                    "USD/CNY 即期必须使用有效买卖报价的算术中值并在表内可见",
                    section="s1",
                )

        if "c-swap-1y" not in missing_instruments:
            swap_attrs = rows["c-swap-1y"].attrs
            try:
                swap_points = float(
                    swap_attrs.get("data-swap-point-pips", "")
                )
                forward_rate = float(
                    swap_attrs.get("data-forward-rate", "")
                )
            except ValueError:
                swap_points = forward_rate = math.nan
            swap_visible = re.sub(
                r"\s+", "", "".join(rows["c-swap-1y"].rendered_text)
            )
            if (
                swap_attrs.get("data-price-kind") != "c_swap_fixing"
                or swap_attrs.get("data-tenor") != "1Y"
                or swap_attrs.get("data-quote-source") != "报价数据"
                or not math.isfinite(swap_points)
                or not math.isfinite(forward_rate)
                or forward_rate <= 0
                or "C-Swap" not in swap_visible
                or "Pips" not in swap_visible
                or "定盘" not in swap_visible
                or "报价数据" not in swap_visible
                or swap_attrs.get("data-swap-point-pips", "")
                not in swap_visible
                or swap_attrs.get("data-forward-rate", "")
                not in swap_visible
            ):
                raise ReportValidationError(
                    "invalid_rmb_fx_observation",
                    "1Y C-Swap 必须保留有效掉期点、全价、定盘语义和可见单位",
                    section="s1",
                )

    def _validate_rmb_fx_chart_contract(self, report_date: date_type) -> None:
        contracts = self.structured_contracts["data-rmb-fx-chart"]
        if len(contracts) != 1:
            raise ReportValidationError(
                "invalid_rmb_fx_chart",
                "s1 必须且只能包含一份人民币即期与外汇掉期趋势图状态",
                section="s1",
            )
        contract = contracts[0]
        compact_text = re.sub(
            r"\s+", "", "".join(contract.rendered_text)
        ).rstrip("。.;；")
        if contract.section != "s1":
            raise ReportValidationError(
                "invalid_rmb_fx_chart", "人民币外汇趋势图只能位于 s1", section="s1"
            )
        if contract.value == "missing-data":
            if (
                contract.tag != "p"
                or contract.attrs.get("data-as-of") != report_date.isoformat()
                or contract.attrs.get("data-source-status") != "insufficient-history"
                or compact_text != RMB_FX_CHART_MISSING_TEXT
            ):
                raise ReportValidationError(
                    "invalid_rmb_fx_chart",
                    "趋势图历史不足态必须显式说明少于8个有汇率观测日期",
                    section="s1",
                )
            return
        point_count = _bounded_int_attr(
            contract.attrs,
            "data-point-count",
            minimum=RMB_FX_CHART_MIN_POINTS,
            maximum=RMB_FX_CHART_MAX_POINTS,
        )
        start_date = contract.attrs.get("data-start-date", "")
        end_date = contract.attrs.get("data-end-date", "")
        if (
            contract.value != "v1"
            or contract.tag != "figure"
            or contract.default_hidden
            or contract.attrs.get("data-source-status") not in {"complete", "partial"}
            or contract.attrs.get("data-source") != "chinamoney:validated-review-archive"
            or contract.attrs.get("data-reviewed-through") != report_date.isoformat()
            or contract.attrs.get("data-as-of") != end_date
            or not _valid_date(start_date)
            or not _valid_date(end_date)
            or not start_date < end_date <= report_date.isoformat()
            or point_count is None
            or len(contract.rows) != point_count + 1
            or "[事实]" not in compact_text
            or "即期买卖算术中值" not in compact_text
            or "1YC-Swap全价" not in compact_text
            or "掉期点" not in compact_text
        ):
            raise ReportValidationError(
                "invalid_rmb_fx_chart",
                "趋势图必须可见、含 8-15 个日期、三条独立序列、来源与价格语义",
                section="s1",
            )
        seen_dates: list[str] = []
        valid_dates = 0
        has_gap = False
        for row in contract.rows[1:]:
            attrs = row.attrs
            source_date = attrs.get("data-source-date", "")
            spot = _finite_float(attrs.get("data-spot-mid"))
            forward = _finite_float(attrs.get("data-forward-rate"))
            swap = _finite_float(attrs.get("data-swap-point-pips"))
            visible = re.sub(r"\s+", "", "".join(row.rendered_text))
            if (
                not _valid_date(source_date)
                or source_date in seen_dates
                or (spot is not None and not 5 < spot < 9)
                or (forward is not None and not 5 < forward < 9)
                or (swap is not None and abs(swap) > 10_000)
                or any(attrs.get(key, "") != "" and _finite_float(attrs[key]) is None for key in ("data-spot-mid", "data-forward-rate", "data-swap-point-pips"))
                or ((forward is None) != (swap is None))
                or attrs.get("data-quote-source") not in ({"missing"} if forward is None else {"报价数据", "交易数据"})
                or (any(v is None for v in (spot, forward, swap)) and "未计算" not in visible)
                or (forward is not None and attrs.get("data-quote-source", "").removesuffix("数据") not in visible)
                or any((str(int(v)) if digits == 2 and float(v).is_integer() else f"{v:.{digits}f}") not in visible for v, digits in ((spot,5),(forward,4),(swap,2)) if v is not None)
                or source_date not in visible
            ):
                raise ReportValidationError(
                    "invalid_rmb_fx_chart",
                    "趋势图数据行必须使用唯一来源日和有效的即期、全价、掉期点",
                    section="s1",
                )
            seen_dates.append(source_date)
            valid_dates += int(spot is not None or forward is not None)
            has_gap = has_gap or any(v is None for v in (spot, forward, swap))
        if (valid_dates < RMB_FX_CHART_MIN_POINTS
                or (contract.attrs.get("data-source-status") == "complete"
                    and (has_gap or end_date != report_date.isoformat()))):
            raise ReportValidationError("invalid_rmb_fx_chart", "有效观测不足或含缺口不得伪装完整趋势图", section="s1")
        if seen_dates != sorted(seen_dates) or seen_dates[0] != start_date or seen_dates[-1] != end_date:
            raise ReportValidationError(
                "invalid_rmb_fx_chart",
                "趋势图日期必须严格升序并与起止元数据一致",
                section="s1",
            )

    def _validate_emotion_leader_contract(self, report_date: date_type) -> None:
        contracts = self.structured_contracts["data-emotion-leader"]
        if len(contracts) != 1:
            raise ReportValidationError(
                "invalid_emotion_leader",
                "s3 必须且只能包含一份情绪核心生命周期模块",
                section="s3",
            )
        contract = contracts[0]
        compact_text = re.sub(
            r"\s+", "", "".join(contract.rendered_text)
        ).rstrip("。.;；")
        if (
            contract.section != "s3"
            or contract.attrs.get("data-as-of") != report_date.isoformat()
        ):
            raise ReportValidationError(
                "invalid_emotion_leader",
                "情绪核心生命周期模块必须位于 s3 且与报告日同日",
                section="s3",
            )
        source_status = contract.attrs.get("data-source-status", "")
        if contract.value == "missing-data":
            if (
                contract.tag != "p"
                or source_status != "failed"
                or compact_text != EMOTION_LEADER_MISSING_TEXT
            ):
                raise ReportValidationError(
                    "invalid_emotion_leader",
                    "情绪核心缺失态必须显式标记 failed，不能伪装为空池",
                    section="s3",
                )
            return
        if contract.value == "none":
            if (
                contract.tag != "p"
                or source_status != "ok"
                or compact_text != EMOTION_LEADER_NONE_TEXT
            ):
                raise ReportValidationError(
                    "invalid_emotion_leader",
                    "情绪核心空池仅允许由 ok 状态给出",
                    section="s3",
                )
            return

        int_keys = (
            "data-active-count",
            "data-archived-count",
            "data-today-limit-up-count",
            "data-new-peak-count",
            "data-promoted-count",
            "data-candidate-count",
            "data-displayed-count",
            "data-error-count",
            "data-coverage-loaded",
            "data-coverage-expected",
            "data-refreshed-count",
        )
        counts = {
            key: _bounded_int_attr(contract.attrs, key, minimum=0, maximum=100_000)
            for key in int_keys
        }
        displayed = counts["data-displayed-count"]
        is_split = contract.value == "v2"
        data_rows = [row for row in contract.rows if row.attrs.get("data-code")] if is_split else contract.rows[1:]
        if is_split:
            group_counts = {g: _bounded_int_attr(contract.attrs, f"data-{g}-count", minimum=0, maximum=100_000)
                            for g in ("current", "history", "unverified", "cached")}
            if (any(v is None for v in group_counts.values())
                    or sum(group_counts.values()) != (counts["data-active-count"] or 0) + (counts["data-archived-count"] or 0)
                    or any(sum(r.attrs.get("data-tracking-group") == g for r in data_rows) != min(group_counts[g], EMOTION_LEADER_MAX_ROWS)
                           for g in ("current", "history", "unverified"))
                    or displayed != len(data_rows)
                    or len(contract.rows) != len(data_rows) + sum(group_counts[g] > 0 for g in ("current", "history", "unverified"))
                    or any(label not in compact_text for label in ("当期核心", "历史核心退潮反馈", "待核验", "5个交易日"))):
                raise ReportValidationError("invalid_emotion_leader", "核心分区计数、时效口径或独立展示上限不一致", section="s3")
        if (
            contract.value not in {"v1", "v2"}
            or contract.tag != "div"
            or contract.default_hidden
            or source_status not in {"ok", "partial"}
            or any(value is None for value in counts.values())
            or displayed is None
            or not (0 if is_split else 1) <= displayed <= EMOTION_LEADER_MAX_ROWS * (3 if is_split else 1)
            or counts["data-active-count"] + (counts["data-archived-count"] if is_split else 0) < displayed
            or counts["data-coverage-loaded"] > counts["data-coverage-expected"]
            or (not is_split and len(contract.rows) != displayed + 1)
            or not contract.attrs.get("data-refresh-mode")
            or f"状态{source_status}" not in compact_text
            or f"活跃{counts['data-active-count']}" not in compact_text
            or f"归档{counts['data-archived-count']}" not in compact_text
            or "今日晋级核心" not in compact_text
            or "新增二连板候选" not in compact_text
        ):
            raise ReportValidationError(
                "invalid_emotion_leader",
                "情绪核心完整态必须包含可见状态、覆盖、刷新、计数与前 12 只明细",
                section="s3",
            )
        seen_codes: set[str] = set()
        for row in data_rows:
            code = row.attrs.get("data-code", "").upper()
            wave = row.attrs.get("data-wave-label", "")
            metric_status = row.attrs.get("data-metric-status", "")
            visible = re.sub(r"\s+", "", "".join(row.rendered_text))
            if (
                not EMOTION_LEADER_CODE_RE.fullmatch(code)
                or code in seen_codes
                or wave not in EMOTION_LEADER_WAVE_LABELS
                or metric_status not in {"ok", "source_failed", "suspended"}
                or code not in visible
                or f"[判断]{wave}" not in visible
            ):
                raise ReportValidationError(
                    "invalid_emotion_leader",
                    "情绪核心行必须带唯一代码、波段判断标签和指标状态",
                    section="s3",
                )
            seen_codes.add(code)

    def _validate_emotion_change_contract(self, report_date: date_type) -> None:
        contracts = self.structured_contracts["data-emotion-change"]
        if len(contracts) != 1:
            raise ReportValidationError(
                "invalid_emotion_change",
                "s3 必须且只能包含一份情绪变化五段卡",
                section="s3",
            )
        contract = contracts[0]
        attrs = contract.attrs
        visible = re.sub(r"\s+", "", "".join(contract.rendered_text))
        stage_labels = {
            "退潮加剧",
            "冰点",
            "冰点后首次修复",
            "修复延续",
            "高低切分化",
            "情绪加速",
            "数据不足",
        }
        signal_labels = {"增强", "中性", "减弱", "未计算"}
        required_titles = ("阶段结论", "止跌信号", "新周期确认", "代表个股", "数据状态")
        if (
            contract.section != "s3"
            or contract.tag != "div"
            or contract.default_hidden
            or attrs.get("data-as-of") != report_date.isoformat()
            or any(title not in visible for title in required_titles)
            or attrs.get("data-stage-label") not in stage_labels
            or attrs.get("data-stop-signal") not in signal_labels
            or attrs.get("data-new-cycle-signal") not in signal_labels
            or f"[判断]{attrs.get('data-stage-label', '')}" not in visible
            or "[事实]" not in visible
        ):
            raise ReportValidationError(
                "invalid_emotion_change",
                "情绪变化卡必须在 s3 默认展示五段，并严格区分事实与判断",
                section="s3",
            )
        source_status = attrs.get("data-source-status")
        if contract.value == "missing-data":
            if (
                source_status != "source_failed"
                or attrs.get("data-stage-label") != "数据不足"
                or attrs.get("data-stop-signal") != "未计算"
                or attrs.get("data-new-cycle-signal") != "未计算"
                or "缺失不补0" not in visible
            ):
                raise ReportValidationError(
                    "invalid_emotion_change",
                    "情绪变化缺失态必须显示数据不足/未计算且不得补零",
                    section="s3",
                )
            return
        previous_date = attrs.get("data-prev-date", "")
        counts = {
            key: _bounded_int_attr(attrs, key, minimum=0, maximum=100_000)
            for key in (
                "data-repair-count",
                "data-continued-negative-count",
                "data-positive-to-negative-count",
            )
        }
        board_sample = attrs.get("data-board-sample-count")
        source_errors = attrs.get("data-source-error-count")
        if (
            contract.value != "v1"
            or source_status not in {"complete", "partial"}
            or not _valid_date(previous_date)
            or previous_date >= report_date.isoformat()
            or any(value is None for value in counts.values())
            or (board_sample != "unavailable" and _nonnegative_int(board_sample) is None)
            or (source_errors != "unavailable" and _nonnegative_int(source_errors) is None)
            or (source_status == "partial" and "情绪变化五段卡" not in "".join(self.section_text["ops"]))
        ):
            raise ReportValidationError(
                "invalid_emotion_change",
                "情绪变化完整态必须保留严格 T-1、三类信号计数、断板样本与 partial 缺口",
                section="s3",
            )
        allowed_transitions = {"repaired", "continued_negative", "positive_to_negative"}
        allowed_board = {"weak-to-strong", "still-weak"}
        for row in contract.rows:
            code = row.attrs.get("data-code", "").upper()
            if not code:
                # 表头也会被 HTML 解析器记录为 tr；仅校验带股票身份的数据行。
                continue
            transition = row.attrs.get("data-transition-kind")
            board_kind = row.attrs.get("data-board-transition")
            row_visible = re.sub(r"\s+", "", "".join(row.rendered_text))
            if (
                not re.fullmatch(r"\d{6}(?:\.(?:SH|SZ|BJ))?", code)
                or code not in row_visible
                or (transition is not None and transition not in allowed_transitions)
                or (board_kind is not None and board_kind not in allowed_board)
                or (transition is None and board_kind is None)
            ):
                raise ReportValidationError(
                    "invalid_emotion_change",
                    "情绪变化代表股必须保留代码与受控的 T-1→T/断板反馈类型",
                    section="s3",
                )

    def _validate_emotion_height_chart_contract(
        self, report_date: date_type
    ) -> None:
        contracts = self.structured_contracts["data-emotion-height-chart"]
        if len(contracts) != 1:
            raise ReportValidationError(
                "invalid_emotion_height_chart",
                "s3 必须且只能包含一份最近连板高度趋势图状态",
                section="s3",
            )
        contract = contracts[0]
        compact_text = re.sub(r"\s+", "", "".join(contract.rendered_text)).rstrip(
            "。.;；"
        )
        if contract.section != "s3" or contract.default_hidden:
            raise ReportValidationError(
                "invalid_emotion_height_chart",
                "连板高度趋势图必须默认可见且只能位于 s3",
                section="s3",
            )
        if contract.value == "missing-data":
            if (
                contract.tag != "p"
                or contract.attrs.get("data-as-of") != report_date.isoformat()
                or contract.attrs.get("data-source-status")
                != "insufficient-history"
                or compact_text != EMOTION_HEIGHT_CHART_MISSING_TEXT
            ):
                raise ReportValidationError(
                    "invalid_emotion_height_chart",
                    "连板高度历史不足态必须显式说明少于 2 个有效交易日",
                    section="s3",
                )
            return

        point_count = _bounded_int_attr(
            contract.attrs,
            "data-point-count",
            minimum=EMOTION_HEIGHT_CHART_MIN_POINTS,
            maximum=EMOTION_HEIGHT_CHART_MAX_SAMPLES,
        )
        sample_count = _bounded_int_attr(
            contract.attrs,
            "data-sample-count",
            minimum=EMOTION_HEIGHT_CHART_MIN_POINTS,
            maximum=EMOTION_HEIGHT_CHART_MAX_SAMPLES,
        )
        lookback = _bounded_int_attr(
            contract.attrs,
            "data-lookback-open-days",
            minimum=EMOTION_HEIGHT_CHART_MAX_SAMPLES,
            maximum=EMOTION_HEIGHT_CHART_MAX_SAMPLES,
        )
        start_date = contract.attrs.get("data-start-date", "")
        end_date = contract.attrs.get("data-end-date", "")
        as_of = contract.attrs.get("data-as-of", "")
        source_status = contract.attrs.get("data-source-status", "")
        if (
            contract.value != "v1"
            or contract.tag != "figure"
            or source_status not in {"complete", "partial"}
            or contract.attrs.get("data-source")
            not in {"emotion-leader:daily-json-archive", "emotion-leader:validated-limit-history"}
            or contract.attrs.get("data-reviewed-through")
            != report_date.isoformat()
            or point_count is None
            or sample_count is None
            or point_count > sample_count
            or lookback != EMOTION_HEIGHT_CHART_MAX_SAMPLES
            or len(contract.rows) != sample_count + 1
            or not _valid_date(start_date)
            or not _valid_date(end_date)
            or not _valid_date(as_of)
            or not start_date < end_date <= report_date.isoformat()
            or not start_date <= as_of <= end_date
            or "[事实]" not in compact_text
            or "非ST" not in compact_text
            or "最高连板" not in compact_text
            or "缺失数据不按0补齐" not in compact_text
        ):
            raise ReportValidationError(
                "invalid_emotion_height_chart",
                "完整连板高度趋势图必须可见、含 2-20 个有效点及缺失语义",
                section="s3",
            )

        seen_dates: list[str] = []
        valid_dates: list[str] = []
        missing_count = 0
        for row in contract.rows[1:]:
            source_date = row.attrs.get("data-source-date", "")
            row_status = row.attrs.get("data-point-status", "")
            visible = re.sub(r"\s+", "", "".join(row.rendered_text))
            height = _bounded_int_attr(
                row.attrs, "data-height", minimum=0, maximum=100
            )
            if (
                not _valid_date(source_date)
                or source_date in seen_dates
                or source_date not in visible
                or row_status not in {"ok", "missing"}
            ):
                raise ReportValidationError(
                    "invalid_emotion_height_chart",
                    "连板高度明细必须按唯一交易日标记 ok/missing",
                    section="s3",
                )
            if row_status == "ok":
                if height is None or f"{height}板" not in visible:
                    raise ReportValidationError(
                        "invalid_emotion_height_chart",
                        "有效连板高度必须是 0-100 的可见板数",
                        section="s3",
                    )
                valid_dates.append(source_date)
            else:
                if row.attrs.get("data-height", "") or "—（缺失）" not in visible:
                    raise ReportValidationError(
                        "invalid_emotion_height_chart",
                        "缺失日期必须保留空高度和可见缺失标记",
                        section="s3",
                    )
                missing_count += 1
            seen_dates.append(source_date)
        if (
            seen_dates != sorted(seen_dates)
            or seen_dates[0] != start_date
            or seen_dates[-1] != end_date
            or len(valid_dates) != point_count
            or valid_dates[-1] != as_of
            or (source_status == "complete" and missing_count)
            or (source_status == "partial" and not missing_count and end_date == report_date.isoformat())
        ):
            raise ReportValidationError(
                "invalid_emotion_height_chart",
                "连板高度日期、点数、截至日与 complete/partial 状态必须一致",
                section="s3",
            )

    def _validate_shock_feedback_contract(self, report_date: date_type) -> None:
        contracts = self.structured_contracts["data-shock-feedback"]
        if len(contracts) != 1:
            raise ReportValidationError(
                "invalid_shock_feedback",
                "s3 必须且只能包含一份异动监管反馈模块",
                section="s3",
            )
        contract = contracts[0]
        compact_text = re.sub(r"\s+", "", "".join(contract.rendered_text)).rstrip(
            "。.;；"
        )
        if (
            contract.section != "s3"
            or contract.attrs.get("data-as-of") != report_date.isoformat()
            or not contract.default_hidden
        ):
            raise ReportValidationError(
                "invalid_shock_feedback",
                "异动监管反馈必须位于 s3 折叠证据层且与报告日同日",
                section="s3",
            )
        source_status = contract.attrs.get("data-source-status", "")
        ops_text = "".join(self.section_text["ops"])
        if contract.value == "missing-data":
            if (
                contract.tag != "p"
                or source_status not in {"partial", "source_failed"}
                or compact_text != SHOCK_FEEDBACK_MISSING_TEXT
                or "异动监管反馈数据不完整" not in ops_text
            ):
                raise ReportValidationError(
                    "invalid_shock_feedback",
                    "异动监管反馈缺失态必须保留 partial/source_failed 与可见 ops 缺口",
                    section="s3",
                )
            return
        if contract.value == "none":
            if (
                contract.tag != "p"
                or source_status != "empty"
                or compact_text != SHOCK_FEEDBACK_NONE_TEXT
            ):
                raise ReportValidationError(
                    "invalid_shock_feedback",
                    "异动监管反馈空窗仅允许由 empty 状态给出",
                    section="s3",
                )
            return

        event_count = _bounded_int_attr(
            contract.attrs, "data-event-count", minimum=1, maximum=10_000
        )
        displayed_count = _bounded_int_attr(
            contract.attrs, "data-displayed-count", minimum=1, maximum=10_000
        )
        lookback_start = contract.attrs.get("data-lookback-start", "")
        lookback_end = contract.attrs.get("data-lookback-end", "")
        required_headers = ("触发日", "代码", "T+1", "T+3", "T+5", "T+10")
        if (
            contract.value != "v1"
            or contract.tag != "table"
            or source_status not in {"ok", "partial"}
            or event_count is None
            or displayed_count is None
            or displayed_count > event_count
            or (source_status == "ok" and displayed_count != event_count)
            or not _valid_date(lookback_start)
            or not _valid_date(lookback_end)
            or not lookback_start <= lookback_end == report_date.isoformat()
            or len(contract.rows) != displayed_count + 1
            or any(header not in compact_text for header in required_headers)
            or f"事件{event_count}例" not in compact_text
            or f"可判{displayed_count}例" not in compact_text
            or (
                source_status == "partial"
                and "异动监管反馈数据不完整" not in ops_text
            )
        ):
            raise ReportValidationError(
                "invalid_shock_feedback",
                "异动监管反馈完整态必须保留窗口、总事件/可判数、T+1/T+3/T+5/T+10 与 partial 缺口",
                section="s3",
            )
        seen_events: set[tuple[str, str]] = set()
        for row in contract.rows[1:]:
            code = row.attrs.get("data-code", "").upper()
            trigger_date = row.attrs.get("data-trigger-date", "")
            visible = re.sub(r"\s+", "", "".join(row.rendered_text))
            identity = (code, trigger_date)
            if (
                not FEEDBACK_CODE_RE.fullmatch(code)
                or not _valid_date(trigger_date)
                or not lookback_start <= trigger_date <= lookback_end
                or identity in seen_events
                or code not in visible
                or trigger_date not in visible
            ):
                raise ReportValidationError(
                    "invalid_shock_feedback",
                    "异动监管反馈明细必须使用唯一的代码+触发日并保留可见身份",
                    section="s3",
                )
            seen_events.add(identity)

    def _validate_board_break_feedback_contract(self, report_date: date_type) -> None:
        contracts = self.structured_contracts["data-board-break-feedback"]
        if len(contracts) != 1:
            raise ReportValidationError(
                "invalid_board_break_feedback",
                "s3 必须且只能包含一份断板股次日反馈模块",
                section="s3",
            )
        contract = contracts[0]
        compact_text = re.sub(r"\s+", "", "".join(contract.rendered_text)).rstrip(
            "。.;；"
        )
        if (
            contract.section != "s3"
            or contract.attrs.get("data-as-of") != report_date.isoformat()
            or not contract.default_hidden
        ):
            raise ReportValidationError(
                "invalid_board_break_feedback",
                "断板股次日反馈必须位于 s3 折叠证据层且与报告日同日",
                section="s3",
            )
        source_status = contract.attrs.get("data-source-status", "")
        ops_text = "".join(self.section_text["ops"])
        if contract.value == "missing-data":
            if (
                contract.tag != "p"
                or source_status not in {"partial", "source_failed"}
                or compact_text != BOARD_BREAK_FEEDBACK_MISSING_TEXT
                or "断板股次日反馈数据不完整" not in ops_text
            ):
                raise ReportValidationError(
                    "invalid_board_break_feedback",
                    "断板反馈缺失态必须保留 partial/source_failed 与可见 ops 缺口",
                    section="s3",
                )
            return

        connected_date = contract.attrs.get("data-connected-date", "")
        break_date = contract.attrs.get("data-break-date", "")
        outcome_date = contract.attrs.get("data-outcome-date", "")
        timeline_valid = (
            _valid_date(connected_date)
            and _valid_date(break_date)
            and _valid_date(outcome_date)
            and connected_date < break_date < outcome_date == report_date.isoformat()
        )
        if contract.value == "none":
            empty_reason = contract.attrs.get("data-empty-reason", "")
            sample_count = _bounded_int_attr(
                contract.attrs, "data-sample-count", minimum=0, maximum=0
            )
            if (
                contract.tag != "p"
                or source_status != "ok"
                or compact_text != BOARD_BREAK_FEEDBACK_NONE_TEXT
                or empty_reason not in {"no_connected_candidates", "no_board_breaks"}
                or sample_count != 0
                or not timeline_valid
            ):
                raise ReportValidationError(
                    "invalid_board_break_feedback",
                    "断板反馈无样本仅允许由 ok 状态和完整 T-2/T-1/T 时间轴给出",
                    section="s3",
                )
            return

        connected_count = _bounded_int_attr(
            contract.attrs, "data-connected-count", minimum=1, maximum=10_000
        )
        candidate_count = _bounded_int_attr(
            contract.attrs, "data-break-candidate-count", minimum=1, maximum=10_000
        )
        break_count = _bounded_int_attr(
            contract.attrs, "data-break-count", minimum=1, maximum=10_000
        )
        sample_count = _bounded_int_attr(
            contract.attrs, "data-sample-count", minimum=1, maximum=10_000
        )
        coverage_pct = _finite_float(
            contract.attrs.get("data-feedback-coverage-pct")
        )
        expected_coverage_pct = (
            round(sample_count / break_count * 100, 1)
            if sample_count is not None and break_count
            else None
        )
        required_headers = ("代码", "连板", "断板日涨幅", "反馈开盘", "反馈收盘", "结果")
        if (
            contract.value != "v1"
            or contract.tag != "table"
            or source_status not in {"ok", "partial"}
            or not timeline_valid
            or None in {connected_count, candidate_count, break_count, sample_count}
            or not sample_count <= break_count <= candidate_count <= connected_count
            or coverage_pct is None
            or not 0 <= coverage_pct <= 100
            or coverage_pct != expected_coverage_pct
            or len(contract.rows) != sample_count + 1
            or any(header not in compact_text for header in required_headers)
            or f"断板{break_count}只" not in compact_text
            or f"反馈样本{sample_count}只" not in compact_text
            or f"覆盖{coverage_pct:.1f}%" not in compact_text
            or (
                source_status == "partial"
                and "断板股次日反馈数据不完整" not in ops_text
            )
        ):
            raise ReportValidationError(
                "invalid_board_break_feedback",
                "断板反馈完整态必须保留 T-2/T-1/T、覆盖率、样本数与 partial 缺口",
                section="s3",
            )
        seen_codes: set[str] = set()
        for row in contract.rows[1:]:
            code = row.attrs.get("data-code", "").upper()
            height = _bounded_int_attr(
                row.attrs, "data-previous-height", minimum=2, maximum=100
            )
            outcome = row.attrs.get("data-outcome", "").strip()
            numeric_values = (
                _finite_float(row.attrs.get("data-break-change-pct")),
                _finite_float(row.attrs.get("data-feedback-open-pct")),
                _finite_float(row.attrs.get("data-feedback-close-pct")),
            )
            visible = re.sub(r"\s+", "", "".join(row.rendered_text))
            if (
                not FEEDBACK_CODE_RE.fullmatch(code)
                or code in seen_codes
                or height is None
                or not outcome
                or any(value is None for value in numeric_values)
                or code not in visible
                or outcome not in visible
            ):
                raise ReportValidationError(
                    "invalid_board_break_feedback",
                    "断板反馈明细必须带唯一代码、前高、断板/开收盘反馈与结果",
                    section="s3",
                )
            seen_codes.add(code)

    def _validate_board_break_ranking_contract(self, report_date: date_type) -> None:
        contracts = self.structured_contracts["data-board-break-ranking"]
        def fail(message: str) -> None:
            raise ReportValidationError("invalid_board_break_ranking", message, section="s3")
        if len(contracts) != 1:
            fail("s3 必须且只能包含一份独立断板反包候选排名")
        contract = contracts[0]
        attrs = contract.attrs
        visible = re.sub(r"\s+", "", "".join(contract.rendered_text))
        status = attrs.get("data-source-status")
        if (contract.section != "s3" or not contract.default_hidden
                or attrs.get("data-as-of") != report_date.isoformat()
                or attrs.get("data-source") != "board-break" or "断板反包" not in visible):
            fail("断板反包排名必须同日、位于 s3 折叠证据并保留可见内容")
        if status in {"partial", "source_failed"} and _BOARD_BREAK_GAP not in "".join(self.section_text["ops"]):
            fail("断板反包排名不完整必须登记 ops")
        if contract.value == "missing-data":
            if (contract.tag != "p" or status != "source_failed"
                    or attrs.get("data-candidate-count") != "unavailable"
                    or visible != f"[事实]{_BOARD_BREAK_GAP}，本日无法判定。"):
                fail("断板反包失败不能伪装成零候选")
            return
        if (not _valid_date(attrs.get("data-prev-date", ""))
                or attrs["data-prev-date"] >= report_date.isoformat()
                or not re.fullmatch(r"[0-9a-f]{64}", attrs.get("data-source-sha256", ""))):
            fail("断板反包排名缺少合法日期或来源摘要")
        count = _nonnegative_int(attrs.get("data-candidate-count"))
        if contract.value == "none":
            if (contract.tag != "p" or status != "ok" or count != 0
                    or visible != "[事实]本日无断板反包候选，核心来源完整。"):
                fail("断板反包空榜必须来自健康空候选")
            return
        if (contract.value != "v1" or contract.tag != "table" or status not in {"ok", "partial"}
                or not count or len(contract.rows) != count + 1
                or any(header not in visible for header in (_BOARD_BREAK_PK_HEADERS if attrs.get("data-ranking-mode") == "pk_only" else _BOARD_BREAK_HEADERS))):
            fail("断板反包排名候选数量、状态或表头异常")
        try:
            rows = []
            for item in contract.rows[1:]:
                row = _board_break_row([item.attrs.get(f"data-{key}", "") for key in _BOARD_BREAK_FIELDS],
                                       item.attrs.get("data-branch", "连续板断板"))
                if (attrs.get("data-ranking-mode") == "pk_only") != (row["score_rank"] is None):
                    raise ValueError("HTML排名口径与分数格式不一致")
                expected = re.sub(r"\s+", "", "".join(_board_break_visible_cells(row, attrs.get("data-pk-status", ""))))
                actual = re.sub(r"\s+", "", "".join(item.rendered_text))
                if actual != expected:
                    raise ValueError("可见排名与逐行元数据不一致")
                rows.append(row)
            counters = [_nonnegative_int(attrs.get(f"data-pk-{key}")) for key in ("attempted", "total", "invalid")]
            _check_board_break_rows(rows, attrs.get("data-pk-status", ""), *counters,
                                   [c for c in attrs.get("data-pk-excluded", "").split(",") if c])
        except ValueError as exc:
            fail(str(exc))

    def _validate_style_board_break_feedback_contract(
        self,
        report_date: date_type,
    ) -> None:
        """校验 s4 赚钱效应摘要与 s3 逐股断板反馈同源、同值。"""
        contracts = self.structured_contracts["data-style-board-break-feedback"]
        if len(contracts) != 1:
            raise ReportValidationError(
                "invalid_style_board_break_feedback",
                "s4 必须且只能包含一份断板股次日赚钱效应摘要",
                section="s4",
            )
        contract = contracts[0]
        compact_text = re.sub(r"\s+", "", "".join(contract.rendered_text)).rstrip(
            "。.;；"
        )
        source_contracts = self.structured_contracts["data-board-break-feedback"]
        if len(source_contracts) != 1:
            raise ReportValidationError(
                "invalid_style_board_break_feedback",
                "s4 断板赚钱效应缺少唯一的 s3 同源反馈",
                section="s4",
            )
        source = source_contracts[0]
        source_status = contract.attrs.get("data-source-status", "")
        if (
            contract.section != "s4"
            or contract.tag != "p"
            or contract.attrs.get("data-as-of") != report_date.isoformat()
            or contract.default_hidden
            or "[事实]" not in compact_text
            or "断板股次日赚钱效应" not in compact_text
            or contract.value != source.value
            or source_status != source.attrs.get("data-source-status", "")
        ):
            raise ReportValidationError(
                "invalid_style_board_break_feedback",
                "s4 断板赚钱效应必须默认可见、标注事实并与 s3 状态一致",
                section="s4",
            )

        if contract.value == "missing-data":
            if (
                source_status not in {"partial", "source_failed"}
                or compact_text != STYLE_BOARD_BREAK_FEEDBACK_MISSING_TEXT
            ):
                raise ReportValidationError(
                    "invalid_style_board_break_feedback",
                    "断板赚钱效应缺失态必须保留 partial/source_failed，不能写成 0",
                    section="s4",
                )
            return

        sample_count = _bounded_int_attr(
            contract.attrs,
            "data-sample-count",
            minimum=0,
            maximum=10_000,
        )
        source_sample_count = _bounded_int_attr(
            source.attrs,
            "data-sample-count",
            minimum=0,
            maximum=10_000,
        )
        if contract.value == "none":
            if (
                source_status != "ok"
                or sample_count != 0
                or source_sample_count != 0
                or compact_text != STYLE_BOARD_BREAK_FEEDBACK_NONE_TEXT
            ):
                raise ReportValidationError(
                    "invalid_style_board_break_feedback",
                    "断板赚钱效应无样本态必须与 s3 完整空样本一致",
                    section="s4",
                )
            return

        if (
            contract.value != "v1"
            or source.value != "v1"
            or source_status not in {"ok", "partial"}
            or sample_count is None
            or sample_count <= 0
            or sample_count != source_sample_count
        ):
            raise ReportValidationError(
                "invalid_style_board_break_feedback",
                "断板赚钱效应完整态必须与 s3 的有效样本状态和样本数一致",
                section="s4",
            )

        coverage = _finite_float(
            contract.attrs.get("data-feedback-coverage-pct")
        )
        source_coverage = _finite_float(
            source.attrs.get("data-feedback-coverage-pct")
        )
        rows = source.rows[1:]
        open_values = [
            _finite_float(row.attrs.get("data-feedback-open-pct")) for row in rows
        ]
        close_values = [
            _finite_float(row.attrs.get("data-feedback-close-pct")) for row in rows
        ]
        if any(value is None for value in (*open_values, *close_values)):
            raise ReportValidationError(
                "invalid_style_board_break_feedback",
                "s3 断板反馈缺少可用于 s4 聚合的开收盘数值",
                section="s4",
            )
        open_numbers = [float(value) for value in open_values if value is not None]
        close_numbers = [float(value) for value in close_values if value is not None]
        expected = {
            "data-open-mean-pct": round(sum(open_numbers) / sample_count, 2),
            "data-open-median-pct": round(float(median(open_numbers)), 2),
            "data-open-up-rate": round(
                sum(value > 0 for value in open_numbers) / sample_count, 3
            ),
            "data-close-mean-pct": round(sum(close_numbers) / sample_count, 2),
            "data-close-median-pct": round(float(median(close_numbers)), 2),
            "data-close-up-rate": round(
                sum(value > 0 for value in close_numbers) / sample_count, 3
            ),
        }
        actual = {
            key: _finite_float(contract.attrs.get(key)) for key in expected
        }
        outcomes = [row.attrs.get("data-outcome", "").strip() for row in rows]
        relimit_uncertain = any("涨停状态未核验" in value for value in outcomes)
        limit_down_uncertain = any("跌停状态未核验" in value for value in outcomes)
        relimit_count = (
            None
            if relimit_uncertain
            else _bounded_int_attr(
                contract.attrs,
                "data-relimit-count",
                minimum=0,
                maximum=sample_count,
            )
        )
        limit_down_count = (
            None
            if limit_down_uncertain
            else _bounded_int_attr(
                contract.attrs,
                "data-limit-down-count",
                minimum=0,
                maximum=sample_count,
            )
        )
        expected_relimit_count = sum(value.startswith("再涨停") for value in outcomes)
        expected_limit_down_count = sum(value.startswith("跌停") for value in outcomes)
        result_counts_valid = (
            (
                contract.attrs.get("data-relimit-count") == "unavailable"
                if relimit_uncertain
                else relimit_count == expected_relimit_count
            )
            and (
                contract.attrs.get("data-limit-down-count") == "unavailable"
                if limit_down_uncertain
                else limit_down_count == expected_limit_down_count
            )
        )
        source_break_count = _bounded_int_attr(
            source.attrs, "data-break-count", minimum=sample_count, maximum=10_000
        )
        visible_terms = (
            f"反馈样本{sample_count}/{source_break_count}只",
            f"覆盖{coverage:.1f}%" if coverage is not None else "",
            f"开盘均值{actual['data-open-mean-pct']:+.2f}%"
            if actual["data-open-mean-pct"] is not None else "",
            f"中位{actual['data-open-median-pct']:+.2f}%"
            if actual["data-open-median-pct"] is not None else "",
            f"高开率{actual['data-open-up-rate']:.1%}"
            if actual["data-open-up-rate"] is not None else "",
            f"收盘均值{actual['data-close-mean-pct']:+.2f}%"
            if actual["data-close-mean-pct"] is not None else "",
            f"中位{actual['data-close-median-pct']:+.2f}%"
            if actual["data-close-median-pct"] is not None else "",
            f"收涨率{actual['data-close-up-rate']:.1%}"
            if actual["data-close-up-rate"] is not None else "",
            "再涨停未计算" if relimit_uncertain else f"再涨停{relimit_count}只",
            "跌停未计算" if limit_down_uncertain else f"跌停{limit_down_count}只",
        )
        if (
            coverage is None
            or source_coverage is None
            or not math.isclose(coverage, source_coverage, abs_tol=0.05)
            or any(
                actual[key] is None
                or not math.isclose(actual[key], expected_value, abs_tol=0.005)
                for key, expected_value in expected.items()
            )
            or not result_counts_valid
            or source_break_count is None
            or any(term not in compact_text for term in visible_terms)
        ):
            raise ReportValidationError(
                "invalid_style_board_break_feedback",
                "s4 断板赚钱效应必须与 s3 逐股开收盘、涨停和跌停结果对账",
                section="s4",
            )

    def _validate_style_market_effect_contract(
        self,
        report_date: date_type,
    ) -> None:
        """校验④固定板型/北交所模块及严重异动已实现反馈摘要。"""

        contracts = self.structured_contracts["data-style-market-effect"]
        if len(contracts) != 1:
            raise ReportValidationError(
                "invalid_style_market_effect",
                "s4 必须且只能包含一份涨停宽度、连板延续与北交所模块",
                section="s4",
            )
        contract = contracts[0]
        compact_text = re.sub(r"\s+", "", "".join(contract.rendered_text)).rstrip(
            "。.;；"
        )
        reviewed_through = contract.attrs.get("data-reviewed-through", "")
        source_status = contract.attrs.get("data-source-status", "")
        ops_text = "".join(self.section_text["ops"])
        if (
            contract.section != "s4"
            or contract.tag != "div"
            or contract.default_hidden
            or reviewed_through != report_date.isoformat()
        ):
            raise ReportValidationError(
                "invalid_style_market_effect",
                "板型与北交所模块必须位于 s4、默认可见且复核到报告日",
                section="s4",
            )
        if contract.value == "missing-data":
            if (
                source_status not in {"partial", "source_failed"}
                or contract.attrs.get("data-as-of") != report_date.isoformat()
                or STYLE_MARKET_EFFECT_MISSING_TEXT not in compact_text
                or "涨停宽度、连板延续与北交所数据不完整" not in ops_text
            ):
                raise ReportValidationError(
                    "invalid_style_market_effect",
                    "板型缺失态必须保留真实状态和可见 ops 缺口，不能补 0",
                    section="s4",
                )
        else:
            as_of = contract.attrs.get("data-as-of", "")
            totals = {
                "count": _bounded_int_attr(
                    contract.attrs, "data-limit-up-count", minimum=0, maximum=10_000
                ),
                "first": _bounded_int_attr(
                    contract.attrs, "data-first-board-count", minimum=0, maximum=10_000
                ),
                "continuation": _bounded_int_attr(
                    contract.attrs,
                    "data-consecutive-board-count",
                    minimum=0,
                    maximum=10_000,
                ),
                "max_height": _bounded_int_attr(
                    contract.attrs, "data-highest-board", minimum=0, maximum=100
                ),
            }
            boards: dict[int, dict[str, int | None]] = {}
            for width in STYLE_BOARD_WIDTHS:
                boards[width] = {
                    key: _bounded_int_attr(
                        contract.attrs,
                        f'data-board-{width}-{key.replace("_", "-")}',
                        minimum=0,
                        maximum=100 if key == "max_height" else 10_000,
                    )
                    for key in ("count", "first", "continuation", "max_height")
                }
            if (
                contract.value != "v1"
                or source_status not in {"complete", "latest_available", "partial"}
                or not _valid_date(as_of)
                or as_of > report_date.isoformat()
                or (source_status == "complete" and as_of != report_date.isoformat())
                or (source_status == "latest_available" and as_of >= report_date.isoformat())
                or any(value is None for value in totals.values())
                or any(
                    value is None
                    for item in boards.values()
                    for value in item.values()
                )
            ):
                raise ReportValidationError(
                    "invalid_style_market_effect",
                    "板型完整态必须保留同日/最新可用来源、总量和 10/20/30cm 分项",
                    section="s4",
                )
            assert all(value is not None for value in totals.values())
            if (
                totals["first"] + totals["continuation"] != totals["count"]
                or sum(int(boards[width]["count"]) for width in STYLE_BOARD_WIDTHS)
                != totals["count"]
                or sum(int(boards[width]["first"]) for width in STYLE_BOARD_WIDTHS)
                != totals["first"]
                or sum(
                    int(boards[width]["continuation"])
                    for width in STYLE_BOARD_WIDTHS
                )
                != totals["continuation"]
                or max(
                    int(boards[width]["max_height"])
                    for width in STYLE_BOARD_WIDTHS
                )
                != totals["max_height"]
                or any(
                    int(item["first"]) + int(item["continuation"])
                    != int(item["count"])
                    for item in boards.values()
                )
            ):
                raise ReportValidationError(
                    "invalid_style_market_effect",
                    "涨停总量、首板/连板与 10/20/30cm 分项无法对账",
                    section="s4",
                )

            bse = {
                "count": _bounded_int_attr(
                    contract.attrs, "data-bse-count", minimum=0, maximum=10_000
                ),
                "first": _bounded_int_attr(
                    contract.attrs, "data-bse-first", minimum=0, maximum=10_000
                ),
                "continuation": _bounded_int_attr(
                    contract.attrs,
                    "data-bse-continuation",
                    minimum=0,
                    maximum=10_000,
                ),
                "max_height": _bounded_int_attr(
                    contract.attrs, "data-bse-max-height", minimum=0, maximum=100
                ),
            }
            displayed_count = _bounded_int_attr(
                contract.attrs,
                "data-bse-displayed-count",
                minimum=0,
                maximum=STYLE_MARKET_EFFECT_MAX_BSE_DISPLAY,
            )
            codes = [
                value
                for value in contract.attrs.get("data-bse-codes", "").split(",")
                if value
            ]
            names = [
                value
                for value in contract.attrs.get("data-bse-names", "").split("|")
                if value
            ]
            if (
                any(value is None for value in bse.values())
                or any(int(bse[key]) != int(boards[30][key]) for key in bse)
                or displayed_count is None
                or displayed_count != len(codes)
                or displayed_count != len(names)
                or displayed_count != min(int(bse["count"]), STYLE_MARKET_EFFECT_MAX_BSE_DISPLAY)
                or len(codes) != len(set(codes))
                or any(not code.endswith(".BJ") or not EMOTION_LEADER_CODE_RE.fullmatch(code) for code in codes)
                or any(not name or name not in compact_text for name in names)
            ):
                raise ReportValidationError(
                    "invalid_style_market_effect",
                    "北交所必须与 30cm 分项同值，并保留可见代表身份",
                    section="s4",
                )

            history_samples = _bounded_int_attr(
                contract.attrs,
                "data-history-samples",
                minimum=1,
                maximum=STYLE_MARKET_EFFECT_MAX_SAMPLES,
            )
            history_dates = contract.attrs.get("data-history-dates", "").split(",")
            total_series = contract.attrs.get("data-limit-up-series", "").split(",")
            first_series = contract.attrs.get("data-first-board-series", "").split(",")
            continuation_series = contract.attrs.get(
                "data-consecutive-board-series", ""
            ).split(",")
            board_series = {
                width: contract.attrs.get(
                    f"data-board-{width}-series", ""
                ).split(",")
                for width in STYLE_BOARD_WIDTHS
            }
            bse_series = contract.attrs.get("data-bse-series", "").split(",")
            if (
                history_samples is None
                or len(history_dates) != history_samples
                or len(total_series) != history_samples
                or len(first_series) != history_samples
                or len(continuation_series) != history_samples
                or any(
                    len(board_series[width]) != history_samples
                    for width in STYLE_BOARD_WIDTHS
                )
                or len(bse_series) != history_samples
                or history_dates != sorted(set(history_dates))
                or history_dates[-1] != as_of
                or any(not _valid_date(value) for value in history_dates)
                or any(
                    not re.fullmatch(r"(?:0|[1-9]\d{0,5})", value)
                    for value in (
                        *total_series,
                        *first_series,
                        *continuation_series,
                        *(value for width in STYLE_BOARD_WIDTHS for value in board_series[width]),
                        *bse_series,
                    )
                )
                or any(
                    int(first_value) + int(continuation_value) != int(total_value)
                    for total_value, first_value, continuation_value in zip(
                        total_series, first_series, continuation_series
                    )
                )
                or any(
                    sum(int(board_series[width][index]) for width in STYLE_BOARD_WIDTHS)
                    != int(total_series[index])
                    or int(board_series[30][index]) != int(bse_series[index])
                    for index in range(history_samples)
                )
                or int(total_series[-1]) != totals["count"]
                or int(first_series[-1]) != totals["first"]
                or int(continuation_series[-1]) != totals["continuation"]
                or any(
                    int(board_series[width][-1]) != boards[width]["count"]
                    for width in STYLE_BOARD_WIDTHS
                )
                or int(bse_series[-1]) != bse["count"]
            ):
                raise ReportValidationError(
                    "invalid_style_market_effect",
                    "最近盘后样本日期、首板/连板、10/20/30cm 与北交所序列必须同长、闭合且落到 as-of",
                    section="s4",
                )

            visible_terms = [
                "[事实]涨停宽度与连板延续",
                f"非ST涨停{totals['count']}只",
                f"首板{totals['first']}只、连板{totals['continuation']}只",
                f"最高{totals['max_height']}板",
                "[事实]北交所/30cm",
                "总涨停/首板/连板/10cm/20cm/30cm",
            ]
            visible_terms.extend(
                f"{width}cm{boards[width]['count']}只（首板{boards[width]['first']}/连板{boards[width]['continuation']}，最高{boards[width]['max_height']}板）"
                for width in STYLE_BOARD_WIDTHS
            )
            if any(term not in compact_text for term in visible_terms):
                raise ReportValidationError(
                    "invalid_style_market_effect",
                    "板型模块必须把总宽度、首板/连板与 10/20/30cm 分项默认可见",
                    section="s4",
                )

        shock_contracts = self.structured_contracts["data-style-shock-feedback"]
        if len(shock_contracts) != 1:
            raise ReportValidationError(
                "invalid_style_shock_feedback",
                "s4 必须且只能包含一份严重异动已实现反馈摘要",
                section="s4",
            )
        shock = shock_contracts[0]
        shock_text = re.sub(r"\s+", "", "".join(shock.rendered_text)).rstrip(
            "。.;；"
        )
        shock_status = shock.attrs.get("data-source-status", "")
        source_contracts = self.structured_contracts["data-shock-feedback"]
        source = source_contracts[0]
        if (
            shock.section != "s4"
            or shock.tag != "p"
            or shock.default_hidden
            or shock.attrs.get("data-as-of") != _market_fact_date(
                report_date.isoformat(), getattr(self, "visual_context", None))
            or "[判断]" not in shock_text
        ):
            raise ReportValidationError(
                "invalid_style_shock_feedback",
                "严重异动反馈摘要必须位于 s4、默认可见并标注判断",
                section="s4",
            )
        if shock.value == "missing-data":
            if (
                shock_status not in {"partial", "source_failed"}
                or shock_text != STYLE_SHOCK_FEEDBACK_MISSING_TEXT
                or "严重异动反馈数据不完整" not in ops_text
            ):
                raise ReportValidationError(
                    "invalid_style_shock_feedback",
                    "严重异动反馈缺失态必须保留状态和 ops 缺口，不能补 0",
                    section="s4",
                )
            return
        if shock.value == "none":
            event_count = _bounded_int_attr(
                shock.attrs, "data-event-count", minimum=0, maximum=0
            )
            if (
                shock_status != "empty"
                or event_count != 0
                or shock_text != STYLE_SHOCK_FEEDBACK_NONE_TEXT
                or source.value != "none"
                or source.attrs.get("data-source-status") != "empty"
            ):
                raise ReportValidationError(
                    "invalid_style_shock_feedback",
                    "严重异动空窗必须与 s3 的真实 empty 状态一致",
                    section="s4",
                )
            return

        event_count = _bounded_int_attr(
            shock.attrs, "data-event-count", minimum=1, maximum=10_000
        )
        source_event_count = _bounded_int_attr(
            source.attrs, "data-event-count", minimum=1, maximum=10_000
        )
        if (
            shock.value != "v1"
            or shock_status not in {"ok", "partial"}
            or event_count is None
            or event_count != source_event_count
            or source.value != "v1"
            or shock_status != source.attrs.get("data-source-status")
            or f"严重异动已实现反馈（事件{event_count}例）" not in shock_text
        ):
            raise ReportValidationError(
                "invalid_style_shock_feedback",
                "严重异动摘要必须与 s3 的状态和事件数同源对账",
                section="s4",
            )
        for horizon in STYLE_SHOCK_HORIZONS:
            sample_count = _bounded_int_attr(
                shock.attrs,
                f"data-t{horizon}-sample-count",
                minimum=1,
                maximum=event_count,
            )
            positive_count = _bounded_int_attr(
                shock.attrs,
                f"data-t{horizon}-positive-count",
                minimum=0,
                maximum=event_count,
            )
            median_pct = _finite_float(
                shock.attrs.get(f"data-t{horizon}-median-pct")
            )
            positive_rate = _finite_float(
                shock.attrs.get(f"data-t{horizon}-positive-rate")
            )
            if (
                sample_count is None
                or positive_count is None
                or positive_count > sample_count
                or median_pct is None
                or positive_rate is None
                or not 0 <= positive_rate <= 1
                or not math.isclose(
                    positive_rate,
                    round(positive_count / sample_count, 3),
                    abs_tol=0.0005,
                )
                or f"T+{horizon}中位{median_pct:+.1f}%" not in shock_text
                or f"正收益{positive_count}/{sample_count}（{round(positive_count / sample_count * 100)}%）" not in shock_text
            ):
                raise ReportValidationError(
                    "invalid_style_shock_feedback",
                    "严重异动摘要的 T+1/T+3/T+5/T+10 样本、中位数与正收益率必须可见且可对账",
                    section="s4",
                )

    def _validate_style_low_price_effect_contract(
        self,
        report_date: date_type,
    ) -> None:
        """校验④同日低价股赚钱效应及价格分层。"""

        contracts = self.structured_contracts["data-style-low-price-effect"]
        if len(contracts) != 1:
            raise ReportValidationError(
                "invalid_style_low_price_effect",
                "s4 必须且只能包含一份低价股赚钱效应模块",
                section="s4",
            )
        contract = contracts[0]
        compact_text = re.sub(r"\s+", "", "".join(contract.rendered_text)).rstrip(
            "。.;；"
        )
        source_status = contract.attrs.get("data-source-status", "")
        ops_text = re.sub(r"\s+", "", "".join(self.section_text["ops"]))
        if (
            contract.section != "s4"
            or contract.tag != "div"
            or contract.default_hidden
            or not _valid_date(contract.attrs.get("data-as-of", ""))
            or contract.attrs.get("data-as-of", "") > report_date.isoformat()
            or (contract.attrs.get("data-as-of") != report_date.isoformat()
                and contract.attrs.get("data-review-calendar") != "closed")
            or contract.attrs.get("data-reviewed-through")
            != report_date.isoformat()
        ):
            raise ReportValidationError(
                "invalid_style_low_price_effect",
                "低价股赚钱效应必须位于 s4、默认可见且严格使用报告日事实",
                section="s4",
            )
        if contract.value == "missing-data":
            if (
                source_status not in {"partial", "source_failed"}
                or STYLE_LOW_PRICE_EFFECT_MISSING_TEXT not in compact_text
                or STYLE_LOW_PRICE_EFFECT_OPS_MARKER not in ops_text
            ):
                raise ReportValidationError(
                    "invalid_style_low_price_effect",
                    "低价股缺失态必须保留 partial/source_failed 与可见 ops 缺口，不能补 0",
                    section="s4",
                )
            return

        if (
            contract.value != "v1"
            or source_status not in {"complete", "partial"}
            or contract.attrs.get("data-definition-version") != "v1"
            or _finite_float(contract.attrs.get("data-low-price-max-yuan"))
            != 10.0
            or _finite_float(
                contract.attrs.get("data-very-low-price-max-yuan")
            )
            != 5.0
        ):
            raise ReportValidationError(
                "invalid_style_low_price_effect",
                "低价股完整态必须保留 v1 口径、同日状态与 5/10 元分档",
                section="s4",
            )

        def parse_bucket(prefix: str) -> dict[str, int | float | None] | None:
            sample_count = _bounded_int_attr(
                contract.attrs,
                f"data-{prefix}-sample-count",
                minimum=1,
                maximum=10_000,
            )
            advance_count = _bounded_int_attr(
                contract.attrs,
                f"data-{prefix}-advance-count",
                minimum=0,
                maximum=10_000,
            )
            strong_gain_count = _bounded_int_attr(
                contract.attrs,
                f"data-{prefix}-strong-gain-count",
                minimum=0,
                maximum=10_000,
            )
            strong_loss_count = _bounded_int_attr(
                contract.attrs,
                f"data-{prefix}-strong-loss-count",
                minimum=0,
                maximum=10_000,
            )
            advance_rate = _finite_float(
                contract.attrs.get(f"data-{prefix}-advance-rate")
            )
            strong_gain_rate = _finite_float(
                contract.attrs.get(f"data-{prefix}-strong-gain-rate")
            )
            strong_loss_rate = _finite_float(
                contract.attrs.get(f"data-{prefix}-strong-loss-rate")
            )
            median_pct = _finite_float(
                contract.attrs.get(f"data-{prefix}-median-pct")
            )
            mean_pct = _finite_float(
                contract.attrs.get(f"data-{prefix}-mean-pct")
            )
            if (
                sample_count is None
                or advance_count is None
                or strong_gain_count is None
                or strong_loss_count is None
                or advance_count > sample_count
                or strong_gain_count > sample_count
                or strong_loss_count > sample_count
                or strong_gain_count + strong_loss_count > sample_count
                or median_pct is None
                or mean_pct is None
                or not -100 <= median_pct <= 1_000
                or not -100 <= mean_pct <= 1_000
            ):
                return None
            rate_pairs = (
                (advance_rate, advance_count),
                (strong_gain_rate, strong_gain_count),
                (strong_loss_rate, strong_loss_count),
            )
            if any(
                rate is None
                or not 0 <= rate <= 1
                or not math.isclose(
                    rate,
                    round(count / sample_count, 4),
                    abs_tol=0.00005,
                )
                for rate, count in rate_pairs
            ):
                return None

            parsed: dict[str, int | float | None] = {
                "sample_count": sample_count,
                "advance_count": advance_count,
                "advance_rate": advance_rate,
                "median_pct": median_pct,
                "mean_pct": mean_pct,
                "strong_gain_count": strong_gain_count,
                "strong_gain_rate": strong_gain_rate,
                "strong_loss_count": strong_loss_count,
                "strong_loss_rate": strong_loss_rate,
            }
            for name in ("limit-up", "limit-down"):
                raw_count = contract.attrs.get(f"data-{prefix}-{name}-count", "")
                raw_rate = contract.attrs.get(f"data-{prefix}-{name}-rate", "")
                if raw_count == "unavailable" or raw_rate == "unavailable":
                    if (
                        raw_count != "unavailable"
                        or raw_rate != "unavailable"
                        or source_status != "partial"
                    ):
                        return None
                    parsed[f"{name}_count"] = None
                    parsed[f"{name}_rate"] = None
                    continue
                count = _bounded_int_attr(
                    contract.attrs,
                    f"data-{prefix}-{name}-count",
                    minimum=0,
                    maximum=10_000,
                )
                rate = _finite_float(raw_rate)
                if (
                    count is None
                    or count > sample_count
                    or rate is None
                    or not 0 <= rate <= 1
                    or not math.isclose(
                        rate,
                        round(count / sample_count, 4),
                        abs_tol=0.00005,
                    )
                ):
                    return None
                parsed[f"{name}_count"] = count
                parsed[f"{name}_rate"] = rate
            return parsed

        low_price = parse_bucket("low")
        bands = {
            attr_key: parse_bucket(f"band-{attr_key}")
            for _, attr_key, _ in STYLE_LOW_PRICE_BANDS
        }
        market_sample_count = _bounded_int_attr(
            contract.attrs,
            "data-market-sample-count",
            minimum=1,
            maximum=10_000,
        )
        market_median = _finite_float(
            contract.attrs.get("data-market-median-pct")
        )
        median_excess = _finite_float(
            contract.attrs.get("data-median-excess-pp")
        )
        amount_share_raw = contract.attrs.get("data-amount-share-pct", "")
        amount_share = (
            None
            if amount_share_raw == "unavailable"
            else _finite_float(amount_share_raw)
        )
        if (
            low_price is None
            or any(item is None for item in bands.values())
            or market_sample_count is None
            or market_median is None
            or not -100 <= market_median <= 1_000
            or median_excess is None
            or int(low_price["sample_count"]) > market_sample_count
            or not math.isclose(
                median_excess,
                round(float(low_price["median_pct"]) - market_median, 2),
                abs_tol=0.005,
            )
            or (
                amount_share is None
                and not (
                    amount_share_raw == "unavailable"
                    and source_status == "partial"
                )
            )
            or (
                amount_share is not None and not 0 <= amount_share <= 100
            )
        ):
            raise ReportValidationError(
                "invalid_style_low_price_effect",
                "低价股总样本、全市场中位超额或成交额占比无法对账",
                section="s4",
            )

        complete_bands = [item for item in bands.values() if item is not None]
        for name in (
            "sample_count",
            "advance_count",
            "strong_gain_count",
            "strong_loss_count",
        ):
            if sum(int(item[name]) for item in complete_bands) != int(
                low_price[name]
            ):
                raise ReportValidationError(
                    "invalid_style_low_price_effect",
                    "低价股 ≤5 元与 5～10 元分层计数必须与总计闭合",
                    section="s4",
                )
        for name in ("limit-up", "limit-down"):
            total_count = low_price[f"{name}_count"]
            band_counts = [item[f"{name}_count"] for item in complete_bands]
            if total_count is None:
                valid = all(value is None for value in band_counts)
            else:
                valid = all(value is not None for value in band_counts) and sum(
                    int(value) for value in band_counts if value is not None
                ) == int(total_count)
            if not valid:
                raise ReportValidationError(
                    "invalid_style_low_price_effect",
                    "低价股价格分层的涨跌停可用性与计数必须同态闭合",
                    section="s4",
                )

        amount_text = (
            "成交额占比未计算"
            if amount_share is None
            else f"成交额占比{amount_share:.2f}%"
        )
        limit_terms = []
        for label, name in (("涨停率", "limit-up"), ("跌停率", "limit-down")):
            rate = low_price[f"{name}_rate"]
            limit_terms.append(
                f"{label}未计算"
                if rate is None
                else f"{label}{float(rate) * 100:.2f}%"
            )
        visible_terms = [
            "[事实]低价股赚钱效应",
            f"样本{low_price['sample_count']}只",
            f"中位{float(low_price['median_pct']):+.2f}%",
            f"均值{float(low_price['mean_pct']):+.2f}%",
            f"上涨率{float(low_price['advance_rate']) * 100:.1f}%",
            f"全市场中位{market_median:+.2f}%",
            f"中位超额{median_excess:+.2f}个百分点",
            amount_text,
            f"≥5%占{float(low_price['strong_gain_rate']) * 100:.1f}%",
            f"≤-5%占{float(low_price['strong_loss_rate']) * 100:.1f}%",
            *limit_terms,
            "[事实]价格分层",
            "当日未复权收盘价",
            "剔除ST/退市及沪深B股",
            "个股等权",
        ]
        for _, attr_key, label in STYLE_LOW_PRICE_BANDS:
            item = bands[attr_key]
            assert item is not None
            visible_terms.extend(
                (
                    f"{label}{item['sample_count']}只",
                    f"中位{float(item['median_pct']):+.2f}%",
                    f"上涨率{float(item['advance_rate']) * 100:.1f}%",
                    f"≥5%占{float(item['strong_gain_rate']) * 100:.1f}%",
                    f"≤-5%占{float(item['strong_loss_rate']) * 100:.1f}%",
                )
            )
        if any(term not in compact_text for term in visible_terms):
            raise ReportValidationError(
                "invalid_style_low_price_effect",
                "低价股总样本、相对全市场与两个价格分层必须默认可见",
                section="s4",
            )
        if (
            source_status == "partial"
            and STYLE_LOW_PRICE_EFFECT_OPS_MARKER not in ops_text
        ):
            raise ReportValidationError(
                "invalid_style_low_price_effect",
                "低价股 partial 状态必须在 ops 保留可见缺口",
                section="s4",
            )

    def _validate_emotion_node_contract(self, report_date: date_type) -> None:
        contracts = self.structured_contracts["data-emotion-node"]
        if len(contracts) != 1:
            raise ReportValidationError(
                "invalid_emotion_node",
                "s6 必须且只能包含一份情绪高度节点联动",
                section="s6",
            )
        contract = contracts[0]
        compact_text = re.sub(r"\s+", "", "".join(contract.rendered_text)).rstrip(
            "。.;；"
        )
        if (
            contract.section != "s6"
            or contract.attrs.get("data-as-of") != report_date.isoformat()
            or contract.default_hidden
        ):
            raise ReportValidationError(
                "invalid_emotion_node",
                "情绪高度节点联动必须默认可见、位于 s6 且与报告日同日",
                section="s6",
            )
        source_status = contract.attrs.get("data-source-status", "")
        if contract.value == "missing-data":
            if (
                contract.tag != "p"
                or source_status not in {"partial", "failed"}
                or compact_text != EMOTION_NODE_MISSING_TEXT
            ):
                raise ReportValidationError(
                    "invalid_emotion_node",
                    "情绪高度缺失态必须显式标记 partial/failed",
                    section="s6",
                )
            return

        lookback = _bounded_int_attr(
            contract.attrs,
            "data-lookback-open-days",
            minimum=EMOTION_NODE_LOOKBACK_OPEN_DAYS,
            maximum=EMOTION_NODE_LOOKBACK_OPEN_DAYS,
        )
        current_height = _bounded_int_attr(
            contract.attrs, "data-current-max-height", minimum=0, maximum=100
        )
        previous_height = _bounded_int_attr(
            contract.attrs, "data-previous-max-height", minimum=0, maximum=100
        )
        if (
            source_status != "complete"
            or lookback != EMOTION_NODE_LOOKBACK_OPEN_DAYS
            or current_height is None
            or previous_height is None
        ):
            raise ReportValidationError(
                "invalid_emotion_node",
                "情绪高度完整态必须带近20个开放日及双边最高板数",
                section="s6",
            )
        if contract.value == "none":
            if (
                contract.tag != "p"
                or current_height > previous_height
                or compact_text != EMOTION_NODE_NONE_TEXT
            ):
                raise ReportValidationError(
                    "invalid_emotion_node",
                    "未打开高度时必须使用规范 none 事实句",
                    section="s6",
                )
            return

        leader_count = _bounded_int_attr(
            contract.attrs, "data-leader-count", minimum=1, maximum=20
        )
        window_start = contract.attrs.get("data-window-start", "")
        window_end = contract.attrs.get("data-window-end", "")
        if (
            contract.value != "v1"
            or contract.tag != "div"
            or current_height < 2
            or current_height <= previous_height
            or leader_count is None
            or len(contract.rows) != leader_count + 1
            or not _valid_date(window_start)
            or not _valid_date(window_end)
            or not window_start <= window_end < report_date.isoformat()
            or "[事实]" not in compact_text
            or "[判断]" not in compact_text
            or "打开非ST连板高度" not in compact_text
            or "启动日" not in compact_text
            or "情绪节点日候选" not in compact_text
        ):
            raise ReportValidationError(
                "invalid_emotion_node",
                "打开高度时必须展示客观高度对比和带[判断]的启动日节点候选",
                section="s6",
            )
        seen_codes: set[str] = set()
        for row in contract.rows[1:]:
            attrs = row.attrs
            code = attrs.get("data-code", "").upper()
            launch_date = attrs.get("data-launch-date", "")
            launch_method = attrs.get("data-launch-method", "")
            height = _bounded_int_attr(
                attrs, "data-current-height", minimum=2, maximum=100
            )
            visible = re.sub(r"\s+", "", "".join(row.rendered_text))
            if (
                not EMOTION_LEADER_CODE_RE.fullmatch(code)
                or code in seen_codes
                or not _valid_date(launch_date)
                or launch_date > report_date.isoformat()
                or launch_method not in EMOTION_NODE_LAUNCH_METHODS
                or height != current_height
                or code not in visible
                or launch_date not in visible
            ):
                raise ReportValidationError(
                    "invalid_emotion_node",
                    "情绪高度节点明细必须带唯一股票、可核对启动日与当日高度",
                    section="s6",
                )
            seen_codes.add(code)

    def _validate_sector_labels_contract(self, report_date: date_type) -> None:
        contracts = self.structured_contracts["data-sector-labels"]
        verdicts = [item for item in contracts if item.value == "verdict"]
        data_blocks = [item for item in contracts if item.value != "verdict"]
        if len(verdicts) != 1 or len(data_blocks) != 1:
            raise ReportValidationError(
                "invalid_sector_labels",
                "s2 必须且只能包含一句板块趋势标签摘要和一份标签数据块",
                section="s2",
            )

        verdict = verdicts[0]
        block = data_blocks[0]
        verdict_text = re.sub(r"\s+", "", "".join(verdict.rendered_text))
        if (
            verdict.tag != "p"
            or verdict.section != "s2"
            or verdict.default_hidden
            or not self._valid_contract_as_of(verdict, report_date)
            or "[事实]" not in verdict_text
            or "[判断]" not in verdict_text
        ):
            raise ReportValidationError(
                "invalid_sector_labels",
                "板块趋势标签摘要必须是 s2 默认可见、来源日有效且区分事实/判断的 p",
                section="s2",
            )
        if (
            block.section != "s2"
            or not self._valid_contract_as_of(block, report_date)
            or block.attrs.get("data-as-of") != verdict.attrs.get("data-as-of")
            or not block.default_hidden
            or any(
                block.attrs.get(key) != value
                for key, value in SECTOR_LABELS_WINDOW_ATTRS.items()
            )
        ):
            raise ReportValidationError(
                "invalid_sector_labels",
                "板块趋势标签必须归属 s2 折叠证据、与摘要同日并固定使用 MA144/MA233 与 10/20 共振窗口",
                section="s2",
            )

        source_status = block.attrs.get("data-source-status", "")
        compact_text = re.sub(
            r"\s+", "", "".join(block.rendered_text)
        ).rstrip("。.;；")
        ops_text = re.sub(r"\s+", "", "".join(self.section_text["ops"]))
        if block.value == "missing-data":
            if (
                block.tag != "p"
                or source_status not in {"partial", "failed"}
                or compact_text != SECTOR_LABELS_MISSING_TEXT
                or "板块趋势标签数据不完整" not in ops_text
                or not SECTOR_LABELS_MISSING_VERDICT_RE.fullmatch(verdict_text)
            ):
                raise ReportValidationError(
                    "invalid_sector_labels",
                    "标签缺失态必须显式标记 partial/failed，并在摘要和 ops 披露无法判定",
                    section="s2",
                )
            return

        count_keys = (
            "data-total-l2",
            "data-missing-l2-count",
            "data-half-year-count",
            "data-year-count",
            "data-resonance-count",
            "data-year-resonance-count",
            "data-half-year-insufficient-count",
            "data-year-insufficient-count",
            "data-resonance-insufficient-count",
        )
        count_values = {
            key: block.attrs.get(key, "").strip() for key in count_keys
        }
        if any(not value.isdigit() for value in count_values.values()):
            raise ReportValidationError(
                "invalid_sector_labels",
                "板块趋势标签汇总字段必须是非负整数",
                section="s2",
            )
        counts = {key: int(value) for key, value in count_values.items()}
        total_l2 = counts["data-total-l2"]
        missing_l2 = counts["data-missing-l2-count"]
        half_count = counts["data-half-year-count"]
        year_count = counts["data-year-count"]
        resonance_count = counts["data-resonance-count"]
        year_resonance_count = counts["data-year-resonance-count"]
        half_insufficient = counts["data-half-year-insufficient-count"]
        year_insufficient = counts["data-year-insufficient-count"]
        resonance_insufficient = counts["data-resonance-insufficient-count"]
        insufficiencies = (
            half_insufficient,
            year_insufficient,
            resonance_insufficient,
        )
        has_gap = missing_l2 > 0 or any(value > 0 for value in insufficiencies)
        verdict_match = SECTOR_LABELS_VERDICT_RE.fullmatch(verdict_text)
        coverage_disclosure = (
            verdict_match.group("coverage") if verdict_match else None
        )
        count_shape_valid = (
            total_l2 > 0
            and missing_l2 <= total_l2
            and all(missing_l2 <= value <= total_l2 for value in insufficiencies)
            and half_count <= total_l2 - half_insufficient
            and year_count <= total_l2 - year_insufficient
            and resonance_count <= total_l2 - resonance_insufficient
            and year_resonance_count <= min(year_count, resonance_count)
        )
        status_valid = (
            source_status == "complete"
            and not has_gap
            and not coverage_disclosure
        ) or (
            source_status == "partial"
            and has_gap
            and bool(coverage_disclosure)
            and "板块趋势标签数据不完整" in ops_text
        )
        if not count_shape_valid or not status_valid:
            raise ReportValidationError(
                "invalid_sector_labels",
                "标签覆盖数、数据不足数或 complete/partial 状态不一致",
                section="s2",
            )

        visible_counts = (
            tuple(
                int(verdict_match.group(name))
                for name in ("half", "year", "resonance", "year_resonance")
            )
            if verdict_match
            else ()
        )
        if visible_counts != (
            half_count,
            year_count,
            resonance_count,
            year_resonance_count,
        ):
            raise ReportValidationError(
                "invalid_sector_labels",
                "板块趋势标签摘要必须按固定事实/判断句式精确展示表内四项计数",
                section="s2",
            )

        if block.value == "none":
            if (
                block.tag != "p"
                or source_status != "complete"
                or compact_text != SECTOR_LABELS_NONE_TEXT
                or any(
                    (
                        half_count,
                        year_count,
                        resonance_count,
                        year_resonance_count,
                    )
                )
            ):
                raise ReportValidationError(
                    "invalid_sector_labels",
                    "标签 none 态仅允许完整覆盖且四项命中均为零",
                    section="s2",
                )
            return

        if (
            block.value != "v1"
            or block.tag != "table"
            or len(block.rows) < 2
            or not compact_text
        ):
            raise ReportValidationError(
                "invalid_sector_labels",
                "标签数据块仅允许非空 v1 表、完整 none 或显式 missing-data",
                section="s2",
            )

        seen_codes: set[str] = set()
        derived_half = 0
        derived_year = 0
        derived_resonance = 0
        derived_year_resonance = 0
        as_of = date_type.fromisoformat(block.attrs["data-as-of"])
        for row in block.rows[1:]:
            code = row.attrs.get("data-code", "").strip().upper()
            half_value = row.attrs.get("data-above-half-year-ma", "")
            year_value = row.attrs.get("data-above-year-ma", "")
            resonance_value = row.attrs.get("data-recent-resonance", "")
            if (
                not SECTOR_LABELS_CODE_RE.fullmatch(code)
                or code in seen_codes
                or any(
                    value not in {"true", "false"}
                    for value in (half_value, year_value, resonance_value)
                )
            ):
                raise ReportValidationError(
                    "invalid_sector_labels",
                    "标签命中行必须带唯一申万代码和明确 true/false 三标签",
                    section="s2",
                )
            seen_codes.add(code)
            half = half_value == "true"
            year = year_value == "true"
            resonance = resonance_value == "true"
            if not any((half, year, resonance)):
                raise ReportValidationError(
                    "invalid_sector_labels",
                    "v1 表只承载命中并集，每行至少命中一个标签",
                    section="s2",
                )

            last_resonance = row.attrs.get(
                "data-last-resonance-date", ""
            ).strip()
            valid_resonance_date = (
                bool(last_resonance)
                and _valid_date(last_resonance)
                and date_type.fromisoformat(last_resonance) <= as_of
            )
            if (resonance and not valid_resonance_date) or (
                not resonance and last_resonance
            ):
                raise ReportValidationError(
                    "invalid_sector_labels",
                    "近期共振命中必须带不晚于来源日的最近事件日期，未命中不得伪造日期",
                    section="s2",
                )

            visible = re.sub(r"\s+", "", "".join(row.rendered_text))
            tokens = visible.split("/")
            visible_half = any(
                "半年线上[事实]" in token for token in tokens
            )
            visible_year = any(
                "年线上[事实]" in token and "半年线上[事实]" not in token
                for token in tokens
            )
            visible_resonance = any(
                "最近共振" in token and "[判断]" in token for token in tokens
            )
            if (
                code not in visible
                or visible_half != half
                or visible_year != year
                or visible_resonance != resonance
                or (resonance and last_resonance not in visible)
            ):
                raise ReportValidationError(
                    "invalid_sector_labels",
                    "标签行可见代码、事实标签、判断标签与结构化元数据必须一致",
                    section="s2",
                )

            derived_half += int(half)
            derived_year += int(year)
            derived_resonance += int(resonance)
            derived_year_resonance += int(year and resonance)

        if (
            len(seen_codes) > total_l2 - missing_l2
            or (
                derived_half,
                derived_year,
                derived_resonance,
                derived_year_resonance,
            )
            != (
                half_count,
                year_count,
                resonance_count,
                year_resonance_count,
            )
        ):
            raise ReportValidationError(
                "invalid_sector_labels",
                "标签命中并集、四项汇总计数与逐行布尔值必须完全对账",
                section="s2",
            )

    def _validate_sector_contracts(self, report_date: date_type) -> None:
        self._validate_sector_labels_contract(report_date)
        concentration = self.structured_contracts["data-sector-concentration"]
        verdicts = [item for item in concentration if item.value == "verdict"]
        data_blocks = [item for item in concentration if item.value != "verdict"]
        if len(verdicts) != 1 or len(data_blocks) != 1:
            raise ReportValidationError(
                "invalid_sector_concentration",
                "s2 必须且只能包含一句集中度裁决和一份集中度数据块",
                section="s2",
            )
        verdict = verdicts[0]
        if (
            verdict.tag != "p"
            or verdict.section != "s2"
            or verdict.default_hidden
            or not _has_labeled_content(verdict.text)
        ):
            raise ReportValidationError(
                "invalid_sector_concentration",
                "板块集中度裁决必须是 s2 默认可见且带标签的 p",
                section="s2",
            )
        self._validate_data_contract_state(
            data_blocks[0],
            report_date=report_date,
            section="s2",
            none_text=SECTOR_CONCENTRATION_NONE_TEXT,
            missing_text=SECTOR_CONCENTRATION_MISSING_TEXT,
            missing_marker="板块集中度数据不完整",
            error_code="invalid_sector_concentration",
        )
        concentration_block = data_blocks[0]
        if concentration_block.value == "v1":
            seen_keys: set[str] = set()
            for row in concentration_block.rows[1:]:
                identity = (
                    row.attrs.get("data-direction", "").strip()
                    or row.attrs.get("data-trade-date", "").strip()
                )
                share_text = row.attrs.get("data-market-share", "").strip()
                try:
                    share = float(share_text)
                except ValueError:
                    share = -1.0
                if (
                    not identity
                    or identity in seen_keys
                    or not 0 <= share <= 100
                ):
                    raise ReportValidationError(
                        "invalid_sector_concentration",
                        "集中度数据行必须带唯一方向/交易日与 0-100 的市场占比",
                        section="s2",
                    )
                seen_keys.add(identity)

        paired = (
            (
                "data-rising-recognition",
                RISING_RECOGNITION_NONE_TEXT,
                RISING_RECOGNITION_MISSING_TEXT,
                "主升辨识度矩阵数据不完整",
            ),
            (
                "data-falling-recognition",
                FALLING_RECOGNITION_NONE_TEXT,
                FALLING_RECOGNITION_MISSING_TEXT,
                "主跌辨识度矩阵数据不完整",
            ),
        )
        for name, none_text, missing_text, missing_marker in paired:
            blocks = self.structured_contracts[name]
            if len(blocks) != 1:
                raise ReportValidationError(
                    "invalid_recognition_matrix",
                    "s2 必须成对保留唯一主升与主跌辨识度矩阵",
                    section="s2",
                )
            self._validate_data_contract_state(
                blocks[0],
                report_date=report_date,
                section="s2",
                none_text=none_text,
                missing_text=missing_text,
                missing_marker=missing_marker,
                error_code="invalid_recognition_matrix",
            )
            block = blocks[0]
            if block.value == "v1":
                seen_rows: set[tuple[str, str]] = set()
                for row in block.rows[1:]:
                    direction = row.attrs.get("data-direction", "").strip()
                    code = row.attrs.get("data-code", "").strip().upper()
                    key = (direction, code)
                    visible = re.sub(r"\s+", "", "".join(row.text))
                    if (
                        not direction
                        or not CAPACITY_CODE_RE.fullmatch(code)
                        or key in seen_rows
                        or direction not in visible
                    ):
                        raise ReportValidationError(
                            "invalid_recognition_matrix",
                            "主升/主跌矩阵数据行必须带唯一方向、规范代表代码和可见正文",
                            section="s2",
                        )
                    seen_rows.add(key)

    def _validate_index_intraday_contract(self, report_date: date_type) -> None:
        contracts = self.structured_contracts["data-index-intraday-structure"]
        verdicts = self.structured_contracts["data-index-intraday-verdict"]
        if len(contracts) != 1:
            raise ReportValidationError(
                "invalid_index_intraday_structure",
                "s1 必须且只能包含一份六指数15/30/60分钟结构模块",
                section="s1",
            )
        block = contracts[0]
        compact_text = re.sub(r"\s+", "", "".join(block.rendered_text)).rstrip("。")
        common_valid = (
            block.section == "s1"
            and block.default_hidden
            and _valid_date(block.attrs.get("data-as-of", ""))
            and block.attrs.get("data-as-of") in {report_date.isoformat(),
                (getattr(self, "visual_context", None) or {}).get("fact_date")}
            and block.attrs.get("data-reviewed-through") == report_date.isoformat()
            and block.attrs.get("data-periods") == ",".join(INDEX_INTRADAY_PERIODS)
            and block.attrs.get("data-expected-rows")
            == str(INDEX_INTRADAY_EXPECTED_ROWS)
        )
        if not common_valid:
            raise ReportValidationError(
                "invalid_index_intraday_structure",
                "指数分钟结构必须位于s1折叠证据层并携带同日报告元数据",
                section="s1",
            )

        source_status = block.attrs.get("data-source-status", "")
        expected_verdict_value = "missing-data" if source_status == "failed" else "v1"
        if (
            len(verdicts) != 1
            or verdicts[0].tag != "p"
            or verdicts[0].section != "s1"
            or verdicts[0].default_hidden
            or verdicts[0].value != expected_verdict_value
            or not _has_labeled_content(verdicts[0].rendered_text)
        ):
            raise ReportValidationError(
                "invalid_index_intraday_structure",
                "s1 必须且只能默认展示一句与分钟结构状态一致的裁决",
                section="s1",
            )
        ops_text = re.sub(r"\s+", "", "".join(self.section_text["ops"]))
        if block.value == "missing-data":
            if (
                block.tag != "p"
                or source_status != "failed"
                or compact_text != INDEX_INTRADAY_MISSING_TEXT
                or INDEX_INTRADAY_OPS_MARKER not in ops_text
            ):
                raise ReportValidationError(
                    "invalid_index_intraday_structure",
                    "分钟结构全缺必须使用规范missing-data并在ops披露",
                    section="s1",
                )
            return
        if block.value != "v1" or block.tag != "table":
            raise ReportValidationError(
                "invalid_index_intraday_structure",
                "分钟结构只能使用v1表或failed missing-data",
                section="s1",
            )

        data_rows = [
            row for row in block.rows if row.attrs.get("data-index-id")
        ]
        row_count_text = block.attrs.get("data-row-count", "")
        if not row_count_text.isdigit() or int(row_count_text) != len(data_rows):
            raise ReportValidationError(
                "invalid_index_intraday_structure",
                "分钟结构data-row-count必须与可见数据行一致",
                section="s1",
            )
        expected_pairs = {
            (index_id, period)
            for index_id in INDEX_INTRADAY_INDEXES
            for period in INDEX_INTRADAY_PERIODS
        }
        pairs: set[tuple[str, str]] = set()
        for row in data_rows:
            index_id = row.attrs.get("data-index-id", "")
            period = row.attrs.get("data-period", "")
            identity = INDEX_INTRADAY_INDEXES.get(index_id)
            pair = (index_id, period)
            visible = re.sub(r"\s+", "", "".join(row.rendered_text))
            if (
                identity is None
                or period not in INDEX_INTRADAY_PERIODS
                or pair in pairs
                or row.attrs.get("data-tdx-market") != str(identity[1])
                or row.attrs.get("data-tdx-code") != identity[2]
                or row.attrs.get("data-last-bar-at")
                != f"{block.attrs.get('data-as-of')} 15:00"
                or row.attrs.get("data-status") != "ok"
                or identity[0] not in visible
                or period not in visible
            ):
                raise ReportValidationError(
                    "invalid_index_intraday_structure",
                    "分钟结构行必须使用固定指数/周期身份、目标日15:00末根和可见正文",
                    section="s1",
                )
            pairs.add(pair)

        if source_status == "complete":
            valid = len(data_rows) == INDEX_INTRADAY_EXPECTED_ROWS and pairs == expected_pairs
        elif source_status == "partial":
            valid = 0 < len(data_rows) < INDEX_INTRADAY_EXPECTED_ROWS and pairs < expected_pairs
            valid = valid and INDEX_INTRADAY_OPS_MARKER in ops_text
        else:
            valid = False
        if not valid:
            raise ReportValidationError(
                "invalid_index_intraday_structure",
                "完整分钟结构必须为18行；部分覆盖须保留有效行并在ops披露",
                section="s1",
            )

    def _validate_new_high_structure_contract(self, report_date: date_type) -> None:
        contracts = self.structured_contracts["data-new-high-structure"]
        verdicts = [item for item in contracts if item.value == "verdict"]
        data_blocks = [item for item in contracts if item.value != "verdict"]
        if len(verdicts) != 1 or len(data_blocks) != 1:
            raise ReportValidationError(
                "invalid_new_high_structure",
                "s5 必须且只能包含一句滚动新高裁决和一份结构数据块",
                section="s5",
            )
        verdict = verdicts[0]
        if (
            verdict.tag != "p"
            or verdict.section != "s5"
            or verdict.default_hidden
            or not _has_labeled_content(verdict.text)
        ):
            raise ReportValidationError(
                "invalid_new_high_structure",
                "滚动新高裁决必须是 s5 默认可见且带标签的 p",
                section="s5",
            )

        block = data_blocks[0]
        self._validate_data_contract_state(
            block,
            report_date=report_date,
            section="s5",
            none_text=NEW_HIGH_STRUCTURE_NONE_TEXT,
            missing_text=NEW_HIGH_STRUCTURE_MISSING_TEXT,
            missing_marker="滚动新高结构数据不完整",
            error_code="invalid_new_high_structure",
        )
        if block.value != "v1":
            return

        as_of = block.attrs.get("data-as-of", "")
        prev_as_of = block.attrs.get("data-prev-as-of", "")
        count_keys = tuple(
            f"data-{period}-{window}-count"
            for period in ("current", "prev")
            for window in (60, 120, 250)
        )
        count_texts = [block.attrs.get(key, "") for key in count_keys]
        market_text = block.attrs.get("data-market-count", "")
        if (
            not _valid_date(prev_as_of)
            or prev_as_of >= as_of
            or block.attrs.get("data-basis") != "rolling-adjusted-high"
            or not market_text.isdigit()
            or int(market_text) < CAPACITY_MIN_UNIVERSE
            or any(not value.isdigit() for value in count_texts)
        ):
            raise ReportValidationError(
                "invalid_new_high_structure",
                "完整滚动新高结构必须带前一交易日、完整市场覆盖、前复权口径及三窗口双日计数",
                section="s5",
            )
        current = [int(value) for value in count_texts[:3]]
        previous = [int(value) for value in count_texts[3:]]
        if not (
            current[0] >= current[1] >= current[2]
            and previous[0] >= previous[1] >= previous[2]
        ):
            raise ReportValidationError(
                "invalid_new_high_structure",
                "60/120/250 日新高家数必须随窗口扩大单调不增",
                section="s5",
            )

    def _validate_event_window_contract(self, report_date: date_type) -> None:
        contracts = self.structured_contracts["data-event-window"]
        verdicts = [item for item in contracts if item.value == "verdict"]
        data_blocks = [item for item in contracts if item.value != "verdict"]
        if len(verdicts) != 1 or len(data_blocks) != 1:
            raise ReportValidationError(
                "invalid_event_window",
                "s6 必须且只能包含一句事件窗裁决和一份未来 7 日数据块",
                section="s6",
            )
        verdict = verdicts[0]
        if (
            verdict.tag != "p"
            or verdict.section != "s6"
            or verdict.default_hidden
            or not _has_labeled_content(verdict.text)
        ):
            raise ReportValidationError(
                "invalid_event_window",
                "事件窗裁决必须是 s6 默认可见且带标签的 p",
                section="s6",
            )

        block = data_blocks[0]
        self._validate_data_contract_state(
            block,
            report_date=report_date,
            section="s6",
            none_text=EVENT_WINDOW_NONE_TEXT,
            missing_text=EVENT_WINDOW_MISSING_TEXT,
            missing_marker="未来7个自然日事件窗数据不完整",
            error_code="invalid_event_window",
        )
        expected_start = report_date + timedelta(days=1)
        expected_end = report_date + timedelta(days=7)
        start_text = block.attrs.get("data-window-start", "")
        end_text = block.attrs.get("data-window-end", "")
        if (
            start_text != expected_start.isoformat()
            or end_text != expected_end.isoformat()
        ):
            raise ReportValidationError(
                "invalid_event_window",
                "事件窗必须严格覆盖报告日后第 1 至第 7 个自然日",
                section="s6",
            )
        if block.value != "v1":
            return
        dated_rows = [row for row in block.rows if row.attrs.get("data-event-date")]
        dates = [row.attrs["data-event-date"] for row in dated_rows]
        expected_dates = [
            (expected_start + timedelta(days=offset)).isoformat()
            for offset in range(7)
        ]
        if dates != expected_dates:
            raise ReportValidationError(
                "invalid_event_window",
                "事件窗表必须按顺序逐日覆盖 7 个自然日且不得重复或遗漏",
                section="s6",
            )
        if any(
            row.attrs.get("data-market-status") not in {"open", "closed"}
            or _compact_char_count("".join(row.text)) == 0
            for row in dated_rows
        ):
            raise ReportValidationError(
                "invalid_event_window",
                "事件窗每行必须声明 open/closed 并保留可见事件说明",
                section="s6",
            )

    def finalize(self) -> None:
        if self.stack:
            tags = " > ".join(frame.tag for frame in self.stack[-6:])
            self._error("unbalanced_tag", f"存在未闭合标签：{tags}")
        if self.capacity_heading_pending:
            self._error(
                "invalid_capacity_health",
                "中军健康度标题后缺少结构化容量表",
                section="s5",
            )

        if self.errors:
            code, message, section = self.errors[0]
            raise ReportValidationError(code, message, section=section)

        if len(self.schema_hosts) != 1:
            raise ReportValidationError(
                "invalid_schema",
                f"data-report-schema 必须且只能出现一次，并取值 {REPORT_SCHEMA}",
            )
        schema, schema_tag, schema_host, report_date_value, report_layout = (
            self.schema_hosts[0]
        )
        if (
            schema != REPORT_SCHEMA
            or schema_tag != "article"
            or schema_host != "report-document"
            or not _valid_date(report_date_value)
            or report_layout not in {"", CURRENT_REPORT_LAYOUT}
        ):
            raise ReportValidationError(
                "invalid_schema",
                "article#report-document 必须带 compact-v2 schema、有效 data-report-date 和受控 layout",
            )
        report_date = date_type.fromisoformat(report_date_value)

        current_layout = report_layout == CURRENT_REPORT_LAYOUT
        expected_chunks = CURRENT_CHUNK_ORDER if current_layout else CHUNK_ORDER
        expected_anchor_map = CURRENT_ANCHOR_MAP if current_layout else ANCHOR_MAP
        expected_anchors = (
            CURRENT_REQUIRED_ANCHORS if current_layout else REQUIRED_ANCHORS
        )

        if tuple(self.chunks) != expected_chunks:
            raise ReportValidationError(
                "invalid_chunks",
                f"chunk 必须按顺序且各出现一次：{', '.join(expected_chunks)}；实际：{', '.join(self.chunks)}",
            )

        for anchor in expected_anchors:
            count = self.ids.get(anchor, 0)
            if count != 1:
                raise ReportValidationError(
                    "invalid_anchor",
                    f"锚点 {anchor} 必须出现一次，实际 {count}",
                    section=anchor,
                )
            expected_chunk = next(
                chunk
                for chunk, anchors in expected_anchor_map.items()
                if anchor in anchors
            )
            actual_chunks = self.anchor_chunks[anchor]
            if actual_chunks != [expected_chunk]:
                raise ReportValidationError(
                    "anchor_chunk_mismatch",
                    f"锚点 {anchor} 必须归属 chunk {expected_chunk}，实际 {actual_chunks}",
                    section=anchor,
                )

        if tuple(self.anchors_seen) != expected_anchors:
            raise ReportValidationError(
                "invalid_anchor_order",
                "章节锚点必须按固定顺序出现：" + ", ".join(expected_anchors),
            )

        self._validate_factor_contract()
        if not current_layout:
            self._validate_exposure_contract(report_date)
        self._validate_big_picture_contract(report_date)
        self._validate_incremental_capital(report_date)
        self._validate_rmb_fx_chart_contract(report_date)
        self._validate_index_intraday_contract(report_date)
        market_day = date_type.fromisoformat(_market_fact_date(
            report_date.isoformat(), getattr(self, "visual_context", None)))
        self._validate_emotion_leader_contract(market_day)
        self._validate_emotion_change_contract(market_day)
        self._validate_emotion_height_chart_contract(report_date)
        self._validate_shock_feedback_contract(market_day)
        feedback_day = market_day
        self._validate_board_break_feedback_contract(feedback_day)
        self._validate_board_break_ranking_contract(market_day)
        self._validate_style_board_break_feedback_contract(feedback_day)
        self._validate_style_market_effect_contract(report_date)
        self._validate_style_low_price_effect_contract(report_date)
        self._validate_emotion_node_contract(market_day)
        self._validate_capacity_health_contract(report_date)
        self._validate_sector_contracts(report_date)
        self._validate_new_high_structure_contract(report_date)
        self._validate_event_window_contract(report_date)

        duplicate_id = next((key for key, count in self.ids.items() if count != 1), None)
        if duplicate_id:
            raise ReportValidationError(
                "duplicate_id", f"HTML id 重复：{duplicate_id}"
            )

        for evidence in self.evidences:
            if evidence.section not in expected_anchors:
                raise ReportValidationError(
                    "evidence_without_home",
                    "evidence 必须归属一个固定章节",
                )
            if not _valid_date(evidence.as_of):
                raise ReportValidationError(
                    "invalid_evidence_metadata",
                    "evidence 的 data-as-of 必须是有效 YYYY-MM-DD",
                    section=evidence.section,
                )
            if date_type.fromisoformat(evidence.as_of) > report_date:
                raise ReportValidationError(
                    "future_evidence_date",
                    "evidence 的 data-as-of 不得晚于报告交易日",
                    section=evidence.section,
                )
            if not evidence.items.isdigit() or int(evidence.items) < 1:
                raise ReportValidationError(
                    "invalid_evidence_metadata",
                    "evidence 的 data-items 必须是大于 0 的整数",
                    section=evidence.section,
                )
            if evidence.summary_count != 1 or not evidence.first_child_is_summary:
                raise ReportValidationError(
                    "invalid_evidence_summary",
                    "evidence 必须以唯一 summary 作为第一个元素",
                    section=evidence.section,
                )
            summary_text = "".join(evidence.summary_text)
            if _compact_char_count(summary_text) == 0:
                raise ReportValidationError(
                    "invalid_evidence_summary",
                    "evidence summary 不得为空",
                    section=evidence.section,
                )
            if not re.search(rf"(?<!\d){re.escape(evidence.items)}(?!\d)", summary_text):
                raise ReportValidationError(
                    "invalid_evidence_summary",
                    "evidence summary 必须显示 data-items 数量",
                    section=evidence.section,
                )
            if evidence.body_chars == 0 and evidence.body_artifacts == 0:
                raise ReportValidationError(
                    "empty_evidence_body",
                    "evidence summary 之后必须保留非空证据正文",
                    section=evidence.section,
                )

        for claim_id, claim in self.claims.items():
            if claim.section not in expected_anchors:
                raise ReportValidationError(
                    "claim_without_home",
                    f"claim owner 必须位于唯一正文章节：{claim_id}",
                )
            if claim.in_evidence_body:
                raise ReportValidationError(
                    "claim_in_evidence",
                    f"claim owner 不得隐藏在 evidence：{claim_id}",
                    section=claim.section,
                )
            if claim.kind not in {"fact", "judgment"}:
                raise ReportValidationError(
                    "invalid_claim_metadata",
                    f"{claim_id} 的 data-claim-kind 必须为 fact 或 judgment",
                    section=claim.section,
                )
            if not claim.source.strip() or not _valid_date(claim.as_of):
                raise ReportValidationError(
                    "invalid_claim_metadata",
                    f"{claim_id} 必须带非空 data-source 和有效 data-as-of",
                    section=claim.section,
                )
            if date_type.fromisoformat(claim.as_of) > report_date:
                raise ReportValidationError(
                    "future_claim_date",
                    f"{claim_id} 的 data-as-of 不得晚于报告交易日",
                    section=claim.section,
                )
            label = "[事实]" if claim.kind == "fact" else "[判断]"
            if label not in "".join(claim.text):
                raise ReportValidationError(
                    "claim_label_mismatch",
                    f"{claim_id} 可见文本必须包含 {label}",
                    section=claim.section,
                )

        claim_ref_counts: dict[str, int] = {}
        for claim_ref, href, section in self.claim_refs:
            if claim_ref not in self.claims:
                raise ReportValidationError(
                    "dangling_claim_ref",
                    f"claim 引用无 owner：{claim_ref}",
                    section=section,
                )
            if href != f"#{claim_ref}":
                raise ReportValidationError(
                    "invalid_claim_ref",
                    f"claim 引用 href 必须为 #{claim_ref}",
                    section=section,
                )
            claim_ref_counts[claim_ref] = claim_ref_counts.get(claim_ref, 0) + 1
            if claim_ref_counts[claim_ref] > 1:
                raise ReportValidationError(
                    "duplicate_claim_ref",
                    f"同一 claim 最多允许一个短引用：{claim_ref}",
                    section=section,
                )

        visible_text = "".join(self.visible_document_text)
        required_literals = (
            "只读",
            "北向禁用",
            "000001.SH + 399106.SZ",
            "[事实]",
            "[判断]",
        )
        missing = [item for item in required_literals if item not in visible_text]
        if missing:
            raise ReportValidationError(
                "missing_guardrail",
                f"缺少可见边界或口径声明：{', '.join(missing)}",
            )

    def metrics(self) -> ReportMetrics:
        report_sections = dict(self.sections)
        report_sections["document"] = self.unscoped
        visible_chars = sum(item.visible_chars for item in report_sections.values())
        visible_tables = sum(item.visible_tables for item in report_sections.values())
        visible_rows = sum(item.visible_rows for item in report_sections.values())
        evidence_chars = sum(item.evidence_chars for item in report_sections.values())
        evidence_tables = sum(item.evidence_tables for item in report_sections.values())
        evidence_rows = sum(item.evidence_rows for item in report_sections.values())
        return ReportMetrics(
            tldr_chars=self.sections["tldr"].visible_chars,
            visible_chars=visible_chars,
            visible_tables=visible_tables,
            visible_rows=visible_rows,
            evidence_chars=evidence_chars,
            evidence_tables=evidence_tables,
            evidence_rows=evidence_rows,
            sections=report_sections,
            visible_target_exceeded=visible_chars > VISIBLE_CHAR_TARGET,
        )


def _parse_report(html: str) -> _ReportParser:
    parser = _ReportParser()
    try:
        parser.feed(html)
        parser.close()
    except ReportValidationError:
        raise
    except Exception as exc:  # pragma: no cover - HTMLParser 的保护边界
        raise ReportValidationError("invalid_html", str(exc)) from exc
    blocks = re.findall(r'<script\b[^>]*\bid=["\x27]review-visual-context["\x27][^>]*>(.*?)</script>', html, re.S | re.I)
    parser.visual_context = None
    if blocks:
        try:
            if len(blocks) != 1 or len(parser.schema_hosts) != 1:
                raise ValueError('图形日期上下文重复或报告日期缺失')
            parser.visual_context = _checked_visual_context(json.loads(blocks[0]), parser.schema_hosts[0][3])
        except (TypeError, ValueError) as exc:
            raise ReportValidationError('invalid_visual_context', str(exc)) from exc
    parser.finalize()
    return parser


def _requires_exposure_validation_context(parser: _ReportParser) -> bool:
    cautious_fallback = (
        parser.exposure_modes == ["fallback"]
        and parser.exposure_tiers == ["cautious"]
    )
    unreconciled_portfolio = any(
        evidence.attrs.get("data-exposure-evidence") == "portfolio"
        and evidence.attrs.get("data-portfolio-evidence-status")
        == "unreconciled"
        for evidence in parser.exposure_evidence_sources
    )
    return cautious_fallback or unreconciled_portfolio


def load_exposure_validation_context(
    db_path: str | os.PathLike[str],
    report_date: str,
) -> ExposureValidationContext:
    """从 canonical SQLite 事实层只读加载市场、日历与组合对账事实。"""

    _validate_date(report_date)
    source = Path(db_path).expanduser().resolve()
    if not source.is_file():
        raise ReportValidationError(
            "invalid_exposure_context",
            f"仓位建议外部事实库不存在：{source}",
            section="exposure",
        )
    report_day = date_type.fromisoformat(report_date)
    calendar_end = report_day + timedelta(
        days=EXPOSURE_REVIEW_DATE_MAX_DAYS
        + EXPOSURE_RETRY_REVIEW_DATE_MAX_DAYS
    )
    try:
        connection = sqlite3.connect(
            f"{source.as_uri()}?mode=ro",
            uri=True,
        )
        try:
            amount_row = connection.execute(
                "SELECT total_amount FROM daily_market WHERE date = ?",
                (report_date,),
            ).fetchone()
            calendar_rows = connection.execute(
                """
                SELECT date, is_open
                FROM trade_calendar
                WHERE date BETWEEN ? AND ?
                ORDER BY date
                """,
                (report_date, calendar_end.isoformat()),
            ).fetchall()
            portfolio_row = connection.execute(
                """
                SELECT
                    (
                        SELECT COUNT(*)
                        FROM holdings
                        WHERE status = 'active'
                    ) AS active_holdings,
                    (
                        SELECT COUNT(*)
                        FROM holdings
                        WHERE status = 'active'
                          AND thesis_id IS NULL
                    ) AS unlinked_holdings,
                    (
                        SELECT COUNT(*)
                        FROM trade_thesis
                        WHERE status = 'open'
                          AND opened_at <= ?
                    ) AS open_theses,
                    (
                        SELECT COUNT(*)
                        FROM broker_executions AS execution
                        JOIN trade_thesis AS thesis
                          ON thesis.id = execution.thesis_id
                        WHERE COALESCE(execution.is_void, 0) = 0
                          AND execution.biz_date <= ?
                          AND thesis.status = 'open'
                          AND thesis.opened_at <= ?
                    ) AS linked_executions,
                    (
                        SELECT MAX(biz_date)
                        FROM broker_executions
                        WHERE biz_date <= ?
                    ) AS latest_broker_biz_date
                """,
                (
                    report_date,
                    report_date,
                    report_date,
                    report_date,
                ),
            ).fetchone()
        finally:
            connection.close()
    except sqlite3.Error as exc:
        raise ReportValidationError(
            "invalid_exposure_context",
            f"仓位建议外部事实读取失败：{exc}",
            section="exposure",
        ) from exc

    amount = amount_row[0] if amount_row else None
    if (
        isinstance(amount, bool)
        or not isinstance(amount, (int, float))
        or not 1_000 <= float(amount) <= 999_999
    ):
        raise ReportValidationError(
            "invalid_exposure_context",
            "报告日 daily_market.total_amount 缺失或非法",
            section="exposure",
        )
    trade_calendar: dict[str, bool] = {}
    for raw_date, raw_is_open in calendar_rows:
        if (
            not isinstance(raw_date, str)
            or not _valid_date(raw_date)
            or raw_is_open not in (0, 1)
            or raw_date in trade_calendar
        ):
            raise ReportValidationError(
                "invalid_exposure_context",
                "trade_calendar 含非法或重复日期状态",
                section="exposure",
            )
        trade_calendar[raw_date] = bool(raw_is_open)
    if trade_calendar.get(report_date) is not True:
        raise ReportValidationError(
            "invalid_exposure_context",
            "报告日必须是 trade_calendar 中的开放日",
            section="exposure",
        )
    if portfolio_row is None:
        raise ReportValidationError(
            "invalid_exposure_context",
            "组合事实层查询未返回结果",
            section="exposure",
        )
    (
        active_holdings,
        unlinked_holdings,
        open_theses,
        linked_executions,
        latest_broker_biz_date,
    ) = portfolio_row
    portfolio_counts = (
        active_holdings,
        unlinked_holdings,
        open_theses,
        linked_executions,
    )
    if (
        any(
            isinstance(value, bool)
            or not isinstance(value, int)
            or value < 0
            for value in portfolio_counts
        )
        or unlinked_holdings > active_holdings
        or not isinstance(latest_broker_biz_date, str)
        or not _valid_date(latest_broker_biz_date)
        or latest_broker_biz_date > report_date
    ):
        raise ReportValidationError(
            "invalid_exposure_context",
            "组合事实层计数或券商最新业务日缺失或非法",
            section="exposure",
        )
    return ExposureValidationContext(
        report_date=report_date,
        market_turnover_yiyuan=f"{float(amount):.2f}",
        trade_calendar=trade_calendar,
        active_holdings=active_holdings,
        unlinked_holdings=unlinked_holdings,
        open_theses=open_theses,
        linked_executions=linked_executions,
        latest_broker_biz_date=latest_broker_biz_date,
    )


def _validate_exposure_context(
    parser: _ReportParser,
    report_date: str,
    context: ExposureValidationContext | None,
) -> None:
    if not _requires_exposure_validation_context(parser):
        return
    cautious_fallback = (
        parser.exposure_modes == ["fallback"]
        and parser.exposure_tiers == ["cautious"]
    )
    if (
        context is None
        or context.report_date != report_date
        or context.trade_calendar.get(report_date) is not True
        or any(
            isinstance(value, bool)
            or not isinstance(value, int)
            or value < 0
            for value in (
                context.active_holdings,
                context.unlinked_holdings,
                context.open_theses,
                context.linked_executions,
            )
        )
        or context.unlinked_holdings > context.active_holdings
        or not isinstance(context.latest_broker_biz_date, str)
        or not _valid_date(context.latest_broker_biz_date)
        or context.latest_broker_biz_date > report_date
    ):
        raise ReportValidationError(
            "invalid_exposure_context",
            "需外部验真的 exposure 必须提供与报告日一致的只读市场、日历与组合事实",
            section="exposure",
        )

    if cautious_fallback:
        source_market = parser.exposure_sources[0].attrs
        confirm_attrs = parser.exposure_role_attrs["confirm-if"][0]
        if (
            context.market_turnover_yiyuan
            != source_market.get("data-market-turnover-yiyuan", "")
            or context.market_turnover_yiyuan
            != confirm_attrs.get("data-turnover-floor-yiyuan", "")
        ):
            raise ReportValidationError(
                "invalid_exposure_context",
                "成交额验证门必须等于报告日 daily_market.total_amount",
                section="exposure",
            )

    portfolio_items = [
        evidence
        for evidence in parser.exposure_evidence_sources
        if evidence.attrs.get("data-exposure-evidence") == "portfolio"
    ]
    portfolio_attrs = (
        portfolio_items[0].attrs if len(portfolio_items) == 1 else {}
    )
    portfolio_status = portfolio_attrs.get(
        "data-portfolio-evidence-status", ""
    )
    if cautious_fallback and portfolio_status != "unreconciled":
        raise ReportValidationError(
            "invalid_exposure_context",
            "正式 fallback+cautious 已读取组合事实，不得降级标成 not-read",
            section="exposure",
        )
    if portfolio_status == "unreconciled":
        expected_portfolio_attrs = {
            "data-active-holdings": str(context.active_holdings),
            "data-unlinked-holdings": str(context.unlinked_holdings),
            "data-open-theses": str(context.open_theses),
            "data-linked-executions": str(context.linked_executions),
            "data-latest-broker-biz-date": context.latest_broker_biz_date,
        }
        if any(
            portfolio_attrs.get(key, "") != value
            for key, value in expected_portfolio_attrs.items()
        ):
            raise ReportValidationError(
                "invalid_exposure_context",
                "组合对账留痕必须逐字段等于只读 holdings/trade_thesis/broker_executions 事实",
                section="exposure",
            )

    if cautious_fallback:
        review_attrs = parser.exposure_role_attrs["review-rule"][0]
        for span_key in ("data-calendar-span", "data-retry-calendar-span"):
            for item in review_attrs.get(span_key, "").split(","):
                match = re.fullmatch(
                    r"(\d{4}-\d{2}-\d{2}):(open|closed)",
                    item,
                )
                if not match:
                    raise ReportValidationError(
                        "invalid_exposure_context",
                        "复核交易日历声明格式非法",
                        section="exposure",
                    )
                expected_open = match.group(2) == "open"
                if (
                    context.trade_calendar.get(match.group(1))
                    is not expected_open
                ):
                    raise ReportValidationError(
                        "invalid_exposure_context",
                        "复核日与只读 trade_calendar 事实不一致",
                        section="exposure",
                    )


def collect_metrics(html: str) -> ReportMetrics:
    """解析完整 HTML，并按 compact-v2 的唯一口径返回正文/证据预算。"""

    return _parse_report(html).metrics()


def load_capacity_manifest(
    manifest_path: str | os.PathLike[str], report_date: str
) -> dict:
    """读取并校验确定性容量排名 sidecar。"""

    path = Path(manifest_path)
    if not path.is_file():
        raise ReportValidationError(
            "missing_capacity_manifest",
            f"缺少容量排名 sidecar：{path.name}",
            section="s5",
        )
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ReportValidationError(
            "invalid_capacity_manifest",
            f"容量排名 sidecar 无法读取：{exc}",
            section="s5",
        ) from exc
    if not isinstance(payload, dict):
        raise ReportValidationError(
            "invalid_capacity_manifest",
            "容量排名 sidecar 顶层必须是对象",
            section="s5",
        )
    _validate_capacity_manifest_payload(payload, report_date)
    return payload


def load_new_high_structure_manifest(
    manifest_path: str | os.PathLike[str], report_date: str
) -> dict:
    """读取并校验前复权滚动新高结构 sidecar。"""

    path = Path(manifest_path)
    if not path.is_file():
        raise ReportValidationError(
            "missing_new_high_manifest",
            f"缺少滚动新高 sidecar：{path.name}",
            section="s5",
        )
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ReportValidationError(
            "invalid_new_high_manifest",
            f"滚动新高 sidecar 无法读取：{exc}",
            section="s5",
        ) from exc
    if not isinstance(payload, dict):
        raise ReportValidationError(
            "invalid_new_high_manifest",
            "滚动新高 sidecar 顶层必须是对象",
            section="s5",
        )
    _validate_new_high_manifest_payload(payload, report_date)
    return payload


def load_index_intraday_manifest(
    manifest_path: str | os.PathLike[str], report_date: str, *, visual_context: dict | None = None
) -> dict:
    """读取并校验六指数15/30/60分钟结构 sidecar。"""

    path = Path(manifest_path)
    if not path.is_file():
        raise ReportValidationError(
            "missing_index_intraday_manifest",
            f"缺少指数分钟结构 sidecar：{path.name}",
            section="s1",
        )
    try:
        source_bytes = path.read_bytes()
        payload = json.loads(source_bytes.decode("utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ReportValidationError(
            "invalid_index_intraday_manifest",
            f"指数分钟结构 sidecar 无法读取：{exc}",
            section="s1",
        ) from exc
    if not isinstance(payload, dict):
        raise ReportValidationError(
            "invalid_index_intraday_manifest",
            "指数分钟结构 sidecar 顶层必须是对象",
            section="s1",
        )
    context = _checked_visual_context(visual_context, report_date)
    fact_date = context['fact_date']
    if (context['status'] == 'complete' and fact_date != report_date and
            payload.get('report_date') == fact_date and payload.get('as_of') == fact_date):
        # Explicit archive path only: validate the untouched fact-day source first,
        # then bind its review envelope. Never overwrite the source receipt/date.
        _validate_index_intraday_manifest_payload(payload, fact_date)
        payload = dict(payload, report_date=report_date, visual_context=context,
                       source_report_date=fact_date, source_manifest_sha256=hashlib.sha256(source_bytes).hexdigest())
    _validate_index_intraday_manifest_payload(payload, report_date)
    return payload


def _index_intraday_manifest_error(message: str) -> ReportValidationError:
    return ReportValidationError(
        "invalid_index_intraday_manifest", message, section="s1"
    )


def _manifest_finite_number(row: Mapping[str, object], key: str) -> float:
    try:
        value = float(row.get(key))
    except (TypeError, ValueError) as exc:
        raise _index_intraday_manifest_error(f"分钟结构 {key} 不是有效数值") from exc
    if not math.isfinite(value):
        raise _index_intraday_manifest_error(f"分钟结构 {key} 不是有限数值")
    return value


def _index_intraday_position(left: float, right: float) -> str:
    if math.isclose(left, right, rel_tol=1e-10, abs_tol=1e-10):
        return "equal"
    return "above" if left > right else "below"


def _validate_index_intraday_row_semantics(
    raw: Mapping[str, object], report_date: str
) -> None:
    numbers = {
        key: _manifest_finite_number(raw, key)
        for key in (
            "close", "ma5", "ma10", "ma20", "dif", "dea", "hist",
            "swing_high", "swing_low",
        )
    }
    if any(numbers[key] <= 0 for key in ("close", "ma5", "ma10", "ma20", "swing_high", "swing_low")):
        raise _index_intraday_manifest_error("分钟结构价格与均线必须为正数")
    for window in (5, 10, 20):
        if raw.get(f"close_vs_ma{window}") != _index_intraday_position(
            numbers["close"], numbers[f"ma{window}"]
        ):
            raise _index_intraday_manifest_error("分钟结构收盘与均线位置关系矛盾")

    if numbers["dif"] > 0 and numbers["dea"] > 0:
        expected_axis = "above"
    elif numbers["dif"] < 0 and numbers["dea"] < 0:
        expected_axis = "below"
    else:
        expected_axis = "mixed"
    if raw.get("macd_axis") != expected_axis:
        raise _index_intraday_manifest_error("分钟结构 MACD 零轴状态与 DIF/DEA 矛盾")
    if not math.isclose(
        numbers["hist"],
        numbers["dif"] - numbers["dea"],
        rel_tol=0.0,
        abs_tol=0.000002,
    ):
        raise _index_intraday_manifest_error("分钟结构 MACD 柱与 DIF/DEA 不对账")
    if not numbers["swing_low"] <= numbers["close"] <= numbers["swing_high"]:
        raise _index_intraday_manifest_error("分钟结构收盘不在近30根高低区间内")

    last_bar = datetime.fromisoformat(f"{report_date} 15:00")
    earliest_allowed = last_bar - timedelta(days=60)
    time_fields = ("swing_high_at", "swing_low_at")
    parsed_times: dict[str, datetime] = {}
    for key in time_fields:
        value = str(raw.get(key) or "")
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}", value):
            raise _index_intraday_manifest_error("分钟结构高低点时间格式无效")
        parsed_times[key] = datetime.fromisoformat(value)
        if not earliest_allowed <= parsed_times[key] <= last_bar:
            raise _index_intraday_manifest_error("分钟结构高低点时间超出近30根合理边界")

    sample_count = int(raw["sample_count"])
    for key in ("bars_since_golden_cross", "bars_since_dead_cross"):
        value = raw.get(key)
        if value is not None and value >= sample_count:
            raise _index_intraday_manifest_error("分钟结构交叉距今根数超过样本窗")

    points = raw.get("bottom_divergence_points")
    if not isinstance(points, list):
        raise _index_intraday_manifest_error("分钟结构底背离点必须是列表")
    parsed_points: list[datetime] = []
    for point in points:
        value = str(point or "")
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}", value):
            raise _index_intraday_manifest_error("分钟结构底背离点时间无效")
        parsed = datetime.fromisoformat(value)
        if not earliest_allowed <= parsed <= last_bar:
            raise _index_intraday_manifest_error("分钟结构底背离点超出近30根合理边界")
        parsed_points.append(parsed)
    if parsed_points != sorted(set(parsed_points)):
        raise _index_intraday_manifest_error("分钟结构底背离点必须按时间递增且不重复")


def _validate_index_intraday_manifest_payload(payload: dict, report_date: str) -> None:
    try:
        context = _checked_visual_context(payload.get('visual_context'), report_date)
        fact_date = context['fact_date'] or report_date
    except (ValueError, TypeError) as exc:
        raise _index_intraday_manifest_error(str(exc)) from exc
    status = payload.get("status")
    rows = payload.get("rows")
    errors = payload.get("errors")
    generated_at = str(payload.get("generated_at") or "")
    try:
        datetime.fromisoformat(generated_at)
    except ValueError as exc:
        raise _index_intraday_manifest_error("分钟结构 generated_at 无效") from exc
    if (
        payload.get("schema") != INDEX_INTRADAY_MANIFEST_SCHEMA
        or payload.get("generator") != "build_index_intraday_manifest.py"
        or payload.get("report_date") != report_date
        or payload.get("as_of") != fact_date
        or (context["status"] != "complete" and status != "failed")
        or payload.get("source") != "pytdx:get_index_bars"
        or payload.get("index_count") != len(INDEX_INTRADAY_INDEXES)
        or payload.get("periods") != list(INDEX_INTRADAY_PERIODS)
        or payload.get("expected_rows") != INDEX_INTRADAY_EXPECTED_ROWS
        or status not in {"complete", "partial", "failed"}
        or not isinstance(rows, list)
        or not isinstance(errors, list)
        or any(not isinstance(item, str) or not item.strip() for item in errors)
    ):
        raise _index_intraday_manifest_error("分钟结构 sidecar schema、日期或状态无效")
    if payload.get("row_count") != len(rows):
        raise _index_intraday_manifest_error("分钟结构 row_count 与 rows 不一致")
    if payload.get("complete") is not (status == "complete"):
        raise _index_intraday_manifest_error("分钟结构 complete 与 status 不一致")
    if (
        (status == "complete" and (len(rows) != INDEX_INTRADAY_EXPECTED_ROWS or errors))
        or (status == "partial" and not (0 < len(rows) < INDEX_INTRADAY_EXPECTED_ROWS and errors))
        or (status == "failed" and (rows or not errors))
    ):
        raise _index_intraday_manifest_error("分钟结构状态与行数/错误列表不一致")

    expected_order = [
        (index_id, period)
        for index_id in INDEX_INTRADAY_INDEXES
        for period in INDEX_INTRADAY_PERIODS
    ]
    actual_order: list[tuple[str, str]] = []
    for raw in rows:
        if not isinstance(raw, Mapping):
            raise _index_intraday_manifest_error("分钟结构数据行必须是对象")
        index_id = str(raw.get("index_id") or "")
        period = str(raw.get("period") or "")
        identity = INDEX_INTRADAY_INDEXES.get(index_id)
        period_meta = INDEX_INTRADAY_PERIOD_META.get(period)
        if identity is None or period_meta is None:
            raise _index_intraday_manifest_error("分钟结构指数或周期身份不受支持")
        pair = (index_id, period)
        if pair in actual_order:
            raise _index_intraday_manifest_error("分钟结构指数/周期重复")
        actual_order.append(pair)
        if (
            raw.get("index_name") != identity[0]
            or raw.get("tdx_market") != identity[1]
            or raw.get("tdx_code") != identity[2]
            or raw.get("proxy_note") != identity[3]
            or raw.get("category") != period_meta[0]
            or raw.get("requested_count") != period_meta[1]
            or not isinstance(raw.get("sample_count"), int)
            or raw.get("sample_count") < period_meta[1]
            or raw.get("last_bar_at") != f"{fact_date} 15:00"
            or raw.get("close_vs_ma5") not in {"above", "below", "equal"}
            or raw.get("close_vs_ma10") not in {"above", "below", "equal"}
            or raw.get("close_vs_ma20") not in {"above", "below", "equal"}
            or raw.get("macd_axis") not in {"above", "below", "mixed"}
            or raw.get("hist_momentum") not in {"contracting", "expanding", "flat"}
            or not isinstance(raw.get("bottom_divergence"), bool)
            or not isinstance(raw.get("bottom_divergence_points"), list)
            or not str(raw.get("source_node") or "").strip()
        ):
            raise _index_intraday_manifest_error("分钟结构数据行身份或枚举字段无效")
        for key in (
            "close", "ma5", "ma10", "ma20", "dif", "dea", "hist",
            "swing_high", "swing_low",
        ):
            _manifest_finite_number(raw, key)
        for key in ("bars_since_golden_cross", "bars_since_dead_cross"):
            value = raw.get(key)
            if value is not None and (not isinstance(value, int) or value < 0):
                raise _index_intraday_manifest_error("分钟结构交叉距今根数无效")
        for key in ("swing_high_at", "swing_low_at"):
            try:
                datetime.fromisoformat(str(raw.get(key) or ""))
            except ValueError as exc:
                raise _index_intraday_manifest_error("分钟结构高低点时间无效") from exc
        points = raw.get("bottom_divergence_points")
        if raw.get("bottom_divergence") is True and len(points) != 2:
            raise _index_intraday_manifest_error("底背离为真时必须保留两个确认低点")
        if raw.get("bottom_divergence") is False and points:
            raise _index_intraday_manifest_error("底背离为假时不得保留伪确认点")
        _validate_index_intraday_row_semantics(raw, fact_date)

    filtered_expected = [item for item in expected_order if item in actual_order]
    if actual_order != filtered_expected:
        raise _index_intraday_manifest_error("分钟结构行必须按固定指数与15/30/60顺序排列")
    if status == "complete" and actual_order != expected_order:
        raise _index_intraday_manifest_error("完整分钟结构必须覆盖固定18组")


def _index_intraday_number_attr(value: object) -> str:
    number = float(value)
    rendered = f"{number:.6f}".rstrip("0").rstrip(".")
    return rendered if rendered not in {"-0", ""} else "0"


def _index_intraday_row_attrs(row: Mapping[str, object]) -> dict[str, str]:
    return {
        "data-index-id": str(row["index_id"]),
        "data-period": str(row["period"]),
        "data-tdx-market": str(row["tdx_market"]),
        "data-tdx-code": str(row["tdx_code"]),
        "data-last-bar-at": str(row["last_bar_at"]),
        "data-status": "ok",
        "data-close": _index_intraday_number_attr(row["close"]),
        "data-ma5": _index_intraday_number_attr(row["ma5"]),
        "data-ma10": _index_intraday_number_attr(row["ma10"]),
        "data-ma20": _index_intraday_number_attr(row["ma20"]),
        "data-close-vs-ma5": str(row["close_vs_ma5"]),
        "data-close-vs-ma10": str(row["close_vs_ma10"]),
        "data-close-vs-ma20": str(row["close_vs_ma20"]),
        "data-dif": _index_intraday_number_attr(row["dif"]),
        "data-dea": _index_intraday_number_attr(row["dea"]),
        "data-hist": _index_intraday_number_attr(row["hist"]),
        "data-macd-axis": str(row["macd_axis"]),
        "data-bars-since-golden-cross": (
            "" if row["bars_since_golden_cross"] is None
            else str(row["bars_since_golden_cross"])
        ),
        "data-bars-since-dead-cross": (
            "" if row["bars_since_dead_cross"] is None
            else str(row["bars_since_dead_cross"])
        ),
        "data-hist-momentum": str(row["hist_momentum"]),
        "data-swing-high": _index_intraday_number_attr(row["swing_high"]),
        "data-swing-high-at": str(row["swing_high_at"]),
        "data-swing-low": _index_intraday_number_attr(row["swing_low"]),
        "data-swing-low-at": str(row["swing_low_at"]),
        "data-bottom-divergence": (
            "true" if row["bottom_divergence"] else "false"
        ),
        "data-bottom-divergence-points": "|".join(
            str(item) for item in row["bottom_divergence_points"]
        ),
        "data-source-node": str(row["source_node"]),
    }


def _validate_index_intraday_manifest_match(
    parser: _ReportParser, payload: Mapping[str, object]
) -> None:
    contracts = parser.structured_contracts["data-index-intraday-structure"]
    verdicts = parser.structured_contracts["data-index-intraday-verdict"]
    if len(contracts) != 1:
        raise ReportValidationError(
            "index_intraday_manifest_mismatch",
            "HTML 缺少唯一指数分钟结构模块",
            section="s1",
        )
    block = contracts[0]
    rows = list(payload["rows"])
    expected_value = "v1" if rows else "missing-data"
    expected_status = str(payload["status"])
    if (
        block.value != expected_value
        or block.attrs.get("data-source-status") != expected_status
        or block.attrs.get("data-row-count") != str(len(rows))
        or block.attrs.get("data-as-of") != payload.get("as_of")
    ):
        raise ReportValidationError(
            "index_intraday_manifest_mismatch",
            "HTML 指数分钟结构状态或覆盖数与 sidecar 不一致",
            section="s1",
        )
    if (
        len(verdicts) != 1
        or re.sub(r"\s+", "", "".join(verdicts[0].rendered_text))
        != re.sub(r"\s+", "", _index_intraday_verdict_text(payload))
    ):
        raise ReportValidationError(
            "index_intraday_manifest_mismatch",
            "HTML 默认可见分钟结构裁决与 sidecar 不一致",
            section="s1",
        )
    html_rows = [
        row for row in block.rows if row.attrs.get("data-index-id")
    ]
    if len(html_rows) != len(rows):
        raise ReportValidationError(
            "index_intraday_manifest_mismatch",
            "HTML 指数分钟结构行数与 sidecar 不一致",
            section="s1",
        )
    for html_row, manifest_row in zip(html_rows, rows):
        expected_attrs = _index_intraday_row_attrs(manifest_row)
        visible = re.sub(r"\s+", "", "".join(html_row.rendered_text))
        if (
            any(html_row.attrs.get(key) != value for key, value in expected_attrs.items())
            or visible != _index_intraday_expected_row_text(manifest_row)
        ):
            raise ReportValidationError(
                "index_intraday_manifest_mismatch",
                "HTML 指数分钟结构逐行元数据或可见正文与 sidecar 不一致",
                section="s1",
            )


def _validate_capacity_manifest_payload(payload: dict, report_date: str) -> None:
    if (
        payload.get("schema") != CAPACITY_MANIFEST_SCHEMA
        or payload.get("report_date") != report_date
        or not _valid_date(str(payload.get("as_of") or ""))
        or str(payload.get("as_of")) > report_date
        or payload.get("status") not in CAPACITY_SOURCE_STATUSES
        or payload.get("rank_metric") != "daily.amount"
        or payload.get("generator") != "build_capacity_manifest.py"
        or not isinstance(payload.get("rows"), list)
    ):
        raise ReportValidationError(
            "invalid_capacity_manifest",
            "容量排名 sidecar 的 schema、日期、状态或排名口径无效",
            section="s5",
        )
    complete = payload.get("complete") is True
    if complete != (payload.get("status") == "complete"):
        raise ReportValidationError(
            "invalid_capacity_manifest",
            "容量排名 sidecar 的 complete 与 status 不一致",
            section="s5",
        )
    rows = payload["rows"]
    if not complete:
        if rows or not payload.get("errors"):
            raise ReportValidationError(
                "invalid_capacity_manifest",
                "不完整 sidecar 不得携带资格行，且必须记录 errors",
                section="s5",
            )
        return

    universe = payload.get("market_universe_count")
    reference_count = payload.get("market_reference_count")
    market_coverage = payload.get("market_coverage")
    industry_coverage = payload.get("industry_coverage")
    directions = payload.get("directions")
    trade_dates = payload.get("rank_trade_dates")
    as_of_day = date_type.fromisoformat(payload["as_of"])
    report_day = date_type.fromisoformat(report_date)
    if (
        not isinstance(universe, int)
        or universe < CAPACITY_MIN_UNIVERSE
        or not isinstance(reference_count, int)
        or reference_count < CAPACITY_MIN_UNIVERSE
        or not isinstance(market_coverage, (int, float))
        or not 0.90 <= float(market_coverage) <= 1.05
        or abs(float(market_coverage) - universe / reference_count) > 0.00001
        or not isinstance(industry_coverage, (int, float))
        or not 0.90 <= float(industry_coverage) <= 1.0
        or not str(payload.get("market_source") or "").strip()
        or not str(payload.get("market_reference_source") or "").strip()
        or not str(payload.get("direction_source") or "").strip()
        or not str(payload.get("calendar_source") or "").strip()
        or not isinstance(directions, list)
        or not 1 <= len(directions) <= 3
        or not isinstance(trade_dates, list)
        or len(trade_dates) != 5
        or any(not _valid_date(str(item)) for item in trade_dates)
        or sorted(set(trade_dates)) != trade_dates
        or trade_dates[-1] != payload["as_of"]
        or (report_day - as_of_day).days > CAPACITY_MAX_REPORT_LAG_DAYS
    ):
        raise ReportValidationError(
            "invalid_capacity_manifest",
            "完整 sidecar 必须保留全市场、方向成员和最近 5 个开放日证据",
            section="s5",
        )
    trade_days = [date_type.fromisoformat(str(item)) for item in trade_dates]
    if any(item.weekday() >= 5 for item in trade_days) or any(
        (later - earlier).days > CAPACITY_MAX_TRADE_GAP_DAYS
        for earlier, later in zip(trade_days, trade_days[1:])
    ):
        raise ReportValidationError(
            "invalid_capacity_manifest",
            "容量 sidecar 的最近 5 个开放日不得含周末或异常断档",
            section="s5",
        )
    direction_ids: list[str] = []
    for item in directions:
        if (
            not isinstance(item, dict)
            or not str(item.get("id") or "").strip()
            or not isinstance(item.get("member_count"), int)
            or item["member_count"] < 1
        ):
            raise ReportValidationError(
                "invalid_capacity_manifest",
                "sidecar 方向必须带唯一 id 与正成员数",
                section="s5",
            )
        direction_ids.append(str(item["id"]))
    if len(set(direction_ids)) != len(direction_ids):
        raise ReportValidationError(
            "invalid_capacity_manifest",
            "sidecar 方向 id 不得重复",
            section="s5",
        )

    seen_codes: set[str] = set()
    for row in rows:
        if not isinstance(row, dict):
            raise ReportValidationError(
                "invalid_capacity_manifest",
                "sidecar 资格行必须是对象",
                section="s5",
            )
        code = str(row.get("ts_code") or "").upper()
        direction = str(row.get("direction") or "")
        tier = row.get("tier")
        market_rank = row.get("market_rank")
        direction_rank = row.get("direction_rank")
        top50_days = row.get("top50_days")
        qualified = (
            tier == "core"
            and isinstance(market_rank, int)
            and 1 <= market_rank <= 30
        ) or (
            tier == "candidate"
            and isinstance(market_rank, int)
            and 31 <= market_rank <= 50
        )
        if (
            not CAPACITY_CODE_RE.fullmatch(code)
            or code in seen_codes
            or direction not in direction_ids
            or not qualified
            or not isinstance(direction_rank, int)
            or not 1 <= direction_rank <= 2
            or not isinstance(top50_days, int)
            or not 0 <= top50_days <= 5
            or market_rank > universe
        ):
            raise ReportValidationError(
                "invalid_capacity_manifest",
                "sidecar 资格行不符合容量阈值或元数据契约",
                section="s5",
            )
        seen_codes.add(code)


def _validate_capacity_manifest_match(
    parser: _ReportParser, manifest: dict
) -> None:
    rows = manifest["rows"]
    if manifest["complete"] and rows:
        if len(parser.capacity_tables) != 1:
            raise ReportValidationError(
                "capacity_manifest_mismatch",
                "sidecar 有合格项时 s5 必须输出容量表",
                section="s5",
            )
        table = parser.capacity_tables[0]
        if (
            table.attrs.get("data-as-of") != manifest["as_of"]
            or table.attrs.get("data-source-status") != "complete"
            or table.attrs.get("data-rank-source") != manifest["rank_metric"]
            or table.attrs.get("data-universe-count")
            != str(manifest["market_universe_count"])
        ):
            raise ReportValidationError(
                "capacity_manifest_mismatch",
                "容量表来源日、完整性、口径或 universe 与 sidecar 不一致",
                section="s5",
            )
        html_rows = {
            row.attrs["data-code"].upper(): row for row in table.rows
        }
        manifest_rows = {row["ts_code"].upper(): row for row in rows}
        if set(html_rows) != set(manifest_rows):
            raise ReportValidationError(
                "capacity_manifest_mismatch",
                "容量表必须完整展示 sidecar 选定方向内全部合格项",
                section="s5",
            )
        for code, expected in manifest_rows.items():
            html_row = html_rows[code]
            actual = html_row.attrs
            expected_attrs = {
                "data-direction": str(expected["direction"]),
                "data-tier": str(expected["tier"]),
                "data-market-rank": str(expected["market_rank"]),
                "data-direction-rank": str(expected["direction_rank"]),
                "data-top50-days": str(expected["top50_days"]),
            }
            if any(actual.get(key) != value for key, value in expected_attrs.items()):
                raise ReportValidationError(
                    "capacity_manifest_mismatch",
                    f"{code} 的容量排名元数据与 sidecar 不一致",
                    section="s5",
                )
            visible = _capacity_visible_fields(html_row)
            expected_name = re.sub(r"\s+", "", str(expected.get("name") or ""))
            if visible.get("name") != expected_name:
                raise ReportValidationError(
                    "capacity_manifest_mismatch",
                    f"{code} 的可见名称与 sidecar 不一致",
                    section="s5",
                )
            if visible.get("amount_text"):
                try:
                    amount_token = f"{float(expected['amount_yi']):.2f}亿"
                except (KeyError, TypeError, ValueError):
                    amount_token = ""
                if not amount_token or amount_token not in visible["amount_text"]:
                    raise ReportValidationError(
                        "capacity_manifest_mismatch",
                        f"{code} 的可见成交额与 sidecar 不一致",
                        section="s5",
                    )
        return

    if len(parser.capacity_none_states) != 1:
        raise ReportValidationError(
            "capacity_manifest_mismatch",
            "sidecar 无合格项或数据不完整时必须输出对应结构化状态",
            section="s5",
        )
    state = parser.capacity_none_states[0]
    expected_mode = "none" if manifest["complete"] else "missing-data"
    if (
        state.attrs.get("data-capacity-health") != expected_mode
        or state.attrs.get("data-as-of") != manifest["as_of"]
        or state.attrs.get("data-source-status") != manifest["status"]
    ):
        raise ReportValidationError(
            "capacity_manifest_mismatch",
            "s5 结构化状态与 sidecar 完整性不一致",
            section="s5",
        )


def _new_high_manifest_error(message: str) -> ReportValidationError:
    return ReportValidationError(
        "invalid_new_high_manifest", message, section="s5"
    )


def _validate_new_high_manifest_payload(payload: dict, report_date: str) -> None:
    status = payload.get("status")
    as_of = str(payload.get("as_of") or "")
    if (
        payload.get("schema") != NEW_HIGH_MANIFEST_SCHEMA
        or payload.get("generator") != "build_new_high_structure_manifest.py"
        or payload.get("report_date") != report_date
        or not _valid_date(as_of)
        or as_of > report_date
        or status not in CAPACITY_SOURCE_STATUSES
        or payload.get("basis") != "rolling-adjusted-high"
        or payload.get("windows") != [60, 120, 250]
    ):
        raise _new_high_manifest_error(
            "滚动新高 sidecar 的 schema、生成器、日期、状态或窗口口径无效"
        )

    complete = payload.get("complete") is True
    if complete != (status == "complete"):
        raise _new_high_manifest_error(
            "滚动新高 sidecar 的 complete 与 status 不一致"
        )
    if not complete:
        empty_fields = (
            "counts",
            "sectors",
            "representatives",
            "current_codes",
            "previous_codes",
            "trade_dates",
            "daily_market_counts",
        )
        if (
            any(payload.get(key) for key in empty_fields)
            or payload.get("market_count") not in {0, None}
            or not isinstance(payload.get("errors"), list)
            or not payload["errors"]
        ):
            raise _new_high_manifest_error(
                "不完整滚动新高 sidecar 不得携带结果，且必须记录 errors"
            )
        return

    prev_as_of = str(payload.get("prev_as_of") or "")
    trade_dates = payload.get("trade_dates")
    market_count = payload.get("market_count")
    reference_count = payload.get("market_reference_count")
    market_coverage = payload.get("market_coverage")
    industry_coverage = payload.get("industry_coverage")
    daily_market_counts = payload.get("daily_market_counts")
    daily_market_coverage_min = payload.get("daily_market_coverage_min")
    report_day = date_type.fromisoformat(report_date)
    as_of_day = date_type.fromisoformat(as_of)
    if (
        not _valid_date(prev_as_of)
        or prev_as_of >= as_of
        or (report_day - as_of_day).days > CAPACITY_MAX_REPORT_LAG_DAYS
        or not isinstance(trade_dates, list)
        or len(trade_dates) != 251
        or any(not _valid_date(str(day)) for day in trade_dates)
        or trade_dates != sorted(set(trade_dates))
        or trade_dates[-1] != as_of
        or trade_dates[-2] != prev_as_of
        or not isinstance(market_count, int)
        or market_count < CAPACITY_MIN_UNIVERSE
        or not isinstance(reference_count, int)
        or reference_count < CAPACITY_MIN_UNIVERSE
        or not isinstance(market_coverage, (int, float))
        or not 0.90 <= float(market_coverage) <= 1.05
        or abs(float(market_coverage) - market_count / reference_count) > 0.000001
        or not isinstance(industry_coverage, (int, float))
        or not 0.90 <= float(industry_coverage) <= 1.0
        or not isinstance(daily_market_counts, dict)
        or set(daily_market_counts) != set(trade_dates)
        or any(
            type(daily_market_counts.get(day)) is not int
            or daily_market_counts[day] < CAPACITY_MIN_UNIVERSE
            or daily_market_counts[day] / reference_count < 0.90
            for day in trade_dates
        )
        or not isinstance(daily_market_coverage_min, (int, float))
        or abs(
            float(daily_market_coverage_min)
            - min(daily_market_counts[day] / reference_count for day in trade_dates)
        )
        > 0.000001
    ):
        raise _new_high_manifest_error(
            "完整滚动新高 sidecar 必须保留 251 个开放日、双日锚点及全市场覆盖证据"
        )
    parsed_trade_dates = [date_type.fromisoformat(str(day)) for day in trade_dates]
    if any(day.weekday() >= 5 for day in parsed_trade_dates) or any(
        (later - earlier).days > NEW_HIGH_MAX_TRADE_GAP_DAYS
        for earlier, later in zip(parsed_trade_dates, parsed_trade_dates[1:])
    ):
        raise _new_high_manifest_error(
            "滚动新高 sidecar 的开放日脊柱不得含周末或异常断档"
        )

    counts = payload.get("counts")
    current_codes = payload.get("current_codes")
    previous_codes = payload.get("previous_codes")
    if not all(isinstance(item, dict) for item in (counts, current_codes, previous_codes)):
        raise _new_high_manifest_error("滚动新高计数与代码集必须是对象")
    expected_keys = {"60", "120", "250"}
    if any(set(item) != expected_keys for item in (counts, current_codes, previous_codes)):
        raise _new_high_manifest_error("滚动新高计数与代码集必须完整覆盖 60/120/250 日")

    current_sets: dict[str, set[str]] = {}
    previous_sets: dict[str, set[str]] = {}
    current_values: list[int] = []
    previous_values: list[int] = []
    for window in ("60", "120", "250"):
        count = counts[window]
        current_list = current_codes[window]
        previous_list = previous_codes[window]
        if (
            not isinstance(count, dict)
            or any(type(count.get(key)) is not int for key in ("current", "previous", "delta"))
            or count["current"] < 0
            or count["previous"] < 0
            or count["delta"] != count["current"] - count["previous"]
            or not isinstance(current_list, list)
            or not isinstance(previous_list, list)
        ):
            raise _new_high_manifest_error(f"{window} 日新高计数或增量无效")
        normalized_current = [str(code).upper() for code in current_list]
        normalized_previous = [str(code).upper() for code in previous_list]
        if (
            any(not CAPACITY_CODE_RE.fullmatch(code) for code in normalized_current + normalized_previous)
            or len(set(normalized_current)) != len(normalized_current)
            or len(set(normalized_previous)) != len(normalized_previous)
            or len(normalized_current) != count["current"]
            or len(normalized_previous) != count["previous"]
        ):
            raise _new_high_manifest_error(
                f"{window} 日新高代码集必须唯一、规范且与计数一致"
            )
        current_sets[window] = set(normalized_current)
        previous_sets[window] = set(normalized_previous)
        current_values.append(count["current"])
        previous_values.append(count["previous"])
    if not (
        current_values[0] >= current_values[1] >= current_values[2]
        and previous_values[0] >= previous_values[1] >= previous_values[2]
        and current_sets["250"] <= current_sets["120"] <= current_sets["60"]
        and previous_sets["250"] <= previous_sets["120"] <= previous_sets["60"]
    ):
        raise _new_high_manifest_error(
            "60/120/250 日新高计数和代码集必须随窗口扩大单调不增"
        )

    current_60 = current_sets["60"]
    previous_60 = previous_sets["60"]
    overlap = len(current_60 & previous_60)
    expected_retention = round(overlap / len(previous_60) * 100, 2) if previous_60 else None
    expected_turnover = round((len(current_60) - overlap) / len(current_60) * 100, 2) if current_60 else None
    if (
        payload.get("sixty_day_overlap") != overlap
        or payload.get("sixty_day_retention_pct") != expected_retention
        or payload.get("sixty_day_turnover_pct") != expected_turnover
    ):
        raise _new_high_manifest_error("60 日名单延续/换手必须由双日代码集确定性计算")

    sectors = payload.get("sectors")
    sector_cr3 = payload.get("sector_cr3_pct")
    if not isinstance(sectors, list) or not isinstance(sector_cr3, (int, float)):
        raise _new_high_manifest_error("60 日行业结构或 CR3 无效")
    seen_industries: set[str] = set()
    sector_total = 0
    for item in sectors:
        if not isinstance(item, dict):
            raise _new_high_manifest_error("行业结构行必须是对象")
        industry = str(item.get("industry") or "").strip()
        count = item.get("count")
        share = item.get("share_pct")
        if (
            not industry
            or industry in seen_industries
            or type(count) is not int
            or count < 1
            or not isinstance(share, (int, float))
            or not 0 <= float(share) <= 100
            or abs(float(share) - round(count / max(1, len(current_60)) * 100, 2)) > 0.001
        ):
            raise _new_high_manifest_error("行业结构名称、计数或占比无效")
        seen_industries.add(industry)
        sector_total += count
    expected_cr3 = round(sum(item["count"] for item in sectors[:3]) / max(1, len(current_60)) * 100, 2)
    if (
        sector_total != len(current_60)
        or abs(float(sector_cr3) - expected_cr3) > 0.001
        or (not current_60 and (sectors or float(sector_cr3) != 0.0))
    ):
        raise _new_high_manifest_error("行业家数合计或 CR3 与 60 日新高集合不一致")

    representatives = payload.get("representatives")
    if not isinstance(representatives, list) or len(representatives) != min(5, len(current_60)):
        raise _new_high_manifest_error("代表票必须覆盖最多 5 个 60 日新高高成交标的")
    seen_representatives: set[str] = set()
    previous_amount: float | None = None
    for item in representatives:
        if not isinstance(item, dict):
            raise _new_high_manifest_error("代表票行必须是对象")
        code = str(item.get("ts_code") or "").upper()
        amount = item.get("amount_yi")
        windows = item.get("windows")
        expected_windows = [
            int(window) for window in ("60", "120", "250") if code in current_sets[window]
        ]
        if (
            code not in current_60
            or code in seen_representatives
            or not str(item.get("name") or "").strip()
            or not str(item.get("industry") or "").strip()
            or not isinstance(amount, (int, float))
            or float(amount) < 0
            or not isinstance(item.get("pct_chg"), (int, float))
            or windows != expected_windows
            or (previous_amount is not None and float(amount) > previous_amount)
        ):
            raise _new_high_manifest_error("代表票代码、可见字段、窗口或成交额排序无效")
        seen_representatives.add(code)
        previous_amount = float(amount)

    sources = payload.get("sources")
    if (
        not isinstance(sources, dict)
        or any(not str(sources.get(key) or "").strip() for key in ("quote", "adj_factor", "calendar", "industry"))
        or payload.get("errors") != []
    ):
        raise _new_high_manifest_error("完整滚动新高 sidecar 必须保留非空来源且不得带 errors")


def _validate_new_high_manifest_match(
    parser: _ReportParser, manifest: dict
) -> None:
    contracts = parser.structured_contracts["data-new-high-structure"]
    verdicts = [item for item in contracts if item.value == "verdict"]
    blocks = [item for item in contracts if item.value != "verdict"]
    if len(verdicts) != 1 or len(blocks) != 1:
        raise ReportValidationError(
            "new_high_manifest_mismatch",
            "滚动新高 sidecar 必须对应唯一结构数据块",
            section="s5",
        )
    block = blocks[0]
    current_counts = [
        manifest.get("counts", {}).get(str(window), {}).get("current", 0)
        for window in (60, 120, 250)
    ]
    expected_mode = (
        "v1"
        if manifest["complete"] and any(current_counts)
        else "none"
        if manifest["complete"]
        else "missing-data"
    )
    expected_status = "complete" if manifest["complete"] else manifest["status"]
    if (
        block.value != expected_mode
        or block.attrs.get("data-as-of") != manifest["as_of"]
        or block.attrs.get("data-source-status") != expected_status
    ):
        raise ReportValidationError(
            "new_high_manifest_mismatch",
            "滚动新高结构状态、来源日或完整性与 sidecar 不一致",
            section="s5",
        )
    verdict_text = re.sub(r"\s+", "", "".join(verdicts[0].rendered_text))
    if expected_mode != "v1":
        required_terms = (
            ("0/0/0", "无符合", "无新高")
            if expected_mode == "none"
            else ("无法判定", "数据不完整")
        )
        if not any(term in verdict_text for term in required_terms):
            raise ReportValidationError(
                "new_high_manifest_mismatch",
                "滚动新高裁决必须明确对应 sidecar 的无结果或数据缺失状态",
                section="s5",
            )
        return

    expected_attrs = {
        "data-prev-as-of": str(manifest["prev_as_of"]),
        "data-market-count": str(manifest["market_count"]),
        "data-basis": str(manifest["basis"]),
    }
    for window in (60, 120, 250):
        item = manifest["counts"][str(window)]
        expected_attrs[f"data-current-{window}-count"] = str(item["current"])
        expected_attrs[f"data-prev-{window}-count"] = str(item["previous"])
    if any(block.attrs.get(key) != value for key, value in expected_attrs.items()):
        raise ReportValidationError(
            "new_high_manifest_mismatch",
            "滚动新高表的日期、市场覆盖或双日计数与 sidecar 不一致",
            section="s5",
        )

    compact_text = re.sub(r"\s+", "", "".join(block.rendered_text))
    current_token = "/".join(str(value) for value in current_counts)
    previous_token = "/".join(
        str(manifest["counts"][str(window)]["previous"])
        for window in (60, 120, 250)
    )
    cr3_token = f"{float(manifest['sector_cr3_pct']):.1f}%"
    if (
        current_token not in compact_text
        or previous_token not in compact_text
        or cr3_token not in compact_text
        or current_token not in verdict_text
    ):
        raise ReportValidationError(
            "new_high_manifest_mismatch",
            "滚动新高裁决或表格的可见双日计数/CR3 与 sidecar 不一致",
            section="s5",
        )
    overlap_token = f"重合{manifest['sixty_day_overlap']}"
    retention_value = manifest["sixty_day_retention_pct"]
    turnover_value = manifest["sixty_day_turnover_pct"]
    retention_token = (
        "延续率—"
        if retention_value is None
        else f"延续率{float(retention_value):.2f}%"
    )
    turnover_token = (
        "换手率—"
        if turnover_value is None
        else f"换手率{float(turnover_value):.2f}%"
    )
    if any(
        token not in compact_text
        for token in (overlap_token, retention_token, turnover_token)
    ):
        raise ReportValidationError(
            "new_high_manifest_mismatch",
            "滚动新高表未展示 sidecar 的 60 日名单延续/换手",
            section="s5",
        )
    for item in manifest["sectors"][:3]:
        if str(item["industry"]) not in compact_text:
            raise ReportValidationError(
                "new_high_manifest_mismatch",
                "滚动新高表未展示 sidecar 的 60 日行业 Top3",
                section="s5",
            )
    for item in manifest["representatives"]:
        if re.sub(r"\s+", "", str(item["name"])) not in compact_text:
            raise ReportValidationError(
                "new_high_manifest_mismatch",
                "滚动新高表未展示 sidecar 的代表票",
                section="s5",
            )


def _largest_section(metrics: ReportMetrics, field_name: str) -> str:
    return max(
        metrics.sections,
        key=lambda section: getattr(metrics.sections[section], field_name),
    )


def validate_report(
    html: str,
    *,
    followup_db_path: str | os.PathLike[str] | None = None,
    capacity_manifest: dict | None = None,
    new_high_manifest: dict | None = None,
    index_intraday_manifest: dict | None = None,
    exposure_context: ExposureValidationContext | None = None,
    board_break_report: str | None = None,
    sector_adjustment_risk: dict | None = None,
    sector_increment: dict | None = None,
    trend_review_evidence: dict | None = None,
    style_market_effect: dict | None = None,
    visual_identity_sources: dict | None = None,
    strong_stock_feedback: dict | None = None,
    strong_stock_history: dict | None = None,
    sector_core_linkage: dict | None = None,
    index_repair: dict | None = None,
    theme_launch: dict | None = None,
    theme_feedback: dict | None = None,
    market_snapshot: dict | None = None,
    visual_context: dict | None = None,
    teacher_anchors: dict | None = None,
    wave_evidence_report: dict | None = None,
    market_strength_report: dict | None = None,
    zhong_prefix_effect: dict | None = None,
) -> ReportMetrics:
    """校验结构、Claim、折叠证据、边界声明及双层预算。"""

    parser = _parse_report(html)
    report_date = next(item[3] for item in parser.schema_hosts)
    expected_context = _checked_visual_context(visual_context, report_date)
    fact_date = _market_fact_date(report_date, visual_context)
    if parser.visual_context is not None and parser.visual_context != expected_context:
        raise ReportValidationError('invalid_visual_context', '图形日期须与独立核验的交易日历一致')
    if parser.visual_context is None and visual_context is not None:
        raise ReportValidationError('invalid_visual_context', '缺少图形日期上下文')
    if index_intraday_manifest and index_intraday_manifest.get('status') != 'failed':
        if index_intraday_manifest.get('as_of') != (expected_context['fact_date'] or report_date):
            raise ReportValidationError('invalid_visual_context', '分钟事实日不是已核验的最近开放日')
    _validate_exposure_context(parser, report_date, exposure_context)
    metrics = parser.metrics()
    # 模板原文和16项答案独立计量，必须与官方静态资源及受控答案逐字对账。
    # 既有正文/证据预算不变，chunk内容不能借用这部分容量。
    scripts_path = str(_repo_root() / "scripts")
    if scripts_path not in sys.path:
        sys.path.insert(0, scripts_path)
    if followup_db_path is not None or "data-market-followup=" in html:
        from services.market_followup.report import review_fragment
        expected_followup, _ = review_fragment(fact_date, followup_db_path)
        found = re.findall(r'<details\b[^>]*\bdata-market-followup\s*=', html, re.I)
        home = re.search(r"""<section\b[^>]*\bid=["']s2["'][^>]*>(.*?)</section>""", html, re.S | re.I)
        if len(found) != int(bool(expected_followup)) or (expected_followup and (not home or expected_followup not in home.group(1))):
            raise ReportValidationError("market_followup_mismatch", "盘面跟踪须与事实日来源重算一致且只在②出现一次", section="s2")
    from services.review_identity_flows import build_identity_flows
    identity_blocks = re.findall(r'<script\b[^>]*\bid=["\x27]review-identity-data["\x27][^>]*>(.*?)</script>', html, re.S | re.I)
    if identity_blocks:
        try:
            if len(identity_blocks) != 1:
                raise ValueError('身份图形证据重复')
            identity_payload = json.loads(identity_blocks[0])
            expected_identity = build_identity_flows(new_high_manifest, visual_identity_sources, report_date, visual_context=visual_context, market_snapshot=market_snapshot)
            if identity_payload != expected_identity:
                raise ValueError('身份图形须与正式新高名单及双日逐股原始来源重算结果一致；有效梯队须显式提供visual_identity_sources')
        except (ValueError, TypeError) as exc:
            raise ReportValidationError('invalid_visual_identity', str(exc), section='s3') from exc
    from services.review_teacher_anchors import validate as validate_teacher_anchors, render as render_teacher_anchors
    try:
        validate_teacher_anchors(html, report_date, teacher_anchors)
        for marker in ('data-teacher-core-anchors', 'data-teacher-index-levels'):
            blocks = parser.structured_contracts[marker]
            if len(blocks) != 1 or blocks[0].section != 'teachers':
                raise ValueError('两项老师观察必须唯一归属老师章节')
    except ValueError as exc:
        raise ReportValidationError('invalid_teacher_anchors', str(exc), section='teachers') from exc
    teacher_parser = _ReportParser()
    teacher_parser.feed('<article id="report-document"><section id="teachers">'+render_teacher_anchors(teacher_anchors, report_date)+'</section></article>')
    teacher_metrics = teacher_parser.metrics()
    teacher_kinds = {"teacher-anchor", "teacher-level"}
    actual_teacher_kinds = [item.kind for item in parser.evidences if item.kind in teacher_kinds]
    expected_teacher_kinds = [item.kind for item in teacher_parser.evidences if item.kind in teacher_kinds]
    if actual_teacher_kinds != expected_teacher_kinds:
        raise ReportValidationError('invalid_teacher_anchors', '默认展开只适用于核验后的两张老师观察表', section='teachers')
    if teacher_metrics.evidence_chars > 8000 or teacher_metrics.evidence_rows > 40:
        raise ReportValidationError('teacher_evidence_budget_exceeded', '老师观察独立证据预算为8000字/40行；须精简重复表述，不得删除来源条件', section='teachers')
    from services.review_templates import validated_fragments
    try:
        verified_templates = validated_fragments(html, report_date, hidden_classes=CSS_HIDDEN_CLASSES)
    except ValueError as exc:
        raise ReportValidationError("invalid_review_template", str(exc), section="s2") from exc
    template_parser = _ReportParser()
    template_parser.feed('<article id="report-document"><section id="s2">' + verified_templates + '</section></article>')
    template_metrics = template_parser.metrics()
    low_price_block = parser.structured_contracts["data-style-low-price-effect"][0]
    if low_price_block.attrs.get("data-as-of") != report_date and style_market_effect is None:
        raise ReportValidationError("invalid_style_low_price_effect", "历史低价股统计须提供已核验休市窗口及来源", section="s4")
    if style_market_effect is not None:
        expected_low_price = _ReportParser()
        expected_low_price.feed(_render_style_low_price_effect(style_market_effect, report_date))
        source_low_price = expected_low_price.structured_contracts["data-style-low-price-effect"][0]
        normalize_low = lambda b: re.sub(r"\s+", "", "".join(b.rendered_text))
        if (low_price_block.attrs != source_low_price.attrs
                or low_price_block.evidence_metadata != source_low_price.evidence_metadata
                or normalize_low(low_price_block) != normalize_low(source_low_price)):
            raise ReportValidationError("style_low_price_source_mismatch", "低价股显示与事实日来源不一致", section="s4")
    repair_metrics = None
    repair_blocks = parser.structured_contracts['data-index-repair']
    if repair_blocks or index_repair is not None:
        from services.market_timing.index_repair import render_html as render_repair, MARKER as REPAIR_MARKER
        from analyzers.strong_stock_feedback import html_signature
        try:
            if index_repair is None or index_repair['context'] != expected_context:
                raise ValueError('缺口来源与报告事实日历不符')
            expected_repair = render_repair(index_repair, report_date)[0]
        except (ValueError, KeyError, TypeError) as exc:
            raise ReportValidationError('index_repair_source_mismatch', str(exc), section='s1') from exc
        if (len(repair_blocks) != 1 or repair_blocks[0].section != 's1'
                or repair_blocks[0].tag != 'div' or repair_blocks[0].default_hidden
                or repair_blocks[0].value != report_date
                or html_signature(html, REPAIR_MARKER) != html_signature(expected_repair, REPAIR_MARKER)):
            raise ReportValidationError('index_repair_source_mismatch', '指数缺口修复须在①唯一展示且与来源一致', section='s1')
        repair_parser = _ReportParser()
        repair_parser.feed('<article id="report-document"><section id="s1">'+expected_repair+'</section></article>')
        repair_metrics = repair_parser.metrics()
    repair_chars = repair_metrics.evidence_chars if repair_metrics else 0
    repair_visible = repair_metrics.visible_chars if repair_metrics else 0
    volume_metrics = None
    theme_chars = theme_tables = theme_rows = 0
    theme_blocks = parser.structured_contracts['data-theme-launch']
    if theme_blocks or theme_launch is not None:
        from analyzers.theme_launch import render_html as render_theme, MARKER as THEME_MARKER
        from analyzers.strong_stock_feedback import html_signature
        expected_theme = render_theme(theme_launch, report_date)[0]
        if (theme_launch is None or len(theme_blocks) != 1
                or theme_blocks[0].section != 's2' or theme_blocks[0].tag != 'div'
                or theme_blocks[0].default_hidden or theme_blocks[0].value != report_date
                or html_signature(html, THEME_MARKER) != html_signature(expected_theme, THEME_MARKER)):
            raise ReportValidationError('theme_launch_source_mismatch', '题材启动证据须在②唯一出现且与同日来源一致', section='s2')
        theme_parser = _ReportParser()
        theme_parser.feed('<article id="report-document"><section id="s2">'+expected_theme+'</section></article>')
        theme_metrics = theme_parser.metrics()
        theme_chars, theme_tables, theme_rows = theme_metrics.evidence_chars, theme_metrics.evidence_tables, theme_metrics.evidence_rows
        from analyzers.theme_volume_context import render_html as render_volume_context
        from analyzers.theme_launch import _view as theme_view
        volume_parser = _ReportParser()
        volume_parser.feed('<article id="report-document"><section id="s2">'+render_volume_context(theme_view(theme_launch, report_date)[0])+'</section></article>')
        volume_metrics = volume_parser.metrics()
    theme_feedback_chars = theme_feedback_tables = theme_feedback_rows = 0
    feedback_blocks = parser.structured_contracts['data-theme-feedback']
    if feedback_blocks or theme_feedback is not None:
        from analyzers.theme_feedback import render_html as render_theme_feedback, MARKER as FEEDBACK_MARKER
        from analyzers.strong_stock_feedback import html_signature
        expected_feedback = render_theme_feedback(theme_feedback, report_date, current_launch=theme_launch)[0]
        if (theme_feedback is None or len(feedback_blocks) != 1
                or feedback_blocks[0].section != 's2' or feedback_blocks[0].tag != 'div'
                or feedback_blocks[0].default_hidden or feedback_blocks[0].value != report_date
                or html_signature(html, FEEDBACK_MARKER) != html_signature(expected_feedback, FEEDBACK_MARKER)):
            raise ReportValidationError('theme_feedback_source_mismatch', '同题材次日反馈须在②唯一出现且与只读来源一致', section='s2')
        feedback_parser = _ReportParser()
        feedback_parser.feed('<article id="report-document"><section id="s2">'+expected_feedback+'</section></article>')
        feedback_metrics = feedback_parser.metrics()
        theme_feedback_chars, theme_feedback_tables, theme_feedback_rows = feedback_metrics.evidence_chars, feedback_metrics.evidence_tables, feedback_metrics.evidence_rows
    linkage_chars = linkage_tables = linkage_rows = 0
    linkage_blocks = parser.structured_contracts["data-sector-core-linkage"]
    if linkage_blocks or sector_core_linkage is not None:
        from analyzers.sector_core_linkage import render_html as render_linkage, MARKER
        from analyzers.strong_stock_feedback import html_signature
        expected_linkage = render_linkage(sector_core_linkage, report_date)[0]
        if (sector_core_linkage is None or len(linkage_blocks) != 1
                or linkage_blocks[0].section != 's2' or linkage_blocks[0].tag != 'div'
                or linkage_blocks[0].default_hidden or linkage_blocks[0].value != report_date
                or html_signature(html, MARKER) != html_signature(expected_linkage, MARKER)):
            raise ReportValidationError('sector_core_linkage_source_mismatch', '核心联动须在②唯一出现且与只读来源一致', section='s2')
        linkage_parser = _ReportParser()
        linkage_parser.feed('<article id="report-document"><section id="s2">'+expected_linkage+'</section></article>')
        linkage_metrics = linkage_parser.metrics()
        linkage_chars, linkage_tables, linkage_rows = linkage_metrics.evidence_chars, linkage_metrics.evidence_tables, linkage_metrics.evidence_rows
    wave_chars = 0
    wave_blocks = parser.structured_contracts["data-wave-evidence"]
    if wave_blocks or wave_evidence_report is not None:
        from services.emotion_leader.wave_evidence import render_html as render_wave, MARKER as WAVE_MARKER
        from analyzers.strong_stock_feedback import html_signature
        expected_wave = render_wave(wave_evidence_report, fact_date)[0]
        if (len(wave_blocks) != 1 or wave_blocks[0].section != 's3'
                or wave_blocks[0].tag != 'div' or wave_blocks[0].default_hidden
                or wave_blocks[0].value != fact_date
                or html_signature(html, WAVE_MARKER) != html_signature(expected_wave, WAVE_MARKER)):
            raise ReportValidationError('wave_evidence_source_mismatch', '波段证据卡须在③唯一出现且与同日来源一致', section='s3')
        wave_parser = _ReportParser()
        wave_parser.feed('<article id="report-document"><section id="s3">'+expected_wave+'</section></article>')
        wave_chars = wave_parser.metrics().evidence_chars
    zhong_chars = zhong_rows = zhong_tables = 0
    zhong_blocks = parser.structured_contracts["data-zhong-prefix-effect"]
    if zhong_blocks or zhong_prefix_effect is not None:
        from analyzers.zhong_prefix_effect import render_html as render_zhong, MARKER as ZHONG_MARKER
        from analyzers.strong_stock_feedback import html_signature
        expected_zhong = render_zhong(zhong_prefix_effect, report_date)[0]
        if (zhong_prefix_effect is None or len(zhong_blocks) != 1 or zhong_blocks[0].section != 's4'
                or zhong_blocks[0].tag != 'div' or zhong_blocks[0].default_hidden
                or zhong_blocks[0].value != report_date
                or html_signature(html, ZHONG_MARKER) != html_signature(expected_zhong, ZHONG_MARKER)):
            raise ReportValidationError('zhong_prefix_source_mismatch', '中字头统计须在④唯一出现且与来源重算一致', section='s4')
        zhong_parser = _ReportParser()
        zhong_parser.feed('<article id="report-document"><section id="s4">'+expected_zhong+'</section></article>')
        zhong_metrics = zhong_parser.metrics()
        zhong_chars, zhong_rows, zhong_tables = zhong_metrics.evidence_chars, zhong_metrics.evidence_rows, zhong_metrics.evidence_tables
    strength_chars = strength_rows = strength_tables = 0
    strength_blocks = parser.structured_contracts["data-market-strength"]
    if strength_blocks or market_strength_report is not None:
        from analyzers.market_strength_report import render_html as render_strength, MARKER as STRENGTH_MARKER
        from analyzers.strong_stock_feedback import html_signature
        expected_strength = render_strength(market_strength_report, fact_date)[0] if market_strength_report is not None else ''
        if (market_strength_report is None or len(strength_blocks) != 1 or strength_blocks[0].section != 's2'
                or strength_blocks[0].tag != 'div' or strength_blocks[0].default_hidden
                or strength_blocks[0].value != fact_date
                or html_signature(html, STRENGTH_MARKER) != html_signature(expected_strength, STRENGTH_MARKER)):
            raise ReportValidationError('market_strength_source_mismatch', '涨跌广度须在②唯一出现且与同日来源一致', section='s2')
        strength_parser = _ReportParser()
        strength_parser.feed('<article id="report-document"><section id="s2">'+expected_strength+'</section></article>')
        strength_metrics = strength_parser.metrics()
        strength_chars, strength_rows, strength_tables = strength_metrics.evidence_chars, strength_metrics.evidence_rows, strength_metrics.evidence_tables
    strong_metrics = None
    strong_blocks = parser.structured_contracts["data-strong-stock-feedback"]
    history_blocks = parser.structured_contracts["data-strong-feedback-history"]
    if history_blocks or strong_stock_history is not None:
        if (strong_stock_history is None or len(history_blocks) != 1
                or history_blocks[0].section != 's3' or history_blocks[0].tag != 'div'
                or history_blocks[0].default_hidden or history_blocks[0].value != fact_date):
            raise ReportValidationError('invalid_strong_feedback_history', '历史分组须在③唯一出现且有同日来源', section='s3')
        # 下方整个外层模块的来源签名包含历史子模块，结合全局唯一检查确保其不能移到外层之外。
    if strong_blocks or strong_stock_feedback is not None or strong_stock_history is not None:
        from analyzers.strong_stock_feedback import render_html as render_strong_feedback, html_signature as strong_signature
        expected_strong = render_strong_feedback(strong_stock_feedback, fact_date, history=strong_stock_history)[0]
        if (len(strong_blocks) != 1 or strong_blocks[0].section != 's3'
                or strong_blocks[0].default_hidden or strong_blocks[0].tag != 'div'
                or strong_signature(html) != strong_signature(expected_strong)):
            raise ReportValidationError('strong_stock_feedback_source_mismatch', '昨日涨停反馈必须唯一、位于③且与同日快照逐字一致', section='s3')
        # 只给完整匹配来源的官方折叠表增加预算；chunk或篡改后的表不能借用。
        strong_parser = _ReportParser()
        strong_parser.feed('<article id="report-document"><section id="s3">'+expected_strong+'</section></article>')
        strong_metrics = strong_parser.metrics()
    strong_chars = strong_metrics.evidence_chars if strong_metrics else 0
    strong_tables = strong_metrics.evidence_tables if strong_metrics else 0
    strong_rows = strong_metrics.evidence_rows if strong_metrics else 0
    trend_evidence_blocks = parser.structured_contracts["data-trend-review-evidence"]
    trend_evidence_rows = trend_evidence_chars = trend_evidence_tables = 0
    if trend_evidence_blocks or trend_review_evidence is not None:
        if len(trend_evidence_blocks) != 1:
            raise ReportValidationError("invalid_trend_review_evidence", "趋势复盘证据必须恰好一处", section="s5")
        block = trend_evidence_blocks[0]
        if block.section != "s5" or block.default_hidden or block.value != report_date:
            raise ReportValidationError("invalid_trend_review_evidence", "趋势复盘证据位置/日期非法", section="s5")
        if trend_review_evidence is not None:
            from services.trend_leader.review_evidence import render as render_trend_review_evidence, structure as trend_evidence_structure
            expected = _ReportParser()
            expected_html = render_trend_review_evidence(trend_review_evidence, report_date)[0]
            expected.feed(expected_html)
            source = expected.structured_contracts["data-trend-review-evidence"][0]
            normalize = lambda b: re.sub(r"\s+", "", "".join(b.rendered_text))
            if (normalize(block) != normalize(source)
                    or trend_evidence_structure(html) != trend_evidence_structure(expected_html)):
                raise ReportValidationError("trend_review_evidence_source_mismatch", "趋势证据与同日快照不一致", section="s5")
            # 仅为已对账的官方证据模块增加容量，正文预算保持不变。
            trend_evidence_rows = len(source.rows)
            trend_evidence_chars = len(normalize(source))
            trend_evidence_tables = 1 if source.rows else 0
    increment_blocks = parser.structured_contracts["data-sector-increment"]
    increment_rows = increment_chars = 0
    if increment_blocks or sector_increment is not None:
        if len(increment_blocks) != 1:
            raise ReportValidationError("invalid_sector_increment", "板块增量归因必须恰好一处", section="s2")
        increment = increment_blocks[0]
        if increment.section != "s2" or increment.default_hidden or increment.value != report_date:
            raise ReportValidationError("invalid_sector_increment", "板块增量归因位置/日期非法", section="s2")
        if sector_increment is not None:
            from analyzers.sector_increment import render_html as render_sector_increment
            expected_increment = _ReportParser()
            expected_increment.feed(render_sector_increment(sector_increment, report_date)[0])
            source_increment = expected_increment.structured_contracts["data-sector-increment"][0]
            normalize = lambda block: re.sub(r"\s+", "", "".join(block.rendered_text))
            if normalize(increment) != normalize(source_increment):
                raise ReportValidationError("sector_increment_source_mismatch", "板块增量显示与同日证据不一致", section="s2")
            # 仅给已对账的官方全行业表预留证据行预算，chunk自建表不可借用。
            increment_rows = len(source_increment.rows) if len(source_increment.rows) > 11 else 0
            if increment_rows:
                # Only the verified, folded all-industry table has this allowance;
                # prose and arbitrary chunk tables retain their original budgets.
                increment_chars = sum(len(normalize(row)) for row in source_increment.rows)
    risk_blocks = parser.structured_contracts["data-sector-adjustment-risk"]
    risk_rows = 0
    if risk_blocks:
        if len(risk_blocks) != 1:
            raise ReportValidationError("invalid_sector_adjustment_risk", "板块调整风险模块重复", section="s2")
        risk = risk_blocks[0]
        if (risk.section != "s2" or risk.default_hidden or risk.tag != "div" or risk.value != "v1"
                or not _valid_date(risk.attrs.get("data-as-of", ""))
                or risk.attrs.get("data-as-of", "") > report_date
                or risk.attrs.get("data-reviewed-through") != report_date
                or (risk.attrs.get("data-as-of") != report_date and sector_adjustment_risk is None)
                or risk.attrs.get("data-source-status") not in {"complete", "partial", "source_failed", "skipped"}
                or len(risk.rows) > 29):
            raise ReportValidationError("invalid_sector_adjustment_risk", "板块风险位置、日期、覆盖状态或行数非法", section="s2")
        risk_rows = len(risk.rows)
        if sector_adjustment_risk is not None:
            from services.sector_adjustment_risk.renderer import render as render_sector_risk
            expected_risk = _ReportParser()
            expected_risk.feed(render_sector_risk(sector_adjustment_risk, report_date)[0])
            source = expected_risk.structured_contracts["data-sector-adjustment-risk"][0]
            if (risk.attrs != source.attrs or
                    re.sub(r"\s+", "", "".join(risk.rendered_text)) != re.sub(r"\s+", "", "".join(source.rendered_text))):
                raise ReportValidationError("sector_adjustment_risk_source_mismatch", "板块风险显示与同日证据不一致", section="s2")
    # 两张自动趋势图各最多20行来源数据+1行表头，单独预留，原有证据预算仍为400行。
    trend_rows = 0
    trend_names = ("data-board-feedback-trend", "data-core-feedback-trend")
    if any(parser.structured_contracts[name] for name in trend_names):
        for name in trend_names:
            blocks = parser.structured_contracts[name]
            if len(blocks) != 1:
                raise ReportValidationError("invalid_feedback_trend", "两类反馈趋势必须各出现一次", section="s3")
            block = blocks[0]
            if block.section != "s3" or block.default_hidden or block.attrs.get("data-as-of") != report_date:
                raise ReportValidationError("invalid_feedback_trend", "反馈趋势必须在③默认可见且日期一致", section="s3")
            if block.value == "missing-data" and block.tag == "p":
                continue
            dates = [row.attrs.get("data-source-date", "") for row in block.rows if row.attrs.get("data-source-date")]
            if (block.value != "v1" or block.tag != "figure" or not 1 <= len(dates) <= 20
                    or len(block.rows) != len(dates) + 1 or dates != sorted(set(dates))
                    or any(not _valid_date(day) or day > report_date for day in dates)
                    or block.attrs.get("data-source-status") not in {"complete", "partial"}):
                raise ReportValidationError("invalid_feedback_trend", "反馈趋势日期或数据行非法", section="s3")
            trend_rows += len(block.rows)
    if board_break_report is not None:
        # 对账同一读取快照，不重新取数，也不允许把正文和元数据一起改成另一份排名。
        expected = _ReportParser()
        expected.feed(_render_board_break_ranking(
            _parse_board_break_ranking(board_break_report, fact_date), fact_date
        ))
        actual_contract = parser.structured_contracts["data-board-break-ranking"][0]
        expected_contract = expected.structured_contracts["data-board-break-ranking"][0]
        signature = lambda block: (block.tag, block.value, block.attrs,
                                   re.sub(r"\s+", "", "".join(block.rendered_text)))
        if signature(actual_contract) != signature(expected_contract):
            raise ReportValidationError("board_break_ranking_source_mismatch",
                                        "断板反包排名与同日报告不一致", section="s3")
    if capacity_manifest is not None:
        _validate_capacity_manifest_payload(capacity_manifest, report_date)
        _validate_capacity_manifest_match(parser, capacity_manifest)
    if new_high_manifest is not None:
        _validate_new_high_manifest_payload(new_high_manifest, report_date)
        _validate_new_high_manifest_match(parser, new_high_manifest)
    if index_intraday_manifest is not None:
        _validate_index_intraday_manifest_payload(
            index_intraday_manifest, report_date
        )
        _validate_index_intraday_manifest_match(
            parser, index_intraday_manifest
        )
    checks = (
        (
            metrics.tldr_chars > TLDR_CHAR_LIMIT,
            "tldr_chars_exceeded",
            "tldr",
            f"速览 {metrics.tldr_chars} 字，硬上限 {TLDR_CHAR_LIMIT}",
        ),
        (
            metrics.visible_chars > VISIBLE_CHAR_LIMIT + template_metrics.visible_chars + repair_visible + (volume_metrics.visible_chars if volume_metrics else 0),
            "visible_chars_exceeded",
            _largest_section(metrics, "visible_chars"),
            f"正文 {metrics.visible_chars} 字，硬上限 {VISIBLE_CHAR_LIMIT}",
        ),
        (
            metrics.visible_tables > VISIBLE_TABLE_LIMIT + (volume_metrics.visible_tables if volume_metrics else 0),
            "visible_tables_exceeded",
            _largest_section(metrics, "visible_tables"),
            f"正文 {metrics.visible_tables} 张表，硬上限 {VISIBLE_TABLE_LIMIT}",
        ),
        (
            metrics.visible_rows > VISIBLE_ROW_LIMIT + (volume_metrics.visible_rows if volume_metrics else 0),
            "visible_rows_exceeded",
            _largest_section(metrics, "visible_rows"),
            f"正文 {metrics.visible_rows} 行，硬上限 {VISIBLE_ROW_LIMIT}",
        ),
        (
            metrics.evidence_chars > EVIDENCE_CHAR_LIMIT + repair_chars + trend_evidence_chars + template_metrics.evidence_chars + increment_chars + strong_chars + linkage_chars + theme_chars + theme_feedback_chars + teacher_metrics.evidence_chars + wave_chars + strength_chars + zhong_chars,
            "evidence_chars_exceeded",
            _largest_section(metrics, "evidence_chars"),
            f"证据层 {metrics.evidence_chars} 字，硬上限 {EVIDENCE_CHAR_LIMIT}",
        ),
        (
            metrics.evidence_tables > EVIDENCE_TABLE_LIMIT + trend_evidence_tables + strong_tables + linkage_tables + theme_tables + theme_feedback_tables + teacher_metrics.evidence_tables + strength_tables + zhong_tables,
            "evidence_tables_exceeded",
            _largest_section(metrics, "evidence_tables"),
            f"证据层 {metrics.evidence_tables} 张表，硬上限 {EVIDENCE_TABLE_LIMIT}",
        ),
        (
            metrics.evidence_rows > EVIDENCE_ROW_LIMIT + trend_rows + risk_rows + increment_rows + trend_evidence_rows + strong_rows + linkage_rows + theme_rows + theme_feedback_rows + teacher_metrics.evidence_rows + strength_rows + zhong_rows,
            "evidence_rows_exceeded",
            _largest_section(metrics, "evidence_rows"),
            f"证据层 {metrics.evidence_rows} 行，硬上限 {EVIDENCE_ROW_LIMIT}+趋势来源{trend_rows}行+板块风险{risk_rows}行+行业增额{increment_rows}行",
        ),
    )
    for failed, code, section, message in checks:
        if failed:
            raise ReportValidationError(
                code, message, section=section, metrics=metrics
            )
    return metrics


JS = r"""
(function(){
  document.documentElement.classList.remove('no-js');
  var bar=document.querySelector('.reading-progress');
  function prog(){var h=document.documentElement,max=h.scrollHeight-h.clientHeight;
    bar.style.transform='scaleX('+(max>0?h.scrollTop/max:0)+')';}
  addEventListener('scroll',prog,{passive:true});prog();

  document.querySelectorAll('.report-document table').forEach(function(t){
    if(t.closest('.table-scroll-region'))return;
    var shell=document.createElement('div');shell.className='table-scroll-shell';
    var region=document.createElement('div');region.className='table-scroll-region';
    region.setAttribute('tabindex','0');
    if(t.rows.length>18)region.classList.add('table-scroll-region--long');
    var hint=document.createElement('p');hint.className='table-scroll-hint';hint.textContent='表格可横向滚动 →';
    t.parentNode.insertBefore(shell,t);shell.appendChild(hint);shell.appendChild(region);region.appendChild(t);
  });

  var links=[].slice.call(document.querySelectorAll('.reader-sidebar a, .mobile-chapters a'));
  var ids=links.map(function(a){return a.getAttribute('href').slice(1);})
               .filter(function(v,i,arr){return arr.indexOf(v)===i;});
  var secs=ids.map(function(id){return document.getElementById(id);}).filter(Boolean);
  function setCurrent(id){links.forEach(function(a){
    if(a.getAttribute('href')==='#'+id)a.setAttribute('aria-current','location');
    else a.removeAttribute('aria-current');});}
  if('IntersectionObserver' in window){
    var io=new IntersectionObserver(function(es){
      es.forEach(function(e){if(e.isIntersecting)setCurrent(e.target.id);});
    },{rootMargin:'-15% 0px -70% 0px'});
    secs.forEach(function(s){io.observe(s);});
  }else if(ids.length){setCurrent(ids[0]);}

  var btt=document.querySelector('.back-to-top');
  addEventListener('scroll',function(){btt.classList.toggle('show',scrollY>600);},{passive:true});
  btt.addEventListener('click',function(){scrollTo({top:0,behavior:'smooth'});});

  var allDetails=[].slice.call(document.querySelectorAll('details'));
  var evidence=allDetails.filter(function(d){return d.classList.contains('evidence');});
  var evidenceButton=document.querySelector('.evidence-toggle');
  var autoOpened=new Set();
  function syncEvidenceButton(){
    var allOpen=evidence.length>0&&evidence.every(function(d){return d.open;});
    evidenceButton.textContent=allOpen?'收起证据':'展开证据';
    evidenceButton.setAttribute('aria-expanded',allOpen?'true':'false');
    evidenceButton.disabled=evidence.length===0;
  }
  allDetails.forEach(function(d){
    var summary=d.firstElementChild;
    if(summary&&summary.tagName==='SUMMARY')summary.addEventListener('click',function(){
      if(d.hasAttribute('data-search-opened')){
        d.removeAttribute('data-search-opened');autoOpened.delete(d);}
    });
    d.addEventListener('toggle',syncEvidenceButton);
  });
  evidenceButton.addEventListener('click',function(){
    var open=!(evidence.length>0&&evidence.every(function(d){return d.open;}));
    restoreSearchEvidence();
    evidence.forEach(function(d){d.removeAttribute('data-search-opened');d.open=open;});
    syncEvidenceButton();
  });
  syncEvidenceButton();

  var input=document.querySelector('.reader-search input');
  var count=document.querySelector('.search-controls span');
  var prev=document.querySelector('[data-dir="prev"]'),next=document.querySelector('[data-dir="next"]');
  var doc=document.querySelector('.report-document');
  var hits=[],cur=-1,timer=null;
  function restoreSearchEvidence(){
    autoOpened.forEach(function(d){
      if(d.hasAttribute('data-search-opened')){
        d.open=false;d.removeAttribute('data-search-opened');}
    });
    autoOpened.clear();
    syncEvidenceButton();
  }
  function clear(restore){
    doc.querySelectorAll('.search-hit').forEach(function(m){
      var p=m.parentNode;p.replaceChild(document.createTextNode(m.textContent),m);p.normalize();});
    hits=[];cur=-1;count.textContent='';
    if(restore)restoreSearchEvidence();
  }
  function walk(node,q,out){
    if(node.nodeType===3){
      var txt=node.nodeValue,lo=txt.toLowerCase(),i=lo.indexOf(q);
      if(i<0)return;
      var frag=document.createDocumentFragment(),pos=0;
      while(i>=0){
        frag.appendChild(document.createTextNode(txt.slice(pos,i)));
        var m=document.createElement('mark');m.className='search-hit';
        m.textContent=txt.slice(i,i+q.length);frag.appendChild(m);out.push(m);
        pos=i+q.length;i=lo.indexOf(q,pos);}
      frag.appendChild(document.createTextNode(txt.slice(pos)));
      node.parentNode.replaceChild(frag,node);
    }else if(node.nodeType===1&&!/^(SCRIPT|STYLE|MARK)$/.test(node.tagName)){
      [].slice.call(node.childNodes).forEach(function(c){walk(c,q,out);});}}
  function openAncestors(node){
    var d=node.closest('details');
    while(d){
      if(!d.open){
        d.setAttribute('data-search-opened','true');d.open=true;autoOpened.add(d);}
      d=d.parentElement?d.parentElement.closest('details'):null;
    }
    syncEvidenceButton();
  }
  function activate(index){
    if(!hits.length)return;
    if(cur>=0)hits[cur].removeAttribute('data-active');
    cur=index;var m=hits[cur];openAncestors(m);m.setAttribute('data-active','true');
    m.scrollIntoView({block:'center',behavior:'smooth'});
    count.textContent=(cur+1)+' / '+hits.length;
  }
  function go(d){if(hits.length)activate((cur+d+hits.length)%hits.length);}
  function run(){
    clear(true);
    var q=input.value.trim().toLowerCase();
    if(q.length<2)return;
    walk(doc,q,hits);
    count.textContent=hits.length?'1 / '+hits.length:'0 项';
    if(hits.length)activate(0);
  }
  input.addEventListener('input',function(){clearTimeout(timer);timer=setTimeout(run,300);});
  input.addEventListener('keydown',function(e){
    if(e.key==='Enter'){e.preventDefault();go(e.shiftKey?-1:1);}});
  prev.addEventListener('click',function(){go(-1);});
  next.addEventListener('click',function(){go(1);});
})();
"""


def _chunk_path(tmp_dir: Path, report_date: str, chunk: str) -> Path:
    return tmp_dir / f"b{report_date}_{chunk}.html"


class _FxHistoryParser(HTMLParser):
    """只提取已落盘复盘中的人民币即期/掉期结构化属性。"""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.in_fx_table = False
        self.current: dict[str, object] | None = None
        self.tables: list[dict[str, object]] = []

    def handle_starttag(
        self, tag: str, attrs_list: list[tuple[str, str | None]]
    ) -> None:
        attrs = {key.lower(): (value or "") for key, value in attrs_list}
        if tag.lower() == "table" and attrs.get("data-rmb-fx-observation") == "v1":
            self.in_fx_table = True
            self.current = {"attrs": attrs, "rows": []}
            self.tables.append(self.current)
            return
        if tag.lower() == "tr" and self.in_fx_table and self.current is not None:
            rows = self.current["rows"]
            assert isinstance(rows, list)
            rows.append(attrs)

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() == "table" and self.in_fx_table:
            self.in_fx_table = False
            self.current = None


def _finite_float(value: object) -> float | None:
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    return result if math.isfinite(result) else None


def _nonnegative_int(value: object) -> int | None:
    if isinstance(value, bool):
        return None
    try:
        result = int(value)
    except (TypeError, ValueError):
        return None
    return result if result >= 0 else None


def _extract_fx_legs(html: str, report_date: str) -> tuple[dict[str, dict[str, float]], str, str]:
    parser = _FxHistoryParser()
    try:
        parser.feed(html)
        parser.close()
    except Exception:
        return {}, "partial", ""
    if len(parser.tables) != 1:
        return {}, "partial", ""
    table = parser.tables[0]
    attrs = table["attrs"]
    rows = table["rows"]
    assert isinstance(attrs, dict) and isinstance(rows, list)
    table_as_of = str(attrs.get("data-as-of", ""))
    if not _valid_date(table_as_of) or table_as_of > report_date:
        return {}, "partial", ""
    source_status = str(attrs.get("data-source-status", "partial"))
    return _fx_legs_from_rows(rows, table_as_of), source_status, table_as_of


def _fx_legs_from_rows(rows: Sequence[Mapping], report_date: str) -> dict[str, dict]:
    """历史 HTML 与原始归档共享逐来源日、身份和时间戳校验。"""
    legs: dict[str, dict] = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        instrument = str(row.get("data-fx-instrument", ""))
        source_date = str(row.get("data-source-date", ""))
        if (
            str(row.get("data-status", "")) not in RMB_FX_AVAILABLE_ROW_STATUSES
            or not _valid_date(source_date)
            or source_date > report_date
        ):
            continue
        if instrument == "spot":
            bid = _finite_float(row.get("data-bid"))
            ask = _finite_float(row.get("data-ask"))
            mid = _finite_float(row.get("data-mid"))
            source_url = urlparse(str(row.get("data-source-url", "")))
            observed_at = _parse_local_datetime(str(row.get("data-observed-at", "")))
            fetched_at = _parse_local_datetime(str(row.get("data-fetched-at", "")))
            if (
                bid is not None
                and ask is not None
                and mid is not None
                and 5.0 < mid < 9.0
                and bid <= mid <= ask
                and math.isclose(mid, (bid + ask) / 2, abs_tol=1e-8)
                and row.get("data-source") == "chinamoney:rfx-sp-quot"
                and row.get("data-price-kind") == "computed_bid_ask_mid"
                and source_url.scheme == "https"
                and source_url.hostname == "www.chinamoney.com.cn"
                and source_url.path.endswith("rfx-sp-quot.json")
                and observed_at is not None
                and fetched_at is not None
                and observed_at.date().isoformat() == source_date
                and fetched_at.date().isoformat() == source_date
                and fetched_at >= observed_at
            ):
                legs.setdefault(source_date, {})["spot_mid"] = mid
        elif instrument == "c-swap-1y":
            forward = _finite_float(row.get("data-forward-rate"))
            swap = _finite_float(row.get("data-swap-point-pips"))
            source_url = urlparse(str(row.get("data-source-url", "")))
            observed_at = _parse_local_datetime(str(row.get("data-observed-at", "")))
            fetched_at = _parse_local_datetime(str(row.get("data-fetched-at", "")))
            if (
                forward is not None
                and swap is not None
                and 5.0 < forward < 9.0
                and abs(swap) <= 10_000
                and row.get("data-source") == "chinamoney:fx-c-swap-fixing"
                and row.get("data-tenor") == "1Y"
                and row.get("data-price-kind") == "c_swap_fixing"
                and str(row.get("data-quote-source")) in {"报价数据", "交易数据"}
                and source_url.scheme == "https"
                and source_url.hostname in {"www.chinamoney.com.cn", "www.chinamoney.org.cn"}
                and source_url.path.endswith("fx-c-sw-curv-USD.CNY.json")
                and observed_at is not None
                and fetched_at is not None
                and observed_at.date().isoformat() == source_date
                and fetched_at.date().isoformat() == source_date
                and fetched_at >= observed_at
            ):
                target = legs.setdefault(source_date, {})
                target["forward_rate"] = forward
                target["swap_point_pips"] = swap
                target["quote_source"] = row["data-quote-source"]
    return legs


def _load_fx_chart_points(
    current_s1_html: str,
    report_date: str,
    archive_dir: str | os.PathLike[str] | None,
    daily_dir: str | os.PathLike[str] | None = None,
) -> tuple[list[_FxChartPoint], str]:
    merged: dict[str, dict[str, float]] = {}
    if archive_dir is not None:
        root = Path(archive_dir)
        if root.is_dir():
            exact_name = re.compile(r"^复盘_(\d{4}-\d{2}-\d{2})\.html$")
            for path in sorted(root.glob("复盘_*.html")):
                match = exact_name.fullmatch(path.name)
                if not match or match.group(1) >= report_date:
                    continue
                try:
                    prior_html = path.read_text(encoding="utf-8")
                except OSError:
                    continue
                legs, _, _ = _extract_fx_legs(prior_html, report_date)
                for source_date, values in legs.items():
                    merged.setdefault(source_date, {}).update(values)

    current_legs, current_status, current_as_of = _extract_fx_legs(
        current_s1_html, report_date
    )
    for source_date, values in current_legs.items():
        merged.setdefault(source_date, {}).update(values)

    if daily_dir is not None:
        import yaml
        # Raw dated snapshots are authoritative where present; never fill an invalid
        # current leg with a formerly valid HTML value from the same archive date.
        paths = sorted(
            path for path in Path(daily_dir).glob("*/post-market.yaml")
            if _valid_date(path.parent.name) and path.parent.name <= report_date
            and date_type.fromisoformat(path.parent.name).weekday() < 5
        )[-(RMB_FX_CHART_MAX_POINTS * 2):]
        for path in paths:
            day = path.parent.name
            merged.pop(day, None)
            merged[day] = {}
            try:
                payload = yaml.load(path.read_text(encoding="utf-8"), Loader=getattr(yaml, "CSafeLoader", yaml.SafeLoader))
                raw = payload.get("raw_data", {}) if isinstance(payload, dict) else {}
                rows = []
                for group, key, instrument in (("forex", "usd_cny", "spot"), ("fx_swaps", "usd_cny_1y", "c-swap-1y")):
                    container = raw.get(group, {}) if isinstance(raw, dict) else {}
                    leg = container.get(key, {}) if isinstance(container, dict) else {}
                    if not isinstance(leg, dict) or leg.get("source_date") != day or leg.get("pair") != "USD/CNY":
                        continue
                    mapping = {"status": "status", "source_date": "source-date", "_source": "source", "_source_url": "source-url", "_fetched_at": "fetched-at", "price_kind": "price-kind", "bid": "bid", "ask": "ask", "mid": "mid", "tenor": "tenor", "quote_source": "quote-source", "forward_rate": "forward-rate", "swap_point_pips": "swap-point-pips"}
                    row = {"data-" + attr: leg.get(field) for field, attr in mapping.items()}
                    row["data-fx-instrument"] = instrument
                    observed = leg.get("snapshot_time" if instrument == "spot" else "fixing_at")
                    # China Money emits .0 seconds; Python 3.9 ISO parsing only
                    # accepts three/six fractional digits. Padding preserves time.
                    if isinstance(observed, str):
                        observed = re.sub(r"\.(\d{1,5})$", lambda m: "." + m.group(1).ljust(6, "0"), observed)
                    row["data-observed-at"] = observed
                    rows.append(row)
                merged[day] = _fx_legs_from_rows(rows, report_date).get(day, {})
            except (OSError, UnicodeError, yaml.YAMLError):
                pass  # Preserve this dated gap rather than a stale HTML substitute.

    # A separately audited historical endpoint can recover missing C-Swap legs.
    # It does not relax same-day snapshot checks, overwrite valid daily facts,
    # or manufacture spot bid/ask mids from a closing price or swap arithmetic.
    if archive_dir is not None:
        scripts_path = str(_repo_root() / "scripts")
        if scripts_path not in sys.path:
            sys.path.insert(0, scripts_path)
        from tools.fx_history import load_recoveries
        for day, values in load_recoveries(Path(archive_dir) / "fx-history", report_date).items():
            target = merged.setdefault(day, {})
            if target.get("forward_rate") is None and target.get("swap_point_pips") is None:
                target.update(values)

    # Only confirmed CNY holidays with no valid observation leave the axis.
    # A valid leg on a listed holiday wins over the static calendar; partial
    # observations must never disappear. Unverified weekdays still break lines.
    merged = {day: values for day, values in merged.items()
              if values or day not in RMB_FX_CNY_HOLIDAYS}
    if merged:
        stop_day = date_type.fromisoformat(report_date)
        day = max(date_type.fromisoformat(min(merged)), stop_day - timedelta(days=30))
        while day <= stop_day:
            if day.weekday() < 5 and day.isoformat() not in RMB_FX_CNY_HOLIDAYS:
                merged.setdefault(day.isoformat(), {})
            day += timedelta(days=1)
    points = [
        _FxChartPoint(source_date=day, spot_mid=values.get("spot_mid"),
                      forward_rate=values.get("forward_rate"),
                      swap_point_pips=values.get("swap_point_pips"),
                      quote_source=values.get("quote_source", "missing"),
                      recovered_at=values.get("recovered_at", ""))
        for day, values in sorted(merged.items())
    ][-RMB_FX_CHART_MAX_POINTS:]
    status = "complete" if points and points[-1].source_date == report_date and all(
        p.spot_mid is not None and p.forward_rate is not None and p.swap_point_pips is not None
        for p in points
    ) else "partial"
    return points, status


def _svg_points(
    values: Sequence[float], *, left: float, top: float, width: float, height: float
) -> tuple[str, list[tuple[float, float]], list[float]]:
    low, high = min(values), max(values)
    padding = max((high - low) * 0.12, max(abs(high), 1.0) * 0.002)
    low -= padding
    high += padding
    span = high - low
    coords: list[tuple[float, float]] = []
    for index, value in enumerate(values):
        x = left + (width * index / max(len(values) - 1, 1))
        y = top + height - ((value - low) / span * height)
        coords.append((x, y))
    return " ".join(f"{x:.1f},{y:.1f}" for x, y in coords), coords, [low + span * i / 4 for i in range(5)]


def _render_fx_chart(
    points: Sequence[_FxChartPoint], report_date: str, source_status: str
) -> str:
    if sum(any(v is not None for v in (p.spot_mid, p.forward_rate)) for p in points) < RMB_FX_CHART_MIN_POINTS:
        return (f'<p data-rmb-fx-chart="missing-data" data-as-of="{escape(report_date)}" '
                'data-source-status="insufficient-history">'
                f'{RMB_FX_CHART_MISSING_TEXT}</p>')
    left, width, height = 78.0, 810.0, 190.0
    rates = [v for p in points for v in (p.spot_mid, p.forward_rate) if v is not None]
    swaps = [p.swap_point_pips for p in points if p.swap_point_pips is not None]
    _, _, rate_ticks = _svg_points(rates, left=left, top=72, width=width, height=height)
    # An absent entire series has no fabricated axis or plotted zero.
    swap_ticks = _svg_points(swaps, left=left, top=356, width=width, height=height)[2] if swaps else []

    def grid(ticks: Sequence[float], top: float, digits: int) -> str:
        return ''.join(
            f'<line class="fx-grid" x1="78" x2="888" y1="{top + height - i * height / 4:.1f}" y2="{top + height - i * height / 4:.1f}"/>'
            f'<text class="fx-axis-label" x="66" y="{top + height - i * height / 4 + 4:.1f}" text-anchor="end">{tick:,.{digits}f}</text>'
            for i, tick in enumerate(ticks))

    def series(field: str, css: str, ticks: Sequence[float], top: float, digits: int,
               baseline: tuple[int, float] | None = None) -> str:
        if not ticks:
            return ''
        parts = []
        prior = None
        latest = None
        for i, point in enumerate(points):
            if baseline is not None and i < baseline[0]:
                continue
            value = getattr(point, field)
            if value is None:
                prior = None
                continue
            if baseline is not None:
                value = (value / baseline[1] - 1) * 100
            origin = '即期' if field == 'spot_mid' else point.quote_source
            x = left + width * i / max(len(points) - 1, 1)
            y = top + height - (value - ticks[0]) / (ticks[-1] - ticks[0]) * height
            dashed = ' stroke-dasharray="6 4"' if origin == '交易数据' else ''
            # Only missing observations break the path. A source transition is
            # an explicitly labelled dashed bridge, never a same-source segment.
            if prior is not None:
                if prior[2] != origin:
                    transition_title = escape(f'{prior[2].removesuffix("数据")}→{origin.removesuffix("数据")}切换')
                    parts.append(
                        f'<polyline class="fx-line {css}" data-source-transition="true" '
                        f'data-source-from="{escape(prior[2])}" data-source-to="{escape(origin)}" '
                        f'data-source-start="{escape(prior[3])}" data-source-end="{escape(point.source_date)}" '
                        f'stroke-dasharray="6 4" points="{prior[0]:.1f},{prior[1]:.1f} {x:.1f},{y:.1f}">'
                        f'<title>{transition_title}</title></polyline>')
                else:
                    parts.append(f'<polyline class="fx-line {css}" data-quote-source="{origin}"{dashed} points="{prior[0]:.1f},{prior[1]:.1f} {x:.1f},{y:.1f}"/>')
            unit = '%' if baseline is not None else ''
            title = escape(f'{point.source_date} {value:.{digits}f}{unit} {origin}')
            if origin == '交易数据':
                parts.append(f'<rect class="fx-dot {css}" data-quote-source="{origin}" x="{x-3.5:.1f}" y="{y-3.5:.1f}" width="7" height="7"><title>{title}</title></rect>')
            else:
                parts.append(f'<circle class="fx-dot {css}" data-quote-source="{origin}" cx="{x:.1f}" cy="{y:.1f}" r="3.5"><title>{title}</title></circle>')
            prior = (x, y, origin, point.source_date)
            latest = (value, y)
        if latest:
            parts.append(f'<text class="fx-latest {css}-text" x="900" y="{latest[1]+4:.1f}">{latest[0]:.{digits}f}{"%" if baseline is not None else ""}</text>')
        return ''.join(parts)

    def latest_label(field: str, title: str, digits: int) -> str:
        point = next((p for p in reversed(points) if getattr(p, field) is not None), None)
        if point is None:
            return f'{title} 未计算'
        origin = '' if field == 'spot_mid' else f'（{point.quote_source}）'
        return f'{title} {point.source_date} {getattr(point, field):.{digits}f}{origin}'

    def value_text(value: float | None, digits: int) -> str:
        if value is None:
            return '未计算'
        return str(int(value)) if digits == 2 and float(value).is_integer() else f'{value:.{digits}f}'

    labels = sorted({0, len(points)//3, 2*len(points)//3, len(points)-1})
    x_labels = ''.join(
        f'<text class="fx-axis-label" x="{left+width*i/(len(points)-1):.1f}" y="{y}" text-anchor="middle">{escape(points[i].source_date[5:])}</text>'
        for i in labels for y in (286, 580))
    rows = ''.join(
        f'<tr data-source-date="{p.source_date}" data-spot-mid="{p.spot_mid if p.spot_mid is not None else ""}" '
        f'data-forward-rate="{p.forward_rate if p.forward_rate is not None else ""}" '
        f'data-swap-point-pips="{p.swap_point_pips if p.swap_point_pips is not None else ""}" data-quote-source="{escape(p.quote_source)}" data-recovered-at="{escape(p.recovered_at)}">'
        f'<td>{p.source_date}</td><td>{value_text(p.spot_mid,5)}</td><td>{value_text(p.forward_rate,4)}</td>'
        f'<td>{value_text(p.swap_point_pips,2)}</td><td>{escape(p.quote_source.removesuffix("数据")) if p.quote_source != "missing" else "缺失"}'
        f'{"；历史补采 " + escape(p.recovered_at[:10]) if p.recovered_at else ""}</td></tr>'
        for p in points)
    start, end = points[0].source_date, points[-1].source_date
    missing_dates = [p.source_date for p in points
                     if p.spot_mid is None and p.forward_rate is None]
    observed_dates = {p.source_date for p in points}
    holidays = sorted(day for day in RMB_FX_CNY_HOLIDAYS
                      if start <= day <= end and day not in observed_dates)
    holiday_note = (
        '<p class="fx-holiday-note">[事实] 人民币节假日：' + '、'.join(holidays)
        + '；无观测的假日不占横轴、不计数据缺口，同口径相邻观测连线。来源：'
        + f'<a href="{RMB_FX_CNY_HOLIDAY_SOURCE}">外汇交易中心／上海清算所年度节假日表</a>。</p>'
    ) if holidays else ''
    gap_note = ('<p class="fx-gap-note">[事实] 无有效数据日期：'
                + '、'.join(missing_dates) + '；横轴保留日期，未绘制数据点。</p>') if missing_dates else ''
    partial_spot = [p.source_date for p in points if p.spot_mid is None and p.forward_rate is not None]
    partial_swap = [p.source_date for p in points if p.spot_mid is not None and p.forward_rate is None]
    if partial_spot:
        gap_note += '<p class="fx-gap-note">[事实] 仅即期报价中值缺失：' + '、'.join(partial_spot) + '；不以收盘价或中间价代替。</p>'
    if partial_swap:
        gap_note += '<p class="fx-gap-note">[事实] 仅掉期缺失：' + '、'.join(partial_swap) + '。</p>'
    recovered = [p.source_date for p in points if p.recovered_at]
    recovery_note = '<p>[事实] 官方历史补采；原失败归档保留。</p>' if recovered else ''
    gap_markers = ''.join(
        f'<text class="fx-gap-label" x="{left+width*i/(len(points)-1):.1f}" y="{y}" text-anchor="middle">无数据</text>'
        for i, p in enumerate(points) if p.source_date in missing_dates
        for y in (305, 599))
    gap_markers += ''.join(
        f'<text class="fx-gap-label" x="{left+width*i/(len(points)-1):.1f}" y="305" text-anchor="middle">即期缺失</text>'
        for i, p in enumerate(points) if p.source_date in partial_spot)
    gap_markers += ''.join(
        f'<text class="fx-gap-label" x="{left+width*i/(len(points)-1):.1f}" y="599" text-anchor="middle">掉期缺失</text>'
        for i, p in enumerate(points) if p.source_date in partial_swap)
    # A common observed baseline compares changes without conflating rate levels.
    # Missing legs break paths; quote/trade transitions retain dashed bridges.
    base_index = next((i for i, p in enumerate(points)
                       if p.spot_mid is not None and p.forward_rate is not None), None)
    change_chart = '<p>[事实] 缺少共同有效基准日，汇率变化幅度未计算。</p>'
    change_note = ''
    if base_index is not None:
        base = points[base_index]
        changes = [(getattr(p, field) / getattr(base, field) - 1) * 100
                   for p in points[base_index:] for field in ('spot_mid', 'forward_rate')
                   if getattr(p, field) is not None]
        change_ticks = _svg_points(changes, left=left, top=72, width=width, height=height)[2]
        change_note = (
            '<p>[事实] 变化=（当日/基准−1）×100%；来源差异可能影响幅度，非预测。</p>')
        change_chart = (
            f'<p>[事实] 变化幅度基准日：{base.source_date}；非投资收益。</p>'
            '<svg class="fx-change-chart" viewBox="0 0 960 320" role="img" aria-label="即期与1Y全价相对基准日变化百分比">'
            '<text class="fx-panel-title" x="78" y="38">汇率变化幅度（%）</text>'
            '<line class="fx-legend fx-change-spot" x1="78" x2="106" y1="54" y2="54"/><text class="fx-legend-text" x="114" y="59">在岸即期中值</text>'
            '<line class="fx-legend fx-change-forward" x1="252" x2="280" y1="54" y2="54"/><text class="fx-legend-text" x="288" y="59">1Y C-Swap 全价</text>'
            '<line class="fx-legend fx-change-forward" stroke-dasharray="6 4" x1="440" x2="468" y1="54" y2="54"/><text class="fx-legend-text" x="476" y="59">来源切换</text>'
            + grid(change_ticks, 72, 2)
            + series('spot_mid', 'fx-change-spot', change_ticks, 72, 2, (base_index, base.spot_mid))
            + series('forward_rate', 'fx-change-forward', change_ticks, 72, 2, (base_index, base.forward_rate))
            + ''.join(f'<text class="fx-axis-label" x="{left+width*i/(len(points)-1):.1f}" y="286" text-anchor="middle">{points[i].source_date[5:]}</text>' for i in labels)
            + ''.join(f'<text class="fx-gap-label" x="{left+width*i/(len(points)-1):.1f}" y="305" text-anchor="middle">无数据</text>' for i,p in enumerate(points) if p.source_date in missing_dates)
            + '</svg>')
    latest = '；'.join((latest_label('spot_mid','即期',5), latest_label('forward_rate','1Y全价',4), latest_label('swap_point_pips','掉期点',2)))
    swap_missing = '<text class="fx-axis-label" x="78" y="400">掉期点未计算：来源缺失</text>' if not swaps else ''
    return f'''<figure class="fx-chart" data-rmb-fx-chart="v1" data-as-of="{end}"
      data-reviewed-through="{escape(report_date)}" data-source-status="{escape(source_status)}"
      data-start-date="{start}" data-end-date="{end}" data-point-count="{len(points)}"
      data-source="chinamoney:validated-review-archive">
      <figcaption><strong>USD/CNY 即期与 1Y 外汇掉期</strong><span>{start} 至 {end} · {len(points)} 个日期 · 中国货币网 · 数据状态：{escape(source_status)}</span></figcaption>
      <p>[事实] 即期买卖算术中值与1Y C-Swap全价共轴（人民币/美元），掉期点另列Pips。报价圆点、成交方点；成交及来源切换用虚线，缺值断线。</p>
      <p>[事实] 最新：{escape(latest)}。</p>
      <p>[事实] 即期为报价时点的买卖中值，掉期为16:30定盘；时点不同，两线价差不能直接核对掉期点。</p>
      {holiday_note}{gap_note}
      <svg viewBox="0 0 960 620" role="img" aria-labelledby="fx-chart-title fx-chart-desc">
        <title id="fx-chart-title">USD/CNY 即期与 1Y 外汇掉期趋势</title>
        <desc id="fx-chart-desc">{start} 至 {end}；报价/成交切换虚线连接，真实缺值断线。</desc>
        <text class="fx-panel-title" x="78" y="38">汇率</text>
        <line class="fx-legend fx-spot" x1="78" x2="106" y1="54" y2="54"/><text class="fx-legend-text" x="114" y="59">在岸即期中值</text>
        <line class="fx-legend fx-forward" x1="252" x2="280" y1="54" y2="54"/><text class="fx-legend-text" x="288" y="59">1Y C-Swap 全价</text>
        <line class="fx-legend fx-forward" stroke-dasharray="6 4" x1="440" x2="468" y1="54" y2="54"/><text class="fx-legend-text" x="476" y="59">来源切换</text>
        {grid(rate_ticks,72,3)}{series('spot_mid','fx-spot',rate_ticks,72,5)}{series('forward_rate','fx-forward',rate_ticks,72,4)}
        <text class="fx-panel-title" x="78" y="324">掉期点（Pips）</text>
        {grid(swap_ticks,356,0)}{series('swap_point_pips','fx-swap',swap_ticks,356,2)}{swap_missing}{x_labels}{gap_markers}
      </svg>
      {change_chart}
      <details class="evidence chart-data" data-as-of="{end}" data-items="{len(points)}" data-evidence-kind="rmb-fx-chart-data"><summary>查看图表数据（{len(points)} 项）</summary>
        <div class="evidence-body">{recovery_note}{change_note}<div class="table-scroll-shell"><table><thead><tr><th>来源日</th><th>即期中值</th><th>1Y 全价</th><th>掉期点</th><th>掉期来源</th></tr></thead><tbody>{rows}</tbody></table></div></div>
      </details>
    </figure>'''


def _emotion_height_point(
    payload: Mapping[str, object] | None,
    source_date: str,
) -> _EmotionHeightPoint:
    if payload is None or payload.get("date") != source_date:
        return _EmotionHeightPoint(source_date, None, "missing")
    if "current_height" in payload:
        observation = payload["current_height"]
        if isinstance(observation, Mapping):
            height = _nonnegative_int(observation.get("current_max_height"))
            if (observation.get("as_of") == source_date
                    and observation.get("source_status") == "complete"
                    and height is not None and height <= 100):
                return _EmotionHeightPoint(source_date, height, "complete",
                    str(observation.get("source") or ""), str(observation.get("recovered_at") or ""))
        return _EmotionHeightPoint(source_date, None, "missing")
    event = payload.get("height_breakthrough")
    if not isinstance(event, Mapping):
        return _EmotionHeightPoint(source_date, None, "missing")
    height = _nonnegative_int(event.get("current_max_height"))
    if (
        event.get("as_of") != source_date
        or event.get("source_status") != "complete"
        or event.get("status") not in {"triggered", "none"}
        or _nonnegative_int(event.get("lookback_open_days"))
        != EMOTION_NODE_LOOKBACK_OPEN_DAYS
        or height is None
        or height > 100
    ):
        return _EmotionHeightPoint(source_date, None, "missing")
    return _EmotionHeightPoint(source_date, height, "complete")


def _load_emotion_height_points(
    current_payload: Mapping[str, object] | None,
    report_date: str,
    archive_dir: str | os.PathLike[str] | None,
    open_dates: Sequence[str] | None = None,
    daily_dir: str | os.PathLike[str] | None = None,
) -> tuple[list[_EmotionHeightPoint], str]:
    """按最近 20 个开放日汇总情绪日报；不可判日期保留为空点。"""

    payloads: dict[str, Mapping[str, object] | None] = {}
    exact_name = re.compile(r"^(\d{4}-\d{2}-\d{2})\.json$")
    if archive_dir is not None:
        root = Path(archive_dir)
        if root.is_dir():
            for path in sorted(root.glob("*.json")):
                match = exact_name.fullmatch(path.name)
                if not match:
                    continue
                source_date = match.group(1)
                if not _valid_date(source_date) or source_date > report_date:
                    continue
                try:
                    raw = json.loads(path.read_text(encoding="utf-8"))
                except (OSError, json.JSONDecodeError):
                    raw = None
                payloads[source_date] = raw if isinstance(raw, Mapping) else None

    if current_payload is not None and current_payload.get("date") == report_date:
        payloads[report_date] = current_payload

    sample_dates = sorted(payloads)[-EMOTION_HEIGHT_CHART_MAX_SAMPLES:]
    if open_dates is not None:
        normalized_open_dates = sorted(
            {
                value
                for value in open_dates
                if isinstance(value, str)
                and _valid_date(value)
                and value <= report_date
            }
        )[-EMOTION_HEIGHT_CHART_MAX_SAMPLES:]
        if normalized_open_dates:
            sample_dates = normalized_open_dates
    points = [
        _emotion_height_point(payloads.get(source_date), source_date)
        for source_date in sample_dates
    ]
    if daily_dir is not None:
        from services.emotion_leader.height import load_current_height_history
        recovery_root = Path(archive_dir).parent / "emotion-height-history" if archive_dir is not None else None
        for index, point in enumerate(points):
            if point.height is not None:
                continue
            observation = load_current_height_history(daily_dir, recovery_root, point.source_date)
            points[index] = _emotion_height_point(
                {"date": point.source_date, "current_height": observation}, point.source_date)
    source_status = "complete"
    if (
        not points
        or (open_dates is None and points[-1].source_date != report_date)
        or any(point.source_status != "complete" for point in points)
    ):
        source_status = "partial"
    return points, source_status


def load_emotion_open_dates(
    db_path: str | os.PathLike[str],
    report_date: str,
) -> tuple[str, ...] | None:
    """尽力读取 canonical 开放日脊柱；不可用时返回 None，由图表显式降级。"""

    source = Path(db_path).expanduser().resolve()
    if not source.is_file():
        return None
    try:
        from services.review_calendar import load_review_context
        fact_date, _context = load_review_context(source, report_date)
        connection = sqlite3.connect(f"{source.as_uri()}?mode=ro", uri=True)
        try:
            rows = connection.execute(
                """
                SELECT date
                FROM trade_calendar
                WHERE date <= ? AND is_open = 1
                ORDER BY date DESC
                LIMIT ?
                """,
                (report_date, EMOTION_HEIGHT_CHART_MAX_SAMPLES),
            ).fetchall()
        finally:
            connection.close()
    except (sqlite3.Error, ValueError, TypeError, OSError):
        return None
    dates = [row[0] for row in rows]
    if (
        len(dates) < EMOTION_HEIGHT_CHART_MIN_POINTS
        or any(not isinstance(value, str) or not _valid_date(value) for value in dates)
        or len(dates) != len(set(dates))
        or dates[0] != fact_date
    ):
        return None
    return tuple(reversed(dates))


def _render_emotion_height_chart(
    points: Sequence[_EmotionHeightPoint],
    report_date: str,
    source_status: str,
) -> str:
    valid_points = [point for point in points if point.height is not None]
    if len(valid_points) < EMOTION_HEIGHT_CHART_MIN_POINTS:
        return (
            f'<p data-emotion-height-chart="missing-data" data-as-of="{escape(report_date)}" '
            'data-source-status="insufficient-history">'
            f"{EMOTION_HEIGHT_CHART_MISSING_TEXT}</p>"
        )

    left, top, width, height = 72.0, 58.0, 820.0, 230.0
    axis_max = max(2, max(point.height or 0 for point in valid_points))
    coords: list[tuple[float, float] | None] = []
    for index, point in enumerate(points):
        x = left + width * index / max(len(points) - 1, 1)
        if point.height is None:
            coords.append(None)
            continue
        y = top + height - point.height / axis_max * height
        coords.append((x, y))

    segments: list[list[tuple[float, float]]] = []
    current_segment: list[tuple[float, float]] = []
    for coord in coords:
        if coord is None:
            if current_segment:
                segments.append(current_segment)
                current_segment = []
            continue
        current_segment.append(coord)
    if current_segment:
        segments.append(current_segment)
    paths = "".join(
        '<polyline class="emotion-height-line" points="'
        + " ".join(f"{x:.1f},{y:.1f}" for x, y in segment)
        + '"/>'
        for segment in segments
    )
    dots = "".join(
        f'<circle class="emotion-height-dot" cx="{coord[0]:.1f}" cy="{coord[1]:.1f}" r="4"/>'
        f'<text class="emotion-height-value" x="{coord[0]:.1f}" y="{coord[1] - 10:.1f}" text-anchor="middle">{point.height}</text>'
        for point, coord in zip(points, coords)
        if coord is not None
    )
    gaps = "".join(
        f'<text class="emotion-height-gap" x="{left + width * index / max(len(points) - 1, 1):.1f}" '
        f'y="{top + height / 2:.1f}" text-anchor="middle">缺</text>'
        for index, point in enumerate(points)
        if point.height is None
    )
    tick_values = sorted({0, math.ceil(axis_max / 2), axis_max})
    grid = "".join(
        f'<line class="emotion-height-grid" x1="{left:.1f}" x2="{left + width:.1f}" '
        f'y1="{top + height - tick / axis_max * height:.1f}" y2="{top + height - tick / axis_max * height:.1f}"/>'
        f'<text class="emotion-height-axis" x="{left - 12:.1f}" '
        f'y="{top + height - tick / axis_max * height + 4:.1f}" text-anchor="end">{tick}板</text>'
        for tick in tick_values
    )
    label_indexes = sorted(
        {0, len(points) // 3, len(points) * 2 // 3, len(points) - 1}
    )
    x_labels = "".join(
        f'<text class="emotion-height-axis" '
        f'x="{left + width * index / max(len(points) - 1, 1):.1f}" y="318" '
        f'text-anchor="middle">{escape(points[index].source_date[5:])}</text>'
        for index in label_indexes
    )
    rows = "".join(
        '<tr '
        f'data-source-date="{escape(point.source_date)}" '
        f'data-point-status="{"ok" if point.height is not None else "missing"}" '
        f'data-height="{"" if point.height is None else point.height}" '
        f'data-height-source="{escape(point.source)}" data-recovered-at="{escape(point.recovered_at)}" '
        '>'
        f'<td>{escape(point.source_date)}</td><td>{"—（缺失）" if point.height is None else f"{point.height}板"}</td>'
        f'<td>{"完整" if point.height is not None else "不可判"}'
        f'{"；历史补采 " + escape(point.recovered_at[:10]) if point.recovered_at else ""}</td></tr>'
        for point in points
    )
    start_date = points[0].source_date
    end_date = points[-1].source_date
    as_of = valid_points[-1].source_date
    missing_count = len(points) - len(valid_points)
    gap_text = "无缺失点" if not missing_count else f"{missing_count} 个日期不可判，折线已断开"
    return f'''<figure class="emotion-height-chart" data-emotion-height-chart="v1"
    data-as-of="{escape(as_of)}" data-reviewed-through="{escape(report_date)}"
    data-source-status="{escape(source_status)}" data-start-date="{escape(start_date)}"
    data-end-date="{escape(end_date)}" data-point-count="{len(valid_points)}"
    data-sample-count="{len(points)}" data-lookback-open-days="{EMOTION_HEIGHT_CHART_MAX_SAMPLES}"
    data-source="{"emotion-leader:validated-limit-history" if any(p.source for p in points) else "emotion-leader:daily-json-archive"}">
  <figcaption><strong>最近非 ST 最高连板高度</strong><span>{escape(start_date)} 至 {escape(end_date)} · {len(valid_points)}/{len(points)} 个有效交易日 · 数据状态：{escape(source_status)}</span></figcaption>
  <p>[事实] 每点取当日非 ST 二板及以上股票的最高连板数；确认无符合项时 0 才是 0，缺失数据不按 0 补齐。{escape(gap_text)}。</p>
  <svg viewBox="0 0 960 340" role="img" aria-labelledby="emotion-height-chart-title emotion-height-chart-desc">
    <title id="emotion-height-chart-title">最近非 ST 最高连板高度趋势</title>
    <desc id="emotion-height-chart-desc">{escape(start_date)} 至 {escape(end_date)}，最近最多 20 个开放日的最高连板高度；缺失日期以断线显示。</desc>
    {grid}{paths}{dots}{gaps}{x_labels}
  </svg>
  <details class="evidence chart-data" data-as-of="{escape(as_of)}" data-items="{len(points)}" data-evidence-kind="emotion-height-chart-data"><summary>查看连板高度数据（{len(points)} 项）</summary>
    <div class="evidence-body"><div class="table-scroll-shell"><table><thead><tr><th>交易日</th><th>最高连板</th><th>状态</th></tr></thead><tbody>{rows}</tbody></table></div></div>
  </details>
</figure>'''


def load_emotion_leader_report(
    path: str | os.PathLike[str], report_date: str
) -> dict[str, object]:
    source = Path(path)
    try:
        payload = json.loads(source.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return {
            "date": report_date,
            "status": "source_failed",
            "_load_error": f"{source.name}: {type(exc).__name__}",
        }
    if not isinstance(payload, dict):
        return {
            "date": report_date,
            "status": "source_failed",
            "_load_error": f"{source.name}: 顶层不是对象",
        }
    return payload


def _format_optional_pct(value: object) -> str:
    number = _finite_float(value)
    return "未计算" if number is None else f"{number:.2f}%"


def _emotion_tracking_module():
    scripts_path = str(_repo_root() / "scripts")
    if scripts_path not in sys.path:
        sys.path.insert(0, scripts_path)
    from services.emotion_leader import tracking
    return tracking


def _emotion_active_rank_key(item: Mapping[str, object]) -> tuple:
    return _emotion_tracking_module().rank_key(dict(item))


def _emotion_feedback_label(item: Mapping[str, object]) -> str:
    explicit = str(item.get("feedback_type") or "")
    if explicit in {"跌停负反馈", "负反馈", "平盘", "强正反馈", "弱正反馈", "未计算", "停牌"}:
        return explicit
    state = str(item.get("current_state") or "")
    pct = _finite_float(item.get("today_pct_chg"))
    if state == "跌停":
        return "跌停负反馈"
    if pct is None:
        return "未计算"
    if pct < 0:
        return "负反馈"
    if pct == 0:
        return "平盘"
    if state == "涨停" or pct >= 5:
        return "强正反馈"
    return "弱正反馈"


def _emotion_missing_fragment(report_date: str, reason: str = "") -> str:
    note = ""
    if reason:
        note = f'<p class="note">[事实] 缺口原因：{escape(reason[:240])}</p>'
    return (
        f'<p data-emotion-leader="missing-data" data-as-of="{escape(report_date)}" '
        f'data-source-status="failed">{EMOTION_LEADER_MISSING_TEXT}</p>{note}'
    )


def _render_emotion_leader(payload: Mapping[str, object] | None, report_date: str) -> str:
    if payload is None or payload.get("date") != report_date:
        return _emotion_missing_fragment(report_date, "同日 JSON 不存在或日期不匹配")
    status = str(payload.get("status", ""))
    if status not in EMOTION_LEADER_STATUSES or status == "source_failed":
        return _emotion_missing_fragment(
            report_date, str(payload.get("_load_error") or "报告状态为 source_failed")
        )
    active = payload.get("active")
    archived = payload.get("archived")
    summary = payload.get("summary")
    coverage = payload.get("coverage")
    refresh = payload.get("refresh")
    source_errors = payload.get("source_errors")
    promoted = payload.get("promoted_today")
    candidates = payload.get("new_candidates")
    if not (
        isinstance(active, list)
        and isinstance(archived, list)
        and isinstance(summary, dict)
        and isinstance(coverage, dict)
        and isinstance(refresh, dict)
        and isinstance(source_errors, list)
        and isinstance(promoted, list)
        and isinstance(candidates, list)
    ):
        return _emotion_missing_fragment(report_date, "JSON 结构不完整")

    count_keys = {
        "active": _nonnegative_int(summary.get("active_count")),
        "archived": _nonnegative_int(summary.get("archived_count")),
        "limit_up": _nonnegative_int(summary.get("today_limit_up_count")),
        "new_peak": _nonnegative_int(summary.get("new_peak_count")),
        "expected": _nonnegative_int(coverage.get("expected_open_days")),
        "loaded": _nonnegative_int(coverage.get("loaded_limit_days")),
        "refreshed": _nonnegative_int(refresh.get("metric_refresh_count")),
    }
    if (
        any(value is None for value in count_keys.values())
        or count_keys["active"] != len(active)
        or count_keys["archived"] != len(archived)
        or count_keys["loaded"] > count_keys["expected"]
    ):
        return _emotion_missing_fragment(report_date, "汇总计数无法与明细对账")
    if not active and not archived:
        if status != "ok":
            return _emotion_missing_fragment(report_date, "partial 状态不能解释为空池")
        return (
            f'<p data-emotion-leader="none" data-as-of="{escape(report_date)}" '
            f'data-source-status="ok">{EMOTION_LEADER_NONE_TEXT}</p>'
        )

    if any(not isinstance(item, dict) for item in active + archived):
        return _emotion_missing_fragment(report_date, "核心明细格式无效")
    view = _emotion_tracking_module().tracking_view(dict(payload))
    group_titles = {"current": "当期核心（含正/负反馈）", "history": "历史核心退潮反馈（含修复）", "unverified": "待核验（不判为退潮）"}
    displayed = [row for group in group_titles for row in view[group][:EMOTION_LEADER_MAX_ROWS]]
    for item in displayed:
        code = str(item.get("code", "")).upper()
        name = str(item.get("name", "")).strip()
        wave = str(item.get("wave_label") or "未计算")
        if not EMOTION_LEADER_CODE_RE.fullmatch(code) or not name or wave not in EMOTION_LEADER_WAVE_LABELS:
            return _emotion_missing_fragment(report_date, "活跃核心身份或波段标签无效")

    promoted_names = "、".join(
        escape(str(item.get("name", "")))
        for item in promoted[:5]
        if isinstance(item, Mapping) and item.get("name")
    ) or "无"
    candidate_names = "、".join(
        escape(str(item.get("name", "")))
        for item in candidates[:10]
        if isinstance(item, Mapping) and item.get("name")
    ) or "无"
    rows_by_group = {group: [] for group in group_titles}
    for item in displayed:
        code = str(item.get("code", "")).upper()
        name = str(item.get("name", "")).strip()
        wave = str(item.get("wave_label") or "未计算")
        metric_status = str(item.get("metric_status") or "source_failed")
        if metric_status not in {"ok", "source_failed", "suspended"}:
            metric_status = "source_failed"
        industry = str(item.get("industry") or item.get("limit_industry") or "未分类")
        feedback = _emotion_feedback_label(item)
        rows_by_group[item["tracking_group"]].append(
            f'<tr data-tracking-group="{item["tracking_group"]}" '
            f'data-code="{escape(code)}" data-wave-label="{escape(wave)}" '
            f'data-metric-status="{escape(metric_status)}" data-feedback="{escape(feedback)}">'
            f'<td>{escape(name)}<br><small>{escape(code)}；{escape(str(item.get("tracking_reason", "")))}</small></td>'
            f'<td>{escape(str(item.get("board_type") or "—"))}</td>'
            f'<td>[判断] {escape(wave)}</td><td>{escape(industry)}</td>'
            f'<td>{_format_optional_pct(item.get("max_gain_pct"))}</td>'
            f'<td>{_format_optional_pct(item.get("interval_gain_pct"))}</td>'
            f'<td>{_format_optional_pct(item.get("distance_from_peak_pct"))}</td>'
            f'<td>{escape(str(item.get("launch_date") or "—"))} / {escape(str(item.get("max_height") or "—"))}板</td>'
            f'<td>{_format_optional_pct(item.get("today_pct_chg"))} / '
            f'<strong>{escape(feedback)}</strong><br><small>{escape(str(item.get("current_state") or "未计算"))}</small></td></tr>'
        )
    tables = []
    for group, title in group_titles.items():
        members = view[group][:EMOTION_LEADER_MAX_ROWS]
        if not members:
            tables.append(f'<p>{title}：本区无已确认条目。</p>')
            continue
        tables.append(f'''<details class="evidence" data-as-of="{escape(report_date)}" data-items="{len(members)}" data-evidence-kind="emotion-leader">
          <summary>{title}：前 {len(members)} 只 / 共 {len(view[group])} 只</summary>
          <div class="evidence-body"><div class="table-scroll-shell"><table>
          <thead><tr><th>核心</th><th>板型</th><th>波段</th><th>行业</th><th>最大涨幅</th><th>区间涨幅</th><th>距峰值</th><th>启动/高度</th><th>今日涨幅/反馈</th></tr></thead>
          <tbody>{''.join(rows_by_group[group])}</tbody></table></div>{"<p>本区无已确认条目。</p>" if not members else ""}</div></details>''')
    error_items = "".join(
        f"<li>{escape(str(error)[:240])}</li>" for error in source_errors[:3]
    )
    errors_block = (
        f'<details class="evidence" data-as-of="{escape(report_date)}" data-items="{min(3, len(source_errors))}"><summary>来源缺口：source_errors 共 {len(source_errors)} 条，前 3 条</summary><div class="evidence-body"><ul>{error_items}</ul></div></details>'
        if source_errors
        else '<p class="note">[事实] source_errors：0 条。</p>'
    )
    refresh_mode = escape(str(refresh.get("mode") or "unknown"))
    suspension_note = ""
    if summary.get("suspended_count"):
        suspension_note = f'<p>[事实] 有效行情 {summary.get("metric_available_count", "—")} 只；全天停牌 {summary["suspended_count"]} 只；未解决缺失 {summary.get("unresolved_count", "—")} 只。停牌依据同日原始停牌记录核验，指标不适用，不补零。</p>'
    return f'''<div class="emotion-leader" data-emotion-leader="v2" data-as-of="{escape(report_date)}"
    data-current-count="{len(view['current'])}" data-history-count="{len(view['history'])}"
    data-unverified-count="{len(view['unverified'])}" data-cached-count="{view['cached_count']}"
    data-source-status="{escape(status)}" data-active-count="{count_keys['active']}"
    data-archived-count="{count_keys['archived']}" data-today-limit-up-count="{count_keys['limit_up']}"
    data-new-peak-count="{count_keys['new_peak']}" data-promoted-count="{len(promoted)}"
    data-candidate-count="{len(candidates)}" data-displayed-count="{len(displayed)}"
    data-error-count="{len(source_errors)}" data-coverage-loaded="{count_keys['loaded']}"
    data-coverage-expected="{count_keys['expected']}" data-refresh-mode="{refresh_mode}"
    data-refreshed-count="{count_keys['refreshed']}">
  <p><strong>[事实] 情绪核心生命周期：</strong>状态 {escape(status)}；历史覆盖 {count_keys['loaded']}/{count_keys['expected']}；刷新 {refresh_mode} / {count_keys['refreshed']} 只；活跃 {count_keys['active']} / 归档 {count_keys['archived']}；今日涨停 {count_keys['limit_up']} / 创新高 {count_keys['new_peak']}。</p>
  <p>[事实] 今日晋级核心：{promoted_names}；新增二连板候选：{candidate_names}。</p>
  {suspension_note}
  <p>[判断] 当期核心：最近10个交易日内涨停、含确认日起5个交易日内人工确认，或已刷新核验的当日创生命周期新高；高度优先于人工身份。历史区保留退潮与修复反馈，两区各前12只；日历/行情不足单列待核验，不补零。</p>
  <p>[事实] 分区日历：{view['calendar_status']}；归档缓存 {view['cached_count']} 只未刷新，不作为今日反馈；其新高未知，可用 --full-refresh 全量核验。人工确认到期只取消优先权，不删除原记录。</p>
  {''.join(tables)}
  {errors_block}
</div>'''


def _emotion_node_missing_fragment(
    report_date: str,
    *,
    source_status: str = "failed",
) -> str:
    normalized_status = source_status if source_status in {"partial", "failed"} else "failed"
    return (
        f'<p data-emotion-node="missing-data" data-as-of="{escape(report_date)}" '
        f'data-source-status="{normalized_status}">{EMOTION_NODE_MISSING_TEXT}</p>'
    )


def _render_emotion_node(
    payload: Mapping[str, object] | None,
    report_date: str,
) -> str:
    """将「打开连板高度 → 启动日节点候选」自动注入 s6。"""

    if payload is None or payload.get("date") != report_date:
        return _emotion_node_missing_fragment(report_date)
    payload_status = str(payload.get("status") or "")
    if payload_status == "source_failed":
        return _emotion_node_missing_fragment(report_date)
    event = payload.get("height_breakthrough")
    if not isinstance(event, Mapping):
        return _emotion_node_missing_fragment(report_date)

    status = str(event.get("status") or "")
    source_status = str(event.get("source_status") or "")
    if status == "missing_data":
        return _emotion_node_missing_fragment(
            report_date,
            source_status=source_status,
        )
    lookback = _nonnegative_int(event.get("lookback_open_days"))
    current_height = _nonnegative_int(event.get("current_max_height"))
    previous_height = _nonnegative_int(event.get("previous_max_height"))
    if (
        source_status != "complete"
        or lookback != EMOTION_NODE_LOOKBACK_OPEN_DAYS
        or current_height is None
        or previous_height is None
    ):
        return _emotion_node_missing_fragment(report_date)
    common_attrs = (
        f'data-as-of="{escape(report_date)}" data-source-status="complete" '
        f'data-lookback-open-days="{lookback}" '
        f'data-current-max-height="{current_height}" '
        f'data-previous-max-height="{previous_height}"'
    )
    if status == "none":
        if current_height > previous_height:
            return _emotion_node_missing_fragment(report_date)
        return (
            f'<p data-emotion-node="none" {common_attrs}>'
            f"{EMOTION_NODE_NONE_TEXT}</p>"
        )
    if status != "triggered" or current_height < 2 or current_height <= previous_height:
        return _emotion_node_missing_fragment(report_date)

    window_start = str(event.get("previous_window_start") or "")
    window_end = str(event.get("previous_window_end") or "")
    leaders = event.get("leaders")
    if (
        not _valid_date(window_start)
        or not _valid_date(window_end)
        or not window_start <= window_end < report_date
        or not isinstance(leaders, list)
        or not leaders
        or len(leaders) > 20
    ):
        return _emotion_node_missing_fragment(report_date)

    rows: list[str] = []
    fact_names: list[str] = []
    judgment_names: list[str] = []
    for item in leaders:
        if not isinstance(item, Mapping):
            return _emotion_node_missing_fragment(report_date)
        code = str(item.get("code") or "").upper()
        name = str(item.get("name") or "").strip()
        launch_date = str(item.get("launch_date") or "")
        launch_method = str(item.get("launch_method") or "")
        leader_height = _nonnegative_int(item.get("current_height"))
        if (
            not EMOTION_LEADER_CODE_RE.fullmatch(code)
            or not name
            or not _valid_date(launch_date)
            or launch_date > report_date
            or launch_method not in EMOTION_NODE_LAUNCH_METHODS
            or leader_height != current_height
        ):
            return _emotion_node_missing_fragment(report_date)
        method_label = "连板链直接确认" if launch_method == "limit_chain" else "日历保守推定"
        fact_names.append(f"{escape(name)} {current_height}板")
        judgment_names.append(f"{escape(name)}启动日{escape(launch_date)}")
        rows.append(
            f'<tr data-code="{escape(code)}" data-launch-date="{escape(launch_date)}" '
            f'data-launch-method="{escape(launch_method)}" '
            f'data-current-height="{current_height}">'
            f"<td>{escape(name)}<br><small>{escape(code)}</small></td>"
            f"<td>{current_height}板</td><td>{escape(launch_date)}</td>"
            f"<td>{method_label}</td></tr>"
        )

    return f'''<div class="emotion-node" data-emotion-node="v1" {common_attrs}
    data-window-start="{escape(window_start)}" data-window-end="{escape(window_end)}"
    data-leader-count="{len(rows)}">
  <p><strong>[事实] 打开非ST连板高度：</strong>{'、'.join(fact_names)}；此前{lookback}个开放日最高{previous_height}板。
  [判断] {'、'.join(judgment_names)}列为情绪节点日候选；该线索不替代事件日历或市场/板块结构确认。</p>
  <details class="evidence" data-as-of="{escape(report_date)}" data-items="{len(rows)}" data-evidence-kind="emotion-node">
    <summary>打开高度与启动日对账（{len(rows)} 项）</summary>
    <div class="evidence-body"><div class="table-scroll-shell"><table>
      <thead><tr><th>情绪核心</th><th>当日高度</th><th>启动日</th><th>启动日来源</th></tr></thead>
      <tbody>{''.join(rows)}</tbody></table></div></div>
  </details>
</div>'''


def _index_intraday_visible_number(value: object) -> str:
    number = float(value)
    digits = 3 if abs(number) < 100 else 2
    return f"{number:.{digits}f}"


def _index_intraday_short_time(value: object) -> str:
    raw = str(value)
    return raw[5:] if len(raw) >= 16 else raw


def _index_intraday_verdict_text(payload: Mapping[str, object]) -> str:
    rows = list(payload.get("rows") or [])
    status = str(payload.get("status") or "failed")
    if not rows:
        return f"{INDEX_INTRADAY_MISSING_TEXT}。"
    counts: dict[str, tuple[int, int]] = {}
    for period in INDEX_INTRADAY_PERIODS:
        period_rows = [row for row in rows if row.get("period") == period]
        counts[period] = (
            sum(row.get("close_vs_ma5") == "above" for row in period_rows),
            len(period_rows),
        )
    coverage = "、".join(
        f"{period} {counts[period][0]}/{counts[period][1]}"
        for period in INDEX_INTRADAY_PERIODS
    )
    verdict = (
        f"[判断] 15/30/60 分钟站上各自 MA5 为 {coverage}；"
        "是否向上级别传导，继续看 MA20 与 MACD 零轴是否同步修复。"
    )
    if status != "complete":
        verdict = (
            f"[事实] 指数分钟结构仅取得 {len(rows)}/{INDEX_INTRADAY_EXPECTED_ROWS} 组；"
            + verdict
        )
    return verdict


def _index_intraday_expected_row_text(row: Mapping[str, object]) -> str:
    position_labels = {"above": ">", "below": "<", "equal": "="}
    axis_labels = {"above": "双线上", "below": "双线下", "mixed": "零轴交错"}
    momentum_labels = {"contracting": "收敛", "expanding": "放大", "flat": "持平"}
    index_label = str(row["index_name"]) + str(row.get("proxy_note") or "")
    ma_text = " / ".join(
        f'{position_labels[str(row[f"close_vs_ma{window}"])]}MA{window} '
        f'{_index_intraday_visible_number(row[f"ma{window}"])}'
        for window in (5, 10, 20)
    )
    golden = row.get("bars_since_golden_cross")
    dead = row.get("bars_since_dead_cross")
    cross_text = (
        f"金{golden if golden is not None else '—'} / "
        f"死{dead if dead is not None else '—'}"
    )
    hist_color = "红柱" if float(row["hist"]) > 0 else (
        "绿柱" if float(row["hist"]) < 0 else "零柱"
    )
    divergence = "是" if row["bottom_divergence"] else "否"
    if row["bottom_divergence"]:
        divergence += "（" + "→".join(
            _index_intraday_short_time(item)
            for item in list(row.get("bottom_divergence_points") or [])
        ) + "）"
    visible = (
        f"{index_label}{row['tdx_market']}/{row['tdx_code']}"
        f"{row['period']}"
        f"{_index_intraday_short_time(row['last_bar_at'])}"
        f"{_index_intraday_visible_number(row['close'])}"
        f"{ma_text}"
        f"{axis_labels[str(row['macd_axis'])]} "
        f"{_index_intraday_visible_number(row['dif'])}/"
        f"{_index_intraday_visible_number(row['dea'])}"
        f"{cross_text}；{hist_color}{momentum_labels[str(row['hist_momentum'])]}"
        f"H {_index_intraday_visible_number(row['swing_high'])}@"
        f"{_index_intraday_short_time(row['swing_high_at'])}"
        f"L {_index_intraday_visible_number(row['swing_low'])}@"
        f"{_index_intraday_short_time(row['swing_low_at'])}"
        f"{divergence}"
    )
    return re.sub(r"\s+", "", visible)


def _render_index_intraday(
    payload: Mapping[str, object], report_date: str
) -> str:
    fact_date = str(payload.get("as_of") or report_date)
    rows = list(payload.get("rows") or [])
    status = str(payload.get("status") or "failed")
    common_attrs = (
        f'data-as-of="{escape(fact_date)}" '
        f'data-reviewed-through="{escape(report_date)}" '
        f'data-source-status="{escape(status)}" '
        f'data-periods="{escape(",".join(INDEX_INTRADAY_PERIODS))}" '
        f'data-expected-rows="{INDEX_INTRADAY_EXPECTED_ROWS}" '
        f'data-row-count="{len(rows)}"'
    )
    if not rows:
        return f'''<p class="sub" data-index-intraday-verdict="missing-data">{_index_intraday_verdict_text(payload)}</p>
<details class="evidence" data-as-of="{escape(fact_date)}" data-items="1" data-evidence-kind="index-intraday">
  <summary>六指数 15/30/60 分钟结构（1 项缺失说明）</summary>
  <div class="evidence-body"><p data-index-intraday-structure="missing-data" {common_attrs}>{INDEX_INTRADAY_MISSING_TEXT}</p></div>
</details>'''

    verdict = _index_intraday_verdict_text(payload)

    position_labels = {"above": "&gt;", "below": "&lt;", "equal": "="}
    axis_labels = {"above": "双线上", "below": "双线下", "mixed": "零轴交错"}
    momentum_labels = {
        "contracting": "收敛",
        "expanding": "放大",
        "flat": "持平",
    }
    table_rows: list[str] = []
    for row in rows:
        attrs = " ".join(
            f'{key}="{escape(value, quote=True)}"'
            for key, value in _index_intraday_row_attrs(row).items()
        )
        index_label = escape(str(row["index_name"]))
        proxy_note = str(row.get("proxy_note") or "")
        if proxy_note:
            index_label += f"<br><small>{escape(proxy_note)}</small>"
        ma_text = " / ".join(
            f'{position_labels[str(row[f"close_vs_ma{window}"])]}MA{window} '
            f'{_index_intraday_visible_number(row[f"ma{window}"])}'
            for window in (5, 10, 20)
        )
        golden = row.get("bars_since_golden_cross")
        dead = row.get("bars_since_dead_cross")
        cross_text = (
            f"金{golden if golden is not None else '—'} / "
            f"死{dead if dead is not None else '—'}"
        )
        hist_color = "红柱" if float(row["hist"]) > 0 else (
            "绿柱" if float(row["hist"]) < 0 else "零柱"
        )
        divergence = "是" if row["bottom_divergence"] else "否"
        if row["bottom_divergence"]:
            points = list(row.get("bottom_divergence_points") or [])
            divergence += "（" + "→".join(_index_intraday_short_time(item) for item in points) + "）"
        table_rows.append(
            f"<tr {attrs}>"
            f"<td>{index_label}<br><small>{row['tdx_market']}/{escape(str(row['tdx_code']))}</small></td>"
            f"<td>{escape(str(row['period']))}</td>"
            f"<td>{_index_intraday_short_time(row['last_bar_at'])}<br>"
            f"<strong>{_index_intraday_visible_number(row['close'])}</strong></td>"
            f"<td>{ma_text}</td>"
            f"<td>{axis_labels[str(row['macd_axis'])]} "
            f"{_index_intraday_visible_number(row['dif'])}/"
            f"{_index_intraday_visible_number(row['dea'])}<br>"
            f"{cross_text}；{hist_color}{momentum_labels[str(row['hist_momentum'])]}</td>"
            f"<td>H {_index_intraday_visible_number(row['swing_high'])}@"
            f"{_index_intraday_short_time(row['swing_high_at'])}<br>"
            f"L {_index_intraday_visible_number(row['swing_low'])}@"
            f"{_index_intraday_short_time(row['swing_low_at'])}</td>"
            f"<td>{divergence}</td></tr>"
        )
    gap_note = ""
    if payload.get('source_report_date'):
        gap_note += '<p>[事实] 显式复用事实日分钟归档 '+escape(str(payload['source_report_date']))+'；原文件 SHA256 '+escape(str(payload.get('source_manifest_sha256', '未提供')))+'；原始生成时间 '+escape(str(payload.get('generated_at', '未提供')))+'。</p>'
    if status != "complete":
        errors = [escape(str(item)) for item in list(payload.get("errors") or [])[:3]]
        gap_note += f"<p>[事实] 缺口：{'；'.join(errors)}</p>"
    return f'''<p class="sub" data-index-intraday-verdict="v1">{verdict}</p>
<details class="evidence" data-as-of="{escape(fact_date)}" data-items="{len(rows)}" data-evidence-kind="index-intraday">
  <summary>六指数 15/30/60 分钟结构（{len(rows)}/{INDEX_INTRADAY_EXPECTED_ROWS} 组）</summary>
  <div class="evidence-body"><p>[事实] 行情事实日 {escape(fact_date)}；复核日 {escape(report_date)}。</p><div class="table-scroll-shell"><table data-index-intraday-structure="v1" {common_attrs}>
    <thead><tr><th>指数</th><th>周期</th><th>末根 / 收盘</th><th>MA5/10/20</th><th>MACD</th><th>近30根高低</th><th>底背离</th></tr></thead>
    <tbody>{''.join(table_rows)}</tbody>
  </table></div>{gap_note}</div>
</details>'''


def _index_intraday_ops_fragment(payload: Mapping[str, object]) -> str:
    rows = list(payload.get("rows") or [])
    errors = list(payload.get("errors") or [])
    reason = escape(str(errors[0])) if errors else "存在未完成指数/周期"
    return (
        '<p data-index-intraday-ops="gap">[事实] '
        f"{INDEX_INTRADAY_OPS_MARKER}：有效 {len(rows)}/{INDEX_INTRADAY_EXPECTED_ROWS} 组；"
        f"{reason}。</p>"
    )


def _style_exact_nonnegative_int(value: object) -> int | None:
    number = _finite_float(value)
    if number is None or number < 0 or not number.is_integer():
        return None
    return int(number)


def _style_is_st_name(value: object) -> bool:
    normalized = re.sub(r"\s+", "", str(value or "")).upper()
    return (
        normalized.startswith(("ST", "*ST", "S*ST", "SST"))
        or normalized.endswith("退")
        or "退市" in normalized
    )


def _style_board_width(code: str) -> int | None:
    normalized = code.upper()
    if not EMOTION_LEADER_CODE_RE.fullmatch(normalized):
        return None
    bare = normalized[:6]
    if normalized.endswith(".BJ"):
        return 30
    if bare.startswith(("300", "301", "688", "689")):
        return 20
    return 10


def _load_style_daily_snapshot(
    path: Path,
    source_date: str,
) -> tuple[dict[str, object] | None, str | None]:
    """读取一份盘后归档并重算非 ST 板型分布；任何身份歧义都 fail-closed。"""

    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        return None, f"{source_date} 盘后归档不可读：{type(exc).__name__}"
    if not isinstance(raw, Mapping) or str(raw.get("date") or "") != source_date:
        return None, f"{source_date} 盘后归档日期或顶层结构无效"
    raw_data = raw.get("raw_data")
    limit_up = raw_data.get("limit_up") if isinstance(raw_data, Mapping) else None
    if not isinstance(limit_up, Mapping):
        return None, f"{source_date} 缺少 raw_data.limit_up"
    stocks = limit_up.get("stocks")
    if not isinstance(stocks, list) or not str(limit_up.get("_source") or "").strip():
        return None, f"{source_date} 涨停池或来源标识无效"

    board_rows: dict[int, list[dict[str, object]]] = {
        width: [] for width in STYLE_BOARD_WIDTHS
    }
    seen_codes: set[str] = set()
    for item in stocks:
        if not isinstance(item, Mapping):
            return None, f"{source_date} 涨停池存在非对象明细"
        code = str(item.get("code") or "").upper()
        name = str(item.get("name") or "").strip()
        height = _style_exact_nonnegative_int(item.get("limit_times"))
        width = _style_board_width(code)
        if (
            width is None
            or not name
            or height is None
            or height < 1
            or code in seen_codes
        ):
            return None, f"{source_date} 涨停池代码、名称或连板高度无效"
        seen_codes.add(code)
        if _style_is_st_name(name):
            continue
        board_rows[width].append(
            {"code": code, "name": name, "height": height}
        )

    board: dict[str, dict[str, int]] = {}
    for width, rows in board_rows.items():
        first = sum(int(item["height"]) == 1 for item in rows)
        continuation = len(rows) - first
        board[str(width)] = {
            "count": len(rows),
            "first": first,
            "continuation": continuation,
            "max_height": max(
                (int(item["height"]) for item in rows), default=0
            ),
        }

    count = sum(item["count"] for item in board.values())
    first = sum(item["first"] for item in board.values())
    continuation = sum(item["continuation"] for item in board.values())
    max_height = max(item["max_height"] for item in board.values())
    declared = {
        "count": _style_exact_nonnegative_int(limit_up.get("count_ex_st")),
        "continuation": _style_exact_nonnegative_int(
            limit_up.get("consecutive_board_count_ex_st")
        ),
        "max_height": _style_exact_nonnegative_int(
            limit_up.get("highest_board_ex_st")
        ),
    }
    if declared != {
        "count": count,
        "continuation": continuation,
        "max_height": max_height,
    }:
        return None, f"{source_date} 非 ST 涨停汇总无法与逐股池对账"

    bse_rows = sorted(
        board_rows[30],
        key=lambda item: (-int(item["height"]), str(item["code"])),
    )
    return {
        "date": source_date,
        "source": str(limit_up.get("_source")),
        "count": count,
        "first": first,
        "continuation": continuation,
        "max_height": max_height,
        "board": board,
        "bse": bse_rows,
    }, None


def _load_style_market_snapshot(
    daily_root: str | os.PathLike[str] | None,
    report_date: str,
    report_is_open: bool | None = None,
) -> dict[str, object]:
    if daily_root is None:
        return {
            "schema": STYLE_MARKET_EFFECT_SCHEMA,
            "report_date": report_date,
            "status": "source_failed",
            "errors": ["未提供 daily 盘后归档目录"],
        }
    root = Path(daily_root)
    if not root.is_dir():
        return {
            "schema": STYLE_MARKET_EFFECT_SCHEMA,
            "report_date": report_date,
            "status": "source_failed",
            "errors": [f"盘后归档目录不存在：{root.name}"],
        }

    try:
        dated_dirs = sorted(
            (
                path
                for path in root.iterdir()
                if path.is_dir()
                and _valid_date(path.name)
                and path.name <= report_date
            ),
            key=lambda path: path.name,
        )
    except OSError as exc:
        return {
            "schema": STYLE_MARKET_EFFECT_SCHEMA,
            "report_date": report_date,
            "status": "source_failed",
            "errors": [f"盘后归档目录不可读：{type(exc).__name__}"],
        }
    valid: list[dict[str, object]] = []
    errors: list[str] = []
    for directory in reversed(dated_dirs):
        snapshot, error = _load_style_daily_snapshot(
            directory / "post-market.yaml", directory.name
        )
        if snapshot is not None:
            valid.append(snapshot)
            if len(valid) >= STYLE_MARKET_EFFECT_MAX_SAMPLES:
                break
        elif len(errors) < STYLE_MARKET_EFFECT_MAX_SAMPLES:
            errors.append(error or f"{directory.name} 盘后归档不可判")
    if not valid:
        return {
            "schema": STYLE_MARKET_EFFECT_SCHEMA,
            "report_date": report_date,
            "status": "source_failed",
            "errors": errors or ["报告日以前无可用盘后归档"],
        }

    valid.reverse()
    current = valid[-1]
    as_of = str(current["date"])
    if as_of == report_date:
        status = "complete"
    elif report_is_open is False:
        status = "latest_available"
    else:
        status = "partial"
    return {
        "schema": STYLE_MARKET_EFFECT_SCHEMA,
        "report_date": report_date,
        "as_of": as_of,
        "status": status,
        "current": current,
        "history": [
            {
                "date": item["date"],
                "limit_up_count": item["count"],
                "first_board_count": item["first"],
                "consecutive_board_count": item["continuation"],
                "board_10_count": item["board"]["10"]["count"],
                "board_20_count": item["board"]["20"]["count"],
                "board_30_count": item["board"]["30"]["count"],
                "bse_count": item["board"]["30"]["count"],
            }
            for item in valid
        ],
        "errors": errors,
    }


def _load_style_shock_snapshot(
    path: str | os.PathLike[str] | None,
    report_date: str,
) -> dict[str, object]:
    if path is None:
        return {
            "date": report_date,
            "status": "source_failed",
            "errors": ["未提供严重异动反馈报告"],
        }
    source = Path(path)
    try:
        text = source.read_text(encoding="utf-8")
    except OSError as exc:
        return {
            "date": report_date,
            "status": "source_failed",
            "errors": [f"{source.name}: {type(exc).__name__}"],
        }
    title_match = re.search(
        r"^#\s+严重异动反馈观察\s*·\s*(\d{4}-\d{2}-\d{2})\s*$",
        text,
        re.MULTILINE,
    )
    status_match = re.search(r"^-\s*状态：([^\n]+)$", text, re.MULTILINE)
    event_match = re.search(r"^-\s*窗口内事件：(\d+)\s*例", text, re.MULTILINE)
    if not title_match or title_match.group(1) != report_date or not status_match:
        return {
            "date": report_date,
            "status": "source_failed",
            "errors": [f"{source.name}: 日期或状态行无效"],
        }
    status_text = re.sub(r"[*_`]", "", status_match.group(1)).strip().lower()
    if "source_failed" in status_text or "源失败" in status_text:
        status = "source_failed"
    elif status_text.startswith("partial"):
        status = "partial"
    elif status_text.startswith("empty"):
        status = "empty"
    elif status_text.startswith("ok"):
        status = "ok"
    else:
        status = "source_failed"

    event_count = int(event_match.group(1)) if event_match else None
    if status == "empty" and event_count == 0:
        return {
            "date": report_date,
            "status": "empty",
            "event_count": 0,
            "horizons": {},
            "errors": [],
        }
    if status not in {"ok", "partial"} or event_count is None or event_count <= 0:
        return {
            "date": report_date,
            "status": status if status in {"partial", "source_failed"} else "source_failed",
            "event_count": event_count,
            "horizons": {},
            "errors": [f"{source.name}: 事件数或完整状态无效"],
        }

    row_re = re.compile(
        r"^\|\s*T\+(1|3|5|10)\s*\|\s*(\d+)\s*\|\s*"
        r"([+-]?\d+(?:\.\d+)?)%\s*\|\s*([+-]?\d+(?:\.\d+)?)%\s*\|\s*"
        r"(\d+)\s*/\s*(\d+)（(\d+)%）\s*\|",
        re.MULTILINE,
    )
    horizons: dict[str, dict[str, object]] = {}
    for match in row_re.finditer(text):
        horizon, sample, median_value, mean_value, positive, denominator, shown_rate = match.groups()
        sample_count = int(sample)
        positive_count = int(positive)
        denominator_count = int(denominator)
        if (
            horizon in horizons
            or sample_count <= 0
            or denominator_count != sample_count
            or positive_count > sample_count
            or int(shown_rate) != round(positive_count / sample_count * 100)
        ):
            return {
                "date": report_date,
                "status": "partial" if status == "partial" else "source_failed",
                "event_count": event_count,
                "horizons": {},
                "errors": [f"{source.name}: 汇总统计无法对账"],
            }
        horizons[horizon] = {
            "sample_count": sample_count,
            "median_pct": float(median_value),
            "mean_pct": float(mean_value),
            "positive_count": positive_count,
            "positive_rate": round(positive_count / sample_count, 3),
            "shown_rate_pct": int(shown_rate),
        }
    if set(horizons) != {str(value) for value in STYLE_SHOCK_HORIZONS}:
        return {
            "date": report_date,
            "status": "partial" if status == "partial" else "source_failed",
            "event_count": event_count,
            "horizons": {},
            "errors": [f"{source.name}: 缺少 T+1/T+3/T+5/T+10 汇总"],
        }
    return {
        "date": report_date,
        "status": status,
        "event_count": event_count,
        "horizons": horizons,
        "errors": [],
    }


def _style_rate_matches(rate: float, count: int, sample_count: int) -> bool:
    return math.isclose(
        rate,
        round(count / sample_count, 4),
        abs_tol=0.00005,
    )


def _normalize_style_low_price_bucket(
    raw: object,
    *,
    allow_unavailable_limits: bool,
) -> dict[str, object] | None:
    if not isinstance(raw, Mapping):
        return None
    sample_count = _style_exact_nonnegative_int(raw.get("sample_count"))
    if sample_count is None or sample_count <= 0:
        return None
    normalized: dict[str, object] = {"sample_count": sample_count}
    counts: dict[str, int] = {}
    for name in (
        "advance_count",
        "flat_count",
        "decline_count",
        "strong_gain_count",
        "strong_loss_count",
    ):
        value = _style_exact_nonnegative_int(raw.get(name))
        if value is None or value > sample_count:
            return None
        counts[name] = value
        normalized[name] = value
    if (
        counts["advance_count"]
        + counts["flat_count"]
        + counts["decline_count"]
        != sample_count
        or counts["strong_gain_count"] + counts["strong_loss_count"]
        > sample_count
    ):
        return None

    for name, count_name in (
        ("advance_rate", "advance_count"),
        ("strong_gain_rate", "strong_gain_count"),
        ("strong_loss_rate", "strong_loss_count"),
    ):
        value = _finite_float(raw.get(name))
        if (
            value is None
            or not 0 <= value <= 1
            or not _style_rate_matches(value, counts[count_name], sample_count)
        ):
            return None
        normalized[name] = value

    for name in ("pct_chg_median", "pct_chg_mean"):
        value = _finite_float(raw.get(name))
        if value is None or not -100 <= value <= 1_000:
            return None
        normalized[name] = value

    for prefix in ("limit_up", "limit_down"):
        count = _style_exact_nonnegative_int(raw.get(f"{prefix}_count"))
        rate = _finite_float(raw.get(f"{prefix}_rate"))
        if count is None or rate is None:
            if not allow_unavailable_limits or count is not None or rate is not None:
                return None
            normalized[f"{prefix}_count"] = None
            normalized[f"{prefix}_rate"] = None
            continue
        if (
            count > sample_count
            or not 0 <= rate <= 1
            or not _style_rate_matches(rate, count, sample_count)
        ):
            return None
        normalized[f"{prefix}_count"] = count
        normalized[f"{prefix}_rate"] = rate
    return normalized


def _load_style_low_price_snapshot(
    daily_root: str | os.PathLike[str] | None,
    report_date: str,
) -> dict[str, object]:
    """读取同日低价股统计；交易日缺源时不回退旧日，也不补零。"""

    def failed(reason: str, *, status: str = "source_failed") -> dict[str, object]:
        return {
            "date": report_date,
            "status": status,
            "errors": [reason],
        }

    if daily_root is None:
        return failed("未提供 daily 盘后归档目录")
    path = Path(daily_root) / report_date / "post-market.yaml"
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        return failed(f"{path.name}: {type(exc).__name__}")
    if not isinstance(raw, Mapping) or str(raw.get("date") or "") != report_date:
        return failed("盘后归档日期或顶层结构无效")
    raw_data = raw.get("raw_data")
    block = raw_data.get("low_price_effect") if isinstance(raw_data, Mapping) else None
    if not isinstance(block, Mapping):
        return failed("缺少 raw_data.low_price_effect")
    status = str(block.get("status") or "source_failed")
    gaps = [str(item).strip() for item in list(block.get("gaps") or []) if str(item).strip()]
    if status == "source_failed":
        return failed(str(block.get("error") or "低价股统计来源失败"))
    if status not in {"complete", "partial"}:
        return failed(f"低价股统计状态无效:{status}")
    if (status == "complete" and gaps) or (status == "partial" and not gaps):
        return failed("低价股统计状态与 gaps 不一致", status="partial")

    definition = block.get("definition")
    if (
        str(block.get("trade_date") or "") != report_date
        or not isinstance(definition, Mapping)
        or str(definition.get("version") or "") != "v1"
        or _finite_float(definition.get("low_price_max_yuan")) != 10.0
        or _finite_float(definition.get("very_low_price_max_yuan")) != 5.0
        or str(definition.get("classification_basis") or "")
        != "当日未复权收盘价"
    ):
        return failed("低价股统计日期或口径定义无效", status="partial")

    allow_unavailable = status == "partial"
    market = _normalize_style_low_price_bucket(
        block.get("market_benchmark"),
        allow_unavailable_limits=allow_unavailable,
    )
    low_price = _normalize_style_low_price_bucket(
        block.get("low_price"),
        allow_unavailable_limits=allow_unavailable,
    )
    bands_raw = block.get("bands")
    if market is None or low_price is None or not isinstance(bands_raw, list):
        return failed("低价股核心指标结构无效", status="partial")
    bands_by_key: dict[str, dict[str, object]] = {}
    expected_labels = {key: label for key, _, label in STYLE_LOW_PRICE_BANDS}
    for item in bands_raw:
        if not isinstance(item, Mapping):
            return failed("低价股价格分层存在非对象行", status="partial")
        key = str(item.get("key") or "")
        if key in bands_by_key or str(item.get("label") or "") != expected_labels.get(key):
            return failed("低价股价格分层身份或标签无效", status="partial")
        normalized = _normalize_style_low_price_bucket(
            item,
            allow_unavailable_limits=allow_unavailable,
        )
        if normalized is None:
            return failed(f"低价股价格分层指标无效:{key or 'unknown'}", status="partial")
        bands_by_key[key] = normalized
    if set(bands_by_key) != set(expected_labels):
        return failed("低价股价格分层必须恰好包含≤5元和5～10元", status="partial")

    bands = [bands_by_key[key] for key, _, _ in STYLE_LOW_PRICE_BANDS]
    for name in (
        "sample_count",
        "advance_count",
        "flat_count",
        "decline_count",
        "strong_gain_count",
        "strong_loss_count",
    ):
        if sum(int(item[name]) for item in bands) != int(low_price[name]):
            return failed(f"低价股价格分层无法与总计对账:{name}", status="partial")
    for name in ("limit_up_count", "limit_down_count"):
        total_value = low_price[name]
        band_values = [item[name] for item in bands]
        if total_value is None:
            if any(value is not None for value in band_values):
                return failed(f"低价股价格分层可用性不一致:{name}", status="partial")
        elif any(value is None for value in band_values) or sum(
            int(value) for value in band_values if value is not None
        ) != int(total_value):
            return failed(f"低价股价格分层无法与总计对账:{name}", status="partial")

    market_median = float(market["pct_chg_median"])
    low_median = float(low_price["pct_chg_median"])
    excess = _finite_float(block.get("low_price", {}).get("median_excess_vs_market_pp"))
    amount_share = _finite_float(block.get("low_price", {}).get("amount_share_pct"))
    if excess is None or not math.isclose(
        excess,
        round(low_median - market_median, 2),
        abs_tol=0.005,
    ):
        return failed("低价股相对全市场中位超额无法对账", status="partial")
    if amount_share is None:
        if status == "complete":
            return failed("低价股成交额占比缺失", status="partial")
    elif not 0 <= amount_share <= 100:
        return failed("低价股成交额占比越界", status="partial")

    coverage = block.get("coverage")
    eligible_count = (
        _style_exact_nonnegative_int(coverage.get("eligible_market_count"))
        if isinstance(coverage, Mapping)
        else None
    )
    if eligible_count != int(market["sample_count"]):
        return failed("低价股全市场样本与覆盖元数据不一致", status="partial")
    return {
        "date": report_date,
        "status": status,
        "definition": dict(definition),
        "market": market,
        "low_price": {
            **low_price,
            "median_excess_vs_market_pp": excess,
            "amount_share_pct": amount_share,
        },
        "bands": {
            key: bands_by_key[key] for key, _, _ in STYLE_LOW_PRICE_BANDS
        },
        "errors": gaps,
    }


def load_style_market_effect(
    daily_root: str | os.PathLike[str] | None,
    shock_report: str | os.PathLike[str] | None,
    report_date: str,
    *,
    report_is_open: bool | None = None,
    trade_db_path: str | os.PathLike[str] | None = None,
) -> dict[str, object]:
    """装载④风格固定模块：板型/低价股来自盘后 YAML，异动来自同日报告。"""

    low_price = _load_style_low_price_snapshot(daily_root, report_date)
    fact_date = report_date
    if trade_db_path is not None:
        from services.review_visual_context import load_visual_context
        fact_date = _market_fact_date(report_date, load_visual_context(trade_db_path, report_date))
        from services.review_calendar import load_review_context
        try:
            low_price_date, context = load_review_context(trade_db_path, report_date)
            if context is not None:
                low_price = {**_load_style_low_price_snapshot(daily_root, low_price_date),
                             "review_context": context}
        except (OSError, sqlite3.Error, ValueError, TypeError):
            low_price = {"date": report_date, "status": "source_failed",
                         "errors": ["低价股复盘日历未核验，不跨日猜测"]}
    return {
        "schema": STYLE_MARKET_EFFECT_SCHEMA,
        "report_date": report_date,
        "market": _load_style_market_snapshot(
            daily_root,
            report_date,
            report_is_open,
        ),
        "shock": _load_style_shock_snapshot(shock_report, fact_date),
        "low_price": low_price,
    }


def _style_format_signed_pct(value: object) -> str:
    number = float(value)
    return f"{number:+.1f}%"


def _style_low_price_signed_pct(value: object) -> str:
    return f"{float(value):+.2f}%"


def _style_low_price_rate_pct(value: object, *, digits: int = 1) -> str:
    return f"{float(value) * 100:.{digits}f}%"


def _style_low_price_bucket_attrs(
    prefix: str,
    bucket: Mapping[str, object],
) -> str:
    attrs = [
        f'data-{prefix}-sample-count="{int(bucket["sample_count"])}"',
        f'data-{prefix}-advance-count="{int(bucket["advance_count"])}"',
        f'data-{prefix}-advance-rate="{float(bucket["advance_rate"]):.4f}"',
        f'data-{prefix}-median-pct="{float(bucket["pct_chg_median"]):.2f}"',
        f'data-{prefix}-mean-pct="{float(bucket["pct_chg_mean"]):.2f}"',
        f'data-{prefix}-strong-gain-count="{int(bucket["strong_gain_count"])}"',
        f'data-{prefix}-strong-gain-rate="{float(bucket["strong_gain_rate"]):.4f}"',
        f'data-{prefix}-strong-loss-count="{int(bucket["strong_loss_count"])}"',
        f'data-{prefix}-strong-loss-rate="{float(bucket["strong_loss_rate"]):.4f}"',
    ]
    for name in ("limit_up", "limit_down"):
        count = bucket.get(f"{name}_count")
        rate = bucket.get(f"{name}_rate")
        attrs.append(
            f'data-{prefix}-{name.replace("_", "-")}-count="'
            f'{"unavailable" if count is None else int(count)}"'
        )
        attrs.append(
            f'data-{prefix}-{name.replace("_", "-")}-rate="'
            f'{"unavailable" if rate is None else f"{float(rate):.4f}"}"'
        )
    return " ".join(attrs)


def _render_style_low_price_effect(
    payload: Mapping[str, object] | None,
    report_date: str,
) -> str:
    def missing_fragment(missing_status: str) -> str:
        normalized_status = (
            "partial" if missing_status == "partial" else "source_failed"
        )
        return f'''<div class="style-low-price-effect" data-style-low-price-effect="missing-data"
    data-as-of="{escape(report_date)}" data-reviewed-through="{escape(report_date)}"
    data-source-status="{normalized_status}">
  <h3>低价股赚钱效应 · 收盘价≤10元</h3>
  <p>{STYLE_LOW_PRICE_EFFECT_MISSING_TEXT}</p>
</div>'''

    snapshot = payload.get("low_price") if isinstance(payload, Mapping) else None
    from services.review_calendar import review_fact_date
    try:
        fact_date = review_fact_date(snapshot, report_date)
    except (ValueError, TypeError, KeyError):
        return missing_fragment("source_failed")
    status = (
        str(snapshot.get("status") or "source_failed")
        if isinstance(snapshot, Mapping)
        else "source_failed"
    )
    if status not in {"complete", "partial"} or not isinstance(snapshot, Mapping):
        return missing_fragment(status)

    market = snapshot.get("market")
    low_price = snapshot.get("low_price")
    bands = snapshot.get("bands")
    if (
        str(snapshot.get("date") or "") != fact_date
        or not isinstance(market, Mapping)
        or not isinstance(low_price, Mapping)
        or not isinstance(bands, Mapping)
    ):
        return missing_fragment(status)
    try:
        band_items = [
            (attr_key, label, bands[key])
            for key, attr_key, label in STYLE_LOW_PRICE_BANDS
        ]
        if any(not isinstance(item, Mapping) for _, _, item in band_items):
            return missing_fragment(status)
        limit_texts = []
        for label, name in (("涨停率", "limit_up_rate"), ("跌停率", "limit_down_rate")):
            value = low_price.get(name)
            limit_texts.append(
                f"{label}未计算"
                if value is None
                else f"{label}{_style_low_price_rate_pct(value, digits=2)}"
            )
        amount_share = low_price.get("amount_share_pct")
        amount_text = (
            "成交额占比未计算"
            if amount_share is None
            else f"成交额占比{float(amount_share):.2f}%"
        )
        band_attrs = " ".join(
            _style_low_price_bucket_attrs(f"band-{attr_key}", item)
            for attr_key, _, item in band_items
        )
        band_visible = "；".join(
            f"{label}{int(item['sample_count'])}只（中位"
            f"{_style_low_price_signed_pct(item['pct_chg_median'])}、"
            f"上涨率{_style_low_price_rate_pct(item['advance_rate'])}、"
            f"≥5%占{_style_low_price_rate_pct(item['strong_gain_rate'])}、"
            f"≤-5%占{_style_low_price_rate_pct(item['strong_loss_rate'])}）"
            for _, label, item in band_items
        )
        low_attrs = _style_low_price_bucket_attrs("low", low_price)
    except (KeyError, TypeError, ValueError, OverflowError):
        return missing_fragment(status)

    partial_note = "本模块为部分覆盖，缺口见数据缺口。" if status == "partial" else ""
    history_open = history_close = ""
    calendar_attr = ''
    if fact_date != report_date:
        calendar_attr = 'data-review-calendar="closed"'
        history_open = (
            f'<p>[事实] 截至{fact_date[5:]}：{int(low_price["sample_count"])}只，中位'
            f'{_style_low_price_signed_pct(low_price["pct_chg_median"])}，上涨率'
            f'{_style_low_price_rate_pct(low_price["advance_rate"])}；{report_date[5:]}休市，展示历史。</p>'
            f'<details class="evidence" data-as-of="{fact_date}" data-items="4">'
            '<summary>完整统计与口径（4组）</summary>'
            f'<p>[事实] 报告日{report_date}休市，不新增当日统计；以下事实日期为{fact_date}，状态{status}。</p>')
        history_close = '</details>'
    html = f'''<div class="style-low-price-effect" data-style-low-price-effect="v1"
    data-as-of="{escape(fact_date)}" data-reviewed-through="{escape(report_date)}" {calendar_attr}
    data-source-status="{status}" data-definition-version="v1"
    data-low-price-max-yuan="10.0" data-very-low-price-max-yuan="5.0"
    data-market-sample-count="{int(market['sample_count'])}"
    data-market-median-pct="{float(market['pct_chg_median']):.2f}"
    data-median-excess-pp="{float(low_price['median_excess_vs_market_pp']):.2f}"
    data-amount-share-pct="{"unavailable" if amount_share is None else f'{float(amount_share):.2f}'}"
    {low_attrs} {band_attrs}>
  <h3>低价股赚钱效应 · 收盘价≤10元</h3>
  {history_open}
  <p><strong>[事实] 低价股赚钱效应：</strong>样本{int(low_price['sample_count'])}只，中位{_style_low_price_signed_pct(low_price['pct_chg_median'])}、均值{_style_low_price_signed_pct(low_price['pct_chg_mean'])}、上涨率{_style_low_price_rate_pct(low_price['advance_rate'])}；全市场中位{_style_low_price_signed_pct(market['pct_chg_median'])}，中位超额{float(low_price['median_excess_vs_market_pp']):+.2f}个百分点；{amount_text}；≥5%占{_style_low_price_rate_pct(low_price['strong_gain_rate'])}、≤-5%占{_style_low_price_rate_pct(low_price['strong_loss_rate'])}、{'、'.join(limit_texts)}。</p>
  <p><strong>[事实] 价格分层：</strong>{band_visible}。口径为当日未复权收盘价、沪深北A股剔除ST/退市及沪深B股、个股等权。{partial_note}</p>
  {history_close}
</div>'''
    from services.review_style_charts import low_price as render_low_price_chart
    return render_low_price_chart(html, snapshot, report_date)


def _render_style_shock_feedback(
    shock: Mapping[str, object], report_date: str
) -> str:
    status = str(shock.get("status") or "source_failed")
    if status == "empty" and _style_exact_nonnegative_int(shock.get("event_count")) == 0:
        return (
            f'<p data-style-shock-feedback="none" data-as-of="{escape(report_date)}" '
            f'data-source-status="empty" data-event-count="0">'
            f"{STYLE_SHOCK_FEEDBACK_NONE_TEXT}</p>"
        )
    horizons = shock.get("horizons")
    event_count = _style_exact_nonnegative_int(shock.get("event_count"))
    if (
        status not in {"ok", "partial"}
        or event_count is None
        or event_count <= 0
        or not isinstance(horizons, Mapping)
        or set(horizons) != {str(value) for value in STYLE_SHOCK_HORIZONS}
    ):
        normalized = "partial" if status == "partial" else "source_failed"
        return (
            f'<p data-style-shock-feedback="missing-data" data-as-of="{escape(report_date)}" '
            f'data-source-status="{normalized}">{STYLE_SHOCK_FEEDBACK_MISSING_TEXT}</p>'
        )

    attrs: list[str] = []
    visible: list[str] = []
    for horizon in STYLE_SHOCK_HORIZONS:
        item = horizons[str(horizon)]
        if not isinstance(item, Mapping):
            return (
                f'<p data-style-shock-feedback="missing-data" data-as-of="{escape(report_date)}" '
                f'data-source-status="source_failed">{STYLE_SHOCK_FEEDBACK_MISSING_TEXT}</p>'
            )
        sample_count = _style_exact_nonnegative_int(item.get("sample_count"))
        positive_count = _style_exact_nonnegative_int(item.get("positive_count"))
        median_pct = _finite_float(item.get("median_pct"))
        positive_rate = _finite_float(item.get("positive_rate"))
        shown_rate = _style_exact_nonnegative_int(item.get("shown_rate_pct"))
        if (
            sample_count is None
            or sample_count <= 0
            or positive_count is None
            or positive_count > sample_count
            or median_pct is None
            or positive_rate is None
            or shown_rate is None
        ):
            return (
                f'<p data-style-shock-feedback="missing-data" data-as-of="{escape(report_date)}" '
                f'data-source-status="source_failed">{STYLE_SHOCK_FEEDBACK_MISSING_TEXT}</p>'
            )
        prefix = f"data-t{horizon}"
        attrs.extend(
            (
                f'{prefix}-sample-count="{sample_count}"',
                f'{prefix}-median-pct="{median_pct:.1f}"',
                f'{prefix}-positive-count="{positive_count}"',
                f'{prefix}-positive-rate="{positive_rate:.3f}"',
            )
        )
        visible.append(
            f"T+{horizon} 中位{_style_format_signed_pct(median_pct)}、"
            f"正收益{positive_count}/{sample_count}（{shown_rate}%）"
        )
    return (
        f'<p data-style-shock-feedback="v1" data-as-of="{escape(report_date)}" '
        f'data-source-status="{escape(status)}" data-event-count="{event_count}" '
        f'{" ".join(attrs)}>[判断] 严重异动已实现反馈（事件{event_count}例）：'
        f'{"；".join(visible)}。各地平线仅统计已走满样本。</p>'
    )


def _render_style_market_effect(
    payload: Mapping[str, object] | None,
    report_date: str,
    *,
    fact_date: str | None = None,
) -> str:
    market = payload.get("market") if isinstance(payload, Mapping) else None
    shock = payload.get("shock") if isinstance(payload, Mapping) else None
    shock_fragment = _render_style_shock_feedback(
        shock if isinstance(shock, Mapping) else {}, fact_date or report_date
    )
    if not isinstance(market, Mapping):
        market = {}
    current = market.get("current")
    history = market.get("history")
    status = str(market.get("status") or "source_failed")
    if (
        status not in {"complete", "latest_available", "partial"}
        or not isinstance(current, Mapping)
        or not isinstance(history, list)
        or not history
    ):
        return f'''<div class="style-market-effect" data-style-market-effect="missing-data"
    data-as-of="{escape(report_date)}" data-reviewed-through="{escape(report_date)}"
    data-source-status="source_failed">
  <h3>风格化赚钱效应 · 板型与反馈</h3>
  <p>{STYLE_MARKET_EFFECT_MISSING_TEXT}</p>
  {shock_fragment}
</div>'''

    as_of = str(market.get("as_of") or "")
    board = current.get("board")
    if not _valid_date(as_of) or not isinstance(board, Mapping):
        return _render_style_market_effect(None, report_date, fact_date=fact_date)
    count = _style_exact_nonnegative_int(current.get("count"))
    first = _style_exact_nonnegative_int(current.get("first"))
    continuation = _style_exact_nonnegative_int(current.get("continuation"))
    max_height = _style_exact_nonnegative_int(current.get("max_height"))
    if None in {count, first, continuation, max_height}:
        return _render_style_market_effect(None, report_date, fact_date=fact_date)

    board_attrs: list[str] = []
    board_visible: list[str] = []
    for width in STYLE_BOARD_WIDTHS:
        item = board.get(str(width))
        if not isinstance(item, Mapping):
            return _render_style_market_effect(None, report_date, fact_date=fact_date)
        values = {
            key: _style_exact_nonnegative_int(item.get(key))
            for key in ("count", "first", "continuation", "max_height")
        }
        if any(value is None for value in values.values()):
            return _render_style_market_effect(None, report_date, fact_date=fact_date)
        board_attrs.extend(
            f'data-board-{width}-{key.replace("_", "-")}="{value}"'
            for key, value in values.items()
        )
        board_visible.append(
            f"{width}cm {values['count']}只（首板{values['first']} / "
            f"连板{values['continuation']}，最高{values['max_height']}板）"
        )

    bse = current.get("bse")
    if not isinstance(bse, list):
        return _render_style_market_effect(None, report_date, fact_date=fact_date)
    displayed = bse[:STYLE_MARKET_EFFECT_MAX_BSE_DISPLAY]
    bse_codes = [str(item.get("code") or "") for item in displayed if isinstance(item, Mapping)]
    bse_names = [str(item.get("name") or "") for item in displayed if isinstance(item, Mapping)]
    if len(bse_codes) != len(displayed) or len(bse_names) != len(displayed):
        return _render_style_market_effect(None, report_date, fact_date=fact_date)

    history_dates: list[str] = []
    history_totals: list[str] = []
    history_first: list[str] = []
    history_continuation: list[str] = []
    history_board: dict[int, list[str]] = {
        width: [] for width in STYLE_BOARD_WIDTHS
    }
    history_bse: list[str] = []
    history_visible: list[str] = []
    for item in history:
        if not isinstance(item, Mapping):
            return _render_style_market_effect(None, report_date, fact_date=fact_date)
        source_date = str(item.get("date") or "")
        total_value = _style_exact_nonnegative_int(item.get("limit_up_count"))
        first_value = _style_exact_nonnegative_int(item.get("first_board_count"))
        continuation_value = _style_exact_nonnegative_int(
            item.get("consecutive_board_count")
        )
        board_values = {
            width: _style_exact_nonnegative_int(item.get(f"board_{width}_count"))
            for width in STYLE_BOARD_WIDTHS
        }
        bse_value = _style_exact_nonnegative_int(item.get("bse_count"))
        if (
            not _valid_date(source_date)
            or total_value is None
            or first_value is None
            or continuation_value is None
            or any(value is None for value in board_values.values())
            or bse_value is None
            or first_value + continuation_value != total_value
            or sum(int(value) for value in board_values.values()) != total_value
            or board_values[30] != bse_value
        ):
            return _render_style_market_effect(None, report_date, fact_date=fact_date)
        history_dates.append(source_date)
        history_totals.append(str(total_value))
        history_first.append(str(first_value))
        history_continuation.append(str(continuation_value))
        for width in STYLE_BOARD_WIDTHS:
            history_board[width].append(str(board_values[width]))
        history_bse.append(str(bse_value))
        history_visible.append(
            f"{source_date[5:]} {total_value}/{first_value}/{continuation_value}/"
            f"{board_values[10]}/{board_values[20]}/{board_values[30]}"
        )

    board30 = board["30"]
    bse_text = (
        "本日无北交所涨停"
        if not bse_names
        else "北交所涨停：" + "、".join(
            f"{escape(name)}（{escape(code)}）"
            for name, code in zip(bse_names, bse_codes)
        )
        + (f"等{len(bse)}只" if len(bse) > len(displayed) else "")
    )
    as_of_note = "" if as_of == report_date else f"（最新可用 {as_of}）"
    html = f'''<div class="style-market-effect" data-style-market-effect="v1"
    data-as-of="{escape(as_of)}" data-reviewed-through="{escape(report_date)}"
    data-source-status="{escape(status)}" data-limit-up-count="{count}"
    data-first-board-count="{first}" data-consecutive-board-count="{continuation}"
    data-highest-board="{max_height}" {" ".join(board_attrs)}
    data-bse-count="{board30['count']}" data-bse-first="{board30['first']}"
    data-bse-continuation="{board30['continuation']}" data-bse-max-height="{board30['max_height']}"
    data-bse-displayed-count="{len(displayed)}" data-bse-codes="{escape(",".join(bse_codes), quote=True)}"
    data-bse-names="{escape("|".join(bse_names), quote=True)}"
    data-history-samples="{len(history_dates)}" data-history-dates="{",".join(history_dates)}"
    data-limit-up-series="{",".join(history_totals)}" data-first-board-series="{",".join(history_first)}"
    data-consecutive-board-series="{",".join(history_continuation)}"
    data-board-10-series="{",".join(history_board[10])}" data-board-20-series="{",".join(history_board[20])}"
    data-board-30-series="{",".join(history_board[30])}" data-bse-series="{",".join(history_bse)}">
  <h3>风格化赚钱效应 · 板型与反馈</h3>
  <p><strong>[事实] 涨停宽度与连板延续{escape(as_of_note)}：</strong>非ST涨停{count}只，首板{first}只、连板{continuation}只，最高{max_height}板；{'；'.join(board_visible)}。</p>
  <p><strong>[事实] 北交所 / 30cm：</strong>{bse_text}；最近{len(history_dates)}份可用盘后归档按“总涨停/首板/连板/10cm/20cm/30cm”为 {'，'.join(history_visible)}。</p>
  {shock_fragment}
</div>'''
    from services.review_style_charts import market_effect
    return market_effect(html, market, shock if isinstance(shock, Mapping) else {}, report_date)


def _style_market_effect_ops_fragments(
    payload: Mapping[str, object] | None,
) -> tuple[str, ...]:
    market = payload.get("market") if isinstance(payload, Mapping) else None
    shock = payload.get("shock") if isinstance(payload, Mapping) else None
    low_price = payload.get("low_price") if isinstance(payload, Mapping) else None
    fragments: list[str] = []
    market_status = str(market.get("status") or "source_failed") if isinstance(market, Mapping) else "source_failed"
    if market_status in {"source_failed", "partial"}:
        errors = market.get("errors") if isinstance(market, Mapping) else []
        reason = str(errors[0]) if isinstance(errors, list) and errors else "盘后板型归档不可判"
        fragments.append(
            '<p data-style-market-effect-ops="gap">[事实] '
            f"涨停宽度、连板延续与北交所数据不完整：{escape(reason[:240])}。</p>"
        )
    shock_status = str(shock.get("status") or "source_failed") if isinstance(shock, Mapping) else "source_failed"
    if shock_status in {"source_failed", "partial"}:
        errors = shock.get("errors") if isinstance(shock, Mapping) else []
        reason = str(errors[0]) if isinstance(errors, list) and errors else "严重异动反馈不可判"
        fragments.append(
            '<p data-style-shock-feedback-ops="gap">[事实] '
            f"严重异动反馈数据不完整：{escape(reason[:240])}。</p>"
        )
    low_price_status = (
        str(low_price.get("status") or "source_failed")
        if isinstance(low_price, Mapping)
        else "source_failed"
    )
    if low_price_status in {"source_failed", "partial"}:
        errors = low_price.get("errors") if isinstance(low_price, Mapping) else []
        reason = (
            str(errors[0])
            if isinstance(errors, list) and errors
            else "同日低价股统计不可判"
        )
        fragments.append(
            '<p data-style-low-price-effect-ops="gap">[事实] '
            f"{STYLE_LOW_PRICE_EFFECT_OPS_MARKER}：{escape(reason[:240])}。</p>"
        )
    return tuple(fragments)


_BOARD_BREAK_FIELDS = ("code", "name", "height", "change", "industry", "weighted", "pk", "divergence")
_BOARD_BREAK_HEADERS = ("代码", "股票", "连板[事实]", "断板日涨幅[事实]", "行业", "加权分及排名[判断]", "PK胜场及排名[判断]", "分歧[判断]")
_BOARD_BREAK_PK_HEADERS = ("代码", "股票", "连板[事实]", "断板日涨幅[事实]", "行业", "PK胜场及排名[判断]", "加权分[参考]")
_BOARD_BREAK_GAP = "断板反包排名数据不完整"


def _board_break_row(cells: Sequence[str], branch: str = "连续板断板") -> dict:
    if len(cells) != 8:
        raise ValueError("候选表列数异常")
    row = dict(zip(_BOARD_BREAK_FIELDS, cells))
    rebreak = re.fullmatch(r"反包后再断板（前段([1-9]\d*)板）", branch)
    if branch != "连续板断板" and (not rebreak or not 2 <= int(rebreak[1]) <= 100):
        raise ValueError("断板分支或前段连板高度异常")
    weighted = re.fullmatch(r"([+-]?\d+(?:\.\d+)?)(?:（第([1-9]\d*)名）)?", row["weighted"])
    pk = re.fullmatch(r"(\d+)胜（第([1-9]\d*)名）", row["pk"])
    if (
        not re.fullmatch(r"\d{6}", row["code"])
        or not row["name"]
        or not re.fullmatch(r"[1-9]\d*", row["height"])
        or (int(row["height"]) != 1 if rebreak else not 2 <= int(row["height"]) <= 100)
        or not re.fullmatch(r"[+-]?\d+(?:\.\d+)?%", row["change"])
        or not -100 <= float(row["change"][:-1]) <= 100
        or weighted is None
        or not math.isfinite(float(weighted[1]))
        or (pk is None and row["pk"] != "—")
        or row["divergence"] not in {"", "⚠"}
    ):
        raise ValueError("候选身份、数值或排名格式异常")
    row.update(score=float(weighted[1]), score_rank=int(weighted[2]) if weighted[2] else None,
               pk_wins=int(pk[1]) if pk else None, pk_rank=int(pk[2]) if pk else None, branch=branch)
    return row


def _check_board_break_rows(rows: list[dict], pk_status: str, attempted: int | None,
                            total: int | None, invalid: int | None, excluded: list[str]) -> None:
    codes = [row["code"] for row in rows]
    pk_only = bool(rows) and all(r["score_rank"] is None for r in rows)
    if len(set(codes)) != len(codes) or (not pk_only and [r["score_rank"] for r in rows] != list(range(1, len(rows) + 1))):
        raise ValueError("候选重复或加权排名不连续")
    if not pk_only and [r["score"] for r in rows] != sorted((r["score"] for r in rows), reverse=True):
        raise ValueError("加权分顺序异常")
    if pk_only and (excluded or (pk_status == "ok" and [r["pk_rank"] for r in rows] != sorted(r["pk_rank"] or 0 for r in rows))):
        raise ValueError("PK唯一排名必须全员参赛并按PK排列")
    if len(set(excluded)) != len(excluded) or not set(excluded) <= set(codes):
        raise ValueError("PK 未进池名单不属于候选")
    if pk_status != "not_run":
        if None in (attempted, total, invalid) or not 0 <= invalid <= attempted <= total:
            raise ValueError("PK 场次异常")
    if pk_status == "ok":
        ranked = [r for r in rows if r["pk_rank"] is not None]
        size = len(ranked)
        if (
            size < 2 or attempted != total or total != size * (size - 1) // 2
            or (not pk_only and sorted(r["pk_rank"] for r in ranked) != list(range(1, size + 1)))
            or (pk_only and any(r["pk_rank"] != 1 + sum(other["pk_rank"] < r["pk_rank"] for other in ranked) for r in ranked))
            or set(excluded) != {r["code"] for r in rows if r["pk_rank"] is None}
            or any(not 0 <= r["pk_wins"] < size for r in ranked)
            or sum(r["pk_wins"] for r in ranked) != attempted - invalid
            or [r["pk_wins"] for r in sorted(ranked, key=lambda r: r["pk_rank"])] != sorted((r["pk_wins"] for r in ranked), reverse=True)
        ):
            raise ValueError("PK 排名、胜场或完赛收据不一致")
    elif pk_status not in {"not_run", "skipped", "melted"} or any(r["pk_rank"] is not None for r in rows):
        raise ValueError("PK 未完成却存在排名")
    if pk_status == "skipped" and (len(rows) >= 2 or (attempted, total, invalid) != (0, 0, 0)):
        raise ValueError("PK skipped 与候选或场次不一致")
    for row in rows:
        expected = "⚠" if not pk_only and row["pk_rank"] is not None and abs(row["score_rank"] - row["pk_rank"]) >= 3 else ""
        if row["divergence"] != expected:
            raise ValueError("双榜分歧标记不一致")


def _parse_board_break_ranking(text: str | None, report_date: str) -> dict:
    """只消费正式 Markdown 的候选表与完整性收据，不重新评分或调用 LLM。"""
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest() if text else "unavailable"
    failed = dict(state="missing-data", status="source_failed", rows=[], prev_date="",
                  pk_status="missing", attempted=None, total=None, invalid=None,
                  excluded=[], notes=["同日报告缺失、失败或格式不完整"], digest=digest)
    if not text:
        return failed
    try:
        title = re.search(r"^# 断板反包观察清单 · (\d{4}-\d{2}-\d{2})\s+\[判断\]\s*$", text, re.M)
        prev = re.search(r"^> 上一交易日（T-1）：(\d{4}-\d{2}-\d{2})\s*$", text, re.M)
        if not title or title[1] != report_date or not prev or not _valid_date(prev[1]) or prev[1] >= report_date:
            raise ValueError("报告日期或上一交易日不匹配")
        footer_parts = text.split("## 脚注二：数据完整性")
        if len(footer_parts) != 2:
            raise ValueError("缺少唯一数据完整性收据")
        footer = footer_parts[1]
        if f"- 上一交易日（prev_trade_date）：{prev[1]}" not in footer:
            raise ValueError("上一交易日收据不一致")
        for source in ("prev_limit_up", "today_limit_up", "today_limit_down"):
            statuses = re.findall(rf"^\s*- {source}：(成功|失败)(?:（[^\n]*）)?\s*$", footer, re.M)
            if statuses != ["成功"]:
                raise ValueError("核心来源未全部成功")
        pk_lines = re.findall(r"^- PK：(.*)$", footer, re.M)
        if len(pk_lines) != 1:
            raise ValueError("PK 收据缺失或重复")
        match = re.fullmatch(r"状态=(ok|melted|skipped)，无效场=(\d+)，已打场次=(\d+)/(\d+)", pk_lines[0].strip())
        if match:
            pk_status, invalid, attempted, total = match[1], int(match[2]), int(match[3]), int(match[4])
        elif pk_lines[0].strip() == "未运行":
            pk_status, invalid, attempted, total = "not_run", None, None, None
        else:
            raise ValueError("PK 收据格式未知")
        pk_only = "## 候选清单（按PK排名；加权分仅供参考）" in text
        section_title = "按PK排名；加权分仅供参考" if pk_only else "按加权分降序"
        sections = re.findall(r"^## 候选清单（" + section_title + r"）\s*\n(.*?)(?=^## |\Z)", text, re.M | re.S)
        if len(sections) != 1 or len(re.findall(r"^## 候选清单（", text, re.M)) != 1:
            raise ValueError("候选区缺失或重复")
        lines = [line.strip() for line in sections[0].splitlines() if line.strip()]
        table_lines = [line for line in lines if line.startswith("|")]
        new_format = "另含连续四个开放日" in text
        rows = []
        if table_lines:
            if len(table_lines) < 3 or len(table_lines) != len(lines):
                raise ValueError("候选表被截断")
            headers = [c.strip() for c in table_lines[0].strip("|").split("|")]
            legacy_headers = ["代码", "名称", "连板", "断板日涨幅", "收盘", "6%参考位", "行业", "加权分及排名[判断]", "PK胜场及排名[判断]", "分歧⚠"]
            pk_headers = legacy_headers[:7] + ["PK胜场及排名[判断]", "加权分[参考]", "入选分支"]
            if headers not in ([pk_headers] if pk_only else [legacy_headers, legacy_headers + ["入选分支"]]):
                raise ValueError("候选表头不匹配")
            column_count = len(headers)
            new_format = new_format or column_count == 11
            if not re.fullmatch(r"\|(?:\s*:?-+:?\s*\|){" + str(column_count) + r"}", table_lines[1]):
                raise ValueError("候选表分隔符异常")
            for line in table_lines[2:]:
                cells = [c.strip() for c in line.strip("|").split("|")]
                if len(cells) != column_count:
                    raise ValueError("候选表列数异常")
                if pk_only:
                    rows.append(_board_break_row([cells[i] for i in (0, 1, 2, 3, 6, 8, 7)] + [""], cells[9]))
                else:
                    rows.append(_board_break_row([cells[i] for i in (0, 1, 2, 3, 6, 7, 8, 9)],
                                                  cells[10] if column_count == 11 else "连续板断板"))
                if pk_only != (rows[-1]["score_rank"] is None):
                    raise ValueError("候选排名口径与分数格式不一致")
        elif not ("今日无断板反包候选" in sections[0] and "核心数据源全部成功，本次为真实空候选（非采集故障）。" in sections[0]):
            raise ValueError("空榜没有健康空候选收据")
        branch_lines = re.findall(r"^- 反包后再断板分支：(.*)$", footer, re.M)
        if new_format or pk_only or branch_lines or any(row["branch"] != "连续板断板" for row in rows):
            receipt = re.fullmatch(r"(complete|partial|source_failed)；日期链：(.*)", branch_lines[0]) if len(branch_lines) == 1 else None
            if receipt is None:
                raise ValueError("新分支完整性收据缺失、重复或非法")
            if receipt[1] == "complete" and "新分支缺口：" in footer:
                raise ValueError("新分支complete与缺口收据冲突")
            if any(row["branch"] != "连续板断板" for row in rows):
                dates = [d.strip() for d in receipt[2].split("→")]
                if (len(dates) != 4 or any(not _valid_date(d) for d in dates)
                        or dates != sorted(set(dates)) or dates[-2:] != [prev[1], report_date]):
                    raise ValueError("反包候选四日日期链不完整或错位")
                source_dates = {"prior_limit_up": dates[0], "first_break_limit_up": dates[1],
                                "first_break_limit_down": dates[1], "rebound_limit_up": dates[2],
                                "today_limit_up": dates[3], "today_limit_down": dates[3]}
                for source, source_day in source_dates.items():
                    receipts = re.findall(rf"^  - {source}：(\d{{4}}-\d{{2}}-\d{{2}}) / ([^\n]+?) / (成功|失败)$", footer, re.M)
                    if len(receipts) != 1 or receipts[0][0] != source_day or receipts[0][2] != "成功":
                        raise ValueError("反包候选缺少成功且同日的历史/当日来源收据")
        excluded_lines = re.findall(r"^- PK 未进池[^：]*：(.*)$", footer, re.M)
        if len(excluded_lines) > 1:
            raise ValueError("PK 未进池收据重复")
        excluded = excluded_lines[0].strip().split("、") if excluded_lines else []
        _check_board_break_rows(rows, pk_status, attempted, total, invalid, excluded)
        if pk_only:
            if re.findall(r"^- 排名口径：(.*)$", footer, re.M) != ["all-candidates-pk-only-v1"]:
                raise ValueError("PK唯一排名缺少口径收据")
            if pk_status == "ok":
                scripts_path = str(_repo_root() / "scripts")
                if scripts_path not in sys.path:
                    sys.path.insert(0, scripts_path)
                from services.board_break.pk import rank_matches
                matches = []
                seen_pairs = set()
                counts = {row["code"]: 0 for row in rows}
                for a, b, winner, loser in re.findall(r"^- (\d{6}) vs (\d{6}) → 胜者 (\d{6})（负 (\d{6})）：", text, re.M):
                    pair = tuple(sorted((a, b)))
                    if a == b or pair in seen_pairs or not {a, b} <= counts.keys() or {winner, loser} != {a, b}:
                        raise ValueError("PK交手记录非法或重复")
                    seen_pairs.add(pair); counts[winner] += 1
                    matches.append(dict(a=a, b=b, winner=winner, state="valid"))
                expected_ranks = rank_matches(list(counts), counts, matches)
                if len(matches) != attempted-invalid or any(r["pk_wins"] != counts[r["code"]] or r["pk_rank"] != expected_ranks[r["code"]] for r in rows):
                    raise ValueError("PK名次与逐场交手重算不一致")
        dimensions = re.findall(r"^- 维度缺失/源失败：(.*)$", footer, re.M)
        if not dimensions or ("无" in dimensions and dimensions != ["无"]):
            raise ValueError("维度完整性收据缺失或冲突")
        pk_context_receipts = re.findall(r"^- PK附加证据覆盖：(.*)$", footer, re.M)
        if len(pk_context_receipts) > 1 or any(not r.strip() for r in pk_context_receipts):
            raise ValueError("PK附加证据覆盖收据重复或空白")
        if any(f"评价口径：{v}；" in text for v in ("sector-first-traded-board-v2", "industry-bounds-sector-priority-v3")) and rows and not pk_context_receipts:
            raise ValueError("新口径缺少PK附加证据覆盖收据")
        notes = [line.removeprefix("- ") for line in footer.splitlines()
                 if line.startswith(("- 主线板块：", "- 长周期乖离", "- 维度缺失/源失败："))
                 and line != "- 维度缺失/源失败：无"]
        notes.extend(line.strip().removeprefix("- ") for line in footer.splitlines()
                     if line.startswith(("- 反包后再断板分支：partial", "- 反包后再断板分支：source_failed", "  - 新分支缺口：")))
        notes.extend("PK附加证据覆盖：" + r for r in pk_context_receipts if r != "完整")
        if pk_status == "melted" or (invalid or 0) > 0:
            notes.append(f"PK 状态={pk_status}，已打 {attempted}/{total}，无效 {invalid}")
        if not rows and notes:
            raise ValueError("不完整来源不能证明空榜")
        return dict(state="v1" if rows else "none", status="partial" if notes else "ok",
                    rows=rows, prev_date=prev[1], pk_status=pk_status, attempted=attempted,
                    total=total, invalid=invalid, excluded=excluded, notes=notes, digest=digest, pk_only=pk_only)
    except (ValueError, OverflowError) as exc:
        failed["notes"] = [str(exc)]
        return failed


def _board_break_visible_cells(row: dict, pk_status: str) -> list[str]:
    cells = [row[key] for key in _BOARD_BREAK_FIELDS]
    if row.get("branch", "连续板断板") != "连续板断板":
        cells[2] = f"昨日{row['height']}板；{row['branch']}"
    if cells[6] == "—":
        cells[6] = "—（未进PK池）" if pk_status == "ok" else "—（PK未计算）"
    return cells[:5] + [cells[6], cells[5]] if row["score_rank"] is None else cells


def _render_board_break_ranking(payload: dict, report_date: str) -> str:
    rows = payload["rows"]
    attrs = {
        "data-board-break-ranking": payload["state"], "data-as-of": report_date,
        "data-source": "board-break", "data-source-status": payload["status"],
        "data-source-sha256": payload["digest"], "data-prev-date": payload["prev_date"],
        "data-candidate-count": len(rows) if payload["state"] != "missing-data" else "unavailable",
        "data-pk-status": payload["pk_status"], "data-pk-excluded": ",".join(payload["excluded"]),
        "data-ranking-mode": "pk_only" if payload.get("pk_only") else "legacy",
        **{f"data-pk-{key}": payload[key] if payload[key] is not None else "unavailable" for key in ("attempted", "total", "invalid")},
    }
    attrs_text = " ".join(f'{key}="{escape(str(value), quote=True)}"' for key, value in attrs.items())
    count = len(rows)
    items = count if count else 1
    label = f"{count} 只" if count else ("0 只；1 项状态" if payload["state"] == "none" else "1 项缺口")
    ranking_label = "PK排名；加权分仅参考" if payload.get("pk_only") else "候选双排名"
    parts = [f'<details class="evidence" data-as-of="{report_date}" data-items="{items}"><summary>断板反包{ranking_label}（{label}；PK {payload["pk_status"]}）</summary><div class="evidence-body">']
    if payload["state"] == "v1":
        parts.append(f'<table {attrs_text}><caption>[事实] {report_date} 断板反包候选 {count} 只，前一交易日 {payload["prev_date"]}；来源 board-break。[判断] {ranking_label}，不是反包成功概率，不构成买卖建议。</caption>')
        headers = _BOARD_BREAK_PK_HEADERS if payload.get("pk_only") else _BOARD_BREAK_HEADERS
        parts.append("<thead><tr>" + "".join(f"<th>{header}</th>" for header in headers) + "</tr></thead><tbody>")
        for row in rows:
            row_attrs = " ".join(f'data-{key}="{escape(row[key], quote=True)}"' for key in _BOARD_BREAK_FIELDS)
            row_attrs += f' data-branch="{escape(row["branch"], quote=True)}"'
            parts.append(f"<tr {row_attrs}>" + "".join(f"<td>{escape(cell)}</td>" for cell in _board_break_visible_cells(row, payload["pk_status"])) + "</tr>")
        parts.append("</tbody></table>")
    else:
        message = "[事实] 本日无断板反包候选，核心来源完整。" if payload["state"] == "none" else f"[事实] {_BOARD_BREAK_GAP}，本日无法判定。"
        parts.append(f"<p {attrs_text}>{message}</p>")
    if payload["attempted"] is not None:
        parts.append(f'<p>[事实] PK 状态={payload["pk_status"]}；已打 {payload["attempted"]}/{payload["total"]} 场，无效 {payload["invalid"]} 场。</p>')
    elif payload["pk_status"] == "not_run":
        parts.append("<p>[事实] PK 未运行，仅保留加权分；PK未计算。</p>")
    if payload["excluded"]:
        parts.append("<p>[事实] 未进 PK 池：" + escape("、".join(payload["excluded"])) + "；仍保留加权排名。</p>")
    parts.extend(f"<p>[事实] {escape(note)}</p>" for note in payload["notes"])
    parts.append("</div></details>")
    return "\n".join(parts)


def load_board_break_report(path: str | os.PathLike[str]) -> str | None:
    try:
        return Path(path).read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return None


def _inject_section_fragment(html: str, section_id: str, fragment: str) -> str:
    pattern = re.compile(
        rf'(<section\b[^>]*\bid=["\']{re.escape(section_id)}["\'][^>]*>)(.*?)(</section>)',
        re.IGNORECASE | re.DOTALL,
    )
    matches = list(pattern.finditer(html))
    if len(matches) != 1:
        raise ReportValidationError(
            "invalid_injection_target",
            f"自动模块要求唯一 section#{section_id}，实际 {len(matches)}",
            section=section_id,
        )
    match = matches[0]
    replacement = f"{match.group(1)}{match.group(2)}\n{fragment}\n{match.group(3)}"
    return html[: match.start()] + replacement + html[match.end() :]


def _validate_date(report_date: str) -> None:
    if not _valid_date(report_date):
        raise ReportValidationError(
            "invalid_date", "日期必须是有效的 YYYY-MM-DD"
        )


def _strip_legacy_section(html: str, section_id: str) -> str:
    """从 chunk 中移除一个旧版顶层 section。

    旧 scratchpad 可能仍带 exposure；新版正式组装在输出前确定性剔除。
    同名 section 重复时 fail-closed，不猜测应删哪一个。
    """

    pattern = re.compile(
        rf"<section\b(?=[^>]*\bid=[\"']{re.escape(section_id)}[\"'])[^>]*>.*?</section\s*>",
        re.IGNORECASE | re.DOTALL,
    )
    matches = list(pattern.finditer(html))
    if len(matches) > 1:
        raise ReportValidationError(
            "duplicate_removed_section",
            f"旧版 section#{section_id} 出现 {len(matches)} 次，拒绝自动删除",
            section=section_id,
        )
    return pattern.sub("", html, count=1)


def _checked_visual_context(payload, report_date):
    scripts_path = str(_repo_root() / "scripts")
    if scripts_path not in sys.path:
        sys.path.insert(0, scripts_path)
    from services.review_visual_context import validate_visual_context
    return validate_visual_context(payload, report_date)


def _market_fact_date(report_date, context=None):
    """Only a verified complete closed-day window authorizes historical market facts."""
    checked = _checked_visual_context(context, report_date)
    return checked['fact_date'] if checked['status'] == 'complete' else report_date


def attach_visual_context(html, report_date, context):
    context = _checked_visual_context(context, report_date)
    content = json.dumps(context, ensure_ascii=False, separators=(',', ':'), allow_nan=False).replace('<', '\\u003c')
    html = re.sub(r'<!-- review-context:start -->.*?<!-- review-context:end -->', '', html, flags=re.S)
    block = '<!-- review-context:start --><script type="application/json" id="review-visual-context">'+content+'</script><!-- review-context:end -->'
    return html.replace('</head>', block+'</head>', 1)


def attach_identity_flows(html: str, report_date: str, *, new_high_manifest: dict | None = None, raw_sources: dict | None = None, market_snapshot: dict | None = None, visual_context: dict | None = None) -> str:
    """Embed identity-derived display evidence without touching source facts."""
    _validate_date(report_date)
    scripts_path = str(_repo_root() / "scripts")
    if scripts_path not in sys.path:
        sys.path.insert(0, scripts_path)
    from services.review_identity_flows import build_identity_flows
    payload = build_identity_flows(new_high_manifest, raw_sources, report_date, visual_context=visual_context, market_snapshot=market_snapshot)
    content = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), allow_nan=False).replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
    html = re.sub(r'<!-- review-identity:start -->.*?<!-- review-identity:end -->', '', html, flags=re.S)
    block = '<!-- review-identity:start --><script type="application/json" id="review-identity-data">' + content + '</script><!-- review-identity:end -->'
    return html.replace('</head>', block + '</head>', 1)


def _load_visual_identity_inputs(tmp_path: Path, report_date: str) -> tuple[dict | None, dict | None]:
    """Optional read-only raw receipts; missing sources remain explicit in charts."""
    high = raw = None
    high_path = tmp_path / f"new_high_{report_date}.json"
    if high_path.is_file():
        try:
            high = load_new_high_structure_manifest(high_path, report_date)
        except ReportValidationError:
            high = {"status": "source_failed"}
    raw_path = tmp_path / f"visual_identity_sources_{report_date}.json"
    if raw_path.is_file():
        try:
            raw = json.loads(raw_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raw = {}  # Invalid file must not masquerade as an absent or empty cohort.
    return high, raw


def attach_visuals(html: str, report_date: str, *, illustration_dir: Path | None = None, visual_context: dict | None = None) -> str:
    """Attach offline, evidence-only charts; safe to repeat for an authorized report update.

    Figures project existing validated source cells in the browser. They do not
    query providers, alter source tables, add claims or bypass source validation.
    Existing reports are never discovered or rewritten by this helper.
    """
    _validate_date(report_date)
    if visual_context is not None:
        html = attach_visual_context(html, report_date, visual_context)
    for marker in ("styles", "script", "illustrations"):
        html = re.sub(rf"<!-- review-visuals-{marker}:start -->.*?<!-- review-visuals-{marker}:end -->", "", html, flags=re.S)
    root = Path(__file__).parent
    css = (root / "review_visuals.css").read_text(encoding="utf-8") + "\n" + (root / "review_reading.css").read_text(encoding="utf-8")
    js = (root / "review_visuals.js").read_text(encoding="utf-8") + "\n" + (root / "review_reading.js").read_text(encoding="utf-8")
    html = html.replace("</head>", f"<!-- review-visuals-styles:start --><style>{css}</style><!-- review-visuals-styles:end --></head>", 1)
    # Before the existing reader script: search and evidence controls see the charts.
    script = f"<!-- review-visuals-script:start --><script>{js}</script><!-- review-visuals-script:end -->"
    html = html.replace("<script>", script + "<script>", 1) if "<script>" in html else html.replace("</body>", script + "</body>", 1)
    directory = illustration_dir if illustration_dir is not None else _repo_root() / "data" / "reports" / "review-images" / report_date
    images = []
    for name, label in (("01-复盘摘要.png", "市场变化"), ("02-结构分化.png", "结构分化"), ("03-验证条件.png", "验证条件")):
        path = directory / name
        if not path.is_file():
            continue
        content = path.read_bytes()
        if not content.startswith(b"\x89PNG\r\n\x1a\n"):
            continue
        encoded = base64.b64encode(content).decode("ascii")
        images.append(f'<img loading="lazy" alt="{escape(report_date + " 复盘图解：" + label)}" src="data:image/png;base64,{encoded}">')
    if images:
        more = (f'<details><summary>展开另外{len(images) - 1}张复盘图解</summary>' + ''.join(images[1:]) + '</details>') if len(images) > 1 else ''
        illustration = ('<!-- review-visuals-illustrations:start --><figure class="rv-illustration" data-review-illustration="v1">'
                        + images[0] + '<figcaption>复盘摘要图 · imagegen 生成；精确数据与来源见下方图表及证据。</figcaption>'
                        + more + '</figure><!-- review-visuals-illustrations:end -->')
        html = re.sub(r'(?=<(?:div|section)\b[^>]*\bid=[\"\x27]tldr[\"\x27])', lambda _: illustration, html, count=1)
    return html


def render_report(
    tmp_dir: str | os.PathLike[str],
    report_date: str,
    *,
    emotion_leader_report: Mapping[str, object] | None = None,
    emotion_history_dir: str | os.PathLike[str] | None = None,
    emotion_open_dates: Sequence[str] | None = None,
    index_intraday_manifest: Mapping[str, object] | None = None,
    style_market_effect: Mapping[str, object] | None = None,
    fx_history_dir: str | os.PathLike[str] | None = None,
    fx_daily_dir: str | os.PathLike[str] | None = None,
    include_legacy_sections: bool = False,
    board_break_report: str | None = None,
    calendar_window: dict | None = None,
    feedback_trends: dict | None = None,
    consecutive_pool_trend: dict | None = None,
    sector_adjustment_risk: dict | None = None,
    delivery_window: dict | None = None,
    sector_increment: dict | None = None,
    trend_review_evidence: dict | None = None,
    followup_db_path: str | os.PathLike[str] | None = None,
    capacity_trend_db_path: str | os.PathLike[str] | None = None,
    strong_stock_feedback: dict | None = None,
    strong_stock_history: dict | None = None,
    index_repair: dict | None = None,
    theme_launch: dict | None = None,
    theme_feedback: dict | None = None,
    market_snapshot: dict | None = None,
    visual_context: dict | None = None,
    teacher_anchors: dict | None = None,
    market_strength_report: dict | None = None,
    zhong_prefix_effect: dict | None = None,
) -> str:
    """读取固定 chunk，包裹静态阅读器外壳并返回 HTML 字符串。

    默认使用不含 exposure/proj 的新版 7-chunk 布局。
    ``include_legacy_sections`` 仅用于旧归档迁移与回归校验。
    """

    _validate_date(report_date)
    fact_date = _market_fact_date(report_date, visual_context)
    tmp_path = Path(tmp_dir)
    chunk_order = CHUNK_ORDER if include_legacy_sections else CURRENT_CHUNK_ORDER
    chunks: dict[str, str] = {}
    missing: list[str] = []
    for chunk in chunk_order:
        path = _chunk_path(tmp_path, report_date, chunk)
        if not path.is_file():
            missing.append(path.name)
            continue
        chunks[chunk] = path.read_text(encoding="utf-8")
    if missing:
        raise ReportValidationError(
            "missing_chunk", f"缺少 chunk：{', '.join(missing)}"
        )
    scripts_path = str(_repo_root() / "scripts")
    if scripts_path not in sys.path:
        sys.path.insert(0, scripts_path)
    from services.review_teacher_anchors import load as load_teacher_anchors, render as render_teacher_anchors
    if teacher_anchors is None:
        teacher_anchors = load_teacher_anchors(tmp_path / f"teacher_anchors_{report_date}.html", report_date,
            capacity_trend_db_path or (_repo_root() / "data/trade.db"))
    if any(re.search(r"data-teacher-(?:observations|core-anchors|index-levels)\s*=", body) for body in chunks.values()):
        raise ReportValidationError("duplicate_teacher_anchors", "老师锚点由正式组装器注入，chunk 不得手写", section="teachers")
    chunks["s7t"] = _inject_section_fragment(chunks["s7t"], "teachers", render_teacher_anchors(teacher_anchors, report_date))
    if teacher_anchors['status'] in {'missing-data', 'source_failed'}:
        chunks["s8ops"] = _inject_section_fragment(chunks["s8ops"], "ops",
            '<p>[事实] 老师核心锚点与指数关键点位：'+escape(teacher_anchors['status'])+'；'+escape(teacher_anchors['reason'])+'。</p>')
    # 旧素材也须展示新增问题，缺证时只声明未知，不从量价强行识别投资者。
    capital_parser = _ReportParser()
    capital_parser.feed("\n".join(chunks.values()))
    if not capital_parser.structured_contracts["data-incremental-capital"]:
        chunks["s1"] = _inject_section_fragment(chunks["s1"], "s1",
            f'<p data-incremental-capital="missing-data" data-as-of="{report_date}" '
            f'data-reviewed-through="{report_date}" data-source-status="missing-data">'
            '[判断] 增量资金：无法识别。尚缺渠道交叉核验证据，成交额增加不能等同场外资金净流入。</p>')
        chunks["s8ops"] = _inject_section_fragment(chunks["s8ops"], "ops",
            '<p>[事实] 增量资金推断：missing-data，尚未完成来源、日期、支持与反证的交叉核验；不代表没有增量资金。</p>')
    if any(re.search(r"\bdata-(?:board|core)-feedback-trend\s*=", body, re.I) for body in chunks.values()):
        raise ReportValidationError("duplicate_feedback_trend", "反馈趋势由组装器统一生成，chunk 不得自行注入", section="s3")
    scripts_path = str(_repo_root() / "scripts")
    if scripts_path not in sys.path:
        sys.path.insert(0, scripts_path)
    if not include_legacy_sections:
        from services.review_templates import render_templates
        if any(re.search(r"\bdata-review-template\s*=", body, re.I) for body in chunks.values()):
            raise ReportValidationError("duplicate_review_template", "教学模板由组装器统一生成，chunk不得自行注入", section="s2")
        try:
            template_fragments, template_gap = render_templates(tmp_path, report_date)
        except (ValueError, OSError) as exc:
            raise ReportValidationError("invalid_review_template", str(exc), section="s2") from exc
        chunks["s2"] = _inject_section_fragment(chunks["s2"], "s2", template_fragments["sector"])
        chunks["s456"] = _inject_section_fragment(chunks["s456"], "s5", template_fragments["relay"])
        if template_gap:
            chunks["s8ops"] = _inject_section_fragment(chunks["s8ops"], "ops", f'<p data-review-template-gap="v1">{escape(template_gap)}</p>')
    from services.trend_leader.review_evidence import render as render_trend_review_evidence
    if any(re.search(r"\bdata-trend-review-evidence\s*=", body, re.I) for body in chunks.values()):
        raise ReportValidationError("duplicate_trend_review_evidence", "趋势证据由组装器统一生成，chunk不得自行注入", section="s5")
    trend_fragment, trend_gaps = render_trend_review_evidence(trend_review_evidence, report_date)
    chunks["s456"] = _inject_section_fragment(chunks["s456"], "s5", trend_fragment)
    if trend_gaps:
        chunks["s8ops"] = _inject_section_fragment(chunks["s8ops"], "ops", '<p>[事实] 趋势回踩及财务证据缺口：'+escape('；'.join(trend_gaps))+'；缺失不补零。</p>')
    from services.review_feedback_trends import render_feedback_trends

    from analyzers.strong_stock_feedback import render_html as render_strong_feedback
    if any(re.search(r"\bdata-(?:strong-stock-feedback|strong-feedback-history)\b", body, re.I) for body in chunks.values()):
        raise ReportValidationError("duplicate_strong_stock_feedback", "昨日涨停股反馈由组装器只读生成", section="s3")
    strong_fragment, strong_gap = render_strong_feedback(strong_stock_feedback, fact_date, history=strong_stock_history)
    chunks['s456'] = _inject_section_fragment(chunks['s456'], 's3', strong_fragment)
    if strong_gap:
        chunks['s8ops'] = _inject_section_fragment(chunks['s8ops'], 'ops', '<p>[事实] '+escape(strong_gap)+'</p>')

    if any(re.search(r"\bdata-market-followup\b", body, re.I) for body in chunks.values()):
        raise ReportValidationError("duplicate_market_followup", "盘面跟踪由组装器只读生成", section="s2")
    if followup_db_path is not None:
        from services.market_followup.report import review_fragment
        follow_html, follow_gap = review_fragment(fact_date, followup_db_path)
        if follow_html:
            chunks["s2"] = _inject_section_fragment(chunks["s2"], "s2", follow_html)
        if follow_gap:
            chunks["s8ops"] = _inject_section_fragment(chunks["s8ops"], "ops",
                "<p>[事实] 盘面跟踪 " + escape(follow_gap) + "，各项覆盖见②。</p>")

    from analyzers.theme_launch import render_html as render_theme_launch
    if any(re.search(r"\bdata-theme-launch\b", body, re.I) for body in chunks.values()):
        raise ReportValidationError("duplicate_theme_launch", "题材启动证据由正式组装器生成", section="s2")
    if theme_launch is not None:
        theme_fragment, theme_gap = render_theme_launch(theme_launch, report_date)
        chunks['s2'] = _inject_section_fragment(chunks['s2'], 's2', theme_fragment)
        if theme_gap:
            chunks['s8ops'] = _inject_section_fragment(chunks['s8ops'], 'ops', '<p>[事实] '+escape(theme_gap)+'</p>')
    from services.market_timing.index_repair import render_html as render_index_repair
    if any(re.search(r"\bdata-index-repair\b", body, re.I) for body in chunks.values()):
        raise ReportValidationError('duplicate_index_repair', '指数缺口修复由正式组装器生成', section='s1')
    if index_repair is not None:
        repair_fragment, repair_gap = render_index_repair(index_repair, report_date)
        chunks['s1'] = _inject_section_fragment(chunks['s1'], 's1', repair_fragment)
        if repair_gap:
            chunks['s8ops'] = _inject_section_fragment(chunks['s8ops'], 'ops', '<p>[事实] '+escape(repair_gap)+'</p>')

    from analyzers.theme_feedback import render_html as render_theme_feedback
    if any(re.search(r"\bdata-theme-feedback\b", body, re.I) for body in chunks.values()):
        raise ReportValidationError("duplicate_theme_feedback", "同题材次日反馈由正式组装器生成", section="s2")
    if theme_feedback is not None:
        feedback_fragment, feedback_gap = render_theme_feedback(theme_feedback, report_date, current_launch=theme_launch)
        chunks['s2'] = _inject_section_fragment(chunks['s2'], 's2', feedback_fragment)
        if feedback_gap:
            chunks['s8ops'] = _inject_section_fragment(chunks['s8ops'], 'ops', '<p>[事实] '+escape(feedback_gap)+'</p>')

    # 2026-11-05 用户停用展示；旧归档的来源核验仍由 validate_report 保留。
    if any(re.search(r"\bdata-sector-core-linkage\b", body, re.I) for body in chunks.values()):
        raise ReportValidationError("retired_sector_core_linkage", "板块核心联动已停用，请移除旧分块", section="s2")

    from services.emotion_leader.wave_evidence import render_html as render_wave_evidence
    if any(re.search(r"\bdata-wave-evidence\b", body, re.I) for body in chunks.values()):
        raise ReportValidationError("duplicate_wave_evidence", "波段证据卡由正式组装器生成", section="s3")
    if emotion_leader_report is not None:
        wave_fragment, wave_gap = render_wave_evidence(emotion_leader_report, fact_date)
        chunks['s456'] = _inject_section_fragment(chunks['s456'], 's3', wave_fragment)
        if wave_gap:
            chunks['s8ops'] = _inject_section_fragment(chunks['s8ops'], 'ops', '<p>[事实] '+escape(wave_gap)+'</p>')

    from analyzers.zhong_prefix_effect import render_html as render_zhong_prefix
    if any(re.search(r"\bdata-zhong-prefix-effect\b", body, re.I) for body in chunks.values()):
        raise ReportValidationError("duplicate_zhong_prefix", "中字头统计由正式组装器生成", section="s4")
    if zhong_prefix_effect is not None:
        zhong_fragment, zhong_gap = render_zhong_prefix(zhong_prefix_effect, report_date)
        chunks['s456'] = _inject_section_fragment(chunks['s456'], 's4', zhong_fragment)
        if zhong_gap:
            chunks['s8ops'] = _inject_section_fragment(chunks['s8ops'], 'ops', '<p>[事实] '+escape(zhong_gap)+'</p>')

    from analyzers.market_strength_report import render_html as render_market_strength
    if any(re.search(r"\bdata-market-strength\b", body, re.I) for body in chunks.values()):
        raise ReportValidationError("duplicate_market_strength", "涨跌广度由正式组装器生成", section="s2")
    if market_strength_report is not None:
        strength_fragment, strength_gap = render_market_strength(market_strength_report, fact_date)
        chunks['s2'] = _inject_section_fragment(chunks['s2'], 's2', strength_fragment)
        if strength_gap:
            chunks['s8ops'] = _inject_section_fragment(chunks['s8ops'], 'ops', '<p>[事实] '+escape(strength_gap)+'</p>')

    from services.volume_concentration.capacity_trend import read_snapshot, render_html as render_capacity_trend
    if any(re.search(r"\bdata-capacity-trend\s*=", body, re.I) for body in chunks.values()):
        raise ReportValidationError("duplicate_capacity_trend", "成交榜容量趋势由组装器只读生成", section="s2")
    capacity_snapshot = (read_snapshot(fact_date, capacity_trend_db_path)
                         if capacity_trend_db_path is not None else read_snapshot(fact_date))
    capacity_fragment, capacity_gap = render_capacity_trend(capacity_snapshot)
    chunks["s2"] = _inject_section_fragment(chunks["s2"], "s2", capacity_fragment)
    if capacity_gap:
        chunks["s8ops"] = _inject_section_fragment(chunks["s8ops"], "ops", '<p>[事实] '+escape(capacity_gap)+'；缺失不补零。</p>')

    if any(re.search(r"\bdata-index-futures-delivery(?:-brief)?\s*=", body, re.I) for body in chunks.values()):
        raise ReportValidationError("duplicate_index_futures_delivery", "股指期货交割提醒由组装器统一生成，chunk不得自行注入", section="s6")

    from services.sector_adjustment_risk.renderer import render as render_sector_risk
    if any(re.search(r"\bdata-sector-adjustment-risk\s*=", body, re.I) for body in chunks.values()):
        raise ReportValidationError("duplicate_sector_adjustment_risk", "板块调整风险由组装器统一生成，chunk不得自行注入", section="s2")
    risk_fragment, risk_gaps = render_sector_risk(sector_adjustment_risk, report_date)
    chunks["s2"] = _inject_section_fragment(chunks["s2"], "s2", risk_fragment)
    if risk_gaps:
        chunks["s8ops"] = _inject_section_fragment(chunks["s8ops"], "ops", '<p>[事实] 板块调整风险缺口：'+escape('；'.join(risk_gaps))+'；未核验不代表没有风险。</p>')

    from analyzers.sector_increment import render_html as render_sector_increment
    if any(re.search(r"\bdata-sector-increment\s*=", body, re.I) for body in chunks.values()):
        raise ReportValidationError("duplicate_sector_increment", "板块增量归因由组装器统一生成", section="s2")
    increment_fragment, increment_gaps = render_sector_increment(sector_increment, report_date)
    chunks["s2"] = _inject_section_fragment(chunks["s2"], "s2", increment_fragment)
    if increment_gaps:
        chunks["s8ops"] = _inject_section_fragment(chunks["s8ops"], "ops", '<p>[事实] 板块增量归因缺口：'+escape('；'.join(increment_gaps))+'；未计算不补零。</p>')

    feedback_fragment, feedback_gaps = render_feedback_trends(feedback_trends, report_date)
    from services.review_consecutive_pool import render as render_consecutive_pool
    if any(re.search(r"\bdata-consecutive-pool-trend\s*=", body, re.I) for body in chunks.values()):
        raise ReportValidationError("duplicate_consecutive_pool_trend", "连板池趋势由组装器统一生成", section="s3")
    pool_fragment, pool_gaps = render_consecutive_pool(consecutive_pool_trend, report_date)
    chunks["s456"] = _inject_section_fragment(chunks["s456"], "s3", pool_fragment)
    for gap in pool_gaps:
        chunks["s8ops"] = _inject_section_fragment(chunks["s8ops"], "ops", f'<p>[事实] 连板池趋势：{escape(gap)}。</p>')
    chunks["s456"] = _inject_section_fragment(chunks["s456"], "s3", feedback_fragment)
    for gap in feedback_gaps:
        chunks["s8ops"] = _inject_section_fragment(chunks["s8ops"], "ops", f'<p>[事实] {escape(gap)}；缺失不补零。</p>')
    from services.review_post_asset_quotes import render as render_post_asset_quotes

    if any("data-post-asset-quotes" in body for body in chunks.values()):
        raise ReportValidationError("duplicate_post_asset_quotes", "盘后报价由组装器从归档生成", section="s1")
    asset_fragment, asset_gaps = render_post_asset_quotes(fx_daily_dir or (_repo_root() / "daily"), fact_date)
    if asset_fragment:
        chunks["s1"], count = re.subn(
            r"""(<(table|p)\b[^>]*\bdata-cross-asset-context\s*=\s*["'](?:v1|missing-data)["'][^>]*>.*?</\2\s*>)""",
            lambda match: match.group(1) + "\n" + asset_fragment,
            chunks["s1"], flags=re.I | re.S,
        )
        if count != 1:
            raise ReportValidationError("invalid_injection_target", "盘后报价要求唯一大类资产证据", section="s1")
    if asset_gaps:
        chunks["s8ops"] = _inject_section_fragment(
            chunks["s8ops"], "ops", f'<p>[事实] 大类资产盘后报价缺口：{escape("；".join(asset_gaps))}。</p>'
        )
    if any(re.search(r"\bdata-board-break-ranking\s*=", body, re.I) for body in chunks.values()):
        raise ReportValidationError("duplicate_board_break_ranking",
                                    "断板反包排名由组装器统一生成，chunk 不得自行注入", section="s3")
    board_ranking = _parse_board_break_ranking(board_break_report, fact_date)
    chunks["s456"] = _inject_section_fragment(
        chunks["s456"], "s3", _render_board_break_ranking(board_ranking, fact_date)
    )
    if board_ranking["status"] != "ok":
        chunks["s8ops"] = _inject_section_fragment(
            chunks["s8ops"], "ops",
            f'<p>[事实] {_BOARD_BREAK_GAP}：{escape("；".join(board_ranking["notes"]))}；有效候选不代替缺失项。</p>',
        )
    if index_intraday_manifest is None:
        index_intraday_payload = load_index_intraday_manifest(
            tmp_path / f"index_intraday_{report_date}.json", report_date, visual_context=visual_context
        )
    else:
        index_intraday_payload = dict(index_intraday_manifest)
        _validate_index_intraday_manifest_payload(
            index_intraday_payload, report_date
        )
    if "data-rmb-fx-chart=" in chunks["s1"]:
        raise ReportValidationError(
            "duplicate_rmb_fx_chart",
            "s1 的人民币外汇图由组装器统一生成，chunk 不得自行注入",
            section="s1",
        )
    if "data-index-intraday-structure=" in chunks["s1"]:
        raise ReportValidationError(
            "duplicate_index_intraday_structure",
            "s1 的六指数15/30/60分钟结构由组装器统一生成，chunk不得自行注入",
            section="s1",
        )
    if "data-emotion-leader=" in chunks["s456"]:
        raise ReportValidationError(
            "duplicate_emotion_leader",
            "s3 的情绪核心模块由组装器统一生成，chunk 不得自行注入",
            section="s3",
        )
    if "data-emotion-change=" in chunks["s456"]:
        raise ReportValidationError(
            "duplicate_emotion_change",
            "s3 的情绪变化五段卡由组装器统一生成，chunk 不得自行注入",
            section="s3",
        )
    if "data-emotion-height-chart=" in chunks["s456"]:
        raise ReportValidationError(
            "duplicate_emotion_height_chart",
            "s3 的最近连板高度趋势图由组装器统一生成，chunk 不得自行注入",
            section="s3",
        )
    if "data-emotion-node=" in chunks["s456"]:
        raise ReportValidationError(
            "duplicate_emotion_node",
            "s6 的情绪高度节点联动由组装器统一生成，chunk 不得自行注入",
            section="s6",
        )
    if (
        "data-style-market-effect=" in chunks["s456"]
        or "data-style-low-price-effect=" in chunks["s456"]
        or "data-style-shock-feedback=" in chunks["s456"]
    ):
        raise ReportValidationError(
            "duplicate_style_market_effect",
            "s4 的板型、低价股与严重异动摘要由组装器统一生成，chunk 不得自行注入",
            section="s4",
        )

    if calendar_window is not None:
        from services.calendar_report import (
            refresh_event_ops, render_event_window, replace_event_window,
        )

        event_fragment, event_ops = render_event_window(calendar_window)
        chunks["s456"] = replace_event_window(chunks["s456"], event_fragment)
        chunks["s8ops"] = refresh_event_ops(chunks["s8ops"], event_ops)

    from services.index_futures_delivery import render_delivery_window

    delivery_fragment, delivery_brief, delivery_gap = render_delivery_window(delivery_window, report_date)
    chunks["s456"] = _inject_section_fragment(chunks["s456"], "s6", delivery_fragment)
    if delivery_brief:
        # 速览历史模板使用 div，正文使用 section；插在唯一标题后，不匹配嵌套 div 结尾。
        chunks["head"], count = re.subn(
            r'(<(?:div|section)\b[^>]*\bid=["\']tldr["\'][^>]*>\s*<h2\b[^>]*>.*?</h2>)',
            lambda match: match.group(1) + delivery_brief,
            chunks["head"], flags=re.I | re.S,
        )
        if count != 1:
            raise ReportValidationError("invalid_injection_target", "交割提醒要求唯一速览标题", section="tldr")
    if delivery_gap:
        chunks["s8ops"] = _inject_section_fragment(chunks["s8ops"], "ops", delivery_gap)

    fx_points, fx_status = _load_fx_chart_points(
        chunks["s1"], report_date, fx_history_dir, fx_daily_dir
    )
    chunks["s1"] = _inject_section_fragment(
        chunks["s1"],
        "s1",
        _render_fx_chart(fx_points, report_date, fx_status),
    )
    chunks["s1"] = _inject_section_fragment(
        chunks["s1"],
        "s1",
        _render_index_intraday(index_intraday_payload, report_date),
    )
    if index_intraday_payload.get("status") != "complete":
        chunks["s8ops"] = _inject_section_fragment(
            chunks["s8ops"],
            "ops",
            _index_intraday_ops_fragment(index_intraday_payload),
        )
    chunks["s456"] = _inject_section_fragment(
        chunks["s456"],
        "s3",
        _render_emotion_leader(emotion_leader_report, fact_date),
    )
    from services.emotion_leader.review_change import (
        build as build_emotion_change,
        render_html as render_emotion_change,
    )
    emotion_change = build_emotion_change(
        emotion_leader_report,
        fact_date,
        emotion_dir=emotion_history_dir,
        daily_dir=fx_daily_dir,
    )
    emotion_change_fragment, emotion_change_gap = render_emotion_change(
        emotion_change,
        fact_date,
    )
    chunks["s456"] = _inject_section_fragment(
        chunks["s456"],
        "s3",
        emotion_change_fragment,
    )
    if emotion_change_gap:
        chunks["s8ops"] = _inject_section_fragment(
            chunks["s8ops"],
            "ops",
            f'<p>[事实] {escape(emotion_change_gap)}；缺失不补零。</p>',
        )
    emotion_height_points, emotion_height_status = _load_emotion_height_points(
        emotion_leader_report,
        fact_date,
        emotion_history_dir,
        emotion_open_dates,
        fx_daily_dir,
    )
    chunks["s456"] = _inject_section_fragment(
        chunks["s456"],
        "s3",
        _render_emotion_height_chart(
            emotion_height_points,
            report_date,
            emotion_height_status,
        ),
    )
    chunks["s456"] = _inject_section_fragment(
        chunks["s456"],
        "s6",
        _render_emotion_node(emotion_leader_report, fact_date),
    )
    chunks["s456"] = _inject_section_fragment(
        chunks["s456"],
        "s4",
        _render_style_market_effect(style_market_effect, report_date, fact_date=fact_date),
    )
    chunks["s456"] = _inject_section_fragment(
        chunks["s456"],
        "s4",
        _render_style_low_price_effect(style_market_effect, report_date),
    )
    for fragment in _style_market_effect_ops_fragments(style_market_effect):
        chunks["s8ops"] = _inject_section_fragment(
            chunks["s8ops"],
            "ops",
            fragment,
        )
    if not include_legacy_sections:
        chunks["s7t"] = _strip_legacy_section(chunks["s7t"], "exposure")

    parts: list[str] = []
    for chunk in chunk_order:
        parts.append(
            f'<div class="report-chunk" data-report-chunk="{chunk}">\n'
            f"{chunks[chunk]}\n"
            "</div>"
        )

    css_path = Path(__file__).with_name("review_style.css")
    css = css_path.read_text(encoding="utf-8")
    body = "\n\n".join(parts)
    nav = NAV if include_legacy_sections else CURRENT_NAV
    side_nav = "\n".join(f'      <a href="#{item}">{title}</a>' for item, title in nav)
    mobile_nav = "\n".join(f'    <a href="#{item}">{title}</a>' for item, title in nav)
    year_month, day = report_date[:7].replace("-", " · "), report_date[8:]
    safe_date = escape(report_date)

    html = f'''<!doctype html>
<html class="no-js" lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>盘后复盘 · {safe_date}</title>
<meta name="description" content="{safe_date} 盘后复盘：市场、板块、情绪、风格、龙头与次日观察。">
<style>
{css}
</style>
</head>
<body>
<div class="reader-app" id="top">
<div aria-hidden="true" class="reading-progress"></div>
<header class="reader-toolbar">
  <a class="reader-brand" href="#top"><span>MARKET REVIEW</span><strong>盘后复盘档案</strong></a>
  <div class="reader-search">
    <input aria-label="搜索整份复盘" placeholder="搜索板块、老师或指标…" type="search">
    <div class="search-controls">
      <span></span>
      <button type="button" data-dir="prev" aria-label="上一个匹配">↑</button>
      <button type="button" data-dir="next" aria-label="下一个匹配">↓</button>
    </div>
  </div>
  <button class="evidence-toggle" type="button" aria-controls="report-document" aria-expanded="false">展开证据</button>
  <nav aria-label="移动章节导航" class="mobile-chapters">
{mobile_nav}
  </nav>
</header>
<div class="reader-layout">
  <aside class="reader-sidebar">
    <p>{year_month} · {day}</p>
    <nav aria-label="章节导航">
{side_nav}
    </nav>
    <small class="sidebar-note">八步复盘法 v1.5 · 多 Agent 完整采集 · compact-v2 只读产物</small>
  </aside>
  <main class="reader-main">
    <article class="report-document" id="report-document" data-report-schema="{REPORT_SCHEMA}" data-report-date="{safe_date}"{'' if include_legacy_sections else f' data-report-layout="{CURRENT_REPORT_LAYOUT}"'}>
{body}
    </article>
  </main>
</div>
<button class="back-to-top" type="button" aria-label="回到顶部">↑</button>
</div>
<script>
{JS}
</script>
</body>
</html>
'''
    high, raw = _load_visual_identity_inputs(tmp_path, report_date)
    # Standalone render remains a structural preview; the CLI attaches the
    # final verified manifest before write_report. Opt in here when raw
    # identity receipts are supplied alongside the chunks.
    if raw is not None or market_snapshot is not None:
        html = attach_identity_flows(html, report_date, new_high_manifest=high, raw_sources=raw, visual_context=visual_context, market_snapshot=market_snapshot)
    return attach_visuals(html, report_date, visual_context=visual_context)


def _atomic_write_report(html: str, output_path: str | os.PathLike[str]) -> Path:
    destination = Path(output_path).expanduser().resolve()
    destination.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(
        prefix=f".{destination.name}.", suffix=".tmp", dir=destination.parent
    )
    try:
        os.fchmod(fd, 0o644)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(html)
        os.replace(temp_name, destination)
    except Exception:
        try:
            os.unlink(temp_name)
        except FileNotFoundError:
            pass
        raise
    return destination


def write_report(
    html: str,
    output_path: str | os.PathLike[str],
    *,
    capacity_manifest: dict | None = None,
    new_high_manifest: dict | None = None,
    index_intraday_manifest: dict | None = None,
    exposure_context: ExposureValidationContext | None = None,
    board_break_report: str | None = None,
    visual_identity_sources: dict | None = None,
    market_snapshot: dict | None = None,
    visual_context: dict | None = None,
    teacher_anchors: dict | None = None,
    wave_evidence_report: dict | None = None,
    index_repair: dict | None = None,
    theme_launch: dict | None = None,
    theme_feedback: dict | None = None,
    market_strength_report: dict | None = None,
    zhong_prefix_effect: dict | None = None,
) -> Path:
    """带容量、滚动新高和指数分钟结构 sidecar 校验后原子落盘。"""

    if capacity_manifest is None:
        raise ReportValidationError(
            "missing_capacity_manifest",
            "write_report 落盘必须显式提供容量排名 sidecar",
            section="s5",
        )
    if new_high_manifest is None:
        raise ReportValidationError(
            "missing_new_high_manifest",
            "write_report 落盘必须显式提供滚动新高 sidecar",
            section="s5",
        )
    if index_intraday_manifest is None:
        raise ReportValidationError(
            "missing_index_intraday_manifest",
            "write_report 落盘必须显式提供指数分钟结构 sidecar",
            section="s1",
        )
    if board_break_report is None:
        parsed = _parse_report(html)
        if parsed.structured_contracts["data-board-break-ranking"][0].value != "missing-data":
            raise ReportValidationError("missing_board_break_source", "有效断板反包榜落盘必须提供同日报告原文", section="s3")
    validate_report(
        html,
        capacity_manifest=capacity_manifest,
        new_high_manifest=new_high_manifest,
        index_intraday_manifest=index_intraday_manifest,
        exposure_context=exposure_context,
        board_break_report=board_break_report,
        visual_identity_sources=visual_identity_sources,
        visual_context=visual_context,
        market_snapshot=market_snapshot,
        teacher_anchors=teacher_anchors,
        wave_evidence_report=wave_evidence_report,
        index_repair=index_repair,
        theme_launch=theme_launch,
        theme_feedback=theme_feedback,
        market_strength_report=market_strength_report,
        zhong_prefix_effect=zhong_prefix_effect,
    )
    return _atomic_write_report(html, output_path)


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[5]


class _ArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        self.print_usage(sys.stderr)
        raise ReportValidationError("usage", message)


def _build_parser() -> argparse.ArgumentParser:
    parser = _ArgumentParser(description=__doc__)
    parser.add_argument("tmp_dir", help="包含 7 个正式 HTML chunk 的临时目录")
    parser.add_argument("date", help="复盘交易日，YYYY-MM-DD")
    parser.add_argument(
        "--output",
        help="显式输出路径；省略时写入 data/reports/复盘_<DATE>.html",
    )
    parser.add_argument(
        "--capacity-manifest",
        help="容量排名 sidecar；省略时读取 TMP/capacity_<DATE>.json",
    )
    parser.add_argument(
        "--new-high-manifest",
        help="滚动新高 sidecar；省略时读取 TMP/new_high_<DATE>.json",
    )
    parser.add_argument(
        "--index-intraday-manifest",
        help="指数分钟结构 sidecar；省略时读取 TMP/index_intraday_<DATE>.json",
    )
    parser.add_argument(
        "--trade-db",
        help="只读市场/交易日历/组合事实库；省略时读取 data/trade.db",
    )
    parser.add_argument(
        "--calendar-source",
        help="只读宏观日程及抓取收据；省略时读取 tracking/calendar_auto.yaml",
    )
    parser.add_argument(
        "--emotion-leader-report",
        help="情绪核心生命周期 JSON；省略时读取 data/reports/emotion-leader/<DATE>.json",
    )
    parser.add_argument(
        "--emotion-history-dir",
        help="历史情绪核心 JSON 目录；省略时使用情绪核心日报所在目录，用于绘制最近连板高度趋势图",
    )
    parser.add_argument(
        "--fx-history-dir",
        help="历史复盘 HTML 目录；省略时读取 data/reports，用于绘制人民币外汇趋势图",
    )
    parser.add_argument(
        "--daily-dir",
        help="盘后 YAML 归档根目录；省略时读取 daily，用于④板型/北交所模块",
    )
    parser.add_argument(
        "--shock-feedback-report",
        help="严重异动反馈 Markdown；省略时读取 data/reports/shock-feedback/<DATE>.md",
    )
    parser.add_argument(
        "--board-break-report",
        help="断板反包排名 Markdown；省略时读取 data/reports/board-break/<DATE>.md",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    try:
        args = _build_parser().parse_args(argv)
        trade_db_path = args.trade_db or (_repo_root() / "data" / "trade.db")
        scripts_path = str(_repo_root() / "scripts")
        if scripts_path not in sys.path:
            sys.path.insert(0, scripts_path)
        from services.review_visual_context import load_visual_context
        visual_context = load_visual_context(trade_db_path, args.date)
        fact_date = _market_fact_date(args.date, visual_context)
        emotion_path = args.emotion_leader_report or (
            _repo_root() / "data" / "reports" / "emotion-leader" / f"{fact_date}.json"
        )
        emotion_report = load_emotion_leader_report(emotion_path, fact_date)
        emotion_history_dir = args.emotion_history_dir or Path(emotion_path).parent
        from services.calendar_report import load_event_window
        from services.index_futures_delivery import load_delivery_window
        from services.emotion_leader.suspensions import reconcile_report_file

        emotion_report = reconcile_report_file(emotion_report, trade_db_path, fact_date)
        if emotion_report and "tracking_calendar" not in emotion_report:
            from services.emotion_leader.tracking import load_tracking_calendar
            try:
                with sqlite3.connect(f"{Path(trade_db_path).resolve().as_uri()}?mode=ro", uri=True) as tracking_conn:
                    emotion_report = {**emotion_report, "tracking_calendar": load_tracking_calendar(tracking_conn, fact_date)}
            except sqlite3.Error:
                pass

        calendar_window = load_event_window(
            args.calendar_source or (_repo_root() / "tracking" / "calendar_auto.yaml"),
            trade_db_path,
            args.date,
        )
        emotion_open_dates = load_emotion_open_dates(trade_db_path, args.date)
        fx_history_dir = args.fx_history_dir or (
            _repo_root() / "data" / "reports"
        )
        index_intraday_manifest_path = args.index_intraday_manifest or (
            Path(args.tmp_dir) / f"index_intraday_{args.date}.json"
        )
        index_intraday_manifest = load_index_intraday_manifest(
            index_intraday_manifest_path, args.date, visual_context=visual_context
        )
        daily_root = args.daily_dir or (_repo_root() / "daily")
        new_high_manifest_path = args.new_high_manifest or (
            Path(args.tmp_dir) / f"new_high_{args.date}.json"
        )
        new_high_manifest = load_new_high_structure_manifest(
            new_high_manifest_path, args.date
        )
        from services.review_chart_market import load_chart_market
        market_snapshot = load_chart_market(daily_root, visual_context['fact_date'],
            previous_date=(new_high_manifest.get('trade_dates') or [None, None])[-2])
        shock_feedback_report = args.shock_feedback_report or (
            _repo_root()
            / "data"
            / "reports"
            / "shock-feedback"
            / f"{fact_date}.md"
        )
        style_market_effect = load_style_market_effect(
            daily_root,
            shock_feedback_report,
            args.date,
            trade_db_path=trade_db_path,
            report_is_open=(
                args.date in emotion_open_dates
                if emotion_open_dates is not None
                else None
            ),
        )
        board_break_report = load_board_break_report(args.board_break_report or (
            _repo_root() / "data" / "reports" / "board-break" / f"{fact_date}.md"
        ))
        from services.review_feedback_trends import load_feedback_trends
        from services.sector_adjustment_risk.renderer import load_for_review as load_sector_risk

        feedback_trends = load_feedback_trends(daily_root, emotion_history_dir, trade_db_path, args.date)
        from services.review_consecutive_pool import load as load_consecutive_pool
        consecutive_pool_trend = load_consecutive_pool(daily_root, trade_db_path, args.date)
        sector_risk = load_sector_risk(daily_root, _repo_root()/"data/reports/sector-adjustment-risk", args.date, trade_db_path)
        from analyzers.sector_increment import load_for_review as load_sector_increment
        sector_increment = load_sector_increment(daily_root, args.date, trade_db_path)
        from analyzers.strong_stock_feedback import load_snapshot as load_strong_feedback
        strong_stock_feedback = load_strong_feedback(daily_root, fact_date)
        from analyzers.strong_stock_feedback_history import build as build_strong_history
        strong_stock_history = build_strong_history(daily_root, fact_date, current=strong_stock_feedback, db_path=trade_db_path)
        from analyzers.zhong_prefix_effect import load_for_review as load_zhong_prefix
        zhong_prefix_effect = load_zhong_prefix(daily_root, args.date, trade_db_path)
        from analyzers.market_strength import load as load_market_strength
        market_strength_report = load_market_strength(fact_date, daily_dir=daily_root, db_path=trade_db_path)
        from analyzers.theme_launch import load_for_review as load_theme_launch
        theme_launch = load_theme_launch(daily_root, args.date, trade_db_path)
        from analyzers.theme_feedback import load_for_review as load_theme_feedback
        theme_feedback = load_theme_feedback(daily_root, args.date, trade_db_path)
        from services.market_timing.index_repair import load_for_review as load_index_repair
        index_repair = load_index_repair(trade_db_path, args.date)
        from services.trend_leader.review_evidence import load_for_review as load_trend_review_evidence
        trend_review_evidence = load_trend_review_evidence(_repo_root()/"data/reports/trend-leader", args.date, trade_db_path)
        from services.review_teacher_anchors import load as load_teacher_anchors
        teacher_anchors = load_teacher_anchors(Path(args.tmp_dir) / f"teacher_anchors_{args.date}.html", args.date, trade_db_path)
        html = render_report(
            args.tmp_dir,
            args.date,
            emotion_leader_report=emotion_report,
            emotion_history_dir=emotion_history_dir,
            emotion_open_dates=emotion_open_dates,
            index_intraday_manifest=index_intraday_manifest,
            style_market_effect=style_market_effect,
            fx_history_dir=fx_history_dir,
            fx_daily_dir=daily_root,
            board_break_report=board_break_report,
            calendar_window=calendar_window,
            feedback_trends=feedback_trends,
            consecutive_pool_trend=consecutive_pool_trend,
            sector_adjustment_risk=sector_risk,
            delivery_window=load_delivery_window(trade_db_path, args.date),
            sector_increment=sector_increment,
            trend_review_evidence=trend_review_evidence,
            followup_db_path=trade_db_path,
            capacity_trend_db_path=trade_db_path,
            strong_stock_feedback=strong_stock_feedback,
            strong_stock_history=strong_stock_history,
            index_repair=index_repair,
            theme_launch=theme_launch,
            theme_feedback=theme_feedback,
            visual_context=visual_context,
            market_snapshot=market_snapshot,
            teacher_anchors=teacher_anchors,
            market_strength_report=market_strength_report,
            zhong_prefix_effect=zhong_prefix_effect,
        )
        manifest_path = args.capacity_manifest or (
            Path(args.tmp_dir) / f"capacity_{args.date}.json"
        )
        capacity_manifest = load_capacity_manifest(manifest_path, args.date)
        # Respect --new-high-manifest overrides as well as the default scratch path.
        _, visual_raw = _load_visual_identity_inputs(Path(args.tmp_dir), args.date)
        html = attach_identity_flows(html, args.date, new_high_manifest=new_high_manifest, raw_sources=visual_raw, visual_context=visual_context, market_snapshot=market_snapshot)
        exposure_context = None
        parsed = _parse_report(html)
        if _requires_exposure_validation_context(parsed):
            exposure_context = load_exposure_validation_context(
                trade_db_path,
                args.date,
            )
        metrics = validate_report(
            html,
            followup_db_path=trade_db_path,
            capacity_manifest=capacity_manifest,
            new_high_manifest=new_high_manifest,
            index_intraday_manifest=index_intraday_manifest,
            exposure_context=exposure_context,
            board_break_report=board_break_report,
            sector_adjustment_risk=sector_risk,
            sector_increment=sector_increment,
            trend_review_evidence=trend_review_evidence,
            style_market_effect=style_market_effect,
            visual_identity_sources=visual_raw,
            strong_stock_feedback=strong_stock_feedback,
            strong_stock_history=strong_stock_history,
            index_repair=index_repair,
            theme_launch=theme_launch,
            theme_feedback=theme_feedback,
            visual_context=visual_context,
            market_snapshot=market_snapshot,
            teacher_anchors=teacher_anchors,
            market_strength_report=market_strength_report,
            zhong_prefix_effect=zhong_prefix_effect,
            wave_evidence_report=emotion_report,
        )
        output = args.output or (_repo_root() / "data" / "reports" / f"复盘_{args.date}.html")
        path = _atomic_write_report(html, output)
    except ReportValidationError as exc:
        print(f"FAIL {exc}", file=sys.stderr)
        return 1
    except OSError as exc:
        print(f"FAIL [io_error] {exc}", file=sys.stderr)
        return 1

    target_note = "（超过 6,000 目标）" if metrics.visible_target_exceeded else ""
    print(
        "OK 已落盘:",
        path,
        f"正文={metrics.visible_chars}字/{metrics.visible_tables}表/{metrics.visible_rows}行{target_note}",
        f"证据={metrics.evidence_chars}字/{metrics.evidence_tables}表/{metrics.evidence_rows}行",
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
