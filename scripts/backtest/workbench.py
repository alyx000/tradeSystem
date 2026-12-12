"""只投影工作台用到的本地研究数据，保留未知状态和分母。"""

from __future__ import annotations

from collections import Counter

from .reports import archive


def _validation(data):
    folds = []
    for f in data["folds"]:
        status = Counter(r["ineligible"] or "eligible" for r in f["validation"])
        folds.append(
            {
                **{
                    k: f[k]
                    for k in (
                        "train_start",
                        "train_end",
                        "test_start",
                        "test_end",
                        "selected",
                    )
                },
                "validation_status": dict(status),
                "eligible_return": (f["chosen_oos"] or {}).get("eligible_return"),
                "chosen_gap": (f["chosen_oos"] or {}).get("ineligible"),
            }
        )
    return {
        "folds": folds,
        **{
            k: data[k]
            for k in (
                "effective_trials",
                "sensitivity",
                "stable_regions",
                "warnings",
                "grid",
                "uncovered_tail_days",
            )
        },
        "trials": [
            {
                **{
                    k: t[k]
                    for k in (
                        "params",
                        "trial",
                        "valid_folds",
                        "oos_mean",
                        "oos_excess",
                        "equivalent_to",
                        "inactive_axes",
                    )
                },
                "paired_folds": t.get("paired_folds"),
            }
            for t in data["trials"]
        ],
    }


def present(run: archive.Run):
    doc = run.manifest
    summary = archive.summary_for(doc)
    if summary["status"] == "superseded":
        raise ValueError("旧版网格不可用于当前验证")
    coverage = run.json("data_coverage")
    study = run.json("study")
    study["selected"].pop("signal_ids", None)
    names = {r["signal_id"]: r["name"] for r in run.rows("signals")}

    def orders(name):
        return [{**r, "name": names.get(r["signal_id"])} for r in run.rows(name)]

    return {
        "summary": summary,
        "versions": doc["strategy_versions"],
        "params": doc["params"],
        "frameworks": doc["frameworks"],
        "code": doc["code"],
        "input_sha256": doc["input_sha256"],
        "metrics": run.json("metrics"),
        "study": study,
        "coverage": {
            **{
                k: coverage[k]
                for k in (
                    "status",
                    "open_days",
                    "batches",
                    "verified_batches",
                    "complete_batches",
                    "verified_signals",
                    "complete_signals",
                    "partial_signals",
                    "status_counts",
                    "unarchived",
                    "by_slot",
                    "outcomes",
                    "notes",
                    "order_reasons",
                    "features",
                )
            },
            **{
                k: len(coverage[k])
                for k in (
                    "data_gaps",
                    "execution_gaps",
                    "missing_filters",
                    "pending_orders",
                )
            },
        },
        "optimization": _validation(run.json("optimization"))
        if doc["operation"] == "optimize"
        else None,
        "equity": run.rows("equity"),
        "trades": orders("trades"),
        "orders": orders("orders"),
    }
