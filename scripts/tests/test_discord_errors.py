"""Discord 失败诊断只保留状态码或异常类型。"""
import logging
from unittest.mock import Mock

import pytest
import requests

from pushers import DiscordPusher


@pytest.mark.parametrize("failure, diagnostic", [
    ("rejected", "429"),
    ("unexpected_status", "HTTP"),
    ("timeout", "Timeout"),
    ("connection", "ConnectionError"),
])
def test_discord_failure_logs_only_safe_diagnostics(failure, diagnostic, monkeypatch, caplog):
    caplog.set_level(logging.ERROR, logger="pushers.discord_pusher")
    bot = DiscordPusher({"webhook_pre": "private-destination"})
    assert bot.initialize()
    detail = "private-destination private-body"
    status = detail if failure == "unexpected_status" else 429
    post = Mock(return_value=Mock(status_code=status, text=detail))
    if failure == "timeout":
        post.side_effect = requests.Timeout(detail)
    if failure == "connection":
        post.side_effect = requests.ConnectionError(detail)
    monkeypatch.setattr(requests, "post", post)
    assert not bot.send_markdown("测试", "private-body")
    post.assert_called_once()
    assert diagnostic in caplog.text
    assert "private-destination" not in caplog.text and "private-body" not in caplog.text


@pytest.mark.parametrize("status", [200, 204])
def test_discord_success_does_not_read_or_log_body(status, monkeypatch, caplog):
    bot = DiscordPusher({"webhook_pre": "private-destination"})
    assert bot.initialize()
    post = Mock(return_value=Mock(spec=["status_code"], status_code=status))
    monkeypatch.setattr(requests, "post", post)
    assert bot.send_text("private-body")
    post.assert_called_once()
    assert "private-destination" not in caplog.text and "private-body" not in caplog.text
