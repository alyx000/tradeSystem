"""网格评分前逐窗验证原始信号来源及实际有影响的参数。"""

from __future__ import annotations

from collections import defaultdict

from ..registry import strategy


def inactive(p):
    axes = set()
    if p.allocation != "fixed":
        axes.add("weight")
    if p.cohort not in ("pk", "mechanical"):
        axes.add("top_k")
    if p.hold == 1:
        axes.add("stop_loss")
    return axes


def effective(p):
    return tuple(sorted(p.model_dump(exclude=inactive(p)).items()))


class Scope:
    """按完整槽位核验该窗本来可以参与的信号日；没有档案不能解释成零候选。"""

    def __init__(self, names, slots, signals):
        self.keys = [(name, s) for name in names for s in strategy(name).stages]
        self.slots = defaultdict(list)
        self.signals = defaultdict(list)
        for r in slots:
            self.slots[r["day"], r["strategy"], r["stage"]].append(r)
        for s in signals:
            self.signals[s.day, s.strategy, s.stage].append(s)

    def check(self, p, days):
        lag = int(p.entry == "next-window")
        eligible = days[: -(lag + p.hold)]
        stages = [
            (name, slot) for name, slot in self.keys if not p.stages or slot in p.stages
        ]
        if not stages:
            raise ValueError("请选择有效策略和时点")
        if not eligible:
            return "window_too_short", []
        missing = []
        for d in eligible:
            for name, stage in stages:
                key = (d, name, stage)
                packets = self.slots.get(key, [])
                batch = packets[0] if len(packets) == 1 else {}
                status = batch.get(
                    "state", "unarchived" if not packets else "ambiguous"
                )
                group = self.signals.get(key, [])
                if status == "complete":
                    if (
                        batch.get("verified") != 1
                        or batch.get("candidates") != len(group)
                        or any(s.status != "complete" for s in group)
                    ):
                        status = "unverified"
                    elif p.cohort in ("pk", "ranked") and any(
                        s.rank is None for s in group
                    ):
                        status = "unranked"
                    elif p.cohort == "mechanical" and any(
                        s.mechanical_rank is None for s in group
                    ):
                        status = "missing_mechanical"
                    elif p.cohort in ("observed", "not-observed", "rejected") and any(
                        s.observed is None for s in group
                    ):
                        status = "missing_assessment"
                if status != "complete":
                    missing.append("/".join([*key, status]))
        return ("signal_gap" if missing else None), missing
