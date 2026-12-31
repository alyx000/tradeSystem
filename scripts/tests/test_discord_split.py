"""Discord 长文分段与失败回执，全部使用模拟请求。"""
from unittest.mock import Mock

import pytest
import requests

from pushers.discord_pusher import DiscordPusher, MAX_LENGTH


@pytest.mark.parametrize("message", [
    "正文",
    "甲" * MAX_LENGTH,
    "段" * 2600,
    "📌" * 1100,
    "开头\n" + "甲" * (MAX_LENGTH * 3) + "\n末尾",
    "首段\n\n" + "长句\n" * 800 + "最后一行",
    "甲" * MAX_LENGTH + "\n" + "乙" * MAX_LENGTH,
], ids=["short", "exact", "long", "emoji", "mixed", "lines", "newline-at-limit"])
def test_chunks_preserve_content_and_stay_within_budget(message):
    chunks = DiscordPusher()._split(message, MAX_LENGTH)
    assert "".join(chunks) == message
    assert all(part.strip() and len(part.encode("utf-16-le")) <= 2 * MAX_LENGTH for part in chunks)
    if len(message.encode("utf-16-le")) <= 2 * MAX_LENGTH:
        assert chunks == [message]


def test_no_additional_request_for_whitespace_only_tail():
    text = "甲" * MAX_LENGTH
    assert DiscordPusher()._split(text + "\n", MAX_LENGTH) == [text]


def test_line_break_preferred_over_cutting_the_next_line():
    assert DiscordPusher()._split("第一行\n第二行", 5) == ["第一行\n", "第二行"]


@pytest.fixture
def channel(monkeypatch):
    bot = DiscordPusher({"webhook_pre": "mock"})
    assert bot.initialize()
    post = Mock(return_value=Mock(status_code=204))
    monkeypatch.setattr(requests, "post", post)
    return bot, post


@pytest.mark.parametrize("markdown", [True, False])
def test_long_message_uses_ordered_bounded_requests(channel, markdown):
    bot, post = channel
    body = "长" * 3900
    expected = f"**📌 标题**\n\n{body}\n" if markdown else body
    ok = bot.send_markdown("标题", body) if markdown else bot.send_text(body)
    assert ok and post.call_count == 3
    parts = [call.kwargs["json"]["content"] for call in post.call_args_list]
    assert "".join(parts) == expected
    assert all(len(part) <= MAX_LENGTH for part in parts)
    assert all(call.args == ("mock",) and call.kwargs["timeout"] == 10 for call in post.call_args_list)


def test_failure_stops_before_next_chunk_without_retry(channel):
    bot, post = channel
    post.side_effect = [Mock(status_code=200), Mock(status_code=400), Mock(status_code=204)]
    assert not bot.send_text("甲" * (MAX_LENGTH * 3))
    assert post.call_count == 2


@pytest.mark.parametrize("message", ["", " \n", "\n" * (MAX_LENGTH + 1)], ids=["empty", "space", "newlines"])
def test_empty_delivery_cannot_be_reported_as_success(channel, message):
    bot, post = channel
    assert not bot.send_text(message)
    post.assert_not_called()
