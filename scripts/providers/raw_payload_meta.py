"""原始回包 source_meta_json 的版本化构造与严格校验（兼容 v1/v2）。"""
from __future__ import annotations

import hashlib
import json
from typing import Any

from providers.base import DataResult

META_VERSION = 2
_V2_SPECIFIC_KEYS = frozenset(
    {"raw_data_type", "normalized_rows_equal_raw", "raw_data_sha256", "payload_hash"}
)


def canonical_sha256(value: Any) -> str:
    encoded = json.dumps(value, ensure_ascii=False, sort_keys=True).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _raw_data_type(data: Any) -> str:
    if data is None:
        return "none"
    if isinstance(data, list):
        return "list"
    if isinstance(data, dict):
        return "dict"
    return type(data).__name__


def build_compact_source_meta(
    result: DataResult,
    rows: list[Any],
    payload_hash: str,
    query: dict[str, Any],
) -> dict[str, Any]:
    """构造不含重复 data 数组的 v2 元信息，并绑定原始数据与 payload 摘要。"""
    raw = result.data
    meta = result.to_dict()
    meta.pop("data", None)
    raw_sha = canonical_sha256(raw)
    if isinstance(raw, list):
        equal_raw = raw is rows or raw_sha == canonical_sha256(rows)
    else:
        equal_raw = False
    meta["meta_version"] = META_VERSION
    meta["raw_data_type"] = _raw_data_type(raw)
    meta["normalized_rows_equal_raw"] = equal_raw
    meta["raw_data_sha256"] = raw_sha
    meta["payload_hash"] = payload_hash
    meta["query"] = query
    return meta


def verify_meta_matches_rows(
    meta: Any,
    rows: Any,
    payload_hash: str,
    *,
    require_list: bool = True,
) -> bool:
    """校验 source_meta_json 与归一化 rows 一致；缺键、混版或未知版本一律拒绝。"""
    if not isinstance(meta, dict) or not isinstance(rows, list):
        return False
    if "meta_version" not in meta:
        if meta.keys() & _V2_SPECIFIC_KEYS:
            return False
        return "data" in meta and meta["data"] == rows
    version = meta.get("meta_version")
    if type(version) is not int or version != META_VERSION:
        return False
    if "data" in meta:
        return False
    if not isinstance(meta.get("query"), dict):
        return False
    if meta.get("payload_hash") != payload_hash:
        return False
    if require_list and meta.get("raw_data_type") != "list":
        return False
    if meta.get("normalized_rows_equal_raw") is not True:
        return False
    recorded_sha = meta.get("raw_data_sha256")
    if not isinstance(recorded_sha, str) or not recorded_sha:
        return False
    return recorded_sha == canonical_sha256(rows)
