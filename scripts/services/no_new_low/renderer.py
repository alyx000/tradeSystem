"""七天横盘不创新低全量 Markdown/HTML 与 JSON 报告渲染及原子落盘。"""
from __future__ import annotations

import datetime
import html
import json
import pathlib

from services.no_new_low import constants as C
from utils.post_archive import atomic_text


def _cell(value) -> str:
    return str(value or "").replace("|", "｜").replace("\n", " ")


def _num(value, digits: int = 2, suffix: str = "") -> str:
    try:
        return f"{float(value):.{digits}f}{suffix}"
    except (TypeError, ValueError):
        return "—"


def _sector_groups(result: dict) -> list[tuple[str, list[dict]]]:
    """全量候选按行业、代码排列供查阅，顺序不代表质量或推荐。"""
    groups: dict[str, list[dict]] = {}
    for item in result.get("candidates") or []:
        groups.setdefault(item.get("industry") or "未分类", []).append(item)
    return [(sector, sorted(groups[sector], key=lambda item: str(item.get("code", ""))))
            for sector in sorted(groups, key=lambda sector: (sector == "未分类", sector))]


def _candidate_values(item: dict) -> list[str]:
    return [str(item.get("name") or "—"), str(item.get("code") or "—"),
            str(item.get("anchor_date") or "—"),
            _num(item.get("base_range_pct"), suffix="%"),
            _num(item.get("max_close_deviation_pct"), suffix="%"),
            _num(item.get("window_return_pct"), suffix="%"),
            _num(item.get("volume_ratio")), _num(item.get("today_amount_yi"), suffix="亿")]


_CANDIDATE_HEADERS = ["股票", "代码", "基准日", "8日总振幅", "最大收盘偏离", "期末净漂移", "量比", "T日成交额"]


def _candidate_lines(result: dict) -> list[str]:
    lines = ["## 全量合格名单 · 按板块查阅", "",
             "[事实] 板块内按代码排列，仅便于查找，不代表综合质量排名。搜索版见同名 HTML。", ""]
    groups = _sector_groups(result)
    if not groups:
        lines.append("全市场硬源与覆盖门已通过，本次没有股票满足机械条件。")
    for sector, items in groups:
        lines.extend([f"### {_cell(sector)} · {len(items)} 只", "",
                      "| " + " | ".join(_CANDIDATE_HEADERS) + " |",
                      "| " + " | ".join(["---"] * len(_CANDIDATE_HEADERS)) + " |"])
        lines.extend("| " + " | ".join(_cell(v) for v in _candidate_values(item)) + " |" for item in items)
        lines.append("")
    return lines


_RANKING_HEADERS = [
    "横盘事实名次[事实]", "股票", "申万二级[事实]", "基准日", "8日总振幅",
    "最大收盘偏离", "期末净漂移", "后7根最低垫高", "量比", "T日成交额",
]
_RANKING_TITLE = f"极窄横盘前 {C.TOP_LIMIT} 只 · 机械排序"


def _ranking_values(item: dict) -> list[str]:
    return [
        str(item["horizontal_rank"]), f"{item['name']}（{item['code']}）",
        str(item.get("industry") or "未分类"), str(item.get("anchor_date") or "—"),
        _num(item.get("base_range_pct"), suffix="%"),
        _num(item.get("max_close_deviation_pct"), suffix="%"),
        _num(item.get("window_return_pct"), suffix="%"),
        _num(item.get("low_floor_margin_pct"), suffix="%"),
        _num(item.get("volume_ratio")), _num(item.get("today_amount_yi"), suffix="亿"),
    ]


def _ranking_lines(top: list[dict]) -> list[str]:
    if not top:
        return ["本次为真实空候选。全市场硬源与覆盖门均通过，没有股票满足机械条件。"]
    return [
        "| " + " | ".join(_RANKING_HEADERS) + " |",
        "| " + " | ".join(["---"] * len(_RANKING_HEADERS)) + " |",
        *("| " + " | ".join(_cell(v) for v in _ranking_values(item)) + " |" for item in top),
    ]


def render_daily(result: dict, *, include_tables: bool = True) -> str:
    top = result["top_candidates"]
    date = result.get("date", "")
    industry = result.get("industry") or {}
    industry_status = industry.get("status", "unknown")
    industry_rows = int(industry.get("candidate_rows") or 0)
    industry_matched = int(industry.get("matched_rows") or 0)
    if industry_status in {"ok", "partial"}:
        industry_line = (
            f"- 板块标签：申万二级当前成分快照（仅展示，不参与筛选和排序）；"
            f"状态={industry_status}，候选覆盖 {industry_matched}/{industry_rows} "
            f"({float(industry.get('coverage') or 0):.2%})"
        )
    elif industry_status == "skipped":
        industry_line = "- 板块标签：无候选，申万二级映射跳过"
    else:
        industry_line = (
            f"- 板块标签：source_failed，候选统一显示“未分类”；"
            f"错误={_cell(industry.get('error') or '未提供板块来源状态')}"
        )
    lines = [
        f"# 七天横盘不创新低观察清单 · {date}",
        "",
        f"> [事实·机械筛选] 每只股票最近 8 根有效 K 线中，第 1 根为基准；后续 7 根前复权最低价均未严格跌破基准，并同时满足总振幅≤{C.MAX_BASE_RANGE_PCT:g}%、收盘最大偏离≤{C.MAX_CLOSE_DEVIATION_PCT:g}%、期末净漂移≤±{C.MAX_ABS_WINDOW_RETURN_PCT:g}%。停牌日不占 K 线。",
        "> 名次仅反映横盘收敛程度，不构成买卖建议，不写关注池或计划层。",
        "",
        "## 运行摘要",
        "",
        f"- 全市场身份：{result.get('universe_count', 0)} 只",
        f"- 机械命中：{result.get('candidate_count', 0)} 只（全量按板块见 Markdown / 可搜索 HTML，原始明细见同名 JSON）",
        f"- 极窄横盘附表列出 {len(top)} 只，其余 {result['candidate_count'] - len(top)} 只仍属合格候选",
        "- 排序依次比较总振幅、最大收盘偏离、期末净漂移绝对值和量比与 1 的距离，越小越靠前。"
        "最后比较 T 日成交额，金额较大者在前。全部相同则并列。",
        industry_line,
        "",
    ]
    if include_tables:
        lines.extend(_candidate_lines(result))
        lines.extend([f"## 附表：{_RANKING_TITLE}", "", *_ranking_lines(top), ""])

    lines.extend(["## 数据完整性", ""])
    target_coverage = (result.get("coverage_by_date") or {}).get(date, {})
    if target_coverage:
        lines.append(
            f"- T 日行情/复权 join：{target_coverage.get('joint_rows', 0)} 行；"
            f"目标宇宙覆盖 {target_coverage.get('target_universe_coverage', 0):.2%}"
        )
    lines.append(f"- 取数窗口：{len(result.get('snapshot_dates') or [])} 个市场开放日")
    rejects = result.get("rejects") or {}
    if rejects:
        lines.append("- 未纳入统计：" + "；".join(f"{key}={value}" for key, value in rejects.items()))
    return "\n".join(lines)


def render_source_failed(result: dict) -> str:
    lines = [
        f"# 七天横盘不创新低·数据失败 · {result.get('date', '')}", "",
        "> 全市场硬源或覆盖门未通过，本次不代表没有候选；请修复数据源后按目标日补跑。",
        "", "## 失败明细", "",
    ]
    for source, error in (result.get("failed_sources") or {}).items():
        lines.append(f"- {_cell(source)}：{_cell(error)}")
    return "\n".join(lines)


def render_push(result: dict) -> str:
    date = result["date"]
    if result.get("status") == "source_failed":
        sources = "、".join(_cell(source) for source in (result.get("failed_sources") or {}))
        detail = f"\n\n失败环节 · {sources}" if sources else ""
        return f"# 七天横盘不创新低 · {date}\n\n**数据源失败，未完成筛选**{detail}\n"

    lines = [f"# 七天横盘不创新低摘要 · {date}", "", f"**机械筛选命中 {result['candidate_count']} 只**"]
    top = result["top_candidates"]
    if top:
        preview = top[:3]
        scope = f" · 摘录 {len(preview)}/{len(top)} 只" if len(preview) < len(top) else ""
        lines += ["", f"**极窄横盘 [事实]**{scope}", ""]
        for item in preview:
            code = item.get("code", "")
            stock = f"{_cell(item.get('name'))}（{code}）"
            amplitude = (f"{C.REQUIRED_STOCK_BARS} 根 K 线总振幅 "
                         f"{_num(item.get('base_range_pct'), suffix='%')}")
            lines.append(f"- 第 {item['horizontal_rank']} · {stock} · {amplitude}")

    industry = result.get("industry") or {}
    if industry.get("status") == "source_failed":
        lines += ["", "板块标签缺失"]
    elif industry.get("status") == "partial":
        lines += ["", f"板块标签覆盖 {industry['matched_rows']}/{industry['candidate_rows']} 只"]
    lines += ["", f"完整名单及机械排序见本地 `data/reports/no-new-low/{date}.html`"]
    compact = "\n".join(lines) + "\n"
    if len(compact.encode("utf-8")) <= C.PUSH_BODY_MAX_BYTES:
        return compact
    # 防异常长的外部名称撑破消息预算。
    suffix = "\n\n> 钉钉正文超过预算已截断；完整报告见 data/reports/no-new-low/。"
    budget = C.PUSH_BODY_MAX_BYTES - len(suffix.encode("utf-8"))
    encoded = compact.encode("utf-8")[:budget]
    while True:
        try:
            prefix = encoded.decode("utf-8")
            break
        except UnicodeDecodeError:
            encoded = encoded[:-1]
    return prefix + suffix


def _atomic_write(path: pathlib.Path, content: str) -> None:
    atomic_text(path, content)


def render_html(result: dict) -> str:
    """离线可搜索的全量名单；来源失败时不生成合格名单或空池断言。"""
    escape = html.escape
    date = escape(str(result.get("date") or ""))
    failed = result.get("status") == "source_failed"
    summary = render_source_failed(result) if failed else render_daily(result, include_tables=False)
    ranking = ""
    if not failed and result["top_candidates"]:
        headers = "".join(f"<th scope=col>{escape(v)}</th>" for v in _RANKING_HEADERS)
        rows = []
        for item in result["top_candidates"]:
            cells = "".join(f"<td>{escape(v)}</td>" for v in _ranking_values(item))
            rows.append(f"<tr>{cells}</tr>")
        ranking = (f'<details><summary>{_RANKING_TITLE}</summary>'
                   f'<div class="table-scroll"><table><thead><tr>{headers}</tr></thead>'
                   f'<tbody>{"".join(rows)}</tbody></table></div></details>')
    sections = []
    groups = [] if failed else _sector_groups(result)
    for sector, items in groups:
        rows = []
        for item in items:
            search = " ".join([str(item.get("name") or ""), str(item.get("code") or ""), sector])
            cells = "".join(f"<td>{escape(v)}</td>" for v in _candidate_values(item))
            rows.append(f'<tr data-search="{escape(search, quote=True)}">{cells}</tr>')
        headers = "".join(f"<th scope=col>{escape(v)}</th>" for v in _CANDIDATE_HEADERS)
        sections.append(f'<section class="sector"><h2>{escape(sector)} <small>{len(items)} 只</small></h2>'
                        f'<div class="table-scroll"><table><thead><tr>{headers}</tr></thead>'
                        f'<tbody>{"".join(rows)}</tbody></table></div></section>')
    count = sum(len(items) for _, items in groups)
    if failed:
        controls = '<p class="notice">数据源失败，本次不代表没有候选。</p>'
    else:
        controls = (f'<p class="notice">[事实] 全量合格 {count} 只 · {len(groups)} 个板块。'
                    '申万二级为当前成分快照，板块内按代码排列，顺序不代表综合质量。</p>'
                    '<label for="search">查找股票或板块</label>'
                    '<input id="search" type="search" placeholder="输入名称、代码或板块，例如：药明康德" autocomplete="off">'
                    f'<p id="count" role="status" aria-live="polite">显示 {count} / {count} 只</p>'
                    '<p id="empty" hidden>没有匹配结果，请更换搜索词。</p>')
        if not count:
            controls += '<p>全市场硬源与覆盖门已通过，本次没有股票满足机械条件。</p>'
    return f'''<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>七天横盘不创新低 · {date}</title><style>
*{{box-sizing:border-box}}body{{margin:0;background:#f3f5f8;color:#203047;font:16px/1.6 system-ui,sans-serif}}
main{{max-width:1240px;margin:auto;padding:32px 20px}}h1{{margin-bottom:8px;font-size:30px}}h2{{font-size:21px;margin:0 0 12px}}
.subtitle,small{{color:#5b687b}}small{{font-size:14px;font-weight:normal;margin-left:8px}}
.notice{{background:#e7eef9;padding:16px;border-radius:10px}}label{{display:block;font-weight:600}}
input{{width:100%;padding:13px;font:inherit;border:1px solid #a7b4c6;border-radius:8px;margin-top:6px}}
.sector,details{{background:white;border:1px solid #dce2ea;border-radius:12px;padding:20px;margin:18px 0}}
.table-scroll{{overflow-x:auto}}table{{border-collapse:collapse;width:100%;white-space:nowrap;font-variant-numeric:tabular-nums}}
th,td{{padding:10px 13px;text-align:right;border-bottom:1px solid #e9edf2}}th{{color:#5b687b;background:#f8fafc;font-size:14px}}
th:first-child,td:first-child{{text-align:left}}tbody tr:hover{{background:#eef4fc}}summary{{cursor:pointer;font-weight:600}}
pre{{white-space:pre-wrap;overflow-wrap:anywhere;font:14px/1.7 system-ui,sans-serif}}[hidden]{{display:none!important}}
@media(max-width:600px){{main{{padding:18px 12px}}h1{{font-size:24px}}.sector{{padding:12px}}}}
</style></head><body><main><h1>七天横盘不创新低</h1>
<p class="subtitle">{date} · 全量名单按板块查阅</p>
<p>最近 8 根有效 K 线中，后 7 根前复权最低价不低于首根基准；总振幅≤{C.MAX_BASE_RANGE_PCT:g}%、最大收盘偏离≤{C.MAX_CLOSE_DEVIATION_PCT:g}%、期末净漂移≤±{C.MAX_ABS_WINDOW_RETURN_PCT:g}%。停牌日不占根数。</p>
<p>仅为条件筛选观察，不构成买卖建议。名次仅反映横盘收敛程度。</p>
{ranking}
{controls}{''.join(sections)}
<details{' open' if failed else ''}><summary>筛选口径与数据完整性（状态：{escape(str(result.get('status') or 'unknown'))}；板块：{escape(str((result.get('industry') or {}).get('status') or 'unknown'))}）</summary><pre>{escape(summary)}</pre></details>
</main><script>
const input=document.getElementById('search');
if(input){{
 const rows=[...document.querySelectorAll('tr[data-search]')];
 input.addEventListener('input',()=>{{
  const query=input.value.trim().toLocaleLowerCase();let shown=0;
  rows.forEach(row=>{{row.hidden=!row.dataset.search.toLocaleLowerCase().includes(query);if(!row.hidden)shown++;}});
  document.querySelectorAll('.sector').forEach(section=>{{
   const sectorRows=[...section.querySelectorAll('tbody tr')];
   const visible=sectorRows.filter(row=>!row.hidden).length;section.hidden=visible===0;
   section.querySelector('small').textContent=query ? `${{visible}} / ${{sectorRows.length}} 只` : `${{sectorRows.length}} 只`;
  }});
  document.getElementById('count').textContent=`显示 ${{shown}} / ${{rows.length}} 只`;
  document.getElementById('empty').hidden=shown>0 || query==='';
 }});
}}
</script></body></html>'''


def save_artifacts(
    markdown: str, result: dict, date: str,
    *, out_root: str = "data/reports/no-new-low",
) -> tuple[pathlib.Path, pathlib.Path]:
    try:
        parsed_date = datetime.date.fromisoformat(date)
    except (TypeError, ValueError) as exc:
        raise ValueError("report date must be YYYY-MM-DD") from exc
    if parsed_date.isoformat() != date:
        raise ValueError("report date must be YYYY-MM-DD")
    root = pathlib.Path(out_root)
    md_path = root / f"{date}.md"
    json_path = root / f"{date}.json"
    receipt = {"date": date, "status": result.get("status"), "scan": result}
    _atomic_write(root / f"{date}.html", render_html(result))
    _atomic_write(md_path, markdown)
    _atomic_write(json_path, json.dumps(receipt, ensure_ascii=False, indent=2, sort_keys=True))
    return md_path, json_path
