"""指定报告关闭钉钉时，其他渠道及后续通知仍正常发送。"""
from unittest.mock import Mock, MagicMock

from pushers.multi import MultiPusher


def test_pre_market_report_skips_dingtalk_and_keeps_other_routes(monkeypatch):
    monkeypatch.delenv("DINGTALK_WEBHOOK_TOKEN", raising=False)
    multi = MultiPusher()
    dingtalk = Mock(enabled=True)
    dingtalk.name = "dingtalk"
    discord = Mock(enabled=True)
    discord.name = "discord"
    for pusher in (dingtalk, discord):
        pusher.send_report.return_value = True
        multi.register(pusher)

    result = multi.send_report("pre_market", "盘前简报 2026-11-27", "正文")
    assert result == {"discord": True}
    dingtalk.send_report.assert_not_called()
    discord.send_report.assert_called_once_with("pre_market", "盘前简报 2026-11-27", "正文")

    multi.send_report("post_market", "其他报告", "正文")
    dingtalk.send_report.assert_called_once_with("post_market", "其他报告", "正文")


def test_excluded_channel_is_skipped_without_disabling_later_reports(monkeypatch):
    monkeypatch.delenv("DINGTALK_WEBHOOK_TOKEN", raising=False)
    multi = MultiPusher()
    dingtalk = Mock(name="dingtalk_pusher", enabled=True)
    dingtalk.name = "dingtalk"
    discord = Mock(name="discord_pusher", enabled=True)
    discord.name = "discord"
    for pusher in (dingtalk, discord):
        pusher.send_report.return_value = True
        multi.register(pusher)

    result = multi.send_report("post_market", "盘后数据报告", "本地报告正文",
                               excluded_channels=("dingtalk",))
    assert result == {"discord": True}
    dingtalk.send_report.assert_not_called()
    discord.send_report.assert_called_once()

    result = multi.send_report("post_market", "关注池日报", "其他通知")
    assert result == {"dingtalk": True, "discord": True}
    dingtalk.send_report.assert_called_once_with("post_market", "关注池日报", "其他通知")
