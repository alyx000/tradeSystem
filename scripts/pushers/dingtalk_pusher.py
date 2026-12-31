"""
DingTalk Webhook 推送
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import logging
import os
import time
import urllib.parse

import requests

from .base import MessagePusher, webhook_error
from utils import schedule_meter

logger = logging.getLogger(__name__)


class DingTalkPusher(MessagePusher):
    name = "dingtalk"

    def __init__(self, config: dict | None = None):
        super().__init__(config)
        self.webhook_token = ""
        self.webhook_secret = ""
        self.trust_env = False

    def initialize(self) -> bool:
        self.webhook_token = self.config.get("webhook_token") or os.getenv(
            "DINGTALK_WEBHOOK_TOKEN", ""
        )
        self.webhook_secret = self.config.get("webhook_secret") or os.getenv(
            "DINGTALK_WEBHOOK_SECRET", ""
        )
        # 默认不走系统代理，避免自动化环境里 HTTP(S)_PROXY 指向不可达本机代理导致推送失败。
        # 如确需走代理，可在 config 里显式传入 trust_env=true。
        self.trust_env = bool(self.config.get("trust_env", False))
        self.enabled = bool(self.webhook_token and self.webhook_secret)
        if not self.enabled:
            logger.warning("DingTalk: 未配置 webhook token 或 secret")
        return self.enabled

    @staticmethod
    def _sign(timestamp: str, secret: str) -> str:
        string_to_sign = f"{timestamp}\n{secret}".encode()
        digest = hmac.new(secret.encode(), string_to_sign, hashlib.sha256).digest()
        return urllib.parse.quote_plus(base64.b64encode(digest))

    def send_text(self, text: str, channel: str = "default") -> bool:
        return self.send_markdown("消息", text, channel)

    def _post(self, url: str, payload: dict) -> bool:
        try:
            with requests.Session() as sess:
                sess.trust_env = self.trust_env
                schedule_meter.count("ding_attempt")
                resp = sess.post(url, json=payload, timeout=10)
            error = webhook_error(resp)
            if error is not None:
                logger.error("DingTalk 发送失败，%s", error)
                return False
            schedule_meter.count("ding_ack")
            return True
        except Exception as exc:
            logger.error("DingTalk 发送异常，%s", type(exc).__name__)
            return False

    def send_markdown(self, title: str, content: str, channel: str = "default") -> bool:
        if not self.enabled:
            return False

        timestamp = str(int(time.time() * 1000))
        sign = self._sign(timestamp, self.webhook_secret)
        url = (
            "https://oapi.dingtalk.com/robot/send"
            f"?access_token={self.webhook_token}&timestamp={timestamp}&sign={sign}"
        )
        payload = {
            "msgtype": "markdown",
            "markdown": {
                "title": title,
                "text": content,
            },
        }
        return self._post(url, payload)
