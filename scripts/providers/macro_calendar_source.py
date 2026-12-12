"""华尔街见闻公开日历，逐日核验北京时间窗口；不读取登录凭据。"""
from __future__ import annotations

from collections import Counter
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import requests

SOURCE = "wallstreetcn:macrodatas"
SOURCE_URL = "https://wallstreetcn.com/calendar"
API_URL = "https://api-one-wscn.awtmt.com/apiv1/finance/macrodatas"
TZ = ZoneInfo("Asia/Shanghai")


def fetch_calendar_range(from_date: str, to_date: str, *, session=None) -> dict:
    """成功请求的自然日单列收据；异常日不充当空日，也不丢成功日。"""
    start, end = date.fromisoformat(from_date), date.fromisoformat(to_date)
    if not 0 <= (end - start).days < 31:
        raise ValueError("日历范围须为 1 至 31 个自然日")
    owned = session is None
    session = session or requests.Session()
    captured = datetime.now(TZ).isoformat(timespec="seconds")
    events, covered, errors = [], [], []
    try:
        for offset in range((end - start).days + 1):
            day = start + timedelta(days=offset)
            left = int(datetime.combine(day, time(), TZ).timestamp())
            right = left + 86400
            failure = ""
            for attempt in range(1, 3):
                try:
                    response = session.get(API_URL, params={"start": left, "end": right}, timeout=15)
                    response.raise_for_status()
                    body = response.json()
                    if body.get("code") != 20000 or not isinstance(body.get("data"), dict):
                        raise ValueError("来源响应状态或结构无效")
                    payload = body["data"]
                    items = payload.get("items")
                    if not isinstance(items, list) or payload.get("next_cursor") or payload.get("has_more"):
                        raise ValueError("来源条目缺失或存在未取完分页")
                    if payload.get("total") is not None and int(payload["total"]) != len(items):
                        raise ValueError("来源总数不匹配")
                    rows, identities = [], set()
                    for item in items:
                        stamp = int(item["public_date"])
                        # 上游 end 可能包含次日零点；仅接受这个已知边界重叠。
                        if stamp == right:
                            continue
                        if not left <= stamp < right:
                            raise ValueError("来源返回窗口外日期")
                        identity = str(item["id"])
                        title = str(item.get("title") or "").strip()
                        if not identity or not title or identity in identities:
                            raise ValueError("来源事件缺字段或重复")
                        identities.add(identity)
                        dt = datetime.fromtimestamp(stamp, TZ)
                        importance = int(item.get("importance", 0))
                        rows.append({
                            "date": day.isoformat(), "time": dt.strftime("%H:%M"),
                            "event": title, "region": str(item.get("country") or ""),
                            "importance": "高" if importance >= 3 else "中" if importance == 2 else "低",
                            "category": "宏观数据" if item.get("calendar_type") == "FD" else "财经事件",
                            "expected": str(item.get("forecast") or ""),
                            "prior": str(item.get("previous") or ""),
                            "actual": str(item.get("actual") or ""),
                            "source": SOURCE, "source_url": item.get("uri") or SOURCE_URL,
                            "source_id": identity, "fetched_at": captured,
                        })
                    # calendar_events 的标准身份为(date,event)。同名但不同时的
                    # 两次讲话必须各留一条，不能让 YAML/SQLite 后一条覆盖前一条。
                    names = Counter(row["event"] for row in rows)
                    slots = Counter((row["event"], row["time"]) for row in rows)
                    named = set()
                    for row in sorted(rows, key=lambda r: (r["time"], r["source_id"])):
                        original = row["event"]
                        if names[original] > 1 and original in named:
                            suffix = row["time"]
                            if slots[(row["event"], row["time"])] > 1:
                                suffix += "; " + row["source_id"]
                            row["event"] += f"（{suffix}）"
                        named.add(original)
                    events.extend(rows)
                    covered.append(day.isoformat())
                    failure = ""
                    break
                except (requests.RequestException, ValueError, TypeError, KeyError) as exc:
                    failure = f"{day.isoformat()}: {type(exc).__name__}: {exc} (attempts={attempt})"
            if failure:
                errors.append(failure)
    finally:
        if owned:
            session.close()
    return {"events": events, "receipt": {
        "status": "complete" if not errors else "partial" if covered else "source_failed",
        "from_date": from_date, "to_date": to_date, "covered_dates": covered,
        "fetched_at": captured, "source": SOURCE, "source_url": SOURCE_URL,
        "errors": errors,
        "scope": "华尔街见闻当前已发布宏观数据与财经事件日程；不保证覆盖全部行业展会",
    }}
