"""上海开放日课程扫描。正式任务只取当日，历史样卡使用独立入口和目录。"""

import argparse
import hashlib
from inspect import signature
import json
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from pathlib import Path
from queue import Empty, Queue
from tempfile import TemporaryDirectory
from threading import Event, Thread

from dotenv import load_dotenv

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from automations.slot_identity import dispatched
from providers.base import DataResult
from services import course_0811, course_0823, shape_review
from services import course_model_scanner as scanner
from services.board_break_intraday.data import normalize_minutes
from services.board_break_intraday.store import lock
from services.course_model_card import breakout_gap, combinations, render, render_replay
from services.course_model_delivery import deliver
from services.course_slot_quotes import fetch_slot_quotes
from services.course_model_replay_cache import _CachedFormalProvider
from services.course_model_yin_break import scan_yin_break
from tools.course_models import _init_sina_provider, _init_tushare_provider
from utils.network_env import without_standard_http_proxy
from utils.realtime_quote import SHANGHAI_TZ, shanghai_now

ROOT = scanner.DEFAULT_ARCHIVE_ROOT / "scheduled"
# 运行目录已启用首波口径，旧口径使用独立目录，绝不能混用两种父池。
PARENT_DIR = Path("close") / ("first-wave-v2" if hasattr(scanner, "DEFAULT_MACD_PARAMS") else "macd-v1")
SLOTS = ("0935", "1400", "1450", "2015")
PARENT_PARAMS = getattr(scanner, "DEFAULT_MACD_PARAMS", None)
if PARENT_PARAMS is None:
    PARENT_PARAMS = {
        key: list(p.default) if isinstance(p.default, tuple) else p.default
        for key, p in signature(scanner.scan_macd_cyq_limit_up).parameters.items()
        if p.kind == p.KEYWORD_ONLY and key != "retrospective"
    }


def wait_until(cutoff):
    while (remaining := (cutoff - shanghai_now()).total_seconds()) > 0:
        if remaining > 12 * 60:
            raise ValueError("时点超出等待范围")
        time.sleep(min(remaining, 2))


class SlotQuotes:
    """对全部实时模型同时限制日期、时分及拉取时点。"""

    def __init__(self, cutoff):
        self.cutoff = cutoff
        self.provider = _init_sina_provider()

    def get_realtime_quotes(self, codes):
        return fetch_slot_quotes(
            self.provider, codes, self.cutoff, clock=shanghai_now, wait_until=wait_until
        )


class ReplayQuotes:
    """只为历史样卡构建分钟快照。当日日线仅取前收。"""

    def __init__(self, tp, day):
        self.day = day
        self.cutoff = "14:50"
        self.minutes = {}
        self.provider = _init_sina_provider()
        result = tp.get_market_daily_quotes(day)
        self.daily = scanner._quotes_by_code(result.data, day) if result.success else {}

    def get_realtime_quotes(self, codes):
        rows = []
        for code in codes:
            if code not in self.minutes:
                self.minutes[code] = self.provider.get_stock_minutes(code, self.day)
            res = self.minutes[code]
            if not res.success or code not in self.daily:
                continue
            try:
                bars = normalize_minutes(res.data, code, self.day, self.cutoff)["rows"]
            except ValueError:
                continue
            rows.append(
                {
                    "code": code,
                    "quote_date": self.day,
                    "quote_time": self.cutoff + ":00",
                    "open": bars[0]["open"],
                    "high": max(b["high"] for b in bars),
                    "low": min(b["low"] for b in bars),
                    "price": bars[-1]["close"],
                    "volume": sum(b["vol"] for b in bars),
                    "pre_close": self.daily[code].get("pre_close"),
                }
            )
        return DataResult(rows, "sina:replay:" + self.cutoff)


def load_parent(day):
    envelope = scanner.load_archived_course_model_report(
        "macd-cyq", day, archive_root=ROOT / PARENT_DIR
    )
    r = envelope["report"]
    if (
        r["status"] not in ("complete", "empty", "partial")
        or r.get("factor_verifications")
        or r["params"] != PARENT_PARAMS
        or r["summary"]["hit_count"] != len(r["hits"])
    ):
        raise ValueError("缺合规的前一开放日归档")
    return envelope


def save_parent(report, actor):
    return scanner.archive_course_model_report(
        report,
        scanner.render_macd_cyq_markdown(report),
        archive_root=ROOT / PARENT_DIR,
        input_by=actor,
    )


def coverage_details(reports, parent, *, needs_parent):
    """按模型区分当前样本缺口和继承的前日状态。只记录可证实的计数。"""
    parts = {}
    for model, report in reports.items():
        counts = {key: len(report[key]) for key in
                  ("stale_or_missing", "insufficient", "errors", "source_errors")
                  if isinstance(report.get(key), list)}
        summary = report.get("summary") or {}
        for key in ("candidate_count", "evaluated_count"):
            if type(summary.get(key)) is int:
                counts[key] = summary[key]
        parts[model] = {"status": report["status"], **counts}
    return {"models": parts, "parent": (parent or {}).get("status", "missing") if needs_parent else "not_required"}


def run_model(name, fn, *args, **kwargs):
    try:
        return fn(*args, **kwargs)
    except Exception as exc:  # noqa: BLE001 - 数据源异常只记类型，隔离模型并避免泄露凭据。
        return {
            "model": name,
            "status": "source_failed",
            "error_type": type(exc).__name__,
        }


def intraday(tp, day, slot, cal, cutoff, prev, parent):
    if parent:
        with lock(ROOT / PARENT_DIR / "macd-cyq", prev):
            if load_parent(prev)["content_sha256"] == parent["content_sha256"]:
                return scanner.scan_macd_cyq_intraday(
                    tp,
                    day,
                    slot=slot,
                    mode="live",
                    sina_provider=SlotQuotes(cutoff),
                    cal_map=cal,
                    auto_scan_prev=False,
                    archive_root=ROOT / PARENT_DIR,
                )
    return {
        "model": "macd-cyq-intraday",
        "status": "source_failed",
        "gap": f"{prev} 候选池缺失或校验失败",
    }


def scan(tp, day, slot, cal, cutoff, sample, history_actor=None):
    reports, parent = {}, None
    prev, cal = scanner.resolve_prev_trade_date(tp, day, cal_map=cal)
    if slot != "2015" and not sample:
        try:
            parent = load_parent(prev)
        except (OSError, ValueError, KeyError, TypeError):
            pass
    if slot in ("0935", "1400"):
        # 先准备历史窗口。独立行情连接避免历史池计算阻塞前日涨停池的分钟采样。
        def live_yin():
            return scan_yin_break(
                _init_tushare_provider(),
                day,
                cal_map=cal,
                mode="live",
                sina_provider=SlotQuotes(cutoff),
                before_live=lambda: wait_until(cutoff),
                history_root=ROOT.parent / ".cache",
                history_actor=history_actor,
            )

        # 工作线程只读。慢源不得拖住另一模型的发卡或进程退出。
        queue = Queue(maxsize=1)
        Thread(
            target=lambda: queue.put(run_model("yin-break", live_yin)), daemon=True
        ).start()
        wait_until(cutoff)
        model = "macd-cyq-intraday"
        reports[model] = run_model(
            model, intraday, tp, day, slot, cal, cutoff, prev, parent
        )
        try:
            reports["yin-break"] = queue.get(
                timeout=max(0, 75 - (shanghai_now() - cutoff).total_seconds())
            )
        except Empty:
            reports["yin-break"] = {
                "model": "yin-break",
                "status": "source_failed",
                "gap": "历史池或行情超时",
            }
    elif slot == "1450":
        if not sample:
            wait_until(cutoff)
        quotes = ReplayQuotes(tp, day) if sample else SlotQuotes(cutoff)
        amp = run_model(
            "amp-20cm",
            scanner.scan_20cm_amplitude,
            tp,
            day,
            mode="live",
            sina_provider=quotes,
            max_gain=3.0,
            cal_map=cal,
            now=cutoff if sample else None,
        )
        if sample:
            amp["mode"] = "replay"
            amp.setdefault("params", {})["mode"] = "replay"
        reports["amp-20cm"] = amp
    else:
        wait_until(cutoff)
        if shanghai_now() >= cutoff + timedelta(minutes=15):
            raise ValueError("盘后启动超时")
        reports["macd-cyq"] = run_model(
            "macd-cyq", scanner.scan_macd_cyq_limit_up, tp, day
        )
        reports["yin-break"] = run_model(
            "yin-break", scan_yin_break, tp, day, cal_map=cal,
            history_root=ROOT.parent / ".cache", history_actor=history_actor,
        )
    return reports, parent


def replay_models(tp, day, cal, amp, actor):
    """历史模式一只取原始口径，前日重算写入临时目录，绝不替换定时基准。"""
    previous, cal = scanner.resolve_prev_trade_date(tp, day, cal_map=cal)
    parent = scanner.scan_macd_cyq_limit_up(tp, previous)
    cached = _CachedFormalProvider(tp)
    reports = {
        "macd-cyq": scanner.scan_macd_cyq_limit_up(tp, day),
        "yin-break": scan_yin_break(cached, day, cal_map=cal),
    }
    if amp is not None:
        reports["amp-20cm"] = amp
    if not parent.get("hits") or parent["status"] == "source_failed":
        raise ValueError("回放缺少可验证的前日样本")
    quotes = ReplayQuotes(cached, day)
    with TemporaryDirectory() as tmp:
        scanner.archive_course_model_report(
            parent,
            scanner.render_macd_cyq_markdown(parent),
            input_by=actor,
            archive_root=Path(tmp),
        )
        for slot in ("0935", "1400"):
            quotes.cutoff = slot[:2] + ":" + slot[2:]
            at = datetime.fromisoformat(day + "T" + quotes.cutoff).replace(
                tzinfo=SHANGHAI_TZ
            )
            r = scanner.scan_macd_cyq_intraday(
                tp,
                day,
                slot=slot,
                mode="live",
                sina_provider=quotes,
                cal_map=cal,
                archive_root=Path(tmp),
                auto_scan_prev=False,
                now=at,
            )
            r["mode"] = r["params"]["mode"] = "replay"
            r["time_basis"] = "historical_minutes"
            r["prev_pool_source"] = "recomputed:" + previous
            reports[slot] = r
            if amp is None:
                yin = scan_yin_break(
                    cached, day, mode="live", cal_map=cal, sina_provider=quotes, now=at
                )
                yin["mode"] = yin["params"]["mode"] = "replay"
                yin["time_basis"] = "historical_minutes"
                yin["observed_slot"] = slot
                reports["yin-" + slot] = yin
    return reports, parent


def _observe_courses(tp, day, slot, cal, actor, astra_network):
    """独立行情按 0823、0811 顺序采集。结果只归档，不进入原卡片和发送回执。"""
    observations = {}

    def collect_0811():
        if slot == "2015" and "course_0811" not in observations:
            observations["course_0811"] = run_model(
                "course-0811", course_0811.run, day, slot, live=True, actor=actor,
                root=ROOT.parent / "0811", tp=tp,
            )

    def observe():
        sp = _init_sina_provider() if slot != "2015" else None
        return course_0823.run(tp, sp, day, slot, cal, live=True,
                               root=ROOT.parent / "0823", actor=actor,
                               astra_network=astra_network, before_review=collect_0811)

    observations["course_0823"] = run_model("course-0823", observe)
    collect_0811()
    return observations


def _run_yin_break_tracker(tp, day, yin_break_report, cal, actor, course_root, *, timeout=45):
    """延迟导入并限时运行纯本地过大阴跨日跟踪；超时立即置位取消信号阻止后台继续写盘。"""
    cancel_event = Event()

    def _worker():
        from services.yin_break_tracker.service import run_scheduled_post_update

        return run_scheduled_post_update(
            tp,
            day,
            yin_break_report=yin_break_report,
            cal_map=cal,
            actor=actor,
            course_root=course_root,
            cancel_event=cancel_event,
        )

    queue = Queue(maxsize=1)
    Thread(
        target=lambda: queue.put(run_model("yin-break-tracker", _worker)),
        daemon=True,
    ).start()
    try:
        return queue.get(timeout=timeout)
    except Empty:
        cancel_event.set()
        return {
            "model": "yin-break-tracker",
            "trade_date": day,
            "status": "source_failed",
            "gap": f"跨日跟踪超时（>{timeout}s），已取消写盘",
        }


def execute(args, *, astra_network=None):
    now = shanghai_now()
    sample = bool(args.sample_date)
    day = (
        date.fromisoformat(args.sample_date).isoformat()
        if sample
        else now.date().isoformat()
    )
    slot = "1450" if sample else args.slot
    key = "non-tail" if args.non_tail else "all" if args.all_models else slot
    if sample and day >= now.date().isoformat():
        raise ValueError("样卡仅支持历史日")
    if args.seed:
        tp = _init_tushare_provider()
        days, _ = scanner.resolve_open_dates_ending_at(
            tp, (now.date() - timedelta(days=1)).isoformat(), 1
        )
        latest = days[-1]
        with lock(ROOT, latest + "-2015"):
            if (ROOT / PARENT_DIR / "macd-cyq" / (latest + ".json")).exists():
                raise ValueError("已有基准，禁止覆盖")
            r = scanner.scan_macd_cyq_limit_up(tp, latest)
            r["origin"] = "initial_rebuild"
            receipt = save_parent(r, args.input_by)
            return {"status": r["status"], "summary": r["summary"], "archive": receipt}
    cutoff = datetime.fromisoformat(f"{day}T{slot[:2]}:{slot[2:]}").replace(
        tzinfo=SHANGHAI_TZ
    )
    if not sample and not (
        cutoff - timedelta(minutes=12)
        <= now
        < cutoff + timedelta(minutes=15 if slot == "2015" else 1)
    ):
        return {"status": "outside_window"}
    folder = ROOT / ("samples" if sample else "runs") / day / key
    with lock(ROOT, ("sample-" if sample else "") + day + "-" + key), ThreadPoolExecutor(max_workers=1) as workers:
        receipt = folder / "receipt.json"
        if receipt.exists():
            return {
                "status": "already_attempted",
                "folder": str(folder),
                "delivery": json.loads(receipt.read_text()),
            }
        tp = _init_tushare_provider()
        cal = scanner.load_verified_calendar_map(tp, {int(day[:4])})
        if not cal[day]:
            return {"status": "market_closed", "day": day}
        # 给行情源几秒钟发布目标分钟的首笔报价。
        start = cutoff if sample or slot == "2015" else cutoff + timedelta(seconds=6)
        observe = not sample and slot in course_0823.SLOTS and args.input_by == "launchd" and args.save
        observation = None
        if args.non_tail:
            from services.course_model_card import render_non_tail

            envelope = None
            if args.preview_sha256:
                # 复用已核对的完整回放，避免重复拉取全部分钟线。只接受本日固定样卡路径。
                raw = (folder / "scan.json").read_bytes()
                if hashlib.sha256(raw).hexdigest() != args.preview_sha256:
                    raise ValueError("预览校验失败")
                batch = json.loads(raw)
                if (
                    batch["day"] != day
                    or batch["slot"] != key
                    or batch["sample"] is not True
                    or batch["input_by"] != "USER"
                ):
                    raise ValueError("预览身份不符")
                reports, parent = batch["reports"], batch["recomputed_parent"]
                prev, _ = scanner.resolve_prev_trade_date(tp, day, cal_map=cal)
                if parent["trade_date"] != prev:
                    raise ValueError("预览前一开放日不符")
            else:
                reports, parent = replay_models(tp, day, cal, None, args.input_by)
            title, card = render_non_tail(day, reports, parent)
            if args.preview_sha256 and card != batch["card"]:
                raise ValueError("卡片与已核对的预览不符")
        else:
            reports, envelope = scan(tp, day, slot, cal, start, sample,
                                     args.input_by if args.save and not sample else None)
            parent = envelope["report"] if envelope else None
            if args.push and not sample and slot in ("0935", "1400", "2015"):
                # 主扫描已释放行情连接。独立采集与模型同时开始，发卡不等待其他课程。
                if observe:
                    try:
                        observation = workers.submit(_observe_courses, tp, day, slot, cal, args.input_by, astra_network)
                    except (RuntimeError, OSError):
                        pass  # 无线程资源时，恢复原顺序且跳过新增的模型等待。
                remaining = (cutoff - shanghai_now()).total_seconds() + (1800 if slot == "2015" else 300)
                budget = max(0, min(120 if slot == "2015" else 45, remaining - 20))
                if observe and observation is None:
                    budget = 0
                shape_review.review_batch(reports, network=astra_network, budget=budget)
            title, card = render(day, slot, reports, parent, sample=sample)
            if sample and (
                reports["amp-20cm"]["status"] != "complete"
                or not reports["amp-20cm"]["hits"]
            ):
                return {"status": "sample_unverified", "card": card}
            if args.all_models:
                reports, parent = replay_models(
                    tp, day, cal, reports["amp-20cm"], args.input_by
                )
                title, card = render_replay(day, reports, parent)
        statuses = {m: r["status"] for m, r in reports.items()}
        incomplete = any(s in ("partial", "source_failed") for s in statuses.values())
        reviews = {k: r["astra"] for k, r in reports.items() if "astra" in r}
        incomplete |= any(r["status"] == "partial" for r in reviews.values())
        missing_breakout = breakout_gap(reports.get("yin-break", {}))
        incomplete |= missing_breakout
        needs_parent = (not sample or args.all_models or args.non_tail) and slot != "2015"
        if needs_parent and (not parent or parent["status"] == "partial"):
            incomplete = True
        result = {
            "status": "partial" if incomplete else "complete",
            "day": day,
            "slot": key,
            "models": statuses,
            "coverage": coverage_details(reports, parent, needs_parent=needs_parent),
            "shape_reviews": reviews,
            "input_by": args.input_by,
            "card": card,
            "sample": sample,
            "breakout_gap": missing_breakout,
            "parent_sha256": envelope["content_sha256"] if envelope else None,
        }
        if args.save and not args.preview_sha256:
            if (
                not sample
                and "macd-cyq" in reports
                and reports["macd-cyq"].get("schema")
            ):
                result["archive"] = save_parent(reports["macd-cyq"], args.input_by)
            result["folder"] = str(folder)
            record = dict(
                result, reports=reports, combinations=combinations(reports, parent)
            )
            if args.all_models or args.non_tail:
                record["recomputed_parent"] = parent
            scanner._atomic_write_text(
                folder / "scan.json",
                json.dumps(record, ensure_ascii=False, indent=2, allow_nan=False),
            )
            scanner._atomic_write_text(folder / "card.md", card)
        if args.preview_sha256:
            if (folder / "card.md").read_text() != card:
                raise ValueError("本地卡片已变化")
            result["folder"] = str(folder)
        if args.push or args.send_sample:
            expiry = (
                None
                if sample
                else cutoff + timedelta(minutes=30 if slot == "2015" else 5)
            )
            result["delivery"] = deliver(folder, title, card, args.input_by, expiry)
            if result["delivery"]["status"] in ("missing_config", "expired"):
                scanner._atomic_write_text(
                    folder / "not-sent.json",
                    json.dumps(
                        dict(
                            result["delivery"],
                            at=shanghai_now().isoformat(),
                            input_by=args.input_by,
                        )
                    ),
                )
        if observe:
            result.update(observation.result() if observation is not None else
                          _observe_courses(tp, day, slot, cal, args.input_by, astra_network))
        if (
            not sample
            and slot == "2015"
            and args.save
            and args.push
            and args.input_by == "launchd"
        ):
            result["yin_break_tracker"] = _run_yin_break_tracker(
                tp,
                day,
                reports.get("yin-break"),
                cal,
                args.input_by,
                ROOT.parent,
            )
        return result


def confirmed(result, slot):
    """扫描完整度与实际送达分开。旧回执、错误时点或卡片内容变更不能记本轮成功。"""
    repeat = result.get("status") == "already_attempted"
    if not repeat and (result.get("status") not in ("complete", "partial") or result.get("slot") != slot):
        return False
    try:
        day = shanghai_now().date().isoformat()
        folder = ROOT / "runs" / day / slot
        saved = json.loads((folder / "scan.json").read_text(encoding="utf-8"))
        receipt = json.loads((folder / "receipt.json").read_text(encoding="utf-8"))
        attempted = datetime.fromisoformat(receipt["attempted_at"])
        cutoff = datetime.fromisoformat(f"{day}T{slot[:2]}:{slot[2:]}").replace(tzinfo=SHANGHAI_TZ)
        if repeat:
            # 幂等返回只能核实既有回执，保留 already_attempted 标志。
            if result["folder"] != str(folder):
                return False
        elif saved["day"] != result["day"] or saved["status"] != result["status"] or saved["card"] != result["card"]:
            return False
        return (
            saved["day"] == day and saved["slot"] == slot and saved["sample"] is False
            and saved["status"] in ("complete", "partial")
            and cutoff <= attempted < cutoff + timedelta(minutes=30 if slot == "2015" else 5)
            and attempted <= shanghai_now()
            and saved["input_by"] == receipt["input_by"] == "launchd"
            and saved["card"] == (folder / "card.md").read_text(encoding="utf-8")
            and receipt == result["delivery"] and receipt["status"] == "sent"
            and receipt["http_status"] == 200 and type(receipt["errcode"]) is int
            and receipt["errcode"] == 0
            and receipt["card_sha256"] == hashlib.sha256(saved["card"].encode()).hexdigest()
        )
    except (KeyError, OSError, ValueError, TypeError, AttributeError):
        return False


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--slot", choices=SLOTS)
    mode.add_argument("--sample-date", help="按历史日 14:50 分钟数据生成独立样卡")
    style = parser.add_mutually_exclusive_group()
    style.add_argument(
        "--non-tail", action="store_true", help="合并回放早盘、午后及盘后正式卡片"
    )
    style.add_argument(
        "--all-models", action="store_true", help="历史三模式合并样卡，须逐项有命中"
    )
    mode.add_argument(
        "--seed", action="store_true", help="首次启用，按原始口径生成前一开放日基准"
    )
    parser.add_argument("--save", action="store_true")
    parser.add_argument(
        "--preview-sha256", help="仅限非尾盘历史试发，复用已核对的预览批次"
    )
    parser.add_argument("--input-by", choices=["USER", "launchd"])
    send = parser.add_mutually_exclusive_group()
    send.add_argument("--push", action="store_true")
    send.add_argument(
        "--send-sample", action="store_true", help="仅限另行明确授权的单次历史样卡"
    )
    send.add_argument("--no-push", action="store_true")
    args = parser.parse_args(argv)
    if args.input_by == "launchd" or args.push:
        if not (
            args.input_by == "launchd" and args.push and args.save and args.slot
            and dispatched("course-models", args.slot, shanghai_now())
        ):
            parser.error("正式推送仅限当前课程服务的当日指定时点")
    if args.non_tail and args.send_sample and not args.preview_sha256:
        parser.error("非尾盘合并样卡实发需使用已核对的 --preview-sha256")
    if args.preview_sha256 is not None and not (
        args.non_tail and args.send_sample and len(args.preview_sha256) == 64
    ):
        parser.error("复用预览仅限非尾盘历史试发，须提供完整 SHA256")
    if (
        args.save
        and not args.input_by
        or (args.push or args.send_sample or args.seed)
        and not args.save
        or args.push
        and not args.slot
        or args.send_sample
        and not args.sample_date
        or (args.all_models or args.non_tail)
        and (not args.sample_date or args.input_by != "USER")
        or (args.send_sample or args.seed)
        and args.input_by != "USER"
    ):
        parser.error(
            "归档与推送须 --save --input-by，正式推送限当日槽位，基准与历史试发仅限 USER"
        )
    load_dotenv(Path.home() / ".config" / "tradeSystem.env")
    try:
        astra_network = shape_review.network_settings() if args.slot in ("0935", "1400", "2015") else None
        with without_standard_http_proxy():
            result = execute(args, astra_network=astra_network)
    except Exception as exc:  # noqa: BLE001 - 数据源异常只记类型，隔离模型并避免泄露凭据。
        result = {"status": "failed", "error_type": type(exc).__name__}
    print(json.dumps(result, ensure_ascii=False, indent=2))
    if args.input_by == "launchd" and result["status"] != "market_closed":
        if not confirmed(result, args.slot):
            print("本轮送达未核实，保留原始回执，不补发", file=sys.stderr)
            return 2
    if result.get("delivery", {}).get("status") not in (None, "sent"):
        return 2
    return (
        0
        if result["status"]
        in ("complete", "empty", "market_closed", "already_attempted")
        else 2
    )


if __name__ == "__main__":
    raise SystemExit(main())
