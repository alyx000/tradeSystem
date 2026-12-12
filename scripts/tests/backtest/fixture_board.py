import json

from services.board_break_intraday import data, pk, pk_evidence, service, store

from .conftest import DAYS, A, B


def minute(day, cutoff="14:50", slope=0.0):
    rows = []
    for i, t in enumerate(data.expected_minutes(day, cutoff)):
        p = round(10 + slope * i / 230, 3)
        rows.append(
            {
                "time": t,
                "open": p,
                "close": p,
                "high": p + 0.01,
                "low": p - 0.01,
                "vol": 10000.0,
                "amount": p * 10000,
            }
        )
    return {
        "rows": rows,
        "source": "sina",
        "raw_sha256": data.digest(rows),
        "volume_unit": "share",
        "amount_unit": "CNY",
        "expected": len(rows),
        "status": "complete",
        "requested_at": day + "T" + cutoff + ":02+08:00",
    }


def make_tail(root, i=2, mutate=None, *, parent_path=None, stage="tail"):
    from datetime import timedelta

    from backtest.data.calendar import local
    from services.board_break_intraday.windows import WINDOWS

    clock = WINDOWS[stage].cutoff

    def at(seconds):
        return (local(day, clock) + timedelta(seconds=seconds)).isoformat()

    day = DAYS[i]
    prior = DAYS[i - 1]
    rows = []
    for idx, code in enumerate([A, B]):
        block = minute(day, clock, slope=0.3 if not idx else -0.3)
        rows.append(
            {
                "code": code,
                "name": ["甲公司", "乙公司"][idx],
                "height": 2 + idx,
                "minute": block,
                "price": block["rows"][-1]["close"],
                "reference_day": prior,
                "limits": {
                    "date": day,
                    "source": "test",
                    "pre_close": 10,
                    "down_limit": 9,
                    "up_limit": 11,
                },
            }
        )
    d = {
        "date": day,
        "stage": stage,
        "mode": "live",
        "previous_trade_day": prior,
        "rules": service.RULES,
        "rules_sha256": service.RULES_HASH,
        "cutoff": at(0),
        "started_at": at(1),
        "finished_at": at(90),
        "context": {"as_of": prior, "handwritten": {"raw": "甲公司属于核心"}},
        "status": "complete",
        "candidate_coverage": True,
        "candidate_count": 2,
        "candidates": rows,
        "excluded": [],
        "unverified": [],
        "selected_codes": [A],
        "universe_codes": [A, B],
        "gaps": [],
    }
    if parent_path:
        original, sha = store.load(parent_path)
        d.update(
            opening_price_rule="exclude_cutoff_limit_up_or_down",
            parent={
                "manifest": str(parent_path),
                "sha256": sha,
                "status": "complete",
                "baseline_date": original["previous_trade_day"],
                "selected_codes": [A],
                "candidate_codes": [A, B],
            },
            parent_validation={
                "manifest": str(parent_path),
                "sha256": sha,
                "status": "accepted",
                "tail_rules_sha256": service.RULES_HASH,
                "review_rules_sha256": service.RULES_HASH,
            },
            close_source={"source": "test", "date": prior, "sha256": "e" * 64},
        )
        for row in rows:
            row["close_check"] = {
                "close": 10,
                "date": prior,
                "resealed": False,
                "limits": {"up_limit": 11},
            }
    d["pk"] = pk.run(pk_evidence.build_evidence(d))
    d["model_input"] = {
        k: d[k]
        for k in ("stage", "date", "mode", "cutoff", "rules", "context", "candidates")
    }
    h = data.digest(d["model_input"])
    result = {
        "environment": "谨慎",
        "summary": "归档判断",
        "evidence_sha256": h,
        "candidates": [
            {
                "code": A,
                "assessment": "观察",
                "reason": "原始证据",
                "front_quote": "甲公司属于核心",
            },
            {
                "code": B,
                "assessment": "不纳入",
                "reason": "原始证据",
                "front_quote": "",
            },
        ],
    }
    d["evaluation"] = {
        "provider": "historical",
        "model": "archived",
        "status": "complete",
        "response": result,
        "evidence_sha256": h,
        "response_sha256": data.digest(result),
        "started_at": at(10),
        "finished_at": at(89),
    }
    if mutate:
        mutate(d)
    rid = at(90)[:19].replace("-", "").replace(":", "") + "120000-aabbccdd"
    folder = root / "data/reports/board-break-intraday/live" / day / stage / rid
    folder.mkdir(parents=True)
    files = {"report.json": store.encode(d), "report.md": b"test"}
    for name, raw in files.items():
        (folder / name).write_bytes(raw)
    (folder / "manifest.json").write_text(
        json.dumps(
            {
                "schema": "board-break-intraday-manifest-v1",
                "run_id": rid,
                "stage": stage,
                "date": day,
                "mode": "live",
                "files": {name: store.sha(raw) for name, raw in files.items()},
            }
        )
    )
    return d, folder
