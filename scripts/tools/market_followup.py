"""盘面跟踪。collect 采集最近开放日，build 只用本地归档。"""

import argparse
import fcntl
import os
import sqlite3
import sys
from contextlib import closing
from datetime import date, datetime, time
from pathlib import Path

from dotenv import load_dotenv

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))
from db.connection import get_readonly_connection
from services.board_break_intraday.data import TZ, calendar
from services.market_followup.sources import ROOT
from utils.network_env import without_standard_http_proxy


def main(argv=None):
    now = datetime.now(TZ)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["collect", "build", "daily"])
    parser.add_argument("--date", default=now.date().isoformat())
    parser.add_argument("--input-by", required=True)
    args = parser.parse_args(argv)
    actor, day = args.input_by.strip(), args.date
    try:
        canonical = date.fromisoformat(day).isoformat()
    except ValueError:
        parser.error("日期须为 YYYY-MM-DD")
    if not actor or canonical != day or day > now.date().isoformat():
        parser.error("请求者或日期不合法")
    try:
        with closing(get_readonly_connection()) as conn:
            cal = calendar(conn, day)
            if not cal["is_open"] or (
                day == now.date().isoformat() and now.time() < time(15, 30)
            ):
                print("skipped", day, "休市或尚未到15:30")
                return 0
            if args.action != "build":
                today = calendar(conn, now.date().isoformat())
                latest = (
                    now.date().isoformat() if today["is_open"] else today["previous"]
                )
                if day != latest:
                    parser.error("实时采集仅支持最近开放日，历史请用 build")
    except (sqlite3.Error, ValueError, OSError):
        print("source_failed", day, "只读日历未通过核验")
        return 2
    os.umask(0o077)
    dest = ROOT / "market-followup" / day
    dest.mkdir(parents=True, exist_ok=True)
    with (dest / ".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        failed = False
        if args.action != "build":
            from services.market_followup.capture import capture

            load_dotenv(SCRIPTS / ".env")
            with without_standard_http_proxy():
                result = capture(
                    ROOT, day, cal["previous"], actor, history=cal["history"]
                )
            print("collect", day, result["status"], result["gaps"])
            failed = result["status"] == "source_failed"
        if args.action != "collect":
            from services.market_followup.report import build

            failed |= build(ROOT, day, cal, actor) == "source_failed"
            from services.market_followup.private import build_private

            build_private(ROOT, day, cal, actor)
        return 2 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
