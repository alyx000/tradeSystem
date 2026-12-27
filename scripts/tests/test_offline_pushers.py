"""仅检查模拟命令与渲染结果。实发联调脚本不属于测试套件。"""
import logging
from subprocess import CompletedProcess
from unittest.mock import Mock

import pytest

from pushers import DiscordPusher, QQBotPusher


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
