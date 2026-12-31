"""
消息推送基类
所有推送渠道（Discord/QQ/微信等）继承此基类
"""
from __future__ import annotations

from abc import ABC, abstractmethod


def webhook_error(response) -> str | None:
    """钉钉和企业微信需要平台确认。返回可安全记录的错误摘要，避免写入响应原文。"""
    status = response.status_code
    if type(status) is not int:
        return "HTTP 状态码无效"
    if status != 200:
        return f"HTTP {status}"
    data = response.json()
    code = data.get("errcode") if isinstance(data, dict) else None
    # Python 中 False、0.0 与 0 相等，不能视为整数成功码。
    if type(code) is not int:
        return "平台错误码缺失或类型无效"
    return None if code == 0 else f"平台错误码 {code}"


class MessagePusher(ABC):
    """消息推送基类"""

    name: str = "base"

    def __init__(self, config: dict | None = None):
        self.config = config or {}
        self.enabled = False

    @abstractmethod
    def initialize(self) -> bool:
        """初始化，返回是否成功"""
        ...

    @abstractmethod
    def send_text(self, text: str, channel: str = "default") -> bool:
        """发送文本消息"""
        ...

    @abstractmethod
    def send_markdown(self, title: str, content: str, channel: str = "default") -> bool:
        """发送 Markdown 格式消息"""
        ...

    def send_report(self, report_type: str, title: str, content: str) -> bool:
        """
        发送报告，根据类型选择频道。
        report_type: pre_market / post_market / alert
        """
        channel = self.config.get("channels", {}).get(report_type, "default")
        return self.send_markdown(title, content, channel)
