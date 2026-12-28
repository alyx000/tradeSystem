"""L2: 交易计划服务测试。"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import json
from threading import Barrier

import pytest

from db.connection import get_connection
from db.migrate import migrate
from providers.base import DataResult
from services.planning_service import PlanningService


class _FakeProvider:
    name = "fake"

    def __init__(self, supported: set[str], results: dict[str, DataResult]):
        self._supported = supported
        self._results = results

    def supports(self, method_name: str) -> bool:
        return method_name in self._supported


class _FakeRegistry:
    def __init__(self, provider: _FakeProvider):
        self.providers = [provider]
        self._provider = provider

    def call(self, method_name: str, *args, **kwargs) -> DataResult:
        return self._provider._results[method_name]


def test_create_observation_and_draft(tmp_path):
    db_path = tmp_path / "planning.db"
    conn = get_connection(db_path)
    migrate(conn)
    conn.close()

    service = PlanningService(str(db_path))
    obs1 = service.create_observation(
        trade_date="2026-04-07",
        source_type="manual",
        title="盘后观察",
        market_facts={"bias": "分歧"},
        sector_facts={"main_themes": ["AI算力"]},
        stock_facts=[{"subject_code": "300750.SZ", "subject_name": "宁德时代", "reason": "容量核心"}],
        judgements=[{"text": "主线是否切换尚未确认", "ambiguous": True}],
        input_by="cursor",
    )
    obs2 = service.create_observation(
        trade_date="2026-04-07",
        source_type="agent_assisted",
        title="资料提炼",
        sector_facts={"main_themes": ["机器人"]},
        stock_facts=[{"subject_code": "002594.SZ", "subject_name": "比亚迪", "reason": "趋势核心"}],
        judgements=["情绪偏分歧"],
        input_by="openclaw",
    )

    draft = service.create_draft(
        trade_date="2026-04-07",
        source_observation_ids=[obs1["observation_id"], obs2["observation_id"]],
        input_by="cursor",
    )

    assert draft["status"] == "ready_for_confirm"
    market_view = json.loads(draft["market_view_json"])
    sector_view = json.loads(draft["sector_view_json"])
    stock_focus = json.loads(draft["stock_focus_json"])
    assert market_view["bias"] == "分歧"
    assert "AI算力" in sector_view["main_themes"]
    assert "机器人" in sector_view["main_themes"]
    assert len(stock_focus) == 2


def _editable_draft(tmp_path):
    service = PlanningService(str(tmp_path / "draft.db"))
    day = "2026-04-10"
    obs = service.create_observation(trade_date=day, source_type="manual", input_by="web")
    draft = service.create_draft(trade_date=day, source_observation_ids=[obs["observation_id"]], input_by="web")
    return service, draft


def test_same_second_draft_edits_have_distinct_versions(tmp_path, monkeypatch):
    class Frozen(datetime):
        @classmethod
        def now(cls):
            return cls(2026, 4, 10, 9)

    service, draft = _editable_draft(tmp_path)
    monkeypatch.setattr("services.planning_service.datetime", Frozen)
    key = draft["draft_id"]
    first = service.update_draft(key, summary="第一版")
    second = service.update_draft(key, summary="第二版")
    assert first["updated_at"] == second["updated_at"]
    assert first["draft_version"] != second["draft_version"]
    assert second == service.get_draft(draft_id=key) == service.list_drafts()[0]


def test_concurrent_draft_saves_only_one_writer_wins(tmp_path):
    service, draft = _editable_draft(tmp_path)
    ready = Barrier(2)

    def save(summary):
        ready.wait(timeout=5)
        try:
            return service.update_draft(
                draft["draft_id"], summary=summary, expected_version=draft["draft_version"],
            )
        except ValueError as error:
            assert "草稿已变更" in str(error)
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        replies = list(pool.map(save, ["窗口甲", "窗口乙"]))
    assert replies.count(None) == 1
    assert service.get_draft(draft_id=draft["draft_id"]) == next(row for row in replies if row)


def test_stale_confirmation_never_replaces_existing_plan(tmp_path):
    service, draft = _editable_draft(tmp_path)
    key = draft["draft_id"]
    day = draft["trade_date"]
    original = service.confirm_plan(draft_id=key, trade_date=day, input_by="manual")
    new = service.update_draft(key, market_view={"bias": "分歧"})
    with pytest.raises(ValueError, match="草稿已变更"):
        service.confirm_plan(draft_id=key, trade_date=day, input_by="web", expected_version=draft["draft_version"])
    assert service.list_plans(trade_date=day) == [original]
    assert service.get_draft(draft_id=key) == new
    plan = service.confirm_plan(draft_id=key, trade_date=day, input_by="web", expected_version=new["draft_version"])
    assert plan["market_bias"] == "分歧"
    assert service.get_plan(plan_id=original["plan_id"])["status"] == "draft"


def test_confirm_checked_draft_version_cli(tmp_path, monkeypatch, capsys):
    from main import build_parser, cmd_plan

    service, draft = _editable_draft(tmp_path)
    monkeypatch.setattr("db.connection._DEFAULT_DB_PATH", tmp_path / "draft.db")
    latest = service.update_draft(draft["draft_id"], title="第二版")
    parser = build_parser()

    def confirm(version, day=draft["trade_date"]):
        args = parser.parse_args([
            "plan", "confirm", "--draft-id", draft["draft_id"], "--date", day,
            "--expected-version", version, "--input-by", "manual", "--json",
        ])
        cmd_plan({}, args)
        return json.loads(capsys.readouterr().out)

    conflict = confirm(draft["draft_version"])
    assert conflict["status"] == "conflict" and "草稿已变更" in conflict["message"]
    assert confirm(latest["draft_version"], "2026-04-13")["status"] == "conflict"
    assert service.list_plans() == []
    saved = confirm(latest["draft_version"])
    assert saved["status"] == "ok" and saved["plan"]["title"] == "第二版"
    assert saved["plan"]["confirmed_by"] == "manual"


@pytest.mark.parametrize("value", ["尚未明确", ["震荡"], 1])
def test_plan_update_rejects_invalid_market_bias_without_partial_changes(tmp_path, value):
    service, draft = _editable_draft(tmp_path)
    plan = service.confirm_plan(draft_id=draft["draft_id"], trade_date=draft["trade_date"], input_by="manual")
    with pytest.raises(ValueError, match="大盘偏向"):
        service.update_plan(plan["plan_id"], title="不应保存", market_bias=value, input_by="web")
    assert service.get_plan(plan_id=plan["plan_id"]) == plan


def test_confirm_cli_rejects_unsupported_market_bias(tmp_path, monkeypatch, capsys):
    from main import build_parser, cmd_plan

    service, draft = _editable_draft(tmp_path)
    monkeypatch.setattr("db.connection._DEFAULT_DB_PATH", tmp_path / "draft.db")
    updated = service.update_draft(draft["draft_id"], market_view={"bias": "尚未明确"})
    args = build_parser().parse_args([
        "plan", "confirm", "--draft-id", draft["draft_id"], "--date", draft["trade_date"],
        "--expected-version", updated["draft_version"], "--input-by", "manual", "--json",
    ])
    cmd_plan({}, args)
    error = json.loads(capsys.readouterr().out)
    assert error["status"] == "validation_error" and "大盘偏向" in error["message"]
    assert service.list_plans() == []
    assert service.get_draft(draft_id=draft["draft_id"]) == updated


@pytest.mark.parametrize("bias", ["主升", "震荡", "分歧", "退潮", "混沌"])
def test_confirm_supported_market_bias_is_preserved(tmp_path, bias):
    service, draft = _editable_draft(tmp_path)
    updated = service.update_draft(draft["draft_id"], market_view={"bias": bias})
    plan = service.confirm_plan(
        draft_id=draft["draft_id"], trade_date=draft["trade_date"],
        expected_version=updated["draft_version"], input_by="manual",
    )
    assert plan["market_bias"] == bias


def test_invalid_market_bias_in_malformed_view_never_confirms(tmp_path):
    service, draft = _editable_draft(tmp_path)
    updated = service.update_draft(draft["draft_id"], market_view=["震荡"])
    with pytest.raises(ValueError, match="大盘偏向"):
        service.confirm_plan(
            draft_id=draft["draft_id"], trade_date=draft["trade_date"],
            expected_version=updated["draft_version"], input_by="manual",
        )
    assert service.list_plans() == []


def test_confirm_plan_and_review(tmp_path):
    db_path = tmp_path / "planning.db"
    conn = get_connection(db_path)
    migrate(conn)
    conn.close()

    service = PlanningService(str(db_path))
    obs = service.create_observation(
        trade_date="2026-04-08",
        source_type="manual",
        title="盘后观察",
        market_facts={"bias": "震荡"},
        sector_facts={"main_themes": ["AI"]},
        stock_facts=[{"subject_code": "300750.SZ", "subject_name": "宁德时代", "reason": "观察回流"}],
        judgements=[],
    )
    draft = service.create_draft(
        trade_date="2026-04-08",
        source_observation_ids=[obs["observation_id"]],
    )
    plan = service.confirm_plan(
        draft_id=draft["draft_id"],
        trade_date="2026-04-08",
        input_by="cursor",
    )
    assert plan["status"] == "confirmed"
    assert plan["source_draft_id"] == draft["draft_id"]

    review = service.review_plan(
        plan_id=plan["plan_id"],
        trade_date="2026-04-08",
        outcome_summary="计划完成度一般",
        input_by="cursor",
    )
    assert review["plan_id"] == plan["plan_id"]

    updated_plan = service.get_plan(plan_id=plan["plan_id"])
    assert updated_plan["status"] == "reviewed"


def test_confirm_plan_preserves_edited_draft_watch_items(tmp_path):
    db_path = tmp_path / "planning.db"
    conn = get_connection(db_path)
    migrate(conn)
    conn.close()

    service = PlanningService(str(db_path))
    obs = service.create_observation(
        trade_date="2026-04-08",
        source_type="manual",
        title="盘后观察",
        market_facts={"bias": "震荡"},
        sector_facts={"main_themes": ["AI"]},
        stock_facts=[{"subject_code": "300750.SZ", "subject_name": "宁德时代", "reason": "观察回流"}],
        judgements=[],
    )
    draft = service.create_draft(
        trade_date="2026-04-08",
        source_observation_ids=[obs["observation_id"]],
    )
    service.update_draft(
        draft["draft_id"],
        watch_items=[
            {
                "subject_type": "stock",
                "subject_code": "002594.SZ",
                "subject_name": "比亚迪",
                "reason": "手工改成趋势观察",
                "fact_checks": [],
                "judgement_checks": [],
                "trigger_conditions": ["站稳20日线"],
                "invalidations": ["跌破昨日低点"],
                "priority": 7,
            }
        ],
        input_by="cursor",
    )

    plan = service.confirm_plan(
        draft_id=draft["draft_id"],
        trade_date="2026-04-08",
        input_by="cursor",
    )
    watch_items = json.loads(plan["watch_items_json"])
    assert watch_items == [
        {
            "subject_type": "stock",
            "subject_code": "002594.SZ",
            "subject_name": "比亚迪",
            "reason": "手工改成趋势观察",
            "fact_checks": [],
            "judgement_checks": [],
            "trigger_conditions": ["站稳20日线"],
            "invalidations": ["跌破昨日低点"],
            "priority": 7,
        }
    ]


def test_confirm_plan_merges_draft_candidate_checks_into_watch_items(tmp_path):
    db_path = tmp_path / "planning.db"
    conn = get_connection(db_path)
    migrate(conn)
    conn.close()

    service = PlanningService(str(db_path))
    obs = service.create_observation(
        trade_date="2026-04-08",
        source_type="manual",
        title="盘后观察",
        market_facts={"bias": "震荡"},
        sector_facts={"main_themes": ["AI"]},
        stock_facts=[{"subject_code": "300750.SZ", "subject_name": "宁德时代", "reason": "观察回流"}],
        judgements=[],
    )
    draft = service.create_draft(
        trade_date="2026-04-08",
        source_observation_ids=[obs["observation_id"]],
    )
    service.update_draft(
        draft["draft_id"],
        watch_items=[
            {
                "subject_type": "stock",
                "subject_code": "300750.SZ",
                "subject_name": "宁德时代",
                "reason": "观察回流",
                "fact_checks": [],
                "judgement_checks": [],
                "trigger_conditions": [],
                "invalidations": [],
                "priority": 1,
            }
        ],
        fact_check_candidates=[
            {
                "subject_code": "300750.SZ",
                "check_type": "price_above_ma20",
                "label": "站稳20日线",
                "params": {"ts_code": "300750.SZ"},
            }
        ],
        judgement_check_candidates=[
            {"label": "是否具备带动性", "notes": "需人工确认"},
        ],
        input_by="cursor",
    )

    plan = service.confirm_plan(
        draft_id=draft["draft_id"],
        trade_date="2026-04-08",
        input_by="cursor",
    )
    watch_items = json.loads(plan["watch_items_json"])
    assert watch_items[0]["fact_checks"] == [
        {
            "check_type": "price_above_ma20",
            "label": "站稳20日线",
            "params": {"ts_code": "300750.SZ"},
        }
    ]
    assert watch_items[0]["judgement_checks"] == [
        {"label": "是否具备带动性", "notes": "需人工确认"}
    ]


def test_update_observation_draft_and_plan(tmp_path):
    db_path = tmp_path / "planning.db"
    conn = get_connection(db_path)
    migrate(conn)
    conn.close()

    service = PlanningService(str(db_path))
    obs = service.create_observation(
        trade_date="2026-04-08",
        source_type="manual",
        title="初始观察",
        market_facts={"bias": "震荡"},
        sector_facts={"main_themes": ["AI"]},
        stock_facts=[{"subject_code": "300750.SZ", "subject_name": "宁德时代", "reason": "观察回流"}],
        judgements=[],
    )
    updated_obs = service.update_observation(
        obs["observation_id"],
        title="已修改观察",
        judgements=["情绪偏分歧"],
        input_by="cursor",
    )
    assert updated_obs["title"] == "已修改观察"
    assert json.loads(updated_obs["judgements_json"]) == ["情绪偏分歧"]

    draft = service.create_draft(
        trade_date="2026-04-08",
        source_observation_ids=[obs["observation_id"]],
    )
    updated_draft = service.update_draft(
        draft["draft_id"],
        summary="更新后的草稿摘要",
        watch_items=[{"subject_code": "300750.SZ", "subject_name": "宁德时代", "reason": "手工更新"}],
        input_by="cursor",
    )
    assert updated_draft["summary"] == "更新后的草稿摘要"
    assert json.loads(updated_draft["watch_items_json"])[0]["reason"] == "手工更新"

    plan = service.confirm_plan(
        draft_id=draft["draft_id"],
        trade_date="2026-04-08",
        input_by="cursor",
    )
    updated_plan = service.update_plan(
        plan["plan_id"],
        title="更新后的正式计划",
        market_bias="分歧",
        main_themes=["机器人"],
        input_by="cursor",
    )
    assert updated_plan["title"] == "更新后的正式计划"
    assert updated_plan["market_bias"] == "分歧"
    assert json.loads(updated_plan["main_themes_json"]) == ["机器人"]


def test_create_draft_raises_for_missing_observation(tmp_path):
    db_path = tmp_path / "planning.db"
    conn = get_connection(db_path)
    migrate(conn)
    conn.close()

    service = PlanningService(str(db_path))
    obs = service.create_observation(
        trade_date="2026-04-08",
        source_type="manual",
        title="初始观察",
        market_facts={"bias": "震荡"},
        sector_facts={"main_themes": ["AI"]},
        stock_facts=[],
        judgements=[],
    )

    try:
        service.create_draft(
            trade_date="2026-04-08",
            source_observation_ids=[obs["observation_id"], "obs_missing"],
        )
        assert False, "expected KeyError"
    except KeyError as exc:
        assert "obs_missing" in str(exc)


def test_create_draft_preserves_source_observation_order(tmp_path):
    db_path = tmp_path / "planning.db"
    conn = get_connection(db_path)
    migrate(conn)
    conn.close()

    service = PlanningService(str(db_path))
    obs1 = service.create_observation(
        trade_date="2026-04-08",
        source_type="manual",
        title="观察1",
        market_facts={"bias": "震荡"},
        sector_facts={"main_themes": ["AI"]},
        stock_facts=[],
        judgements=[],
    )
    obs2 = service.create_observation(
        trade_date="2026-04-08",
        source_type="manual",
        title="观察2",
        market_facts={"bias": "主升"},
        sector_facts={"main_themes": ["机器人"]},
        stock_facts=[],
        judgements=[],
    )
    draft = service.create_draft(
        trade_date="2026-04-08",
        source_observation_ids=[obs2["observation_id"], obs1["observation_id"]],
    )

    market_view = json.loads(draft["market_view_json"])
    source_ids = json.loads(draft["source_observation_ids_json"])
    assert source_ids == [obs2["observation_id"], obs1["observation_id"]]
    assert market_view["bias"] == "震荡"


def test_update_plan_rejects_direct_status_change(tmp_path):
    db_path = tmp_path / "planning.db"
    conn = get_connection(db_path)
    migrate(conn)
    conn.close()

    service = PlanningService(str(db_path))
    obs = service.create_observation(
        trade_date="2026-04-08",
        source_type="manual",
        title="初始观察",
        market_facts={"bias": "震荡"},
        sector_facts={"main_themes": ["AI"]},
        stock_facts=[{"subject_code": "300750.SZ", "subject_name": "宁德时代", "reason": "观察回流"}],
        judgements=[],
    )
    draft = service.create_draft(
        trade_date="2026-04-08",
        source_observation_ids=[obs["observation_id"]],
    )
    plan = service.confirm_plan(
        draft_id=draft["draft_id"],
        trade_date="2026-04-08",
        input_by="cursor",
    )

    try:
        service.update_plan(plan["plan_id"], status="reviewed", input_by="cursor")
        assert False, "expected ValueError"
    except ValueError as exc:
        assert "status" in str(exc)


def test_review_plan_rejects_mismatched_trade_date(tmp_path):
    db_path = tmp_path / "planning.db"
    conn = get_connection(db_path)
    migrate(conn)
    conn.close()

    service = PlanningService(str(db_path))
    obs = service.create_observation(
        trade_date="2026-04-08",
        source_type="manual",
        title="初始观察",
        market_facts={"bias": "震荡"},
        sector_facts={"main_themes": ["AI"]},
        stock_facts=[],
        judgements=[],
    )
    draft = service.create_draft(
        trade_date="2026-04-08",
        source_observation_ids=[obs["observation_id"]],
    )
    plan = service.confirm_plan(
        draft_id=draft["draft_id"],
        trade_date="2026-04-08",
        input_by="cursor",
    )

    try:
        service.review_plan(
            plan_id=plan["plan_id"],
            trade_date="2026-04-09",
            outcome_summary="日期不一致",
            input_by="cursor",
        )
        assert False, "expected ValueError"
    except ValueError as exc:
        assert "trade_date" in str(exc)


def test_diagnose_plan_uses_fact_snapshots(tmp_path):
    db_path = tmp_path / "planning.db"
    conn = get_connection(db_path)
    migrate(conn)
    conn.execute(
        """
        INSERT INTO market_fact_snapshots
        (snapshot_id, biz_date, fact_type, subject_type, subject_code, subject_name, facts_json, source_interfaces_json, confidence)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            "2026-04-09:margin_stats:market:CN",
            "2026-04-09",
            "margin_stats",
            "market",
            "CN",
            "A股市场",
            json.dumps({"total_rzrqye_yi": 12345.6}, ensure_ascii=False),
            json.dumps(["margin"], ensure_ascii=False),
            "high",
        ),
    )
    conn.commit()
    conn.close()

    service = PlanningService(str(db_path))
    obs = service.create_observation(
        trade_date="2026-04-09",
        source_type="manual",
        title="盘后观察",
        market_facts={"bias": "震荡"},
        sector_facts={"main_themes": ["AI"]},
        stock_facts=[{"subject_code": "300750.SZ", "subject_name": "宁德时代", "reason": "观察回流"}],
        judgements=[],
    )
    draft = service.create_draft(
        trade_date="2026-04-09",
        source_observation_ids=[obs["observation_id"]],
    )
    plan = service.confirm_plan(
        draft_id=draft["draft_id"],
        trade_date="2026-04-09",
        input_by="cursor",
    )

    conn = get_connection(db_path)
    watch_items = json.loads(
        conn.execute("SELECT watch_items_json FROM trade_plans WHERE plan_id = ?", (plan["plan_id"],)).fetchone()[0]
    )
    watch_items[0]["fact_checks"] = [
        {
            "check_type": "margin_balance_change_positive",
            "label": "融资余额变化为正",
            "params": {},
        }
    ]
    conn.execute(
        "UPDATE trade_plans SET watch_items_json = ? WHERE plan_id = ?",
        (json.dumps(watch_items, ensure_ascii=False), plan["plan_id"]),
    )
    conn.commit()
    conn.close()

    diagnostics = service.diagnose_plan(plan_id=plan["plan_id"])
    assert diagnostics is not None
    assert diagnostics["fact_check_count"] == 1
    margin_result = diagnostics["items_json"][0]["fact_check_results"][0]
    assert margin_result["check_type"] == "margin_balance_change_positive"
    assert margin_result["result"] == "pass"


def test_northbound_net_positive_is_unsupported_even_with_legacy_snapshot(tmp_path):
    """北向净额下线（口径存疑）：northbound_net_positive 不再消费旧 capital_flow 快照判 pass/fail，
    一律返回 unsupported，避免基于已下线假净额给出诊断结论。"""
    db_path = tmp_path / "planning.db"
    conn = get_connection(db_path)
    migrate(conn)
    conn.commit()
    conn.close()

    service = PlanningService(str(db_path))
    snapshot_map = {
        ("capital_flow", "market", "CN"): {"northbound_net_buy_billion": 42.93},
    }
    result = service._evaluate_fact_check(
        {"check_type": "northbound_net_positive", "label": "北向净买入为正", "params": {}},
        snapshot_map,
        "2026-04-09",
    )
    assert result["result"] == "unsupported"
    assert result["evidence_json"] == {}


def test_diagnose_plan_uses_provider_fallback_for_price_and_announcements(tmp_path):
    db_path = tmp_path / "planning.db"
    conn = get_connection(db_path)
    migrate(conn)
    conn.close()

    registry = _FakeRegistry(
        _FakeProvider(
            {"get_stock_daily", "get_stock_ma", "get_stock_announcements"},
            {
                "get_stock_daily": DataResult(
                    data={"close": 102.0, "change_pct": 3.5},
                    source="fake:daily",
                ),
                "get_stock_ma": DataResult(
                    data={"ma20": 100.0},
                    source="fake:ma",
                ),
                "get_stock_announcements": DataResult(
                    data=[{"title": "测试公告", "ann_date": "20260410"}],
                    source="fake:ann",
                ),
            },
        )
    )
    service = PlanningService(str(db_path), registry=registry)
    obs = service.create_observation(
        trade_date="2026-04-10",
        source_type="manual",
        title="盘后观察",
        market_facts={"bias": "震荡"},
        sector_facts={"main_themes": ["AI"]},
        stock_facts=[{"subject_code": "300750.SZ", "subject_name": "宁德时代", "reason": "观察回流"}],
        judgements=[],
    )
    draft = service.create_draft(
        trade_date="2026-04-10",
        source_observation_ids=[obs["observation_id"]],
    )
    plan = service.confirm_plan(
        draft_id=draft["draft_id"],
        trade_date="2026-04-10",
        input_by="cursor",
    )

    conn = get_connection(db_path)
    watch_items = json.loads(
        conn.execute("SELECT watch_items_json FROM trade_plans WHERE plan_id = ?", (plan["plan_id"],)).fetchone()[0]
    )
    watch_items[0]["fact_checks"] = [
        {"check_type": "price_above_ma20", "label": "站稳20日线", "params": {"ts_code": "300750.SZ"}},
        {"check_type": "ret_1d_gte", "label": "单日涨幅不低于2%", "params": {"ts_code": "300750.SZ", "value": 2}},
        {"check_type": "announcement_exists", "label": "存在公告", "params": {"ts_code": "300750.SZ"}},
    ]
    conn.execute(
        "UPDATE trade_plans SET watch_items_json = ? WHERE plan_id = ?",
        (json.dumps(watch_items, ensure_ascii=False), plan["plan_id"]),
    )
    conn.commit()
    conn.close()

    diagnostics = service.diagnose_plan(plan_id=plan["plan_id"])
    assert diagnostics is not None
    results = diagnostics["items_json"][0]["fact_check_results"]
    assert [item["result"] for item in results] == ["pass", "pass", "pass"]


def test_diagnose_plan_uses_daily_market_for_amount_and_sector_checks(tmp_path):
    db_path = tmp_path / "planning.db"
    conn = get_connection(db_path)
    migrate(conn)
    conn.execute(
        """
        INSERT INTO daily_market (date, total_amount, raw_data)
        VALUES (?, ?, ?)
        """,
        (
            "2026-04-10",
            10000.0,
            json.dumps({"sector_concept": [{"sector_name": "机器人", "change_pct": -0.5, "limit_up_count": 1}]}, ensure_ascii=False),
        ),
    )
    conn.execute(
        """
        INSERT INTO daily_market (date, total_amount, raw_data)
        VALUES (?, ?, ?)
        """,
        (
            "2026-04-11",
            12000.0,
            json.dumps({"sector_concept": [{"sector_name": "机器人", "change_pct": 2.6, "limit_up_count": 4}]}, ensure_ascii=False),
        ),
    )
    conn.commit()
    conn.close()

    service = PlanningService(str(db_path))
    obs = service.create_observation(
        trade_date="2026-04-11",
        source_type="manual",
        title="盘后观察",
        market_facts={"bias": "震荡"},
        sector_facts={"main_themes": ["机器人"]},
        stock_facts=[{"subject_code": "002594.SZ", "subject_name": "比亚迪", "reason": "观察板块回流"}],
        judgements=[],
    )
    draft = service.create_draft(
        trade_date="2026-04-11",
        source_observation_ids=[obs["observation_id"]],
    )
    plan = service.confirm_plan(
        draft_id=draft["draft_id"],
        trade_date="2026-04-11",
        input_by="cursor",
    )

    conn = get_connection(db_path)
    watch_items = json.loads(
        conn.execute("SELECT watch_items_json FROM trade_plans WHERE plan_id = ?", (plan["plan_id"],)).fetchone()[0]
    )
    watch_items[0]["fact_checks"] = [
        {"check_type": "market_amount_gte_prev_day", "label": "成交额不低于前一日", "params": {}},
        {"check_type": "sector_change_positive", "label": "板块涨幅为正", "params": {"sector_name": "机器人"}},
        {"check_type": "sector_limit_up_count_gte", "label": "板块涨停家数不少于3", "params": {"sector_name": "机器人", "value": 3}},
    ]
    conn.execute(
        "UPDATE trade_plans SET watch_items_json = ? WHERE plan_id = ?",
        (json.dumps(watch_items, ensure_ascii=False), plan["plan_id"]),
    )
    conn.commit()
    conn.close()

    diagnostics = service.diagnose_plan(plan_id=plan["plan_id"])
    assert diagnostics is not None
    results = diagnostics["items_json"][0]["fact_check_results"]
    assert [item["result"] for item in results] == ["pass", "pass", "pass"]
    assert results[0]["evidence_json"]["current_total_amount"] == 12000.0
    assert results[1]["evidence_json"]["sector_name"] == "机器人"
    assert results[2]["evidence_json"]["limit_up_count"] == 4.0


def test_diagnose_plan_counts_missing_and_unsupported_by_watch_item(tmp_path):
    db_path = tmp_path / "planning.db"
    conn = get_connection(db_path)
    migrate(conn)
    conn.close()

    service = PlanningService(str(db_path))
    obs = service.create_observation(
        trade_date="2026-04-11",
        source_type="manual",
        title="盘后观察",
        market_facts={"bias": "震荡"},
        sector_facts={"main_themes": ["机器人"]},
        stock_facts=[{"subject_code": "002594.SZ", "subject_name": "比亚迪", "reason": "观察板块回流"}],
        judgements=[],
    )
    draft = service.create_draft(
        trade_date="2026-04-11",
        source_observation_ids=[obs["observation_id"]],
    )
    plan = service.confirm_plan(
        draft_id=draft["draft_id"],
        trade_date="2026-04-11",
        input_by="cursor",
    )

    conn = get_connection(db_path)
    watch_items = json.loads(
        conn.execute("SELECT watch_items_json FROM trade_plans WHERE plan_id = ?", (plan["plan_id"],)).fetchone()[0]
    )
    watch_items[0]["fact_checks"] = [
        {"check_type": "price_above_ma20", "label": "站稳20日线", "params": {"ts_code": "002594.SZ"}},
        {"check_type": "unknown_check", "label": "未知检查", "params": {}},
    ]
    conn.execute(
        "UPDATE trade_plans SET watch_items_json = ? WHERE plan_id = ?",
        (json.dumps(watch_items, ensure_ascii=False), plan["plan_id"]),
    )
    conn.commit()
    conn.close()

    diagnostics = service.diagnose_plan(plan_id=plan["plan_id"])
    assert diagnostics is not None
    assert diagnostics["watch_item_count"] == 1
    assert diagnostics["missing_data_count"] == 1
    assert diagnostics["unsupported_check_count"] == 1
    assert diagnostics["summary_json"]["missing_data_items"] == 1
    assert diagnostics["summary_json"]["unsupported_checks"] == 1


def test_diagnose_plan_uses_recent_trade_dates_for_ret_5d(tmp_path):
    db_path = tmp_path / "planning.db"
    conn = get_connection(db_path)
    migrate(conn)
    for date_str in ["2026-04-06", "2026-04-07", "2026-04-08", "2026-04-09", "2026-04-10"]:
        conn.execute("INSERT INTO daily_market (date, total_amount) VALUES (?, ?)", (date_str, 10000.0))
    conn.commit()
    conn.close()

    registry = _FakeRegistry(
        _FakeProvider(
            {"get_stock_daily"},
            {
                "get_stock_daily": DataResult(
                    data={"close": 105.0, "change_pct": 2.0},
                    source="fake:daily",
                ),
            },
        )
    )

    calls: list[str] = []

    def _call(method_name: str, *args, **kwargs):
        calls.append(args[1])
        if args[1] == "2026-04-06":
            return DataResult(data={"close": 100.0, "change_pct": 0.0}, source="fake:daily")
        return DataResult(data={"close": 105.0, "change_pct": 2.0}, source="fake:daily")

    registry.call = _call  # type: ignore[assignment]

    service = PlanningService(str(db_path), registry=registry)
    obs = service.create_observation(
        trade_date="2026-04-10",
        source_type="manual",
        title="盘后观察",
        market_facts={"bias": "震荡"},
        sector_facts={"main_themes": ["AI"]},
        stock_facts=[{"subject_code": "300750.SZ", "subject_name": "宁德时代", "reason": "观察五日强度"}],
        judgements=[],
    )
    draft = service.create_draft(
        trade_date="2026-04-10",
        source_observation_ids=[obs["observation_id"]],
    )
    plan = service.confirm_plan(
        draft_id=draft["draft_id"],
        trade_date="2026-04-10",
        input_by="cursor",
    )

    conn = get_connection(db_path)
    watch_items = json.loads(
        conn.execute("SELECT watch_items_json FROM trade_plans WHERE plan_id = ?", (plan["plan_id"],)).fetchone()[0]
    )
    watch_items[0]["fact_checks"] = [
        {"check_type": "ret_5d_gte", "label": "五日涨幅不低于4%", "params": {"ts_code": "300750.SZ", "value": 4}},
    ]
    conn.execute(
        "UPDATE trade_plans SET watch_items_json = ? WHERE plan_id = ?",
        (json.dumps(watch_items, ensure_ascii=False), plan["plan_id"]),
    )
    conn.commit()
    conn.close()

    diagnostics = service.diagnose_plan(plan_id=plan["plan_id"])
    assert diagnostics is not None
    result = diagnostics["items_json"][0]["fact_check_results"][0]
    assert result["check_type"] == "ret_5d_gte"
    assert result["result"] == "pass"
    assert result["evidence_json"]["ret_5d"] == 5.0
    assert calls == ["2026-04-10", "2026-04-06"]
