"""定时任务接口计数。只记固定事件和数量，所有观测失败均不干预业务。"""
from __future__ import annotations

from collections import Counter
from datetime import datetime
import atexit
import json
import os
from pathlib import Path
import re
import threading
import stat
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[2]
KEYS = {"tushare", "ai", "metered", "input_tokens", "output_tokens", "priced", "micro_usd",
        "ding_attempt", "ding_ack"}
_counts = Counter()
_lock = threading.Lock()
_owner = None


def _save():
    try:
        if not _counts or not _owner or _owner[0] != os.getpid():
            return
        day, job = _owner[1].split(".", 1)
        folder = ROOT / "data/runs/schedule" / day
        if folder.resolve() != folder:
            return
        folder.mkdir(parents=True, mode=0o700, exist_ok=True)
        fd = os.open(folder / (job + ".counts"), os.O_WRONLY | os.O_APPEND | os.O_CREAT |
                     os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
        try:
            if stat.S_ISREG(os.fstat(fd).st_mode):
                os.write(fd, (json.dumps(dict(_counts), allow_nan=False) + "\n").encode())
        finally:
            os.close(fd)
    except Exception:
        pass


def count(event, amount=1):
    global _owner
    try:
        tag = os.environ.get("TRADE_METER_ID", "")
        if not tag or event not in KEYS or type(amount) is not int or amount < 0:
            return
        with _lock:
            if _owner is None:
                if (not re.fullmatch(r"\d{4}-\d{2}-\d{2}\.[a-z0-9-]{1,50}", tag)
                        or not tag.startswith(datetime.now(ZoneInfo("Asia/Shanghai")).date().isoformat() + ".")):
                    return
                _owner = (os.getpid(), tag)
                atexit.register(_save)
            if _owner == (os.getpid(), tag):
                _counts[event] += amount
    except Exception:
        pass


def tokens(model, payload):
    if not os.environ.get("TRADE_METER_ID"):
        return
    try:
        usage = payload["usage"]
        i, o = usage["input_tokens"], usage["output_tokens"]
        if type(i) is not int or type(o) is not int or i <= 0 or o < 0:
            return
        count("metered")
        count("input_tokens", i)
        count("output_tokens", o)
        # 只有同一已核计费模型、服务档位、用量结构才能估价，不猜其他模型单价。
        if __package__:
            from .openai_responses import ASTRA_MODEL, check_response_model
            from .response_usage import usage as priced_usage
        else:
            from openai_responses import ASTRA_MODEL, check_response_model
            from response_usage import usage as priced_usage
        if model == ASTRA_MODEL:
            check_response_model(payload, model=model)
            cost = priced_usage(payload)["micro_usd"]
            count("priced")
            count("micro_usd", cost)
    except Exception:
        pass
