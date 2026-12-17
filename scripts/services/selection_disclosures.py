"""只查巨潮指定风险标题。按关键词增量更新，保留已见公告及未核完的窗口。"""

from __future__ import annotations

import csv
import hashlib
import json
import re
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import requests
from utils.post_archive import atomic_text

TZ = timezone(timedelta(hours=8))
PATH = (
    Path(__file__).resolve().parents[2] / "data/reports/selection-risk/disclosures.json"
)
URL = "https://www.cninfo.com.cn/new/hisAnnouncement/query"
HISTORY = (
    "立案",
    "行政处罚",
    "公开谴责",
    "市场禁入",
    "财务造假",
    "欺诈发行",
    "调查通知书",
)
RECENT = ("退市风险", "终止上市", "重大违法强制退市")
START = date(1990, 1, 1)
WINDOW = 365


def page(session, term, start, end, number):
    data = {
        "pageNum": str(number),
        "pageSize": "30",
        "column": "szse",
        "tabName": "fulltext",
        "searchkey": term,
        "seDate": f"{start}~{end}",
        "isHLtitle": "false",
        "plate": "",
        "stock": "",
        "category": "",
        "trade": "",
        "sortName": "",
        "sortType": "",
    }
    for attempt in range(2):
        try:
            resp = session.post(URL, data=data, timeout=(3, 8))
            resp.raise_for_status()
            body = resp.json()
            total = body["totalAnnouncement"]
            rows = body["announcements"]
            if rows is None and total == 0:
                rows = []
            if type(total) is not int or total < 0 or not isinstance(rows, list):
                raise ValueError("公告响应异常")
            return total, rows
        except (requests.RequestException, ValueError, KeyError):
            if attempt:
                raise
            time.sleep(0.5)


def collect(session, term, start, end, events):
    total, rows = page(session, term, start, end, 1)
    # 超大结果集尾页可能回到首页。按日期拆分，并逐窗核对条数、时间及唯一性。
    if total > 750 and start < end:
        mid = start + (end - start) // 2
        collect(session, term, mid + timedelta(days=1), end, events)
        collect(session, term, start, mid, events)
        return
    seen = set()
    for num in range(1, (total + 29) // 30 + 1):
        if num > 1:
            current, rows = page(session, term, start, end, num)
            if current != total:
                raise ValueError("分页总数变化")
        if len(rows) != min(30, total - len(seen)):
            raise ValueError("公告分页截断")
        for row in rows:
            code = row["secCode"] or ""
            aid = row["announcementId"]
            title = row["announcementTitle"]
            stamp = datetime.fromtimestamp(row["announcementTime"] / 1000, TZ)
            if (
                not isinstance(code, str)
                or not isinstance(aid, str)
                or not aid.isdigit()
                or not isinstance(title, str)
                or not title.strip()
                or not start <= stamp.date() <= end
            ):
                raise ValueError(f"公告日期或标识异常 {stamp.date()}")
            key = f"{code}/{aid}"
            if key in seen:
                raise ValueError("公告分页重复")
            seen.add(key)
            if not code or re.fullmatch(r"[036489]\d{5}", code):
                record = {
                    "code": code,
                    "title": title,
                    "time": stamp.isoformat(),
                    "id": aid,
                }
                if any(events.get(key, {}).get(k) != v for k, v in record.items()):
                    events[key] = record
    if len(seen) != total or (total == 0 and rows):
        raise ValueError("公告总量异常")


def refresh(session, now, previous, actor):
    events = {f"{r['code']}/{r['id']}": r for r in previous.get("events", [])}
    through = previous.get("through", {}).copy()
    errors = {}
    end = now.date()
    for term in HISTORY + RECENT:
        start = START if term in HISTORY else end - timedelta(days=WINDOW)
        if term in through:
            start = max(start, date.fromisoformat(through[term]) - timedelta(days=2))
        if start > end or through.get(term, "") > str(end):
            raise ValueError("风险快照日期超前")
        try:
            collect(session, term, start, end, events)
            if term not in through and not any(
                term in e["title"] for e in events.values()
            ):
                raise ValueError("历史关键词基线为空")
            through[term] = str(end)
        except (
            requests.RequestException,
            ValueError,
            KeyError,
            TypeError,
            OverflowError,
            OSError,
        ) as exc:
            errors[term] = f"{start}~{end} {exc}"
    verify_notices(session, events, now)
    return {
        "source": URL,
        "input_by": actor,
        "checked_at": now.isoformat(),
        "through": through,
        "errors": errors,
        "events": sorted(events.values(), key=lambda r: r["time"]),
    }


def update(path, save, actor):
    old = json.loads(path.read_text()) if path.exists() else {}
    with requests.Session() as session:
        result = refresh(session, datetime.now(TZ), old, actor)
    if save:
        atomic_text(path, json.dumps(result, ensure_ascii=False))
    return result


def ambiguous_notice(title):
    return re.search(r"立案(?:告知|通知|决定)", title) and not re.search(
        r"子公司|法院|破产|股东|刑事申诉|民事|不予立案|反垄断|证监|证券监督管理委员会|被|遭|涉嫌|接受|控制人|控股股东|实控人",
        title,
    )


def notice_subject(text):
    """受害报案不能算公司被立案。只有公告正文明确指向发行人/控制方时才升级。"""
    text = re.sub(r"\s+", "", text)
    if re.search(
        r"(?:因|对)公司涉嫌(?:信息披露|未按规定|证券|财务).{0,130}决定对公司", text
    ):
        return "target"
    if re.search(
        r"公司被.{0,10}诈骗|公司被挪用资金|向.{0,16}公安.{0,10}报案|公司.{0,12}(?:报案|遭受|被骗|受害|被害)|应诉通知书|民事裁定书",
        text,
    ):
        return "victim_or_civil"
    if re.search(
        r"对(?:你公司|本公司|该公司|公司|贵公司|.{1,26}股份有限公司)(?:进行|决定|予以)?立案|"
        r"(?:本公司|上市公司|你公司|股份有限公司)(?:因)?涉嫌.{0,50}立案|"
        r"(?:控股股东|实际控制人|实控人).{0,40}被.{0,20}立案",
        text,
    ):
        return "target"
    return "uncertain"


def reviewed_subjects():
    """已逐件核实的原文。公告号只用于查找，不能仅凭编号或简称改判。"""
    with (
        Path(__file__)
        .with_name("selection_subjects.csv")
        .open(encoding="utf-8", newline="") as f
    ):
        rows = list(csv.DictReader(f))
    result = {r["id"]: r for r in rows}
    if len(result) != len(rows) or any(
        not r["id"].isdigit()
        or not re.fullmatch(r"\d{6}", r["code"])
        or r["extension"] not in ("PDF", "pdf", "html")
        or not re.fullmatch(r"[a-f0-9]{64}", r["sha256"])
        or r["reason"] not in ("历史立案", "行政处罚风险", "公开谴责", "")
        or not r["note"]
        or not r["issuer"]
        or (
            r["reference"]
            and not r["reference"].startswith(
                ("https://static.cninfo.com.cn/", "https://www.csrc.gov.cn/")
            )
        )
        for r in rows
    ):
        raise ValueError("公告主体核验表异常")
    for r in rows:
        r["url"] = (
            f"https://static.cninfo.com.cn/finalpage/{r['date']}/{r['id']}.{r['extension']}"
        )
    return result


def _apply_review(session, row, item, now):
    if (
        not item
        or row["code"] not in ("", item["code"])
        or (row["time"][:10] != item["date"] or row["title"] != item["title"])
    ):
        return False
    sha = row.get("pdf_sha256") or row.get("document_sha256")
    if not sha:
        # 早期公告有 HTML，另有小写 .pdf。仅复用与逐件核实原文一致的摘要。
        try:
            with session.get(
                item["url"], timeout=(3, 8), stream=True, allow_redirects=False
            ) as resp:
                resp.raise_for_status()
                hasher = hashlib.sha256()
                size = 0
                for chunk in resp.iter_content(65536):
                    size += len(chunk)
                    if size > 4_000_000:
                        return False
                    hasher.update(chunk)
                sha = hasher.hexdigest()
        except requests.RequestException:
            return False
    if sha != item["sha256"]:
        return False
    row.pop("pdf_error", None)
    if row.get("subject_review") != item or not row.get("reviewed_at"):
        row["reviewed_at"] = now.isoformat()
    row.update(
        verify_version=3,
        subject="target" if item["reason"] else "other",
        document_sha256=sha,
        subject_review=item.copy(),
    )
    return True


def verify_notices(session, events, now=None):
    from io import BytesIO

    reviews = reviewed_subjects()
    now = now or datetime.now(TZ)
    for row in events.values():
        if _apply_review(session, row, reviews.get(row["id"]), now):
            continue
        if row.pop("subject_review", None) is not None:
            row["subject"] = "uncertain"
            row.pop("verify_version", None)
            row.pop("reviewed_at", None)
            row.pop("document_sha256", None)
        if not row["code"] or not ambiguous_notice(row.get("title", "")):
            continue
        if row.get("verify_version") == 2 and row.get("subject") in {
            "victim_or_civil",
            "target",
            "uncertain",
        }:
            continue
        if not re.fullmatch(r"\d+", row["id"]):
            row["subject"] = "uncertain"
            continue
        url = (
            f"https://static.cninfo.com.cn/finalpage/{row['time'][:10]}/{row['id']}.PDF"
        )
        try:
            with session.get(
                url, timeout=(3, 6), stream=True, allow_redirects=False
            ) as resp:
                resp.raise_for_status()
                buf = BytesIO()
                for chunk in resp.iter_content(65536):
                    if buf.tell() + len(chunk) > 4_000_000:
                        raise ValueError("公告过大")
                    buf.write(chunk)
            from pypdf import PdfReader

            pdf = PdfReader(buf)
            text = "".join(p.extract_text() for p in pdf.pages[:2])
            if row["code"] not in text or "立案" not in text:
                raise ValueError("未核实公告身份")
            row.pop("pdf_error", None)
            row.update(
                verify_version=2,
                subject=notice_subject(text),
                pdf_sha256=hashlib.sha256(buf.getvalue()).hexdigest(),
            )
        except Exception as exc:  # noqa: BLE001 - 单份外部文档解析失败单独留缺。
            row["subject"] = "source_failed"
            row["pdf_error"] = type(exc).__name__
