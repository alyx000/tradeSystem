"""课程媒体一期：本地只读清点或纯合成演练。没有上传、原件清理或真实回写入口。"""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import stat
import sys
import unicodedata
from collections import Counter, defaultdict
from contextlib import closing
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from urllib.parse import unquote
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[2]
if not __package__:
    sys.path.insert(0, str(ROOT / "scripts"))

from db.connection import get_readonly_connection
from tools import qq_archive_qa as qa

# 离线索引脚本对同目录的 qq_index_evidence 使用脚本式导入。
sys.path.insert(0, str(Path(__file__).resolve().parent))
try:
    import qq_archive_index as qq
finally:
    sys.path.pop(0)

MEDIA = frozenset(".mp3 .m4a .wav .mp4 .mov .aac .jpg .jpeg .webp .png .gif .pdf .heic".split())


@dataclass(frozen=True)
class Entry:
    source: str
    relative: str
    sha256: str
    size: int
    mtime_ns: int
    mode: int
    # 各自保留附件行 ID 与观点 ID，同一观点的重复引用不折叠。
    links: tuple[tuple[int, int], ...] = ()
    # 仅内存使用，不在清点摘要里暴露会话或路径。
    origins: tuple[tuple[str, ...], ...] = ()

    @property
    def key(self) -> str:
        return f"{self.source}/{self.relative}"

    @property
    def day(self) -> str:
        return self.relative.split("/", 1)[0]


def metrics(entries):
    objects = {e.sha256: e.size for e in entries}
    links = [link for e in entries for link in e.links]
    return dict(paths=len(entries), objects=len(objects), bytes=sum(objects.values()),
                teacher_links=len(links), notes=len({note for _, note in links}))


@dataclass
class Inventory:
    entries: list[Entry]
    candidates: list[Entry]
    teacher_only: list[Entry]
    audit: dict

    def summary(self, day=None):
        def selected(rows):
            return metrics([item for item in rows if day is None or item.day == day])

        media = selected(self.entries)
        days = sorted({e.day for e in self.candidates if e.source == "tradeNote"})
        result = dict(self.audit, date=day, candidate_days=days, external_transfer_allowed=False)
        if self.audit["teacher"]["missing"]:
            result.update(candidate_days=None, selection_blocked="missing_attachment")
            return dict(result, media=media if media["paths"] else None, candidates=None, teacher_only=None)
        if not media["paths"]:
            if result["status"] == "inspected":
                result["status"] = "missing_data"
            return dict(result, media=None, candidates=None, teacher_only=None)
        return dict(result, media=media, candidates=selected(self.candidates),
                    teacher_only=selected(self.teacher_only))


def bindings(database: Path):
    if not database.is_file() or database.resolve() != database:
        raise ValueError("未找到可直接读取的本地库")
    refs = defaultdict(list)
    with closing(get_readonly_connection(database)) as conn:
        for row, note, filename, owner in conn.execute("""
            SELECT a.id, a.note_id, a.file_path, t.id FROM note_attachments a
            LEFT JOIN teacher_notes t ON t.id=a.note_id ORDER BY a.id
        """):
            if owner is None or not isinstance(filename, str) or not filename.startswith("data/attachments/"):
                raise ValueError("附件的观点或路径异常")
            rel = qa.relative_path(filename.removeprefix("data/attachments/"))
            refs[rel].append((row, note))
    return dict(refs)


def evidence(notes: Path, work: Path):
    """重新运行索引的只读判定，不把旧网页或某条历史声明当作当前终审凭据。"""
    output = notes / qq.INDEX
    if output.is_symlink() or work.is_symlink():
        raise ValueError("回执目录不能是链接")
    catalogue = qq.Catalogue(notes, output)
    catalogue.collect()
    seals, _ = qq.final_proofs(notes, work, output)
    payload = catalogue.payload(seals)
    states, sources = defaultdict(set), defaultdict(list)
    for row in payload["rows"]:
        day = row["day"]
        states[day].add(row["status"])
        if row["file"]:
            href = unquote(row["file"], errors="strict")
            prefix = f"../{day}/"
            if not href.startswith(prefix):
                raise ValueError("QQ 索引原件路径越界")
            rel = qa.relative_path(href.removeprefix(prefix))
            sources[f"{day}/{rel}"].append((row["group"], row["time"], row["order"], row["mode"],
                                             row["status"], row["proof"] or "", *row["receipts"]))
    approved = {}
    # 回执损坏时其条目可能根本未进入 rows。不能仅检查能解析出的已终审部分。
    rejected = {record["day"] for record in payload["days"] if record["notices"]}
    for day, values in sorted(states.items()):
        if day in rejected or values != {"已终审"}:
            continue
        try:
            proof = qa.verify(notes / day)
        except (qa.ArchiveError, OSError):
            rejected.add(day)
            continue
        entries, records, drift = seals[day]
        if drift or not any(record[0] == proof["manifest_sha256"] for record in records):
            rejected.add(day)
            continue
        approved[day] = entries
    return sources, approved, sorted(rejected), Counter(r["status"] for r in payload["rows"])


def _fail(error):
    raise error


def _snapshot(roots, work):
    """终审、清单和未入选文件也可能影响整日资格，须在查证之前记录。"""
    stamps = {}
    for folder in roots.values():
        for directory, dirs, files in os.walk(folder, onerror=_fail, followlinks=False):
            dirs.sort()
            parent = Path(directory)
            stamps[parent] = qa.stamp(parent.lstat())
            for name in sorted(files):
                path = parent / name
                stamps[path] = qa.stamp(path.lstat())
    for path in work.glob("qq-*/independent/final-readback.json"):
        if path.resolve() == path:
            stamps[path] = qa.stamp(path.lstat())
    return stamps


def _same(a: Path, b: Path) -> bool:
    with a.open("rb") as first, b.open("rb") as second:
        while chunk := first.read(1024 * 1024):
            if second.read(len(chunk)) != chunk:
                return False
        return not second.read(1)


def classify(entries, approved, as_of):
    """所有目录合并后才判年龄和冲突，按日期查询不能绕开其他路径的约束。"""
    versions, groups = defaultdict(set), defaultdict(list)
    for entry in entries:
        name = unicodedata.normalize("NFC", Path(entry.relative).name).casefold()
        versions[entry.day, name].add(entry.sha256)
        groups[entry.sha256].append(entry)
    conflicts = [values for values in versions.values() if len(values) > 1]
    blocked = set().union(*conflicts)

    def eligible(entry):
        if not qq.day_id(entry.day) or (as_of - date.fromisoformat(entry.day)).days <= 30:
            return False
        if entry.source == "attachments":
            return bool(entry.links)
        rel = entry.relative.partition("/")[2]
        return bool(entry.origins and approved.get(entry.day, {}).get(rel) == entry.sha256)

    selected, review = [], []
    for digest, group in groups.items():
        if digest in blocked or not all(map(eligible, group)):
            continue
        target = selected if any(e.source == "tradeNote" for e in group) else review
        target.extend(group)
    return selected, review, len(conflicts)


def inventory(notes: Path, attachments: Path, database: Path, work: Path, *, as_of: date) -> Inventory:
    roots = {"tradeNote": qa.directory(notes), "attachments": qa.directory(attachments)}
    refs = bindings(database)
    stamps = _snapshot(roots, work)
    sources, approved, rejected, statuses = evidence(notes, work)
    entries, seen = [], {}
    found = set()
    skipped = Counter()
    for path in stamps:
        if not path.is_relative_to(notes) and not path.is_relative_to(attachments):
            continue
        info = path.lstat()
        if stat.S_ISDIR(info.st_mode):
            continue
        if not stat.S_ISREG(info.st_mode) or not info.st_size or info.st_nlink != 1:
            skipped["not_regular_or_empty"] += 1
            continue
        teacher = path.is_relative_to(attachments)
        source = "attachments" if teacher else "tradeNote"
        rel = path.relative_to(roots[source]).as_posix()
        if teacher:
            found.add(rel)
        if path.suffix.lower() not in MEDIA:
            continue
        qa.relative_path(rel)
        if path.resolve() != path:
            raise ValueError("清点期间媒体路径被替换")
        data = qa.fingerprint(path)
        digest = data["sha256"]
        if digest in seen and not _same(seen[digest], path):
            raise ValueError("同摘要文件内容冲突")
        seen.setdefault(digest, path)
        entries.append(Entry(source, rel, digest, data["bytes"], info.st_mtime_ns,
                             stat.S_IMODE(info.st_mode), tuple(refs.get(rel, ())) if teacher else (),
                             () if teacher else tuple(sources.get(rel, ()))))
    if refs != bindings(database) or _snapshot(roots, work) != stamps:
        raise ValueError("清点期间原目录、附件或引用发生变化")
    selected, review, conflicts = classify(entries, approved, as_of)
    missing = len(refs.keys() - found)
    if missing:
        selected, review = [], []
    teachers = dict(rows=sum(map(len, refs.values())), paths=len(refs), missing=missing,
                    unbound=len(found - refs.keys()), notes=len({n for v in refs.values() for _, n in v}))
    return Inventory(entries, selected, review, dict(
        status="partial" if missing or rejected else "inspected",
        as_of=as_of.isoformat(), teacher=teachers, qq_statuses=dict(statuses),
        verified_days=sorted(approved), failed_days=rejected, conflict_groups=conflicts,
        excluded=dict(skipped)))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    commands = parser.add_subparsers(dest="action", required=True)
    view = commands.add_parser("inventory", help="只读清点本地媒体与全部引用", allow_abbrev=False)
    view.add_argument("--date", type=date.fromisoformat, help="仅筛选媒体、候选及老师独有的统计。来源、日期清单与引用审计始终覆盖全局")
    play = commands.add_parser("rehearse", help="仅使用临时目录中的合成样本", allow_abbrev=False)
    for command in (view, play):
        command.add_argument("--input-by", required=True, choices=["USER"])
    args = parser.parse_args(argv)
    try:
        if args.action == "inventory":
            today = datetime.now(ZoneInfo("Asia/Shanghai")).date()
            result = inventory(qq.HOME, ROOT / "data/attachments", ROOT / "data/trade.db",
                               ROOT / "tmp", as_of=today).summary(args.date.isoformat() if args.date else None)
        else:
            from tools.course_media_offline import rehearse
            result = rehearse()
    except (OSError, ValueError, RuntimeError, sqlite3.Error, KeyError, TypeError) as exc:
        result = dict(status="blocked", reason=type(exc).__name__, external_transfer_allowed=False)
    print(json.dumps(dict(result, action=args.action, input_by=args.input_by), ensure_ascii=False))
    return {"blocked": 2, "partial": 3, "missing_data": 4}.get(result["status"], 0)


if __name__ == "__main__":
    sys.exit(main())
