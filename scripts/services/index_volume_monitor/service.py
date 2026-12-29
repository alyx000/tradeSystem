"""四指数5/15分钟成交额较上一交易日同时段放量，独立状态与限窗outbox。"""
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from pathlib import Path
from time import sleep
from uuid import uuid4

from services.intraday_monitor.guards import shanghai_now
from services.intraday_monitor.state import locked_state, load_state, save_state
from .core import ALERT_TITLE, calendar_basis, windows_at, compare_window, event_id, render_alert, money, meets_growth, MIN_DELAY, MAX_DELAY
from .coverage import fallback_observation
from .alert_history import previous_windows
from .rules import INDEX_NAMES
from . import rules as rule_config
from .opening_environment import opening_observation
from .open_comparison import save_open_comparison
from .bar_archive import archive_fetched
from .archive_fallback import ArchiveFallback
from .window_price import window_price
from .targeted_retry import (
    OPENING_RETRY_GAP, OPENING_RETRY_WINDOWS, RETRY_GAP, REQUEST_BUDGET,
    can_retry, claim_retry, opening_ready_at, retry_counts, retry_deadline, retryable_data_status,
)
from .volume_split import attach_volume_splits
from .core import verified_feed

ROOT = Path(__file__).resolve().parents[3]
DEFAULT_STATE_PATH = ROOT / "data/runs/intraday-monitor/index-volume-state.json"
DEFAULT_REPORT_ROOT = ROOT / "data/reports/index-volume-monitor"
HISTORY_LIMIT = 4096


def _validate(state, rule):
    if state.get("kind") not in (None,"index-volume"):
        raise ValueError("指数成交额状态身份非法")
    if state.get("kind") is None and any(state.get(k) for k in ("rules","pending_events","sent_event_ids","expired_event_ids","last_fetch_at")):
        raise ValueError("拒绝把其他监控账本当作指数成交额状态")
    for key in ("checked_event_ids","sent_event_ids","expired_event_ids"):
        if not isinstance(state.get(key,[]),list) or any(not isinstance(v,str) for v in state.get(key,[])):
            raise ValueError("指数成交额状态账本字段非法")
    pending_ids = set()
    for e in state["pending_events"]:
        if not isinstance(e, dict):
            raise ValueError("待发事件必须为对象")
        end = datetime.fromisoformat(e["window_end"])
        code,period = e["code"],e["period_minutes"]
        current,previous = money(e["current_amount"]),money(e["previous_amount"])
        if previous <= 0:
            raise ValueError("待发事件比较基数必须为正数")
        if (end.tzinfo is None or end.utcoffset() != timedelta(hours=8)
                or type(period) is not int or (period,end) not in windows_at(end+MIN_DELAY,periods=rule.periods)
                or e["rule_id"] != rule.rule_id or code not in INDEX_NAMES
                or e["name"] != INDEX_NAMES[code] or e["event_id"] != event_id(code,period,end,rule.rule_id)
                or e["trade_date"] != end.date().isoformat()
                or date.fromisoformat(e["previous_trade_date"]) >= end.date()
                or e["start_time"] != (end-timedelta(minutes=period)).strftime("%H:%M")
                or e["end_time"] != end.strftime("%H:%M")
                or e["matched"] is not True or e["threshold_pct"] != rule.growth_pct
                or str((current/previous-1)*100) != e["growth_pct"]
                or datetime.fromisoformat(e["expires_at"]) != end+MAX_DELAY
                or not verified_feed(e) or e["amount_unit"] != "CNY"
                or not meets_growth(current,previous,rule.growth_pct)):
            raise ValueError("待发指数成交额事件损坏")
        if e["event_id"] in state["sent_event_ids"] or e["event_id"] in pending_ids:
            raise ValueError("待发事件重复或已存在于已送达账本")
        pending_ids.add(e["event_id"])


def _expire(state, now, allowed):
    keep,expired = [],[]
    for e in state["pending_events"]:
        if e["event_id"] in allowed and now <= datetime.fromisoformat(e["expires_at"]):
            keep.append(e)
        else:
            expired.append(e["event_id"])
    state["pending_events"] = keep
    state["expired_event_ids"] = (state["expired_event_ids"]+expired)[-HISTORY_LIMIT:]


def _default_pusher():
    from pushers.dingtalk_pusher import DingTalkPusher
    return DingTalkPusher(config={})


def _fetch(registry, code, previous, day, single_request=False, cutoff=None, width=None):
    try:
        options = {"max_attempts": 1} if single_request else {}
        result = registry.call_specific("eastmoney","get_index_intraday_bars",code,previous,day,period_minutes=5,**options)
        attempts = getattr(result, "transport_attempts", ())
        if result.source != "eastmoney:index_5min":
            return (None, "指数K线来源非法"), ()
        if not result.success:
            # 只对首查两个东财节点都出现临时网络错误的情形启用独立备源。
            if (not single_request and cutoff and len(attempts) == 2
                    and attempts[-1].get("endpoint") == "eastmoney_7"
                    and can_retry(result.error, result.error, day)):
                return _tdx_fallback(registry, code, previous, day, cutoff, result.error, attempts, width)
            return (None, result.error), attempts
        if not isinstance(result.data,list) or not result.data or any(
            not isinstance(row,dict) or type(row.get("period_minutes")) is not int
            or row["period_minutes"] != 5 for row in result.data
        ):
            return (None, "指数成交额监控必须使用原生5分钟K线"), attempts
        return (result.data, None), attempts
    except Exception as exc:
        return (None, f"{code}: 指数K线调用异常 {type(exc).__name__}"), ()



def _tdx_fallback(registry, code, previous, day, cutoff, original_error, attempts, width=None):
    transport = {"route": "direct", "endpoint": "tdx"}
    allowed = {"wrong_identity", "malformed_time", "off_grid", "duplicate_time", "out_of_order",
               "missing_bars", "bad_value", "bad_ohlc", "no_response", "missing_minutes",
               "budget_exhausted"}
    detail = "provider_exception"
    try:
        provider = registry.get_provider("tdx")
        if provider is None or not provider.supports("get_index_amount_5m") or (
                not provider._initialized and not provider.initialize()):
            return (None, original_error), (*attempts, {**transport, "outcome": "unavailable"})
        reply = registry.call_specific("tdx", "get_index_amount_5m", code, previous, day, cutoff,
                                       width=width)
        if reply.note in allowed:
            attempts = (*attempts, {**transport, "outcome": "source_failed", "detail": reply.note})
            transport = {"route": "direct", "endpoint": "tdx_1m"}
        expected = "tdx:index_1min" if transport["endpoint"] == "tdx_1m" else "tdx:index_5min"
        if (reply.success and reply.source == expected and isinstance(reply.data, list)
                and reply.data and all(row["period_minutes"] == 5 for row in reply.data)):
            return (reply.data, None), (*attempts, {**transport, "outcome": "valid_bars"})
        detail = reply.error if reply.error in allowed else "invalid_reply"
    except Exception:
        # 保留原始失败和同窗补查资格，不回显网络异常正文。
        pass
    outcome = "skipped" if detail == "budget_exhausted" else "source_failed"
    return (None, original_error), (*attempts, {**transport, "outcome": outcome, "detail": detail})


def _compare_with_fallback(code, period, end, previous, rows, error, rule, fallback):
    if error:
        if error.startswith(("payload_invalid", "指数K线来源非法", "指数成交额监控必须")):
            raise ValueError(error)
        primary_error = error
    else:
        try:
            return compare_window(code, period, end, previous, rows, rule=rule)
        except ValueError as exc:
            # 本次身份、单位或重复行错误保留失败，只对缺少完整比较窗补根。
            primary_error = str(exc)
            if not primary_error.startswith("缺少完整"):
                raise
    try:
        return fallback.compare(code, period, end, previous, rows or [], primary_error, rule)
    except (ValueError, TypeError, KeyError, AttributeError, OverflowError) as exc:
        raise ValueError(f"{primary_error}；同源归档不可用：{exc}") from None


def _run_locked(registry, state, path, reports, slots, now, previous, input_by, dry_run, factory, clock, rule,
                fetched=None, db_path=None, retry=None):
    _validate(state,rule)
    state["kind"] = "index-volume"
    allowed = {event_id(code,period,end,rule.rule_id) for period,end in slots for code in rule.codes}
    _expire(state,now,allowed)
    if any(e["previous_trade_date"] != previous for e in state["pending_events"]):
        raise ValueError("待发事件不是严格上一交易日同窗")
    checked = set(state.get("checked_event_ids",[]))
    requested = set(retry.record["requested_checks"]) if retry else allowed - checked
    needed = [code for code in rule.codes if any(event_id(code,p,e,rule.rule_id) in requested for p,e in slots)]
    evaluations,errors,events = [],[],[]
    if retry:
        errors.extend(retry.retained_errors)
    eligible = []
    opening_window = slots[0][1].strftime("%H:%M") in OPENING_RETRY_WINDOWS
    may_retry = retry is None or (opening_window and not retry.opening)
    requested_codes = []
    results = {}
    transports = {}
    backup_codes = set()
    tdx_codes = {}
    provider_error = None
    if needed:
        fallback = ArchiveFallback(reports / "ohlcv-5m", now, db_path=db_path)
        try:
            provider = registry.get_provider("eastmoney")
            if provider is None or not provider.supports("get_index_intraday_bars"):
                provider_error = "东方财富指数分时能力未启用"
            elif not getattr(provider,"_initialized",False) and not provider.initialize():
                provider_error = "东方财富指数分时初始化失败"
        except Exception as exc:
            provider_error = f"东方财富指数分时初始化异常 {type(exc).__name__}"
        if provider_error:
            results = {code:(None,provider_error) for code in needed}
        else:
            if retry and shanghai_now(clock()) + REQUEST_BUDGET > retry.deadline:
                return {"status":"retry_skipped","events":[],"errors":["补查开始前剩余时限不足"],"pushed":False}
            with ThreadPoolExecutor(max_workers=4) as pool:
                # 每票独立会话/有界重试，最多4个worker；不因一票失败中断其他指数。
                requested_codes = needed
                cutoff = slots[0][1].strftime("%H:%M")
                futures = {code:pool.submit(_fetch,registry,code,previous,now.date().isoformat(),
                                            bool(retry), cutoff, max(p for p, _ in slots)) for code in needed}
                for code, future in futures.items():
                    results[code], attempts = future.result()
                    if attempts:
                        transports[code] = attempts
                        if attempts[-1].get("endpoint") == "eastmoney_7" and results[code][0]:
                            backup_codes.add(code)
                        endpoint = attempts[-1].get("endpoint")
                        if endpoint in ("tdx", "tdx_1m") and results[code][0]:
                            tdx_codes[code] = endpoint
        for code in needed:
            rows,error = results[code]
            for period,end in slots:
                key = event_id(code,period,end,rule.rule_id)
                if key not in requested:
                    continue
                try:
                    if provider_error:
                        raise ValueError(provider_error)
                    if code in tdx_codes:
                        e = compare_window(code, period, end, previous, rows, rule=rule, tdx=True,
                                           minute_aggregate=tdx_codes[code] == "tdx_1m")
                    elif code in backup_codes:
                        # 历史成交额可能随节点有微差，只用同一响应中的两日完整窗口。
                        e = compare_window(code, period, end, previous, rows, rule=rule)
                        e["kline_endpoint"] = "eastmoney_7"
                    else:
                        e = _compare_with_fallback(code, period, end, previous, rows, error, rule, fallback)
                    e["input_by"] = input_by
                    e["captured_at"] = now.isoformat()
                    evaluations.append(e)
                    checked.add(key)
                    if e["matched"] and key not in state["sent_event_ids"]:
                        events.append(e)
                except (ValueError,TypeError,KeyError,OverflowError) as exc:
                    errors.append(f"{code}/{period}分钟: {exc}")
                    if may_retry and not provider_error and can_retry(error, str(exc), now.date().isoformat()):
                        eligible.append(key)
    finished = shanghai_now(clock())
    expired = windows_at(finished,periods=rule.periods) != slots
    if fetched is not None and results:
        fetched.update(rows={c: v for c, v in results.items() if c not in tdx_codes},
                       backup_codes=backup_codes, captured_at=finished.isoformat(),
                       requested_codes=requested_codes,
                       acquisition="delayed_monitor_fetch" if expired else "monitor_fetch")
    # 迟到的原值按实际取得时间进入侧档；已过期的窗口不发送、不推进已检查基线。
    if expired:
        return {"status":"expired_window","events":[],"errors":["取数完成时已超过窗口，未告警/未推进检查基线"],"pushed":False}
    attach_volume_splits(evaluations)
    for evaluation in evaluations:
        rows, _ = results[evaluation["code"]]
        archive = {} if "kline_endpoint" in evaluation else fallback.read_day(evaluation["trade_date"])
        evaluation["window_price"] = window_price(evaluation, rows, archive, finished)
    covered = len(checked & allowed)
    status = "complete" if covered == len(allowed) else ("partial" if covered else "source_failed")
    # 10点仍用本轮5分钟行情计算前半小时环境；与5/15分钟提醒周期独立。
    opening = {}
    opening_end = next((end for period,end in slots if end.strftime("%H:%M") == "10:00"), None)
    if opening_end is not None:
        opening_rows = dict(results)
        for code in tdx_codes:
            opening_rows[code] = (None, "东财分时不可用；通达信仅用于成交额提醒")
        opening["opening_environment"] = opening_observation(
            opening_rows, rule.codes, opening_end, previous, rule=rule,
            input_by=input_by, captured_at=now.isoformat())
        for item in opening["opening_environment"]["items"]:
            if item["code"] in backup_codes:
                item["kline_endpoint"] = "eastmoney_7"
    if dry_run:
        return {"status":"dry_run","data_status":status,"events":events,"errors":errors,
                "evaluations":evaluations,"pushed":False,"previous_trade_date":previous,**opening}
    if not needed and not state["pending_events"]:
        save_state(path,state)  # 仅可能退休之前窗口的pending。
        return {"status":"already_checked","events":[],"errors":[],"pushed":False,"pending_count":0,**opening}
    end = slots[0][1]
    report_path = reports / now.date().isoformat() / f"{end.strftime('%H%M')}-{uuid4().hex}.json"
    receipt = {"status":status,"input_by":input_by,"captured_at":now.isoformat(),"observed_at":finished.isoformat(),
               "previous_trade_date":previous,"evaluations":evaluations,"errors":errors,
               "archive_fallback_observation":fallback_observation(rule, slots),**opening}
    if transports:
        receipt["kline_transport"] = transports
    retry_info = {}
    offer = {"first_report": report_path.name, "window_end": end.isoformat(), "observed_at": finished.isoformat()}
    if retry:
        outcome = {**retry_counts(retry.record, requested_codes, evaluations), "status":status}
        receipt[retry.outcome_field] = retry_info[retry.outcome_field] = outcome
        if opening_window and not retry.opening:
            receipt["opening_retry_eligible"] = retry_info["opening_retry_eligible"] = eligible
            if eligible:
                retry_info["opening_retry_offer"] = {**offer, "stage": "opening_retry"}
    elif input_by == "launchd":
        receipt["retry_eligible"] = eligible
        if opening_window:
            receipt["opening_retry_enabled"] = True
        last = state.get("last_attempt") or {}
        if eligible and (last.get("window_end"), last.get("rule_id")) != (end.isoformat(), rule.rule_id):
            retry_info["retry_offer"] = offer
    save_state(report_path,receipt)  # 复用0600/同目录原子JSON写；每次attempt独立。
    state["checked_event_ids"] = list(dict.fromkeys([*state.get("checked_event_ids",[]),
                                                    *(e["event_id"] for e in evaluations)]))[-HISTORY_LIMIT:]
    pending_ids = {e["event_id"] for e in state["pending_events"]}
    for e in events:
        if e["event_id"] not in pending_ids:
            state["pending_events"].append({**e,"report_path":str(report_path)})
    state["last_attempt"] = {"input_by":input_by,"captured_at":now.isoformat(),
                             "window_end":end.isoformat(),"rule_id":rule.rule_id,
                             "status":status,"report_path":str(report_path)}
    save_state(path,state)
    pushed = False
    if state["pending_events"]:
        send_now = shanghai_now(clock())
        if windows_at(send_now,periods=rule.periods) != slots:
            _expire(state,send_now,set())
            save_state(path,state)
            return {"status":"expired_window","events":[],"errors":["发送前窗口已过期"],"pushed":False,
                    "report_path":str(report_path), "evaluations":evaluations, **retry_info}
        try:
            pending = state["pending_events"]
            content = render_alert(
                pending, previous_windows=previous_windows(pending, reports, as_of=send_now,
                                                           rule=rule, evaluations=evaluations),
                checked_ids=checked, sent_ids=state["sent_event_ids"], codes=rule.codes,
            )
            pusher = factory()
            initialized = pusher.initialize()
            # 初始化也可能耗时，真正调用发送前再检查一次。
            if windows_at(shanghai_now(clock()),periods=rule.periods) != slots:
                _expire(state,shanghai_now(clock()),set())
                save_state(path,state)
                return {"status":"expired_window","events":[],"errors":["推送初始化后窗口已过期"],"pushed":False,
                        "report_path":str(report_path), "evaluations":evaluations, **retry_info}
            if not initialized or not pusher.send_markdown(title=ALERT_TITLE,content=content):
                raise RuntimeError("钉钉初始化或发送失败")
            state["sent_event_ids"] = (state["sent_event_ids"]+[e["event_id"] for e in state["pending_events"]])[-HISTORY_LIMIT:]
            state["pending_events"] = []
            pushed = True
        except Exception as exc:
            status = "push_failed"
            errors.append(f"钉钉发送失败: {type(exc).__name__}")
        save_state(path,state)
    if opening_window:
        retry_info["data_status"] = receipt["status"]
    return {"status":status,"events":events,"errors":errors,"pushed":pushed,
            "pending_count":len(state["pending_events"]),"evaluations":evaluations,
            "previous_trade_date":previous,"report_path":str(report_path),"quotes_checked":len(needed),
            **opening,**retry_info}


def run_index_volume(registry, *, input_by="USER", dry_run=False, state_path=DEFAULT_STATE_PATH,
                     report_root=DEFAULT_REPORT_ROOT, db_path=None, clock=None, pusher_factory=None, _retry=None):
    if not isinstance(input_by,str) or not input_by.strip():
        return {"status":"invalid_request","events":[],"errors":["input_by不能为空"],"pushed":False}
    active = rule_config.DEFAULT_INDEX_VOLUME_RULES
    if not active:
        return {"status":"no_rules","events":[],"errors":[],"pushed":False}
    if len(active) != 1 or not isinstance(active[0],rule_config.IndexVolumeRule):
        return {"status":"invalid_request","events":[],"errors":["指数成交额仅接受一份有效配置"],"pushed":False}
    rule = active[0]
    clock = clock or shanghai_now
    now = shanghai_now(clock())
    slots = windows_at(now,periods=rule.periods)
    if not slots:
        return {"status":"outside_slot","events":[],"errors":[],"pushed":False}
    status,previous = calendar_basis(now.date().isoformat(),db_path)
    if status != "complete":
        return {"status":status,"events":[],"errors":["交易日历缺失或不可读"] if status=="blocked_calendar" else [],"pushed":False}
    path = Path(state_path)
    kwargs = dict(registry=registry,path=path,reports=Path(report_root),slots=slots,now=now,
                  previous=previous,input_by=input_by.strip(),dry_run=dry_run,
                  factory=pusher_factory or _default_pusher,clock=clock,rule=rule,db_path=db_path)
    try:
        if dry_run:
            state = load_state(path)
            return _run_locked(state=state,**kwargs)
        with locked_state(path) as state:
            fetched = {}
            retry = None
            if _retry:
                locked_now = shanghai_now(clock())
                if input_by == "launchd" and windows_at(locked_now, periods=rule.periods) == slots:
                    _validate(state, rule)
                    retry = claim_retry(_retry, Path(report_root), state, rule, slots, locked_now, previous)
                if retry is None:
                    return {"status":"retry_skipped", "reason":"窗口、首查或认领状态已变化",
                            "pushed":False, "events":[], "errors":[]}
                kwargs.update(now=locked_now, retry=retry)
            result = _run_locked(state=state, fetched=fetched, **kwargs)
            if retry:
                audit = retry_counts(retry.record, fetched.get("requested_codes", []), result.get("evaluations", []))
                # 即使发送前过期，已有的回执仍是实际算出的比较项。
                audit.update(result.get(retry.outcome_field, {}))
                for field in ("data_status", "opening_retry_eligible"):
                    if field in result:
                        audit[field] = result[field]
                audit.update(status=result["status"], observed_at=shanghai_now(clock()).isoformat(),
                             pushed=result.get("pushed", False),
                             report_path=Path(result["report_path"]).name if result.get("report_path") else None)
                save_state(retry.path, audit)
                result[retry.outcome_field] = audit
                result["quotes_checked"] = len(audit["requested_codes"])
            if fetched:
                # 原账本及发送流程先完成；归档失败独立留痕，不触发新的请求或投递。
                for backup, folder, key in ((False, "ohlcv-5m", "ohlcv_archive"),
                                            (True, "ohlcv-5m-eastmoney-7", "backup_ohlcv_archive")):
                    group = {c: r for c, r in fetched["rows"].items() if (c in fetched["backup_codes"]) == backup}
                    if group:
                        origin = {"acquisition": fetched["acquisition"]}
                        if backup:
                            origin["kline_endpoint"] = "eastmoney_7"
                        result[key] = archive_fetched(
                            Path(report_root) / folder, group, previous=previous, end=slots[0][1],
                            captured_at=fetched["captured_at"], input_by=input_by.strip(), origin=origin)
            end = slots[0][1]
            if end.strftime('%H:%M') >= '10:30':
                try:
                    result['open_comparison_1030'] = save_open_comparison(Path(report_root), end, shanghai_now(clock()))
                except (OSError, ValueError, TypeError, KeyError, ArithmeticError) as exc:
                    result['open_comparison_1030'] = {'status': 'report_error', 'error': str(exc)}
        if slots[0][1].strftime("%H:%M") == "15:00":
            from .coverage import FIRST_5M_DAY, receipt_coverage
            if now.date() >= FIRST_5M_DAY:
                as_of = clock()
                # 两个只读汇总独立于已结算的收盘检查与推送。
                try:
                    summary = receipt_coverage(Path(report_root), now.date(), now.date(), now=as_of, db_path=db_path)
                    result["realtime_coverage"] = {key: value for key, value in summary.items() if key != "days"}
                except (OSError, ValueError, TypeError, KeyError, OverflowError) as exc:
                    result["realtime_coverage"] = {"date": str(now.date()), "status": "unavailable",
                                                   "error": type(exc).__name__}
                prior_date = date.fromisoformat(previous)
                if prior_date >= FIRST_5M_DAY:
                    from .gap_audit import gap_audit
                    try:
                        audit = gap_audit(Path(report_root), prior_date, prior_date, now=as_of, db_path=db_path)
                        result["previous_session_gap_audit"] = audit["days"][0]
                    except (OSError, ValueError, TypeError, KeyError, IndexError, OverflowError) as exc:
                        result["previous_session_gap_audit"] = {"date": previous, "status": "unavailable",
                                                                "error": type(exc).__name__}
        return result
    except (OSError,ValueError,TypeError,KeyError,OverflowError) as exc:
        return {"status":"state_error","events":[],"errors":[f"{type(exc).__name__}: {exc}"],"pushed":False}


def run_volume_retry(registry, first, *, input_by, dry_run=False, clock=None, sleep_fn=sleep, opening=False, **kwargs):
    """在原任务末尾调用；等待错峰时不持有任何账本锁。"""
    offer = first.get("opening_retry_offer" if opening else "retry_offer")
    if dry_run or input_by != "launchd" or not offer or not retryable_data_status(first):
        return {"status":"retry_skipped","reason":"当前批次无可执行的定向补查","pushed":False,"events":[],"errors":[]}
    clock = clock or shanghai_now
    now = shanghai_now(clock())
    first_observed = datetime.fromisoformat(offer["observed_at"])
    end = datetime.fromisoformat(offer["window_end"])
    if opening and (end.strftime("%H:%M") not in OPENING_RETRY_WINDOWS or offer.get("stage") != "opening_retry"):
        return {"status":"retry_skipped","reason":"不在开盘补查窗口","pushed":False,"events":[],"errors":[]}
    gap = OPENING_RETRY_GAP if opening else RETRY_GAP
    ready = first_observed + gap
    if opening:
        parent = first.get("targeted_retry") or {}
        if not retryable_data_status(parent) or not parent.get("observed_at"):
            return {"status":"retry_skipped","reason":"普通补查缺少有效结算","pushed":False,"events":[],"errors":[]}
        settled_at = datetime.fromisoformat(parent["observed_at"])
        if now < settled_at:
            return {"status":"retry_skipped","reason":"时钟回退至普通补查结算之前","pushed":False,"events":[],"errors":[]}
        ready = opening_ready_at(first_observed, settled_at)
    due = retry_deadline(end, first_observed)
    if max(ready, now) + REQUEST_BUDGET > due or ready - now > gap:
        return {"status":"retry_skipped","reason":"剩余时间不足或时钟回退","pushed":False,"events":[],"errors":[]}
    if ready > now:
        sleep_fn((ready-now).total_seconds())
    return run_index_volume(registry, input_by=input_by, clock=clock, _retry=offer, **kwargs)
