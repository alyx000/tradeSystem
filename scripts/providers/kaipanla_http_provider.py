#!/usr/bin/env python3
"""开盘啦（longhuvip.com）只读 HTTP 直连数据提供者。

仅用于免鉴权公开行情/量能/情绪接口的只读拉取（不登录、不写库、不触发推送）：
- MarketCapacity：市场实时/历史分时量能与服务端直出预测量能（ycln / yclnstr）
  - 实时域：https://apphwhq.longhuvip.com/w1/api/index.php (c=HomeDingPan)
  - 历史域：https://apphis.longhuvip.com/w1/api/index.php (c=HisHomeDingPan, Date=YYYYMMDD)
- ChangeStatistics：情绪综合强度、涨停/跌停家数、连板高度（历史域用 Day=YYYY-MM-DD）
- DailyLimitIndex：连板天梯计数 [1板, 2板, 3板, 4板, 5板+]（盘中免反爬直返）
- DailyLimitPerformance2：破板（炸板）个股明细（PidType=2）

上游已知硬约束：
1. 历史域查当日恒返回 errcode=1020（未发布，非源故障），调用方须按目标日自动路由实时/历史域。
2. 日期参数两族不统一：MarketCapacity 用 Date=YYYYMMDD，ChangeStatistics / DailyLimitIndex 用 Day=YYYY-MM-DD。
3. 必须使用 App 风格 User-Agent 且显式绕过系统代理（空 ProxyHandler），防止返回空载荷或代理超时。
4. 任何网络/解析/业务错码均 fail-closed 返回 ok=False，严禁补零或伪造预测值。
"""
from __future__ import annotations

import json
import re
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

SHANGHAI_TZ = ZoneInfo("Asia/Shanghai")

RT_ENDPOINT = "https://apphwhq.longhuvip.com/w1/api/index.php"
HIS_ENDPOINT = "https://apphis.longhuvip.com/w1/api/index.php"

APP_USER_AGENT = "lhb/5.23.0 (com.kaipanla.www; build:0; iOS 17.5.0) Alamofire/5.9.1"

MARKET_TYPE_LABELS: dict[int, str] = {
    0: "沪深两市",
    1: "上证",
    2: "创业板",
    3: "北证",
    4: "沪深京",
    5: "科创板",
}

_PRED_STR_RE = re.compile(
    r"^(?P<pred_yi>-?\d+(?:\.\d+)?)亿\("
    r"(?P<pct>-?\d+(?:\.\d+)?)%,"
    r"(?P<dir>增量|缩量|持平)"
    r"(?P<delta_yi>\d+(?:\.\d+)?)?亿?\)$"
)


def wan_to_yi(raw: Any) -> float | None:
    """万元 -> 亿元（保留 2 位小数）；非法或空值返回 None，不补零。"""
    if raw is None or raw == "":
        return None
    try:
        return round(float(raw) / 10000.0, 2)
    except (TypeError, ValueError):
        return None


def parse_yi_str(raw: Any) -> float | None:
    """解析 '13397亿' / '14340.5亿' -> 浮点亿元。"""
    if raw is None:
        return None
    s = str(raw).strip().replace("亿", "").replace(",", "")
    if not s:
        return None
    try:
        return round(float(s), 2)
    except ValueError:
        return None


def parse_yclnstr(raw: Any) -> dict[str, Any]:
    """解析开盘啦服务端预测量能文案，如 '13397亿(-1.48%,缩量201亿)'。"""
    text = str(raw or "").strip()
    m = _PRED_STR_RE.match(text)
    if not m:
        return {
            "raw": text,
            "predicted_yi": parse_yi_str(text.split("(")[0]) if "亿" in text else None,
            "predicted_pct": None,
            "predicted_delta_yi": None,
            "direction": None,
        }
    pred_yi = round(float(m.group("pred_yi")), 2)
    pct = round(float(m.group("pct")), 2)
    direction = m.group("dir")
    delta_raw = m.group("delta_yi")
    delta_yi: float | None = None
    if delta_raw is not None:
        val = round(float(delta_raw), 2)
        delta_yi = -val if direction == "缩量" else val
    return {
        "raw": text,
        "predicted_yi": pred_yi,
        "predicted_pct": pct,
        "predicted_delta_yi": delta_yi,
        "direction": direction,
    }


def _normalize_date(date_str: str | None) -> tuple[str, str]:
    """返回 (YYYY-MM-DD, YYYYMMDD)；为空时取当前上海日期。"""
    if not date_str:
        now = datetime.now(SHANGHAI_TZ)
        return now.strftime("%Y-%m-%d"), now.strftime("%Y%m%d")
    clean = date_str.strip().replace("-", "")
    if len(clean) != 8 or not clean.isdigit():
        raise ValueError(f"非法日期格式: {date_str!r}，期望 YYYY-MM-DD 或 YYYYMMDD")
    return f"{clean[:4]}-{clean[4:6]}-{clean[6:8]}", clean


def _is_historical_date(date_iso: str, today_iso: str | None = None) -> bool:
    ref = today_iso or datetime.now(SHANGHAI_TZ).strftime("%Y-%m-%d")
    return date_iso < ref


class KaipanlaHttpProvider:
    """开盘啦免鉴权 HTTP 直连客户端（只读，显式直连绕过代理）。"""

    def __init__(self, timeout: float = 10.0, direct_only: bool = True) -> None:
        self.timeout = timeout
        self._opener = (
            urllib.request.build_opener(urllib.request.ProxyHandler({}))
            if direct_only
            else urllib.request.build_opener()
        )

    def _request_json(self, endpoint: str, params: dict[str, Any]) -> dict[str, Any]:
        full_params = {
            "apiv": "w38",
            "PhoneOSNew": "2",
            "VerSion": "5.23.0.0",
            **params,
        }
        url = f"{endpoint}?{urllib.parse.urlencode(full_params)}"
        req = urllib.request.Request(
            url,
            headers={
                "User-Agent": APP_USER_AGENT,
                "Accept": "*/*",
            },
        )
        with self._opener.open(req, timeout=self.timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
        payload = json.loads(raw)
        if not isinstance(payload, dict):
            raise ValueError(f"开盘啦返回非 JSON 对象: {type(payload).__name__}")
        errcode = str(payload.get("errcode", ""))
        if errcode != "0":
            errmsg = payload.get("errmsg") or f"errcode={errcode}"
            raise RuntimeError(f"开盘啦接口返回错误 ({errcode}): {errmsg}")
        return payload

    def fetch_market_capacity(
        self,
        date: str | None = None,
        market_type: int = 0,
        at_time: str | None = None,
        today_iso: str | None = None,
    ) -> dict[str, Any]:
        """获取市场实际量能与服务端预测量能。

        Args:
            date: 目标交易日（YYYY-MM-DD / YYYYMMDD），None 表示当日实时。
            market_type: 0=沪深两市, 1=上证, 2=创业板, 3=北证, 4=沪深京, 5=科创板。
            at_time: 可选精确时刻切片（如 '11:30'），从分时 trends 抽取该时刻实测与当刻预测量能。
            today_iso: 可选当前日期锚（便于单测确定实时/历史路由）。
        """
        date_iso, date_ymd = _normalize_date(date)
        is_hist = _is_historical_date(date_iso, today_iso=today_iso)
        endpoint = HIS_ENDPOINT if is_hist else RT_ENDPOINT
        params: dict[str, Any] = {
            "a": "MarketCapacity",
            "c": "HisHomeDingPan" if is_hist else "HomeDingPan",
            "Type": str(market_type),
        }
        if is_hist:
            params["Date"] = date_ymd

        try:
            payload = self._request_json(endpoint, params)
        except Exception as exc:
            return {
                "ok": False,
                "source": "kaipanla_http",
                "mode": "historical" if is_hist else "realtime",
                "date": date_iso,
                "market_type": market_type,
                "market_label": MARKET_TYPE_LABELS.get(market_type, f"Type={market_type}"),
                "error": str(exc),
                "data": None,
            }

        info = payload.get("info")
        if not isinstance(info, dict):
            return {
                "ok": False,
                "source": "kaipanla_http",
                "mode": "historical" if is_hist else "realtime",
                "date": date_iso,
                "market_type": market_type,
                "market_label": MARKET_TYPE_LABELS.get(market_type, f"Type={market_type}"),
                "error": "响应缺少 info 字段",
                "data": None,
            }

        resp_date_raw = str(info.get("date") or "").strip()
        resp_date_iso = (
            f"{resp_date_raw[:4]}-{resp_date_raw[4:6]}-{resp_date_raw[6:8]}"
            if len(resp_date_raw) == 8 and resp_date_raw.isdigit()
            else resp_date_raw
        )

        # 如果请求了实时接口但上游返回的是非目标日（例如休市日/盘前尚未切换），显式标记不匹配
        if date and resp_date_iso and resp_date_iso != date_iso:
            return {
                "ok": False,
                "source": "kaipanla_http",
                "mode": "historical" if is_hist else "realtime",
                "date": date_iso,
                "response_date": resp_date_iso,
                "market_type": market_type,
                "market_label": MARKET_TYPE_LABELS.get(market_type, f"Type={market_type}"),
                "error": f"日期不匹配: 请求 {date_iso}，上游返回 {resp_date_iso}",
                "data": None,
            }

        trends = info.get("trends") if isinstance(info.get("trends"), list) else []
        parsed_pred = parse_yclnstr(info.get("yclnstr"))

        data: dict[str, Any] = {
            "date": resp_date_iso or date_iso,
            "market_type": market_type,
            "market_label": MARKET_TYPE_LABELS.get(market_type, f"Type={market_type}"),
            "actual_yi": wan_to_yi(info.get("last")),
            "prev_same_time_yi": wan_to_yi(info.get("s_zrcs")),
            "prev_full_day_yi": wan_to_yi(info.get("s_zrtj")),
            "prev_3d_ref_yi": wan_to_yi(info.get("s3_zrtj")),
            "predicted_yi": parse_yi_str(info.get("ycln")) or parsed_pred["predicted_yi"],
            "predicted_str": str(info.get("yclnstr") or "").strip(),
            "predicted_pct": parsed_pred["predicted_pct"],
            "predicted_delta_yi": parsed_pred["predicted_delta_yi"],
            "predicted_direction": parsed_pred["direction"],
            "trends_count": len(trends),
            "as_of_time": None,
        }

        # 解析指定时刻（如 11:30）或最新非空分时点
        target_pt = None
        if at_time:
            for pt in trends:
                if isinstance(pt, list) and pt and str(pt[0]) == at_time:
                    target_pt = pt
                    break
            if target_pt is None:
                return {
                    "ok": False,
                    "source": "kaipanla_http",
                    "mode": "historical" if is_hist else "realtime",
                    "date": date_iso,
                    "market_type": market_type,
                    "market_label": MARKET_TYPE_LABELS.get(market_type, f"Type={market_type}"),
                    "error": f"分时序列 trends 中未找到指定时刻 {at_time}（当前点数={len(trends)}）",
                    "data": None,
                }
        elif trends:
            for pt in reversed(trends):
                if isinstance(pt, list) and len(pt) >= 6 and pt[1] not in ("", None, "0"):
                    target_pt = pt
                    break

        if target_pt is not None and len(target_pt) >= 6:
            pt_actual = wan_to_yi(target_pt[1])
            pt_prev_same = wan_to_yi(target_pt[2])
            pt_prev_3d = wan_to_yi(target_pt[3])
            pt_pred = parse_yclnstr(target_pt[5])
            delta_same_yi = (
                round(pt_actual - pt_prev_same, 2)
                if pt_actual is not None and pt_prev_same is not None
                else None
            )
            delta_same_pct = (
                round((pt_actual / pt_prev_same - 1.0) * 100.0, 2)
                if pt_actual is not None and pt_prev_same
                else None
            )
            data["as_of_time"] = str(target_pt[0])
            if at_time:
                data["actual_yi"] = pt_actual
                data["prev_same_time_yi"] = pt_prev_same
                data["prev_3d_ref_yi"] = pt_prev_3d
                data["predicted_yi"] = pt_pred["predicted_yi"]
                data["predicted_str"] = pt_pred["raw"]
                data["predicted_pct"] = pt_pred["predicted_pct"]
                data["predicted_delta_yi"] = pt_pred["predicted_delta_yi"]
                data["predicted_direction"] = pt_pred["direction"]
            data["delta_vs_prev_same_yi"] = delta_same_yi
            data["delta_vs_prev_same_pct"] = delta_same_pct

        return {
            "ok": True,
            "source": "kaipanla_http",
            "mode": "historical" if is_hist else "realtime",
            "date": data["date"],
            "market_type": market_type,
            "market_label": data["market_label"],
            "error": None,
            "data": data,
        }

    def fetch_sentiment_snapshot(
        self,
        date: str | None = None,
        today_iso: str | None = None,
    ) -> dict[str, Any]:
        """获取开盘啦情绪综合强度、涨跌停数、连板高度与连板天梯。"""
        date_iso, _ = _normalize_date(date)
        is_hist = _is_historical_date(date_iso, today_iso=today_iso)
        endpoint = HIS_ENDPOINT if is_hist else RT_ENDPOINT
        ctrl = "HisHomeDingPan" if is_hist else "HomeDingPan"

        cs_params: dict[str, Any] = {"a": "ChangeStatistics", "c": ctrl}
        dl_params: dict[str, Any] = {"a": "DailyLimitIndex", "c": ctrl}
        if is_hist:
            cs_params["Day"] = date_iso
            dl_params["Day"] = date_iso

        errors: list[str] = []
        stat_row: dict[str, Any] | None = None
        ladder: list[int] | None = None

        try:
            cs_payload = self._request_json(endpoint, cs_params)
            info_list = cs_payload.get("info")
            if isinstance(info_list, list) and info_list:
                # 历史域返回最近多日数组，按 Day 精确匹配目标日
                matched = [r for r in info_list if isinstance(r, dict) and str(r.get("Day")) == date_iso]
                if matched:
                    stat_row = matched[0]
                elif not is_hist and isinstance(info_list[0], dict):
                    stat_row = info_list[0]
                else:
                    errors.append(f"ChangeStatistics 未命中日期 {date_iso}")
            else:
                errors.append("ChangeStatistics 返回空 info")
        except Exception as exc:
            errors.append(f"ChangeStatistics 失败: {exc}")

        try:
            dl_payload = self._request_json(endpoint, dl_params)
            dl_info = dl_payload.get("info")
            if isinstance(dl_info, list) and dl_info:
                ladder = [int(x) for x in dl_info]
            else:
                errors.append("DailyLimitIndex 返回空 info")
        except Exception as exc:
            errors.append(f"DailyLimitIndex 失败: {exc}")

        if stat_row is None and ladder is None:
            return {
                "ok": False,
                "source": "kaipanla_http",
                "mode": "historical" if is_hist else "realtime",
                "date": date_iso,
                "error": "; ".join(errors),
                "data": None,
            }

        def _to_int(v: Any) -> int | None:
            try:
                return int(v)
            except (TypeError, ValueError):
                return None

        data = {
            "date": str(stat_row.get("Day")) if stat_row and stat_row.get("Day") else date_iso,
            "strength": _to_int(stat_row.get("strong")) if stat_row else None,
            "limit_up_count": _to_int(stat_row.get("ztjs")) if stat_row else None,
            "limit_down_count": _to_int(stat_row.get("df_num")) if stat_row else None,
            "highest_board": _to_int(stat_row.get("lbgd")) if stat_row else None,
            "ladder": ladder,
            "partial_errors": errors,
        }
        return {
            "ok": True,
            "source": "kaipanla_http",
            "mode": "historical" if is_hist else "realtime",
            "date": data["date"],
            "error": None,
            "data": data,
        }

    def fetch_broken_boards(
        self,
        date: str | None = None,
        limit: int = 50,
        today_iso: str | None = None,
    ) -> dict[str, Any]:
        """获取破板（炸板）个股明细列表（PidType=2）。"""
        date_iso, _ = _normalize_date(date)
        is_hist = _is_historical_date(date_iso, today_iso=today_iso)
        endpoint = HIS_ENDPOINT if is_hist else RT_ENDPOINT
        params: dict[str, Any] = {
            "a": "DailyLimitPerformance2",
            "c": "HisHomeDingPan" if is_hist else "HomeDingPan",
            "PidType": "2",
            "st": str(limit),
            "Index": "0",
        }
        if is_hist:
            params["Day"] = date_iso

        try:
            payload = self._request_json(endpoint, params)
            info = payload.get("info")
            rows_raw = info[0] if isinstance(info, list) and info and isinstance(info[0], list) else []
            items = []
            for row in rows_raw:
                if not isinstance(row, list) or len(row) < 7:
                    continue
                items.append({
                    "code": str(row[0]),
                    "name": str(row[1]),
                    "price": row[4],
                    "pct_chg": row[5],
                    "theme": str(row[6]),
                })
            return {
                "ok": True,
                "source": "kaipanla_http",
                "mode": "historical" if is_hist else "realtime",
                "date": date_iso,
                "error": None,
                "data": {"count": len(items), "items": items},
            }
        except Exception as exc:
            return {
                "ok": False,
                "source": "kaipanla_http",
                "mode": "historical" if is_hist else "realtime",
                "date": date_iso,
                "error": str(exc),
                "data": None,
            }
