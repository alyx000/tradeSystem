"""快讯重放与题材催化共用的归档读取约束。"""
from datetime import datetime
from hashlib import sha256
import json
import re
from pathlib import Path

from services.macro_flash import collector


SCHEMA_VERSION = 2


class ChecksumMismatch(ValueError):
    """文件可读且清单记录合法，实际内容摘要与清单不符。"""


def _read_file(directory: Path, manifest: dict, key: str, name: str) -> tuple[bytes, bool]:
    path = directory / name
    if path.is_symlink():
        raise ValueError("宏观快讯归档文件不能为符号链接")
    content = path.read_bytes()
    record = manifest["files"][key]
    if (not isinstance(record, dict) or set(record) != {"path", "sha256"}
            or record["path"] != name or not isinstance(record["sha256"], str)
            or not re.fullmatch(r"[0-9a-f]{64}", record["sha256"])):
        raise ValueError("宏观快讯归档文件记录无效")
    return content, record["sha256"] == sha256(content).hexdigest()


def read_verified_file(directory: Path, manifest: dict, key: str, name: str) -> bytes:
    """读取并校验约定文件，调用方直接使用本次校验过的内容。"""
    content, matches = _read_file(directory, manifest, key, name)
    if not matches:
        raise ChecksumMismatch("宏观快讯归档内容哈希不符")
    return content


def read_verified_raw(directory: Path, manifest: dict) -> dict:
    content, matches = _read_file(directory, manifest, "flash_raw", "flash_raw.json")
    raw = json.loads(content)
    version = manifest["schema_version"]
    if (type(version) is not int or version not in (1, SCHEMA_VERSION)
            or type(raw["schema_version"]) is not int or raw["schema_version"] != version
            or manifest["run_date"] != directory.name
            or any(manifest[k] != raw[k] for k in ("window_start", "window_end"))):
        raise ValueError("宏观快讯归档版本、窗口或事实日不符")
    start, end = (datetime.fromisoformat(raw[key]) for key in ("window_start", "window_end"))
    if (start.tzinfo or end.tzinfo or start >= end or end.date().isoformat() != directory.name
            or not isinstance(raw["items"], list)):
        raise ValueError("宏观快讯窗口或条目列表不符")
    ids = set()
    for item in raw["items"]:
        ts = collector._parse_item(item)
        if ts is None or str(item["id"]) in ids or not start <= ts <= end:
            raise ValueError("宏观快讯归档存在非法、重复或窗口外条目")
        ids.add(str(item["id"]))
    if version == 2:
        _check_receipt(manifest, raw, ids)
    # 只有元数据可核验、单纯摘要冲突时才允许普通采集修复。校验失败的原文绝不返回。
    if not matches:
        raise ChecksumMismatch("宏观快讯原文哈希不符")
    return raw


def _check_receipt(manifest: dict, raw: dict, ids: set[str]) -> None:
    coverage, summary = manifest["coverage"], manifest["summary"]
    if (raw["source_status"] != manifest["source_status"]
            or raw["source_status"] != summary["coverage"]
            or any(coverage[k] != manifest[k] for k in (
                "source_status", "window_count", "raw_count", "matched_count", "selected_count", "omitted_count"))
            or type(manifest["window_count"]) is not int or manifest["window_count"] != len(ids)
            or summary["input_count"] != len(ids)):
        raise ValueError("快讯采集状态或覆盖统计与原文不一致")
    matched = manifest["matched_count"]
    candidates = [str(c["id"]) for c in manifest["candidates"]]
    if len(candidates) != matched or len(set(candidates) & ids) != matched:
        raise ValueError("快讯候选与原文不一致")
    selected, omitted = manifest["selected_count"], manifest["omitted_count"]
    if coverage.get("plan_error"):
        if selected is not None or omitted is not None or raw["push_digest"] is not None:
            raise ValueError("计划失败的归档不能包含推送快照")
    elif (type(selected) is not int or type(omitted) is not int
          or min(selected, omitted) < 0 or selected + omitted != matched):
        raise ValueError("快讯计划展示数与命中数不符")
