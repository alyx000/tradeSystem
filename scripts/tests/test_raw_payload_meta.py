"""版本化 source_meta_json（v1/v2）构造与消费者严格校验测试。"""
from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from providers.adj_factor_evidence import interface_factors
from providers.base import DataResult
from providers.margin_detail import SOURCE as MARGIN_SOURCE, _receipt
from providers.raw_payload_meta import (
    META_VERSION,
    build_compact_source_meta,
    canonical_sha256,
    verify_meta_matches_rows,
)
from services.margin_detail_refresh import _verified

SHANGHAI = ZoneInfo("Asia/Shanghai")


def _adj_receipt_db(path, meta):
    rows = [{"ts_code": "000001.SZ", "trade_date": "20260629", "adj_factor": 2.5}]
    params = {"trade_date": "20260629"}
    payload = {
        "biz_date": "2026-06-29",
        "interface_name": "adj_factor",
        "provider": "tushare:adj_factor",
        "params": params,
        "rows": rows,
        "summary": {"row_count": len(rows)},
    }
    payload_json = json.dumps(payload, ensure_ascii=False, sort_keys=True)
    payload_hash = hashlib.sha256(payload_json.encode("utf-8")).hexdigest()
    values = {
        "id": 77,
        "interface_name": "adj_factor",
        "provider": payload["provider"],
        "stage": "post_core",
        "raw_table": "raw_adj_factor",
        "status": "success",
        "target_date": payload["biz_date"],
        "biz_date": payload["biz_date"],
        "payload_json": payload_json,
        "payload_hash": payload_hash,
        "params_json": json.dumps(params),
        "row_count": len(rows),
        "source_meta_json": json.dumps(meta, ensure_ascii=False),
        "inserted_at": "2026-06-29 12:00:00",
    }
    with sqlite3.connect(path) as conn:
        conn.execute("CREATE TABLE raw_interface_payloads (" + ", ".join(values) + ")")
        conn.execute(
            "INSERT INTO raw_interface_payloads VALUES (" + ",".join("?" for _ in values) + ")",
            tuple(values.values()),
        )
    return rows, payload_hash


def _margin_row(meta_builder):
    day = "2026-11-27"
    rows = [
        {"ts_code": code, "trade_date": "20261127", "rzmre": 100}
        for code in ("600000.SH", "000001.SZ", "920001.BJ")
    ]
    payload = {
        "biz_date": day,
        "interface_name": "margin_detail",
        "provider": MARGIN_SOURCE,
        "params": {"trade_date": "20261127"},
        "rows": rows,
        "summary": {"row_count": len(rows)},
    }
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True)
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()
    note = json.dumps(_receipt(rows, day, [len(rows), 0]), ensure_ascii=False)
    meta = meta_builder(rows, digest, note)
    return (
        {
            "status": "success",
            "provider": MARGIN_SOURCE,
            "row_count": len(rows),
            "payload_json": raw,
            "payload_hash": digest,
            "source_meta_json": json.dumps(meta, ensure_ascii=False),
        },
        day,
        datetime(2026, 11, 30, 20, 0, tzinfo=SHANGHAI),
    )


def test_build_compact_source_meta_omits_data_and_marks_dict_normalization():
    list_rows = [{"ts_code": "000001.SZ", "close": 11.2}]
    list_meta = build_compact_source_meta(
        DataResult(list_rows, "tushare:daily_basic"),
        list_rows,
        "hash-list",
        {"request": {"trade_date": "20261218"}, "snapshot_date": "2026-12-18"},
    )
    assert "data" not in list_meta
    assert list_meta["meta_version"] == META_VERSION
    assert list_meta["raw_data_type"] == "list"
    assert list_meta["normalized_rows_equal_raw"] is True
    assert list_meta["raw_data_sha256"] == canonical_sha256(list_rows)
    assert list_meta["payload_hash"] == "hash-list"

    raw_dict = {"rz_balance": 12345}
    dict_meta = build_compact_source_meta(
        DataResult(raw_dict, "tushare:margin"),
        [raw_dict],
        "hash-dict",
        {"request": {"trade_date": "20261218"}, "snapshot_date": "2026-12-18"},
    )
    assert "data" not in dict_meta
    assert dict_meta["raw_data_type"] == "dict"
    assert dict_meta["normalized_rows_equal_raw"] is False
    assert dict_meta["raw_data_sha256"] == canonical_sha256(raw_dict)
    assert verify_meta_matches_rows(dict_meta, [raw_dict], "hash-dict") is False


@pytest.mark.parametrize(
    "case,expected",
    [
        ("v1_valid", True),
        ("v1_missing_data", False),
        ("v1_mismatch", False),
        ("v2_valid", True),
        ("v2_has_data_key", False),
        ("v2_bad_payload_hash", False),
        ("v2_bad_raw_sha", False),
        ("v2_not_equal_flag", False),
        ("v2_non_list_type", False),
        ("v2_float_version", False),
        ("v2_missing_query", False),
        ("v2_wrong_query_date", False),
        ("mixed_v1_and_v2_fields", False),
        ("unknown_version", False),
    ],
)
def test_adj_factor_and_margin_detail_verify_v1_and_v2_strictly(tmp_path, case, expected):
    def make_meta(rows, source, digest, fetched_at, day, note=""):
        if case == "v1_valid":
            return {"source": source, "data": rows, "fetched_at": fetched_at, "note": note}
        if case == "v1_missing_data":
            return {"source": source, "fetched_at": fetched_at, "note": note}
        if case == "v1_mismatch":
            return {"source": source, "data": [], "fetched_at": fetched_at, "note": note}
        meta = build_compact_source_meta(
            DataResult(rows, source, fetched_at=fetched_at, note=note),
            rows,
            digest,
            {"request": {"trade_date": day.replace("-", "")}, "snapshot_date": day},
        )
        if case == "v2_has_data_key":
            meta["data"] = rows
        elif case == "v2_bad_payload_hash":
            meta["payload_hash"] = "wrong"
        elif case == "v2_bad_raw_sha":
            meta["raw_data_sha256"] = "wrong"
        elif case == "v2_not_equal_flag":
            meta["normalized_rows_equal_raw"] = False
        elif case == "v2_non_list_type":
            meta["raw_data_type"] = "dict"
        elif case == "v2_float_version":
            meta["meta_version"] = 2.0
        elif case == "v2_missing_query":
            meta.pop("query", None)
        elif case == "v2_wrong_query_date":
            meta["query"] = {"request": {"trade_date": "20200101"}, "snapshot_date": "2020-01-01"}
        elif case == "mixed_v1_and_v2_fields":
            meta.pop("meta_version", None)
            meta["data"] = rows
            meta["raw_data_sha256"] = "wrong"
        elif case == "unknown_version":
            meta["meta_version"] = 99
        return meta

    adj_rows = [{"ts_code": "000001.SZ", "trade_date": "20260629", "adj_factor": 2.5}]
    adj_payload = {
        "biz_date": "2026-06-29",
        "interface_name": "adj_factor",
        "provider": "tushare:adj_factor",
        "params": {"trade_date": "20260629"},
        "rows": adj_rows,
        "summary": {"row_count": len(adj_rows)},
    }
    adj_hash = hashlib.sha256(
        json.dumps(adj_payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
    ).hexdigest()
    adj_db = tmp_path / f"{case}.db"
    _adj_receipt_db(
        adj_db,
        make_meta(adj_rows, "tushare:adj_factor", adj_hash, "2026-06-29T20:00:00", "2026-06-29"),
    )
    values, origin = interface_factors("2026-06-29", "2026-12-04", adj_db)
    assert bool(values) is expected
    if expected:
        assert values == {"000001.SZ": 2.5} and "#77/sha256=" in origin

    margin_row, day, as_of = _margin_row(
        lambda rows, digest, note: make_meta(
            rows, MARGIN_SOURCE, digest, "2026-11-27T20:00:00+08:00", day="2026-11-27", note=note
        )
    )
    assert (_verified(margin_row, day, as_of) is not None) is expected


@pytest.mark.parametrize(
    "raw,normalized",
    [
        ([True], [1]),
        ([1], [1.0]),
        ([-0.0], [0.0]),
    ],
)
def test_build_compact_source_meta_distinguishes_python_equal_json_types(raw, normalized):
    meta = build_compact_source_meta(
        DataResult(raw, "fake:types"),
        normalized,
        "hash-types",
        {"request": {}, "snapshot_date": "2026-12-18"},
    )
    assert meta["raw_data_sha256"] == canonical_sha256(raw)
    assert meta["raw_data_sha256"] != canonical_sha256(normalized)
    assert meta["normalized_rows_equal_raw"] is False


def test_corrupted_margin_detail_meta_is_not_preserved_on_identical_reingest():
    from providers.margin_detail import preserve_previous_rows

    row, day, _ = _margin_row(
        lambda rows, digest, note: build_compact_source_meta(
            DataResult(rows, MARGIN_SOURCE, fetched_at="2026-11-27T20:00:00+08:00", note=note),
            rows,
            digest,
            {"request": {"trade_date": "20261127"}, "snapshot_date": "2026-11-27"},
        )
    )
    rows = json.loads(row["payload_json"])["rows"]
    good_meta = json.loads(row["source_meta_json"])
    assert preserve_previous_rows(row["payload_json"], row["payload_hash"], row["source_meta_json"], rows, day) is True

    for mutator in (
        lambda m: m.__setitem__("raw_data_sha256", "wrong"),
        lambda m: m.pop("payload_hash", None),
        lambda m: m.__setitem__("meta_version", 99),
        lambda m: m.__setitem__("data", rows),
        lambda m: m.__setitem__("query", {"request": {"trade_date": "20200101"}, "snapshot_date": "2020-01-01"}),
    ):
        bad = dict(good_meta)
        mutator(bad)
        assert preserve_previous_rows(
            row["payload_json"], row["payload_hash"], json.dumps(bad, ensure_ascii=False), rows, day
        ) is False
