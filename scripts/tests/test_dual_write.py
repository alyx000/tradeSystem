"""L3: 双写测试。"""
from __future__ import annotations

import json

import pytest
import yaml

from db.connection import get_connection, get_db
from db.dual_write import (
    holdings_quote_details_from_envelope,
    reconcile_daily_market,
    record_pending,
    retry_pending,
    sync_daily_market_to_db,
    sync_holdings_quotes_from_post_market,
)
from db.migrate import migrate
from db import queries as Q


@pytest.fixture
def db_path(tmp_path):
    path = tmp_path / "test.db"
    with get_db(path) as conn:
        migrate(conn)
    return path


@pytest.fixture
def sample_yaml_data():
    return {
        "indices": {"sh_close": 3285.89, "sh_change_pct": 0.52,
                     "sz_close": 10123.45, "sz_change_pct": 0.78},
        "total_amount": 12345.0,
        "emotion": {"limit_up_count": 85, "limit_down_count": 5,
                     "seal_rate": 78.5, "broken_rate": 21.5, "highest_board": 7},
        "market_breadth": {"advance_count": 3200, "decline_count": 1800},
        "capital_flow": {"northbound_net": 50.3},
    }


class TestSyncDailyMarket:
    def test_sync_success(self, db_path, sample_yaml_data):
        ok = sync_daily_market_to_db("2026-04-01", sample_yaml_data, db_path=db_path)
        assert ok is True
        with get_db(db_path) as conn:
            row = Q.get_daily_market(conn, "2026-04-01")
        assert row is not None
        assert row["sh_index_close"] == 3285.89
        assert row["total_amount"] == 12345.0

    def test_yaml_and_db_consistency(self, db_path, sample_yaml_data, tmp_path):
        yaml_path = tmp_path / "2026-04-01" / "post-market.yaml"
        yaml_path.parent.mkdir(parents=True)
        with open(yaml_path, "w", encoding="utf-8") as f:
            yaml.dump(sample_yaml_data, f, allow_unicode=True)

        sync_daily_market_to_db("2026-04-01", sample_yaml_data, db_path=db_path)

        with open(yaml_path, "r", encoding="utf-8") as f:
            yaml_data = yaml.safe_load(f)

        with get_db(db_path) as conn:
            db_row = Q.get_daily_market(conn, "2026-04-01")

        assert db_row["sh_index_close"] == yaml_data["indices"]["sh_close"]
        assert db_row["total_amount"] == yaml_data["total_amount"]
        assert db_row["limit_up_count"] == yaml_data["emotion"]["limit_up_count"]

    def test_sync_nested_envelope(self, db_path):
        """与 generate_post_market 一致：采集结果在内层 raw_data。"""
        envelope = {
            "date": "2026-04-03",
            "raw_data": {
                "indices": {"shanghai": {"close": 3100, "change_pct": 0.5}},
                "total_volume": {"total_billion": 8888},
                "breadth": {"advance": 111, "decline": 222},
                "limit_up": {"count": 55},
                "limit_down": {"count": 3},
                "northbound": {"net_buy_billion": 7.7},
            },
        }
        ok = sync_daily_market_to_db("2026-04-03", envelope, db_path=db_path)
        assert ok is True
        with get_db(db_path) as conn:
            row = Q.get_daily_market(conn, "2026-04-03")
        assert row["sh_index_close"] == 3100
        assert row["total_amount"] == 8888
        assert row["advance_count"] == 111
        assert row["limit_up_count"] == 55
        # 北向净额已下线（口径存疑）：即便采集结果带 net_buy_billion，也不得落库为事实，恒 None。
        assert row["northbound_net"] is None

    def test_northbound_net_decommissioned_from_capital_flow(self, db_path):
        """北向净额下线回归：capital_flow.northbound_net 也不得落库（口径存疑的兜底来源同样封堵）。"""
        flat = {
            "indices": {"sh_close": 3000, "sh_change_pct": 0.1},
            "capital_flow": {"northbound_net": 50.3},
        }
        ok = sync_daily_market_to_db("2026-04-11", flat, db_path=db_path)
        assert ok is True
        with get_db(db_path) as conn:
            row = Q.get_daily_market(conn, "2026-04-11")
        assert row["northbound_net"] is None

    def test_sync_advance_decline_zero_not_replaced(self, db_path):
        """advance_count / decline_count 为 0 时不应被 or 误判为缺省而改用另一字段。"""
        flat = {
            "market_breadth": {"advance_count": 0, "decline_count": 0, "up_count": 999, "down_count": 888},
        }
        ok = sync_daily_market_to_db("2026-04-10", flat, db_path=db_path)
        assert ok is True
        with get_db(db_path) as conn:
            row = Q.get_daily_market(conn, "2026-04-10")
        assert row["advance_count"] == 0
        assert row["decline_count"] == 0

    def test_sync_avg_price_above_ma5w_false_not_replaced_by_equally_weighted(self, db_path):
        """avg_price 明确为 False（线下）时不能用 or 回退到 equally_weighted。"""
        envelope = {
            "raw_data": {
                "moving_averages": {
                    "avg_price": {"above_ma5w": False},
                    "equally_weighted": {"above_ma5w": True},
                },
            },
        }
        ok = sync_daily_market_to_db("2026-04-12", envelope, db_path=db_path)
        assert ok is True
        with get_db(db_path) as conn:
            row = Q.get_daily_market(conn, "2026-04-12")
        assert row["avg_price_above_ma5w"] in (0, False)

    def test_sync_avg_price_above_ma5w_fallback_equally_weighted(self, db_path):
        """无 avg_price 键时仍可从 equally_weighted 取值。"""
        envelope = {
            "raw_data": {
                "moving_averages": {
                    "equally_weighted": {"above_ma5w": True},
                },
            },
        }
        ok = sync_daily_market_to_db("2026-04-13", envelope, db_path=db_path)
        assert ok is True
        with get_db(db_path) as conn:
            row = Q.get_daily_market(conn, "2026-04-13")
        assert row["avg_price_above_ma5w"] in (1, True)

    def test_sync_premium_30cm_from_style_factors(self, db_path):
        envelope = {
            "date": "2026-04-11",
            "raw_data": {
                "style_factors": {
                    "premium_snapshot": {
                        "first_board_10cm": {"premium_median": 1.1, "count": 5},
                        "first_board_20cm": {"premium_median": 2.2, "count": 3},
                        "first_board_30cm": {"premium_median": 3.3, "count": 1},
                        "second_board": {"premium_median": 4.4, "count": 2},
                    },
                },
            },
        }
        ok = sync_daily_market_to_db("2026-04-11", envelope, db_path=db_path)
        assert ok is True
        with get_db(db_path) as conn:
            row = Q.get_daily_market(conn, "2026-04-11")
        assert row["premium_10cm"] == 1.1
        assert row["premium_20cm"] == 2.2
        assert row["premium_30cm"] == 3.3
        assert row["premium_second_board"] == 4.4

    def test_sync_premium_capacity_and_first_open_from_style_factors(self, db_path):
        """容量票 / 一字首开溢价中位落 daily_market.premium_capacity / premium_first_open。"""
        envelope = {
            "date": "2026-04-12",
            "raw_data": {
                "style_factors": {
                    "premium_snapshot": {
                        "capacity_top10": {"premium_median": 1.79, "count": 10},
                        "yizi_first_open": {"premium_median": -0.71, "count": 2},
                    },
                },
            },
        }
        ok = sync_daily_market_to_db("2026-04-12", envelope, db_path=db_path)
        assert ok is True
        with get_db(db_path) as conn:
            row = Q.get_daily_market(conn, "2026-04-12")
        assert row["premium_capacity"] == 1.79
        assert row["premium_first_open"] == -0.71

    def test_sync_premium_capacity_first_open_none_when_snapshot_absent(self, db_path):
        """快照缺 capacity_top10 / yizi_first_open 时，两新列落 None 而非报错。"""
        envelope = {
            "date": "2026-04-13",
            "raw_data": {
                "style_factors": {
                    "premium_snapshot": {
                        "first_board_10cm": {"premium_median": 1.1, "count": 5},
                    },
                },
            },
        }
        ok = sync_daily_market_to_db("2026-04-13", envelope, db_path=db_path)
        assert ok is True
        with get_db(db_path) as conn:
            row = Q.get_daily_market(conn, "2026-04-13")
        assert row["premium_capacity"] is None
        assert row["premium_first_open"] is None


class TestArchiveDate:
    day = "2026-04-01"
    other = "2026-04-02"

    @pytest.mark.parametrize("bad", [
        {"date": other},
        {"date": other, "raw_data": {"date": day}},
        {"date": day, "raw_data": {"date": other}},
        {"raw_data": {"date": other}},
        {"date": None},
        {"date": day, "raw_data": {"date": None}},
        {"date": day, "raw_data": []},
    ])
    def test_invalid_snapshot_never_replaces_verified_market(self, db_path, tmp_path, monkeypatch, bad):
        pending = tmp_path / "pending.json"
        monkeypatch.setattr("db.dual_write.PENDING_WRITES_PATH", pending)
        assert sync_daily_market_to_db(self.day, {"date": self.day, "total_amount": 0}, db_path)
        with pytest.raises(ValueError):
            sync_daily_market_to_db(self.day, {**bad, "total_amount": 99}, db_path)
        with get_db(db_path) as conn:
            assert Q.get_daily_market(conn, self.day)["total_amount"] == 0
        assert not pending.exists()

    @pytest.mark.parametrize("source", ["archive", "pending", "serialized"])
    def test_invalid_retry_preserves_pending_and_previous_value(self, db_path, tmp_path, monkeypatch, source):
        pending = tmp_path / "pending.json"
        monkeypatch.setattr("db.dual_write.PENDING_WRITES_PATH", pending)
        assert sync_daily_market_to_db(self.day, {"total_amount": 1}, db_path)
        bad = {"date": self.day, "raw_data": {"date": self.other, "total_amount": 2}}
        row = {"date": self.day, "total_amount": 2}
        if source == "archive":
            path = tmp_path / "daily" / self.day / "post-market.yaml"
            path.parent.mkdir(parents=True)
            path.write_text(yaml.safe_dump(bad))
        else:
            row["raw_data"] = bad if source == "pending" else json.dumps(bad)
        record_pending("daily_market", row, "fixture")
        record_pending("daily_market", {"date": self.other, "total_amount": 3}, "fixture")
        assert retry_pending(db_path) == (1, 1)
        remaining, = json.loads(pending.read_text())
        assert remaining["data"] == row and "日期" in remaining["error"]
        with get_db(db_path) as conn:
            assert Q.get_daily_market(conn, self.day)["total_amount"] == 1
            assert Q.get_daily_market(conn, self.other)["total_amount"] == 3

    @pytest.mark.parametrize("bad_day", ["2026-02-30", "20260401", ""])
    def test_invalid_target_cannot_become_retry_path(self, db_path, tmp_path, monkeypatch, bad_day):
        pending = tmp_path / "pending.json"
        monkeypatch.setattr("db.dual_write.PENDING_WRITES_PATH", pending)
        record_pending("daily_market", {"date": bad_day, "total_amount": 3}, "fixture")
        assert retry_pending(db_path) == (0, 1)
        with get_db(db_path) as conn:
            assert not conn.execute("SELECT 1 FROM daily_market").fetchall()
        assert "日期" in json.loads(pending.read_text())[0]["error"]

    def test_mismatched_quotes_do_not_update_holdings(self, db_path):
        with get_db(db_path) as conn:
            hid = Q.upsert_holding(conn, stock_code="000001.SZ", stock_name="样本", entry_price=10, status="active")
            Q.update_holding(conn, hid, current_price=11)
        bad = {"date": self.day, "raw_data": {"date": self.other},
               "holdings_data": [{"code": "000001", "close": 20}]}
        with pytest.raises(ValueError):
            sync_holdings_quotes_from_post_market(self.day, bad, db_path)
        with get_db(db_path) as conn:
            assert conn.execute("SELECT current_price FROM holdings WHERE id=?", (hid,)).fetchone()[0] == 11

    def test_feedback_observation_date_is_independent(self, db_path):
        data = {"date": self.day, "raw_data": {"date": self.day, "total_amount": 0},
                "premium_backfill": {"prev_date": self.day, "trade_date": self.other}}
        assert sync_daily_market_to_db(self.day, data, db_path)
        with get_db(db_path) as conn:
            row = Q.get_daily_market(conn, self.day)
            assert row["total_amount"] == 0 and json.loads(row["raw_data"]) == data


class TestPendingWrites:
    def test_db_failure_writes_pending(self, tmp_path, sample_yaml_data, monkeypatch):
        pending_path = tmp_path / "pending_writes.json"
        monkeypatch.setattr("db.dual_write.PENDING_WRITES_PATH", pending_path)

        bad_db = tmp_path / "nonexistent_dir" / "bad.db"
        ok = sync_daily_market_to_db("2026-04-01", sample_yaml_data, db_path=bad_db)
        assert ok is False
        assert pending_path.exists()
        items = json.loads(pending_path.read_text())
        assert len(items) == 1
        assert items[0]["table"] == "daily_market"

    def test_retry_succeeds(self, db_path, tmp_path, sample_yaml_data, monkeypatch):
        pending_path = tmp_path / "pending_writes.json"
        monkeypatch.setattr("db.dual_write.PENDING_WRITES_PATH", pending_path)

        record_pending("daily_market", {"date": "2026-04-01", "total_amount": 99999.0}, "test error")
        assert pending_path.exists()

        succeeded, failed = retry_pending(db_path=db_path)
        assert succeeded == 1
        assert failed == 0

        with get_db(db_path) as conn:
            row = Q.get_daily_market(conn, "2026-04-01")
        assert row is not None


class TestReconcile:
    def test_reconcile_consistent(self, db_path, sample_yaml_data, tmp_path):
        sync_daily_market_to_db("2026-04-01", sample_yaml_data, db_path=db_path)

        daily_dir = tmp_path / "daily"
        day_dir = daily_dir / "2026-04-01"
        day_dir.mkdir(parents=True)
        with open(day_dir / "post-market.yaml", "w", encoding="utf-8") as f:
            yaml.dump(sample_yaml_data, f, allow_unicode=True)

        diffs = reconcile_daily_market(db_path=db_path, daily_dir=daily_dir)
        assert len(diffs) == 0

    def test_reconcile_detects_mismatch(self, db_path, sample_yaml_data, tmp_path):
        sync_daily_market_to_db("2026-04-01", sample_yaml_data, db_path=db_path)

        modified = {**sample_yaml_data, "total_amount": 99999.0}
        daily_dir = tmp_path / "daily"
        day_dir = daily_dir / "2026-04-01"
        day_dir.mkdir(parents=True)
        with open(day_dir / "post-market.yaml", "w", encoding="utf-8") as f:
            yaml.dump(modified, f, allow_unicode=True)

        diffs = reconcile_daily_market(db_path=db_path, daily_dir=daily_dir)
        assert len(diffs) >= 1
        assert any(d.get("field") == "total_amount" for d in diffs)

    def test_reconcile_detects_missing(self, db_path, sample_yaml_data, tmp_path):
        daily_dir = tmp_path / "daily"
        day_dir = daily_dir / "2026-04-01"
        day_dir.mkdir(parents=True)
        with open(day_dir / "post-market.yaml", "w", encoding="utf-8") as f:
            yaml.dump(sample_yaml_data, f, allow_unicode=True)

        diffs = reconcile_daily_market(db_path=db_path, daily_dir=daily_dir)
        assert len(diffs) == 1
        assert diffs[0]["issue"] == "missing_in_db"

    @pytest.mark.parametrize("file_value,raw_value,column", [
        (None, 0, 0), (0, None, None), (0, 0, None), (0, None, 0), (0, 2, 0),
    ])
    def test_reconcile_zero_and_missing(self, db_path, tmp_path, file_value, raw_value, column):
        day = "2026-04-01"
        path = tmp_path / "daily" / day / "post-market.yaml"
        path.parent.mkdir(parents=True)

        def envelope(value):
            data = {"date": day}
            if value is not None:
                data["total_amount"] = value
            return {"date": day, "raw_data": data}

        path.write_text(yaml.safe_dump(envelope(file_value)), encoding="utf-8")
        with get_db(db_path) as conn:
            Q.upsert_daily_market(conn, {"date": day, "total_amount": column, "raw_data": envelope(raw_value)})
        diffs = reconcile_daily_market(db_path, path.parent.parent)
        assert diffs == [{"date": day, "field": "total_amount", "yaml": file_value,
                          "db": column, "db_raw": raw_value}]

    @pytest.mark.parametrize("side", ["yaml", "db"])
    @pytest.mark.parametrize("broken", [
        {"date": "2026-04-02", "raw_data": {"total_amount": 1}},
        {"date": "2026-04-01", "raw_data": {"date": "2026-04-02", "total_amount": 1}},
        {"raw_data": []}, {"total_amount": {"private": 1}}, None,
    ])
    def test_reconcile_bad_archive_and_continue(self, db_path, tmp_path, side, broken):
        day = "2026-04-01"
        root = tmp_path / "daily"
        path = root / day / "post-market.yaml"
        path.parent.mkdir(parents=True)
        valid = {"date": day, "total_amount": 1}
        assert sync_daily_market_to_db(day, valid, db_path)
        path.write_text(yaml.safe_dump(valid), encoding="utf-8")
        if side == "yaml":
            path.write_text("raw_data: [" if broken is None else yaml.safe_dump(broken), encoding="utf-8")
        else:
            with get_db(db_path) as conn:
                conn.execute("UPDATE daily_market SET raw_data=? WHERE date=?",
                             ("{" if broken is None else json.dumps(broken), day))
        later = root / "2026-04-02" / "post-market.yaml"
        later.parent.mkdir()
        later.write_text("total_amount: 0\n", encoding="utf-8")
        files = [db_path, path, later]
        before = [(f.read_bytes(), f.stat().st_mtime_ns) for f in files]
        assert reconcile_daily_market(db_path, root) == [
            {"date": day, "issue": "invalid_yaml" if side == "yaml" else "invalid_db_envelope"},
            {"date": "2026-04-02", "issue": "missing_in_db"},
        ]
        assert before == [(f.read_bytes(), f.stat().st_mtime_ns) for f in files]

    def test_reconcile_db_only_day_and_empty_input(self, db_path, tmp_path):
        root = tmp_path / "daily"
        assert reconcile_daily_market(db_path, root) == [{"issue": "no_records"}]
        assert sync_daily_market_to_db("2026-04-01", {"total_amount": 0}, db_path)
        assert reconcile_daily_market(db_path, root) == [{"date": "2026-04-01", "issue": "missing_in_yaml"}]
        assert not root.exists()
        root.mkdir()
        assert reconcile_daily_market(db_path, root) == [{"date": "2026-04-01", "issue": "missing_in_yaml"}]

    def test_reconcile_legacy_zero_and_independent_column(self, db_path, tmp_path):
        day = "2026-04-01"
        path = tmp_path / "daily" / day / "post-market.yaml"
        path.parent.mkdir(parents=True)
        path.write_text("total_volume: 0\n", encoding="utf-8")
        with get_db(db_path) as conn:
            Q.upsert_daily_market(conn, {"date": day, "total_amount": 0, "limit_up_count": 5,
                                         "raw_data": {"total_amount": 0}})
        assert reconcile_daily_market(db_path, path.parent.parent) == []

    def test_reconcile_cli_reports_invalid_values_without_printing_them(self, db_path, tmp_path, monkeypatch, capsys):
        from db import cli

        root = tmp_path / "daily"
        monkeypatch.setattr(cli, "reconcile_daily_market", lambda: reconcile_daily_market(db_path, root))
        cli._cmd_reconcile()
        assert "no_records" in capsys.readouterr().out
        day = "2026-04-01"
        path = root / day / "post-market.yaml"
        path.parent.mkdir(parents=True)
        path.write_text("total_amount: 0\n", encoding="utf-8")
        assert sync_daily_market_to_db(day, {"total_amount": 0}, db_path)
        cli._cmd_reconcile()
        assert "数据一致" in capsys.readouterr().out
        with get_db(db_path) as conn:
            conn.execute("UPDATE daily_market SET total_amount='unexpected text' WHERE date=?", (day,))
        cli._cmd_reconcile()
        output = capsys.readouterr().out
        assert "invalid_db_value" in output and "unexpected text" not in output

    def test_reconcile_invalid_day_and_non_file(self, db_path, tmp_path):
        root = tmp_path / "daily"
        (root / "2026-02-30").mkdir(parents=True)
        (root / "2026-02-30" / "post-market.yaml").write_text("total_amount: 1\n", encoding="utf-8")
        (root / "2026-04-01" / "post-market.yaml").mkdir(parents=True)
        assert reconcile_daily_market(db_path, root) == [
            {"issue": "invalid_date"}, {"date": "2026-04-01", "issue": "invalid_yaml"},
        ]

    @pytest.mark.parametrize("body", [
        "total_amount: !!bool unexpected", "total_amount: !!timestamp unexpected",
        "total_amount: !!int ''", pytest.param(None, id="permission-denied"),
    ])
    def test_reconcile_load_error_is_local_to_day(self, db_path, tmp_path, monkeypatch, body):
        root = tmp_path / "daily"
        path = root / "2026-04-01" / "post-market.yaml"
        path.parent.mkdir(parents=True)
        path.write_text(body or "total_amount: 1", encoding="utf-8")
        assert sync_daily_market_to_db("2026-04-02", {"total_amount": 0}, db_path)
        if body is None:
            original = type(path).stat

            def deny_one(item, *args, **kwargs):
                if item == path:
                    raise PermissionError("unexpected")
                return original(item, *args, **kwargs)

            monkeypatch.setattr(type(path), "stat", deny_one)
        assert reconcile_daily_market(db_path, root) == [
            {"date": "2026-04-01", "issue": "invalid_yaml"},
            {"date": "2026-04-02", "issue": "missing_in_yaml"},
        ]


class TestHoldingsQuoteDetailsFromEnvelope:
    def test_close_and_pnl(self):
        env = {"holdings_data": [{"code": "688041", "close": 100.0, "pnl_pct": 5.5}]}
        m = holdings_quote_details_from_envelope(env)
        assert m["688041"]["close"] == 100.0
        assert m["688041"]["pnl_pct"] == 5.5

    def test_skips_error_rows(self):
        env = {"holdings_data": [{"code": "300750", "error": "timeout"}]}
        assert holdings_quote_details_from_envelope(env) == {}


class TestSyncHoldingsQuotes:
    def test_writes_close_to_current_price(self, db_path):
        with get_db(db_path) as conn:
            hid = Q.upsert_holding(
                conn,
                stock_code="300750.SZ",
                stock_name="宁德时代",
                entry_price=100.0,
                status="active",
            )
        envelope = {"holdings_data": [{"code": "300750", "close": 105.5}]}
        n = sync_holdings_quotes_from_post_market("2026-04-02", envelope, db_path=db_path)
        assert n == 1
        with get_connection(db_path) as conn:
            row = conn.execute(
                "SELECT current_price FROM holdings WHERE id = ?",
                (hid,),
            ).fetchone()
        assert row["current_price"] == 105.5

    def test_matches_suffix_variants(self, db_path):
        with get_db(db_path) as conn:
            hid = Q.upsert_holding(
                conn,
                stock_code="688041",
                stock_name="海光",
                entry_price=200.0,
                status="active",
            )
        envelope = {"holdings_data": [{"code": "688041.SH", "close": 195.0}]}
        assert sync_holdings_quotes_from_post_market("2026-04-02", envelope, db_path=db_path) == 1
        with get_connection(db_path) as conn:
            row = conn.execute(
                "SELECT current_price FROM holdings WHERE id = ?",
                (hid,),
            ).fetchone()
        assert row["current_price"] == 195.0

    def test_skips_error_rows_and_empty_envelope(self, db_path):
        assert sync_holdings_quotes_from_post_market("2026-04-02", {}, db_path=db_path) == 0
        envelope = {"holdings_data": [{"code": "300750", "error": "timeout"}]}
        assert sync_holdings_quotes_from_post_market("2026-04-02", envelope, db_path=db_path) == 0


class TestPremiumBackfill:
    def test_premium_backfill_updates_db(self, db_path, sample_yaml_data):
        sync_daily_market_to_db("2026-04-01", sample_yaml_data, db_path=db_path)
        with get_db(db_path) as conn:
            row = Q.get_daily_market(conn, "2026-04-01")
            assert row["premium_10cm"] is None

            Q.update_premium(conn, "2026-04-01", premium_10cm=2.5, premium_20cm=5.0, premium_30cm=1.25)
            row = Q.get_daily_market(conn, "2026-04-01")
            assert row["premium_10cm"] == 2.5
            assert row["premium_20cm"] == 5.0
            assert row["premium_30cm"] == 1.25
