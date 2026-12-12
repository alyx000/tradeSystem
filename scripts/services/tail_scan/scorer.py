"""tail-scan 四维事实卡编排 + 粗权重分。

粗分仅用于 PK 强池截断与破平，**不进 PK prompt**（PK 只喂 [事实] 字段）。
单维度取数失败只降级该维度（标 *_status=missing/source_failed），不中断整批。
"""
from __future__ import annotations

import datetime as _dt
import logging
import re

from services.tail_scan import constants as C
from services.tail_scan import concept_context
from services.tail_scan import indicators as ind
from services.tail_scan import industry_logic
from services.volume_concentration import repo as vc_repo
from services.volume_concentration.aggregator import UNCLASSIFIED
from utils.ma_position import ma_position, ma_position_label
from utils.qfq import apply_qfq


logger = logging.getLogger(__name__)

_BUSINESS_STATUSES = {"ok", "missing", "source_failed"}
_CATALYST_STATUSES = {"exact", "sector", "none", "source_failed"}
_CONTAINER_TYPES = (dict, list, tuple, set, frozenset)
_EVIDENCE_LABELS_BY_KIND = {
    "teacher_stock": {"老师观点·个股"},
    "huibo_stock": {"研报观点·个股催化"},
    "huibo_relation": {"来源陈述·个股关联"},
    "industry": {"事实·行业催化", "来源陈述·行业催化"},
}
_DIRECT_EVIDENCE_KINDS = {"teacher_stock", "huibo_stock", "huibo_relation"}


def _logic_text(value) -> tuple[str, bool]:
    """增强层文本收敛为单行字符串；容器不可被隐式 stringify。"""
    if value is None:
        return "", True
    if isinstance(value, _CONTAINER_TYPES):
        return "", False
    return re.sub(r"\s+", " ", str(value)).strip(), True


def _mapped_industry(industry_map: dict, code: str) -> str:
    row = industry_map.get(code)
    if not isinstance(row, dict):
        return ""
    text, valid = _logic_text(row.get("sw_l2"))
    return text if valid else ""


def _normalize_logic_row(row: dict, fallback_industry: str, scan_date: str) -> dict:
    """把增强模块返回值归一为事实卡稳定契约，所有外部矛盾均 fail-closed。"""
    business_status = row.get("business_status")
    if not isinstance(business_status, str) or business_status not in _BUSINESS_STATUSES:
        business_status = "source_failed"

    business_fields = {"sw_l2": fallback_industry}
    business_fields_valid = True
    for key in ("business_summary", "business_source", "industry_position"):
        text, valid = _logic_text(row.get(key))
        business_fields[key] = text
        if not valid:
            business_fields_valid = False

    raw_products = row.get("product_names")
    products = []
    if not isinstance(raw_products, list):
        business_fields_valid = False
    else:
        for item in raw_products:
            text, valid = _logic_text(item)
            if not valid:
                business_fields_valid = False
                continue
            if text and text not in products:
                products.append(text)
        products = products[: C.INDUSTRY_LOGIC_MAX_PRODUCTS]

    if business_status == "ok" and (
        not business_fields_valid
        or not business_fields["business_source"]
        or (not business_fields["business_summary"] and not products)
    ):
        business_status = "source_failed"
    if business_status != "ok":
        business_fields["business_summary"] = ""
        business_fields["business_source"] = ""
        business_fields["industry_position"] = (
            f"{fallback_industry}相关企业" if fallback_industry else ""
        )
        products = []

    raw_catalyst_status = row.get("catalyst_status")
    status_valid = (
        isinstance(raw_catalyst_status, str)
        and raw_catalyst_status in _CATALYST_STATUSES
    )
    catalyst_status = raw_catalyst_status if status_valid else "source_failed"
    raw_evidence = row.get("catalyst_evidence")
    evidence = []
    evidence_valid = isinstance(raw_evidence, list)
    try:
        scan_day = _dt.date.fromisoformat(scan_date)
    except (TypeError, ValueError):
        scan_day = None
    if evidence_valid:
        for item in raw_evidence:
            if not isinstance(item, dict):
                evidence_valid = False
                break
            normalized = {}
            for key in ("kind", "label", "date", "source", "text"):
                text, valid = _logic_text(item.get(key))
                if not valid or not text:
                    evidence_valid = False
                    break
                normalized[key] = text
            if not evidence_valid:
                break
            kind, label = normalized["kind"], normalized["label"]
            if label not in _EVIDENCE_LABELS_BY_KIND.get(kind, set()):
                evidence_valid = False
                break
            if "pk_eligible" in item:
                marker = item.get("pk_eligible")
                if not isinstance(marker, bool) or (
                    marker is False and kind != "industry"
                ):
                    evidence_valid = False
                    break
                normalized["pk_eligible"] = marker
            try:
                evidence_day = _dt.date.fromisoformat(normalized["date"])
            except ValueError:
                evidence_valid = False
                break
            if scan_day is None or evidence_day > scan_day:
                evidence_valid = False
                break
            evidence.append(normalized)

    if catalyst_status == "exact":
        status_evidence_consistent = bool(evidence) and any(
            item["kind"] in _DIRECT_EVIDENCE_KINDS for item in evidence
        )
    elif catalyst_status == "sector":
        status_evidence_consistent = bool(evidence) and all(
            item["kind"] == "industry" for item in evidence
        )
    else:
        status_evidence_consistent = not evidence
    if not status_valid or not evidence_valid or not status_evidence_consistent:
        catalyst_status = "source_failed"
        evidence = []
    else:
        # 聚合层前两条供报告，后续最多再补 PK eligible Top2；统一边界最多 2x。
        evidence = evidence[: 2 * C.INDUSTRY_LOGIC_MAX_CATALYSTS]

    return {
        **business_fields,
        "product_names": products,
        "business_status": business_status,
        "catalyst_evidence": evidence,
        "catalyst_status": catalyst_status,
    }


def _bare(code: str) -> str:
    return str(code or "").split(".")[0].strip()


def _prev_trade_date(registry, date: str) -> str | None:
    """上一交易日(T-1)；解析失败或 prev>=date 时返回 **None**（fail-closed，codex 门2 round3）。

    返回 None 时调用方须把逻辑/板块/大势/历史全部降级为 missing/source_failed，
    **不得退回 date 兜底**——退回 date 会在盘后重跑/历史回放时读到同日盘后数据（看未来）。
    """
    try:
        from utils.trade_date import get_prev_trade_date
        prev = get_prev_trade_date(registry, date)
    except Exception:
        return None
    if not prev or prev >= date:
        return None
    return prev


def _main_sectors(conn, date: str, top_k: int) -> tuple[set, bool]:
    """T-1 主线申万二级 Top-K（当日缺失回退最近一日）。刻意副本，口径同 board_break/trend_leader。

    取数失败降级不中断整批，与 _index_context 等其他维度同款 try/except 对称。
    """
    try:
        rec = vc_repo.get_concentration(conn, date)
        degraded = False
        if rec is None:
            degraded = True
            recent = vc_repo.get_recent_concentration(conn, date, 1)
            rec = recent[-1] if recent else None
        auto = []
        if rec and rec.get("sector_summary"):
            auto = [s["industry"] for s in rec["sector_summary"]
                    if s.get("industry") != UNCLASSIFIED][:top_k]
        return set(auto), degraded
    except Exception:
        # DB 失败或表缺失，降级空集 + degraded=True（不中断整批）
        return set(), True


# 昨收与 T-1 收盘的相对差超过此比例即判为「当日除权」（正常日两者应完全相等，
# 留出的余量只为吸收数据源两位小数舍入与不同源的精度差异）。
_EX_DIV_PRE_CLOSE_TOLERANCE = 0.001


def _same_price_frame(pre_close, prev_raw_close) -> bool:
    """扫描日与 T-1 是否处在同一价格坐标系（当日未除权）。

    盘中场景特有：历史 K 线只到 T-1、前复权归一到 T-1 坐标，而实时价已是 T 日价格。
    若 T 日发生分红/送转，两者坐标不同，均线位置会出现与「用未复权价」同款方向翻转。

    **为什么用实时行情的 `pre_close` 而不是 T 日 adj_factor**：复权因子随日线盘后发布，
    14:40 盘中扫描时 T 日那行通常还不存在——若以「拿得到 T 日因子」为前提，生产环境会
    100% 走降级、均线列恒为「—」，而单测桩里补了 T 日因子所以全绿（测试通过但功能从未
    产出）。`pre_close` 是实时快照自带字段、盘中必有，且除权日它就是除权后参考价：
    与 T-1 未复权收盘不等即说明当日除权。两者都缺才判未知。
    """
    if pre_close is None or prev_raw_close is None:
        return False
    try:
        pre_close, prev_raw_close = float(pre_close), float(prev_raw_close)
    except (TypeError, ValueError):
        return False
    if prev_raw_close <= 0:
        return False
    return abs(pre_close - prev_raw_close) / prev_raw_close <= _EX_DIV_PRE_CLOSE_TOLERANCE


def _window_start(date: str, days: int) -> str:
    return (_dt.datetime.strptime(date, "%Y-%m-%d") - _dt.timedelta(days=days)).strftime("%Y-%m-%d")


def _teacher_hits(conn, date: str, lookback_days: int) -> list[dict]:
    """近 N 日老师观点（复用 string_yang.mainline._teacher_notes 同款 SQL）。

    取数失败降级空列表，与 _main_sectors/_index_context 等其他维度同款 try/except 对称。
    """
    try:
        start = _window_start(date, lookback_days)
        cur = conn.execute(
            "SELECT id, date, title, core_view, key_points, sectors "
            "FROM teacher_notes WHERE date >= ? AND date <= ? ORDER BY date DESC, id DESC LIMIT 50",
            (start, date))
        rows = []
        for r in cur.fetchall():
            rows.append({"title": r[2] or "", "core_view": r[3] or "",
                         "key_points": r[4] or "", "sectors": r[5] or ""})
        return rows
    except Exception:
        return []


def _teacher_mentions(blob: str, name: str, industry: str) -> bool:
    """老师观点是否提及该票名或所属行业（子串命中）。"""
    if name and name in blob:
        return True
    return bool(industry) and industry in blob


def _index_context(conn, ref_date: str) -> tuple[str, str]:
    """大势：market_timing_signal 表中 **≤ ref_date(T-1)** 的最近一批信号摘要（缺失降级空串）。

    注意：market-timing **不是 registry capability**（无 provider 注册），必须直接读表。
    绑 ref_date（codex 门2）：不取库内"最新"，而是取 ≤ref_date 的最近一日，避免 `--date`
    历史回放或同日已落库时读到未来信号。摘要成 "指数名:涨跌% [phase]" 紧凑串供 LLM 参考。
    """
    from services.market_timing import repo as mt_repo
    try:
        # 多取几日再按 ref_date 过滤（一日约6指数，×5 足够覆盖到最近一个有信号的交易日）
        rows = mt_repo.list_signals(conn, limit=C.MARKET_TIMING_FETCH_LIMIT * 5)
    except Exception:
        return "", "missing"
    rows = [r for r in rows if (r.get("trade_date") or "") <= ref_date]
    if not rows:
        return "", "missing"
    latest = max(r.get("trade_date") for r in rows)
    parts = []
    for r in rows:
        if r.get("trade_date") != latest:
            continue
        name = r.get("index_name") or r.get("index_code") or ""
        chg = r.get("change_pct")
        phase = r.get("bottom_phase") or r.get("phase") or ""
        seg = f"{name}:{chg}%" + (f"[{phase}]" if phase else "")
        parts.append(seg)
    return (f"{latest} " + " ".join(parts)).strip(), ("ok" if parts else "missing")


def _calendar(date: str) -> str:
    d = _dt.datetime.strptime(date, "%Y-%m-%d")
    tags = []
    if d.day >= C.MONTH_END_START_DAY or d.day <= C.MONTH_START_END_DAY:
        tags.append("月末月初")
    if d.month in C.EARNINGS_SEASON_MONTHS:
        tags.append("财报季窗口")
    return "/".join(tags)


def build_fact_cards(conn, registry, scan_result: dict, *, params: dict) -> list[dict]:
    date = params["date"]
    cands = scan_result.get("candidates") or []
    top_k = params.get("main_sector_top_k", C.MAIN_SECTOR_TOP_K)
    top_m = params.get("concept_top_m", C.CONCEPT_TOP_M)
    gain_n = params.get("gain_window", C.GAIN_WINDOW)
    high_n = params.get("high_window", C.HIGH_WINDOW)

    # T-1 统一上下文：主线/热概念/大势/历史都是盘后日频，须绑 prev_date。
    # 当前归属概念是扫描时点静态快照，不依赖 prev_date；即使 T-1 解析失败也照常反查。
    prev_date = _prev_trade_date(registry, date)
    if prev_date is None:
        main_sectors, ms_degraded = set(), True
        index_ctx, index_status = "", "missing"
    else:
        main_sectors, ms_degraded = _main_sectors(conn, prev_date, top_k)
        index_ctx, index_status = _index_context(conn, prev_date)

    codes = [cand.get("code", "") for cand in cands]
    try:
        concept_by_code = concept_context.build_concept_context(
            registry,
            codes,
            concept_date=prev_date,
            top_m=top_m,
        )
        concept_by_code = concept_by_code if isinstance(concept_by_code, dict) else {}
    except Exception:
        logger.warning("[tail-scan] 概念上下文整批构建失败，按源失败降级", exc_info=True)
        concept_by_code = {}

    def default_concept_row() -> dict:
        return {
            "stock_concept_names": [],
            "stock_concept_total": 0,
            "stock_concept_status": "source_failed",
            "stock_concept_source": "",
            "stock_concept_snapshot_at": "",
            "concept_names": [],
            "concept_status": "source_failed",
            "in_hot_concept": False,
            "stock_concept_memberships": [],
        }
    # 老师观点是本地人工录入(非行情)，按 date 回看窗口，不涉看未来。
    teacher = _teacher_hits(conn, date, params.get("teacher_lookback", C.TEACHER_LOOKBACK_DAYS))
    teacher_blob = " ".join(f"{h['title']} {h['core_view']} {h['key_points']} {h['sectors']}" for h in teacher)
    cal = _calendar(date)

    # 个股→申万二级映射（修 in_main_sector：scan 候选不带行业，必须补映射才能判主线归属）。
    # get_stock_sw_industry_map 是真实 registry capability，返回 {ts_code: {name, sw_l2}}，申万口径。
    ir = registry.call("get_stock_sw_industry_map")
    industry_map = ir.data if getattr(ir, "success", False) and isinstance(ir.data, dict) else {}

    # 产业证据使用完整当前归属，而不是只使用 T-1 热概念交集。
    full_concept_map = {
        _bare(code): list(
            (concept_by_code.get(code) or {}).get("stock_concept_names") or []
        )
        for code in codes
        if code
    }

    # 主营和催化证据按候选整批加载一次；任一内部来源异常都不得中断实时扫描主链路。
    try:
        built_logic = industry_logic.build_industry_logic_map(
            conn,
            registry,
            cands,
            scan_date=date,
            industry_map=industry_map,
            concept_map=full_concept_map,
            lookback_days=params.get(
                "industry_logic_lookback", C.INDUSTRY_LOGIC_LOOKBACK_DAYS
            ),
            huibo_dir=params.get("huibo_summary_dir"),
        )
        built_logic = built_logic if isinstance(built_logic, dict) else {}
    except Exception:
        logger.warning("[tail-scan] 产业逻辑整批构建失败，按源失败降级", exc_info=True)
        built_logic = {}
    industry_by_code = {}
    logic_map = {}
    for cand in cands:
        code = cand.get("code", "")
        industry = _mapped_industry(industry_map, code)
        industry_by_code[code] = industry
        row = built_logic.get(code)
        logic_map[code] = _normalize_logic_row(
            row if isinstance(row, dict) else {}, industry, date
        )

        # 主营返回后才能完成相关性排序；只传受控的四类语义字段。
        context_row = concept_by_code.get(code)
        if not isinstance(context_row, dict):
            context_row = default_concept_row()
            concept_by_code[code] = context_row
        semantic_texts = [
            logic_map[code].get("sw_l2", ""),
            logic_map[code].get("business_summary", ""),
            *(logic_map[code].get("product_names") or []),
            logic_map[code].get("industry_position", ""),
        ]
        reranked = concept_context.rank_stock_concepts(
            context_row.get("stock_concept_memberships") or [],
            context_row.get("concept_names") or [],
            semantic_texts,
        )
        context_row["stock_concept_names"] = reranked
        context_row["stock_concept_total"] = len(reranked)

    # 候选集内相对强弱：按涨幅降序名次（最票 proxy）
    order = sorted(cands, key=lambda c: -(c.get("pct_chg") or 0))
    rank_of = {c["code"]: i for i, c in enumerate(order, start=1)}

    # 历史日线 end_date 绑 prev_date（codex 门2 round3）：用 date 会在盘后重跑/回放时把 T 日全日线
    # 当成盘中事实（vol_ratio/up_days/gain5/前高看未来）。prev_date 无法确立则跳过历史。
    # 一次拉 MA233 所需的长窗口；原有指标用 short_cutoff 切回 40 自然日（行为不变）
    hist_start = _window_start(prev_date, C.MA_POSITION_LOOKBACK_DAYS) if prev_date else None
    short_cutoff = _window_start(prev_date, C.LOOKBACK_NATURAL_DAYS) if prev_date else None

    cards = []
    for cand in cands:
        code, name = cand["code"], cand.get("name", "")
        logic = logic_map[code]
        concept_row = concept_by_code.get(code)
        if not isinstance(concept_row, dict):
            concept_row = default_concept_row()
        if prev_date is None:
            history_ok, bars, bars_full = False, [], []
        else:
            r = registry.call("get_stock_daily_range", code, hist_start, prev_date)
            history_ok = getattr(r, "success", False) and isinstance(r.data, list)
            # 防御性再校验 max(trade_date)<=prev_date：即便 provider 越界返回 T 日也丢弃
            bars_full = [b for b in r.data if (b.get("trade_date") or "") <= prev_date] if history_ok else []
            if not bars_full:
                # 长窗失败降级：原有四维指标只需短窗，不让新增的展示项打掉它们
                rs = registry.call("get_stock_daily_range", code, short_cutoff, prev_date)
                history_ok = getattr(rs, "success", False) and isinstance(rs.data, list)
                bars_full = [b for b in rs.data if (b.get("trade_date") or "") <= prev_date] if history_ok else []
            # 原有指标（MA20/近5日涨幅/前高/连涨/量比）仍只看短窗切片，扩窗不改其口径
            bars = [b for b in bars_full if (b.get("trade_date") or "") >= short_cutoff]
        closes = [b.get("close") for b in bars if b.get("close") is not None]
        highs = [b.get("high") for b in bars if b.get("high") is not None]
        live = cand.get("price")
        # 5/144/233 日均线位置：**前复权**历史收盘 + 实时价，实时价并入序列末位后算均线
        # ——与看盘软件盘中口径一致，也与 board-break / trend-leader 的「MA 含当日」对齐；
        # 否则同一个 `5↑` 字符串在三个报告里含义不同（那边 MA5 含今日、这边只到 T-1），
        # 横向对比会得出「盘中站上、盘后跌破」的假结论。
        # 三重 fail-closed（任一不满足就标 —，绝不硬算）：
        #   ① live 缺失 → 不拿 T-1 收盘冒充 14:40 盘中位置（对齐 ma_above 的降级）
        #   ② 复权因子取不到 → 未复权跨除权会把方向标反（见 utils/qfq）
        #   ③ **扫描日当天除权** → 历史在 T-1 坐标、实时价在 T 日坐标，不可比
        #      （用实时快照的 pre_close 探测，理由见 _same_price_frame）
        ma_pos = ma_position([])
        if live is not None and bars_full and prev_date is not None:
            prev_raw_close = bars_full[-1].get("close") if bars_full else None
            if _same_price_frame(cand.get("pre_close"), prev_raw_close):
                fr = registry.call("get_stock_adj_factor_range", code, hist_start, prev_date)
                adj = apply_qfq(bars_full, fr.data if getattr(fr, "success", False) else None)
                if adj:
                    adj_closes = [b.get("close") for b in adj if b.get("close") is not None]
                    # 实时价并入末位：未除权已由 _same_price_frame 确认，故 T-1 坐标==T 日坐标
                    ma_pos = ma_position(adj_closes + [live], price=live)

        # 申万二级行业（补映射后 main_sector 才真正生效）
        industry = industry_by_code[code]

        # 量能倍数（单位对齐关键）：sina amount_yi=亿元；tushare daily.amount=**千元**。
        # 统一到元：live=amount_yi*1e8，prev=prev_amount*1e3 → vol_ratio=amount_yi*1e5/prev_amount。
        # 注意这是 14:30 半日累计额 vs T-1 全日额，故 vol_ratio≈0.7 已相当于追平昨日全日量能节奏。
        prev_amount = bars[-1].get("amount") if bars else None
        ud = ind.up_days(bars) if bars else None   # 无历史→None(未知)，不伪装成"连涨0天"(codex 门2)
        vol_ratio = None
        if prev_amount:
            try:
                vol_ratio = round(cand.get("amount_yi", 0) * 1e5 / prev_amount, 2)
            except (TypeError, ZeroDivisionError):
                vol_ratio = None

        cards.append({
            "code": code, "name": name, "pct_chg": cand.get("pct_chg"),
            "price": live, "amount_yi": cand.get("amount_yi"),
            "is_limit_up": cand.get("is_limit_up"), "close_pos": cand.get("close_pos"),
            "amplitude": cand.get("amplitude"),
            # —— 逻辑 ——
            "in_main_sector": bool(industry) and industry in main_sectors,
            "main_sector_status": "missing" if (ms_degraded and not main_sectors) else "ok",
            "main_sector_degraded": ms_degraded,
            "in_hot_concept": bool(concept_row.get("in_hot_concept")),
            "concept_names": list(concept_row.get("concept_names") or []),
            "concept_status": concept_row.get("concept_status", "source_failed"),
            "stock_concept_names": list(
                concept_row.get("stock_concept_names") or []
            ),
            "stock_concept_total": int(
                concept_row.get("stock_concept_total") or 0
            ),
            "stock_concept_status": concept_row.get(
                "stock_concept_status", "source_failed"
            ),
            "stock_concept_source": concept_row.get("stock_concept_source", ""),
            "stock_concept_snapshot_at": concept_row.get(
                "stock_concept_snapshot_at", ""
            ),
            "teacher_hit": _teacher_mentions(teacher_blob, name, industry),
            # —— 三位一体 ——
            "rank_in_pool": rank_of.get(code),
            "index_context": index_ctx, "index_status": index_status,
            # —— 节奏 ——
            "gain5": ind.gain_nd(closes, live, gain_n),
            "ma_above": ind.above_all_ma(live, closes),
            "ma_position": ma_pos,
            "ma_position_label": ma_position_label(ma_pos),
            "up_days": ud,
            "history_status": "ok" if history_ok else "source_failed",
            # 首次放量加速代理：半日额已追平昨日全日节奏(vol_ratio>=FIRST_SURGE_VOL_RATIO_MIN)
            # 且非高位连涨(up_days<=FIRST_SURGE_UP_DAYS_MAX)。ud=None(历史缺失)时不成立。
            # 半日 vs 全日本质不可完全对齐(无分时数据)，vol_ratio 作为 [事实] 一并喂 LLM 自行判读。
            "first_surge": (vol_ratio is not None and vol_ratio >= C.FIRST_SURGE_VOL_RATIO_MIN
                             and ud is not None and ud <= C.FIRST_SURGE_UP_DAYS_MAX),
            "vol_ratio": vol_ratio,
            # —— 节点 ——
            "dist_to_high": ind.dist_to_high(live, highs, high_n),
            "broke_high": ind.broke_prior_high(live, highs, high_n),
            "calendar": cal,
            # —— 产业逻辑（不进入粗分）——
            "sw_l2": logic.get("sw_l2") or industry,
            "business_summary": logic.get("business_summary", ""),
            "product_names": logic.get("product_names") or [],
            "business_source": logic.get("business_source", ""),
            "business_status": logic.get("business_status", "source_failed"),
            "industry_position": logic.get("industry_position", ""),
            "catalyst_evidence": logic.get("catalyst_evidence") or [],
            "catalyst_status": logic.get("catalyst_status", "source_failed"),
        })
    return cards


def _coarse_score(card: dict) -> float:
    s = 0.0
    if card.get("in_main_sector"):
        s += C.W_LOGIC_MAIN
    if card.get("in_hot_concept"):
        s += C.W_LOGIC_CONCEPT
    if card.get("teacher_hit"):
        s += C.W_LOGIC_TEACHER
    rank = card.get("rank_in_pool")
    if rank is not None and rank <= C.TRINITY_TOP_RANK:
        s += C.W_TRINITY_TOP
    if card.get("first_surge"):
        s += C.W_RHYTHM_FIRST
    if card.get("ma_above"):
        s += C.W_RHYTHM_MA
    if card.get("broke_high"):
        s += C.W_NODE_BREAK
    return s


def score_all(cards: list[dict]) -> list[dict]:
    scored = [{**c, "total": _coarse_score(c)} for c in cards]
    scored.sort(key=lambda c: (-c["total"], c.get("code", "")))
    for i, c in enumerate(scored, start=1):
        c["rank_score"] = i
    return scored
