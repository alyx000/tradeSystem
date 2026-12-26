"""断板实盘归档重放。只调用纯证据、验签及排名函数，不进入扫描、评估或发送入口。"""

from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import Path

from services.board_break import turnover
from services.board_break_intraday import (
    astra_duels,
    data,
    llm,
    opening_comparison,
    pk,
    pk_evidence,
    pk_sector,
    service,
    store,
)
from services.board_break_intraday.windows import OPEN_STAGES, WINDOWS

from ..data.calendar import local, stamp
from ..data.sources import INVALID
from ..registry import Playback, Signal

VERSION = "board-replay-2"
NAME = "board-break"


def _load(m, path):
    key = m.relative(path)
    d, h = store.load(path)
    rid = path.parent.name
    if (
        not re.fullmatch(r"\d{8}T\d{12}-[0-9a-f]{8}", rid)
        or json.loads(path.read_bytes())["run_id"] != rid
        or d["mode"] != "live"
        or d["stage"] not in WINDOWS
        or (d["date"], d["stage"]) != (path.parts[-4], path.parts[-3])
    ):
        raise ValueError("批次目录或清单身份不符")
    made = datetime.strptime(rid.split("-")[0], "%Y%m%dT%H%M%S%f").replace(
        tzinfo=data.TZ
    )
    m.track(key, h, made)
    return d, h, made


def _parent(m, root, d, cutoff):
    if d["stage"] not in OPEN_STAGES:
        return None
    day = d["previous_trade_day"]
    # 生产 latest 面向当前目录。历史回放仅在当日已产生的完整身份中按相同顺序找最后一份非跳过记录。
    candidates = root / "live" / day / "tail"
    for entry in sorted(candidates.glob("*"), reverse=True):
        if not entry.is_dir() or entry.name.startswith("."):
            continue
        path = entry / "manifest.json"
        original, sha, made = _load(m, path)
        if made.date().isoformat() > day or original["status"] == "skipped":
            continue
        break
    else:
        raise ValueError("严格前一开放日没有当时可核的尾盘批次")
    p, v = d["parent"], d["parent_validation"]
    if (
        made >= cutoff
        or original["status"] not in ("partial", "complete")
        or not original["candidate_coverage"]
        or original.get("unverified")
        or original["candidate_count"] != len(p["candidate_codes"])
        or original["rules_sha256"] != d["rules_sha256"]
        or original["rules"] != d["rules"]
        or original["previous_trade_day"] != m.shift(day, -1)
        or p.get("baseline_date", original["previous_trade_day"])
        != original["previous_trade_day"]
        or v["tail_rules_sha256"] != original["rules_sha256"]
        or v["review_rules_sha256"] != d["rules_sha256"]
        or v["status"] != "accepted"
        or any(
            x["sha256"] != sha or Path(x["manifest"]).resolve() != path.resolve()
            for x in (p, v)
        )
        or p["candidate_codes"] != [r["code"] for r in original["candidates"]]
        or p["candidate_codes"] != d["universe_codes"]
        or original["status"] != p["status"]
        or (
            p.get("selected_codes") is not None
            and p["selected_codes"] != original["selected_codes"]
        )
        or (d["status"] == "complete" and original["status"] != "complete")
    ):
        raise ValueError("开盘复核与上一开放日尾盘身份、规则或成员不符")
    # 尾盘本身无上级批次。即使在回测预热区，也重验其模型、全量对局和原始时点。
    _validate(m, root, original, made, turnover_parent=d["context"].get("turnover_policy") in turnover.LIMITS)
    return original


def _model(d, start, finish, parent):
    ev = d["evaluation"]
    if ev.get("status") != "complete":
        if d.get("selected_codes") or (d["status"] == "complete" and d["candidates"]):
            raise ValueError("正式观察缺完整归档判断")
        return {}
    payload = {
        k: d[k]
        for k in ("stage", "date", "mode", "cutoff", "rules", "context", "candidates")
    }
    if (
        not start <= stamp(ev["started_at"]) <= stamp(ev["finished_at"]) <= finish
        or d.get("model_input") != payload
        or data.digest(payload) != ev["evidence_sha256"]
        or data.digest(ev["response"]) != ev["response_sha256"]
    ):
        raise ValueError("AI 输入、响应哈希或完成时间不符")
    result = llm.validate(ev["response"], payload)
    assessments = {r["code"]: r["assessment"] for r in result["candidates"]}
    selected = turnover.selected_codes(dict(d, parent=parent), result)
    if selected != d.get("selected_codes"):
        raise ValueError("实际观察与归档判断或父名单不符")
    return assessments


def _ranks(m, d, evidence, *, turnover_parent=False):
    historical = d.get("pk") or {}
    if not historical:
        return {}, {}
    if historical["status"] != "complete":
        if historical.get("rows"):
            raise ValueError("未完成 PK 却有排名")
        return {}, {}
    saved = historical["evidence"]
    sector = saved.get("sector")
    checks = dict(evidence)
    if sector is not None:
        checks["sector"] = sector
        if sector.get("path"):
            path = Path(sector["path"])
            key = m.relative(path)
            compared = pk_sector.load_sector(
                evidence, root=m.base / "intraday-events", report_path=path
            )
            if (
                not compared.get("report_sha256")
                or any(compared.get(k) != v for k, v in sector.items())
                or stamp(sector["captured_at"]) > stamp(d["cutoff"])
            ):
                raise ValueError("原行业快照、时刻或重算数据不符")
            m.track(
                "sector:" + key,
                sector["report_sha256"],
                stamp(sector["captured_at"]),
                sector["valid"],
            )
        elif sector.get("by_code") or sector.get("status") != "unavailable":
            raise ValueError("有行业结论但无可核验的原始快照")
        # 原版无法解析的行业证据永远保留 unavailable，禁止用新版能力补回旧榜。
    if saved != checks or data.digest(saved) != historical["evidence_sha256"]:
        raise ValueError("PK 输入与归档候选不符")
    # 新换手批次的多股 PK 复用已归档的逐场裁决，不重问模型或改变旧档回放。
    expected = astra_duels.POLICIES.get(d.get("analysis_version"))
    # 首次交接允许核验旧版 Astra 尾盘，但不能给旧档补算换手。
    use_astra = d["context"].get("turnover_policy") in turnover.LIMITS or (turnover_parent and expected)
    if use_astra and len(checks["candidates"]) > 1:
        if not expected or historical["policy"] != expected:
            raise ValueError("换手批次与归档 PK 版本不一致")
        current = pk.verify_model(historical)
    else:
        current = pk.run(checks)
    if current["status"] != "complete" or any(
        historical[k] != current[k]
        for k in (
            "policy",
            "rules",
            "rules_sha256",
            "evidence_sha256",
            "rows",
            "matches",
            "total",
        )
    ):
        raise ValueError("逐场胜负、规则或名次未完整重现")
    return {r["code"]: r for r in historical["rows"]}, sector or {}


def _gate(stage, day, rule, price, limits, max_pct):
    if stage == "tail":
        return service.price_exclusion(price, limits, tail_max_pct=max_pct)
    if rule == "exclude_cutoff_limit_up_or_down":
        return service.price_exclusion(price, limits)
    # 源码 2a09919e 的开盘仅排除跌停。12-04 起生产档案另存开盘双向门槛。
    if rule is None and day < "2026-12-04" and stage == "open-review":
        return "旧版早盘跌停" if price <= limits["down_limit"] + 0.005 else None
    raise ValueError("未知早盘截止价规则")


def _validate(m, root, d, made, *, turnover_parent=False):
    day, stage = d["date"], d["stage"]
    cutoff, start, finish = [
        stamp(d[k]) for k in ("cutoff", "started_at", "finished_at")
    ]
    prior = m.shift(day, -1)
    if (
        day not in m.axis
        or not prior
        or prior != d["previous_trade_day"]
        or d["context"]["as_of"] != prior
        or any(k > prior for k in d["context"].get("open_days", []))
        or cutoff != local(day, WINDOWS[stage].cutoff)
        or not 0
        <= (start - cutoff).total_seconds()
        <= data.LIVE_COLLECTION_GRACE_SECONDS
        or not start <= finish <= made
        or made.date() != cutoff.date()
        or d["rules"] not in (service.RULES, service.RULES_V1)
        or data.digest(d["rules"]) != d["rules_sha256"]
    ):
        raise ValueError("开放日、基线、截止、归档时刻或扫描版本不符")
    codes = [
        r["code"] for key in ("candidates", "excluded", "unverified") for r in d[key]
    ]
    if len(codes) != len(set(codes)) or sorted(codes) != sorted(d["universe_codes"]):
        raise ValueError("全体候选覆盖不符")
    parent = _parent(m, root, d, cutoff)
    ev = pk_evidence.build_evidence(d)
    model = d["evaluation"]
    collected_by = (
        stamp(model["started_at"]) if model.get("status") == "complete" else finish
    )
    for r, verified in zip(d["candidates"], ev["candidates"], strict=True):
        limit = d["rules"]["tail_max_pct"] if stage == "tail" else None
        if (
            r["price"] != verified["close"]
            or _gate(
                stage, day, d.get("opening_price_rule"), r["price"], r["limits"], limit
            )
            or not start <= stamp(r["minute"]["requested_at"]) <= collected_by
        ):
            raise ValueError("原始分钟与候选截止价格、采集时间或排除规则不符")
    ai = _model(d, start, finish, parent)
    ranks, sector = _ranks(m, d, ev, turnover_parent=turnover_parent)
    mechanical = pk.run(ev)
    pure = (
        {row["code"]: row["rank"] for row in mechanical["rows"]}
        if mechanical["status"] == "complete"
        else {}
    )
    return cutoff, start, ai, ranks, sector, pure, mechanical["rules_sha256"]


def _preserve(book, d, batch, ref):
    """先记录三种角色与所有对局。任何后续验证失败均不能生成可选信号。"""
    for key, role in (
        ("candidates", "candidate"),
        ("excluded", "excluded"),
        ("unverified", "unverified"),
    ):
        for row in d.get(key, []):
            minute = row.get("minute") or {}
            record = {
                "batch": batch,
                "day": d["date"],
                "stage": d["stage"],
                "role": role,
                "code": row["code"],
                "name": row.get("name"),
                "price": row.get("price"),
                "reason": (row.get("reason") or "")[:200],
                "minute_source": minute.get("source"),
                "minute_count": len(minute.get("rows") or []),
                "minute_sha": minute.get("raw_sha256"),
                "evidence": ref + "#" + key + "/" + row["code"],
            }
            book.population.append(record)
    for match in (d.get("pk") or {}).get("matches", []):
        book.matches.append(
            {
                "batch": batch,
                **{
                    k: match.get(k)
                    for k in ("a", "b", "winner", "method", "decision", "id", "state")
                },
                "evidence": ref + "#pk/matches/" + str(match.get("id")),
            }
        )


def _register(m, d, batch, ref, made):
    for row in d.get("candidates", []) + d.get("excluded", []):
        block = row.get("minute") or {}
        if block.get("status") == "complete" and block.get("rows"):
            try:
                m.add_minutes(
                    d["date"], row["code"], block, made, ref, WINDOWS[d["stage"]].cutoff
                )
            except INVALID as exc:
                m.missing("minutes:" + batch + "/" + row["code"], exc)


def _delivery(m, root, d, h):
    path = root / "delivery" / (d["date"] + "-" + d["stage"] + "-result.json")
    if not path.is_file():
        return {"status": "missing"}
    try:
        receipt = m.read(path)
        if receipt["manifest_sha256"] != h:
            raise ValueError("发送回执属于其他批次")
        return {
            k: receipt.get(k)
            for k in (
                "at",
                "status",
                "report_status",
                "message_kind",
                "pages_total",
                "pages_attempted",
                "pages_sent",
                "pages_unattempted",
            )
        }
    except INVALID as exc:
        m.missing(m.relative(path), exc)
        return {"status": "unverified"}


def _comparison(m, root, d, made, meta):
    """五分钟对照是独立证据。事后新增的文件不能反向筛除原十分钟信号。"""
    try:
        bound = (d.get("opening_comparison") or {}).get("sha256")
        choices = []
        folder = root / "live" / d["date"] / "open-review-5m"
        for entry in sorted(folder.glob("*")):
            if not entry.is_dir() or entry.name.startswith("."):
                continue
            path = entry / "manifest.json"
            # 若原件已绑定摘要，其他版本既不补位也不改变原对照。
            m.relative(path)
            if bound and (not path.is_file() or store.sha(path.read_bytes()) != bound):
                continue
            earlier, h, when = _load(m, path)
            if (
                when <= made
                and earlier["status"] != "skipped"
                and (not bound or h == bound)
            ):
                choices.append((earlier, str(path.resolve()), h))
        if len(choices) != 1 or (d.get("opening_comparison") and not bound):
            raise ValueError("原时点缺少唯一五分钟对照")
        comparison = opening_comparison.compare_reports(d, *choices[0])
        meta.update(
            opening_comparison=comparison.get("status"),
            opening_compared=comparison.get("compared"),
            opening_changes=len(comparison.get("changes", []))
            if comparison.get("compared")
            else None,
            opening_reference_sha=comparison.get("sha256"),
            opening_gaps=comparison.get("gaps", []),
        )
    except INVALID:
        meta.update(
            opening_comparison="unavailable",
            opening_compared=None,
            opening_changes=None,
            opening_gaps=["原五分钟清单、时点或对照回执未核实"],
        )


def _extract(m, book, root, path, duplicate):
    key = path.parent.name
    meta = {
        "strategy": NAME,
        "batch": key,
        "day": path.parts[-4],
        "stage": path.parts[-3],
        "status": "source_failed",
        "verified": False,
        "evidence": str(path.relative_to(m.base)),
    }
    book.batches.append(meta)
    try:
        d, sha, made = _load(m, path)
        day, stage = d["date"], d["stage"]
        if made.date().isoformat() > day:
            meta.update(
                status="skipped",
                outside_session=True,
                sha256=sha,
                finished_at=made.isoformat(),
                reason="跨日批次不参与原时槽判定",
            )
            return
        ref = m.relative(path.with_name("report.json"))
        ranking = d.get("pk") or {}
        ev = d.get("evaluation") or {}
        original_gaps = d.get("gaps") or []
        meta.update(
            status=d["status"],
            sha256=sha,
            candidate_count=d.get("candidate_count"),
            candidates=len(d["candidates"]),
            excluded=len(d["excluded"]),
            unverified=len(d["unverified"]),
            started_at=d.get("started_at"),
            cutoff=d.get("cutoff"),
            finished_at=d.get("finished_at"),
            available_at=made.isoformat(),
            rules=d.get("rules_sha256"),
            opening_price_rule=d.get("opening_price_rule"),
            policy=ranking.get("policy"),
            rank_status=ranking.get("status"),
            rank_version=ranking.get("rules_sha256"),
            parent_sha=(d.get("parent") or {}).get("sha256"),
            source_gaps=original_gaps,
            model_start=ev.get("started_at"),
            model_end=ev.get("finished_at"),
            model_status=ev.get("status"),
            provider=ev.get("provider"),
            model=ev.get("model"),
            model_response_sha=ev.get("response_sha256"),
            delivery=_delivery(m, root, d, sha),
        )
        _preserve(book, d, key, ref)
        if duplicate and d["status"] != "skipped":
            raise ValueError("同一时点有多份正式档案，暂不选取")
        if d["status"] == "complete" and not d["candidate_coverage"]:
            raise ValueError("完整状态与候选覆盖相矛盾")
        if d["status"] not in ("complete", "partial") or not d["candidate_coverage"]:
            meta["reason"] = (
                "原批次未完成或覆盖不足" if d["status"] != "skipped" else "原批次跳过"
            )
            return
        cutoff, start, ai, ranks, sector, pure, policy = _validate(m, root, d, made)
        if stage == "open-review" and (root / "live" / day / "open-review-5m").exists():
            _comparison(m, root, d, made, meta)
        view = m.asof(cutoff)
        verified = []
        for row in d["candidates"]:
            code = row["code"]
            facts = view.features(day, code)
            facts.pop("index", None)
            position = ranks.get(code, {})
            peers = sector.get("by_code", {}).get(code, {})
            verified.append(
                Signal(
                    code=code,
                    name=row["name"],
                    strategy=NAME,
                    version=d["rules"]["version"]
                    + (
                        "/" + (d.get("opening_price_rule") or "legacy-open")
                        if stage in OPEN_STAGES
                        else "/tail"
                    ),
                    day=day,
                    stage=stage,
                    cutoff=cutoff,
                    available_at=made,
                    price=row["price"],
                    batch=key,
                    status=d["status"],
                    rank=position.get("rank"),
                    mechanical_rank=pure.get(code),
                    mechanical_version=policy,
                    reason=f"基线{row['height']}板，{WINDOWS[stage].cutoff}通过原批次排除检查",
                    evidence=ref + "#candidates/" + code,
                    height=row["height"],
                    industry=peers.get("industry") or row.get("industry"),
                    sector_pct=peers.get("median_pct"),
                    sector_up_pct=peers.get("up_pct"),
                    sector_status=peers.get("status"),
                    sector_at=sector.get("captured_at"),
                    ai=ai.get(code),
                    model=ev.get("model"),
                    observed=code in d["selected_codes"]
                    if ai and d["status"] == "complete"
                    else None,
                    parent=meta["parent_sha"],
                    **facts,
                )
            )
        _register(m, d, key, ref, made)
        book.signals.extend(verified)
        meta.update(
            verified=True,
            sector_status=sector.get("status"),
            sector_at=sector.get("captured_at"),
            sector_sha=sector.get("report_sha256"),
            matches=len(ranking.get("matches", [])),
            ranks=len(ranks),
            observations=len(d["selected_codes"])
            if ai and d["status"] == "complete"
            else None,
            elapsed_s=(stamp(d["finished_at"]) - start).total_seconds(),
            delay_s=(made - cutoff).total_seconds(),
        )
    except INVALID as exc:
        m.missing(meta["evidence"], exc)
        meta["reason"] = m.gaps[meta["evidence"]]


def replay(market):
    root = market.base / "board-break-intraday"
    book = Playback()
    for stage in sorted((root / "live").glob("20??-??-??/*")):
        day = stage.parent.name
        if day < market.start or day > market.end or not stage.is_dir():
            continue
        paths = [
            p / "manifest.json"
            for p in sorted(stage.iterdir())
            if p.is_dir() and not p.name.startswith(".")
        ]
        conflict = False
        if len(paths) > 1:
            try:
                active = 0
                for path in paths:
                    doc, _, made = _load(market, path)
                    if made.date().isoformat() <= day and doc["status"] != "skipped":
                        active += 1
                conflict = active > 1
            except INVALID:
                conflict = True
        for path in paths:
            _extract(market, book, root, path, conflict)
    book.signals.sort(key=lambda s: (s.available_at, s.batch))
    return book
