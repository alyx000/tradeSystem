"""同花顺题材成分行的有效性依据。采集和归档复核使用同一规则。"""

from datetime import datetime
from zoneinfo import ZoneInfo


def same_day_response(timestamp, day):
    """同花顺应答时刻只核对采集日，不能证明历史有效日。"""
    text = str(timestamp)
    if not text.isascii() or not text.isdigit() or len(text) not in (10, 13):
        return False
    stamp = datetime.fromtimestamp(int(text[:10]), ZoneInfo("Asia/Shanghai"))
    return stamp.date().isoformat() == day


class MemberEvidenceError(ValueError):
    """仅包含可归档的固定诊断，不带上游原文。"""


def member_basis(rows, day):
    """旧接口按 Y/N 选取，新接口必须逐行返回指定交易日，禁止混用。"""
    target = day.replace("-", "")
    if not rows:
        raise MemberEvidenceError("题材成分为空")
    dated = any(r.get("trade_date") is not None for r in rows)
    if dated and any(r.get("trade_date") != target for r in rows):
        raise MemberEvidenceError("trade_date 错日或不全")
    if all(r.get("is_new") in ("Y", "N") for r in rows):
        if not any(r["is_new"] == "Y" for r in rows):
            raise MemberEvidenceError("没有当前有效成分")
        return "is_new"
    if dated and all(r.get("is_new") is None for r in rows):
        return "trade_date"
    raise MemberEvidenceError("is_new 未核验且无一致的 trade_date 成分依据")
