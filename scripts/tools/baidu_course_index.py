"""Incremental Baidu course queue and local read-only handoff indexes."""

import argparse
import fcntl
import json
import os
import re
import tempfile
from collections import defaultdict
from datetime import date, datetime, timedelta
from html import escape
from pathlib import Path, PurePosixPath
from urllib.parse import quote

from . import baidu_course_manuscript as archive
from . import baidu_course_scan as scan

START = "2026-12-12"
QUEUE = "待处理.json"
DEFER = {"locked": "桌面锁屏", "client": "客户端未就绪", "no_text": "暂无文稿",
         "capture_failed": "复制或全文校验失败", "source_failed": "来源未读"}
REASONS = dict(DEFER, missing="待复制", version_review="来源版本待复核", metadata_pending="来源信息待核",
               unsupported_source="格式待复核", invalid_package="本地验收失败", duplicate_id="文件 ID 冲突",
               local_missing="原档缺失")
ERRORS = (OSError, ValueError, KeyError, TypeError, AttributeError, OverflowError)


def initial(root):
    old = root / "巡检-2026-12-12-210127-partial.md"
    return dict(schema="course-queue.v1", covered_through=None, waiting={}, backfills=[],
                last_scan=dict(since=START, until=START, pages=None,
                               issues=["prior_partial" if old.is_file() else "not_scanned"]))


def lower_bound(state, today):
    overlap = (date.fromisoformat(today) - timedelta(days=6)).isoformat()
    return max(START, min(overlap, state["covered_through"] or START))


def local_records(root):
    groups, problems = defaultdict(list), []
    for day in sorted(root.iterdir()):
        if not re.fullmatch(r"\d{4}-\d\d-\d\d", day.name):
            continue
        if day.is_symlink() or not day.is_dir():
            raise ValueError("日期目录异常")
        for path in sorted(day.iterdir()):
            if "__" not in path.name or path.name.startswith(".manuscript-"):
                continue
            groups[path.name.rsplit("__", 1)[1]].append(path)
    ready = {}
    for fid, paths in groups.items():
        for path in paths:
            problem = dict(file_id=fid, archive_date=path.parent.name, filename=path.name)
            if len(paths) != 1:
                problems.append(dict(problem, reason="duplicate_id"))
                continue
            try:
                record = archive.verify(path)
                src, capture = record["source"], record["capture"]
                if (record["acceptance"]["panel_text_matched"] is not True or
                        capture["raw_verbatim"] is not True or src["file_id"] != fid or
                        capture["method"] != "baidu_netdisk_official_manuscript_clipboard"):
                    raise ValueError("invalid receipt")
                day = record["archive_date"]
                saved = datetime.fromisoformat(record["archived_at"]).astimezone(archive.SHANGHAI)
                folder = str(PurePosixPath(src["path"]).parent)
                historical = folder != scan.FOLDER
                label = scan.series(folder if historical else src["filename"])
                if not label:
                    continue
                modified = src.get("netdisk_modified_at")
                if modified is not None:
                    parsed = datetime.fromisoformat(modified)
                    if not parsed.tzinfo or archive.local_time(int(parsed.timestamp())) != modified:
                        raise ValueError("invalid modification time")
                ready[fid] = dict(status="ready", file_id=fid, filename=src["filename"],
                                  series=label, historical=historical, archive_date=day, archived_at=saved.isoformat(),
                                  kind="历史" if day < START else ("补存" if saved.date().isoformat() > day else "新增"),
                                  manuscript=str((path / archive.MANUSCRIPT).relative_to(root)),
                                  receipt=str((path / archive.RECEIPT).relative_to(root)),
                                  sha256=capture["sha256"], read_key=fid + ":" + capture["sha256"],
                                  characters=capture["characters"], timestamp_lines=capture["timestamp_lines"],
                                  server_ctime=src["server_ctime"], modified_at=modified,
                                  size=src["size_bytes"])
            except ERRORS:
                problems.append(dict(problem, reason="invalid_package"))
    return ready, problems


def reconcile(root, state, previous, today, report=None):
    ready, problems = local_records(root)
    blocked = {p["file_id"] for p in problems}
    waiting = state["waiting"]
    prior_entries = previous.get("items", []) + previous.get("history", [])
    prior_local = {r["file_id"] for r in prior_entries + state.get("local_issues", [])}
    if report is not None:
        state["lookup_after"] = report.get("lookup_after", state.get("lookup_after"))
        state["last_scan"] = {k: report[k] for k in ("since", "until", "pages", "issues")}
        for key in ("notes", "diagnostics", "unlisted_local_ids"):
            state["last_scan"][key] = report.get(key, [])
        state["last_scan"]["verified_renames"] = {}
        if not report["issues"]:
            state["covered_through"] = report["until"]
        for fid, item in report["items"].items():
            old = waiting.get(fid, {})
            # Keep the first observation even through failed metadata checks and later reversions.
            keys = scan.VERSION_KEYS
            prior = ready.get(fid)
            if not old and prior and not prior["historical"] and prior.get("modified_at"):
                first = dict(size=prior["size"], server_ctime=prior["server_ctime"],
                             server_mtime=int(datetime.fromisoformat(prior["modified_at"]).timestamp()),
                             path=scan.FOLDER + "/" + prior["filename"])
            else:
                first = old.get("first_version") or {k: (old or item)[k] for k in (*keys, "path")}
            conflict = old.get("conflict_version")
            if not conflict and any(item[k] != first[k] for k in keys):
                conflict = {k: item[k] for k in (*keys, "path")}
            if not conflict:
                conflict = item.get("observed_conflict")
            reason = item.get("reason") or (old.get("reason") if old.get("reason") in DEFER else "missing")
            if conflict or old.get("reason") == "version_review":
                reason = "version_review"
            elif fid in prior_local and fid not in ready:
                reason = "local_missing"
            elif old.get("reason") == "local_missing":
                reason = "local_missing"
            waiting[fid] = dict(item, reason=reason, first_seen=old.get("first_seen", today),
                                first_version=first, conflict_version=conflict,
                                last_seen=today, attempts=old.get("attempts", 0),
                                unconfirmed=bool(item.get("reason")),
                                last_attempt=old.get("last_attempt"))
    for fid, item in list(waiting.items()):
        if (fid in blocked or item.get("unconfirmed") or
                item["reason"] in {"metadata_pending", "unsupported_source", "version_review"}):
            ready.pop(fid, None)
            continue
        if fid not in ready:
            continue
        entry = ready[fid]
        if (entry["historical"] or entry["server_ctime"] != item["server_ctime"] or entry["size"] != item["size"]
                or entry["modified_at"] != archive.local_time(item["server_mtime"])):
            item["reason"] = "version_review"
            ready.pop(fid)
            continue
        if item["attempts"] and fid not in state["backfills"]:
            state["backfills"].append(fid)
        if (report and fid in report["items"] and not report["items"][fid].get("reason")
                and item["path"] != scan.FOLDER + "/" + entry["filename"]):
            state["last_scan"]["verified_renames"][fid] = item["path"]
        del waiting[fid]
    for fid in state["backfills"]:
        if fid in ready:
            ready[fid]["kind"] = "补存"
    for fid in state["last_scan"].get("unlisted_local_ids", []):
        if fid in ready:
            ready[fid]["remote_check"] = "listing_incomplete"
    for old in prior_entries + previous.get("pending", []):
        fid = old["file_id"]
        if fid not in ready and fid not in blocked and fid not in waiting:
            problems.append(dict(file_id=fid, archive_date=old["archive_date"],
                                 filename=old["filename"], reason="local_missing"))
            blocked.add(fid)
    state["local_issues"] = problems
    state["next_since"] = lower_bound(state, today)
    pending = list(problems)
    for fid, item in waiting.items():
        if fid not in blocked:
            pending.append(dict(item, filename=PurePosixPath(item["path"]).name))
    pending.sort(key=lambda p: (p.get("first_seen", ""), p["archive_date"], p["file_id"]))
    items = sorted(ready.values(), key=lambda r: (r["archive_date"], r["filename"]), reverse=True)
    return dict(schema="course-index.v1", covered_through=state["covered_through"],
                last_scan=state["last_scan"], items=[r for r in items if not r["historical"]],
                history=[r for r in items if r["historical"]], pending=pending)


def html_page(index):
    items, pending = index["items"] + index["history"], index["pending"]
    last = index["last_scan"]
    info = f'{last["since"]} 至 {last["until"]} ' + ("目录未核全" if last["issues"] else "目录已核对")
    rows = []
    for row in pending + items:
        name = row["filename"]
        label = row.get("series") or scan.series(name) or "其他"
        links = ""
        status = "待处理"
        if row.get("status") == "ready":
            status = row["kind"]
            links = "　".join(f'<a href="{quote(row[k])}">{text}</a>'
                             for k, text in (("manuscript", "原文"), ("receipt", "回执")))
        else:
            links = escape(REASONS[row["reason"]])
        rows.append(f'<tr><td>{escape(row["archive_date"])}</td><td>{escape(label)}</td>'
                    f'<td>{escape(name)}</td><td>{status}</td><td>{links}</td></tr>')
    return """<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>课程文稿</title><style>
body{max-width:1120px;margin:40px auto;padding:0 16px;color:#152924;font:15px/1.6 system-ui}
h1{font-size:24px;margin:0}p{color:#556560}input,select{font:inherit;padding:6px;margin:4px 4px 16px 0;
border:1px solid #b8c7c3;border-radius:5px;max-width:95%}div{overflow:auto}
table{border-collapse:collapse;width:100%;text-align:left}td,th{padding:12px;border-bottom:1px solid #dedfe0;
white-space:nowrap}td:nth-child(3){white-space:normal;overflow-wrap:anywhere;min-width:180px}
th{background:#f1f6f5}a{color:#006b5b}tr:hover{background:#f8faf9}
</style><h1>课程文稿</h1>""" + f"""<p>已验收 {len(items)} 份　待处理 {len(pending)} 项　{escape(info)}</p>
<input type="search" aria-label="老师或片名" placeholder="老师或片名">
<input type="date" aria-label="网盘保存日">
<select aria-label="状态"><option value="">全部状态</option><option>新增</option>
<option>补存</option><option>历史</option><option>待处理</option></select> <output></output>
<div><table><thead><tr><th>网盘保存日</th><th>系列</th><th>片名</th><th>状态</th><th>资料</th></tr></thead>
<tbody>{''.join(rows)}</tbody></table></div>""" + """
<script>
const [q,day,kind]=document.querySelectorAll("input,select");
document.addEventListener("input",()=>{
 let n=0;
 for(const r of document.querySelectorAll("tbody tr")){
 const [d,s,t,k]=Array.from(r.cells,c=>c.textContent);
 r.hidden=!(s+t).toLowerCase().includes(q.value.trim().toLowerCase())||
 !!(day.value&&day.value!==d||kind.value&&kind.value!==k);
 if(!r.hidden)n++;
 }
 document.querySelector("output").textContent=n+" 项";
});
</script></html>"""


def publish(path, content):
    data = content.encode()
    if path.exists() and path.read_bytes() == data:
        return
    with tempfile.TemporaryDirectory(dir=path.parent) as tmp:
        staged = Path(tmp) / path.name
        staged.write_bytes(data)
        os.replace(staged, path)
    if path.read_bytes() != data:
        raise OSError("index readback failed")


def run(root, action, today, requester, fid=None, reason=None):
    if not requester.strip() or root.resolve() != root:
        raise ValueError("请求者或根目录无效")
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        queue, output, html = root / QUEUE, root / "index.json", root / "index.html"
        if any(p.is_symlink() for p in (queue, output, html)):
            raise ValueError("索引文件不能为链接")
        state = json.loads(queue.read_text("utf-8")) if queue.exists() else initial(root)
        previous = json.loads(output.read_text("utf-8")) if output.exists() else {}
        if (state["schema"] != "course-queue.v1" or
                (output.exists() and (not queue.exists() or previous.get("schema") != "course-index.v1"))):
            raise ValueError("队列或索引格式异常")
        report = None
        if action == "scan":
            since = lower_bound(state, today)
            try:
                with scan.connection() as call:
                    known = {k: v for k, v in local_records(root)[0].items() if not v["historical"]}
                    report = scan.discover(call, since, today, state["waiting"], known=known,
                                           lookup_after=state.get("lookup_after"))
            except ERRORS:
                report = dict(since=since, until=today, pages=None, issues=["bridge_unavailable"], items={})
        elif action == "defer":
            item = state["waiting"][fid]
            if reason not in DEFER or item["reason"] not in {"missing", *DEFER}:
                raise ValueError("不能自动重试此项")
            item.update(reason=reason, attempts=item["attempts"] + 1, last_attempt=today)
        index = reconcile(root, state, previous, today, report)
        old = {r["read_key"] for r in previous.get("items", [])}
        seen = set(state.get("seen_keys", [])) | old
        state["seen_keys"] = sorted(seen | {r["read_key"] for r in index["items"]})
        state["input_by"] = requester
        html_text = html_page(index)
        publish(queue, json.dumps(state, ensure_ascii=False, indent=2) + "\n")
        publish(html, html_text)
        publish(output, json.dumps(index, ensure_ascii=False, indent=2) + "\n")
        return dict(ready=len(index["items"]), history=len(index["history"]),
                    pending=len(index["pending"]), last_scan=index["last_scan"],
                    added=[r["filename"] for r in index["items"] if r["read_key"] not in seen],
                    recovered=[r["filename"] for r in index["items"] if r["read_key"] in seen - old],
                    capture=[p for p in index["pending"] if p["reason"] in {"missing", *DEFER}
                             and p.get("last_seen") == today and p.get("last_attempt") != today
                             and report and p["file_id"] in report["items"]])
    finally:
        os.close(fd)


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("action", choices=("scan", "refresh", "defer"))
    cli.add_argument("--archive-root", default=archive.ROOT, type=Path)
    cli.add_argument("--input-by", required=True)
    cli.add_argument("--file-id")
    cli.add_argument("--reason", choices=DEFER)
    args = cli.parse_args()
    os.umask(0o077)
    today = datetime.now(archive.SHANGHAI).date().isoformat()
    try:
        result = run(args.archive_root.absolute(), args.action, today, args.input_by, args.file_id, args.reason)
    except ERRORS as exc:
        cli.exit(2, f"课程索引未完成：{exc}\n")
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
