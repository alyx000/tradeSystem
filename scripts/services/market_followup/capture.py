"""收盘后按来源独立取数。只重试缺项，完整证据按事实日复用。"""

import hashlib
import re
import shutil
from datetime import date, datetime, timedelta

from providers.eastmoney_provider import EastmoneyProvider
from providers.hithink_provider import HithinkProvider
from providers.sina_provider import SinaProvider
from providers.tencent_provider import TencentProvider
from services import chip_distribution as chips
from services import etf_option_sentiment as options
from services import institution_survey as survey
from services import stock_ticks as ticks

from .sources import daily, read, sample, seal, volume_rows


def validate_tick(p, day, code):
    if (
        p.get("trade_date") != day
        or p.get("ts_code") != code
        or p.get("complete") is not True
        or p.get("snapshot_static") is not True
        or p.get("complete_reason") != "verified_session_and_after_hours"
        or not p.get("ticks")
        or p.get("missing_seq")
        or p.get("tick_count") != len(p["ticks"])
        or not re.fullmatch(
            r"(15|1[6-9]|2[0-3])[0-5]\d[0-5]\d", str(p.get("snapshot_clock"))
        )
    ):
        raise ValueError("分笔未通过收盘对账或日期核验")


def validate_chain(p, day, code):
    months = p.get("months", [])
    if (
        p.get("spot_date") != day
        or p.get("underlying") != code
        or not re.fullmatch(
            r"(?:1[5-9]|2[0-3]):[0-5]\d:[0-5]\d", str(p.get("spot_time"))
        )
        or not str(p.get("latest_option_time")).startswith(day + " 15:")
        or len(months) != 2
        or months[0]["month"] >= months[1]["month"]
    ):
        raise ValueError("期权月份或收盘日期不符")
    for month in months:
        contracts = month["contracts"]
        if (
            not contracts
            or month["contract_count"] != len(contracts)
            or len({c["code"] for c in contracts}) != len(contracts)
            or any(c["month"] != month["month"] for c in contracts)
            or {c["option_type"] for c in contracts} != {"call", "put"}
            or any(not str(c["quote_time"]).startswith(day + " ") for c in contracts)
        ):
            raise ValueError("合约日期或看涨看跌覆盖不符")


def chain_complete(chain, item):
    return (
        item["term_spread_pp"] is not None
        and item["skew"]["skew_25d_pp"] is not None
        and item["near_pcr"]["volume_pcr"] is not None
        and item["near_pcr"]["oi_pcr"] is not None
        and all(
            {c["option_type"] for c in m["contracts"] if (c.get("iv") or 0) > 0}
            == {"call", "put"}
            for m in chain["months"]
        )
    )


def validate_hot(p, day):
    rows = p.get("items", [])
    if (
        p.get("date") != day
        or len(rows) != 30
        or {r["rank"] for r in rows} != set(range(1, 31))
        or len({r["thscode"] for r in rows}) != 30
        or not all(re.fullmatch(r"\d{6}\.(SH|SZ|BJ)", r["thscode"]) for r in rows)
        or not all(
            str(r.get("name") or "").strip() and type(r["rank"]) is int for r in rows
        )
    ):
        raise ValueError("热榜日期、排名或代码异常")


def fetch(provider, method, *args, **kwargs):
    provider.initialize()
    result = getattr(provider, method)(*args, **kwargs)
    if not result.success or not isinstance(result.data, dict):
        raise RuntimeError("来源请求失败")
    return result.data


def cached(path, load):
    """保留损坏或盘中旧版，再尝试取完整收盘版。取数失败时原路径不动。"""
    if not path.exists():
        return None
    try:
        return load()
    except (ValueError, RuntimeError, TypeError, KeyError, AttributeError, IndexError):
        for source in (path, path.with_suffix(".md")):
            if source.is_file():
                sha = hashlib.sha256(source.read_bytes()).hexdigest()
                target = source.parent / "revisions" / sha / source.name
                target.parent.mkdir(parents=True, exist_ok=True)
                if not target.exists():
                    shutil.copyfile(source, target)
        return None


def capture(root, day, previous, actor, *, history=()):
    folder = root / "market-followup" / day
    gaps, states = [], {}
    data = daily(root, day, gaps)
    pool, eligible = sample(data, previous, gaps)

    def attempt(key, task):
        try:
            states[key] = task()
        except (
            OSError,
            RuntimeError,
            ValueError,
            KeyError,
            TypeError,
            IndexError,
            AttributeError,
            ArithmeticError,
        ) as exc:
            # 凭据、HTTP 参数及账户明细不得进入日志。
            states[key] = "source_failed"
            gaps.append(f"{key} {type(exc).__name__}")
        print(key, states[key], flush=True)

    def hot(d):
        path = root / "market-followup" / d / "hot.json"

        def load():
            validate_hot(read(path, d), d)
            return True

        if cached(path, load):
            return "reused"
        res = fetch(HithinkProvider({}), "get_hot_stock_list_history", d)
        validate_hot(res, d)
        seal(
            path,
            dict(res, source="hithink:hot_stock_list_history", trade_date=d),
            actor,
        )
        return "saved"

    for d in dict.fromkeys((day, previous, *reversed(history[-5:]))):
        attempt("hot/" + d, lambda d=d: hot(d))

    items = []

    def chain(code):
        path = folder / f"{code}.chain.json"

        def load():
            chain_data = read(path, day)["chain"]
            validate_chain(chain_data, day, code)
            item = options.analyze_option_chain(chain_data)
            if not chain_complete(chain_data, item):
                raise ValueError("期权核心指标缺失")
            return item

        item = cached(path, load)
        if item is None:
            p = fetch(SinaProvider({}), "get_etf_option_chain", code, months=2)
            validate_chain(p, day, code)
            item = options.analyze_option_chain(p)
            complete = chain_complete(p, item)
            if complete or not path.exists():
                seal(path, {"trade_date": day, "source": "sina", "chain": p}, actor)
            if not complete:
                return "partial"
        items.append(item)
        return "ok"

    for code in options.DEFAULT_UNDERLYINGS:
        attempt("options/" + code, lambda code=code: chain(code))

    def snapshot():
        base = root / "etf-options"
        if (base / day / "snapshot.json").exists():
            saved = options.load_archived_option_snapshot(day, archive_root=base)[
                "report"
            ]
            return "reused" if saved["items"] == items else "partial"
        report = {
            "as_of_date": day,
            "generated_at": datetime.now().astimezone().isoformat(),
            "status": "ok",
            "items": items,
            "errors": [],
        }
        options.archive_option_snapshot(report, input_by=actor, archive_root=base)
        return "saved"

    if len(items) == len(options.DEFAULT_UNDERLYINGS) and all(
        i["term_spread_pp"] is not None for i in items
    ):
        attempt("snapshot", snapshot)

    def tick(code):
        base = root / "stock-ticks"

        def load():
            p = ticks.load_archived_stock_ticks(code, day, archive_root=base)["payload"]
            validate_tick(p, day, code)
            return True

        if cached(base / day / f"{code}.json", load):
            return "reused"
        p = fetch(TencentProvider({}), "get_stock_ticks", code, trade_date=day)
        validate_tick(p, day, code)
        ticks.archive_stock_ticks(
            p, ticks.summarize_ticks(p), input_by=actor, archive_root=base
        )
        return "saved"

    for code in pool:
        attempt("ticks/" + code, lambda code=code: tick(code))

    companies = []

    def surveys():
        from tools.institution_survey import _load_sw_l2_sector_map

        base = root / "institution-survey"
        if (base / day / "scan-7d.json").exists():
            report = survey.load_archived_survey_scan(day, archive_root=base)["report"]
            state = "reused"
        else:
            start = (date.fromisoformat(day) - timedelta(days=13)).isoformat()
            p = fetch(EastmoneyProvider({}), "get_institution_surveys", start, day)
            report = survey.analyze_institution_surveys(
                p["records"],
                end_date=day,
                sector_map=_load_sw_l2_sector_map(),
                truncated=bool(p.get("truncated")),
            )
            survey.archive_survey_scan(report, input_by=actor, archive_root=base)
            state = "saved"
        if (
            report["end_date"] != day
            or report["days"] != 7
            or report["include_briefings"]
        ):
            raise ValueError("调研日期或口径不符")
        companies.extend(
            r["ts_code"]
            for r in report["top_stocks"][:10]
            if re.fullmatch(r"\d{6}\.(SH|SZ|BJ)", r["ts_code"])
        )
        return (
            "partial"
            if report["truncated"] or report["overview"]["sector_unmapped_companies"]
            else state
        )

    attempt("survey", surveys)

    def income(code):
        import os

        from providers.tushare_provider import TushareProvider
        from services.trend_leader.research_evidence import (
            LOOKBACK_DAYS,
            income_summary,
        )

        from .crosscheck import profit

        path = folder / (code + ".income.json")

        def load():
            return profit(root, day, code)

        if cached(path, load):
            return "reused"
        provider = TushareProvider({"token": os.environ["TUSHARE_TOKEN"]})
        if not provider.initialize():
            raise RuntimeError("初始化失败")
        start = (date.fromisoformat(day) - timedelta(days=LOOKBACK_DAYS)).isoformat()
        result = provider.get_income_history(code, start, day)
        if not result.success or not result.data:
            raise RuntimeError("未取得合并报表")
        summary = income_summary(result.data, code[:6], day)
        if not path.exists() or summary["status"] == "complete":
            seal(
                path,
                {
                    "trade_date": day,
                    "code": code,
                    "summary": summary,
                    "source": "tushare:income",
                },
                actor,
            )
        return "saved" if summary["status"] == "complete" else "partial"

    for code in companies:
        attempt("income/" + code, lambda code=code: income(code))
    volume = {}
    try:
        rows = volume_rows(root, day)
        volume = {r["code"]: r["name"] for r in rows[:5]}
    except (OSError, KeyError, ValueError):
        gaps.append("堆量候选缺失")

    def cyq(code, as_of):
        import os

        from providers.tushare_provider import TushareProvider

        base = root / "market-followup/cyq-180"
        if (base / as_of / f"{code}.json").exists():
            item = chips.load_archived_stock_cyq(code, as_of, archive_root=base)["item"]
            if item["cyq"]["as_of_date"] != as_of or item["ts_code"] != code:
                raise ValueError("筹码日期或代码不符")
            return "reused"
        provider = TushareProvider({"token": os.environ["TUSHARE_TOKEN"]})
        if not provider.initialize():
            raise RuntimeError("初始化失败")
        item = chips.calculate_stock_cyq(
            provider, code, end_date=as_of, lookback_calendar_days=180
        )
        if item["cyq"]["as_of_date"] != as_of:
            raise ValueError("筹码日期错位")
        chips.archive_stock_cyq(item, input_by=actor, archive_root=base)
        return "saved"

    for code in volume:
        for as_of in dict.fromkeys((day, previous, *reversed(history[-2:]))):
            attempt(
                "cyq/" + as_of + "/" + code,
                lambda code=code, as_of=as_of: cyq(code, as_of),
            )
    status = "partial" if gaps or "partial" in states.values() else "complete"
    if not any(
        s in ("ok", "saved", "reused")
        and (
            k in ("hot/" + day, "survey", "snapshot")
            or k.startswith(("ticks/", "options/", "cyq/" + day + "/"))
        )
        for k, s in states.items()
    ):
        status = "source_failed"
    result = {
        "schema": "market-followup-v1",
        "trade_date": day,
        "previous": previous,
        "status": status,
        "sources": states,
        "gaps": gaps,
        "pool": pool,
        "eligible": eligible,
        "volume": volume,
    }
    seal(folder / "receipt.json", result, actor)
    return result
