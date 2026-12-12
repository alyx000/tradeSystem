"""
机构扎堆调研分析与本地归档服务（按个股 + 按申万二级行业聚合 + 环比升温）。

边界约束：
- 仅消费 `EastmoneyProvider.get_institution_surveys` 的公开调研记录，全部输出 `[事实]` 计数与聚合；
- 默认过滤纯「业绩说明会 / 业绩预告说明会 / 路演活动」噪音，保留「特定对象调研 / 现场参观 / 分析师会议 / 电话会议」等机构主动调研（可用 `include_briefings=True` 保留全部）；
- 申万二级行业映射只读复用本地库或 Tushare 静态快照，缺失标「未分类」，绝不伪造归属；
- 不写 SQLite 业务表/关注池/计划层，不新增定时调度或推送。
"""
from __future__ import annotations

from collections import defaultdict
from datetime import date as dt_date, datetime, timedelta
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import tempfile
from typing import Any
from zoneinfo import ZoneInfo

from providers.eastmoney_provider import EASTMONEY_SURVEY_SOURCE
from providers.tencent_provider import normalize_trade_date

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_ARCHIVE_ROOT = REPO_ROOT / "data" / "reports" / "institution-survey"
_SHANGHAI = ZoneInfo("Asia/Shanghai")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")

_BRIEFING_KEYWORDS = ("业绩说明会", "业绩预告说明会", "路演活动", "媒体采访", "新闻发布会")


def _esc_md(val: Any) -> str:
    return str(val or "").replace("|", "｜").replace("\r", " ").replace("\n", " ").strip() or "—"


def is_briefing_only(survey_way: str) -> bool:
    """判断是否属于纯业绩说明会/路演等非定向机构调研。"""
    text = str(survey_way or "").strip()
    if not text:
        return False
    # 若同时包含“特定对象调研/现场参观/分析师会议/电话会议/一对一沟通”，仍视作机构调研保留
    if any(k in text for k in ("特定对象调研", "现场参观", "分析师会议", "电话会议", "一对一沟通")):
        return False
    return any(k in text for k in _BRIEFING_KEYWORDS)


def _aggregate_window(
    records: list[dict[str, Any]],
    sector_map: dict[str, str],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """将窗口内调研记录分别按个股与申万二级行业聚合。"""
    stock_agg: dict[str, dict[str, Any]] = {}
    for r in records:
        ts_code = str(r.get("ts_code") or r.get("code") or "").strip()
        if not ts_code:
            continue
        org_count = int(r.get("org_count") or 0)
        entry = stock_agg.setdefault(
            ts_code,
            {
                "ts_code": ts_code,
                "name": str(r.get("name") or "").strip(),
                "sector": sector_map.get(ts_code, "未分类"),
                "total_orgs": 0,
                "survey_times": 0,
                "max_single_orgs": 0,
                "latest_notice_date": "",
                "latest_survey_date": "",
                "ways": set(),
            },
        )
        entry["total_orgs"] += org_count
        entry["survey_times"] += 1
        entry["max_single_orgs"] = max(entry["max_single_orgs"], org_count)
        nd = str(r.get("notice_date") or "")
        sd = str(r.get("survey_date") or "")
        if nd > entry["latest_notice_date"]:
            entry["latest_notice_date"] = nd
        if sd > entry["latest_survey_date"]:
            entry["latest_survey_date"] = sd
        if r.get("survey_way"):
            entry["ways"].add(str(r["survey_way"]).strip())

    stocks_list: list[dict[str, Any]] = []
    for item in stock_agg.values():
        stocks_list.append({
            "ts_code": item["ts_code"],
            "name": item["name"],
            "sector": item["sector"],
            "total_orgs": item["total_orgs"],
            "survey_times": item["survey_times"],
            "max_single_orgs": item["max_single_orgs"],
            "latest_notice_date": item["latest_notice_date"],
            "latest_survey_date": item["latest_survey_date"],
            "survey_ways": sorted(item["ways"]),
        })
    stocks_list.sort(key=lambda x: (-x["total_orgs"], -x["survey_times"], x["ts_code"]))

    sec_agg: dict[str, dict[str, Any]] = defaultdict(
        lambda: {"sector": "", "company_count": 0, "total_orgs": 0, "survey_times": 0, "top_stocks": []}
    )
    for st in stocks_list:
        sec = st["sector"]
        s = sec_agg[sec]
        s["sector"] = sec
        s["company_count"] += 1
        s["total_orgs"] += st["total_orgs"]
        s["survey_times"] += st["survey_times"]
        if len(s["top_stocks"]) < 3:
            s["top_stocks"].append(f"{st['name']}({st['total_orgs']}家)")

    sectors_list: list[dict[str, Any]] = []
    for s in sec_agg.values():
        avg_orgs = round(s["total_orgs"] / s["company_count"], 1) if s["company_count"] > 0 else 0.0
        sectors_list.append({
            "sector": s["sector"],
            "company_count": s["company_count"],
            "total_orgs": s["total_orgs"],
            "survey_times": s["survey_times"],
            "avg_orgs_per_company": avg_orgs,
            "top_stocks": s["top_stocks"],
        })
    sectors_list.sort(key=lambda x: (-x["total_orgs"], -x["company_count"], x["sector"]))
    return stocks_list, sectors_list


def analyze_institution_surveys(
    records: list[dict[str, Any]],
    *,
    end_date: str,
    days: int = 7,
    include_briefings: bool = False,
    sector_map: dict[str, str] | None = None,
    top_stocks: int = 20,
    top_sectors: int = 15,
    truncated: bool = False,
) -> dict[str, Any]:
    """分析最近 N 个自然日 vs 前 N 个自然日的机构调研扎堆与行业升温。"""
    if not isinstance(days, int) or isinstance(days, bool) or days < 1 or days > 90:
        raise ValueError("days 必须在 1..90 之间")
    if (
        not isinstance(top_stocks, int)
        or isinstance(top_stocks, bool)
        or top_stocks < 1
        or not isinstance(top_sectors, int)
        or isinstance(top_sectors, bool)
        or top_sectors < 1
    ):
        raise ValueError("top_stocks 与 top_sectors 必须为正整数")

    end_iso = normalize_trade_date(end_date)
    if not end_iso:
        raise ValueError("end_date 不能为空")
    end_d = dt_date.fromisoformat(end_iso)
    recent_start = (end_d - timedelta(days=days - 1)).isoformat()
    prev_end = (end_d - timedelta(days=days)).isoformat()
    prev_start = (end_d - timedelta(days=2 * days - 1)).isoformat()

    sec_map = sector_map or {}
    filtered_briefings = 0
    recent_rows: list[dict[str, Any]] = []
    prev_rows: list[dict[str, Any]] = []

    for r in records or []:
        nd = str(r.get("notice_date") or "")
        if not (prev_start <= nd <= end_iso):
            continue
        if not include_briefings and is_briefing_only(str(r.get("survey_way") or "")):
            filtered_briefings += 1
            continue
        if recent_start <= nd <= end_iso:
            recent_rows.append(r)
        else:
            prev_rows.append(r)

    recent_stocks, recent_sectors = _aggregate_window(recent_rows, sec_map)
    _prev_stocks, prev_sectors = _aggregate_window(prev_rows, sec_map)
    prev_sec_map = {s["sector"]: s for s in prev_sectors}

    # 按 NOTICE_DATE DESC 拉取时，截断优先丢弃最旧的上期记录，故 truncated=True 时禁用环比增量防虚高
    prev_window_complete = not truncated
    sectors_enriched: list[dict[str, Any]] = []
    for s in recent_sectors:
        if prev_window_complete:
            prev = prev_sec_map.get(s["sector"])
            prev_orgs: int | None = prev["total_orgs"] if prev else 0
            prev_cos: int | None = prev["company_count"] if prev else 0
            delta_orgs: int | None = s["total_orgs"] - prev_orgs
            delta_cos: int | None = s["company_count"] - prev_cos
        else:
            prev_orgs = None
            prev_cos = None
            delta_orgs = None
            delta_cos = None
        sectors_enriched.append({
            **s,
            "prev_total_orgs": prev_orgs,
            "delta_orgs": delta_orgs,
            "prev_company_count": prev_cos,
            "delta_companies": delta_cos,
        })

    heating_sectors = (
        sorted(
            [
                s
                for s in sectors_enriched
                if s["delta_orgs"] is not None and s["delta_orgs"] > 0 and s["sector"] != "未分类"
            ],
            key=lambda x: (-x["delta_orgs"], -x["total_orgs"], x["sector"]),
        )[:top_sectors]
        if prev_window_complete
        else []
    )

    mapped_companies = sum(1 for st in recent_stocks if st["sector"] != "未分类")
    return {
        "source": EASTMONEY_SURVEY_SOURCE,
        "end_date": end_iso,
        "days": days,
        "recent_window": f"{recent_start} ~ {end_iso}",
        "prev_window": f"{prev_start} ~ {prev_end}",
        "prev_window_complete": prev_window_complete,
        "include_briefings": include_briefings,
        "filtered_briefings": filtered_briefings,
        "truncated": truncated,
        "overview": {
            "recent_records": len(recent_rows),
            "recent_companies": len(recent_stocks),
            "recent_total_orgs": sum(st["total_orgs"] for st in recent_stocks),
            "prev_records": len(prev_rows) if prev_window_complete else None,
            "prev_total_orgs": sum(int(r.get("org_count") or 0) for r in prev_rows) if prev_window_complete else None,
            "sector_mapped_companies": mapped_companies,
            "sector_unmapped_companies": len(recent_stocks) - mapped_companies,
        },
        "top_stocks": recent_stocks[:top_stocks],
        "top_sectors": sectors_enriched[:top_sectors],
        "heating_sectors": heating_sectors,
    }


def render_survey_scan_markdown(report: dict[str, Any]) -> str:
    ov = report["overview"]
    mode_desc = "含业绩说明会/路演" if report["include_briefings"] else f"已剔除纯业绩说明会/路演 {report['filtered_briefings']} 条"
    lines = [
        f"# 机构扎堆调研监控（近 {report['days']} 天 · 截至 {report['end_date']}）",
        "",
        f"> [事实] 来源：`{report['source']}` · 本期窗口 `{report['recent_window']}` vs 上期 `{report['prev_window']}` · 口径：{mode_desc}",
    ]
    if report.get("truncated"):
        lines.append("> ⚠️ 提示：上游记录数超出本次拉取上限，上期对比窗口不完整，已暂停环比与升温榜计算；请缩小 `--days` 或调大 `--limit`。")
    prev_summary = (
        f"上期 {ov['prev_total_orgs']:,} 家次"
        if ov.get("prev_total_orgs") is not None
        else "上期截断未计算"
    )
    lines.extend([
        "",
        "## 1. 总览",
        "",
        f"- 本期调研记录：**{ov['recent_records']}** 次，覆盖 **{ov['recent_companies']}** 家公司，累计接待机构 **{ov['recent_total_orgs']:,}** 家次（{prev_summary}）",
        f"- 申万二级行业映射：已映射 {ov['sector_mapped_companies']} 家 / 未分类 {ov['sector_unmapped_companies']} 家",
        "",
        f"## 2. 个股机构扎堆 Top {len(report['top_stocks'])}",
        "",
        "| 排名 | 代码 | 名称 | 申万二级 | 累计机构数 | 调研次数 | 单次最高 | 最近公告日 | 调研方式 |",
        "|---:|---|---|---|---:|---:|---:|---|---|",
    ])
    for idx, st in enumerate(report["top_stocks"], 1):
        ways = _esc_md("、".join(st["survey_ways"][:2]))
        lines.append(
            f"| {idx} | `{st['ts_code']}` | {_esc_md(st['name'])} | {_esc_md(st['sector'])} | "
            f"**{st['total_orgs']}** | {st['survey_times']} | {st['max_single_orgs']} | "
            f"{st['latest_notice_date']} | {ways} |"
        )

    lines.extend([
        "",
        f"## 3. 申万二级行业扎堆 Top {len(report['top_sectors'])}（含环比变化）",
        "",
        "| 排名 | 申万二级 | 被调研公司数(环比) | 累计机构家次(环比) | 均家次/公司 | 代表个股 |",
        "|---:|---|---:|---:|---:|---|",
    ])
    for idx, sec in enumerate(report["top_sectors"], 1):
        d_co = "—" if sec.get("delta_companies") is None else f"{sec['delta_companies']:+d}"
        d_org = "—" if sec.get("delta_orgs") is None else f"{sec['delta_orgs']:+d}"
        co_str = f"{sec['company_count']} ({d_co})"
        org_str = f"**{sec['total_orgs']}** ({d_org})"
        reps = _esc_md("、".join(sec["top_stocks"]))
        lines.append(
            f"| {idx} | {_esc_md(sec['sector'])} | {co_str} | {org_str} | {sec['avg_orgs_per_company']:.1f} | {reps} |"
        )

    if report.get("heating_sectors"):
        lines.extend([
            "",
            f"## 4. 行业机构关注升温 Top {min(10, len(report['heating_sectors']))}（按机构家次增量）",
            "",
            "| 申万二级 | 本期机构数 | 上期机构数 | 增量 | 本期公司数 | 代表个股 |",
            "|---|---:|---:|---:|---:|---|",
        ])
        for sec in report["heating_sectors"][:10]:
            reps = _esc_md("、".join(sec["top_stocks"]))
            lines.append(
                f"| {_esc_md(sec['sector'])} | {sec['total_orgs']} | {sec['prev_total_orgs']} | "
                f"**{sec['delta_orgs']:+d}** | {sec['company_count']} | {reps} |"
            )

    return "\n".join(lines) + "\n"


def render_survey_detail_markdown(payload: dict[str, Any]) -> str:
    records = payload.get("records") or []
    code = payload.get("stock_code") or "—"
    lines = [
        f"# 个股机构调研明细：{code}（{payload['start_date']} ~ {payload['end_date']}）",
        "",
        f"> [事实] 来源：`{EASTMONEY_SURVEY_SOURCE}` · 共返回 {len(records)} 条逐机构记录（总计 {payload.get('total_count', len(records))} 条）",
    ]
    if payload.get("truncated"):
        lines.append("> ⚠️ 提示：记录数超过拉取上限，部分较早机构明细被截断，可调大 `--limit`。")
    lines.append("")
    if not records:
        lines.append("该时间窗口内无机构调研公告记录。")
        return "\n".join(lines) + "\n"

    # 按 (notice_date, survey_date) 分组展示
    groups: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for r in records:
        groups[(r.get("notice_date", ""), r.get("survey_date", ""))].append(r)

    for (nd, sd), rows in sorted(groups.items(), reverse=True):
        way = _esc_md(rows[0].get("survey_way"))
        total = rows[0].get("org_count") or len(rows)
        lines.append(f"## 公告日 {nd}（调研日 {sd} · {way} · 披露机构 {total} 家）")
        lines.append("")
        lines.append("| 机构名称 | 机构类型 | 调研人员 |")
        lines.append("|---|---|---|")
        for r in rows[:50]:
            lines.append(
                f"| {_esc_md(r.get('org_name'))} | {_esc_md(r.get('org_type'))} | {_esc_md(r.get('investigators'))} |"
            )
        if len(rows) > 50:
            lines.append(f"\n> 其余 {len(rows) - 50} 家机构已省略，完整明细请加 `--json` 查看。")
        lines.append("")
    return "\n".join(lines) + "\n"


def _atomic_write_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as fp:
            tmp_path = Path(fp.name)
            fp.write(content)
            fp.flush()
            os.fsync(fp.fileno())
        os.replace(tmp_path, path)
        tmp_path = None
    finally:
        if tmp_path is not None and tmp_path.exists():
            tmp_path.unlink(missing_ok=True)


def _resolve_scan_paths(archive_root: Path, end_date: str, days: int) -> tuple[str, Path, Path]:
    norm_date = normalize_trade_date(end_date)
    if not norm_date:
        raise ValueError("end_date 不能为空")
    if not isinstance(days, int) or isinstance(days, bool) or days < 1 or days > 90:
        raise ValueError("days 必须在 1..90 之间")
    root = Path(archive_root).resolve()
    json_path = (root / norm_date / f"scan-{days}d.json").resolve()
    md_path = (root / norm_date / f"scan-{days}d.md").resolve()
    json_path.relative_to(root)
    md_path.relative_to(root)
    return norm_date, json_path, md_path


def archive_survey_scan(
    report: dict[str, Any],
    *,
    input_by: str,
    archive_root: Path = DEFAULT_ARCHIVE_ROOT,
) -> dict[str, Any]:
    actor = str(input_by or "").strip()
    if not actor:
        raise ValueError("归档写入必须提供非空 --input-by")
    days = int(report.get("days") or 7)
    norm_date, json_path, md_path = _resolve_scan_paths(
        Path(archive_root), str(report.get("end_date") or ""), days
    )
    content_sha256 = hashlib.sha256(
        json.dumps(report, ensure_ascii=False, sort_keys=True).encode("utf-8")
    ).hexdigest()
    envelope = {
        "schema_version": "institution-survey-v1",
        "archived_at": datetime.now(_SHANGHAI).isoformat(),
        "input_by": actor,
        "content_sha256": content_sha256,
        "report": report,
    }
    _atomic_write_text(md_path, render_survey_scan_markdown(report))
    _atomic_write_text(json_path, json.dumps(envelope, ensure_ascii=False, indent=2))
    return {
        "end_date": norm_date,
        "days": days,
        "input_by": actor,
        "content_sha256": content_sha256,
        "json_path": str(json_path),
        "markdown_path": str(md_path),
    }


def load_archived_survey_scan(
    end_date: str,
    *,
    days: int = 7,
    archive_root: Path = DEFAULT_ARCHIVE_ROOT,
) -> dict[str, Any]:
    _norm_date, json_path, _md_path = _resolve_scan_paths(Path(archive_root), end_date, days)
    if not json_path.exists():
        raise FileNotFoundError(f"未找到机构调研本地归档: {json_path}")
    envelope = json.loads(json_path.read_text(encoding="utf-8"))
    if not isinstance(envelope, dict) or not isinstance(envelope.get("report"), dict):
        raise RuntimeError(f"机构调研归档结构损坏: {json_path}")
    expected = envelope.get("content_sha256")
    if not isinstance(expected, str) or not _SHA256_RE.fullmatch(expected):
        raise RuntimeError(f"机构调研归档缺少有效 content_sha256: {json_path}")
    actual = hashlib.sha256(
        json.dumps(envelope["report"], ensure_ascii=False, sort_keys=True).encode("utf-8")
    ).hexdigest()
    if not hmac.compare_digest(expected, actual):
        raise RuntimeError(f"机构调研归档 SHA256 校验失败: {json_path}")
    return envelope
