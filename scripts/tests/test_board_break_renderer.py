"""scripts/tests/test_board_break_renderer.py"""
from services.board_break import renderer, scorer


def _result(candidates, empty_kind=None):
    return {"status": "ok", "date": "2026-07-04", "prev_trade_date": "2026-07-03",
            "candidates": candidates, "rejects": {"st": 1}, "empty_kind": empty_kind,
            "sources": {"prev_limit_up": {"ok": True, "source": "akshare"},
                        "today_limit_up": {"ok": True, "source": "akshare"},
                        "today_limit_down": {"ok": True, "source": "akshare"}}}


def _scored_one():
    """经真实 `scorer.build_fact_card` + `score_all` 生成（不走手写假 fixture）：
    只 mock 掉外部取数入参（ann_result/holder_result=None、earnings_rows=[]、
    adj_factors=None），揭露 ref_price 透传链路真实断裂点——`build_fact_card` 若不
    回传 `ref_price` 字段，`ref_price_cell` 会渲染成 "—" 而非 "10.6"。
    """
    cand = {
        "code": "600002", "name": "某票", "limit_times": 3, "pct_chg": 2.1,
        "close": 10.0, "ref_price": 10.6, "industry": "计算机", "bars": [],
    }
    card = scorer.build_fact_card(
        cand, main_sectors={"计算机"}, ann_result=None, holder_result=None,
        earnings_rows=[], adj_factors=None,
    )
    return scorer.score_all([card])


def test_report_contains_rule_header_and_redline():
    scored = _scored_one()
    md = renderer.render_daily(_result(scored), scored, None)
    assert "断板反包观察清单" in md and "非买卖建议" in md and "[判断]" in md


def test_evidence_block_rendered_including_zero_score():
    scored = _scored_one()
    md = renderer.render_daily(_result(scored), scored, None)
    assert "打分依据明细" in md and "计算机」∈ 当日主线" in md
    assert "近期涨幅辨识度" in md
    # ann/holder/earnings 全 mock 为不可用 → macd 维度因复权因子缺失整体降级 missing
    assert "维度缺失：前复权失败/样本不足120根/末根非T日" in md


def test_ref_price_and_fact_marks():
    """揭露性测试：ref_price 若在 scorer.build_fact_card 层丢失透传，本用例在修复前必须失败。"""
    scored = _scored_one()
    md = renderer.render_daily(_result(scored), scored, None)
    assert "10.6" in md and "机械换算" in md


def test_pk_none_renders_dash():
    scored = _scored_one()
    md = renderer.render_daily(_result(scored), scored, None)
    # 定位候选表数据行：pk_result=None 时 PK 列须显式渲染 "—"（不接受恒真的宽松断言）
    data_lines = [line for line in md.splitlines() if line.startswith("| 600002")]
    assert data_lines and "| — |" in data_lines[0]


def test_empty_candidates_source_ok_empty():
    md = renderer.render_daily(_result([], empty_kind="source_ok_empty"), [], None)
    assert "今日无断板反包候选（昨日无连板≥2 的入口票）" in md
    assert "核心数据源全部成功" in md


def test_empty_candidates_rule_filtered_empty():
    md = renderer.render_daily(_result([], empty_kind="rule_filtered_empty"), [], None)
    assert "今日无断板反包候选（有入口票但全部被规则剔除，明细见脚注）" in md
    assert "核心数据源全部成功" in md


def test_evidence_detail_pipe_and_newline_escaped_in_table_cell():
    scored = _scored_one()
    scored[0]["evidences"][0]["detail"] = "A|B\nC"
    md = renderer.render_daily(_result(scored), scored, None)
    row = next(line for line in md.splitlines() if "A｜B C" in line)
    # 三列表格：转义后行内只剩 4 个竖线分隔符（表格结构未被自由文本中的 "|" 破坏）
    assert row.count("|") == 4


def test_cell_none_value_renders_blank_not_literal_none():
    """门1 correctness 复查：`c.get("name", "")` 的 default 只在键缺失时生效，
    若上游给出显式 None（如行业分类为空的个股），`_cell` 须兜底为空串，不得把
    Python 的 `str(None)` 泄漏成表格里的字面量 "None"。"""
    scored = _scored_one()
    scored[0]["industry"] = None
    md = renderer.render_daily(_result(scored), scored, None)
    row = next(line for line in md.splitlines() if line.startswith("| 600002"))
    assert "None" not in row


def test_empty_candidates_message_lines_adjacent_no_stray_blank():
    """门1 correctness 复查：空候选提示与「核心数据源全部成功」须相邻展示，
    `_blank_wrapped` 复用不得在两句话之间插入多余空行。"""
    md = renderer.render_daily(_result([], empty_kind="source_ok_empty"), [], None)
    lines = md.splitlines()
    idx = next(i for i, line in enumerate(lines) if "今日无断板反包候选" in line)
    assert lines[idx + 1] == "核心数据源全部成功，本次为真实空候选（非采集故障）。"


def test_source_failed_report():
    md = renderer.render_source_failed({"status": "source_failed", "date": "2026-07-04",
                                        "failed_sources": {"today_limit_up": "接口超时"}})
    assert "数据失败" in md and "不产出候选清单" in md


def test_push_only_pk_no_weighted_ranking_or_selection():
    scored = [{"code": str(600000 + i), "name": f"样本{i}", "rank_score": i,
               "total": 8 - i, "pct_chg": -1.25, "evidences": [{"detail": "完整依据"}]}
              for i in range(1, 8)]
    ranks = dict(zip(["600004", "600002", "600005"], [1, 2, 3]))
    result = renderer.render_push(_result(scored), scored, {
        "status": "ok", "ranks": ranks, "wins": {"600004": 2}, "invalid": 1,
    })

    assert "已核验候选 7 只" in result and "展示 3/7 只" in result
    assert result.count("样本2") == 1
    assert "样本1" not in result and "加权第" not in result
    assert "PK 第 1 · 2 胜 · 加权分参考 4.0 分" in result
    assert "PK 有 1 场无效" in result
    assert "样本6" not in result and "完整依据" not in result


def test_push_flags_partial_and_never_falls_back_to_weighted_rank():
    scored = _scored_one()
    scored[0].update(branch="rebreak", board_path={"status": "partial"})
    scan = dict(_result(scored), status="partial", main_sector_degraded=True)
    result = renderer.render_push(scan, scored, {"status": "melted", "ranks": {"600002": 1}})

    assert "反包后再断板分支覆盖不全" in result
    assert "当日主线快照缺失" in result
    assert "部分评分维度缺数据" in result and "PK 板块或涨停路径证据不全" in result
    assert "加权第" not in result and "PK 未完赛" in result and "PK 第" not in result
    assert "不生成替代排名" in result
    assert "已核验候选 0 只" in renderer.render_push(scan, [], None)


def test_push_includes_every_tie_at_boundary():
    cards = [dict(code=f"60000{i}", name=f"样本{i}", total=99-i, rank_score=i+1) for i in range(5)]
    p = dict(status="ok", ranks=dict(zip([c["code"] for c in cards], [1,2,2,2,5])), wins={})
    text = renderer.render_push(_result(cards), list(reversed(cards)), p)
    assert "展示 4/5 只" in text
    assert text.index("样本1") < text.index("样本2") < text.index("样本3")
    assert "样本4" not in text and "加权第" not in text


def test_save_report_out_root_injectable(tmp_path):
    p = renderer.save_report("# x", "2026-07-04", out_root=str(tmp_path))
    assert p.exists() and p.name == "2026-07-04.md"


def _bias_row(md: str) -> str:
    rows = [line for line in md.splitlines() if line.startswith("| 长周期乖离")]
    assert rows, "打分依据明细须包含长周期乖离展示行"
    return rows[0]


def test_bias_row_renders_scorer_detail_verbatim():
    """长周期乖离行与 evidences.detail 同契约：scorer 拼好的 bias_detail 原样渲染。"""
    scored = _scored_one()
    scored[0]["bias_detail"] = "vs 60日线(≈13周) +34.6% / vs 120日线(≈24周) +52.1%；展示项不计分"
    md = renderer.render_daily(_result(scored), scored, None)
    row = _bias_row(md)
    assert "+34.6%" in row and "+52.1%" in row
    assert "[事实]" in row and "不计分" in row


def test_bias_row_rendered_missing():
    """qfq 失败（_scored_one 的 adj_factors=None）→ 乖离行经真实 scorer 链路标缺失，不静默省行。"""
    scored = _scored_one()
    md = renderer.render_daily(_result(scored), scored, None)
    assert "缺失" in _bias_row(md)


def test_bias_missing_counted_in_footnote():
    """展示项不入 evidences 维度统计 → 脚注二须单列缺失计数（可观测水位对齐八维度）。"""
    scored = _scored_one()  # adj_factors=None → bias60/bias120 双缺失
    md = renderer.render_daily(_result(scored), scored, None)
    assert "长周期乖离（展示项）整体缺失 × 1 只" in md


def test_bias_single_window_missing_counted():
    scored = _scored_one()
    scored[0]["bias60"] = 12.3
    scored[0]["bias120"] = None
    md = renderer.render_daily(_result(scored), scored, None)
    assert "单窗口缺失 × 1 只" in md
    assert "整体缺失" not in md
