"""仅核对开盘前可验证的人工确认版本。"""
import json
import re
from .sources import SOURCE_ERRORS, before, stamp


def plans(conn, day):
    """confirm 新建 plan，updated_at 晚于截止点时无版本链，拒绝倒推确认内容。"""
    records = []
    for raw in conn.execute(
        "SELECT plan_id,status,confirmed_by,created_at,updated_at,watch_items_json "
        "FROM trade_plans WHERE trade_date=? ORDER BY created_at", (day,)
    ):
        p = dict(raw)
        record = dict(id=p["plan_id"], status=p["status"], eligible=False, items=[], reason="无人工确认")
        try:
            created, changed = stamp(p["created_at"]), stamp(p["updated_at"])
            record["created"] = created.isoformat()
            if p["status"] in ("confirmed", "reviewed") and (p.get("confirmed_by") or "").strip():
                if created >= before(day):
                    record["reason"] = "确认晚于开盘前截止"
                elif changed >= before(day) or changed < created:
                    record["reason"] = "后续修改，缺原版本"
                else:
                    items = json.loads(p["watch_items_json"])
                    if not isinstance(items, list):
                        raise ValueError
                    for x in items:
                        if not isinstance(x, dict):
                            raise ValueError
                        if any(x.get(k) is not None and not isinstance(x[k], str)
                               for k in ("subject_name", "subject_code", "subject_type")):
                            raise ValueError
                        if any(not isinstance(x.get(k, []), list)
                               for k in ("trigger_conditions", "invalidations", "fact_checks", "judgement_checks")):
                            raise ValueError
                        stock = x.get("subject_type", "stock") == "stock"
                        code = re.fullmatch(r"(\d{6})(?:\.(?:SH|SZ|BJ))?", str(x.get("subject_code") or ""))
                        triggers = x.get("trigger_conditions") or []
                        invalid = x.get("invalidations") or []
                        if any(not isinstance(v, str) for v in triggers + invalid):
                            raise ValueError
                        record["items"].append(dict(
                            code=code.group(1) if stock and code else None,
                            name=str(x.get("subject_name") or x.get("subject_code") or "未指明对象"),
                            trigger="、".join(triggers)[:150], invalid="、".join(invalid)[:150],
                            checks=len(x.get("fact_checks") or []),
                            subjective=bool(x.get("judgement_checks"))))
                    record.update(eligible=True, reason="确认版本可验")
        except SOURCE_ERRORS:
            record.update(eligible=False, items=[], reason="时间或执行清单不完整")
        records.append(record)
    return records


def summary(conn, day):
    """不导出计划标识、确认人和未确认内容。"""
    try:
        rows = plans(conn, day)
    except SOURCE_ERRORS:
        return dict(day=day, status="source_failed", eligible=None, excluded=None, items=[])
    valid = [row for row in rows if row["eligible"]]
    return dict(day=day, status="complete" if len(valid) == len(rows) else "partial",
                eligible=len(valid), excluded=len(rows)-len(valid),
                items=[item for row in valid for item in row["items"]])
