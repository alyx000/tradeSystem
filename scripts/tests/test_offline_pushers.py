"""仅检查模拟命令与渲染结果。实发联调脚本不属于测试套件。"""
import json
import logging
from pathlib import Path
from subprocess import CompletedProcess
from unittest.mock import Mock, call

import pytest
import requests

from pushers import DingTalkPusher, DiscordPusher, QQBotPusher, WechatPusher


@pytest.fixture
def command(monkeypatch):
    run = Mock(return_value=CompletedProcess([], 0))
    monkeypatch.setattr("pushers.qqbot_pusher.subprocess.run", run)
    monkeypatch.setenv("OPENCLAW_CMD", "fake-openclaw")
    return run


def test_qq_missing_executable_disables_delivery(command):
    command.return_value = CompletedProcess([], 1)
    bot = QQBotPusher({"channels": {"post_market": "user:sample"}})
    assert not bot.initialize()
    assert not bot.send_report("post_market", "标题", "正文")
    assert command.call_count == 1
    assert command.call_args.args[0] == ["which", "fake-openclaw"]


@pytest.mark.parametrize("target,route", [("user:person", "c2c:person"), ("group:team", "group:team")])
def test_qq_report_resolves_channel_exactly_once(command, target, route):
    bot = QQBotPusher({"channels": {"pre_market": target, "default": "user:other"}})
    assert bot.initialize()
    command.reset_mock()
    assert bot.send_report("pre_market", "标题", "正文")
    command.assert_called_once()
    args = command.call_args.args[0]
    assert args[:3] == ["fake-openclaw", "message", "send"]
    assert f"--target=qqbot:{route}" in args
    assert "正文" in args[args.index("-m") + 1]


@pytest.mark.parametrize("outcome", ["ok", "error", "exception"])
def test_qq_logs_never_include_destination_or_message(command, caplog, outcome):
    caplog.set_level(logging.DEBUG, logger="pushers.qqbot_pusher")
    bot = QQBotPusher({"channels": {"post_market": "user:demo_private-id"}})
    assert bot.initialize()
    detail = "qqbot:c2c:demo_private-id confidential-content"
    if outcome == "error":
        command.return_value = CompletedProcess([], 7, stderr=detail)
    if outcome == "exception":
        command.side_effect = OSError(detail)
    assert bot.send_report("post_market", "标题", "confidential-content") == (outcome == "ok")
    assert "private-id" not in caplog.text
    assert "confidential-content" not in caplog.text


def test_discord_only_wraps_table_rows(monkeypatch):
    bot = DiscordPusher()
    send = Mock(return_value=True)
    monkeypatch.setattr(bot, "_send", send)
    table = "| A | B |\n|---|---|\n| 1 | 2 |"
    assert bot.send_markdown("标题", f"| 单行说明\n\n{table}")
    rendered = send.call_args.args[1]
    assert "| 单行说明" in rendered.split("```", 1)[0]
    assert rendered.count("```") == 2
    assert f"```\n{table}\n```" in rendered


@pytest.mark.parametrize("channel", ["dingtalk", "wechat-text", "wechat-markdown"])
@pytest.mark.parametrize("http, data, expected", [
    (200, {"errcode": 0}, True),
    (200, {"errcode": False}, False),
    (200, {"errcode": 0.0}, False),
    (200, {"errcode": "0"}, False),
    (200, {"errcode": 1, "errmsg": "private-detail"}, False),
    (200, {}, False),
    (200, [], False),
    (200, None, False),
    (200.0, {"errcode": 0}, False),
    (502, {"errcode": 0}, False),
])
def test_webhook_requires_explicit_platform_confirmation(channel, http, data, expected, monkeypatch, caplog):
    response = Mock(status_code=http, text="private-detail")
    response.json.return_value = data
    post, count = Mock(return_value=response), Mock()
    monkeypatch.setattr("utils.schedule_meter.count", count)
    if channel == "dingtalk":
        monkeypatch.setattr(requests.Session, "post", post)
        bot = DingTalkPusher({"webhook_token": "fixture", "webhook_secret": "fixture"})
    else:
        monkeypatch.setattr(requests, "post", post)
        bot = WechatPusher({"webhook_url": "https://example.invalid/fixture"})
    assert bot.initialize()
    ok = bot.send_text("摘要") if channel == "wechat-text" else bot.send_markdown("标题", "摘要")
    assert ok is expected
    post.assert_called_once()
    if channel.startswith("wechat"):
        assert post.call_args.kwargs["json"]["msgtype"] == channel.split("-")[1]
        count.assert_not_called()
    else:
        assert count.call_args_list == [call("ding_attempt")] + ([call("ding_ack")] if expected else [])
    if type(http) is not int or http != 200:
        response.json.assert_not_called()
    assert "private-detail" not in caplog.text


@pytest.mark.parametrize("protocol", ["dingtalk", "wechat"])
@pytest.mark.parametrize("fault", ["decode", "network"])
def test_webhook_failure_does_not_log_private_response(protocol, fault, monkeypatch, caplog):
    response = Mock(status_code=200)
    response.json.side_effect = ValueError("private-detail")
    post = Mock(return_value=response)
    if fault == "network":
        post.side_effect = requests.ConnectionError("private-detail")
    monkeypatch.setattr("utils.schedule_meter.count", Mock())
    if protocol == "dingtalk":
        monkeypatch.setattr(requests.Session, "post", post)
        bot = DingTalkPusher({"webhook_token": "fixture", "webhook_secret": "fixture"})
    else:
        monkeypatch.setattr(requests, "post", post)
        bot = WechatPusher({"webhook_url": "https://example.invalid/fixture"})
    assert bot.initialize() and not bot.send_text("摘要")
    post.assert_called_once()
    assert caplog.records and "private-detail" not in caplog.text


def test_webhook_multipart_unknown_stops_without_ack_or_resend(tmp_path, monkeypatch):
    from tools import tgb_wide_range_notify as notify

    monkeypatch.setattr(notify, "REPORTS", tmp_path)
    bot = DingTalkPusher({"webhook_token": "fixture", "webhook_secret": "fixture"})
    monkeypatch.setattr(notify, "configured_pusher", lambda: bot)
    first, second = Mock(status_code=200), Mock(status_code=200)
    first.json.return_value = {"errcode": 0}
    second.json.return_value = {"errcode": False}
    post, count = Mock(side_effect=[first, second]), Mock()
    monkeypatch.setattr(requests.Session, "post", post)
    monkeypatch.setattr("utils.schedule_meter.count", count)
    body = ("甲" * 3000 + "\n") * 3
    request = (["delta", "test"], "摘要", body, "2026-11-16", "test")
    result = notify.deliver(*request)
    assert result["status"] == "delivery_unconfirmed"
    saved = json.loads(Path(result["receipt"]).read_text())
    assert saved["total_parts"] == 3 and saved["confirmed_parts"] == [1]
    assert notify.deliver(*request) == result
    assert post.call_count == 2
    assert count.call_args_list == [call("ding_attempt"), call("ding_ack"), call("ding_attempt")]
