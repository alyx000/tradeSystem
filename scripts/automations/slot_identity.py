"""校验本机定时子进程的服务、上海日期和时点，不能仅凭请求者放行。"""
import os
from datetime import datetime


def dispatched(family: str, key: str, now: datetime) -> bool:
    return (
        now.isoweekday() <= 5
        and os.environ.get("TRADE_SLOT_SERVICE") == "com.alyx.tradesystem." + family
        and os.environ.get("TRADE_SLOT_DAY") == now.date().isoformat()
        and os.environ.get("TRADE_SLOT_KEY") == key
    )
