"""近 36 个已完成信号日逐组回读。二阴逐日跟踪，首阴只报四个节点。"""

from datetime import datetime
from statistics import mean

from backtest.data.calendar import TZ
from backtest.data.sources import INVALID

from . import FOLDER, HORIZONS, STAGES
from .archive import verified
from .scanner import continuous


def summarize(values):
    known = [v for v in values if isinstance(v, float)]
    return dict(
        n=len(known),
        wins=sum(v > 1e-10 for v in known),
        mean=mean(known) if known else None,
        pending=values.count("pending"),
        gaps=values.count("gap"),
    )


def follow(m, axis, leg):
    folder = m.base / FOLDER
    previous = axis[-37:-1]
    samples = {str(n): [] for n in HORIZONS}
    updates, missing, partial = [], [], []
    valid = 0
    started = (
        (folder / "since").read_text().strip() if (folder / "since").exists() else None
    )
    for i, day in enumerate(previous):
        path = folder / day / STAGES[leg] / "report.json"
        if not path.is_file() and (not started or day < started):
            continue
        try:
            when = datetime.fromtimestamp(path.stat().st_mtime, TZ)
            doc = verified(path.read_bytes(), day, leg, when, m.shift(day, -leg))
        except INVALID:
            missing.append(day)
            continue
        valid += 1
        if doc["status"] == "partial":
            partial.append(day)
        age = len(previous) - i
        days = axis[-age - 1 :][:11]
        for row in doc["rows"]:
            bars = continuous(m, days, row["code"])
            good = bars[0] is not None and abs(bars[0].close - row["base_close"]) < 1e-7
            path_returns = {}
            for n, bar in enumerate(bars[1:], 1):
                good = good and bar is not None
                path_returns[n] = bar.close / row["base_close"] - 1 if good else "gap"
            for h in HORIZONS:
                samples[str(h)].append(path_returns.get(h, "pending"))
            if age in HORIZONS or (leg == 2 and age <= 10):
                updates.append(
                    dict(
                        code=row["code"],
                        name=row["name"],
                        signal=day,
                        age=age,
                        change=path_returns[age],
                    )
                )
    return dict(
        summary={k: summarize(v) for k, v in samples.items()},
        updates=updates,
        missing=missing,
        partial=partial,
        valid_days=valid,
    )


def notify(doc):
    f = doc["feedback"]
    return bool(
        doc["status"] != "complete"
        or doc["rows"]
        or f["updates"]
        or f.get("error")
        or doc.get("previous") in f["missing"]
    )
