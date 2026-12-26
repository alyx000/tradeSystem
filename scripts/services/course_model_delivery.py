"""课程短卡每槽只尝试一次。网络超时和进程中断保留不确定状态。"""

import hashlib
import json
import os

import requests
from pushers.dingtalk_pusher import DingTalkPusher
from services.course_model_scanner import _atomic_write_text
from utils.realtime_quote import shanghai_now


class ReceiptPusher(DingTalkPusher):
    def _post(self, url, payload):
        with requests.Session() as session:
            session.trust_env = False
            response = session.post(
                url, json=payload, timeout=10, allow_redirects=False
            )
        self.http_status = response.status_code
        code = response.json().get("errcode")
        self.errcode = code if type(code) is int else None
        return self.http_status == 200 and self.errcode == 0


def deliver(folder, title, card, actor, expires):
    path = folder / "receipt.json"
    pusher = ReceiptPusher()
    if not pusher.initialize():
        return {"status": "missing_config"}
    now = shanghai_now()
    if expires and now >= expires:
        return {"status": "expired"}
    receipt = {
        "input_by": actor,
        "attempted_at": now.isoformat(),
        "status": "unknown",
        "card_sha256": hashlib.sha256(card.encode()).hexdigest(),
    }
    # 独占创建且落盘后才联网。调用方持有日期和槽位锁。
    with path.open("x", encoding="utf-8") as stream:
        json.dump(receipt, stream)
        stream.flush()
        os.fsync(stream.fileno())
    try:
        if pusher.send_markdown(title, card):
            receipt["status"] = "sent"
        elif pusher.http_status == 200 and pusher.errcode is not None:
            receipt["status"] = "failed"
    except (
        requests.RequestException,
        ValueError,
        TypeError,
        AttributeError,
        OSError,
    ) as exc:
        receipt["error_type"] = type(exc).__name__
    receipt.update(
        http_status=getattr(pusher, "http_status", None),
        errcode=getattr(pusher, "errcode", None),
    )
    _atomic_write_text(path, json.dumps(receipt, indent=2))
    return json.loads(path.read_text())
