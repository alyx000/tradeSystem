"""Exercise the daily report's missing-data and publication boundaries."""

from datetime import datetime
from pathlib import Path
import subprocess
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "automations"))
import kaipanla_daily as daily


def quote(pct, status="observed"):
    return {"name": "样本", "category": "化工", "pct": pct, "status": status}


def test_full_universe_keeps_slow_rise_and_does_not_cross_gap():
    key = ("样本", "化工")
    history = [{key: quote("1.5")} for _ in range(19)]
    result, = daily.compute_commodity([quote("-0.60")], history)
    assert not result["day_surge"]
    assert result["streak"] == 0
    assert result["up_10"] == 9
    assert "10日累涨" in result["hits"]

    history[-2][key] = quote("", "source_pct_unavailable")
    result, = daily.compute_commodity([quote("1.3")], history)
    assert result["streak"] == 2
    assert result["streak_boundary"] == "至少"
    assert not result["complete_5"]
    assert result["gain_5"] == ""


def test_missing_commodity_tail_blocks_even_with_all_numeric_rows(tmp_path):
    fact = "2026-11-27"
    meta = {"date": fact, "read_at": "2026-11-27T13:00:00Z"}
    daily.write_csv(tmp_path / "category-list.csv", [dict(meta, ordered_categories="化工、能源")])
    daily.write_csv(tmp_path / "commodity.csv", [
        dict(meta, view=view, name="样本", category="化工", raw_pct="0.00%")
        for view in ("精选", "化工")
    ])
    tails = [dict(meta, view=view, tail="true", unique_rows="1") for view in ("精选", "化工")]
    daily.write_csv(tmp_path / "tail.csv", tails)
    with pytest.raises(ValueError, match="能源"):
        daily.check_commodity_views(tmp_path, fact)
    daily.write_csv(tmp_path / "tail.csv", tails + [dict(meta, view="能源", tail="true", unique_rows="0")])
    daily.check_commodity_views(tmp_path, fact)


def test_replay_receipt_cannot_be_used_for_publication(tmp_path, monkeypatch):
    fact = "2026-11-27"
    monkeypatch.setattr(daily, "now", lambda: datetime(2026, 11, 27, 21, tzinfo=daily.SHANGHAI))
    monkeypatch.setattr(daily, "calendar", lambda *_: True)
    for name in daily.FINAL_FILES - {"pending-verification.csv", "coverage-receipt.md"}:
        (tmp_path / name).write_text("checked")
    daily.write_csv(tmp_path / "pending-verification.csv", [], daily.PENDING_FIELDS)
    flags = daily.GATES - {"publication_eligible=true"}
    (tmp_path / "coverage-receipt.md").write_text("\n".join(sorted(flags | {
        f"fact_date={fact}", "run_mode=replay", "publication_eligible=false",
    })))
    daily.seal(tmp_path)
    daily.check_archive(tmp_path, fact, replay=True)
    with pytest.raises(ValueError, match="四模块验收状态不完整"):
        daily.publish(tmp_path, tmp_path, fact, "test", None)
    assert not (tmp_path / "delivery-attempt.md").exists()


def test_old_day_publish_stops_before_opening_receipt(tmp_path, monkeypatch):
    monkeypatch.setattr(daily, "now", lambda: datetime(2026, 11, 30, 21, tzinfo=daily.SHANGHAI))
    with pytest.raises(ValueError, match="只发布当日"):
        daily.publish(tmp_path, tmp_path, "2026-11-27", "test", None)
    assert list(tmp_path.iterdir()) == []


def test_cli_help_runs_without_credential_loading():
    output = subprocess.run([sys.executable, daily.__file__, "--help"], capture_output=True, text=True, check=True)
    assert "replay" in output.stdout
    assert "publish" in output.stdout


def test_verified_history_repair_preserves_base_and_feeds_replay(tmp_path, monkeypatch):
    fact, day = '2026-11-27', '2026-11-26'
    monkeypatch.setattr(daily, "now", lambda: datetime(2026, 11, 28, 18, tzinfo=daily.SHANGHAI))
    history = tmp_path / 'history'
    history.mkdir()
    original = history / f'{day}.csv'
    daily.write_csv(original, [
        dict(date=day, name='甲醇', category='化工', pct='', raw_pct='--', status='source_pct_unavailable'),
        dict(date=day, name='乙醇', category='化工', pct='0.05', raw_pct='0.05%', status='observed'),
    ])
    before = original.read_bytes()
    sha = daily.digest(original)
    (history / 'coverage-receipt.txt').write_text(f'date={day} pending=0 sha256={sha}\n')
    row = dict(date=day, name='甲醇', category='化工', raw_pct='0.00%', view='化工',
               read_at='2026-11-28T08:00:00Z', evidence=f'日期按钮 {day}，化工分类甲醇 0.00%')
    repair_input = tmp_path / 'input.csv'
    daily.write_csv(repair_input, [row, dict(row, name='乙醇', evidence=f'日期按钮 {day}，化工分类乙醇 0.00%')])
    with pytest.raises(ValueError, match='乙醇 原始行不是已核实缺值'):
        daily.repair_history(tmp_path, repair_input, fact, [day], 'pytest')
    assert not (history / 'repairs').exists()

    for submitted, displayed in (
        ('0.00%', '10.00%'), ('1.10%', '-1.10%'), ('1.10%', '−1.10%'), ('1.10%', '－1.10％'),
    ):
        daily.write_csv(repair_input, [
            dict(row, raw_pct=submitted, evidence=f'日期按钮 {day}，化工分类甲醇 {displayed}')
        ])
        with pytest.raises(ValueError, match='完整涨幅原值'):
            daily.repair_history(tmp_path, repair_input, fact, [day], 'pytest')
        assert not (history / 'repairs').exists()

    daily.write_csv(repair_input, [row])
    daily.repair_history(tmp_path, repair_input, fact, [day], 'pytest')
    daily.repair_history(tmp_path, repair_input, fact, [day], 'pytest')
    assert original.read_bytes() == before
    rows, hashes = daily.history_inputs(tmp_path, [day])
    assert rows[0][('甲醇', '化工')]['pct'] == '0.00'
    assert rows[0][('乙醇', '化工')]['pct'] == '0.05'
    assert hashes[0]['sha256'] == sha and hashes[0]['repair_count'] == 1
    revision, = list((history / 'repairs').iterdir())
    assert hashes[0]['repair_revisions'] == revision.name
    assert (revision / "source.csv").read_bytes() == repair_input.read_bytes()
    wrong_id = revision.with_name("1" * 64)
    revision.rename(wrong_id)
    with pytest.raises(ValueError, match='输入哈希与修订编号不符'):
        daily.history_inputs(tmp_path, [day])
    wrong_id.rename(revision)
    (revision / 'corrections.csv').write_text('tampered')
    with pytest.raises(ValueError, match='归档哈希不一致'):
        daily.history_inputs(tmp_path, [day])


def test_cross_signals_only_join_verified_direction_stock_and_date():
    fact, next_open = "2026-12-11", "2026-12-14"
    stock = dict(date=fact, category="医药", name="甲股份", code="000001")
    groups = [{"分组": "医药", "变化": "+2", "持续增加": True}]
    forecast = dict(fact_date=fact, section="次日测算", name="甲股份", code="000001", forecast_date=next_open)
    trend = dict(name="医药ETF", bucket_2="连续净申购", updated_at_2=fact + " 21:00", days_2="4", flow_2="2亿")
    mapping = dict(company="甲股份", code="000001.SZ", relationship="生产", disclosure="年报")
    hits = [dict(name="乙", hits="5日累涨")]

    def signals():
        return daily.cross_signals([stock], groups, [forecast], [trend], hits, {"乙": mapping}, fact, next_open)

    result = signals()
    assert len(result) == 3 and "次日异动测算" in result[-1] and "已触发" not in result[-1]
    hits[0].update(hits="", day_surge=True)
    assert "单日大涨" in signals()[1]
    trend["name"] = "港股医药ETF"
    forecast["forecast_date"] = fact
    mapping["code"] = "000002.SZ"
    assert signals() == []
    trend.update(name="医药ETF", updated_at_2="2026-12-10 21:00")
    mapping.update(code="000001.SZ", company="另一家公司")
    forecast.update(section="当日异动", status="当日候选")
    assert signals() == []
    forecast["status"] = "触发严重异动"
    assert "触发严重异动" in signals()[0]


def test_summary_keeps_streak_and_full_identity_on_day_surge():
    key = ("丁二烯（华东）", "化工")
    sample = dict(quote("1.0"), name=key[0])
    history = [{}] * 16 + [{key: sample}] * 3
    rows = daily.compute_commodity([dict(sample, pct="3.13")], history)
    text = daily.commodity_summary(rows, {})
    assert "丁二烯（华东） +3.13%" in text and "至少4日" in text
    assert text.count("丁二烯") == 1


def test_mobile_report_keeps_headline_identity_dates_and_coverage():
    fact = "2026-12-11"
    group = {"分组": "食品", "变化": "+6", "持续增加": True,
             "2026-12-09": 7, "2026-12-10": 12, fact: 18}
    stock = dict(name="样本", code="000001", category="食品", new="true", raw_pct="1%")
    high = daily.stock_summary([stock], [group], 181, 31, 163, fact)
    alert = daily.alert_summary([dict(section="次日测算", name="样本", code="000001", trigger_pct="7.53%",
                                          monitor_start="", fact_date=fact)], "2026-12-14")
    body = daily.dingtalk_markdown("开盘啦日报｜12月11日", high, ["交叉样本"], alert,
                                   "动向 12/11 21:07\n**背离** 示例ETF  \n  累计 -2亿",
                                   "单日 丁二烯 +3.13%", "381项，216项未显示")
    assert "- **背离** 示例ETF  \n  累计 -2亿" in body
    assert body.startswith("# 开盘啦日报｜12月11日\n\n**百日新高 181只")
    assert "较前日 +18" in body and "新增 31只" in body
    assert body.index("交叉样本") < body.index("01 ") < body.index("02 ") < body.index("03 ") < body.index("04 ")
    assert "食品 7→12→18｜样本 000001（新进）" in body
    assert "当日触发 0" in body and "12/14 测算" in body and "触发涨幅 7.53%" in body
    assert body.rstrip().endswith("381项，216项未显示")
    assert "None" not in body and "|" not in body


def test_mobile_empty_results_and_multiple_commodity_mappings():
    high = daily.stock_summary([], [], 0, 0, None, "2026-12-11")
    body = daily.dingtalk_markdown("日报", high, [], daily.alert_summary([], "2026-12-14"),
                                   "本期无可展示记录", daily.commodity_summary([], {}), "来源未显示")
    assert "交叉观察" not in body and "无可比快照" in body
    assert "已核验样本中未命中" in body and "测算" not in body
    assert not any(s.strip() == "-" for s in body.splitlines())
    hits = [dict(name=n, day_surge=False, hits="连涨", streak_boundary="", streak=3,
                 streak_gain="6.00") for n in ("甲", "乙")]
    maps = {n: dict(company="示例", code="000001.SZ") for n in ("甲", "乙")}
    lines = daily.commodity_summary(hits, maps).splitlines()
    assert len(lines) == 2 and all("示例 000001" in line for line in lines)
