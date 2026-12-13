#!/usr/bin/env python3
"""补采官方 C-Swap 历史原文；只写报告证据，不改日归档、业务库或推送。"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
from datetime import date, datetime
from pathlib import Path
from uuid import uuid4
from zoneinfo import ZoneInfo

URL = "https://www.chinamoney.com.cn/ags/ms/cm-u-bk-fx/FxCSwapHisory"
ALLOWED_URLS = frozenset({
    URL,
    "https://www.chinamoney.org.cn/ags/ms/cm-u-bk-fx/FxCSwapHisory",
})
DEFAULT_ROOT = Path(__file__).resolve().parents[2] / "data/reports/fx-history"


def parameters(day: str) -> dict:
    if date.fromisoformat(day).isoformat() != day:
        raise ValueError("非法来源日期")
    return dict(startDate=day, endDate=day, curveType="USD.CNY", time="16:30",
                page=1, pagesize=50)


def parse_response(raw: bytes, day: str) -> dict:
    """只接受完整单日响应，逐字段验证而不是从查询参数推断日期。"""
    parameters(day)
    payload = json.loads(raw)
    if not isinstance(payload, dict):
        raise ValueError("历史响应不是对象")
    head, meta, rows = payload.get("head"), payload.get("data"), payload.get("records")
    if not isinstance(head, dict) or not isinstance(meta, dict) or not isinstance(rows, list):
        raise ValueError("历史响应结构缺失")
    if (str(head.get("rep_code")) != "200" or meta.get("message") != ""
            or meta.get("startDate") != day or meta.get("endDate") != day
            or meta.get("curveType") != "USD.CNY" or meta.get("page") != 1
            or meta.get("count") != 1 or meta.get("total") != len(rows) or not rows):
        raise ValueError("来源失败、错日或分页未完整")
    tenors = set()
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("非法记录")
        tenor = row.get("tenor")
        if (not isinstance(tenor, str) or not tenor or tenor in tenors
                or row.get("curveType") != "USD.CNY" or row.get("time") != "16:30"
                or row.get("curveTime") != day + " 16:30:00"):
            raise ValueError("记录身份/定盘时间冲突或期限重复")
        tenors.add(tenor)
    selected = [r for r in rows if r["tenor"] == "1Y"]
    if len(selected) != 1:
        raise ValueError("缺少唯一1Y记录")
    row = selected[0]
    for key, display in (("swapPnt", "swapPntStr"), ("swapAllPrc", "swapAllPrcStr")):
        if isinstance(row.get(key), bool):
            raise ValueError("非法价格")
        number = float(row[key])
        if not math.isfinite(number) or not math.isclose(number, float(row[display]), abs_tol=1e-8):
            raise ValueError("价格缺失或展示值冲突")
    forward, swap = float(row["swapAllPrc"]), float(row["swapPnt"])
    if not 5 < forward < 9 or abs(swap) > 10000 or row.get("dataSource") not in {"报价数据", "交易数据"}:
        raise ValueError("价格越界或来源未知")
    return dict(forward_rate=forward, swap_point_pips=swap, quote_source=row["dataSource"])


def load_recoveries(root: Path, report_date: str) -> dict[str, dict]:
    """只读已校验原文；同日冲突拒用，不由最新抓取覆盖历史。"""
    found, conflicts = {}, set()
    for path in sorted(Path(root).glob("*/receipt.json")):
        try:
            receipt = json.loads(path.read_text(encoding="utf-8"))
            day = receipt["source_date"]
            if day > report_date:
                continue
            if (receipt.get("schema_version") != 1 or receipt.get("source_url") not in ALLOWED_URLS
                    or receipt.get("http_status") != 200 or not str(receipt.get("input_by", "")).strip()
                    or receipt.get("params") != parameters(day)):
                continue
            fetched = datetime.fromisoformat(receipt["fetched_at"])
            if fetched.tzinfo is None or fetched.astimezone(ZoneInfo("Asia/Shanghai")).replace(tzinfo=None) < datetime.fromisoformat(day + "T16:30:00"):
                continue
            raw = (path.parent / "response.json").read_bytes()
            if hashlib.sha256(raw).hexdigest() != receipt.get("sha256"):
                continue
            values = parse_response(raw, day)
            if day in found and values != found[day]["values"]:
                conflicts.add(day)
            found.setdefault(day, dict(values=values, fetched_at=receipt["fetched_at"]))
        except (OSError, ValueError, KeyError, TypeError, AttributeError, OverflowError):
            continue
    return {day: {**item["values"], "recovered_at": item["fetched_at"]}
            for day, item in found.items() if day not in conflicts}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--date", action="append", required=True, help="可重复，按单日请求官方历史")
    parser.add_argument("--input-by", required=True)
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_ROOT)
    args = parser.parse_args(argv)
    if not args.input_by.strip():
        parser.error("--input-by 不得为空")
    days = sorted(set(args.date))
    for day in days:
        try:
            parameters(day)
        except ValueError:
            parser.error("--date 必须为有效的 YYYY-MM-DD 日期")
        if day > datetime.now(ZoneInfo("Asia/Shanghai")).date().isoformat():
            parser.error("不能补采未来日期")
    import requests
    failed = False
    for day in days:
        try:
            response = requests.post(URL, params=parameters(day), timeout=20)
            response.raise_for_status()
            values = parse_response(response.content, day)
            fetched = datetime.now(ZoneInfo("Asia/Shanghai"))
            receipt = dict(schema_version=1, source_url=URL, source_date=day,
                           fetched_at=fetched.isoformat(), params=parameters(day),
                           http_status=response.status_code, input_by=args.input_by,
                           sha256=hashlib.sha256(response.content).hexdigest())
            target = args.output_dir / (day + "-" + uuid4().hex)
            target.mkdir(parents=True)
            (target / "response.json").write_bytes(response.content)
            # Receipt is the commit marker; incomplete writes never become usable.
            temp = target / "receipt.tmp"
            temp.write_text(json.dumps(receipt, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")
            temp.replace(target / "receipt.json")
            print(day, "complete", values, str(target))
        except (requests.RequestException, OSError, ValueError, KeyError, TypeError) as exc:
            failed = True
            print(day, "source_failed", str(exc))
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
