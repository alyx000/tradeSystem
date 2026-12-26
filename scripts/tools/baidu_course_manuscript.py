"""Archive an exact text copy from the Baidu Netdisk video manuscript panel."""

import argparse
import fcntl
import hashlib
import json
import os
import re
import tempfile
from datetime import datetime
from pathlib import Path, PurePosixPath
from zoneinfo import ZoneInfo

SHANGHAI = ZoneInfo("Asia/Shanghai")
ROOT = Path.home() / "tradeNote" / "\u7f51\u76d8\u8bfe\u7a0b\u6587\u7a3f"
REMOTE_FOLDER = "/\u6211\u7684\u8d44\u6e90"
ALLOWED_REMOTE_FOLDERS = (
    REMOTE_FOLDER, "/财经/2023.8.12鞠磊线下课", "/财经/2023.4.8鞠磊线下课", "/财经/2024.3.23鞠磊线下课",
)
MANUSCRIPT = "\u6587\u7a3f.md"
RECEIPT = "\u56de\u6267.json"
SCHEMA = "baidu-course-manuscript.v1"
TIMECODE = re.compile(r"(?m)^\s*\[?\d{1,3}:\d{2}(?::\d{2})?(?:[,.]\d{1,3})?(?=\s|\]|\s*-->)")
# 与文稿面板 JS 的 /\s+/gu 一致。Python 的 \s 不含 BOM，另含 U+0085、U+001C–001F。
PANEL_SPACE = re.compile(r"[\t-\r \u00a0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000\ufeff]+")


def read_manuscript(path):
    if path.is_symlink() or not path.is_file() or path.suffix.lower() not in {".txt", ".md"}:
        raise ValueError("expected a regular UTF-8 text capture")
    with path.open("rb") as stream:
        data = stream.read(8 * 1024 * 1024 + 1)
    if len(data) > 8 * 1024 * 1024:
        raise ValueError("text capture exceeds the archive limit")
    # 仅解析时忽略文件签名。落盘和 SHA-256 始终使用未经处理的原始字节。
    text = data.decode("utf-8-sig")
    if "\x00" in text or not text.strip() or PANEL_SPACE.fullmatch(text):
        raise ValueError("text capture is empty or invalid")
    return data, text


def visible_text_identity(text):
    return _fingerprint(PANEL_SPACE.sub("", text))


def _fingerprint(packed):
    value = 2166136261
    for char in packed:
        value = ((value ^ ord(char)) * 16777619) & 0xFFFFFFFF
    return len(packed), value


def local_time(epoch):
    return None if epoch is None else datetime.fromtimestamp(epoch, SHANGHAI).isoformat()


def package_path(root, source_path, file_id, created):
    path = PurePosixPath(source_path)
    if (not re.fullmatch(r"[1-9][0-9]{0,19}", file_id)
            or str(path.parent) not in ALLOWED_REMOTE_FOLDERS or str(path) != source_path
            or path.suffix.lower() not in {".mp4", ".mov", ".mkv", ".m4v", ".webm", ".avi"}
            or re.search(r"[\\\x00-\x1f\x7f]", path.name) or not path.stem.strip()):
        raise ValueError("expected a named video directly under the authorized Netdisk folder")
    if type(created) is not int or created <= 0:
        raise ValueError("Netdisk server creation time is required")
    day = datetime.fromtimestamp(created, SHANGHAI).date().isoformat()
    return root / day / f"{path.stem[:48]}__{file_id}"


def digest(data):
    return hashlib.sha256(data).hexdigest()


def result(directory, record, status):
    return dict(status=status, manuscript=str(directory / MANUSCRIPT), receipt=str(directory / RECEIPT),
                file_id=record["source"]["file_id"], characters=record["capture"]["characters"],
                paragraphs=record["capture"]["paragraphs"], sha256=record["capture"]["sha256"])


def _matches_capture(capture, text, identity):
    return (capture["characters"] == len(text)
            and capture["paragraphs"] == sum(bool(line.strip()) for line in text.splitlines())
            and capture["matched_panel_identity"] == list(identity))


def _read_verified(directory):
    pointer = directory / RECEIPT
    if directory.is_symlink() or pointer.is_symlink() or not pointer.is_file():
        raise ValueError("no completed receipt at this package")
    record = json.loads(pointer.read_text(encoding="utf-8"))
    data, text = read_manuscript(directory / MANUSCRIPT)
    if not isinstance(record, dict):
        raise ValueError("invalid receipt")
    capture = record["capture"]
    if (record.get("schema") != SCHEMA or record.get("status") != "ready"
            or capture["sha256"] != digest(data) or capture["bytes"] != len(data)):
        raise ValueError("the manuscript no longer matches its receipt")
    identity = visible_text_identity(text)
    if not _matches_capture(capture, text, identity):
        # 早期 v1 将 BOM 计入正文并按 Python 空白规则生成指纹。仅读取，不迁移。
        legacy = data.decode("utf-8")
        if not _matches_capture(capture, legacy, _fingerprint(re.sub(r"\s+", "", legacy))):
            raise ValueError("the manuscript no longer matches its receipt")
    source = record["source"]
    if (record["archive_date"] != directory.parent.name
            or source["filename"] != PurePosixPath(source["path"]).name
            or source["netdisk_saved_at"] != local_time(source["server_ctime"])
            or not record["input_by"].strip()
            or any(type(source[k]) is not int or source[k] <= 0 for k in ("size_bytes", "duration_seconds"))):
        raise ValueError("invalid manuscript source metadata")
    if directory != package_path(directory.parent.parent, source["path"], source["file_id"], source["server_ctime"]):
        raise ValueError("package location and source identity differ")
    return record, text, identity


def verify(directory):
    return _read_verified(directory)[0]


def find_existing(destination, file_id):
    if destination.parent.resolve() != destination.parent:
        raise ValueError("archive date directory traverses a symlink")
    matches = list(destination.parent.glob(f"*__{file_id}"))
    if len(matches) > 1:
        raise ValueError("more than one package matches this file ID and date")
    return matches[0] if matches else None


def _requested_checks(args, *, archiving=False):
    checks = []
    for key in ("source_size", "duration_seconds", "server_mtime"):
        value = getattr(args, key, None)
        if value is None and (not archiving or key == "server_mtime"):
            continue
        if type(value) is not int or value <= 0:
            raise ValueError(f"{key} 必须是正整数")
        checks.append(key)
    count = getattr(args, "panel_characters", None)
    fingerprint = getattr(args, "panel_fingerprint", None)
    if archiving or count is not None or fingerprint is not None:
        if (type(count) is not int or count <= 0
                or type(fingerprint) is not int or not 0 <= fingerprint <= 0xFFFFFFFF):
            raise ValueError("panel_characters 和 panel_fingerprint 须同时提供有效的字符数与 32 位指纹")
        checks.append("panel_identity")
    if getattr(args, "source_text", None) is not None:
        checks.append("source_text")
    return checks


def verify_request(directory, args, *, captured_text=None):
    record, text, identity = _read_verified(directory)
    source = record["source"]
    # 改名不改变身份。仅比较实际提供的版本证据，缺少历史基线时不能宣称比对通过。
    expected = {"file_id": source["file_id"], "server_ctime": source["server_ctime"],
                "source_size": source["size_bytes"], "duration_seconds": source["duration_seconds"],
                "server_mtime": source.get("netdisk_modified_at")}
    for key, saved in expected.items():
        value = getattr(args, key, None)
        if value is None:
            continue
        if saved is None:
            raise ValueError(f"旧回执没有 {key}，无法核对本次版本")
        current = local_time(value) if key == "server_mtime" else value
        if current != saved:
            raise ValueError(f"{key} 与回执不符，请复核远端版本（source version），原档已保留")
    if captured_text is not None:
        if captured_text != text:
            raise ValueError("a different manuscript already exists for this file ID and date")
    else:
        if getattr(args, "panel_characters", None) is not None and (
                args.panel_characters, args.panel_fingerprint) != identity:
            raise ValueError("最新文稿面板与归档不符（panel），请复核")
        if getattr(args, "source_text", None) is not None and read_manuscript(args.source_text)[1] != text:
            raise ValueError("最新复制的文稿与归档不符（source_text），请复核")
    return record


def inspect_existing(args):
    checks = _requested_checks(args)
    target = package_path(args.archive_root, args.source_path, args.file_id, args.server_ctime)
    destination = find_existing(target, args.file_id)
    if destination is None:
        return dict(status="missing", file_id=args.file_id)
    return dict(result(destination, verify_request(destination, args), "verified"), remote_checks=checks)


def archive(args):
    raw, text = read_manuscript(args.source_text)
    _requested_checks(args, archiving=True)
    panel = visible_text_identity(text)
    if panel != (args.panel_characters, args.panel_fingerprint):
        raise ValueError("clipboard text does not match the full manuscript shown by Netdisk")
    if not args.input_by.strip():
        raise ValueError("必须提供归档请求者")
    dest = package_path(args.archive_root, args.source_path, args.file_id, args.server_ctime)
    if dest.parent.resolve() != dest.parent:
        raise ValueError("archive date directory traverses a symlink")
    dest.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    # Serialize competing captures of a renamed video before looking up the ID.
    fd = os.open(dest.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        return _publish(args, dest, raw, text, panel)
    finally:
        os.close(fd)


def _publish(args, dest, raw, text, panel):
    existing = find_existing(dest, args.file_id)
    if existing is not None:
        record = verify_request(existing, args, captured_text=text)
        return result(existing, record, "unchanged")
    paras = sum(bool(line.strip()) for line in text.splitlines())
    record = dict(
        schema=SCHEMA, status="ready", input_by=args.input_by,
        archived_at=datetime.now(SHANGHAI).isoformat(timespec="seconds"),
        archive_date=dest.parent.name, archive_date_basis="netdisk_server_ctime_in_asia_shanghai",
        course_date=None,
        source=dict(file_id=args.file_id, path=args.source_path, filename=PurePosixPath(args.source_path).name,
                    size_bytes=args.source_size, duration_seconds=args.duration_seconds,
                    server_ctime=args.server_ctime, netdisk_saved_at=local_time(args.server_ctime),
                    netdisk_modified_at=local_time(args.server_mtime)),
        capture=dict(method="baidu_netdisk_official_manuscript_clipboard", original_video_downloaded=False,
                     media_sent_to_external_service=False, raw_verbatim=True, sha256=digest(raw), bytes=len(raw),
                     characters=len(text), paragraphs=paras,
                     timestamp_lines=len(TIMECODE.findall(text)), timestamp_basis="only_if_present_in_copied_text",
                     matched_panel_identity=list(panel), panel_match_rule="fnv1a32_over_nonspace_codepoints"),
        acceptance=dict(panel_text_matched=True, audio_word_accuracy_verified=False,
                        verified_stock_names_or_numbers=False, visual_content_transcribed=False,
                        business_database_written=False),
    )
    with tempfile.TemporaryDirectory(prefix=".manuscript-", dir=dest.parent) as work:
        staged = Path(work) / "package"
        staged.mkdir(mode=0o700)
        (staged / MANUSCRIPT).write_bytes(raw)
        (staged / RECEIPT).write_text(json.dumps(record, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        # A populated existing package cannot be replaced by rename.
        os.rename(staged, dest)
    return result(dest, verify(dest), "archived")


def main():
    cli = argparse.ArgumentParser(description="百度网盘课程文稿本地归档与核验，不访问网盘。")
    actions = cli.add_subparsers(required=True, dest="action")
    for action in ("archive", "verify"):
        writing = action == "archive"
        description = ("归档官方文稿原文及回执。" if writing else
                       "默认仅回读本地归档。提供本次取得的远端信息后逐项比对，结果见 remote_checks。")
        command = actions.add_parser(action, description=description)
        command.add_argument("--archive-root", default=ROOT, type=Path)
        command.add_argument("--source-path", required=True)
        command.add_argument("--file-id", required=True)
        command.add_argument("--server-ctime", required=True, type=int)
        command.add_argument("--source-size", required=writing, type=int, help="网盘视频大小（字节）")
        command.add_argument("--duration-seconds", required=writing, type=int, help="视频时长（秒）")
        command.add_argument("--server-mtime", type=int, help="网盘服务端修改时间（Unix 秒）")
        command.add_argument("--panel-characters", required=writing, type=int, help="面板非空白字符数，与指纹一起提供")
        command.add_argument("--panel-fingerprint", required=writing, type=int, help="完整面板指纹，与字符数一起提供")
        command.add_argument("--source-text", required=writing, type=Path, help="新复制的 UTF-8 文稿")
        if writing:
            command.add_argument("--input-by", required=True)
    args = cli.parse_args()
    args.archive_root = args.archive_root.absolute()
    os.umask(0o077)
    try:
        item = archive(args) if args.action == "archive" else inspect_existing(args)
    except (OSError, ValueError, KeyError, TypeError, OverflowError, AttributeError) as exc:
        cli.exit(2, f"manuscript archive: {exc}\n")
    print(json.dumps(item, ensure_ascii=False))


if __name__ == "__main__":
    main()
