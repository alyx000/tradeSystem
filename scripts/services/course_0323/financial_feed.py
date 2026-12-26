"""读已有版本库。正式盘后仅补查当前披露季，保留当日本地证据，不回写月线任务。"""

import json
from datetime import UTC, date, datetime

from services.course_model_scanner import _canonical_json_sha256
from services.monthly_pattern import repository
from utils.network_env import without_standard_http_proxy
from utils.realtime_quote import SHANGHAI_TZ, shanghai_now

from . import long_rules as r
from . import sources


def _field(item, code, period, ann, key):
    try:
        if (
            item["status"] != "ok"
            or item["ts_code"] != code
            or date.fromisoformat(item["end_date"]).isoformat() != period
            or key == "n_income_attr_p"
            and float(item["report_type"]) not in (1, 4)
        ):
            return None
        dates = [date.fromisoformat(item[k]).isoformat() for k in ("ann_date", "f_ann_date") if item.get(k)]
        if not dates or not period <= min(dates) <= max(dates) <= ann:
            return None
        return r.finite(item[key])
    except sources.BAD_SOURCE:
        return None


def _extract(row, code, visible, observed_at):
    period, ann = row["report_period"], row["financial_ann_date"]
    if not period <= ann <= visible or date.fromisoformat(ann).isoformat() != ann:
        raise ValueError("财报公告日不一致")
    return {
        "ann": ann,
        "visible": visible,
        "observed_at": observed_at,
        "sha256": repository._financial_payload_hash(row),
        "profit": _field(row["income"], code, period, ann, "n_income_attr_p"),
        "margin": _field(row["fina_indicator"], code, period, ann, "grossprofit_margin"),
    }


def local(conn, day, codes):
    """先按时间选定各报告期最新可见版本，再验签和读字段。坏版本不能回退。"""
    asof = min(shanghai_now(), datetime.fromisoformat(day + "T23:59:59.999999").replace(tzinfo=SHANGHAI_TZ))
    cutoff = asof.astimezone(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")
    sql = """SELECT stock_code, report_period, financial_ann_date, version_visible_date, version_observed_at,
                  snapshot_hash, fina_indicator_json, income_json, balancesheet_json
           FROM monthly_pattern_financial_snapshots
           WHERE financial_ann_date<=? AND version_visible_date<=? AND version_observed_at<=?
             AND report_period<? AND report_period>=?
           ORDER BY stock_code,report_period,version_visible_date DESC,version_observed_at DESC,financial_ann_date DESC"""
    lookup = {c[:6]: c for c in codes}
    if len(lookup) != len(codes):
        raise ValueError("证券代码冲突")
    periods = set(r.periods(day))
    output = {}
    invalid = 0
    latest = None
    seen = None
    for raw in conn.execute(sql, (day, day, cutoff, day, min(periods))):
        code = lookup.get(raw["stock_code"])
        period = raw["report_period"]
        if not code or period not in periods:
            continue
        ann, visible, at = raw["financial_ann_date"], raw["version_visible_date"], raw["version_observed_at"]
        key = (code, period, visible, at, ann)
        stock = output.setdefault(code, {})
        if period in stock and key != seen:
            continue
        try:
            if key == seen or not at.endswith("Z") or date.fromisoformat(visible).isoformat() != visible:
                raise ValueError("版本时间重复或无法核实")
            when = datetime.fromisoformat(at).astimezone(SHANGHAI_TZ)
            if when > asof or when.date().isoformat() < ann:
                raise ValueError("版本观察时间异常")
            row = {k: json.loads(raw[k + "_json"]) for k in ("fina_indicator", "balancesheet", "income")}
            row.update(report_period=period, financial_ann_date=ann)
            item = _extract(row, code, visible, at)
            if item["sha256"] != raw["snapshot_hash"]:
                raise ValueError("财报内容摘要冲突")
            latest = max(latest or at, at)
        except sources.BAD_SOURCE:
            item = {"profit": None, "margin": None, "invalid": True}
            invalid += 1
        seen = key
        stock[period] = item
    return output, {
        "source": "monthly_pattern_financial_snapshots",
        "latest_observed_at": latest,
        "codes": len(output),
        "invalid": invalid,
        "sha256": _canonical_json_sha256(output),
    }


def refresh(day, codes, provider_factory):
    """查询最近到期季及之后已结束的报告期。任何日期都不得把修订版前移。"""
    if shanghai_now().date().isoformat() != day:
        raise ValueError("当日财报只允许当日取")
    periods = r.refresh_periods(day)
    meta = {"date": day, "source": "tushare:financial_vip", "periods": periods}
    try:
        with without_standard_http_proxy():
            result = provider_factory().get_financial_snapshots(day, periods)
        now = shanghai_now()
        if (
            not result.success
            or result.source != meta["source"]
            or not isinstance(result.data, list)
            or not result.data
            or now.date().isoformat() != day
        ):
            raise ValueError("当日财报不可核")
        observed = now.isoformat()
        rows = {}
        seen = set()
        for item in result.data:
            c, p = item["ts_code"], item["report_period"]
            if p not in periods or (c, p) in seen:
                raise ValueError("报告期或证券重复")
            seen.add((c, p))
            if c in codes:
                rows.setdefault(c, {})[p] = _extract(item, c, day, observed)
        covered = sum((x.get(periods[-1]) or {}).get("profit") is not None for x in rows.values())
        if not covered:
            raise ValueError("到期季无可核归母")
        return {
            **meta,
            "captured_at": observed,
            "status": "complete" if covered == len(codes) else "partial",
            "usable": covered >= len(codes) * 0.90,
            "covered": covered,
            "universe": len(codes),
            "by_period": {p: sum(p in stock for stock in rows.values()) for p in periods},
            "sha256": _canonical_json_sha256(rows),
            "rows": rows,
        }
    except Exception as exc:  # noqa: BLE001 - 绝不记录上游原始异常、URL 或凭据。
        return {**meta, "status": "source_failed", "error_type": type(exc).__name__}


def _version(row):
    return {k: row[k] for k in ("ann", "visible", "observed_at", "sha256") if k in row}


def _caught_up(stored, earlier):
    """行情库已追平旧期间的实采版本，或已取得更晚的公开/修订版本。"""
    if not stored or not stored.get("ann") or stored["ann"] < earlier.get("ann", ""):
        return False
    if stored.get("sha256") == earlier.get("sha256") or stored["ann"] > earlier.get("ann", ""):
        return True
    return (
        bool(earlier.get("observed_at"))
        and stored["visible"] >= earlier.get("visible", "")
        and datetime.fromisoformat(stored["observed_at"]) > datetime.fromisoformat(earlier["observed_at"])
    )


def link(snap, data, previous, day, *, codes):
    """仅继承版本身份，绝不借上一日利润填空。整批正常也须检查逐股漏采和公告倒退。"""
    if not snap:
        return
    last = previous or {}
    rows = snap.get("rows", {})
    required = snap.get("periods") or r.refresh_periods(day)
    pending, inactive = {}, {}
    active = set(codes)
    retained = set(r.periods(day))
    previous_codes = (
        last.get("rows", {}).keys() | last.get("unresolved", {}).keys() | last.get("inactive", {}).keys()
    )
    for code in active | previous_codes:
        today = rows.get(code, {})
        prior = {
            **last.get("inactive", {}).get(code, {}),
            **last.get("rows", {}).get(code, {}),
            **last.get("unresolved", {}).get(code, {}),
        }
        # 停牌或当天未入行情范围的证券不参与分母，暂存版本身份供恢复时核对。
        if code not in active:
            known_versions = {p: _version(item) for p, item in prior.items() if p in retained}
            if known_versions:
                inactive[code] = known_versions
            continue
        # 跨财报季后，已退出增量范围的累计基数也可能被用来拆单季。
        for p in (prior.keys() & retained) - set(required):
            if not _caught_up(data.get(code, {}).get(p), prior[p]):
                pending.setdefault(code, {})[p] = _version(prior[p])
        for p in required:
            item = today.get(p)
            # 新季尚未对这只股票可见，可以继续计算其最新已披露季。
            # 一旦可见，不能因下一批漏采再退回上期。
            known = [x for x in (prior.get(p), data.get(code, {}).get(p)) if x is not None]
            if not known and p != required[-1] and not item:
                continue
            ann = max((k.get("ann", "") for k in known), default="")
            if not item or item["ann"] < ann or item["profit"] is None:
                latest = max([*known, item or {}], key=lambda v: v.get("ann", ""))
                pending.setdefault(code, {})[p] = _version(latest)
                continue
            for old in known:
                if old.get("sha256") == item["sha256"] and old.get("ann") == item["ann"]:
                    item["visible"] = min(item["visible"], old["visible"])
    snap["unresolved"] = pending
    snap["inactive"] = inactive
    if rows:
        snap["sha256"] = _canonical_json_sha256(rows)
    if pending and snap["status"] == "complete":
        snap["status"] = "partial"


def overlay(data, snap, day):
    """当日原采与历史按同样的规则合并，不允许隔日借用补丁或退回更旧公告。"""
    if not snap or snap["status"] == "source_failed":
        return
    if (
        snap["date"] != day
        or snap["source"] != "tushare:financial_vip"
        or snap["periods"] != r.refresh_periods(day)
        or _canonical_json_sha256(snap["rows"]) != snap["sha256"]
    ):
        raise ValueError("财报采集日期或内容不符")
    for code, items in snap["rows"].items():
        current = data.setdefault(code, {})
        for period, row in items.items():
            when = datetime.fromisoformat(row["observed_at"])
            if (
                period not in snap["periods"]
                or not period <= row["ann"] <= row["visible"] <= day
                or not when.tzinfo
                or when.astimezone(SHANGHAI_TZ).date().isoformat() != day
            ):
                raise ValueError("财报时点冲突")
            old = current.get(period)
            if old and old.get("ann", "") > row["ann"]:
                current[period] = {"profit": None, "margin": None, "invalid": True}
            else:
                current[period] = row
    for code, periods in snap.get("unresolved", {}).items():
        for period in periods:
            data.setdefault(code, {})[period] = {"profit": None, "margin": None, "invalid": True}
