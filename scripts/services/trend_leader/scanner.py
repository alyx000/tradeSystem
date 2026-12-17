"""趋势主升漏斗编排（盘后 EOD 只读扫描 → 持久化观察池）。

数据流：涨停列表(get_limit_up_list) → 映射申万二级(get_stock_sw_industry_map)
→ ∩ 主线池(daily_volume_concentration 近 3 个有效快照稳定 Top-K ∪ --sectors)
→ 拉区间 OHLCV(get_stock_daily_range)
→ 检测器 → 入池/维护/退池(pool)。

两遍：
- Pass 1 发现：主线∩涨停 且 首次涨停加速 + 缓涨 → 入池（**不含贴MA5**：涨停日必远离 MA5）。
- Pass 2 维护：在池 active 股 → 趋势破坏则退池；否则 touch 并记回踩/见顶信号（贴MA5/缩量阴线买点/远离MA5）。

红线：只读观察清单，标 [判断]，不出价位、不写计划层。registry.call 走 capability，不耦合具体 provider。
"""
from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta

from services.selection_risk import SelectionRisk
from services.concept_tags import (
    _clean_code,
    build_stock_concept_map as _stock_concept_map,
    filter_hot_concepts as _filter_main_concepts,
    hot_concepts as _main_concepts,
    ranked_concept_moneyflow as _ranked_concept_moneyflow,
)
from services.trend_leader import constants as C
from services.trend_leader import detectors as D
from services.trend_leader import mainline_llm
from services.trend_leader import pool, research_evidence, observations, limit_pullback, volume_cluster
from services.volume_concentration import repo as vc_repo
from services.volume_concentration.aggregator import UNCLASSIFIED
from utils.ma_position import ma_position
from utils.price_limit import is_dual_board


CLUSTER_LOOKBACK_DAYS = C.MA_POSITION_LOOKBACK_DAYS


def _lookback_start(date: str) -> str:
    return (datetime.strptime(date, "%Y-%m-%d") - timedelta(days=C.RANGE_LOOKBACK_DAYS)).strftime("%Y-%m-%d")


def _ranked_sectors(record: dict | None, top_k: int) -> list[str]:
    """从集中度快照按原排名取非空、非未分类且去重的申万二级 Top-K。"""
    ranked: list[str] = []
    for row in (record or {}).get("sector_summary") or []:
        if not isinstance(row, dict):
            continue
        industry = row.get("industry")
        if not industry or industry == UNCLASSIFIED or industry in ranked:
            continue
        ranked.append(industry)
        if len(ranked) >= top_k:
            break
    return ranked


def _recent_valid_sector_snapshots(
    conn: sqlite3.Connection, end_date: str, top_k: int, limit: int,
) -> list[dict]:
    """向前取最近 limit 条有效集中度快照，最新在前；空/全未分类记录不占窗口。"""
    cursor = end_date
    valid: list[dict] = []
    seen_dates: set[str] = set()
    while len(valid) < limit:
        recent = vc_repo.get_recent_concentration(conn, cursor, 1)
        if not recent:
            break
        record = recent[-1]
        record_date = record.get("date")
        if not record_date or record_date in seen_dates:
            break
        seen_dates.add(record_date)
        if _ranked_sectors(record, top_k):
            valid.append(record)
        try:
            cursor = (datetime.strptime(record_date, "%Y-%m-%d") - timedelta(days=1)).strftime("%Y-%m-%d")
        except (TypeError, ValueError):
            break
    return valid


def _main_sectors(
    conn: sqlite3.Connection, date: str, top_k: int, sectors,
) -> tuple[list[str], dict]:
    """稳定申万主线 + 手工覆盖，并返回来源/窗口元数据。"""
    history = _recent_valid_sector_snapshots(
        conn, date, top_k, C.MAIN_SECTOR_LOOKBACK_RECORDS)
    source = history[0] if history else None
    current = _ranked_sectors(source, top_k)
    required_hits = C.MAIN_SECTOR_MIN_HITS if len(history) >= 2 else 1
    hit_counts = {
        name: sum(name in _ranked_sectors(item, top_k) for item in history)
        for name in current
    }
    result = [name for name in current if hit_counts[name] >= required_hits]
    for name in sectors or []:
        if name and name not in result:
            result.append(name)

    source_date = source.get("date") if source else None
    status = "exact" if source_date == date else "fallback" if source else "missing"
    return result, {
        "status": status,
        "source_date": source_date,
        "snapshot_count": len(history),
        "required_hits": required_hits,
    }


def _bars(registry, code: str, start: str, date: str, *, observation_cache=None,
          quote_sources=None, cluster_cache=None) -> list[dict]:
    # 门内候选和原在池对象共享长窗。原入退池检测器仍只消费原短窗。
    requested_start = start
    if cluster_cache is not None:
        history_start = datetime.strptime(date, "%Y-%m-%d") - timedelta(days=CLUSTER_LOOKBACK_DAYS)
        requested_start = min(start, history_start.date().isoformat())
    result = registry.call("get_stock_daily_range", code, requested_start, date)
    bars = result.data if getattr(result, "success", False) and isinstance(result.data, list) else []
    if cluster_cache is not None:
        cluster_cache[code] = dict(code=code, trade_date=date, error="本次长窗行情未核验")
        if bars:
            cluster_cache[code] = dict(start=requested_start, bars=bars, quote_source=getattr(result, "source", None))
        elif requested_start != start:
            # 长窗源失败，既有信号仍可使用原请求范围重试。
            result = registry.call("get_stock_daily_range", code, start, date)
            bars = result.data if getattr(result, "success", False) and isinstance(result.data, list) else []
        bars = [row for row in bars if isinstance(row, dict) and (row.get("trade_date") or "") >= start]
    if quote_sources is not None:
        quote_sources[code] = getattr(result, "source", None)
    if observation_cache is not None:
        observation_cache[code] = bars
    return bars


def _break_reason(trend_detail: dict) -> str:
    if trend_detail.get("below_ma10"):
        return "收盘跌破MA10"
    if trend_detail.get("two_day_break"):
        return "连续2日跌破MA5且跌幅扩大"
    return "趋势破坏"


def _dual_board_accelerators(registry, date: str) -> tuple[list[dict], bool]:
    """双创(20cm) 涨幅≥15% 的加速票（鞠磊「20cm 涨15%+」即加速，不必全 20% 涨停）。

    全市场日涨跌（get_market_daily_changes）→ 过滤 双创前缀 + pct_chg≥阈值。返回 ([{code,name}], ok)；
    含全涨停(20%)的票也会进，与涨停榜按裸码去重。provider 失败 → ([], False)，由上层记 source_errors。
    """
    r = registry.call("get_market_daily_changes", date)
    if not (getattr(r, "success", False) and isinstance(r.data, list)):
        return [], False
    out = []
    for row in r.data:
        # 行级防御：单条脏行（非 dict / 缺码 / pct 非数）跳过，不让全市场 feed 一条坏数据
        # 崩掉整个日跑（result 级失败已兜底，行级也必须容错；对齐监管采集的防御解析）。
        if not isinstance(row, dict):
            continue
        code = _clean_code(row.get("ts_code") or row.get("code"))
        if not code:
            continue
        try:
            pct = float(row.get("pct_chg"))
        except (TypeError, ValueError):
            continue
        if is_dual_board(code) and pct >= C.ACCEL_DUAL_BOARD_MIN_PCT:
            out.append({"code": code, "name": row.get("name", "")})
    return out, True


# _main_concepts 已下沉为 services.concept_tags.hot_concepts（见顶部 import 别名）。


def _concept_prefetch_limit(top_concepts: int) -> int:
    """只为 trend-leader 查资金流前排概念成员，避免 provider 全量扫 ths_member。"""
    return max(C.CONCEPT_PREFETCH_MIN, top_concepts * C.CONCEPT_PREFETCH_MULTIPLIER)


def run_daily(conn: sqlite3.Connection, registry, date: str, *,
              sectors=None, top_k: int = C.DEFAULT_TOP_K_SECTORS, range_start: str | None = None,
              main_line: str = "hybrid", top_concepts: int = C.DEFAULT_TOP_CONCEPTS,
              mainline_llm_runner=None) -> dict:
    main_sector_list, main_sector_meta = _main_sectors(conn, date, top_k, sectors)
    main_sectors = set(main_sector_list)
    start = range_start or _lookback_start(date)
    observation_cache = {}
    cluster_history, cluster_candidates, cluster_quotes = {}, {}, {}
    limit_candidates, limit_cache, limit_quote_sources = [], {}, {}

    lu = registry.call("get_limit_up_list", date)
    lu_ok = getattr(lu, "success", False)
    _raw_limit = (lu.data or {}).get("stocks", []) if lu_ok else []
    # 行级防御：涨停榜可能 stocks=None / 混入非 dict / 缺码 / 非字符串码(int) 脏行 → 规整为
    # code 已规范化的合法 dict 列表，否则后续 limit_bares/candidate_map 的 .split 崩整个日跑。
    limit_stocks = []
    if isinstance(_raw_limit, list):
        for s in _raw_limit:
            if isinstance(s, dict):
                _c = _clean_code(s.get("code"))
                if _c:
                    limit_stocks.append({**s, "code": _c})
    sw = registry.call("get_stock_sw_industry_map")
    sw_ok = getattr(sw, "success", False) and isinstance(sw.data, dict)
    sw_map = sw.data if sw_ok else {}
    # AkShare 降级回裸码(600552)、Tushare sw_map 键是 ts_code(600552.SH)；建裸码副索引兜底匹配，
    # 否则降级源的涨停股会因 sw_map miss → 未分类 → 被主线交集静默漏掉。
    sw_by_bare = {k.split(".")[0]: v for k, v in sw_map.items()}

    # 概念分支主线（鞠磊「主线或其分支」）：main_line=l2+concept/hybrid 时主线门放宽为
    # 二级∈主线 OR 概念∩主线概念。hybrid 额外用 LLM 过滤同花顺热概念，但永不否决申万二级 Top-K。
    concept_mode = main_line in {"l2+concept", "hybrid"}
    # 候选准入：l2 模式必须 sw 可用（否则无法判二级主线，全挡）；concept 模式下概念分支门与 sw_map
    # 无关（main_concepts 源自 concept_moneyflow、concept_map 源自 ths_member），故 sw 挂了仍放候选
    # 进来靠概念分支匹配，不被无关的 sw 故障静默全挡（门2 codex M1）。
    include_candidates = sw_ok or concept_mode

    # 候选源扩并：双创(20cm) 涨幅≥15% 的加速票（鞠磊「20cm 涨15%+」）。
    dual_accel, dual_ok = ([], True)
    if include_candidates:
        dual_accel, dual_ok = _dual_board_accelerators(registry, date)

    main_concepts, concept_ok, coverage_ok = (set(), True, True)
    concept_map, ths_ok = ({}, True)
    if concept_mode:
        # 先取资金流排序，再只查前排概念成员；避免 Tushare get_ths_member 对全部 THS 概念逐个请求。
        ranked_concepts, concept_ok = _ranked_concept_moneyflow(registry, date)
        if concept_ok:
            prefetch_names = ranked_concepts[:_concept_prefetch_limit(top_concepts)]
            concept_map, member_count, ths_ok = _stock_concept_map(
                registry, date, concept_names=prefetch_names)
            if ths_ok:
                # 显式传 C.CONCEPT_MAX_MEMBERS（trend_leader 的容器闸常量，可被测试 monkeypatch）；
                # 共享 hot_concepts 默认用 concept_tags.CONTAINER_MAX_MEMBERS，两者同值 300。
                main_concepts, coverage_ok = _filter_main_concepts(
                    ranked_concepts, top_concepts, member_count, max_members=C.CONCEPT_MAX_MEMBERS)

    # 涨停裸码集：用于区分入池触发类型（涨停 vs 双创15%加速），写入 signal_json 供池/报告辨识。
    limit_bares = {(s.get("code") or "").split(".")[0] for s in (limit_stocks if include_candidates else [])}

    # 合并候选：涨停 ∪ 双创@15%，按裸码去重（涨停源字段更全，后写覆盖）。
    candidate_map: dict[str, dict] = {}
    for st in dual_accel:
        b = (st.get("code") or "").split(".")[0]
        if b:
            candidate_map[b] = st
    for st in (limit_stocks if include_candidates else []):
        b = (st.get("code") or "").split(".")[0]
        if b:
            candidate_map[b] = st

    mainline_llm_meta = {
        "enabled": False,
        "status": "not_applicable",
        "accepted_concepts": sorted(main_concepts),
        "rejected": [],
    }
    if concept_mode and main_line == "hybrid":
        llm_candidates = _llm_candidate_facts(candidate_map, sw_map, sw_by_bare, concept_map)
        main_concepts, mainline_llm_meta = mainline_llm.filter_concepts(
            date=date,
            main_sectors=main_sector_list,
            main_concepts=main_concepts,
            candidates=llm_candidates,
            runner=mainline_llm_runner,
        )

    # 发现链路 provider 失败显式记账：否则「链路断了」会伪装成「今日无候选」，运营无法区分。
    source_errors = []
    if not lu_ok:
        source_errors.append("limit_up")
    if not sw_ok:
        source_errors.append("sw_map")
    if not dual_ok:
        source_errors.append("market_changes")
    if concept_mode:
        if not concept_ok:
            source_errors.append("concept_flow")
        if not ths_ok:
            source_errors.append("ths_member")
        elif concept_ok and not coverage_ok:
            # ths/concept 取数都报成功，但「入选窗口内的热概念」出现 member_count==0 → ths_member
            # success 但空/部分截断（本仓库 tushare 批量接口有静默截断前科），概念分支会静默漏热分支；
            # 显式记账，避免「链路部分降级」被误读为「今日无概念候选」（门2 codex M2/M2'）。容器概念被剔
            # 不触发（coverage_ok 不受 >cap 影响），故容器-only 日不误报。
            source_errors.append("concept_coverage")
    if mainline_llm_meta.get("status") == "fallback_l2":
        source_errors.append("mainline_llm")

    summary = {
        "date": date, "limit_up": len(limit_stocks), "main_sectors": main_sector_list,
        "main_sector_window": C.MAIN_SECTOR_LOOKBACK_RECORDS,
        "main_sector_required_hits": main_sector_meta["required_hits"],
        "main_sector_snapshot_count": main_sector_meta["snapshot_count"],
        "main_sector_source_date": main_sector_meta["source_date"],
        "main_sector_status": main_sector_meta["status"],
        "main_concepts": sorted(main_concepts), "main_line": main_line,
        "mainline_llm": mainline_llm_meta,
        "degraded_main": main_sector_meta["status"] != "exact", "candidates": 0,
        "entered": [], "refreshed": [], "exited": [], "in_pool_signals": [],
        "data_errors": [], "source_errors": source_errors,
    }

    entered_codes = set()
    # Pass 1 — 发现：主线∩(涨停∪双创加速) + 首次加速 + 缓涨。l2 模式 sw 映射不可用时跳过发现（无法
    # 可靠映射二级主线，全挡；失败已记 source_errors）；concept 模式 sw 挂仍靠概念分支放行（sw_l2=未分类）。
    # Pass2 维护照常。
    risk = SelectionRisk(date)
    summary["selection_risk"] = risk.audit
    for st in risk.keep(candidate_map.values()):
        code_raw = st.get("code")
        bare = code_raw.split(".")[0]          # 池内唯一身份（裸码），防 ts_code/裸码建重复 active
        sw_entry = sw_map.get(code_raw) or sw_by_bare.get(bare) or {}
        sw_l2 = sw_entry.get("sw_l2", UNCLASSIFIED)
        # 已知限制（defer，门2 codex M1'，触发条件=将默认翻到 l2+concept 时补修复路径）：concept 模式
        # 下若 sw_map 故障，经概念分支入池的票 sw_l2 落「未分类」；Pass2 维护(pool.touch)只更 last_signal
        # 不更 sw_l2，故 sw 恢复后该票 sw_l2 仍滞留「未分类」直到退池。当前可接受：① renderer 仍标
        # 「未分类·分支:概念名」分支信号不丢；② 默认 l2 不触发（l2 下 sw 故障直接全挡无入池）；③ sw_map
        # 故障本就罕见。翻默认前应在 Pass2 加：active 行 sw_l2==未分类 且当日 sw 可用时回填真实二级。
        # 主线门：二级∈主线 OR（concept 模式下）个股概念∩主线概念。branch_concepts 记命中分支供报告标注。
        branch_concepts = sorted(concept_map.get(bare, set()) & main_concepts) if concept_mode else []
        if sw_l2 not in main_sectors and not branch_concepts:
            continue
        # candidates = 主线∩涨停（进入检测阶段的数量），与 entered（过检入池）故意分开：
        # 二者之差 = 漏斗的检测器过滤层，是设计意图而非统计错误。
        summary["candidates"] += 1
        if bare in limit_bares:
            limit_candidates.append(dict(code=bare, name=st.get("name") or sw_entry.get("name", "")))
        cluster_candidates[bare] = dict(code=bare, name=st.get("name") or sw_entry.get("name") or "名称待核验",
                                        industry=sw_l2)
        bars = _bars(registry, bare, start, date, observation_cache=observation_cache,
                     quote_sources=limit_quote_sources, cluster_cache=cluster_history)
        if not bars:                            # 行情拉取失败/空：记错误，不误判为"无信号"
            summary["data_errors"].append(bare)
            continue
        first, fd = D.is_first_limit_up_acceleration(bars, bare, today_accelerated=True)
        gentle, gd = D.is_gentle_rise(bars, bare)
        if not (first and gentle):
            continue
        name = st.get("name") or sw_entry.get("name", "")
        # 入池触发：涨停（主板/双创全板）vs 双创15%加速（未到全涨停）。first_limit_date 列名沿用，
        # 语义已泛化为「首次加速日」（board-aware）；trigger 落 signal_json 让两类入池可辨识。
        trigger = "涨停" if bare in limit_bares else "双创15%加速"
        res = pool.record(conn, code=bare, name=name, sw_l2=sw_l2,
                          first_limit_date=date, date=date,
                          signal_json={"first_limit": fd, "gentle": gd, "entry_trigger": trigger,
                                       "branch_concepts": branch_concepts})
        entered_codes.add(bare)
        if res in ("entered", "refreshed"):     # 据实汇报，stale(更早日期 no-op) 不报转换
            summary[res].append(bare)

    # Pass 2 — 维护：在池 active（未在 Pass1 处理）→ 退池 / 记信号
    for r in pool.list_pool(conn, status="active"):
        code = r["code"]
        if code in entered_codes or risk.excludes(code, r.get("name")):
            continue
        cluster_candidates[code] = dict(code=code, name=r.get("name") or "名称待核验",
                                        industry=(sw_by_bare.get(code) or {}).get("sw_l2", UNCLASSIFIED))
        # 同一候选在维护阶段可能重取行情；来源必须随这批行情一起更新。
        bars = _bars(registry, code, start, date, observation_cache=observation_cache,
                     quote_sources=limit_quote_sources if code in limit_quote_sources else None,
                     cluster_cache=cluster_history)
        if not bars:                            # 行情缺失：不 touch 推进 last_seen/days、不退池，记错误
            summary["data_errors"].append(code)
            continue
        broken, bd = D.is_trend_broken(bars)
        if broken:
            if pool.mark_exited(conn, code, date=date, reason=_break_reason(bd)):
                summary["exited"].append(code)   # 据实汇报：旧日期 no-op 不报退出
            continue
        shrink, sd = D.is_volume_shrink_pullback(bars)
        near, nd = D.is_near_ma5(bars)
        far, fdd = D.is_far_from_ma5(bars)
        # 维护会整体重写 last_signal_json → 显式带上入池归因，否则次日就丢失辨识：
        # entry_trigger（涨停/双创15%）+ branch_concepts（经哪条概念分支入主线）。后者尤其在 sw_map
        # 故障期入池的「未分类」票上必须保留，否则维护一过就无法解释该票为何入池（门2 codex M1''）。
        prev_sig = r.get("last_signal") or {}
        pool.touch(conn, code, date=date,
                   signal_json={"shrink_pullback": sd, "near_ma5": nd, "overheat": fdd,
                                "trend": bd, "entry_trigger": prev_sig.get("entry_trigger"),
                                "branch_concepts": prev_sig.get("branch_concepts") or []})
        summary["in_pool_signals"].append({
            "code": code, "shrink_pullback_buy": shrink, "near_ma5": near, "overheat": far,
        })

    # 证据卡仅附加事实；原池准入、维护和退出全部完成后才取数。
    active_rows = [r for r in pool.list_pool(conn, status="active") if r["last_seen_date"] <= date]
    active_rows = risk.keep(active_rows)
    names = {r["code"]: r["name"] for r in active_rows}
    codes = sorted(names)
    selected = codes[:research_evidence.MAX_CARDS]
    cards = {code: {**research_evidence.collect(registry, code, date), "name": names[code]}
             for code in selected}
    summary["research_cards"] = list(cards.values())
    summary["research_coverage"] = dict(eligible=len(codes), collected=len(selected),
                                       not_collected=codes[len(selected):])
    sector_block = observations.load_sector(conn, date)
    summary["launch_pullbacks"] = []
    for row in active_rows:
        code = row["code"]
        raw_bars = observation_cache.get(code, [])
        adjusted = []
        ma_bars = []
        observation = None
        # 保持原有在池证据请求时序；同一份复权同时给长窗观察。
        if raw_bars:
            history = cluster_history.get(code, {})
            # 均线所需的历史长度与堆量检测门槛独立。
            factor_start = history.get("start", start)
            factors = registry.call("get_stock_adj_factor_range", code, factor_start, date)
            # 复用已取得的长窗及同次复权因子，不改变原短窗检测和入退池。
            if "bars" in history and getattr(factors, "success", False):
                ma_bars = observations.prepare(history["bars"], factors.data, date)
            if "bars" in history:
                cluster_quotes[code] = volume_cluster.capture(
                    history["bars"], factors.data if getattr(factors, "success", False) else None,
                    code, date, history["quote_source"], getattr(factors, "source", None))
            if factor_start < start and not getattr(factors, "success", False):
                # 堆量因子长窗失败时，原先的短窗观察按原请求范围降级。
                factors = registry.call("get_stock_adj_factor_range", code, start, date)
            if code in limit_quote_sources:
                limit_cache[code] = limit_pullback.capture(
                    raw_bars, factors.data if getattr(factors, "success", False) else None, code, date,
                    limit_quote_sources[code], getattr(factors, "source", None))
            if not getattr(factors, "success", False):
                reason = f"get_stock_adj_factor_range[{code}]: source_failed: {getattr(factors, 'error', None) or '复权来源失败'}"
                summary["source_errors"].append(reason)
                observation = observations.missing(date, reason)
            else:
                adjusted = observations.prepare(raw_bars, factors.data, date)
                if not adjusted:
                    reason = f"{code} 前复权OHLCV日期/因子覆盖校验未通过"
                    summary["data_errors"].append(reason)
                    observation = observations.missing(date, reason)
        industry = (sw_by_bare.get(code) or {}).get("sw_l2", UNCLASSIFIED)
        support = observations.sector_support(sector_block, industry, date)
        if observation is None:
            observation = observations.analyze(adjusted, date, support)
        summary["launch_pullbacks"].append(dict(code=code, name=row["name"], **observation))
        # 旧日或缺行情时不推进池日期；仅在本日已维护的信号中附加证据。
        if row["last_seen_date"] == date:
            signal = dict(row.get("last_signal") or {})
            signal["ma_position"] = ma_position([bar["close"] for bar in ma_bars])
            signal["launch_pullback"] = observation
            signal["research_evidence"] = cards.get(row["code"], dict(
                status="not_collected", trade_date=date, reason="超出当日12只证据卡覆盖"))
            pool.touch(conn, row["code"], date=date, signal_json=signal)
    summary["limit_pullback"] = limit_pullback.collect(
        conn, date, lu, limit_candidates, limit_cache, source_errors=summary["source_errors"])
    # 未入池和当日退池者只在本次长窗足够且来源可核验时补齐因子，避免重复请求或伪造阴性。
    for code, history in cluster_history.items():
        if code in cluster_quotes:
            continue
        if history.get("quote_source") != "tushare:daily" or len(history["bars"]) < volume_cluster.PARAMETERS["history_bars"]:
            cluster_quotes[code] = dict(code=code, trade_date=date, error="可核验的长窗行情不足")
            continue
        factors = registry.call("get_stock_adj_factor_range", code, history["start"], date)
        cluster_quotes[code] = volume_cluster.capture(
            history["bars"], factors.data if getattr(factors, "success", False) else None,
            code, date, history["quote_source"], getattr(factors, "source", None))
    summary["volume_cluster"] = volume_cluster.collect(
        date, [cluster_candidates[c] for c in sorted(cluster_candidates)], cluster_quotes,
        sector_block, [str(x) for x in summary["source_errors"]])
    return summary


def _llm_candidate_facts(candidate_map: dict[str, dict], sw_map: dict, sw_by_bare: dict,
                         concept_map: dict) -> list[dict]:
    """Compact facts for mainline LLM; no prices or trade instructions."""
    out = []
    for bare, st in sorted(candidate_map.items()):
        code_raw = st.get("code") or bare
        sw_entry = sw_map.get(code_raw) or sw_by_bare.get(bare) or {}
        out.append({
            "code": bare,
            "name": st.get("name") or sw_entry.get("name", ""),
            "sw_l2": sw_entry.get("sw_l2", UNCLASSIFIED),
            "concepts": sorted(concept_map.get(bare, set())),
        })
    return out
