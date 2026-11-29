"""
多渠道推送管理器
同时向多个渠道推送消息
"""
from __future__ import annotations

import logging
import os
from .base import MessagePusher
from .dingtalk_pusher import DingTalkPusher

logger = logging.getLogger(__name__)


class MultiPusher:
    """管理多个推送渠道，统一推送"""

    def __init__(self):
        self._pushers: list[MessagePusher] = []
        self._register_dingtalk_from_env()

    def register(self, pusher: MessagePusher) -> None:
        if pusher.enabled:
            self._pushers.append(pusher)
            logger.info(f"注册推送渠道: {pusher.name}")

    def _register_dingtalk_from_env(self) -> None:
        token = os.getenv("DINGTALK_WEBHOOK_TOKEN", "")
        secret = os.getenv("DINGTALK_WEBHOOK_SECRET", "")
        if not token or not secret:
            return
        pusher = DingTalkPusher({"webhook_token": token, "webhook_secret": secret})
        pusher.initialize()
        self.register(pusher)

    def send_report(
        self, report_type: str, title: str, content: str,
        *, excluded_channels: tuple[str, ...] = (),
    ) -> dict[str, bool]:
        """向未排除的渠道推送报告；跳过的渠道不计作成功或失败。"""
        if report_type == "pre_market":
            excluded_channels = (*excluded_channels, "dingtalk")
        results = {}
        for pusher in self._pushers:
            if pusher.name in excluded_channels:
                logger.info("  已关闭该报告推送: %s / %s", pusher.name, title)
                continue
            ok = pusher.send_report(report_type, title, content)
            results[pusher.name] = ok
            if ok:
                logger.info(f"  推送成功: {pusher.name}")
            else:
                logger.warning(f"  推送失败: {pusher.name}")
        return results

    def send_alert(self, message: str) -> dict[str, bool]:
        """发送告警消息到所有渠道"""
        results = {}
        for pusher in self._pushers:
            ok = pusher.send_text(message, channel="alert")
            results[pusher.name] = ok
        return results
