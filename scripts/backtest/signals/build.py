"""将已验签的全候选时槽和当时可见的附加证据投影为历史库记录。"""

from collections import defaultdict
from itertools import combinations
from types import SimpleNamespace

from services.emotion_leader.history import normalize_code

from ..config import parse_json
from ..data.calendar import stamp
from ..reports import archive
from ..scorecard.build import REBUILT, picked_days, scope_title
from ..scorecard.metrics import feedback
from . import store


def _source(m, signal, cache):
    """仅读已由适配器登记摘要的原件，不追随报告内的路径。"""
    path, _, ref = signal.evidence.partition("#")
    if path not in m.inputs or not path.endswith(".json"):
        return {}, {}
    if path not in cache:
        file = m.base / path
        if m.relative(file) != path:
            raise ValueError("归档相对位置不符")
        raw = file.read_bytes()
        if archive.sha(raw) != m.inputs[path]["sha256"]:
            raise ValueError("信号明细与成绩原件不符")
        cache[path] = parse_json(raw)
    doc = cache[path]
    row = doc
    for key in ref.split("/"):
        if isinstance(row, list) and key.isdigit() and int(key) < len(row):
            row = row[int(key)]
        elif isinstance(row, dict) and key in row:
            row = row[key]
        else:
            return doc, {}
    if (
        not isinstance(row, dict)
        or normalize_code(row.get("ts_code") or row.get("code")) != signal.code
    ):
        return doc, {}
    return doc, row


def horizontal_rankings(doc):
    """只校验历史归档内的对局和原榜。证据有缺口时仍保留机械候选。"""
    from services.no_new_low.scanner import competition_ranks, horizontal_v2_key

    try:
        d = doc["pk"]
        pool = doc["scan"]["pk_pool"]
        cards = {r["code"]: r for r in pool}
        if (
            d["status"] != "ok"
            or not 2 <= len(cards) == len(pool) <= 12
            or pool != doc["scan"]["candidates"][: len(pool)]
            or len(pool) != doc["scan"]["pk_pool_count"]
        ):
            return {}
        pairs = set(combinations(cards, 2))
        if d["invalid"] != 0 or not len(d["matches"]) == d["attempted"] == d[
            "total"
        ] == len(pairs):
            return {}
        wins = dict.fromkeys(cards, 0)
        for match in d["matches"]:
            pair = (match["a"], match["b"])
            if (
                pair not in pairs
                or match["state"] != "valid"
                or match["winner"] not in pair
            ):
                return {}
            wins[match["winner"]] += 1
            pairs.remove(pair)
        # 旧榜依次按胜场、同胜场组内的直接胜场和原横盘事实破平。
        direct = dict.fromkeys(cards, 0)
        for match in d["matches"]:
            if wins[match["a"]] == wins[match["b"]]:
                direct[match["winner"]] += 1

        def key(card):
            code = card["code"]
            return wins[code], direct[code], horizontal_v2_key(card)

        ordered = sorted(pool, key=key, reverse=True)
        order = [card["code"] for card in ordered]
        ranks = competition_ranks(ordered, key)
        if d["wins"] == wins and d["order"] == order and d["ranks"] == ranks:
            return {c: (ranks[c], wins[c]) for c in order}
    except (ValueError, KeyError, TypeError, AttributeError, ArithmeticError):
        return {}
    return {}


def enrich(m, s, cache):
    row = s.record()
    row.pop("direction")
    row["original_fields"] = {
        k: row[k] for k in ("industry", "ai", "rank", "mechanical_rank", "model")
    }
    if s.strategy == "board-break" and s.rank is not None:
        from services.board_break_intraday import store as original

        ref = s.evidence.partition("#")[0]
        if ref not in cache:
            path = (m.base / ref).with_name("manifest.json")
            doc, sha = original.load(path)
            if m.inputs[m.relative(path)]["sha256"] != sha:
                raise ValueError("原排名摘要已变动")
            cache[ref] = {p["code"]: p for p in doc["pk"]["rows"]}
        pk = cache[ref][s.code]
        if pk["rank"] != s.rank:
            raise ValueError("原榜排名不符")
        row.update(score=pk["wins"], score_kind="原榜胜场")
    if s.strategy == "monthly-focus":
        row.update(score=float(s.reason.split()[-1]), score_kind="综合观察分")
    if (
        s.strategy
        in (
            "no-new-low",
            "opening-large-bearish",
            "daily-leaders",
            "trend-leader",
            "emotion-leader",
        )
        or s.origin == "archived_course"
    ):
        doc, item = _source(m, s, cache)
        if item:
            row["industry"] = item.get("industry") or item.get("sector") or s.industry
            if s.strategy == "no-new-low":
                row["mechanical_rank"] = item.get("horizontal_rank")
                if "pk" in doc:
                    if "horizontal" not in cache:
                        cache["horizontal"] = horizontal_rankings(doc)
                    rank = cache["horizontal"].get(s.code[:6])
                    if rank:
                        row.update(
                            rank=rank[0],
                            score=rank[1],
                            score_kind="原榜胜场",
                            ai="完成比较",
                            review_status="complete",
                        )
                    elif not cache["horizontal"]:
                        row["review_status"] = "unverified"
            review = item.get("review")
            if isinstance(review, dict):
                row.update(
                    review_status=review.get("status"),
                    model=review.get("model"),
                    ai=review.get("verdict")
                    if review.get("status") == "complete"
                    and review.get("verdict") in ("成立", "存疑", "不成立")
                    else None,
                )
    if row.get("industry") and not isinstance(row["industry"], str):
        row["industry"] = None
    return row


def project(m, model, book, asof):
    """原件只在入库阶段解析。一个时槽一个版本，另存排除、未判和原始比较证据。"""
    population = defaultdict(list)
    matches = defaultdict(list)
    groups = defaultdict(list)
    minutes = defaultdict(list)
    for r in book.population:
        population[r["batch"]].append(r)
    for r in book.matches:
        matches[r["batch"]].append(r)
    for b in book.batches:
        d = b["day"]
        if b.get("outside_session") and d not in m.days:
            d = next((v for v in m.days if v > d), m.days[-1])
        groups[d, b["stage"]].append(b)
    if model.name == "board-break":
        for (d, code), blocks in m._minutes.items():
            for at, ref, bars in blocks:
                if ref.startswith("board-break-intraday/live/"):
                    minutes[ref.split("/")[-2]].append(
                        (code, at.isoformat(), ref, bars)
                    )
    for stage in model.stages:
        for entry, signals, meta, version in picked_days(
            m, model.name, stage, book, asof
        ):
            day = entry["day"]
            raw = groups[day, stage]
            if entry["n"] is None:
                raw = [
                    dict(r, verified=False, status="unverified")
                    if r.get("verified")
                    else r
                    for r in raw
                ]
            keys = [r["batch"] for r in raw]
            b = meta or {}
            cache = {}
            rows = [enrich(m, s, cache) for s in signals]
            origin = "recomputed" if model.name in REBUILT else "archive"
            # 仅旧库升级核对已验证名单时重建原选股身份，仍由 sync 逐行比对。
            if model.history_only and (day, model.name, stage) not in m.legacy_selection:
                origin = "monitor"
            reason = entry.get("reason")
            if (
                entry["state"] == "partial"
                and b.get("source_gaps")
                and model.name != "board-break"
            ):
                reason = "，".join(str(x) for x in b["source_gaps"])[:240]
            yield {
                "day": day,
                "strategy": model.name,
                "stage": stage,
                "title": scope_title(model.name, stage),
                "origin": origin,
                "state": entry["state"],
                "batch": entry.get("batch"),
                "rule": version,
                "n": entry["n"],
                "reason": reason,
                "source_at": entry.get("source_at"),
                "rows": rows,
                "adapter": model.version,
                "source_status": b.get("source_status"),
                "evaluated": entry.get("evaluated"),
                "universe": entry.get("universe"),
                "rank_status": b.get("rank_status"),
                "rank_version": b.get("rank_version"),
                "model_status": b.get("model_status"),
                "evidence": b.get("evidence"),
                "playback": {
                    "batches": raw,
                    "population": [r for key in keys for r in population[key]],
                    "matches": [r for key in keys for r in matches[key]],
                    "minutes": [r for key in keys for r in minutes[key]],
                },
            }


def results(m, batches, asof):
    """同日同股只计算一次。行业只读信号时已可用的冻结快照。"""
    labels = {}
    for b in batches:
        day = b["day"]
        for r in b["rows"]:
            at = stamp(r["available_at"])
            if at > asof:
                raise ValueError("信号可用时间晚于截止时点")
            code = r["code"]
            if "format" not in b and not r.get("industry"):
                when = min(at, stamp(b["source_at"])) if b.get("source_at") else at
                view = m.asof(when)
                for slot in ("09:32", "09:42", "10:02", "14:42"):
                    if slot > when.strftime("%H:%M"):
                        break
                    industry = view.industry(day, code, slot)
                    if industry:
                        r.update(
                            industry=industry[1],
                            industry_source=slot + " 申万二级冻结快照",
                        )
                        break
            if (day, code) not in labels:
                labels[day, code] = feedback(
                    m,
                    SimpleNamespace(day=day, code=code),
                    asof,
                    horizons=store.HORIZONS,
                )
    return labels
