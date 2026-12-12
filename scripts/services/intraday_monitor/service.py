"""盘中实时阈值监控编排。"""
from __future__ import annotations

import hashlib
import math
from contextlib import nullcontext
from datetime import datetime, time, timedelta
from pathlib import Path
from typing import Callable, Iterable

from .formatter import render_alert, render_e2e_test_alert
from .catalog import catalog_path, read_book
from . import basket_open, descending_close, divergence, health
from .guards import (
    confirmed_trade_day,
    is_close_finalization_window,
    is_intraday_session,
    previous_open_dates,
    quote_is_fresh,
    shanghai_now,
)
from .monthly import monthly_history_dates
from .rules import (BABI_TOUCH_MA250_20261208_14, BANK_BELOW_DAILY_MA20_20261130_1202, DEFAULT_RULES, GRINM_MATERIALS_BELOW_MA5,
                    NANJIGUANG_BELOW_MA5_20261130_1204, STAR50_BELOW_MA60_20261130, MonitorRule, should_emit)
from .weekly import weekly_history_dates
from .state import DEFAULT_STATE_PATH, load_state, locked_state, save_state, state_lock
from utils.qfq import apply_qfq


MIN_FETCH_INTERVAL = timedelta(seconds=3)
SENT_IDS_LIMIT = 500
E2E_TEST_MARGIN_MIN = 1.0
E2E_TEST_MARGIN_RATIO = 0.001
CLOSING_SNAPSHOT_MIN_QUOTE_TIME = time(15, 0)


def _parse_iso_datetime(raw: object) -> datetime | None:
    try:
        return datetime.fromisoformat(str(raw))
    except (TypeError, ValueError):
        return None


def rule_status(*, rules=None, now=None, state_path=DEFAULT_STATE_PATH, include_inactive=False):
    """只读当前规则状态。每条规则的 updated_at 仅在其成功完成计算后写入。"""
    now = shanghai_now(now)
    day = now.date()
    try:
        state = load_state(Path(state_path))
        book = read_book(catalog_path(state_path)) if rules is None else None
        if book is not None:
            rules = book.rules.values()
    except (OSError, TypeError, ValueError, OverflowError):
        return {"status": "state_error", "as_of": now.isoformat(), "rules": [],
                "error": "盘中监控状态或规则登记簿不可读、结构异常"}
    rows = []
    for rule in rules:
        disabled = book is not None and rule.rule_id in book.disabled
        effective = not disabled and rule.is_effective_on(day)
        if not effective and not include_inactive:
            continue
        previous = state["rules"].get(rule.rule_id, {})
        if not isinstance(previous, dict):
            return {"status": "state_error", "as_of": now.isoformat(), "rules": [],
                    "error": "盘中规则状态结构异常"}
        captured = _parse_iso_datetime(previous.get("updated_at"))
        quote = _parse_iso_datetime(previous.get("last_quote_at"))
        if (captured is None or captured.tzinfo is None or captured > now
                or shanghai_now(captured).date().isoformat() != previous.get("trade_date")):
            captured = None
        if (quote is None or quote.tzinfo is None or quote > now
                or shanghai_now(quote).date().isoformat() != previous.get("trade_date")):
            quote = None
        today = health.for_status(state, rule.rule_id, now)
        if today and not effective and today.get("last_delivery") in {"pending", "failed"}:
            today = {**today, "last_delivery": "retired"}
        valid_quote = health.last_valid_quote(state, rule.rule_id, now) or quote
        rows.append({"rule_id": rule.rule_id, "code": rule.code, "name": rule.instrument_name,
                     "direction": rule.direction, "threshold": None if descending_close.applies(rule) else rule.threshold,
                     "action": rule.action_text, "unit": rule.value_unit,
                     "threshold_mode": rule.threshold_mode, "threshold_label": rule.threshold_label,
                     "inclusive": rule.inclusive, "proximity_pct": rule.proximity_pct,
                     **({"condition_text": divergence.CONDITION} if divergence.applies(rule) else {}),
                     **({"condition_text": descending_close.CONDITION, "last_line": previous.get("last_threshold")}
                        if descending_close.applies(rule) else {}),
                     **(basket_open.status(rule, previous) if rule.members else {}),
                     "disabled": disabled, "today": today,
                     "last_valid_quote_at": shanghai_now(valid_quote).isoformat() if valid_quote else None,
                     "valid_from": str(rule.valid_from) if rule.valid_from else None,
                     "valid_until": str(rule.valid_until) if rule.valid_until else None,
                     "effective_on_date": effective,
                     "last_success_at": shanghai_now(captured).isoformat() if captured else None,
                     "last_quote_at": shanghai_now(quote).isoformat() if quote else None})
    return {"status": "ok", "as_of": now.isoformat(), "rules": rows}


def _event_id(
    rule: MonitorRule,
    quote_at: str,
    value: float,
    threshold: float,
    observation_phase: str,
) -> str:
    raw = (
        f"{rule.rule_id}|{quote_at}|{value:.8f}|{threshold:.8f}|{observation_phase}"
    ).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:24]


def _event(
    rule: MonitorRule,
    quote: dict,
    quoted_at: datetime,
    source: str,
    *,
    value: float,
    threshold: float,
    threshold_source: str | None = None,
    threshold_basis_dates: list[str] | None = None,
    threshold_anchor_pre_close: float | None = None,
    observation_phase: str = "intraday",
) -> dict:
    price = float(quote["price"])
    quote_at = quoted_at.isoformat()
    return {
        "event_id": _event_id(rule, quote_at, value, threshold, observation_phase),
        "rule_id": rule.rule_id,
        "instrument_name": rule.instrument_name,
        "code": rule.code,
        "threshold": threshold,
        "threshold_source": threshold_source,
        "threshold_basis_dates": list(threshold_basis_dates or []),
        "threshold_anchor_pre_close": threshold_anchor_pre_close,
        "threshold_label": rule.threshold_label,
        "threshold_mode": rule.threshold_mode,
        "threshold_period": rule.threshold_period,
        "threshold_history_mode": rule.threshold_history_mode,
        "direction": rule.direction,
        "proximity_pct": rule.proximity_pct,
        "action_text": rule.action_text,
        "value_label": rule.value_label,
        "value_unit": rule.value_unit,
        "value_mode": rule.value_mode,
        "value": value,
        "price": price,
        "quote_at": quote_at,
        "source": source,
        "observation_phase": observation_phase,
    }


def _normalize_trade_date(raw: object) -> str | None:
    text = str(raw or "").strip().replace("-", "")[:8]
    if len(text) != 8 or not text.isdigit():
        return None
    return f"{text[:4]}-{text[4:6]}-{text[6:]}"


def _exact_history_rows(
    rows: object,
    expected_dates: list[str],
    *,
    value_key: str,
    label: str,
) -> list[dict]:
    if not isinstance(rows, list):
        raise ValueError(f"{label}返回格式非法")
    expected = set(expected_dates)
    by_date: dict[str, dict] = {}
    for raw in rows:
        if not isinstance(raw, dict):
            raise ValueError(f"{label}包含非对象行")
        trade_date = _normalize_trade_date(raw.get("trade_date"))
        if trade_date is None:
            raise ValueError(f"{label}包含非法交易日")
        if trade_date not in expected:
            raise ValueError(f"{label}返回非预期交易日 {trade_date}")
        if trade_date in by_date:
            raise ValueError(f"{label}存在重复交易日 {trade_date}")
        if raw.get(value_key) is None:
            raise ValueError(f"{label}在 {trade_date} 缺少 {value_key}")
        row = dict(raw)
        row["trade_date"] = trade_date
        by_date[trade_date] = row
    missing = [trade_date for trade_date in expected_dates if trade_date not in by_date]
    if missing:
        raise ValueError(f"{label}缺少开放日: {','.join(missing)}")
    return [by_date[trade_date] for trade_date in expected_dates]


def _initialized_provider(registry, provider_name: str, *, index_history: bool = False):
    provider = registry.get_provider(provider_name)
    if provider is None:
        raise ValueError(f"{provider_name}: 动态阈值 provider 未注册")
    if index_history and not provider.supports("get_index_daily_range"):
        raise ValueError(f"{provider_name}: 不支持指数区间日线")
    if not index_history and not provider.supports("get_stock_daily_range"):
        raise ValueError(f"{provider_name}: 不支持个股区间日线")
    if not index_history and not provider.supports("get_stock_adj_factor_range"):
        raise ValueError(f"{provider_name}: 不支持个股复权因子")
    if not bool(getattr(provider, "_initialized", False)):
        try:
            initialized = bool(provider.initialize())
        except Exception as exc:
            raise ValueError(
                f"{provider_name}: 动态阈值 provider 初始化异常 {type(exc).__name__}: {exc}"
            ) from exc
        if not initialized:
            raise ValueError(f"{provider_name}: 动态阈值 provider 初始化失败")
    return provider


def _resolve_rule_threshold(
    registry,
    rule: MonitorRule,
    quote: dict,
    *,
    now: datetime,
    db_path,
    previous_state: dict | None = None,
) -> tuple[float, str | None, list[str], float | None]:
    if rule.threshold_mode not in ("previous_close_ma", "intraday_ma"):
        return rule.resolve_threshold(quote), None, [], None

    window = int(rule.threshold_window or 0) - (rule.threshold_mode == "intraday_ma")
    period = rule.threshold_period
    day = now.date().isoformat()
    if period != "day":
        calendar = weekly_history_dates if period == "week" else monthly_history_dates
        plan = calendar(day, window, db_path=db_path)
        history_dates, basis_dates = plan if plan is not None else (None, None)
    else:
        basis_dates = previous_open_dates(day, window, db_path=db_path)
        history_dates = basis_dates
    if basis_dates is None or history_dates is None:
        if period == "month":
            raise ValueError(f"前 {window} 个已完成交易月的开放日历缺失或不可读")
        raise ValueError(f"前 {window} 个开放日历缺失或不可读")

    index_history = rule.threshold_history_mode == "index"
    quote_pre_close = None
    if not index_history:
        try:
            quote_pre_close = float(quote.get("pre_close"))
        except (TypeError, ValueError) as exc:
            raise ValueError("实时前收盘价无法用于均线坐标锚定") from exc
        if not math.isfinite(quote_pre_close) or quote_pre_close <= 0:
            raise ValueError("实时前收盘价非法")

    previous = previous_state or {}
    cached_dates = previous.get("threshold_basis_dates")
    cached_threshold = previous.get("last_threshold")
    cached_anchor = previous.get("threshold_anchor_pre_close")
    try:
        cached_anchor_value = float(cached_anchor)
    except (TypeError, ValueError):
        cached_anchor_value = float("nan")
    # 周/月末价在当前周期内不变，但昨收锚日期每日前移，仍必须逐日重验历史。
    anchor_matches = cached_anchor is None if index_history else math.isclose(
        cached_anchor_value, quote_pre_close, rel_tol=0.0, abs_tol=1e-6,
    )
    cache_day_matches = period == "day" or previous.get("trade_date") == day
    if cache_day_matches and cached_dates == basis_dates and anchor_matches:
        try:
            cached_value = float(cached_threshold)
        except (TypeError, ValueError):
            cached_value = float("nan")
        if math.isfinite(cached_value) and cached_value > 0:
            if rule.threshold_mode == "intraday_ma":
                # 仅历史样本可复用；动态均线每次用最新价替换上次盘中价。
                # 老状态若没有合法 last_price，必须重新取完整历史，不能冻结均线。
                try:
                    last_price = float(previous.get("last_price"))
                except (TypeError, ValueError):
                    last_price = float("nan")
                if math.isfinite(last_price) and last_price > 0:
                    cached_value += (rule.resolve_value(quote) - last_price) / rule.threshold_window
                else:
                    cached_value = float("nan")
        if math.isfinite(cached_value) and cached_value > 0:
            return (
                cached_value,
                str(previous.get("threshold_source") or "cached_previous_close_ma"),
                basis_dates,
                quote_pre_close,
            )

    provider_name = str(rule.threshold_provider or "").strip()
    _initialized_provider(registry, provider_name, index_history=index_history)
    start_date, end_date = history_dates[0], history_dates[-1]
    if index_history:
        result = registry.call_specific(provider_name, "get_index_daily_range", rule.code,
                                        start_date, end_date)
        if not result.success:
            raise ValueError(f"指数历史日线失败: {result.error or '未知错误'}")
        bars = _exact_history_rows(result.data, history_dates, value_key="close", label="指数日线")
        for row in bars:
            if str(row.get("ts_code") or "").upper() != rule.code.upper():
                raise ValueError("指数历史日线身份不一致")
            raw = row["close"]
            try:
                close = float(raw)
            except (TypeError, ValueError, OverflowError) as exc:
                raise ValueError("指数收盘点位非法") from exc
            if isinstance(raw, bool) or not math.isfinite(close) or close <= 0:
                raise ValueError("指数收盘点位非有限或非正数")
        # 指数点位不是股票前复权价格；不得使用股票因子或按昨收重缩放。
        threshold = rule.resolve_threshold(
            quote, historical_closes=[row["close"] for row in bars if row["trade_date"] in basis_dates],
        )
        return threshold, result.source, basis_dates, None
    daily_result = registry.call_specific(
        provider_name,
        "get_stock_daily_range",
        rule.code,
        start_date,
        end_date,
    )
    if not daily_result.success:
        raise ValueError(f"历史日线失败: {daily_result.error or '未知错误'}")
    babi_archive = rule.rule_id == BABI_TOUCH_MA250_20261208_14.rule_id
    factor_result = registry.call_specific(
        provider_name,
        "get_stock_adj_factor_range",
        rule.code,
        start_date,
        end_date,
        **({"allow_daily_archive": True, "archive_db_path": db_path} if babi_archive else {}),
    )
    if not factor_result.success:
        raise ValueError(f"复权因子失败: {factor_result.error or '未知错误'}")
    bars = _exact_history_rows(
        daily_result.data,
        history_dates,
        value_key="close",
        label="历史日线",
    )
    factors = _exact_history_rows(
        factor_result.data,
        history_dates,
        value_key="adj_factor",
        label="复权因子",
    )
    adjusted = apply_qfq(bars, factors, keys=("close",))
    if adjusted is None:
        raise ValueError("历史日线与复权因子无法按开放日对齐")
    try:
        adjusted_last_close = float(adjusted[-1]["close"])
    except (TypeError, ValueError, IndexError, KeyError) as exc:
        raise ValueError("实时前收盘价无法用于均线坐标锚定") from exc
    if (
        not math.isfinite(adjusted_last_close)
        or adjusted_last_close <= 0
    ):
        raise ValueError("实时前收盘价或历史末日收盘价非法")
    # 以前一开放日为 T 的前复权序列仍可能漏掉“今天恰为除权日”的坐标变化。
    # 新浪实时 pre_close 是今天盘口采用的官方前收盘参考价，用它把整段历史再锚到
    # 当前实时价格坐标，避免除权日把正常价格跳空误报成跌破 MA5。
    coordinate_scale = quote_pre_close / adjusted_last_close
    historical_closes = [float(row["close"]) * coordinate_scale for row in adjusted
                         if row["trade_date"] in basis_dates]
    threshold = rule.resolve_threshold(
        quote,
        historical_closes=historical_closes,
    )
    source = (
        f"{daily_result.source}+{factor_result.source}+"
        f"{rule.provider}:pre_close_anchor"
    )
    if babi_archive and factor_result.note:
        source += f"（{factor_result.note}）"
    return threshold, source, basis_dates, quote_pre_close


def _fetch_quotes(registry, rules: Iterable[MonitorRule]) -> tuple[dict[str, dict], list[str]]:
    quotes: dict[str, dict] = {}
    errors: list[str] = []
    grouped: dict[str, list[str]] = {}
    for rule in rules:
        codes = grouped.setdefault(rule.provider, [])
        codes.extend((code for code, _ in rule.members) if rule.members else (rule.code,))
        if divergence.applies(rule):
            grouped.setdefault("tdx", []).extend(code for code, _, _ in divergence.PEERS)
    for provider_name, provider_codes in grouped.items():
        codes = list(dict.fromkeys(provider_codes))
        provider = registry.get_provider(provider_name)
        if provider is None:
            errors.append(f"{provider_name}: provider 未注册")
            continue
        try:
            if not provider.initialize():
                errors.append(f"{provider_name}: provider 初始化失败")
                continue
            result = registry.call_specific(
                provider_name,
                "get_realtime_quotes",
                codes,
            )
        except Exception as exc:
            errors.append(f"{provider_name}: 实时行情异常 {type(exc).__name__}: {exc}")
            continue
        if not result.success or not isinstance(result.data, list):
            errors.append(f"{provider_name}: {result.error or '实时行情返回非法'}")
            continue
        for quote in result.data:
            if not isinstance(quote, dict):
                continue
            code = str(quote.get("code") or "").upper()
            if code in codes:
                item = dict(quote)
                item["_source"] = result.source
                if code in quotes:
                    item["_ambiguous"] = True
                quotes[code] = item
    return quotes, errors


def _send_pending(state: dict, pusher_factory: Callable[[], object]) -> tuple[bool, str | None]:
    pending = list(state.get("pending_events") or [])
    if not pending:
        return True, None
    try:
        pusher = pusher_factory()
        if not pusher.initialize():
            return False, "钉钉凭据未配置"
        content = render_alert(pending)
        if not pusher.send_markdown(title="盘中阈值监控告警", content=content):
            return False, "钉钉发送失败"
    except Exception as exc:
        return False, f"钉钉发送异常 {type(exc).__name__}: {exc}"
    sent = list(state.get("sent_event_ids") or [])
    sent.extend(event["event_id"] for event in pending)
    state["sent_event_ids"] = sent[-SENT_IDS_LIMIT:]
    state["pending_events"] = []
    return True, None


def _retire_pending_while_disabled(state_path: Path) -> int:
    """停用期只处理既有 pending；不存在状态文件时不创建任何文件。"""
    if not state_path.exists():
        return 0
    with locked_state(state_path) as state:
        pending = list(state.get("pending_events") or [])
        if not pending:
            return 0
        expired = [event.get("event_id") for event in pending if event.get("event_id")]
        state.setdefault("expired_event_ids", []).extend(expired)
        state["expired_event_ids"] = state["expired_event_ids"][-SENT_IDS_LIMIT:]
        state["pending_events"] = []
        save_state(state_path, state)
        return len(pending)


def _run_locked(
    *,
    registry,
    rules: tuple[MonitorRule, ...],
    now: datetime,
    state: dict,
    state_path: Path,
    db_path,
    dry_run: bool,
    pusher_factory: Callable[[], object],
    live_clock: bool = False,
) -> dict:
    last_fetch = _parse_iso_datetime(state.get("last_fetch_at"))
    if last_fetch is not None and last_fetch.tzinfo is not None:
        if now - last_fetch < MIN_FETCH_INTERVAL:
            return {"status": "throttled", "events": [], "errors": []}

    if not dry_run:
        state["last_fetch_at"] = now.isoformat()
        save_state(state_path, state)

    rule_states = state.setdefault("rules", {})
    observed_rules = []
    line_rules = tuple(rule for rule in rules if descending_close.applies(rule))
    line_ids = {rule.rule_id for rule in line_rules}
    line_only = bool(line_ids) and descending_close.morning_grace(now)
    for rule in rules:
        if descending_close.applies(rule) or line_only:
            continue
        if rule.members:
            record = rule_states.setdefault(rule.rule_id, {})
            if record.get("completed"):
                continue
            basket_open.load_limits(registry, rule, record, now.date().isoformat())
        observed_rules.append(rule)
    quotes, errors = _fetch_quotes(registry, observed_rules)
    received_at = shanghai_now() if live_clock else now
    events: list[dict] = []
    valid_quote_codes: set[str] = set()
    sent_ids = set(state.get("sent_event_ids") or [])
    today = now.date().isoformat()
    active_rule_ids = {rule.rule_id for rule in rules}
    basket_ids = {r.rule_id for r in rules if r.members}
    pending = list(state.get("pending_events") or [])
    current_pending = [
        event
        for event in pending
        if (str(event.get("quote_at") or "")[:10] == today or event.get("rule_id") in basket_ids)
        and event.get("rule_id") in active_rule_ids
    ]
    expired = [event.get("event_id") for event in pending if event not in current_pending]
    if expired:
        state.setdefault("expired_event_ids", []).extend(event_id for event_id in expired if event_id)
        state["expired_event_ids"] = state["expired_event_ids"][-SENT_IDS_LIMIT:]
    state["pending_events"] = current_pending
    pending_ids = {event.get("event_id") for event in current_pending}

    def gap(rule, reason, *, calculation=False, valid_quote=None, observed_at=now):
        errors.append(f"{rule.rule_id}: {reason}")
        health.observe(state, rule.rule_id, observed_at, "calculation_gap" if calculation else "quote_gap",
                       reason=str(reason), quote_at=valid_quote)

    line_sample_due = False
    for rule in line_rules:
        end = descending_close.due(received_at)
        previous = rule_states.get(rule.rule_id) or {}
        if end is None or received_at.date() != now.date():
            continue
        stamp = end.isoformat()
        if (previous.get("last_quote_at") or "") >= stamp:
            continue
        line_sample_due = True
        try:
            close, source = descending_close.read_close(rule, end, received_at)
            line = descending_close.line_at(rule, end)
        except ValueError as exc:
            gap(rule, exc, observed_at=received_at)
            continue
        price, threshold = float(close), float(line)
        valid_quote_codes.add(rule.code)
        active = close > line
        result = "matched_no_event" if active else "not_triggered"
        if should_emit(previous_active=previous.get("active"), current_active=active,
                       emit_on_initial_match=rule.emit_on_initial_match):
            event = _event(rule, {"price": price}, end, source, value=price, threshold=threshold,
                           threshold_source=descending_close.SOURCE, observation_phase="30m_close")
            if event["event_id"] not in sent_ids | pending_ids:
                events.append(event)
                pending_ids.add(event["event_id"])
                result = "triggered"
        health.observe(state, rule.rule_id, received_at, result, quote_at=end)
        rule_states[rule.rule_id] = {"trade_date": today, "active": active, "last_price": price,
                                    "last_threshold": threshold, "last_quote_at": stamp,
                                    "updated_at": received_at.isoformat()}

    for rule in observed_rules:
        if rule.members:
            valid, missing, event = basket_open.evaluate(rule, rule_states[rule.rule_id], quotes, received_at)
            valid_quote_codes.update(valid)
            reason = "；".join(missing)
            if missing:
                errors.append(f"{rule.rule_id}: {reason}")
            health.observe(state, rule.rule_id, received_at, "triggered" if event else
                           "calculation_gap" if missing else "not_triggered", reason=reason or None,
                           quote_at=max(valid.values()) if valid else None)
            if event and event["event_id"] not in sent_ids | pending_ids:
                events.append(event)
            continue
        evidence = None
        strict_session = rule.rule_id in (STAR50_BELOW_MA60_20261130.rule_id, BABI_TOUCH_MA250_20261208_14.rule_id)
        observed_at = received_at if strict_session else now
        if divergence.applies(rule):
            # 未知时只推进已验证行情的时间水位，不覆盖此前的真假/成功时间。
            record = rule_states.setdefault(rule.rule_id, {})
            seen = record.setdefault("divergence_seen", {})
            observed_at = received_at
            composite_active, evidence, missing = divergence.evaluate(rule, quotes, observed_at, seen)
            if composite_active is None:
                gap(rule, "组合条件未判定：" + "；".join(missing), observed_at=observed_at)
                continue
            valid_quote_codes.update(evidence)
            if rule.code not in evidence:
                # 两个对照都守住，足以确认组合解除；不要编造上证的价位或行情时间。
                record.update(active=False, trade_date=today, updated_at=observed_at.isoformat())
                health.observe(state, rule.rule_id, observed_at, "not_triggered", reason="两个对照指数均未跌破")
                continue
        quote = quotes.get(rule.code.upper())
        if quote is None:
            gap(rule, "实时行情缺失")
            continue
        fresh, reason, quoted_at = quote_is_fresh(quote, observed_at)
        if not fresh or quoted_at is None:
            gap(rule, reason, observed_at=observed_at)
            continue
        if strict_session and (quoted_at > observed_at or not is_intraday_session(quoted_at)
                               or not rule.is_effective_on(observed_at.date())
                               or not (is_intraday_session(observed_at) or is_close_finalization_window(observed_at))):
            gap(rule, "未取得不晚于接收时刻的当日交易时段报价", observed_at=observed_at)
            continue
        try:
            price = float(quote.get("price"))
            value = rule.resolve_value(quote)
        except (TypeError, ValueError) as exc:
            gap(rule, exc)
            continue
        previous = rule_states.get(rule.rule_id) or {}
        same_trade_date = previous.get("trade_date") == now.date().isoformat()
        if strict_session or rule.rule_id in (GRINM_MATERIALS_BELOW_MA5.rule_id, BANK_BELOW_DAILY_MA20_20261130_1202.rule_id,
                                              NANJIGUANG_BELOW_MA5_20261130_1204.rule_id):
            prior = _parse_iso_datetime(previous.get("last_quote_at")) if same_trade_date else None
            if (quote.get("_ambiguous") or isinstance(quote.get("price"), bool)
                    or (prior and (prior.tzinfo is None or quoted_at < prior or
                                   (quoted_at == prior and price != previous.get("last_price"))))):
                gap(rule, f"{rule.threshold_label}行情重复冲突或早于已处理快照")
                continue
        try:
            (
                threshold,
                threshold_source,
                threshold_basis_dates,
                threshold_anchor_pre_close,
            ) = _resolve_rule_threshold(
                registry,
                rule,
                quote,
                now=now,
                db_path=db_path,
                previous_state=previous if same_trade_date else None,
            )
        except (TypeError, ValueError) as exc:
            gap(rule, exc, calculation=True, valid_quote=quoted_at)
            continue
        if not math.isfinite(threshold) or (
            rule.value_mode == "price" and threshold <= 0
        ):
            gap(rule, "比较阈值非法", calculation=True, valid_quote=quoted_at)
            continue
        previous_active = (
            bool(previous.get("active"))
            if same_trade_date
            else None
        )
        active = composite_active if evidence is not None else rule.is_active(value, threshold=threshold)
        is_board_break = rule.threshold_mode == "daily_up_limit_break"
        if is_board_break:
            # 当日最高价能证明检查间隔内成交触板；不能把全天未触板误报为炸板。
            try:
                session_high = float(quote.get("high"))
            except (TypeError, ValueError, OverflowError):
                session_high = math.nan
            if not math.isfinite(session_high) or not price <= session_high <= threshold:
                gap(rule, "日内最高价缺失或与现价、涨停价不一致")
                continue
            last_quote_at = _parse_iso_datetime(previous.get("last_quote_at")) if same_trade_date else None
            if last_quote_at is not None and last_quote_at.tzinfo is not None:
                previous_high = previous.get("last_session_high")
                if quoted_at < last_quote_at:
                    gap(rule, "行情时间早于已处理快照")
                    continue
                # 同一交易日涨停价固定、累计日高不能降低；冲突不能清除炸板状态。
                if threshold != previous.get("last_threshold"):
                    gap(rule, "同日涨停价与已处理快照不一致")
                    continue
                if previous_high is not None and session_high < previous_high:
                    gap(rule, "日内最高价低于已处理快照")
                    continue
                if quoted_at == last_quote_at and (
                    price != previous.get("last_price")
                    or (previous_high is not None and session_high != previous_high)
                ):
                    gap(rule, "同时间戳行情字段冲突")
                    continue
            active = active and session_high == threshold
        local_time = observed_at.time().replace(tzinfo=None)
        quote_time = quoted_at.time().replace(tzinfo=None)
        close_phase = local_time >= time(15, 0)
        if close_phase and quote_time < CLOSING_SNAPSHOT_MIN_QUOTE_TIME:
            gap(rule, f"收盘行情尚未就绪（行情时间 {quote_time.isoformat()}）")
            continue
        closing_snapshot = (
            rule.threshold_mode == "daily_up_limit"
            and close_phase
            and quote_time >= CLOSING_SNAPSHOT_MIN_QUOTE_TIME
        )
        valid_quote_codes.add(rule.code.upper())
        close_confirmed_before = bool(previous.get("close_confirmed")) if same_trade_date else False
        transition_alert = should_emit(
            previous_active=previous_active,
            current_active=active,
            emit_on_initial_match=rule.emit_on_initial_match,
        )
        close_confirmation_alert = active and closing_snapshot and not close_confirmed_before
        close_event_recorded = False
        check_result = "matched_no_event" if active else "not_triggered"
        if transition_alert or close_confirmation_alert:
            event = _event(
                rule,
                quote,
                quoted_at,
                str(quote.get("_source") or rule.provider),
                value=value,
                threshold=threshold,
                threshold_source=threshold_source,
                threshold_basis_dates=threshold_basis_dates,
                threshold_anchor_pre_close=threshold_anchor_pre_close,
                observation_phase="close" if closing_snapshot or (is_board_break and close_phase) else "intraday",
            )
            if is_board_break:
                event["session_high"] = session_high
            if evidence is not None:
                event["divergence_evidence"] = list(evidence.values())
                event["divergence_gaps"] = missing
                # 主指数同一笔报价仍可能遇到对照指数先恢复、再跌破。
                key = (event["event_id"], [(c, e["quote_at"], e["value"]) for c, e in evidence.items()])
                event["event_id"] = hashlib.sha256(repr(key).encode()).hexdigest()[:24]
            if event["event_id"] not in sent_ids and event["event_id"] not in pending_ids:
                events.append(event)
                check_result = "triggered"
                pending_ids.add(event["event_id"])
                close_event_recorded = closing_snapshot
            elif closing_snapshot:
                close_event_recorded = True
        health.observe(state, rule.rule_id, observed_at, check_result, quote_at=quoted_at)
        rule_states[rule.rule_id] = {
            "trade_date": today,
            "active": active,
            "last_price": price,
            "last_value": value,
            "last_threshold": threshold,
            "threshold_source": threshold_source,
            "threshold_basis_dates": threshold_basis_dates,
            "threshold_anchor_pre_close": threshold_anchor_pre_close,
            "last_quote_at": quoted_at.isoformat(),
            "updated_at": observed_at.isoformat(),
            "close_confirmed": close_confirmed_before or close_event_recorded,
        }
        if is_board_break:
            rule_states[rule.rule_id]["last_session_high"] = session_high
        if evidence is not None:
            rule_states[rule.rule_id]["divergence_seen"] = seen

    no_data = not valid_quote_codes and (bool(observed_rules) or line_sample_due)

    if dry_run:
        if no_data:
            return {"status": "source_failed", "events": [], "errors": errors}
        return {
            "status": "dry_run",
            "events": events,
            "errors": errors,
            "quotes_checked": len(valid_quote_codes),
        }

    if events:
        state.setdefault("pending_events", []).extend(events)
    save_state(state_path, state)
    # 保留原有逐股重试口径。组合可跨日重试，但慢请求跨出合法时段时本轮暂缓。
    deferred = []
    if (basket_ids or line_ids) and state["pending_events"]:
        before_push = shanghai_now() if live_clock else now
        allowed = {r.rule_id for r in rules if r.members and before_push.date() == now.date()
                   and basket_open.in_window(r, before_push)}
        defer_ids = basket_ids - allowed
        if line_only:
            defer_ids |= active_rule_ids - line_ids
        if (before_push.date() != now.date()
                or not (is_intraday_session(before_push) or descending_close.morning_grace(before_push)
                        or is_close_finalization_window(before_push))):
            defer_ids |= line_ids
        deferred = [e for e in state["pending_events"] if e["rule_id"] in defer_ids]
        state["pending_events"] = [e for e in state["pending_events"] if e not in deferred]
    to_send = list(state.get("pending_events") or [])
    pending_before_send = len(to_send)
    push_ok, push_error = _send_pending(state, pusher_factory)
    delivered_at = shanghai_now() if live_clock else now
    health.record_delivery(state, to_send, delivered_at, push_ok)
    if push_ok:
        for event in to_send:
            if event.get("rule_id") in basket_ids:
                rule_states[event["rule_id"]]["delivered_at"] = delivered_at.isoformat()
    state["pending_events"].extend(deferred)
    save_state(state_path, state)
    status = "source_failed" if no_data else "partial" if errors or deferred else "complete"
    if not push_ok:
        status = "push_failed"
        errors.append(push_error or "钉钉发送失败")
    return {
        "status": status,
        "events": events,
        "errors": errors,
        "quotes_checked": len(valid_quote_codes),
        "pending_count": len(state.get("pending_events") or []),
        "pushed": push_ok and pending_before_send > 0,
    }


def run_check(registry, *, rules=None, now=None, state_path=DEFAULT_STATE_PATH, db_path=None,
              dry_run=False, pusher_factory=None) -> dict:
    args = dict(now=now, state_path=state_path, db_path=db_path, dry_run=dry_run, live_clock=now is None,
                pusher_factory=pusher_factory)
    if rules is not None:  # 显式注入的规则（如隔离演练）不消费正式登记簿。
        return _check_rules(registry, rules=rules, **args)
    path = catalog_path(state_path)
    try:
        # 在登记与检查间串行化；下线命令返回后不再有旧快照发送。
        local = shanghai_now(now)
        read_only = dry_run or (not is_intraday_session(local) and not is_close_finalization_window(local)
                                and not descending_close.morning_grace(local)
                                and not Path(state_path).exists())
        with nullcontext() if read_only else state_lock(path):
            args["now"] = shanghai_now(now)
            rules = read_book(path).enabled()
            return _check_rules(registry, rules=rules, **args)
    except (OSError, ValueError, TypeError, OverflowError) as exc:
        return {"status": "state_error", "events": [], "errors": [f"规则或状态异常：{exc}"], "pushed": False}


def _check_rules(
    registry,
    *,
    rules: tuple[MonitorRule, ...] = DEFAULT_RULES,
    now: datetime | None = None,
    state_path: str | Path = DEFAULT_STATE_PATH,
    live_clock: bool = False,
    db_path=None,
    dry_run: bool = False,
    pusher_factory: Callable[[], object] | None = None,
) -> dict:
    """执行一次盘中监控；正式模式写本地状态并按 pending 账本推送。"""
    local_now = shanghai_now(now)
    if not rules:
        retired_pending_count = 0
        if not dry_run:
            try:
                retired_pending_count = _retire_pending_while_disabled(Path(state_path))
            except (OSError, ValueError) as exc:
                return {
                    "status": "state_error",
                    "events": [],
                    "errors": [str(exc)],
                    "rules_checked": 0,
                    "quotes_checked": 0,
                    "pushed": False,
                }
        return {
            "status": "no_rules",
            "events": [],
            "errors": [],
            "rules_checked": 0,
            "quotes_checked": 0,
            "pushed": False,
            "retired_pending_count": retired_pending_count,
        }
    effective_rules = tuple(rule for rule in rules if rule.is_effective_on(local_now.date()))
    if not effective_rules:
        retired_pending_count = 0
        if not dry_run:
            try:
                retired_pending_count = _retire_pending_while_disabled(Path(state_path))
            except (OSError, ValueError) as exc:
                return {
                    "status": "state_error",
                    "events": [],
                    "errors": [str(exc)],
                    "rules_checked": 0,
                    "quotes_checked": 0,
                    "pushed": False,
                }
        return {
            "status": "no_active_rules",
            "events": [],
            "errors": [],
            "rules_configured": len(rules),
            "rules_checked": 0,
            "quotes_checked": 0,
            "pushed": False,
            "retired_pending_count": retired_pending_count,
        }
    close_finalization = is_close_finalization_window(local_now)
    line_morning = descending_close.morning_grace(local_now) and any(
        descending_close.applies(rule) for rule in effective_rules)
    if not is_intraday_session(local_now) and not close_finalization and not line_morning:
        return {"status": "outside_session", "events": [], "errors": []}
    trade_day = confirmed_trade_day(local_now.date().isoformat(), db_path=db_path)
    if trade_day is None:
        return {"status": "blocked_calendar", "events": [], "errors": ["交易日历缺失或不可读"]}
    if not trade_day:
        return {"status": "non_trade_day", "events": [], "errors": []}
    if pusher_factory is None:
        from pushers.dingtalk_pusher import DingTalkPusher

        pusher_factory = lambda: DingTalkPusher(config={})

    path = Path(state_path)
    if dry_run:
        try:
            state = load_state(path)
        except (OSError, ValueError):
            state = {
                "version": 1,
                "last_fetch_at": None,
                "rules": {},
                "pending_events": [],
                "sent_event_ids": [],
                "expired_event_ids": [],
            }
        return _run_locked(
            registry=registry,
            rules=effective_rules,
            now=local_now,
            state=state,
            state_path=path,
            db_path=db_path,
            dry_run=True,
            live_clock=live_clock,
            pusher_factory=pusher_factory,
        )

    try:
        with locked_state(path) as state:
            return _run_locked(
                registry=registry,
                rules=effective_rules,
                now=local_now,
                state=state,
                state_path=path,
                db_path=db_path,
                dry_run=False,
                live_clock=live_clock,
                pusher_factory=pusher_factory,
            )
    except (OSError, ValueError) as exc:
        return {"status": "state_error", "events": [], "errors": [str(exc)]}


def _finish_volume_retries(registry, first, input_by):
    from services.index_volume_monitor.service import run_volume_retry

    total = dict(first)
    previous = first
    for opening in (False, True):
        stage = "opening_retry" if opening else "targeted_retry"
        if not previous.get("opening_retry_offer" if opening else "retry_offer"):
            break
        try:
            extra = run_volume_retry(registry, previous, input_by=input_by, opening=opening)
        except Exception as exc:
            extra = {"errors": [f"定向补查异常 {type(exc).__name__}"]}
        if not extra.get(stage):
            if extra.get("errors"):
                total["errors"] = [*total.get("errors", []), *extra["errors"]]
            if extra.get("reason"):
                total["opening_retry_skipped_reason" if opening else "retry_skipped_reason"] = extra["reason"]
            break
        prior = total
        total = {**prior, **extra, "first_report_path": first.get("report_path"),
                 "first_status": first["status"], "first_pushed": first["pushed"],
                 "pushed": prior["pushed"] or extra["pushed"],
                 "events": prior["events"] + extra["events"],
                 "evaluations": prior["evaluations"] + extra.get("evaluations", []),
                 "quotes_checked": prior["quotes_checked"] + extra.get("quotes_checked", 0)}
        total["opening_retry_pushed" if opening else "retry_pushed"] = extra["pushed"]
        if not extra.get("report_path"):
            total["errors"] = prior["errors"] + extra["errors"]
            if extra["status"] == "retry_skipped":
                total["status"] = prior["status"]
        previous = extra
    return total


def run_all_checks(registry, *, dry_run: bool = False, input_by: str = "USER") -> dict:
    """统一执行独立监控，横截面优先，保留兼容的顶层回执。"""
    from .market_scan import run_market_scan
    from services.index_volume_monitor import run_index_volume

    if not isinstance(input_by, str) or not input_by.strip():
        return {"status": "invalid_request", "events": [], "errors": ["input_by不能为空"], "pushed": False}

    # 先完成10:00即关窗的横截面扫描，避免新增慢源吞掉09:59最后补扫。
    market_result = run_market_scan(registry, dry_run=dry_run)
    try:
        volume_result = run_index_volume(registry, dry_run=dry_run, input_by=input_by)
    except Exception as exc:
        # 新能力异常不得吞掉既有价格监控；失败仍显式进入总回执。
        volume_result = {"status": "state_error", "events": [], "errors": [f"{type(exc).__name__}: {exc}"], "pushed": False}
    threshold_result = run_check(registry, dry_run=dry_run)
    from services.tdx_index_archive import run_archive
    try:
        provider = registry.get_provider("tdx") if hasattr(registry, "get_provider") else None
        tdx_archive = run_archive(provider, input_by=input_by, dry_run=dry_run)
    except Exception as exc:
        tdx_archive = {"status":"archive_error", "error":f"{type(exc).__name__}: {exc}"}
    if volume_result.get("retry_offer") and input_by == "launchd" and not dry_run:
        volume_result = _finish_volume_retries(registry, volume_result, input_by)
    results = (threshold_result, market_result, volume_result)
    failing = {"blocked_calendar", "source_failed", "partial", "push_failed", "state_error", "expired_window", "invalid_request"}
    failures = [
        result["status"]
        for result in results
        if result.get("status") in failing
    ]
    if failures:
        unique_failures = set(failures)
        status = failures[0] if len(unique_failures) == 1 else "partial"
    elif dry_run and any(
        result.get("status") == "dry_run" for result in results
    ):
        status = "dry_run"
    else:
        # 窗口外/非交易日属于预期无动作；优先保留阈值监控原有状态语义。
        status = str(threshold_result.get("status") or market_result.get("status") or "complete")
    events = [event for result in results for event in result.get("events") or []]
    errors = [
        f"threshold: {error}" for error in threshold_result.get("errors") or []
    ] + [f"market_scan: {error}" for error in market_result.get("errors") or []] + [
        f"index_volume: {error}" for error in volume_result.get("errors") or []
    ]
    return {
        "status": status,
        "events": events,
        "errors": errors,
        "quotes_checked": sum(int(result.get("quotes_checked") or 0) for result in results),
        "pending_count": sum(int(result.get("pending_count") or 0) for result in results),
        "pushed": any(result.get("pushed") for result in results),
        "threshold_monitor": threshold_result,
        "market_scan": market_result,
        "index_volume_monitor": volume_result,
        "tdx_index_5m_archive": tdx_archive,
    }


def run_e2e_test(
    registry,
    *,
    input_by: str,
    confirm_real_push: bool = False,
    rule: MonitorRule | None = None,
    now: datetime | None = None,
    db_path=None,
    pusher_factory: Callable[[], object] | None = None,
) -> dict:
    """用真实新鲜行情发送一条明确标注测试的消息，不读写正式监控状态。"""
    normalized_input_by = str(input_by or "").strip()
    if not normalized_input_by:
        return {"status": "invalid_input", "events": [], "errors": ["--input-by 不能为空"]}
    if confirm_real_push is not True:
        return {
            "status": "authorization_required",
            "events": [],
            "errors": ["真实钉钉链路测试必须显式传 --confirm-real-push"],
            "pushed": False,
        }
    if rule is None and DEFAULT_RULES:
        rule = DEFAULT_RULES[0]
    if rule is None:
        return {
            "status": "no_rules",
            "events": [],
            "errors": ["当前没有启用的生产监控规则"],
            "pushed": False,
        }
    local_now = shanghai_now(now)
    if not rule.is_effective_on(local_now.date()):
        return {
            "status": "inactive_rule",
            "events": [],
            "errors": [f"规则 {rule.rule_id} 在 {local_now.date().isoformat()} 不生效"],
            "pushed": False,
        }
    if divergence.applies(rule) or descending_close.applies(rule) or rule.members:
        return {"status": "invalid_input", "events": [], "pushed": False,
                "errors": ["单标的临时阈值测试不适用于组合条件"]}
    if not is_intraday_session(local_now):
        return {"status": "outside_session", "events": [], "errors": []}
    trade_day = confirmed_trade_day(local_now.date().isoformat(), db_path=db_path)
    if trade_day is None:
        return {"status": "blocked_calendar", "events": [], "errors": ["交易日历缺失或不可读"]}
    if not trade_day:
        return {"status": "non_trade_day", "events": [], "errors": []}

    quotes, errors = _fetch_quotes(registry, (rule,))
    quote = quotes.get(rule.code.upper())
    if quote is None:
        errors.append(f"{rule.rule_id}: 实时行情缺失")
        return {"status": "source_failed", "events": [], "errors": errors}
    fresh, reason, quoted_at = quote_is_fresh(quote, local_now)
    if not fresh or quoted_at is None:
        errors.append(f"{rule.rule_id}: {reason}")
        return {"status": "source_failed", "events": [], "errors": errors}
    try:
        price = float(quote.get("price"))
    except (TypeError, ValueError):
        price = float("nan")
    if not math.isfinite(price) or price <= 0:
        errors.append(f"{rule.rule_id}: 最新价非有限或非正数")
        return {"status": "source_failed", "events": [], "errors": errors}

    try:
        value = rule.resolve_value(quote)
    except (TypeError, ValueError) as exc:
        errors.append(f"{rule.rule_id}: {exc}")
        return {"status": "source_failed", "events": [], "errors": errors}
    margin = max(E2E_TEST_MARGIN_MIN, abs(value) * E2E_TEST_MARGIN_RATIO)
    try:
        (
            production_threshold,
            production_threshold_source,
            production_basis_dates,
            production_anchor_pre_close,
        ) = _resolve_rule_threshold(
            registry,
            rule,
            quote,
            now=local_now,
            db_path=db_path,
        )
    except (TypeError, ValueError) as exc:
        errors.append(f"{rule.rule_id}: {exc}")
        return {"status": "source_failed", "events": [], "errors": errors}

    test_rule = MonitorRule(
        rule_id=f"{rule.rule_id}-e2e-test",
        instrument_name=rule.instrument_name,
        code=rule.code,
        threshold=value + margin,
        direction="below",
        provider=rule.provider,
        value_label=rule.value_label,
        value_unit=rule.value_unit,
        value_mode=rule.value_mode,
    )
    if not test_rule.is_active(value):
        return {"status": "test_condition_failed", "events": [], "errors": ["临时测试条件未命中"]}
    event = _event(
        test_rule,
        quote,
        quoted_at,
        str(quote.get("_source") or rule.provider),
        value=value,
        threshold=float(test_rule.threshold),
    )

    if pusher_factory is None:
        from pushers.dingtalk_pusher import DingTalkPusher

        pusher_factory = lambda: DingTalkPusher(config={})
    try:
        pusher = pusher_factory()
        if not pusher.initialize():
            return {"status": "push_failed", "events": [event], "errors": ["钉钉凭据未配置"], "pushed": False}
        content = render_e2e_test_alert(
            event,
            production_threshold=production_threshold,
            production_threshold_mode=rule.threshold_mode,
            production_proximity_pct=rule.proximity_pct,
            input_by=normalized_input_by,
        )
        pushed = bool(
            pusher.send_markdown(
                title=f"【测试】{rule.instrument_name}盘中监控链路验证",
                content=content,
            )
        )
    except Exception as exc:
        return {
            "status": "push_failed",
            "events": [event],
            "errors": [f"钉钉发送异常 {type(exc).__name__}: {exc}"],
            "pushed": False,
        }
    if not pushed:
        return {"status": "push_failed", "events": [event], "errors": ["钉钉发送失败"], "pushed": False}
    return {
        "status": "complete",
        "events": [event],
        "errors": errors,
        "quotes_checked": 1,
        "pushed": True,
        "production_threshold": production_threshold,
        "production_proximity_pct": rule.proximity_pct,
        "production_threshold_source": production_threshold_source,
        "production_threshold_basis_dates": production_basis_dates,
        "production_threshold_anchor_pre_close": production_anchor_pre_close,
        "input_by": normalized_input_by,
    }
