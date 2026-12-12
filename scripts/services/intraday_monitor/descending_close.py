"""按截图的30分钟横轴还原下降线，仅使用同日实时取得的闭合K线。"""
from datetime import date, datetime, time, timedelta
from decimal import Decimal, InvalidOperation

from .guards import SHANGHAI_TZ
from .rules import STAR50_DESCENDING_CLOSE_20261209_11
from .state import REPO_ROOT


ARCHIVE_ROOT = REPO_ROOT / "data/reports/index-volume-monitor/ohlcv-5m"
SESSIONS = (date(2026, 12, 9), date(2026, 12, 10), date(2026, 12, 11))
CLOSES = ("10:00", "10:30", "11:00", "11:30", "13:30", "14:00", "14:30", "15:00")
DROP_PER_BAR = Decimal("1.028")
SOURCE = "截图红线估算：12月8日15:00约1379.91点，此后每根30分钟K线下移约1.028点（休市不计）"
CONDITION = "30分钟K线收盘严格高于截图红色下降线（估算）"


def applies(rule):
    return rule.rule_id == STAR50_DESCENDING_CLOSE_20261209_11.rule_id


def morning_grace(now):
    return time(11, 31) <= now.time() < time(11, 36)


def due(now):
    """只判断最近刚闭合的单槽；不把午休、隔日或补齐旧槽误算成新确认。"""
    if now.date() not in SESSIONS:
        return None
    for slot in reversed(CLOSES):
        end = datetime.combine(now.date(), time.fromisoformat(slot), tzinfo=SHANGHAI_TZ)
        if timedelta(0) <= now - end < timedelta(minutes=6):
            return end
    return None


def line_at(rule, end):
    index = len(CLOSES) * SESSIONS.index(end.date()) + CLOSES.index(end.strftime("%H:%M")) + 1
    return (Decimal(str(rule.threshold)) - DROP_PER_BAR * index).quantize(Decimal("0.01"))


def read_close(rule, end, now):
    # 迟导、盘后回放或已知冲突的档案不是实际当次收盘确认。
    from services.index_volume_monitor.bar_archive import load_archive

    if due(now) != end or not rule.is_effective_on(now.date()):
        raise ValueError("不在闭合30分钟K线的判定窗口")
    day = end.date().isoformat()
    slot = end.strftime("%H:%M")
    try:
        archive = load_archive(ARCHIVE_ROOT / f"{day}.json", day)
        if archive.get("observed_through", "") < slot:
            raise ValueError("30分钟收盘槽尚未归档")
        block = archive["indices"][rule.code]
        close = Decimal(block["bars_30m"][slot]["close"])
        for minutes in (25, 20, 15, 10, 5, 0):
            minute_end = end - timedelta(minutes=minutes)
            key = minute_end.strftime("%H:%M")
            bar = block["bars"][key]
            observed = datetime.fromisoformat(bar["captured_at"])
            if (key in block["conflicts"] or bar["acquisition"] != "monitor_fetch"
                    or observed.tzinfo is None or not minute_end <= observed <= now):
                raise ValueError("30分钟槽有冲突或未由当日实时监控取得")
        if not close.is_finite() or close <= 0 or Decimal(bar["close"]) != close:
            raise ValueError("30分钟收盘价非法或与末根5分钟收盘不符")
        return close, archive["source"]
    except (OSError, KeyError, TypeError, AttributeError, InvalidOperation) as exc:
        raise ValueError("缺少完整、可核验的30分钟闭合收盘K线") from exc
