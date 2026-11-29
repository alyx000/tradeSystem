"""回退计数沿用盘中回执，单列用到上一交易日五分钟回执基准的比较项。"""
from datetime import datetime, timedelta

import pytest

from services.index_volume_monitor.core import event_id
from services.index_volume_monitor.rules import INDEX_NAMES
from .test_index_volume_coverage import DAY, PREVIOUS, fallback_example, marker, moment, read_day, receipt


CODE = next(iter(INDEX_NAMES))


def receipt_backed(period):
    row = fallback_example(CODE, hm="09:45", period=period, kind="archive_only", stamp="09:47")
    for bar in row["data_origin"]["archive_rows"]:
        if bar["trade_time"][:10] == PREVIOUS:
            closed = datetime.fromisoformat(bar["trade_time"]).replace(tzinfo=moment("09:47").tzinfo)
            bar.update(source_kind="previous_receipt", code=CODE, source="eastmoney:index_5min",
                       event_id=event_id(CODE, 5, closed), receipt_sha256="a"*64,
                       captured_at=(closed + timedelta(minutes=3)).isoformat(),
                       archive=f"{PREVIOUS}/{closed:%H%M}-{'a'*32}.json")
    return row


def test_receipt_recovery_counts_each_period_once_across_retries(tmp_path, read_day):
    evaluations = [receipt_backed(5), receipt_backed(15)]
    errors = [f"{code}/{p}分钟: 请求失败" for code in INDEX_NAMES if code != CODE for p in (5, 15)]
    for number in (1, 2):
        receipt(tmp_path, "0945", "09:47", "partial", number, evaluations=evaluations, errors=errors,
                archive_fallback_observation=marker("09:45"))
    result = read_day("09:48")["archive_fallback"]
    assert result["receipt_baseline_checks"] == result["recovered_checks"] == 2
    assert result["receipt_baseline_by_index_period"] == {f"{CODE}/5分钟": 1, f"{CODE}/15分钟": 1}
    assert result["recovered_slots"] == 1


@pytest.mark.parametrize("damage", ["amount", "path", "date", "source", "code", "period", "rule",
                                    "digest", "kind", "late", "early", "unit"])
def test_broken_receipt_evidence_is_not_counted(tmp_path, read_day, damage):
    event = receipt_backed(15)
    bar = event["data_origin"]["archive_rows"][0]
    changes = {"amount": {"amount": "133.7"}, "path": {"archive": bar["archive"].replace("0945", "0940")},
               "date": {"trade_time": f"{DAY} 09:45"}, "code": {"code": "000688.SH"},
               "source": {"source": "other"}, "period": {"event_id": bar["event_id"].replace(":5:", ":15:")},
               "rule": {"event_id": "another-rule"}, "kind": {"source_kind": "misc"},
               "digest": {"receipt_sha256": "invalid"},
               "late": {"captured_at": f"{PREVIOUS}T09:51:00+08:00"},
               "early": {"captured_at": f"{PREVIOUS}T09:45:01+08:00"},
               "unit": {"amount_unit": "万元"}}
    bar.update(changes[damage])
    receipt(tmp_path, "0945", "09:47", "partial", 1, evaluations=[event],
            archive_fallback_observation=marker("09:45"))
    result = read_day("09:48")["archive_fallback"]
    assert result["evidence_states"]["invalid_evidence"] == 1
    assert result["receipt_baseline_checks"] is None and result["recovered_checks"] is None
