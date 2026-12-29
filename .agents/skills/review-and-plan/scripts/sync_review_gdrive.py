#!/usr/bin/env python3
"""将已确认归档的短线复盘定稿与总阅读器同步至本人私有 Google Drive（可选附带 Google Docs）。

仅在用户明确回复「确认录入」（或完成 amend 修订）且通过 lint_review_doc.py 后执行。
默认目标：私人未共享目录「交易复盘归档」(ID: 1IKkTHaX0zK-iZ05wpTLZ-HH26Cyibwgt)。
默认同步内容（手机盯盘观察锚已切换至 Notion「短线次日观察锚」数据库）：
  1) data/handwritten-review/YYYY-MM-DD/supplement.md -> 云端 YYYY-MM-DD.md（同名原地 update）
  2) data/handwritten-review/index.html               -> 云端 index.html（同名原地 update）
  3) 可选加 --with-gdocs 时同步至固定 Google Doc「短线次日观察锚与具体条件」

运行入口（仓库根目录）：
  scripts/project-python .agents/skills/review-and-plan/scripts/sync_review_gdrive.py \
    --date YYYY-MM-DD --input-by USER [--dry-run] [--with-gdocs]
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[4]
REVIEW_ROOT = REPO_ROOT / "data" / "handwritten-review"

DEFAULT_FOLDER_ID = "1IKkTHaX0zK-iZ05wpTLZ-HH26Cyibwgt"
DEFAULT_FOLDER_NAME = "交易复盘归档"
DEFAULT_ANCHOR_DOC_TITLE = "短线次日观察锚与具体条件"
DEFAULT_ANCHOR_DOC_ID = "1MItQlklIgPZVivf86CSYm2B2vGVlkR6udONQNXQ1H0A"

SENSITIVE_ACCOUNT_PATTERNS = [
    (r"\bfundKey\b|\brzrqFundKey\b|\bmanualId\b|\bcustId\b", "不得暴露 TZZB 原始账户参数字段"),
    (r"资金账号\s*[:：]?\s*\d{6,}", "不得暴露原始证券账户标识"),
]

LEDGER_LEAK_PATTERNS = [
    (r"同花顺投资账本", "观察锚 Google Doc 不得包含实盘账本明细"),
    (r"账户总资产|可用现金\s*\d|期末在持", "观察锚 Google Doc 不得包含账户资产或持仓明细"),
]

ID_FROM_TEXT_RE = re.compile(r"\(ID:\s*([A-Za-z0-9_-]{10,})\)")
DOC_ID_FROM_URL_RE = re.compile(r"/document/d/([A-Za-z0-9_-]{10,})")
OBS_DATE_RE = re.compile(r"观察日期[：:]\s*\*\*(\d{4}-\d{2}-\d{2})")


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _check_patterns(text: str, label: str, patterns: list[tuple[str, str]]) -> None:
    for idx, line in enumerate(text.splitlines(), 1):
        for pat, desc in patterns:
            if re.search(pat, line):
                raise RuntimeError(f"安全门禁拦截：{label} L{idx} {desc}")


def _check_no_account_id(path: Path) -> None:
    _check_patterns(path.read_text(encoding="utf-8"), path.name, SENSITIVE_ACCOUNT_PATTERNS)


def _run_cli(binary: str, args: list[str], *, max_retries: int = 3) -> str:
    cmd = [binary, *args]
    delay = 4.0
    last_err = ""
    for attempt in range(max_retries + 1):
        proc = subprocess.run(cmd, capture_output=True, text=True)
        if proc.returncode == 0:
            return proc.stdout
        combined = f"{proc.stdout}\n{proc.stderr}"
        last_err = combined.strip()
        is_rate_limit = any(
            k in combined for k in ("RATE_LIMIT_EXCEEDED", "rateLimitExceeded", "Error 429", "Quota exceeded")
        )
        if is_rate_limit and attempt < max_retries:
            print(
                f"[{binary}] 触发速率限制，{delay:.0f}s 后第 {attempt + 1}/{max_retries} 次重试...",
                file=sys.stderr,
            )
            time.sleep(delay)
            delay *= 2
            continue
        break
    raise RuntimeError(f"{binary} 命令失败 ({' '.join(cmd)}): {last_err}")


def _parse_json_output(raw: str, context: str) -> Any:
    text = raw.strip()
    if not text:
        return None
    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"解析 {context} JSON 失败: {exc}; 原始输出={text[:300]}") from exc


def _verify_private_folder(folder_id: str, *, max_retries: int) -> dict[str, Any]:
    raw = _run_cli("gdrive", ["readonly", "info", folder_id, "--json"], max_retries=max_retries)
    info = _parse_json_output(raw, "folder info")
    if not isinstance(info, dict):
        raise RuntimeError(f"无法核验目标文件夹信息: {folder_id}")
    mime = info.get("mimeType", "")
    if mime != "application/vnd.google-apps.folder":
        raise RuntimeError(f"目标 ID 不是文件夹 (mimeType={mime}): {folder_id}")
    if info.get("trashed") is True:
        raise RuntimeError(f"目标文件夹位于回收站，禁止上传: {folder_id}")
    if info.get("shared") is True:
        raise RuntimeError(
            f"隐私红线硬拦截：目标文件夹 {info.get('name', folder_id)} 处于共享状态 (shared=true)，拒绝上传含账本复盘原稿！"
        )
    return info


def _list_folder_files(
    folder_id: str, *, max_retries: int, strict: bool = False,
) -> dict[str, list[dict[str, Any]]]:
    raw = _run_cli("gdrive", ["readonly", "ls", folder_id, "--json"], max_retries=max_retries)
    items = _parse_json_output(raw, "folder ls")
    # 固定名称的午间快照只能在有效列表中确实没有同名项时新建。空回包和未知分页结构不可当作查无文件。
    if strict and (not isinstance(items, list) or any(
        not isinstance(item, dict)
        or not isinstance(item.get("name"), str) or not item["name"].strip()
        or type(item.get("trashed", False)) is not bool
        for item in items
    )):
        raise RuntimeError("无法核验目录清单")
    items = items or []
    by_name: dict[str, list[dict[str, Any]]] = {}
    for item in items:
        if not isinstance(item, dict) or item.get("trashed") is True:
            continue
        name = item.get("name", "")
        if name:
            by_name.setdefault(name, []).append(item)
    return by_name


def _extract_file_id(raw: str, fallback_id: str = "", *, require_receipt_id: bool = False) -> str:
    if require_receipt_id:
        # 更新目标来自写前查询，不能用它替代命令实际返回的标识。
        response = _parse_json_output(raw, "file receipt")
        file_id = response.get("id") if isinstance(response, dict) else None
        if not isinstance(file_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", file_id):
            raise RuntimeError("无法核验文件回执标识")
        return file_id
    text = raw.strip()
    if text.startswith("{"):
        try:
            obj = json.loads(text)
            if isinstance(obj, dict) and obj.get("id"):
                return str(obj["id"])
        except json.JSONDecodeError:
            pass
    m = ID_FROM_TEXT_RE.search(text)
    if m:
        return m.group(1)
    m2 = DOC_ID_FROM_URL_RE.search(text)
    if m2:
        return m2.group(1)
    return fallback_id


def _sync_one_drive_file(
    *,
    local_path: Path,
    remote_name: str,
    mime_type: str,
    folder_id: str,
    existing_by_name: dict[str, list[dict[str, Any]]],
    dry_run: bool,
    max_retries: int,
    require_receipt_id: bool = False,
) -> dict[str, Any]:
    matches = existing_by_name.get(remote_name, [])
    if len(matches) > 1:
        ids = [str(m.get("id", "")) for m in matches]
        raise RuntimeError(f"云端目录存在多个同名文件 {remote_name} ({ids})，请人工清理重名项后再同步")

    local_sha = _sha256(local_path)
    size_bytes = local_path.stat().st_size

    if len(matches) == 1:
        file_id = str(matches[0]["id"])
        action = "update"
        if not dry_run:
            raw = _run_cli(
                "gdrive",
                ["mutate", "update", file_id, str(local_path), "--mime-type", mime_type, "--json"],
                max_retries=max_retries,
            )
            file_id = _extract_file_id(raw, fallback_id=file_id, require_receipt_id=require_receipt_id)
    else:
        file_id = ""
        action = "upload"
        if not dry_run:
            raw = _run_cli(
                "gdrive",
                ["mutate", "upload", str(local_path), "--parent", folder_id, "--mime-type", mime_type, "--json"],
                max_retries=max_retries,
            )
            file_id = _extract_file_id(raw, require_receipt_id=require_receipt_id)

    return {
        "remote_name": remote_name,
        "action": f"dry_run_{action}" if dry_run else action,
        "file_id": file_id or None,
        "web_url": f"https://drive.google.com/file/d/{file_id}/view" if file_id else None,
        "local_sha256": local_sha,
        "size_bytes": size_bytes,
    }


def _extract_section_between(lines: list[str], start_pat: str, end_pats: list[str]) -> list[str]:
    start_idx = -1
    for i, line in enumerate(lines):
        if re.match(start_pat, line.strip()):
            start_idx = i
            break
    if start_idx < 0:
        return []
    end_idx = len(lines)
    for j in range(start_idx + 1, len(lines)):
        s = lines[j].strip()
        if any(re.match(ep, s) for ep in end_pats):
            end_idx = j
            break
    return lines[start_idx:end_idx]


def _clean_md_for_gdocs(lines: list[str]) -> list[str]:
    """针对 Google Docs import-md 做轻度清洗：去掉 <br> 残留、将 blockquote 转为清晰段落。"""
    cleaned: list[str] = []
    for raw in lines:
        line = re.sub(r"<br\s*/?>", " · ", raw)
        stripped = line.lstrip()
        if stripped.startswith("> "):
            line = stripped[2:]
        elif stripped == ">":
            line = ""
        cleaned.append(line)
    return cleaned


def _parse_md_table(lines: list[str]) -> list[list[str]]:
    """解析标准 Markdown 表格，返回数据行列表（跳过表头与分隔行）。"""
    rows: list[list[str]] = []
    seen_sep = False
    for raw in lines:
        s = raw.strip()
        if not (s.startswith("|") and s.endswith("|")):
            if rows:
                break
            continue
        cells = [c.strip() for c in s.strip("|").split("|")]
        if all(re.fullmatch(r":?-{2,}:?", c) for c in cells):
            seen_sep = True
            continue
        if not seen_sep:
            continue
        rows.append(cells)
    return rows


def _clean_plain(text: str) -> str:
    """剥离粗体/代码/换行标签，保留纯净完整中文短句，避免残缺 Markdown 语法。"""
    s = re.sub(r"<br\s*/?>", " · ", text)
    s = re.sub(r"`([^`]+)`", r"\1", s)
    s = s.replace("**", "")
    return re.sub(r"\s+", " ", s).strip()


def build_anchor_gdoc_markdown(supplement_text: str, fact_date: str, *, full: bool = False) -> tuple[str, str]:
    """从已归档 supplement.md 提取手机极简竖屏盯盘版（零宽表、零截断、零账本明细）。返回 (obs_date, markdown_text)。"""
    lines = supplement_text.splitlines()

    next_sec = _extract_section_between(lines, r"^##\s+次日具体条件\b", [r"^##\s+"])
    if not next_sec:
        raise RuntimeError("supplement.md 中未找到「## 次日具体条件」章节，无法生成观察锚文档")

    obs_date = ""
    for line in next_sec[:12]:
        m = OBS_DATE_RE.search(line)
        if m:
            obs_date = m.group(1)
            break
    if not obs_date:
        obs_date = f"{fact_date}-次日"

    core_sec = _extract_section_between(
        lines,
        r"^####\s+3[）\)]\s*跨日情绪核心",
        [r"^####\s+4[）\)]", r"^####\s+", r"^##\s+"],
    )
    top_sec = _extract_section_between(
        lines,
        r"^####\s+12[）\)]\s*当日最票",
        [r"^---\s*$", r"^##\s+"],
    )

    if full:
        parts: list[str] = [f"# {obs_date} 短线观察锚与具体条件（详版）", "", f"**来源复盘**：`{fact_date}` 确认定稿", ""]
        if core_sec:
            parts.extend(["## 一、跨日情绪核心", "", *_clean_md_for_gdocs(core_sec[1:]), ""])
        if top_sec:
            parts.extend([f"## 二、{fact_date} 当日最票", "", *_clean_md_for_gdocs(top_sec[1:]), ""])
        parts.extend([f"## 三、{obs_date} 观察锚与具体条件", "", *_clean_md_for_gdocs(next_sec[1:]), ""])
        md_text = "\n".join(parts).strip() + "\n"
        _check_patterns(md_text, "anchor_gdoc.md", SENSITIVE_ACCOUNT_PATTERNS + LEDGER_LEAK_PATTERNS)
        return obs_date, md_text

    # === 手机极简竖屏盯盘卡（零宽表、零截断、约 1000-1400 字，30 秒扫完）===
    parts = [f"# {obs_date} 盯盘速查锚", ""]

    # 1. 核心标的（情绪核心 + 昨日最票，精简为 2 行）
    parts.append("## 1. 核心标的")
    core_rows = _parse_md_table(core_sec) if core_sec else []
    if core_rows:
        core_items = []
        for r in core_rows:
            name = _clean_plain(r[0]).split()[0]
            chg = _clean_plain(r[2]).split("（")[0]
            sp_m = re.search(r"\+\d+(?:\.\d+)?%(?:（30日）)?", _clean_plain(r[3])) if len(r) > 3 else None
            sp = f" {sp_m.group(0)}" if sp_m else ""
            core_items.append(f"**{name}**（{chg}{sp}）")
        parts.append(f"- **跨日情绪核心（{len(core_items)}只）**：" + "、".join(core_items))

    top_rows = _parse_md_table(top_sec) if top_sec else []
    if top_rows:
        top_items = []
        for r in top_rows:
            name = _clean_plain(r[2]).split()[0] if len(r) > 2 else ""
            fact = _clean_plain(r[3]).split("（")[0] if len(r) > 3 else ""
            top_items.append(f"**{name}**（{fact}）")
        parts.append(f"- **{fact_date} 最票（{len(top_items)}只）**：" + "、".join(top_items))

    # 若原文四大观察锚中有「涨停必触线」红线提示，单拎 1 行置顶警报
    anchors_sec = _extract_section_between(next_sec, r"^####\s+.*观察锚", [r"^####\s+"])
    for raw in anchors_sec:
        if "必触线" in raw or "触线警报" in raw:
            alert_line = _clean_plain(raw.lstrip("- "))
            parts.append(f"- **红线警报**：{alert_line}")
            break
    parts.append("")

    # 2. 重点股强弱线（1 股 2 行卡片，完整句不截断）
    stocks_sec = _extract_section_between(next_sec, r"^####\s+重点\s*\d+\s*股", [r"^####\s+"])
    stock_rows = _parse_md_table(stocks_sec) if stocks_sec else []
    if stock_rows:
        parts.append(f"## 2. 重点 {len(stock_rows)} 股强弱线")
        for r in stock_rows:
            if len(r) < 4:
                continue
            stock_plain = _clean_plain(r[0])
            # 去掉条件编号前缀，突出股票名
            stock_name = re.sub(r"^H\d{4}-\d+\s+", "", stock_plain)
            anchor = _clean_plain(r[1]).split("；")[0]
            obs_plain = _clean_plain(r[2])
            sp_m = re.search(r"空间\s*\+\d+(?:\.\d+)?%(?:[，,]\s*[^）)]+)?", obs_plain)
            sp_txt = f" · {sp_m.group(0)}" if sp_m else ""
            judge = _clean_plain(r[3])
            parts.append(f"- **{stock_name}**（{anchor}{sp_txt}）")
            if "；" in judge:
                strong, weak = judge.split("；", 1)
                parts.append(f"  - ✅ 强：{strong}")
                parts.append(f"  - ⚠️ 弱：{weak}")
            else:
                parts.append(f"  - 判定：{judge}")
        parts.append("")

    # 3. 市场级 4 项红线（完整句不截断）
    mkt_sec = _extract_section_between(next_sec, r"^####\s+市场级条件", [r"^####\s+"])
    mkt_rows = _parse_md_table(mkt_sec) if mkt_sec else []
    if mkt_rows:
        parts.append(f"## 3. 市场级 {len(mkt_rows)} 项红线")
        for r in mkt_rows:
            if len(r) < 4:
                continue
            item = _clean_plain(r[1])
            ok = _clean_plain(r[2])
            bad = _clean_plain(r[3])
            parts.append(f"- **{item}**")
            parts.append(f"  - ✅ 满足：{ok}")
            parts.append(f"  - ❌ 失效：{bad}")
        parts.append("")

    # 4. 仅列次开放日当天关键时点（按分号拆条，清爽易扫）
    cal_sec = _extract_section_between(next_sec, r"^####\s+未来\s*7\s*日核心事件", [r"^####\s+", r"^##\s+"])
    cal_rows = _parse_md_table(cal_sec) if cal_sec else []
    if cal_rows and len(cal_rows[0]) >= 2:
        parts.append(f"## 4. {obs_date} 关键时点")
        events_plain = _clean_plain(cal_rows[0][1])
        for seg in [x.strip() for x in events_plain.split("；") if x.strip()]:
            parts.append(f"- {seg}")
        parts.append("")

    md_text = "\n".join(parts).strip() + "\n"
    _check_patterns(md_text, "anchor_gdoc.md", SENSITIVE_ACCOUNT_PATTERNS + LEDGER_LEAK_PATTERNS)
    return obs_date, md_text


def _flatten_tabs(tabs_obj: Any) -> list[dict[str, str]]:
    """兼容不同版本的 gdocs readonly list-tabs --json 返回格式，扁平提取 [{id, title}]。"""
    out: list[dict[str, str]] = []
    if isinstance(tabs_obj, dict):
        items = tabs_obj.get("tabs") or tabs_obj.get("items") or []
    elif isinstance(tabs_obj, list):
        items = tabs_obj
    else:
        items = []

    def _walk(node: Any) -> None:
        if not isinstance(node, dict):
            return
        props = node.get("tabProperties") if isinstance(node.get("tabProperties"), dict) else node
        tid = props.get("tabId") or props.get("id") or node.get("id") or ""
        title = props.get("title") or node.get("title") or ""
        if tid:
            out.append({"id": str(tid), "title": str(title)})
        for child in node.get("childTabs") or node.get("children") or []:
            _walk(child)

    for it in items:
        _walk(it)
    return out


def _extract_tab_id(raw: str) -> str:
    text = raw.strip()
    if text.startswith("{"):
        try:
            obj = json.loads(text)
            if isinstance(obj, dict):
                for key in ("tabId", "tab_id", "id"):
                    if obj.get(key):
                        return str(obj[key])
                props = obj.get("tabProperties")
                if isinstance(props, dict) and props.get("tabId"):
                    return str(props["tabId"])
        except json.JSONDecodeError:
            pass
    m = re.search(r"\b(t\.[A-Za-z0-9_-]+)\b", text)
    if m:
        return m.group(1)
    return ""


def _sync_anchor_gdoc(
    *,
    supplement_text: str,
    fact_date: str,
    folder_id: str,
    doc_id_arg: str,
    doc_title: str,
    existing_by_name: dict[str, list[dict[str, Any]]],
    dry_run: bool,
    max_retries: int,
) -> dict[str, Any]:
    obs_date, md_text = build_anchor_gdoc_markdown(supplement_text, fact_date)
    md_sha = hashlib.sha256(md_text.encode("utf-8")).hexdigest()

    doc_id = doc_id_arg or DEFAULT_ANCHOR_DOC_ID
    if not doc_id:
        matches = [
            m
            for m in existing_by_name.get(doc_title, [])
            if m.get("mimeType") == "application/vnd.google-apps.document"
        ]
        if len(matches) > 1:
            ids = [str(m.get("id", "")) for m in matches]
            raise RuntimeError(f"云端目录存在多个同名 Google Doc「{doc_title}」({ids})，请先清理或显式传 --doc-id")
        if len(matches) == 1:
            doc_id = str(matches[0]["id"])

    if dry_run:
        tab_action = "dry_run_create_doc" if not doc_id else "dry_run_upsert_tab"
        tab_id = None
        if doc_id:
            tabs_raw = _run_cli("gdocs", ["readonly", "list-tabs", doc_id, "--json"], max_retries=max_retries)
            tabs = _flatten_tabs(_parse_json_output(tabs_raw, "list-tabs"))
            hit = [t for t in tabs if t["title"] == obs_date]
            if hit:
                tab_id = hit[0]["id"]
                tab_action = "dry_run_update_existing_tab"
            else:
                tab_action = "dry_run_create_top_tab"
        return {
            "doc_title": doc_title,
            "doc_id": doc_id or None,
            "obs_date": obs_date,
            "tab_title": obs_date,
            "tab_id": tab_id,
            "action": tab_action,
            "web_url": f"https://docs.google.com/document/d/{doc_id}/edit" if doc_id else None,
            "content_sha256": md_sha,
            "size_bytes": len(md_text.encode("utf-8")),
        }

    with tempfile.TemporaryDirectory(prefix="review-gdocs-") as tmp_dir:
        staged = Path(tmp_dir) / f"{obs_date}-anchors.md"
        staged.write_text(md_text, encoding="utf-8")

        if not doc_id:
            raw = _run_cli(
                "gdocs",
                [
                    "mutate",
                    "import-md",
                    str(staged),
                    "--folder",
                    folder_id,
                    "--title",
                    doc_title,
                    "--auto-fit-tables",
                    "--pageless",
                ],
                max_retries=max_retries,
            )
            doc_id = _extract_file_id(raw)
            if not doc_id:
                raise RuntimeError(f"创建 Google Doc 后未能解析文档 ID，输出={raw[:300]}")
            tabs_raw = _run_cli("gdocs", ["readonly", "list-tabs", doc_id, "--json"], max_retries=max_retries)
            tabs = _flatten_tabs(_parse_json_output(tabs_raw, "list-tabs"))
            tab_id = tabs[0]["id"] if tabs else ""
            if tab_id and tabs[0]["title"] != obs_date:
                _run_cli("gdocs", ["mutate", "rename-tab", doc_id, tab_id, obs_date], max_retries=max_retries)
            action = "create_doc_and_tab"
        else:
            tabs_raw = _run_cli("gdocs", ["readonly", "list-tabs", doc_id, "--json"], max_retries=max_retries)
            tabs = _flatten_tabs(_parse_json_output(tabs_raw, "list-tabs"))
            hit = [t for t in tabs if t["title"] == obs_date]
            if hit:
                tab_id = hit[0]["id"]
                action = "update_existing_tab"
            elif len(tabs) == 1 and tabs[0]["title"] in ("Tab 1", "标签页 1", "Untitled", ""):
                tab_id = tabs[0]["id"]
                _run_cli("gdocs", ["mutate", "rename-tab", doc_id, tab_id, obs_date], max_retries=max_retries)
                action = "rename_initial_and_update_tab"
            else:
                ct_raw = _run_cli(
                    "gdocs",
                    ["mutate", "create-tab", doc_id, "--title", obs_date, "--index", "0", "--json"],
                    max_retries=max_retries,
                )
                tab_id = _extract_tab_id(ct_raw)
                if not tab_id:
                    tabs_raw2 = _run_cli("gdocs", ["readonly", "list-tabs", doc_id, "--json"], max_retries=max_retries)
                    tabs2 = _flatten_tabs(_parse_json_output(tabs_raw2, "list-tabs"))
                    hit2 = [t for t in tabs2 if t["title"] == obs_date]
                    tab_id = hit2[0]["id"] if hit2 else ""
                if not tab_id:
                    raise RuntimeError(f"新建 Tab「{obs_date}」后未能解析 tabId，输出={ct_raw[:300]}")
                action = "create_top_tab_and_import"

            import_args = ["mutate", "import-md", str(staged), "--update", doc_id, "--auto-fit-tables"]
            if tab_id:
                import_args.extend(["--tab", tab_id])
            _run_cli("gdocs", import_args, max_retries=max_retries)

    # 通过官方 get-url 获取准确可点击链接（不手拼 ?tab=）
    url_args = ["readonly", "get-url", doc_id]
    if tab_id:
        url_args.extend(["--tab", tab_id])
    url_raw = _run_cli("gdocs", url_args, max_retries=max_retries).strip()
    m_url = re.search(r"https://docs\.google\.com/document/d/\S+", url_raw)
    web_url = m_url.group(0) if m_url else f"https://docs.google.com/document/d/{doc_id}/edit"

    return {
        "doc_title": doc_title,
        "doc_id": doc_id,
        "obs_date": obs_date,
        "tab_title": obs_date,
        "tab_id": tab_id or None,
        "action": action,
        "web_url": web_url,
        "content_sha256": md_sha,
        "size_bytes": len(md_text.encode("utf-8")),
    }


def main() -> int:
    parser = argparse.ArgumentParser(
        description="将已归档短线复盘定稿、总阅读器与次日观察锚 Google Doc 同步至本人私有 Google Drive"
    )
    parser.add_argument("--date", required=True, help="已归档复盘日期 YYYY-MM-DD")
    parser.add_argument("--folder-id", default=DEFAULT_FOLDER_ID, help="目标私有 Google Drive 文件夹 ID")
    parser.add_argument("--doc-id", default="", help="可选：覆盖固定观察锚 Google Doc ID")
    parser.add_argument("--doc-title", default=DEFAULT_ANCHOR_DOC_TITLE, help="固定观察锚 Google Doc 标题")
    parser.add_argument("--skip-index", action="store_true", help="跳过同步总阅读器 index.html")
    parser.add_argument("--skip-drive-files", action="store_true", help="跳过 Drive 文件同步")
    parser.add_argument("--with-gdocs", action="store_true", help="可选：额外同步次日观察锚至 Google Doc（默认已切至 Notion）")
    parser.add_argument("--dry-run", action="store_true", help="只读预演，不执行云端写入")
    parser.add_argument("--input-by", default="USER", help="触发请求者标识（审计留痕）")
    parser.add_argument("--max-retries", type=int, default=3, help="遇速率限制时最大重试次数")
    args = parser.parse_args()

    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", args.date):
        print(f"ERROR: --date 须为 YYYY-MM-DD，收到: {args.date}", file=sys.stderr)
        return 2

    sup_path = REVIEW_ROOT / args.date / "supplement.md"
    idx_path = REVIEW_ROOT / "index.html"

    if not sup_path.exists() or sup_path.stat().st_size == 0:
        print(f"ERROR: 找不到已归档的复盘定稿: {sup_path}", file=sys.stderr)
        return 2
    _check_no_account_id(sup_path)
    sup_text = sup_path.read_text(encoding="utf-8")

    if not args.skip_drive_files and not args.skip_index:
        if not idx_path.exists() or idx_path.stat().st_size == 0:
            print(f"ERROR: 找不到总阅读器文件: {idx_path}", file=sys.stderr)
            return 2
        _check_no_account_id(idx_path)

    try:
        folder_info = _verify_private_folder(args.folder_id, max_retries=args.max_retries)
        existing = _list_folder_files(args.folder_id, max_retries=args.max_retries)

        synced_files: list[dict[str, Any]] = []
        if not args.skip_drive_files:
            with tempfile.TemporaryDirectory(prefix="review-gdrive-") as tmp_dir:
                staged_md = Path(tmp_dir) / f"{args.date}.md"
                shutil.copyfile(sup_path, staged_md)
                synced_files.append(
                    _sync_one_drive_file(
                        local_path=staged_md,
                        remote_name=f"{args.date}.md",
                        mime_type="text/markdown",
                        folder_id=args.folder_id,
                        existing_by_name=existing,
                        dry_run=args.dry_run,
                        max_retries=args.max_retries,
                    )
                )
                if not args.skip_index:
                    synced_files.append(
                        _sync_one_drive_file(
                            local_path=idx_path,
                            remote_name="index.html",
                            mime_type="text/html",
                            folder_id=args.folder_id,
                            existing_by_name=existing,
                            dry_run=args.dry_run,
                            max_retries=args.max_retries,
                        )
                    )

        anchor_doc: dict[str, Any] | None = None
        if args.with_gdocs:
            anchor_doc = _sync_anchor_gdoc(
                supplement_text=sup_text,
                fact_date=args.date,
                folder_id=args.folder_id,
                doc_id_arg=args.doc_id,
                doc_title=args.doc_title,
                existing_by_name=existing,
                dry_run=args.dry_run,
                max_retries=args.max_retries,
            )
    except Exception as exc:
        print(f"GDRIVE/GDOCS SYNC FAILED (本地归档不受影响): {exc}", file=sys.stderr)
        return 1

    tz_sh = timezone(timedelta(hours=8))
    receipt = {
        "status": "dry_run" if args.dry_run else "synced",
        "date": args.date,
        "input_by": args.input_by,
        "synced_at": datetime.now(tz_sh).isoformat(),
        "folder_id": args.folder_id,
        "folder_name": folder_info.get("name", DEFAULT_FOLDER_NAME),
        "folder_url": f"https://drive.google.com/drive/folders/{args.folder_id}",
        "shared_verified": False,
        "files": synced_files,
        "anchor_gdoc": anchor_doc,
    }
    print(json.dumps(receipt, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
