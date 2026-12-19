"""sync_metrics_gsheets.py 单元测试（隔离临时 SQLite + mock 外部 CLI）。"""
from __future__ import annotations

import json
import sqlite3
import subprocess
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from tools import sync_metrics_gsheets as mod


def _init_sample_db(db_path: Path) -> None:
    conn = sqlite3.connect(db_path)
    conn.executescript(
        """
        CREATE TABLE daily_market (
            date TEXT PRIMARY KEY,
            sh_index_close REAL,
            sh_index_change_pct REAL,
            sz_index_change_pct REAL,
            total_amount REAL,
            advance_count INTEGER,
            decline_count INTEGER,
            limit_up_count INTEGER,
            limit_down_count INTEGER,
            seal_rate REAL,
            broken_rate REAL,
            highest_board INTEGER,
            premium_10cm REAL,
            premium_20cm REAL,
            premium_30cm REAL,
            premium_second_board REAL,
            premium_capacity REAL,
            premium_first_open REAL,
            margin_balance REAL,
            continuous_board_counts TEXT,
            raw_data TEXT
        );
        CREATE TABLE daily_new_high_stats (
            date TEXT PRIMARY KEY,
            market_count INTEGER,
            new_high_count INTEGER,
            sector_summary_json TEXT
        );
        CREATE TABLE daily_volume_concentration (
            date TEXT PRIMARY KEY,
            top_n INTEGER,
            total_amount_billion REAL,
            market_total_billion REAL
        );
        CREATE TABLE sector_crowding_daily (
            date TEXT PRIMARY KEY,
            market_total_billion REAL,
            sectors_json TEXT
        );
        CREATE TABLE trend_leader_pool (
            code TEXT,
            name TEXT,
            sw_l2 TEXT,
            first_limit_date TEXT,
            entered_date TEXT,
            last_seen_date TEXT,
            days_in_pool INTEGER,
            status TEXT,
            exit_date TEXT,
            exit_reason TEXT
        );
        CREATE TABLE trading_cognitions (
            cognition_id TEXT PRIMARY KEY,
            category TEXT,
            sub_category TEXT,
            title TEXT,
            time_horizon TEXT,
            evidence_level TEXT,
            status TEXT,
            first_observed_date TEXT,
            instance_count INTEGER,
            validated_count INTEGER,
            invalidated_count INTEGER,
            confidence REAL,
            tags TEXT
        );
        """
    )

    raw_17 = json.dumps(
        {
            "promotion_backfill": {
                "trade_date": "2026-12-18",
                "prev_date": "2026-12-17",
                "first_to_second": {"base": 40, "promoted": 8, "rate": 0.2},
            },
            "raw_data": {
                "board_break_feedback": {
                    "status": "ok",
                    "sample_count": 5,
                    "open_mean_pct": -2.59,
                    "close_mean_pct": 0.09,
                    "relimit_rate": 0.2,
                },
                "limit_cpt_list": {
                    "data": [
                        {"name": "机器人概念", "up_nums": 19},
                        {"name": "新能源汽车", "up_nums": 15},
                    ]
                },
                "forex": {"usd_cny": {"close": 6.706}},
                "risk_indicators": {"us10y": {"close": 4.9}},
                "commodities": {"gold": {"change_pct": 0.63}},
            },
        },
        ensure_ascii=False,
    )
    raw_18 = json.dumps(
        {
            "raw_data": {
                "board_break_feedback": {
                    "status": "partial",
                    "sample_count": 3,
                    "open_mean_pct": -1.1,
                    "close_mean_pct": 2.45,
                    "relimit_rate": 0.3333,
                },
                "limit_cpt_list": {
                    "data": [
                        {"name": "端侧AI", "up_nums": 12},
                        {"name": "网络安全", "up_nums": 9},
                    ]
                },
                "forex": {"usd_cny": {"close": 6.712}},
                "risk_indicators": {"us10y": {"close": 4.88}},
                "commodities": {"gold": {"change_pct": -0.25}},
            }
        },
        ensure_ascii=False,
    )
    cb_17 = json.dumps({"4": ["首开股份"], "3": ["电科芯片"], "2": ["汇源通信", "二六三"], "1": ["甲"] * 40}, ensure_ascii=False)
    cb_18 = json.dumps({"3": ["汇源通信", "国光电器"], "2": ["太极股份", "海能达"], "1": ["乙"] * 30}, ensure_ascii=False)

    conn.execute(
        """
        INSERT INTO daily_market VALUES
        ('2026-12-17', 3616.04, -0.17, -0.25, 13514.17, 2726, 2615, 48, 8, 64.0, 36.0, 4, 2.32, 4.2, NULL, 3.02, 0.42, 10.04, 22300.79, ?, ?),
        ('2026-12-18', 3619.74, 0.10, 0.35, 13466.43, 1927, 3793, 50, NULL, 74.6, 25.4, 3, 1.80, 2.95, 0.99, 4.38, 1.86, 7.37, 22328.93, ?, ?)
        """,
        (cb_17, raw_17, cb_18, raw_18),
    )
    conn.execute(
        """
        INSERT INTO daily_new_high_stats VALUES
        ('2026-12-17', 5577, 13, ?),
        ('2026-12-18', 5600, 10, ?)
        """,
        (
            json.dumps(
                [
                    {
                        "industry": "汽车零部件",
                        "count": 3,
                        "stocks": [{"name": "光洋股份"}, {"name": "模塑科技"}],
                    }
                ],
                ensure_ascii=False,
            ),
            json.dumps(
                [
                    {
                        "industry": "半导体",
                        "count": 4,
                        "stocks": [{"name": "北方华创"}, {"name": "中芯国际"}],
                    }
                ],
                ensure_ascii=False,
            ),
        ),
    )
    conn.execute(
        """
        INSERT INTO daily_volume_concentration VALUES
        ('2026-12-18', 20, 1385.53, 13466.43)
        """
    )

    # 3 个交易日，检验分位严格截至当行日期（防未来函数）及 share_pct=None 回退
    crowding_days = [
        (
            "2026-12-16",
            10000.0,
            [
                {"code": "801080.SI", "name": "电子", "level": "L1", "amount_billion": 1000.0, "share_pct": None},
                {"code": "801081.SI", "name": "半导体L2", "level": "L2", "amount_billion": 500.0, "share_pct": 5.0},
            ],
        ),
        (
            "2026-12-17",
            10000.0,
            [
                {"code": "801080.SI", "name": "电子", "level": "L1", "amount_billion": 800.0, "share_pct": 8.0},
            ],
        ),
        (
            "2026-12-18",
            10000.0,
            [
                {"code": "801080.SI", "name": "电子", "level": "L1", "amount_billion": 1500.0, "share_pct": 15.0},
            ],
        ),
    ]
    for d, mkt, items in crowding_days:
        conn.execute(
            "INSERT INTO sector_crowding_daily VALUES (?, ?, ?)",
            (d, mkt, json.dumps(items, ensure_ascii=False)),
        )

    conn.execute(
        """
        INSERT INTO trend_leader_pool VALUES
        ('002609', '捷顺科技', 'IT服务Ⅱ', '2026-12-18', '2026-12-18', '2026-12-18', 1, 'active', NULL, NULL),
        ('300638', '广和通', '通信设备', '2026-12-10', '2026-12-10', '2026-12-16', 5, 'exited', '2026-12-17', '收盘跌破MA10')
        """
    )

    conn.execute(
        """
        INSERT INTO trading_cognitions VALUES
        ('cog_001', 'position', 'ma_support', '主线加速拥挤后处理节奏而非方向', 'swing', 'hypothesis', 'active', '2026-05-06', 14, 3, 1, 0.75, '["主线加速","等分歧"]')
        """
    )

    conn.commit()
    conn.close()


def test_build_all_tabs_structure_and_missing_not_zero(tmp_path: Path) -> None:
    db_path = tmp_path / "trade.db"
    _init_sample_db(db_path)

    # 准备一份含同花顺实盘账本敏感小节的模拟手写复盘，核验账本被 100% 整段剥离且市场结构正常抽取
    rev_root = tmp_path / "handwritten-review"
    (rev_root / "2026-12-17").mkdir(parents=True)
    (rev_root / "2026-12-17" / "supplement.md").write_text(
        """### 12.17 周四复盘（1.35 万亿新地量下情绪破冰 · 高度破 4 板）

#### 1）12-16 当日最票、断板反包 PK 与连跌停反馈
前日反馈段落，不应抢占今日定稿。

#### 3）跨日情绪核心（定稿 2 只）
| 股票与代码 | 节点与标签 |
| --- | --- |
| **电科网安** `002268.SZ` | 1127 |
| **二六三** `002467.SZ` | 1217 |

#### 4）连续跌停
[事实] 12-17 非 ST 连续跌停由 9 只收敛至 5 只。

#### 6）断板反包候选
| PK 排名 | 代码与名称 |
| --- | --- |
| 第 1 名 | **兆威机电** `003021` |
| 第 2 名 | **铁流股份** `603926` |

#### 9）题材分组
##### 1. 人形机器人／物理 AI（12 涨停）⬆️⬆️
##### 2. 端侧 AI／消费电子（6 涨停）⬆️⬆️
##### 3. 网络安全／国产算力（11 涨停）⬆️⬆️

#### 10）12-17 同花顺投资账本实盘交易与主观复盘整合
账户总资产 999999，持 1000 股，fundKey=SECRET123，资金账号: 12345678。

#### 12）当日最票（定稿 3 只：二六三、首开股份、北特科技）
""",
        encoding="utf-8",
    )

    tabs = mod.build_all_tabs(
        db_path,
        review_root=rev_root,
        market_days=0,
        sector_days=60,
        input_by="TEST",
        synced_at="2026-12-19 17:15:00+08:00",
    )
    by_name = {t.name: t for t in tabs}
    # 极简晴雨表模式：仅输出 06_可视化总览 + 07_图表源数据 两个受控分页
    assert list(by_name.keys()) == [mod.TAB_DASHBOARD, mod.TAB_CHART_DATA]

    # 直接核验底层大盘与拥挤度提取器（缺失值不补零、无未来函数）
    conn = mod._open_readonly_db(db_path)
    try:
        mkt = mod._build_market_tab(conn, limit_days=0)
        crowd = mod._build_crowding_tab(conn, sector_days=60)
    finally:
        conn.close()

    assert len(mkt.rows) == 2
    row_18, row_17 = mkt.rows[0], mkt.rows[1]
    assert row_18[0] == "2026-12-18"
    assert row_18[9] == ""  # limit_down_count 为 None -> ""
    assert row_18[19] == 10  # new_high_count
    assert row_18[20] == round(1385.53 / 13466.43 * 100.0, 2)
    assert row_18[22] == round((13466.43 / 13514.17 - 1.0) * 100.0, 2)
    assert row_18[23] == ""
    assert row_18[24] == 20.0
    assert row_18[25] == -1.1
    assert row_18[26] == 2.45
    assert row_17[15] == ""  # premium_30cm 为 None -> ""
    assert row_17[23] == 6.0

    # 行业拥挤度：只取 L1，历史分位严格截至当行日期（防未来函数），支持 share_pct=None 回退
    assert len(crowd.rows) == 3
    crowd_by_date = {r[0]: r for r in crowd.rows}
    assert crowd_by_date["2026-12-16"][4] == 10.0
    assert crowd_by_date["2026-12-16"][5] == 100.0
    assert crowd_by_date["2026-12-17"][5] == 50.0
    assert crowd_by_date["2026-12-18"][7] == "过热(≥90%)"

    # 图表源数据（23 列 A..W 紧凑排布）：时间升序（左旧→右新），含连板/跌停与880005涨跌家数区块
    cd = by_name[mod.TAB_CHART_DATA]
    assert len(cd.headers) == 23
    assert cd.rows[0][0] == "12-17"
    assert cd.rows[1][0] == "12-18"
    assert cd.rows[0][3] == 8  # 跌停家数
    assert cd.rows[0][4] == 4  # 最高连板
    assert cd.rows[1][5] == 20.0  # 1进2晋级率
    assert cd.rows[1][12] == -1.1  # 断板开盘溢价
    assert cd.rows[1][13] == 2.45  # 断板收盘溢价
    assert cd.rows[0][14] == "半导体"  # 近30日新高累计最多（4 > 3）
    assert cd.rows[0][15] == 4
    assert cd.rows[1][17] == "12-18"
    assert cd.rows[1][18] == 1927  # 上涨家数
    assert cd.rows[1][19] == ""  # 仅 2 天样本，MA5 留空不补零

    # 可视化总览顶部 KPI
    dash = by_name[mod.TAB_DASHBOARD]
    assert dash.rows[0][0] == "2026-12-18"
    assert "20.0%" in dash.rows[0][3]
    assert "-1.1% / 2.45%" == dash.rows[0][6]
    assert "端侧AI(12)" in dash.rows[0][7]
    assert "22328.93" in dash.rows[0][7]


@pytest.mark.parametrize(
    "bad_text",
    [
        "fundKey=abc123",
        "资金账号: 12345678",
        "来源：同花顺投资账本",
        "账户总资产 500000",
        "持 1000 股",
    ],
)
def test_privacy_gate_blocks_sensitive_payload(bad_text: str) -> None:
    tab = mod.TabPayload(name="test", headers=["标题"], rows=[[bad_text]])
    with pytest.raises(RuntimeError, match="隐私红线硬拦截"):
        mod.check_privacy_rows(tab)


def test_verify_private_spreadsheet_blocks_shared_and_trashed() -> None:
    with patch.object(mod, "_run_cli", return_value=json.dumps({"id": "abc123456789", "name": "表", "shared": True})):
        with pytest.raises(RuntimeError, match="处于共享状态"):
            mod.verify_private_spreadsheet("abc123456789")

    with patch.object(mod, "_run_cli", return_value=json.dumps({"id": "abc123456789", "name": "表", "trashed": True})):
        with pytest.raises(RuntimeError, match="位于回收站"):
            mod.verify_private_spreadsheet("abc123456789")


def test_dry_run_never_calls_external_cli_and_dumps_csv(tmp_path: Path) -> None:
    db_path = tmp_path / "trade.db"
    _init_sample_db(db_path)
    csv_dir = tmp_path / "csv_out"

    with patch.object(mod, "_run_cli") as mock_cli:
        receipt = mod.sync_to_gsheets(
            db_path=db_path,
            manifest_path=tmp_path / "manifest.json",
            spreadsheet_id=None,
            title="测试表",
            create_if_missing=True,
            market_days=0,
            sector_days=60,
            input_by="USER",
            dry_run=True,
            skip_format=False,
            dump_csv_dir=csv_dir,
        )

    mock_cli.assert_not_called()
    assert receipt["status"] == "dry_run_ok"
    assert receipt["privacy_gate"] == "passed"
    assert len(receipt["csv_files"]) == len(mod.MANAGED_TABS)
    assert (csv_dir / f"{mod.TAB_DASHBOARD}.csv").is_file()
    assert (csv_dir / f"{mod.TAB_CHART_DATA}.csv").is_file()


def test_create_and_sync_flow_uses_raw_batch_and_saves_manifest(tmp_path: Path) -> None:
    db_path = tmp_path / "trade.db"
    _init_sample_db(db_path)
    manifest_path = tmp_path / "manifest.json"

    captured_batch_ops: list[dict] = []
    captured_raw_reqs: list[dict] = []

    def fake_run_cli(binary: str, args: list[str], *, max_retries: int = 3) -> str:
        if binary == "gsheets" and args[:2] == ["mutate", "create"]:
            return json.dumps({"spreadsheetId": "1AbCdEfGhIjKlMnOpQrStUvWxYz"})
        if binary == "gdrive" and args[:2] == ["readonly", "info"]:
            return json.dumps({"id": "1AbCdEfGhIjKlMnOpQrStUvWxYz", "name": "A股短线统计驾驶舱", "shared": False, "trashed": False})
        if binary == "gsheets" and args[:2] == ["readonly", "info"]:
            return json.dumps({"sheets": [{"properties": {"sheetId": 0, "title": mod.TAB_DASHBOARD}, "charts": []}]})
        if binary == "gsheets" and args[:2] == ["readonly", "list-sheets"]:
            # 第一次只返回默认 Sheet1，后续返回全部受控分页
            if not captured_batch_ops and not hasattr(fake_run_cli, "listed_once"):
                fake_run_cli.listed_once = True  # type: ignore[attr-defined]
                return json.dumps([{"sheetId": 0, "title": "Sheet1"}])
            return json.dumps([{"sheetId": idx, "title": name} for idx, name in enumerate(mod.MANAGED_TABS)])
        if binary == "gsheets" and args[:2] == ["mutate", "batch"]:
            assert "--value-input" in args and "RAW" in args
            f_idx = args.index("-f") + 1
            captured_batch_ops.extend(json.loads(Path(args[f_idx]).read_text(encoding="utf-8")))
            return "{}"
        if binary == "gsheets" and args[:2] == ["mutate", "raw-batch"]:
            f_idx = args.index("-f") + 1
            captured_raw_reqs.extend(json.loads(Path(args[f_idx]).read_text(encoding="utf-8"))["requests"])
            return "{}"
        return "{}"

    with patch.object(mod, "_run_cli", side_effect=fake_run_cli):
        receipt = mod.sync_to_gsheets(
            db_path=db_path,
            manifest_path=manifest_path,
            spreadsheet_id=None,
            title="A股短线统计驾驶舱",
            create_if_missing=True,
            market_days=0,
            sector_days=60,
            input_by="USER",
            dry_run=False,
            skip_format=False,
            dump_csv_dir=None,
        )

    assert receipt["status"] == "synced"
    assert receipt["created"] is True
    assert receipt["shared"] is False
    assert receipt["dashboard_charts"] == 7
    assert receipt["spreadsheet_id"] == "1AbCdEfGhIjKlMnOpQrStUvWxYz"
    assert manifest_path.is_file()

    # 每个 Tab 都有 clear + write，且 write 全部带 RAW
    write_ops = [op for op in captured_batch_ops if op["op"] == "write"]
    assert len(write_ops) == len(mod.MANAGED_TABS)
    assert all(op["value_input"] == "RAW" for op in write_ops)

    # raw-batch 包含置顶分页 + 7 张原生嵌入式图表（3排双栏 + 1张880005通栏）
    add_charts = [r for r in captured_raw_reqs if "addChart" in r]
    assert len(add_charts) == 7
    chart_types = [r["addChart"]["chart"]["spec"]["basicChart"]["chartType"] for r in add_charts]
    assert chart_types == ["COMBO", "COMBO", "LINE", "LINE", "LINE", "BAR", "LINE"]


def test_compute_breadth_ma_block_accuracy_and_missing_gap() -> None:
    # 构造 6 个交易日（降序，模仿 market_tab.rows），其中倒数第 2 天缺失上涨家数
    def _row(d: str, adv: object) -> list[object]:
        r: list[object] = [""] * 36
        r[0] = d
        r[5] = adv
        return r

    mkt = mod.TabPayload(
        name=mod.TAB_MARKET,
        headers=[],
        rows=[
            _row("2026-12-18", 2000),
            _row("2026-12-17", ""),
            _row("2026-12-16", 1500),
            _row("2026-12-15", 2500),
            _row("2026-12-14", 3000),
            _row("2026-12-13", 1000),
        ],
    )
    block = mod._compute_breadth_ma_block(mkt, days=10)
    assert len(block) == 6
    assert block[0] == ["12-13", 1000, "", "", "", ""]
    assert block[4] == ["12-17", "", "", "", "", ""]  # 缺失日留空不补零
    # 12-18 为第 5 个有效样本：(1000+3000+2500+1500+2000)/5 = 2000.0
    assert block[5] == ["12-18", 2000, 2000.0, "", "", ""]


def test_extract_spreadsheet_id_supports_text_and_json() -> None:
    assert (
        mod._extract_spreadsheet_id("Created: A股短线统计驾驶舱 (ID: 1j3ZK4S6NFZkk8PNbStEOoULJKVOgVuo8xVifUh6oljs)")
        == "1j3ZK4S6NFZkk8PNbStEOoULJKVOgVuo8xVifUh6oljs"
    )
    assert (
        mod._extract_spreadsheet_id('{"spreadsheetId": "1AbCdEfGhIjKlMnOpQrStUvWxYz"}')
        == "1AbCdEfGhIjKlMnOpQrStUvWxYz"
    )


def test_run_cli_retries_on_rate_limit() -> None:
    resp_429 = MagicMock(spec=subprocess.CompletedProcess, returncode=1, stdout="", stderr="Error 429: RATE_LIMIT_EXCEEDED")
    resp_ok = MagicMock(spec=subprocess.CompletedProcess, returncode=0, stdout='{"ok": true}', stderr="")

    with patch("subprocess.run", side_effect=[resp_429, resp_ok]) as mock_run, patch("time.sleep") as mock_sleep:
        out = mod._run_cli("gsheets", ["readonly", "info", "abc"], max_retries=2)

    assert out == '{"ok": true}'
    assert mock_run.call_count == 2
    mock_sleep.assert_called_once_with(4.0)
