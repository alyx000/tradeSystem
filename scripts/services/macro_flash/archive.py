"""快讯重放与题材催化共用的归档读取约束。"""
from datetime import datetime
from hashlib import sha256
import json
from pathlib import Path

from services.macro_flash import collector


SCHEMA_VERSION = 2


def read_verified_file(directory: Path, manifest: dict, key: str, name: str) -> bytes:
    """读取并校验约定文件，调用方直接使用本次校验过的内容。"""
    path = directory / name
    if path.is_symlink():
        raise ValueError("宏观快讯归档文件不能为符号链接")
    content = path.read_bytes()
    record = manifest["files"][key]
    if record != {"path": name, "sha256": sha256(content).hexdigest()}:
        raise ValueError("宏观快讯归档路径或哈希不符")
    return content


def read_verified_raw(directory: Path, manifest: dict) -> dict:
    raw = json.loads(read_verified_file(directory, manifest, "flash_raw", "flash_raw.json"))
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
