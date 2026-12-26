"""新版复盘题材标题的盘中补充核对。不能代替事前冻结和排名。"""

import pytest
from services.course_0812 import groups, market, report
from services.intraday_events.limit_down_book import _write

DAY, PREV = "2026-12-14", "2026-12-11"
BODY = """#### 8）风格
##### 1. 不纳入
- **连板梯队**：丙股
#### 9）题材分组（示例）
##### 1. 组合甲／乙（细分一／二）⬆️
- **核心催化**：丙股
- **连板梯队**：**2 板** 甲股（对照丙股）
- **首板与领涨（≥+3%）**：**乙股 +6%**、同名、不是丙股
- **分化或核杀**：丙股
##### 2. 组合丙 ⬇️
- **连板梯队**：**丙股**、甲股
#### 10）其他
##### 1. 不收录
- **首板与领涨**：甲股
"""
NAMES = {"甲股": ["a"], "乙股": ["b"], "丙股": ["c"], "同名": ["x", "y"]}


def test_only_numbered_headings_and_named_rows():
    assert groups.named(BODY, NAMES) == {
        "组合甲／乙（细分一／二）": {"a": "甲股", "b": "乙股"},
        "组合丙": {"a": "甲股", "c": "丙股"},
    }
    assert not groups.named(BODY.replace("题材分组", "主观复盘"), NAMES)
    with pytest.raises(ValueError):
        groups.named(BODY + BODY, NAMES)


def test_markdown_names_width_height_and_collision():
    section = "#### 题材分组\n##### 1. 组合\n- **连板梯队**：3 板甲股、乙股A、丙股A、同名"
    names = {**NAMES, "乙股Ａ": ["b"], "丙股A": ["d"], "丙股Ａ": ["e"]}
    assert groups.named(section, names) == {"组合": {"a": "甲股", "b": "乙股Ａ"}}


@pytest.fixture
def missed(tmp_path, monkeypatch):
    folder = tmp_path / "theme-intraday-breadth"
    failure = {
        "schema": market.THEME_SCHEMA,
        "trade_date": DAY,
        "previous_date": PREV,
        "status": "source_failed",
        "groups": {},
        "gaps": ["前夜选题未核验：前夜复盘没有可核验的跟踪题材或题材分组标题"],
    }
    roster = dict(failure, prepared_at=DAY + "T09:42:04+08:00", purpose="preopen_members")
    _write(folder / "rosters" / (DAY + ".json"), roster)
    _write(folder / "live" / DAY / "0942.json", failure)
    entry = {
        "meta": {
            "date": PREV,
            "recorded_at": "2026-12-13T22:30:00+08:00",
            "source_sha256": "a" * 64,
            "supplement_sha256": "b" * 64,
        },
        "raw": "无额外指令",
        "sections": {"固定对象跨日反馈": BODY, "次日具体条件": "观察"},
    }

    def before(path, at):
        assert path.name == PREV and at == market.stamp(DAY, "09:15")
        return entry, {}, []

    monkeypatch.setattr(groups, "load_entry_before", before)
    monkeypatch.setattr(groups, "_previous_market", lambda *a: ({}, {}, NAMES, {"identity_sha256": "c" * 64}))
    q = {
        "source": "sina",
        "batch": "sample",
        "sha256": "d" * 64,
        "captured_at": DAY + "T09:42:06+08:00",
        "scheduled_at": DAY + "T09:42:00+08:00",
        "stocks": {"a": {"price": 11, "pre_close": 10}},
    }

    def batches(root, day, codes, slots):
        assert day == DAY and codes == {"a", "b", "c"} and slots == {582}
        return {582: q}, []

    monkeypatch.setattr(groups.breadth, "batches", batches)
    return roster, entry, q


def test_observation_never_ranks_or_replaces_preopen(missed, tmp_path):
    supplement = groups.observe(None, tmp_path, DAY, PREV, "09:50")
    assert supplement["status"] == "partial" and supplement["slot"] == "09:42"
    assert "leaders" not in supplement
    assert supplement["rows"][0]["price_valid"] == 1 and supplement["rows"][0]["expected"] == 2
    assert supplement["rows"][0]["median_pct"] == 10
    part = {"supplemental_groups": supplement}
    assert "盘中补核" in report.indices_panel(part, "09:50")
    assert not market.fresh_events(part, "09:50")
    with pytest.raises((ValueError, KeyError)):
        market.snapshot(tmp_path, DAY, PREV, "09:50", set())


@pytest.mark.parametrize(
    "bad",
    ["explicit", "wrong_date", "late", "different_slot", "valid_freeze", "bad_hash", "different_failure"],
)
def test_no_heading_recovery_if_inputs_invalid(missed, tmp_path, bad):
    roster, entry, q = missed
    path = tmp_path / "theme-intraday-breadth" / "rosters" / (DAY + ".json")
    if bad == "explicit":
        entry["raw"] = "次日跟踪题材：无"
    elif bad == "wrong_date":
        entry["meta"]["date"] = DAY
    elif bad == "late":
        q["captured_at"] = DAY + "T09:50:10+08:00"
    elif bad == "different_slot":
        q["scheduled_at"] = DAY + "T09:32:00+08:00"
    elif bad == "bad_hash":
        path.write_text(path.read_text().replace("source_failed", "changed"))
    else:
        roster.update({"status": "complete"} if bad == "valid_freeze" else {"gaps": ["other"]})
        _write(path, roster)
    with pytest.raises((ValueError, KeyError)):
        groups.observe(None, tmp_path, DAY, PREV, "09:50")
