"""Build a local, read-only view of dated QQ archives. Only the separate index directory is writable."""
from __future__ import annotations

import argparse
import csv
import json
import os
import re
import sys
import tempfile
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from qq_index_evidence import HASH, day_id, final_proofs, href, json_doc, regular, relative


HOME = Path("/Users/alyx/tradeNote")
WORK = Path(__file__).resolve().parents[2] / "tmp"
INDEX = "QQ归档索引"
MARKER = "<!-- qq-archive-index:v1 -->"
MEDIA = set(".png .jpg .jpeg .webp .gif .bmp .heic .pdf .mp3 .m4a .wav .aac .flac .ogg .mp4 .mov .mkv .ppt .pptx .xls .xlsx .doc .docx .zip .rar .7z .txt".split())
JOINT = "炜炜道来、研报点金、直播精选"
ALIASES = {"赵袭": "赵袭（音频）", "赵袭(音频)": "赵袭（音频）", "主任": "主任/莫非是托",
           "主任／莫非是托": "主任/莫非是托", "天天向上": "革 匊 老 天天向上",
           "革匊老天天向上": "革 匊 老 天天向上", "联合会话": JOINT, "联合资料群": JOINT,
           "炜炜道来研报点金直播精选": JOINT}
GROUPS = sorted(set(ALIASES) | set(ALIASES.values()) | {
    "祝超", "沈淳", "鞠磊", "课程众筹推荐群", "课程备用更新", "洪灏星球", "洪灏文章", "付鹏", "江琪",
    "江琪2群", "江琪众筹", "读书分享", "炜炜道来",
}, key=len, reverse=True)
UNKNOWN = "会话未注明"
TIME_RE = re.compile(r"(?<!\d)([01]?\d|2[0-3]):([0-5]\d)(?!\d)")
PRIMARY = re.compile(r"^(?:QQ(?:续)?归档(?!中断)|QQ补存(?:记录|_|\.))")
RECEIPT = re.compile(r"^(?:QQ|补存(?:记录|对抗|独立|主验|主媒体|来源|媒体清单)|补采(?:记录|来源)|"
                     r"续跑(?:归档|对抗|媒体清单)|独立(?:对抗|媒体)|对抗校验|来源边界|(?:主)?媒体验收|媒体清单)")
SHA_NAMES = {"SHA256SUMS", "SHA256SUMS.txt"}
PRIMARY_FIELDS = ("saved", "saved_this_date", "rows")
PENDING_FIELDS = ("pending_slots", "known_pending", "historical_pending", "landed_validation_pending", "pending")
MEDIA_ISSUES = {"validation_pending", "partial/validation_pending", "validation_failed", "format_failed", "damaged", "corrupt", "invalid"}
BAD_VALIDATION = MEDIA_ISSUES | {"failed", "source_failed"}


def source_name(s):
    s = " ".join(str(s or "").strip().split())
    return ALIASES.get(s, s) or UNKNOWN


def clock(value):
    match = TIME_RE.search(str(value or ""))
    return f"{int(match[1]):02d}:{match[2]}" if match else ""


def objects(value):
    if isinstance(value, dict) and ("source" in value or "来源会话" in value):
        return (value,)
    return (v for v in value if isinstance(v, dict)) if isinstance(value, list) else ()


def is_backfill(path):
    return any(p.startswith(("补存", "补采", "续存")) for p in Path(path).parts[:-1])


def supplement_doc(path):
    return path.name.startswith(("QQ补存", "补存", "补采", "续存"))


def local_path(raw, folder):
    if not isinstance(raw, str) or not raw:
        return None
    if raw.startswith("/"):
        try:
            raw = Path(raw).relative_to(folder).as_posix()
        except ValueError:
            return None
    rel = relative(raw)
    if (not rel or Path(rel).suffix.lower() not in MEDIA
            or any(p.startswith((".", "_")) for p in Path(rel).parts)):
        return None
    return rel


def select(d, *keys):
    return next((d[k] for k in keys if d.get(k) not in (None, "")), "")


@dataclass
class Item:
    day: str
    source: str
    name: str
    rel: str = ""
    tm: str = ""
    ordinal: str = ""
    kind: str = ""
    mode: str = ""
    docs: list = field(default_factory=list)
    claims: list = field(default_factory=list)
    issue: str = ""

    def link(self, doc):
        if doc not in self.docs:
            self.docs.append(doc)


class Catalogue:
    def __init__(self, root, output, *, recorded_root=None):
        self.root, self.output = root, output
        # 异地核对时只改变旧绝对路径的解析根。读取和展示始终使用当前目录。
        self.recorded_root = recorded_root if recorded_root is not None else root
        self.files, self.pending = {}, {}
        self.docs, self.groups = defaultdict(list), defaultdict(set)
        self.notices = defaultdict(list)

    def add_file(self, day, group, rel, doc, tm="", order="", mode="", claim=None, issue=""):
        key = (day, group, rel)
        item = self.files.setdefault(key, Item(day, group, Path(rel).name, rel))
        item.tm = item.tm or tm
        item.ordinal = item.ordinal or order
        item.mode = "补存" if is_backfill(rel) or mode == "补存" else (item.mode or mode or "首存")
        item.link(doc)
        if claim and claim not in item.claims:
            item.claims.append(claim)
        if issue:
            item.issue = issue
        self.groups[day].add(group)
        return item

    def add_pending(self, day, group, name, time, order, kind, doc, rel="", issue=""):
        # A group access failure or link skip without an identified media item is not a file.
        if not name and (not time or not kind):
            return
        key = day, group, name, time, order, kind if not name else ""
        item = self.pending.setdefault(key, Item(day, group, name, rel, time, order, kind))
        item.issue = issue or item.issue
        item.link(doc)
        self.groups[day].add(group)

    def structured(self, folder, path, data, csv_table=False):
        common_day = day_id(data.get("record_original_date")) or day_id(data.get("original_date")) or folder.name
        run = day_id(data.get("run_date")) or ("" if csv_table else folder.name)
        for field_name in (*PRIMARY_FIELDS, *PENDING_FIELDS):
            for r in objects(data.get(field_name)):
                declared_day = select(r, "original_date", "message_date", "原消息日期", "date")
                day = day_id(declared_day) if declared_day else common_day
                if not day:
                    continue
                group = source_name(select(r, "source", "conversation", "来源会话"))
                tm = clock(select(r, "qq_time_anchor", "original_time", "message_time", "原消息时间"))
                target = self.recorded_root / day
                raw = select(r, "relative_path", "formal_relative_path", "正式相对路径", "path")
                rel = local_path(raw, target)
                if raw and not rel:
                    continue
                name = str(select(r, "filename", "文件名") or (Path(rel).name if rel else ""))
                if name and (relative(name) != name or "/" in name or "\\" in name):
                    continue
                status = str(r.get("status", ""))
                qa = r.get("validation")
                invalid = (field_name == "landed_validation_pending" or status in MEDIA_ISSUES
                           or field_name in PRIMARY_FIELDS and status in BAD_VALIDATION
                           or isinstance(qa, dict) and qa.get("status") in BAD_VALIDATION)
                issue = (str((qa.get("reason") if isinstance(qa, dict) else None) or r.get("reason") or r.get("note")
                             or "回执标明原件尚未通过格式验收") if invalid else "")
                order = str(select(r, "position_in_group", "batch_index") or "")
                if rel and (field_name in PRIMARY_FIELDS or field_name == "landed_validation_pending"):
                    h = str(select(r, "sha256", "SHA256")).lower()
                    review = select(data, "final_readback_receipt", "final_readback_receipt_path", "final_readback_path",
                                    "independent_final_readback_receipt")
                    supplement = supplement_doc(path) or select(r, "mode", "archive_type", "存放方式") in {"补存", "补采"}
                    self.add_file(day, group, rel, path, tm, order, "补存" if supplement else "",
                                  claim=(h, r.get("bytes") or r.get("字节数"), run, str(review or ""), path), issue=issue)
                elif field_name in PENDING_FIELDS:
                    kind = str(r.get("kind") or "")
                    if not name and kind.lower() not in {"image", "图片", "pdf", "audio", "file"}:
                        continue
                    if name and Path(name).suffix.lower() not in MEDIA:
                        continue
                    for idx in (r.get("ordinals") or [order]):
                        self.add_pending(day, group, name, tm, str(idx or ""), kind, path, rel, issue)
        for group in data.get("checked_sources") or []:
            if isinstance(group, str):
                self.groups[folder.name].add(source_name(group))

    def collect(self):
        for folder in sorted(self.root.iterdir()):
            if not day_id(folder.name) or folder.is_symlink() or not folder.is_dir():
                continue
            docs = [p for p in sorted(folder.iterdir()) if p.suffix.lower() in {".csv", ".json", ".md", ".txt"}
                    and RECEIPT.match(p.name) and regular(p)]
            if not docs:
                continue
            self.docs[folder.name] = docs + [folder / n for n in sorted(SHA_NAMES) if regular(folder / n)]
            for path in docs:
                if path.suffix == ".json" and PRIMARY.match(path.name):
                    try:
                        self.structured(folder, path, json_doc(path))
                    except (ValueError, UnicodeError) as exc:
                        self.notices[folder.name].append(f"{path.name}：回执未能解析（{type(exc).__name__}）")
                elif path.suffix == ".json" and path.name.startswith(("来源边界", "补存来源边界")):
                    try:
                        batch = json_doc(path)
                        saved = [r for r in objects(batch.get("saved_this_date", batch.get("saved"))) if
                                 day_id(r.get("original_date") or batch.get("formal_original_date")) == folder.name]
                        if saved and day_id(batch.get("run_date")):
                            self.structured(folder, path, {**batch, **{k: [] for k in (*PRIMARY_FIELDS, *PENDING_FIELDS)},
                                                          "saved": saved})
                    except (ValueError, UnicodeError) as exc:
                        self.notices[folder.name].append(f"{path.name}：回执未能解析（{type(exc).__name__}）")
                elif path.suffix == ".csv" and "媒体清单" in path.name:
                    with path.open(encoding="utf-8-sig", newline="") as f:
                        self.structured(folder, path, {"saved": list(csv.DictReader(f))}, csv_table=True)
            self.legacy(folder, docs)

    def legacy(self, folder, docs):
        """Use positive sections and exact local paths; never import links or unrelated daily files."""
        def candidates():
            for p in folder.iterdir():
                if p.is_symlink():
                    continue
                if p.is_file() and p.suffix.lower() in MEDIA and p not in self.docs[folder.name]:
                    yield p
                if p.is_dir() and (p.name in GROUPS or p.name in {"QQ", "QQ归档", "补存"}
                                   or p.name.startswith("补采_")):
                    for child in p.rglob("*"):
                        if child.suffix.lower() in MEDIA and regular(child):
                            yield child

        local = defaultdict(list)
        for p in candidates():
            rel = local_path(p.relative_to(folder).as_posix(), folder)
            if rel:
                local[p.name].append(rel)
        md = [p for p in docs if p.suffix == ".md" and
              (PRIMARY.match(p.name) or p.name.startswith(("补存记录", "续跑归档记录")))]
        # Already registered structured copies take precedence over ambiguous prose.
        registered = {rel for (d, _, rel) in self.files if d == folder.name}
        for doc in md:
            heads = {}
            parent_group, parent_time, parent_indent = "", "", -1
            for line in doc.read_text(encoding="utf-8-sig").splitlines():
                heading = re.match(r"^(#{1,6})\s+(.+?)\s*$", line)
                if heading:
                    level = len(heading[1])
                    heads = {k: v for k, v in heads.items() if k < level}
                    heads[level] = heading[2]
                    parent_group, parent_time, parent_indent = "", "", -1
                    continue
                context = " / ".join(v for k, v in heads.items() if k > 1)
                if (not line.strip() or re.search(r"网盘|https?://|邀请", line)
                        or re.search(r"网盘|校验|清理|排除|跳过|未读", context)):
                    continue
                indent = len(line) - len(line.lstrip())
                if indent <= parent_indent:
                    parent_group, parent_time, parent_indent = "", "", -1
                cells = [v.strip(" *\x60") for v in line.strip().strip("|").split("|")] if line.lstrip().startswith("|") else []
                group = next((g for g in GROUPS if g in cells or re.search(
                    r"^(?:[-*|\s>\x60\d.)]*)(?:\*\*)?" + re.escape(g) + r"(?=$|[：:，|\s*\x60]|\d{1,2}:)",
                    line.strip())), "")
                if group and not cells:
                    parent_group, parent_time, parent_indent = group, clock(line), indent
                group = group or parent_group
                if not group:
                    group = next((g for g in GROUPS if any(h.strip("：: ") == g for h in heads.values())), "")
                if re.search(r"失败|未成功|待补|未落盘|未下载|未处理", context):
                    if group and re.search(r"失败|未.*落盘|未.*下载|待补", line):
                        for name in re.findall(r"\x60([^\x60/]+)\x60", line):
                            if Path(name).suffix.lower() in MEDIA:
                                self.add_pending(folder.name, source_name(group), name, clock(line), "", "", doc)
                    continue
                if (not re.search(r"已归档|已保存|已下载|已落盘|归档文件|本地文件|新增媒体|归档明细|归档图片|直传文件|本次归档|本次补存|落盘明细|归档结果", context)
                        or re.match(r"^\s*-\s*其他已存在[：:]", line) or not (cells or re.match(r"^\s*(?:[-*]|\d+[.)])\s",line))):
                    continue
                for name, options in local.items():
                    if name not in line:
                        continue
                    paths = [r for r in options if r in line and "/" in r] or (options if len(options) == 1 else [])
                    for rel in paths:
                        if rel in registered or any(x != name and name in x and x in line for x in local):
                            continue
                        parts = Path(rel).parts
                        inferred = group or next((v for v in parts[:-1] if v in GROUPS), "")
                        self.add_file(folder.name, source_name(inferred), rel, doc, clock(line) or parent_time,
                                      mode="补存" if supplement_doc(doc) else "")
        # Dedicated media folders with a QQ receipt remain browsable even for old text-only formats.
        registered |= {rel for (d, _, rel) in self.files if d == folder.name}
        for paths in local.values():
            for rel in paths:
                parts = Path(rel).parts
                if rel in registered or len(parts) < 2:
                    continue
                if Path(rel).suffix.lower() == ".txt":
                    continue  # historical boundary notes and manifests are not media
                group = parts[1] if len(parts) > 2 and (parts[0] in {"补存", "QQ", "QQ归档"}
                                                        or parts[0].startswith("补采_")) else parts[0]
                if group not in GROUPS:
                    continue
                receipt = next((p for p in docs if PRIMARY.match(p.name) and
                                ("补存" in p.name) == is_backfill(rel)), None) or next(iter(md), None)
                if receipt:
                    self.add_file(folder.name, source_name(group), rel, receipt, issue="仅有归档目录线索，见回执")

    def payload(self, seals):
        # Resolve repeated historical pending mentions against the same message, never against a global hash.
        grouped = defaultdict(list)
        path_sources = defaultdict(set)
        for item in self.files.values():
            grouped[item.day, item.source].append(item)
            path_sources[item.day, item.rel].add(item.source)
        kind_ranks = {}
        batches = defaultdict(list)
        requested = defaultdict(set)
        for r in self.files.values():
            if r.tm:
                batches[r.day, r.source, r.tm].append(r)
        for p in self.pending.values():
            if not p.name and p.ordinal.isdigit():
                requested[p.day, p.source, p.tm, media_kind(p.kind)].add(int(p.ordinal))
        for key, batch in batches.items():
            if (not all(r.ordinal.isdigit() for r in batch)
                    or {int(r.ordinal) for r in batch} != set(range(1, len(batch)+1))
                    or len({media_kind(r.rel) for r in batch}) < 2):
                continue
            kinds = defaultdict(list)
            for r in sorted(batch, key=lambda v: int(v.ordinal)):
                kinds[media_kind(r.rel)].append(r)
            for kind, files in kinds.items():
                if requested.get((*key, kind)) == set(range(1, len(files)+1)):
                    kind_ranks.update({id(r): str(i) for i, r in enumerate(files, 1)})
        unresolved = []
        for item in self.pending.values():
            matches = []
            for r in grouped[item.day, item.source]:
                if item.rel and item.rel != r.rel or item.tm and r.tm and item.tm != r.tm:
                    continue
                if item.name:
                    if (r.name != item.name or item.ordinal and r.ordinal
                            and item.ordinal != kind_ranks.get(id(r), r.ordinal)):
                        continue
                elif not (item.tm == r.tm and item.ordinal and item.ordinal == kind_ranks.get(id(r), r.ordinal)
                          and media_kind(r.rel) == media_kind(item.kind)):
                    continue
                matches.append(r)
            if len(matches) == 1:
                for doc in item.docs:
                    matches[0].link(doc)
                # A historical failed download is resolved by the exact landed item. An explicitly
                # retained invalid original, on the other hand, still needs media acceptance.
                if item.issue:
                    matches[0].issue = matches[0].issue or item.issue
            else:
                unresolved.append(item)

        # An unresolved pending pointer may be the path of a different message slot.
        unbound = {id(i) for i in unresolved if not i.issue or (i.day, i.rel) in path_sources}
        rows = []
        for item in [*self.files.values(), *unresolved]:
            path = self.root / item.day / item.rel if item.rel and id(item) not in unbound else None
            exists = bool(path and regular(path) and path.stat().st_size)
            entries, proofs, drift = seals.get(item.day, ({}, [], ""))
            status = "待验收" if exists else "待补"
            reason = item.issue or (drift or "未找到与当前原件匹配的独立终审回执" if exists else "回执尚无可打开的正式原件")
            proof = None
            path_group = next((source_name(g) for g in reversed(Path(item.rel or "").parts[:-1]) if g in GROUPS), "")
            conflict = (len(path_sources[item.day, item.rel]) > 1 or path_group and
                        item.source not in (UNKNOWN, path_group))
            if exists and conflict:
                reason = "同一原件的来源会话记录不一致，待核对来源回执"
            if exists and item.rel in entries and not item.issue and not conflict:
                actual = entries[item.rel]
                claims = [c for c in item.claims if HASH.fullmatch(c[0])]
                inconsistent = any(c[0] != actual or (c[1] and str(c[1]) != str(path.stat().st_size)) for c in claims)
                formal = [c for c in claims if c[4].parent == self.root / item.day and c[4].name in entries]
                if inconsistent:
                    reason = "回执所列字节数或哈希与正式原件不符"
                elif formal:
                    for _, scope, run, final in proofs:
                        attested = scope.get(item.rel) if scope is not None else None
                        if ((attested and attested[0] == actual and
                             (not attested[1] or source_name(attested[1]) == item.source)) or
                                (scope is None and any(c[0] == actual and c[2] == run and
                                 (not c[3] or c[3] == str(final)) for c in formal))):
                            status, reason, proof = "已终审", "独立终审通过；当前清单与原件相符", final
                            break
            rows.append(dict(day=item.day, group=item.source, name=item.name or label_pending(item),
                             time=item.tm, order=item.ordinal, mode=item.mode or ("待补存" if not exists else "首存"),
                             status=status, reason=reason[:200], kind=media_kind(item.name or item.kind),
                             bytes=path.stat().st_size if exists else None,
                             file=href(path, self.output) if exists else None,
                             receipts=[href(d, self.output) for d in item.docs],
                             proof=href(proof, self.output) if proof else None))
        rows.sort(key=lambda r: (r["day"], r["group"], r["time"], r["order"].zfill(4), r["name"]))
        rows.sort(key=lambda r: r["day"], reverse=True)
        days = sorted(set(self.docs) | {r["day"] for r in rows}, reverse=True)
        return dict(rows=rows, days=[dict(day=d, docs=[href(p, self.output) for p in self.docs[d]],
                    groups=sorted(self.groups[d]), notices=self.notices[d]) for d in days])


def media_kind(name):
    suffix = Path(name).suffix.lower()
    if suffix in {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".heic"} or name in {"image", "图片"}:
        return "图片"
    if suffix in {".mp3", ".m4a", ".wav", ".flac", ".ogg", ".aac"} or name == "audio":
        return "音频"
    return suffix[1:].upper() or (name.upper() if name and name != "file" else "附件")


def label_pending(item):
    return media_kind(item.kind) + (f" · 第 {item.ordinal} 张" if item.ordinal and media_kind(item.kind) == "图片" else "")


def same_catalogue(target, template, payload):
    if not target.exists():
        return False
    head, tail = template.split("__QQ_INDEX_DATA__")
    page = target.read_text(encoding="utf-8")
    if not page.startswith(head) or not page.endswith(tail):
        return False
    try:
        previous = json.loads(page[len(head):len(page) - len(tail)])
    except ValueError:
        return False
    if not isinstance(previous, dict) or not previous.pop("updated", None) or not previous.pop("input_by", None):
        return False
    return previous == payload


def build(root, input_by, work=WORK, extra=None, dry_run=False, if_changed=False):
    root = root.absolute()
    if (root.resolve() != root or not root.is_dir() or not input_by.strip()
            or any(day_id(part) for part in root.parts)):
        raise ValueError("需指定真实归档根目录及请求者")
    output = root / INDEX
    target = output / "index.html"
    if output.is_symlink() or (target.exists() or target.is_symlink()) and not regular(target):
        raise ValueError("索引目标是链接或并非本工具生成的页面，拒绝覆盖")
    if target.exists():
        with target.open(encoding="utf-8") as f:
            if MARKER not in f.read(200):
                raise ValueError("索引目标并非本工具生成的页面，拒绝覆盖")
    catalogue = Catalogue(root, output)
    catalogue.collect()
    seals, imported = final_proofs(root, work, output, extra)
    payload = catalogue.payload(seals)
    stats = dict(path=str(target), dates=len(payload["days"]), entries=len(payload["rows"]),
                 statuses=dict(Counter(r["status"] for r in payload["rows"])))
    template = Path(__file__).with_suffix(".html").read_text(encoding="utf-8")
    assert template.count("__QQ_INDEX_DATA__") == 1 and MARKER in template[:200]
    page_changed = not if_changed or not same_catalogue(target, template, payload)
    add_receipt = False
    if imported:
        imported, evidence_bytes = imported
        if imported.exists() or imported.is_symlink():
            if json_doc(imported) != json.loads(evidence_bytes.decode("utf-8-sig")):
                raise ValueError("同一最终清单已有不同回执，拒绝覆盖")
        else:
            add_receipt = True
    if if_changed:
        stats["index_action"] = ("would_update" if dry_run else "updated") if page_changed or add_receipt else "unchanged"
    if dry_run or not (page_changed or add_receipt):
        return stats
    output.mkdir(mode=0o700, exist_ok=True)
    if add_receipt:
        imported.parent.mkdir(mode=0o700, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=imported.parent) as f:
            f.write(evidence_bytes)
            f.flush()
            os.fsync(f.fileno())
            os.link(f.name, imported)  # Publish complete evidence without replacing an existing receipt.
    if not page_changed:
        return stats
    payload.update(updated=datetime.now(ZoneInfo("Asia/Shanghai")).strftime("%Y-%m-%d %H:%M"), input_by=input_by)
    serialized = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).replace("<", r"\u003c").replace(">", r"\u003e").replace("&", r"\u0026")
    page = template.replace("__QQ_INDEX_DATA__", serialized)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=output, delete=False) as f:
        temp = Path(f.name)
        try:
            f.write(page)
            f.flush()
            os.fsync(f.fileno())
        except BaseException:
            temp.unlink(missing_ok=True)
            raise
    try:
        os.replace(temp, target)
    finally:
        temp.unlink(missing_ok=True)
    return stats


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive-root", type=Path, default=HOME)
    parser.add_argument("--input-by", required=True)
    parser.add_argument("--final-receipt", type=Path, help="导入已取得的逐件独立终审回执；不会运行或代替终审")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--if-changed", action="store_true", help="比较逐项内容；未变化则保留索引文件及更新时间")
    args = parser.parse_args()
    try:
        print(json.dumps(build(args.archive_root, args.input_by, extra=args.final_receipt,
                               dry_run=args.dry_run, if_changed=args.if_changed), ensure_ascii=False))
    except (OSError, ValueError) as error:
        sys.exit(str(error))
