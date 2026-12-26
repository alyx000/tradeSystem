"""鞠磊 0408 · 本地扫描与回放，仅读既有归档，不联网、不推送。"""

import argparse
import json
import sys
from contextlib import closing
from datetime import date
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from db.connection import get_readonly_connection
from services.course_0408 import ERRORS, REPORTS
from services.course_0408_observe import replay
from services.course_0408_report import LABELS, fmt, hit_text, save
from services.course_0408_rules import Gap
from utils.realtime_quote import shanghai_now


def summary(result):
    lines = [f"鞠磊 0408 · 本地回放 · {LABELS[result['status']]}"]
    for session in result["sessions"]:
        c = session["close"]
        w = session["review"]["weak"]
        lines.append(session["date"] + "　" + LABELS[session["status"]])
        if c and "volume" in c:
            lines.append(
                "　[事实] "
                + "　".join(
                    label + " " + fmt(hit_text(c[key])) + "/" + str(c[key]["evaluated"])
                    for key, label in [
                        ("weak", "分歧"),
                        ("volume", "均量线"),
                        ("reexpand", "再放量"),
                        ("string", "首阴"),
                    ]
                )
            )
            top = c["mainline"]["top"]
            lines.append("　[事实] 前30单一行业最大家数 " + fmt(top["highest"] if top else None))
            lines.append("　[判断] 主线行业 " + ("、".join(c["mainline"]["sectors"] or []) or "未核"))
            lines.append(
                "　待复核分歧 " + ("、".join(h["name"] + h["code"] for h in c["weak"]["hits"]) or "详见覆盖")
            )
        if c and c["gaps"]:
            lines.append("　缺口 " + "、".join(c["gaps"][:5]))
        if w:
            x = w["coverage"]
            lines.append(
                f"　[事实] 昨分歧 {x['expected']}　竞价四槽齐 {x['four']}　开盘可核 {x['open']}　"
                f"09:35 可核 {x['price_0935']}　09:40 可核 {x['price_0940']}"
            )
        else:
            lines.append("　前一开放日样本未核，不能回放")
    if "path" in result:
        lines.append("报告 " + result["path"])
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--date", type=date.fromisoformat, required=True, help="最后观察日（上海）")
    parser.add_argument("--days", type=int, default=1, help="最近 1 至 20 个开放日")
    parser.add_argument(
        "--morning",
        action="store_true",
        help="只读前夜分歧与当日最晚 09:44:59 已取得的早盘证据",
    )
    parser.add_argument("--save", action="store_true", help="另存独立本地批次")
    parser.add_argument("--input-by", choices=["USER"])
    parser.add_argument("--no-push", action="store_true", help="始终不推送")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    if args.save != bool(args.input_by):
        parser.error("归档须同时使用 --save --input-by USER")
    if not 1 <= args.days <= 20 or (args.morning and args.days != 1):
        parser.error("盘后可回放 1 至 20 个开放日，早盘仅单日")
    now = shanghai_now()
    if args.date > now.date() or (args.date == now.date() and not args.morning and now.hour < 15):
        parser.error("不接受未来日期，收盘前仅允许 --morning")
    try:
        with closing(get_readonly_connection()) as conn:
            conn.execute("BEGIN")
            result = replay(conn, REPORTS, args.date.isoformat(), args.days, args.morning, now)
        if args.save:
            result["path"] = str(save(result, REPORTS, args.input_by))
    except ERRORS as exc:
        reason = str(exc) if isinstance(exc, Gap) else "日历、数据或本地报告未通过校验"
        print(
            json.dumps(
                {
                    "status": "source_failed",
                    "reason": reason,
                    "error_type": type(exc).__name__,
                },
                ensure_ascii=False,
            )
        )
        return 2
    print(json.dumps(result, ensure_ascii=False, allow_nan=False) if args.json else summary(result))
    return 0 if result["status"] == "complete" else 2


if __name__ == "__main__":
    raise SystemExit(main())
