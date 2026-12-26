"""Read only course metadata via the user's installed Baidu MCP stdio bridge."""

import json
import os
import re
import select
import subprocess
import time
from contextlib import ExitStack, contextmanager, suppress
from datetime import datetime
from pathlib import Path, PurePosixPath
from urllib.parse import quote, unquote

from . import baidu_course_manuscript as archive

SERIES = ("江琪", "鞠磊", "炜炜道来", "研报点金", "直播精选", "收盘总结", "量化解盘")
BRIDGE = Path.home() / ".local/share/baidu-netdisk-mcp/bridge.mjs"
FOLDER = archive.REMOTE_FOLDER
VERSION_KEYS = ("server_ctime", "server_mtime", "size")


def series(name):
    for label in SERIES:
        if label in name and (label not in SERIES[-2:] or
                              re.search(r"\d{4}|\d{1,2}[./月-]\d{1,2}", name)):
            return label
    return None


def _response(stream):
    # Readability of the first byte is not a deadline for a complete JSON line.
    end = time.monotonic() + 40
    buf = bytearray()
    limit = 16 * 1024 * 1024
    while len(buf) < limit:
        left = end - time.monotonic()
        if left <= 0 or not select.select([stream], [], [], left)[0]:
            raise TimeoutError("MCP timeout")
        block = os.read(stream.fileno(), min(65536, limit - len(buf)))
        if not block:
            raise ConnectionError("MCP disconnected")
        buf.extend(block)
        if b"\n" in block:
            return json.loads(buf)
    raise ValueError("MCP response too large")


@contextmanager
def _bridge():
    # One synchronous request at a time. Never persist raw results, URLs or client errors.
    proc = subprocess.Popen(["node", str(BRIDGE)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL)
    seq = 0

    def rpc(method, params, notify=False):
        nonlocal seq
        seq += 1
        message = dict(jsonrpc="2.0", method=method, params=params)
        if not notify:
            message["id"] = seq
        proc.stdin.write(json.dumps(message).encode() + b"\n")
        proc.stdin.flush()
        if notify:
            return
        reply = _response(proc.stdout)
        if not isinstance(reply, dict) or reply.get("id") != seq or not isinstance(reply.get("result"), dict):
            raise ValueError("MCP response error")
        return reply["result"]

    def call(name, **options):
        if name not in {"file_video_list", "file_meta", "file_keyword_search"}:
            raise ValueError("unsupported operation")
        result = rpc("tools/call", dict(name=name, arguments=options))
        if result.get("isError"):
            raise ValueError("MCP unavailable")
        data = json.loads(result["content"][0]["text"])
        if data.get("errno") != 0:
            raise ValueError("MCP remote error")
        return data

    try:
        rpc("initialize", dict(protocolVersion="2025-03-26", capabilities={},
                               clientInfo=dict(name="course-index", version="1")))
        rpc("notifications/initialized", {}, True)
        yield call
    finally:
        with suppress(OSError):
            proc.stdin.close()
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
        proc.stdout.close()


@contextmanager
def connection():
    # Never let a late reply to a timed-out request satisfy a subsequent request.
    with ExitStack() as stack:
        active = None

        def call(name, **options):
            nonlocal active
            try:
                if active is None:
                    active = stack.enter_context(_bridge())
                return active(name, **options)
            except (OSError, ValueError, KeyError, TypeError, IndexError, AttributeError):
                active = None
                stack.close()
                raise

        yield call


def candidate(row):
    path = PurePosixPath(row["path"])
    if (str(path.parent) != FOLDER or str(path) != row["path"] or row.get("isdir", 0)
            or not series(path.name)):
        return None
    if not re.search(r"\.(mp4|mov|mkv|m4v|webm|avi|ts|flv|wmv|mpg|mpeg)$", path.name, re.I):
        return None
    fid = str(row["fsid"])
    if (not re.fullmatch(r"[1-9]\d{0,15}", fid) or int(fid) > 2**53 - 1 or
            type(row["size"]) is not int or row["size"] <= 0):
        raise ValueError("invalid identity")
    return dict(file_id=fid, path=str(path), size=row["size"])


def metadata(row):
    item = candidate(row)
    if item:
        for key in ("server_ctime", "server_mtime"):
            value = row.get(key)
            if type(value) is not int or value <= 0:
                raise ValueError("missing source time")
            archive.local_time(value)
            item[key] = value
        item["archive_date"] = archive.local_time(item["server_ctime"])[:10]
    return item


def detail_matches(rows, listed, searched):
    """只在详情端兼容一次百分号编码。目录原名中的 + 和 %xx 必须原样保留。"""
    if len(rows) != 1 or not listed:
        return False
    row = rows[0]
    try:
        for key in ("server_ctime", "server_mtime"):
            if key in row and (type(row[key]) is not int or row[key] != searched[key]):
                return False
        path = row["path"]
        if path != listed["path"]:
            if re.search(r"%(?![0-9a-fA-F]{2})", path):
                return False
            path = unquote(path, encoding="utf-8", errors="strict")
        return candidate(dict(row, path=path)) == listed
    except (KeyError, TypeError, ValueError):
        return False


def discover(call, since, until, waiting, max_pages=500, known=None, lookup_after=None):
    """Only a continuous listing ending on an empty page can prove coverage."""
    issues, listed, dated, seen, conflicts = set(), {}, {}, set(), set()
    notes = set()
    diagnostics, unlisted_local_ids = [], []
    alternate_versions = {}
    abnormal_rows = []
    listing_complete = False
    known = known or {}
    pages = 0
    first = None
    errors = (OSError, ValueError, TypeError, KeyError, AttributeError, IndexError, OverflowError)

    def read(stage, number, name, **options):
        # Retry only the read. Never retry a conflicting identity or a changed listing.
        error = None
        for attempt in range(4):
            try:
                data = call(name, **options)
                payload = data if name == "file_keyword_search" else data["data"]
                if not isinstance(payload["list"], list):
                    raise ValueError("invalid page")
            except errors as exc:
                error = ("timeout" if isinstance(exc, TimeoutError) else
                         "transport" if isinstance(exc, OSError) else "remote_or_response")
                if attempt == 3:
                    diagnostics.append(dict(stage=stage, page=number, retries=attempt, error=error,
                                            recovered=False))
                    raise
                time.sleep(2 ** attempt)
            else:
                if attempt:
                    diagnostics.append(dict(stage=stage, page=number, retries=attempt, error=error,
                                            recovered=True))
                return payload

    def search(key, stage="search"):
        for n in range(1, 11):
            data = read(stage, n, "file_keyword_search", dir=FOLDER, key=key, num="50", page=str(n))
            for row in data["list"]:
                item = metadata(row)
                if item:
                    fid = item["file_id"]
                    first_item = dated.setdefault(fid, item)
                    if first_item != item:
                        conflicts.add(fid)
                        if any(first_item[k] != item[k] for k in VERSION_KEYS):
                            alternate_versions.setdefault(fid, {k: item[k] for k in (*VERSION_KEYS, "path")})
            if len(data["list"]) > 50 or (n == 10 and data.get("has_more")):
                notes.add("search_truncated")
                break
            if not data.get("has_more"):
                break

    def invalid_rows(rows):
        invalid = any(not isinstance(r, dict) or not isinstance(r.get("path"), str)
                      or not r.get("fsid") or type(r.get("size")) is not int for r in rows)
        if invalid:
            issues.add("invalid_listing_row")
            abnormal_rows.extend(r for r in rows if isinstance(r, dict) and r.get("fsid"))
        return invalid

    try:
        for key in SERIES:
            search(key)
        for page in range(1, max_pages + 1):
            rows = read("listing", page, "file_video_list", dir=quote(FOLDER, safe=""), page=page)["list"]
            if not rows:
                if not seen:
                    issues.add("empty_first_page")
                else:
                    check = read("head_check", 1, "file_video_list", dir=quote(FOLDER, safe=""), page=1)["list"]
                    invalid = invalid_rows(check)
                    if invalid or first != [(r["fsid"], r["path"], r["size"]) for r in check]:
                        issues.add("listing_changed")
                        if not invalid:
                            abnormal_rows.extend(check)
                        conflicts.update(str(row[0]) for row in first)
                    else:
                        listing_complete = True
                break
            if invalid_rows(rows):
                break
            if page == 1:
                first = [(r["fsid"], r["path"], r["size"]) for r in rows]
            pages += 1
            ids = {str(row["fsid"]) for row in rows}
            if seen & ids or len(ids) != len(rows):
                issues.add("overlapping_pages")
                abnormal_rows.extend(rows)
                break
            seen.update(ids)
            for row in rows:
                item = candidate(row)
                if item:
                    listed[item["file_id"]] = item
        else:
            issues.add("page_limit")
        # Bulk searches may silently cap results. Resolve unmatched entries by exact name.
        unresolved = sorted((set(waiting) | set(listed)) - dated.keys())
        if lookup_after:
            unresolved = [k for k in unresolved if k > lookup_after] + [k for k in unresolved if k <= lookup_after]
        else:
            unresolved.sort(key=lambda k: k not in waiting)
        for i, fid in enumerate(unresolved):
            if fid in dated:
                continue
            if i >= 20:
                issues.add("lookup_limit")
                break
            lookup_after = fid
            path = PurePosixPath((listed.get(fid) or waiting[fid])["path"])
            if str(path.parent) != FOLDER or not series(path.name):
                raise ValueError("invalid queued path")
            search(path.name, "exact_search")
        else:
            lookup_after = None
    except errors:
        issues.add("listing_or_search_failed")
    # A rejected page is evidence of possible drift, never of a verified listing.
    conflicts.update(str(row["fsid"]) for row in abnormal_rows)
    for fid, row in listed.items():
        if fid not in dated:
            issues.add("missing_time")
        elif any(row[k] != dated[fid][k] for k in row):
            conflicts.add(fid)
    if conflicts:
        issues.add("inconsistent_metadata")
    def changed(fid, item):
        old = known.get(fid)
        return old and (old["size"] != item["size"] or old["server_ctime"] != item["server_ctime"]
                        or old["modified_at"] != archive.local_time(item["server_mtime"]))

    eligible = {}
    for fid, item in dated.items():
        other_time = alternate_versions.get(fid, {}).get("server_ctime")
        if (fid in waiting or since <= item["archive_date"] <= until or changed(fid, item)
                or (fid in conflicts and fid in known)
                or (other_time and since <= archive.local_time(other_time)[:10] <= until)):
            eligible[fid] = item
    if listing_complete and set(eligible) - listed.keys():
        issues.add("search_list_disagree")
    if set(waiting) - dated.keys():
        issues.add("pending_not_found")
    items = {}
    for row in [*abnormal_rows, *listed.values()]:
        fid = str(row.get("fsid", row.get("file_id")))
        prior = dated.get(fid) or waiting.get(fid) or known.get(fid)
        if not prior:
            continue
        size = row.get("size")
        if type(size) is not int or size == prior["size"]:
            if fid in eligible or fid not in conflicts:
                continue
        # Size alone is sufficient to block a previously seen version. Do not
        # invent timestamps when the listing lacks them or a lookup failed.
        if fid not in eligible and fid in waiting:
            prior = waiting[fid]
        elif fid not in eligible and fid in known:
            saved = known[fid]
            if not saved.get("modified_at"):
                continue
            prior = dict(path=FOLDER + "/" + saved["filename"], size=saved["size"],
                         server_ctime=saved["server_ctime"], archive_date=saved["archive_date"],
                         server_mtime=int(datetime.fromisoformat(saved["modified_at"]).timestamp()))
        if fid in eligible or fid in waiting or fid in known:
            alt = (dict(path=prior["path"], size=size, server_ctime=None, server_mtime=None)
                   if type(size) is int and size != prior["size"] else None)
            if fid in eligible:
                alternate_versions.setdefault(fid, alt)
            else:
                held = items.setdefault(fid, dict(prior, file_id=fid, reason="metadata_pending"))
                if alt:
                    held.setdefault("observed_conflict", alt)
                issues.add("metadata_pending")
    order = sorted(eligible, key=lambda fid: (fid not in waiting, eligible[fid]["archive_date"], fid))
    for i in range(0, len(order), 10):
        batch = order[i:i + 10]
        try:
            rows = read("details", i // 10 + 1, "file_meta", fsids=list(map(int, batch)))["list"]
            checked = {}
            for row in rows:
                checked.setdefault(str(row["fsid"]), []).append(row)
        except errors:
            checked = {}
        for fid in batch:
            item = dict(eligible[fid])
            if fid in alternate_versions:
                item["observed_conflict"] = alternate_versions[fid]
            # An unreached page is not evidence against a verified local package.
            # Require matching search AND detail; do not promote pending or new IDs.
            if (not listing_complete and fid not in seen and fid not in conflicts
                    and fid in known and fid not in waiting and not changed(fid, item)
                    and item["path"] == FOLDER + "/" + known[fid]["filename"]
                    and detail_matches(checked.get(fid, []),
                                       {k: item[k] for k in ("file_id", "path", "size")}, item)):
                unlisted_local_ids.append(fid)
                continue
            if fid in conflicts or not detail_matches(checked.get(fid, []), listed.get(fid), item):
                item["reason"] = "metadata_pending"
                issues.add("metadata_pending")
            else:
                try:
                    archive.package_path(archive.ROOT, item["path"], fid, item["server_ctime"])
                except ValueError:
                    item["reason"] = "unsupported_source"
            items[fid] = item
    return dict(since=since, until=until, pages=pages, issues=sorted(issues), notes=sorted(notes),
                diagnostics=diagnostics, unlisted_local_ids=unlisted_local_ids,
                lookup_after=lookup_after, items=items)
