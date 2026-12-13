"""从已提交的同一快照渲染离线查询页。仅提供公开信号列。"""

import json
from contextlib import closing
from pathlib import Path

from ..reports import home
from ..reports.formatting import STATUS
from ..scorecard.render import _data, security_policy
from . import store

HERE = Path(__file__).parent


def payload(db):
    summary = store.totals(db)
    days = {}
    for day, raw in db.execute(
        "select day,context from environment e where run=(select max(run) from environment where day=e.day) order by day desc"
    ):
        ctx = json.loads(raw)
        days[day] = [ctx.get(k) for k in ("volume", "emotion", "lead")]
    batches = []
    for b in db.execute(
        "select * from current_batches order by day desc,origin,title,stage"
    ):
        state = b["state"]
        label = "完整空名单" if state == "complete" and b["n"] == 0 else STATUS[state]
        batches.append(
            [
                b[k]
                for k in (
                    "id",
                    "day",
                    "strategy",
                    "title",
                    "origin",
                    "stage",
                    "state",
                    "n",
                    "reason",
                    "source_at",
                    "rule",
                )
            ]
            + [label]
        )
    rows = []
    for s in db.execute("""select revision,code,name,available_at,reason,industry,rank,score,ai,observed,t1,t3,t5,t10,
                       detail,feedback,model,price from current_signals order by day desc,code,available_at"""):
        more = json.loads(s["detail"])
        perf = json.loads(s["feedback"] or "{}")
        values = [
            s[f"t{h}"]
            if perf.get("states", {}).get(str(h)) == "ok"
            else "待到期"
            if perf.get("states", {}).get(str(h)) == "pending"
            else "缺数据"
            for h in store.HORIZONS
        ]
        rows.append(
            [
                s[k]
                for k in (
                    "revision",
                    "code",
                    "name",
                    "available_at",
                    "reason",
                    "industry",
                    "rank",
                    "score",
                    "ai",
                    "observed",
                )
            ]
            + [
                values,
                s["model"],
                more.get("score_kind"),
                more.get("mechanical_rank"),
                more.get("review_status"),
                perf.get("gap_day"),
                perf.get("gap_reason"),
                s["price"],
                (perf.get("base") or [None])[0],
                more.get("events"),
                more.get("industry_source"),
            ]
        )
    return {
        "days": days,
        "batches": batches,
        "rows": rows,
        "created": summary["recorded_at"],
        "end": summary["end"],
    }


def render(output):
    with closing(store.connect(output)) as db:
        db.execute("BEGIN")
        data = payload(db)
    script = (HERE / "page.js").read_text()
    html = (HERE / "page.html").read_text()
    page = (
        html.replace("%%SECURITY%%", security_policy(script))
        .replace("%%NAV%%", home._bar(output, "signals"))
        .replace("%%STYLE%%", home.BAR_STYLE + (HERE / "page.css").read_text())
        .replace("%%JS%%", script)
        .replace("%%DATA%%", _data(data))
    )
    home.write_page(output / "signals.html", page)
