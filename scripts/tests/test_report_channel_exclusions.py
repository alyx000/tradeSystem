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


def test_evening_keeps_premium_collection_and_watchlist_notifications(monkeypatch):
    from main import cmd_evening

    monkeypatch.setattr("main.setup_providers", lambda config: MagicMock())
    monkeypatch.setattr("db.connection.get_connection", lambda: MagicMock())
    monkeypatch.setattr("utils.trade_date.ensure_trade_calendar", lambda *a: None)
    monkeypatch.setattr("utils.trade_date.is_trade_day", lambda *a, **k: True)
    monkeypatch.setattr("utils.trade_date.get_prev_trade_date", lambda *a: "2026-09-14")
    premium = MagicMock()
    premium.collect.return_value = {"first_board": {"open_up_rate": 67.4}}
    premium.format_report.return_value = "溢价正文"
    monkeypatch.setattr("collectors.PremiumCollector", lambda *a: premium)
    watchlist = MagicMock()
    watchlist.collect.return_value = {"tier1": [], "alerts": [{"message": "测试到价提醒"}]}
    watchlist.format_report.return_value = "关注池正文"
    monkeypatch.setattr("collectors.WatchlistCollector", lambda *a: watchlist)
    exporter = MagicMock()
    monkeypatch.setattr("generators.obsidian_export.ObsidianExporter", exporter)
    multi = MagicMock()
    multi._pushers = [MagicMock()]
    monkeypatch.setattr("main.setup_pushers", lambda config: multi)

    cmd_evening({}, "2026-09-15")

    exporter.assert_not_called()
    premium.collect.assert_called_once_with("2026-09-15", "2026-09-14")
    multi.send_report.assert_any_call(
        "post_market", "溢价率回填 2026-09-14", "溢价正文",
        excluded_channels=("dingtalk",),
    )
    multi.send_report.assert_any_call(
        "post_market", "关注池日报 2026-09-15", "关注池正文",
        excluded_channels=("dingtalk",),
    )
    watchlist.collect.assert_called_once_with("2026-09-15")
    multi.send_alert.assert_called_once_with("⚠ 关注池到价提醒 2026-09-15\n• 测试到价提醒")
