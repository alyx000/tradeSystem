"""巨潮标题与选股候选的隔离验证。"""

import json
from datetime import date, datetime

import pytest
from services import selection_disclosures as src
from services import selection_risk as risk

DAY = "2026-01-12"


@pytest.mark.parametrize(
    "title,reason",
    [
        ("关于控股股东因非本公司事项被中国证监会立案调查", "历史立案"),
        ("关于公司收到立案告知书暨不存在重大违法强制退市情形", "历史立案"),
        ("关于实际控制人因涉嫌诈骗被公安机关立案侦查", "历史立案"),
        ("关于公司收到证监会调查通知书", "证券监管调查"),
        ("旧名关于公司及实际控制人被中国证监会立案调查的公告", "历史立案"),
        ("关于控股股东收到《立案告知书》的公告", "历史立案"),
        ("关于实控人被立案调查进展的公告", "历史立案"),
        ("关于收到中国证券监督管理委员会《立案告知书》的公告", "历史立案"),
        ("关于公司及相关人员受到深圳证券交易所公开谴责的公告", "公开谴责"),
        ("关于控股股东收到市场禁入决定书的公告", "市场禁入"),
        ("关于公司收到中国证监会行政处罚决定书", "行政处罚风险"),
        ("关于公司收到中国证监会立案告知书暨未收到行政处罚决定书", "历史立案"),
        ("关于公司涉嫌财务造假的公告", "财务造假或欺诈发行"),
    ],
)
def test_positive(title, reason):
    assert risk.history_reason(title) == reason


@pytest.mark.parametrize(
    "title",
    [
        "关于全资子公司实际控制人被立案调查",
        "关于公司因遭受合同诈骗收到立案告知书",
        "关于公司未收到中国证监会立案告知书",
        "关于控股股东子公司被立案调查",
        "关于子公司股票终止上市",
        "某某会计师事务所关于立案调查的说明",
        "关于公司未被中国证监会立案调查",
        "关于公司收到行政处罚决定书",
        "关于收到问询函的公告",
        "关于公司诉讼立案调查进展",
        "公司不存在被立案调查情形的承诺函",
        "关于持股5%以上股东收到立案通知书",
        "关于公司董事长被立案调查",
        "关于公司控股子公司被立案调查",
        "关于全资孙公司收到行政处罚决定书",
        "关于公司因合同诈骗报案收到立案告知书",
        "关于公司收到不予立案通知书",
        "关于公司是否存在财务造假的核查意见",
        "关于董事长因非本公司事项被立案调查",
        "关于公司收到环境局行政处罚决定书",
        "关于公司债券终止上市",
        "关于非控股股东被立案调查",
    ],
)
def test_negative(title):
    assert risk.history_reason(title) is None
    assert risk.delisting_reason(title) is None


def snapshot(tmp_path, monkeypatch, *rows):
    path = tmp_path / "risk.json"
    monkeypatch.setattr(risk, "PATH", path)
    events = [
        {"code": c, "time": d + "+08:00", "title": t, "id": str(i)}
        for i, (c, d, t) in enumerate(rows)
    ]
    path.write_text(
        json.dumps(
            {
                "events": events,
                "checked_at": DAY + "T20:00:00+08:00",
                "errors": {},
                "through": dict.fromkeys(src.HISTORY + src.RECENT, DAY),
            }
        )
    )


def test_point_in_time_and_reversal(tmp_path, monkeypatch):
    snapshot(
        tmp_path,
        monkeypatch,
        ("000001", "2004-01-01T12:00:00", "旧名关于公司被立案调查"),
        ("000001", "2026-01-11T12:00:00", "撤销退市风险警示"),
        ("000002", "2026-01-10T12:00:00", "公司股票可能被终止上市"),
        ("000002", "2026-01-11T12:00:00", "关于申请撤销退市风险警示"),
        ("000002", DAY + "T16:00:00", "关于撤销退市风险警示"),
        ("000003", DAY + "T16:00:00", "关于公司被立案调查"),
        ("000004", "2026-01-13T00:00:00", "关于公司被立案调查"),
    )
    morning = risk.SelectionRisk(DAY, "09:35")
    assert morning.excludes("000001.SZ", "新名")
    assert morning.excludes("SZ000002")
    assert not morning.excludes("000003")
    close = risk.SelectionRisk(DAY)
    assert close.keep(
        [
            {"stock_code": "000001"},
            {"code": "000002"},
            {"ts_code": "000003.SZ"},
            {"code": "000004"},
            {"code": "000005", "name": "*ST样本"},
        ]
    ) == [{"code": "000002"}, {"code": "000004"}]
    assert close.audit["excluded"]["000001"]["reason"] == "历史立案"
    assert close.audit["cninfo_status"] == "ok"
    assert close.audit["kaipanla"]["status"] == "missing_data"


def test_missing_is_not_clean():
    gate = risk.SelectionRisk(DAY)
    assert gate.audit["status"] == "missing_data"
    assert gate.excludes("000001", "退市样本")


def test_repeated_page(monkeypatch):
    stamp = int(datetime.fromisoformat(DAY + "T10:00:00+08:00").timestamp() * 1000)
    rows = [
        {
            "secCode": "000001",
            "announcementId": str(i),
            "announcementTime": stamp,
            "announcementTitle": "公司被立案调查",
        }
        for i in range(30)
    ]
    monkeypatch.setattr(src, "page", lambda *args: (60, rows))
    day = date.fromisoformat(DAY)
    with pytest.raises(ValueError, match="重复"):
        src.collect(None, "立案", day, day, {})


def test_partial_update_keeps_last_known_and_retries_gap(monkeypatch):
    def collect(session, term, start, end, events):
        assert str(start) == "2026-01-08"
        if term == "立案":
            raise ValueError("分页截断")

    monkeypatch.setattr(src, "collect", collect)
    old = {
        "events": [{"code": "000001", "id": "old", "time": DAY + "T00:00:00+08:00"}],
        "through": dict.fromkeys(src.HISTORY + src.RECENT, "2026-01-10"),
    }
    result = src.refresh(None, datetime.fromisoformat(DAY), old, "tester")
    assert (
        result["through"]["立案"] == "2026-01-10"
        and result["through"]["公开谴责"] == DAY
    )
    assert result["events"] == old["events"] and "立案" in result["errors"]


def test_opening_removed_before_minutes(tmp_path, monkeypatch):
    from tools import opening_large_bearish as opening

    snapshot(tmp_path, monkeypatch, ("000001", DAY + "T09:20:00", "关于公司被立案调查"))
    monkeypatch.setattr(opening, "opening_snapshot", lambda *a: {})
    monkeypatch.setattr(
        opening,
        "screen",
        lambda *a: ([{"code": "000001.SZ", "status": "minute_needed"}], [], 1),
    )
    monkeypatch.setattr(
        opening, "collect_minute", lambda *a: pytest.fail("不应请求分钟")
    )
    report = opening.replay(
        DAY, datetime.fromisoformat(DAY + "T09:40:00"), [], "historical"
    )
    assert report["items"] == [] and report["selection_risk"]["excluded"]["000001"]


@pytest.mark.parametrize(
    "body, expected",
    [
        ("公司被合同诈骗一案，符合刑事立案条件", "victim_or_civil"),
        ("公司向某市公安局报案，现已立案", "victim_or_civil"),
        ("公司董事长被公安机关立案调查", "uncertain"),
        ("因公司涉嫌信息披露违规，证监会决定对公司及时任董事长立案", "target"),
        ("因你公司涉嫌违法，决定对你公司立案", "target"),
    ],
)
def test_notice_subject(body, expected):
    assert src.notice_subject(body) == expected


def test_verified_subjects_replay_with_original_codes_and_times(tmp_path, monkeypatch):
    from tools.selection_risk import report

    decisions = src.reviewed_subjects()
    assert len(decisions) == 28
    doc = {
        "through": dict.fromkeys(src.HISTORY + src.RECENT, "2026-12-14"),
        "events": [],
    }
    for aid, item in decisions.items():
        doc["events"].append(
            {
                "id": aid,
                "title": item["title"],
                "time": item["date"] + "T12:00:00+08:00",
                "code": ""
                if aid in ("15662712", "15662559", "16610868")
                else item["code"],
                "pdf_sha256": item["sha256"],
            }
        )
    monkeypatch.setattr(src, "collect", lambda *args: None)
    now = datetime.fromisoformat("2026-12-14T23:00:00+08:00")
    doc = src.refresh(None, now, doc, "tester")
    assert src.refresh(None, now, doc, "tester") == doc
    snapshot(tmp_path, monkeypatch)
    risk.PATH.write_text(json.dumps(doc))
    gate = risk.SelectionRisk("2026-12-14")
    assert gate.audit["unresolved"] == 0
    assert len(gate.reviews) == 28
    assert sum(bool(r["reason"]) for r in gate.reviews) == 16
    assert set(gate.blocked) == {
        "600788",
        "600746",
        "000862",
        "600678",
        "300278",
        "601020",
        "600830",
        "002260",
        "002700",
        "002565",
        "300649",
        "600107",
        "002122",
        "002717",
    }
    assert gate.blocked["600746"]["reason"] == "公开谴责"
    assert gate.blocked["000862"]["reason"] == "行政处罚风险"
    assert not gate.excludes("600721")
    assert gate.excludes("300649.SZ")
    assert not risk.SelectionRisk("2024-02-01", "11:59").excludes("300649")
    assert risk.SelectionRisk("2024-02-01", "12:00").excludes("300649")
    assert "张孝清" in report(gate) and "1223394913.pdf" in report(gate)
    assert "1223394913.pdf" not in report(risk.SelectionRisk("2024-02-01"))
    early = risk.SelectionRisk("2006-03-26")
    assert not early.reviews and "银星能源" not in str(early.blocked)
    assert "subject_review" not in early.blocked["000862"]
    doc["events"][0]["subject_review"]["code"] = "000001"
    doc["events"][1]["subject_review"].pop("reason")
    doc["events"][2].pop("document_sha256")
    risk.PATH.write_text(json.dumps(doc))
    corrupted = risk.SelectionRisk("2026-12-14")
    assert corrupted.audit["unresolved"] == 3
    assert set(corrupted.blocked) == set(gate.blocked) - {"600788", "600746", "000862"}


@pytest.mark.parametrize("aid", ["15662712", "15662559", "16610868", "1223394913"])
def test_review_original_extension_and_sha(monkeypatch, aid):
    import hashlib
    from unittest.mock import MagicMock

    item = src.reviewed_subjects()[aid]
    event = {
        "id": aid,
        "code": item["code"] if aid == "1223394913" else "",
        "title": item["title"],
        "time": item["date"] + "T12:00:00+08:00",
    }
    session = MagicMock()
    session.get.return_value.__enter__.return_value.iter_content.return_value = [
        b"abc",
        b"def",
    ]
    now = datetime.fromisoformat("2026-12-14T23:00:00+08:00")
    assert not src._apply_review(session, event, item, now)
    assert "subject_review" not in event
    item["sha256"] = hashlib.sha256(b"abcdef").hexdigest()
    monkeypatch.setattr(src, "reviewed_subjects", lambda: {aid: item})
    src.verify_notices(session, {"row": event}, now)
    assert event["subject_review"] == item and event["subject"] == "target"
    assert session.get.call_args[0][0].endswith(aid + "." + item["extension"])
    src.verify_notices(
        None, {"row": event}, datetime.fromisoformat("2026-12-15T08:00:00+08:00")
    )
    assert event["reviewed_at"] == now.isoformat()


@pytest.mark.parametrize(
    "key,value",
    [
        ("id", "999"),
        ("time", "2024-02-02T00:00:00+08:00"),
        ("title", "同名更正公告"),
        ("code", "000001"),
        ("pdf_sha256", "0" * 64),
    ],
)
def test_review_does_not_transfer_to_changed_evidence(key, value):
    item = src.reviewed_subjects()["1219066536"]
    event = {
        "id": item["id"],
        "code": item["code"],
        "title": item["title"],
        "time": "2024-02-01T00:00:00+08:00",
        "subject": "uncertain",
        "verify_version": 2,
        "pdf_sha256": item["sha256"],
    }
    event[key] = value
    src.verify_notices(None, {"row": event})
    assert "subject_review" not in event and event["subject"] == "uncertain"


def test_independent_basis_after_victim_report(tmp_path, monkeypatch):
    snapshot(
        tmp_path,
        monkeypatch,
        ("000001", "2018-07-02T09:00:00", "关于公司收到《立案告知书》的公告"),
        ("000001", "2018-08-25T10:00:00", "关于收到中国证监会调查通知书的公告"),
    )
    doc = json.loads(risk.PATH.read_text())
    doc["events"][0]["subject"] = "victim_or_civil"
    risk.PATH.write_text(json.dumps(doc))
    assert not risk.SelectionRisk("2018-07-02").excludes("000001")
    assert (
        risk.SelectionRisk("2018-08-25").blocked["000001"]["reason"] == "证券监管调查"
    )


def test_report_escapes_public_text(tmp_path, monkeypatch):
    from tools.selection_risk import report

    snapshot(
        tmp_path,
        monkeypatch,
        ("000001", DAY + "T10:00:00", "关于公司被立案调查<script>test</script>"),
    )
    html = report(risk.SelectionRisk(DAY))
    assert "stockCode=000001&amp;announcementId=0" in html
    assert "&lt;script&gt;test" in html and "<script>test" not in html


def test_wide_range_does_not_retain_old_rows(tmp_path, monkeypatch):
    from tools import tgb_wide_range_notify as wide

    snapshot(tmp_path, monkeypatch, ("000001", DAY + "T09:20:00", "关于公司被立案调查"))
    original = "# 标题\n|甲公司 000001.SZ|值|\n|甲公司|数据|\n[判断] 甲公司，旧段落\n[判断] 甲公司：旧段落"
    receipt = {
        "status": "partial",
        "market_date": DAY,
        "run_date": DAY,
        "candidates": 1,
    }
    monkeypatch.setattr(wide, "checked_artifact", lambda *a, **k: original)
    monkeypatch.setattr(wide, "read_receipt", lambda *a, **k: receipt)
    monkeypatch.setattr(
        wide,
        "read_candidates",
        lambda *a, **k: {"000001.SZ": {"name": "甲公司", "code": "000001.SZ"}},
    )
    monkeypatch.setattr(
        wide, "comparison_baseline", lambda *a: (_ for _ in ()).throw(ValueError())
    )
    monkeypatch.setattr(wide, "observations", lambda *a: ({}, {}, ""))
    monkeypatch.setattr(wide, "membership_durations", lambda *a, **k: {})
    text = wide.plan(tmp_path, DAY, report=True)
    assert "甲公司" not in text and "风险剔除 1 只" in text
