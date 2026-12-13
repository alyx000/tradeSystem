"""独立于业务库的选股档案。按内容保留各版名单，当前查询每时槽只读一版。"""

from __future__ import annotations

import json
import os
import sqlite3
from contextlib import closing
from pathlib import Path

from ..data.calendar import stamp
from ..execution.rules import lot
from ..reports import archive

FILE = "signals.sqlite3"
VERSION = 2
DISPLAY_ONLY = 1
APP = 0x5349474E
HORIZONS = (1, 3, 5, 10)
VALID = ("complete", "partial")
STATES = (
    *VALID,
    "unarchived",
    "skipped",
    "source_failed",
    "unverified",
    "ambiguous",
    "missing_data",
)
SCHEMA = """
CREATE TABLE runs (
    id INTEGER PRIMARY KEY, score_id TEXT NOT NULL, as_of TEXT NOT NULL,
    recorded_at TEXT NOT NULL, input_by TEXT NOT NULL, digest TEXT NOT NULL
);
CREATE TABLE environment (
    day TEXT NOT NULL, context TEXT NOT NULL, run INTEGER NOT NULL REFERENCES runs, PRIMARY KEY(day,run)
);
CREATE TABLE batches (
    id INTEGER PRIMARY KEY, day TEXT NOT NULL, strategy TEXT NOT NULL, stage TEXT NOT NULL,
    title TEXT NOT NULL, origin TEXT NOT NULL, rule TEXT, state TEXT NOT NULL,
    n INTEGER, reason TEXT, batch TEXT, source_at TEXT, detail TEXT NOT NULL,
    digest TEXT NOT NULL UNIQUE, first_run INTEGER NOT NULL REFERENCES runs,
    UNIQUE(day,strategy,stage,id)
);
CREATE TABLE history (
    run INTEGER NOT NULL REFERENCES runs, revision INTEGER NOT NULL REFERENCES batches,
    PRIMARY KEY(run,revision)
);
CREATE TABLE heads (
    day TEXT NOT NULL, strategy TEXT NOT NULL, stage TEXT NOT NULL, revision INTEGER NOT NULL,
    PRIMARY KEY(day,strategy,stage),
    FOREIGN KEY(day,strategy,stage,revision) REFERENCES batches(day,strategy,stage,id)
);
CREATE TABLE signals (
    revision INTEGER NOT NULL REFERENCES batches, code TEXT NOT NULL, name TEXT NOT NULL,
    available_at TEXT NOT NULL, price REAL, reason TEXT NOT NULL, evidence TEXT NOT NULL,
    rank INTEGER, score REAL, industry TEXT, ai TEXT, model TEXT, observed INTEGER,
    detail TEXT NOT NULL, PRIMARY KEY(revision,code)
);
CREATE INDEX stock ON signals(code);
CREATE TABLE outcomes (
    day TEXT NOT NULL, code TEXT NOT NULL, run INTEGER NOT NULL REFERENCES runs,
    t1 REAL, t3 REAL, t5 REAL, t10 REAL, detail TEXT NOT NULL, PRIMARY KEY(day,code,run)
);
CREATE VIEW current_batches AS SELECT b.* FROM heads h JOIN batches b ON b.id=h.revision;
CREATE VIEW latest_outcomes AS SELECT o.* FROM outcomes o WHERE o.run=(
    SELECT max(run) FROM outcomes o2 WHERE o2.day=o.day AND o2.code=o.code
);
CREATE VIEW current_signals AS
    SELECT b.day,b.strategy,b.stage,b.title,b.origin,b.rule,b.state,b.batch,b.source_at,
           s.*,o.t1,o.t3,o.t5,o.t10,o.detail AS feedback,e.context
    FROM current_batches b JOIN signals s ON s.revision=b.id
    JOIN environment e ON e.day=b.day AND e.run=(SELECT max(run) FROM environment WHERE day=b.day)
    LEFT JOIN latest_outcomes o ON o.day=b.day AND o.code=s.code;
CREATE VIEW overlap AS
    SELECT b.day,s.code,count(DISTINCT case when b.strategy='board-break-close' then 'board-break' else b.strategy end) AS models
    FROM current_batches b JOIN signals s ON s.revision=b.id
    WHERE b.origin IN ('archive','supplement') AND b.state IN ('complete','partial')
    GROUP BY b.day,s.code HAVING count(DISTINCT case when b.strategy='board-break-close' then 'board-break' else b.strategy end)>1;
"""


def encode(value):
    return json.dumps(
        value,
        allow_nan=False,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )


def fingerprint(value):
    return archive.sha(encode(value).encode())


def connect(output, *, write=False):
    path = archive._root(output) / FILE
    if (
        path.resolve() != path
        or path.is_symlink()
        or (
            path.exists()
            and (
                not path.is_file()
                or path.stat().st_nlink != 1
                or path.stat().st_uid != os.geteuid()
            )
        )
    ):
        raise ValueError("历史库路径异常")
    if write:
        for suffix in ("-journal", "-shm", "-wal"):
            if Path(str(path) + suffix).is_symlink():
                raise ValueError("历史库日志路径异常")
        if not path.exists():
            os.close(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
    mode = "rw" if write else "ro"
    db = sqlite3.connect(path.as_uri() + "?mode=" + mode, uri=True, timeout=3)
    try:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("PRAGMA trusted_schema=OFF")
        if write:
            db.execute("BEGIN IMMEDIATE")
        version = db.execute("pragma user_version").fetchone()[0]
        app = db.execute("pragma application_id").fetchone()[0]
        if (
            write
            and not version
            and not app
            and not db.execute("select 1 from sqlite_master").fetchone()
        ):
            for statement in SCHEMA.split(";"):
                if statement.strip():
                    db.execute(statement)
            db.execute(f"pragma application_id={APP}")
            db.execute(f"pragma user_version={VERSION}")
        elif app != APP or version not in (DISPLAY_ONLY, VERSION):
            raise ValueError("历史库身份或版本不符，保留原库")
        return db
    except BaseException:
        db.close()
        raise


def validate(b):
    rows = b["rows"]
    count = b["n"]
    if (
        b["state"] not in STATES
        or b["origin"]
        not in ("archive", "recomputed", "supplement", "review", "monitor")
        or (b["state"] in VALID and (type(count) is not int or count != len(rows)))
        or (b["state"] not in VALID and (count is not None or rows))
        or len({r["code"] for r in rows}) != len(rows)
    ):
        raise ValueError("名单状态、计数或证券去重异常")
    for r in rows:
        lot(r["code"])
        if (
            not r["name"]
            or not r["evidence"]
            or not r["reason"]
            or stamp(r["available_at"]).date().isoformat() != b["day"]
            or (
                r.get("rank") is not None
                and (type(r["rank"]) is not int or r["rank"] < 1)
            )
            or (r.get("score") is not None and type(r["score"]) not in (float, int))
        ):
            raise ValueError("信号身份、排名或时点不符")


BATCH_FIELDS = (
    "day",
    "strategy",
    "stage",
    "title",
    "origin",
    "rule",
    "state",
    "n",
    "reason",
    "batch",
    "source_at",
)
ROW_FIELDS = (
    "code",
    "name",
    "available_at",
    "price",
    "reason",
    "evidence",
    "rank",
    "score",
    "industry",
    "ai",
    "model",
    "observed",
)


def _revision(db, run, b, digest):
    existing = db.execute("select id from batches where digest=?", (digest,)).fetchone()
    if existing:
        return existing[0], False
    fields = BATCH_FIELDS
    other = {k: v for k, v in b.items() if k not in fields and k != "rows"}
    revision = db.execute(
        "insert into batches values(NULL,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (*(b.get(k) for k in fields), encode(other), digest, run),
    ).lastrowid
    columns = ROW_FIELDS
    db.executemany(
        "insert into signals values(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        [
            (
                revision,
                *(r.get(k) for k in columns),
                encode({k: v for k, v in r.items() if k not in columns}),
            )
            for r in b["rows"]
        ],
    )
    return revision, True


def record(
    db,
    *,
    score_id=None,
    publish=None,
    actor,
    now,
    day,
    context,
    batches,
    outcomes,
    window_start=None,
):
    """在同一次事务里建立索引并回读。新成绩只在回读成功后关联，重复批次不追加回执。"""
    if (score_id is None) == (publish is None):
        raise ValueError("成绩来源须唯一")
    last = db.execute("select max(as_of) from runs").fetchone()[0]
    if last and day < last:
        raise ValueError("不能用旧截止日回退历史库")
    keys = set()
    hashes = []
    for b in batches:
        key = (b["day"], b["strategy"], b["stage"])
        if key in keys or b["day"] not in context or b["day"] > day:
            raise ValueError("批次重复或缺少同日环境")
        keys.add(key)
        validate(b)
        hashes.append(fingerprint(b))
    latest = db.execute("select digest from runs order by id desc limit 1").fetchone()
    db.execute("savepoint import_batch")
    run = db.execute(
        "insert into runs values(NULL,?,?,?,?,?)",
        ("pending", day, now.isoformat(), actor, "pending"),
    ).lastrowid
    # 仅切换本轮所覆盖日期的索引。历史版本和已滚出窗口的日期都保留。
    db.executemany("delete from heads where day=?", [(d,) for d in context])
    db.executemany(
        "insert into environment values(?,?,?)",
        [(d, encode(c), run) for d, c in context.items()],
    )
    added = 0
    for b, h in zip(batches, hashes, strict=True):
        revision, new = _revision(db, run, b, h)
        added += new
        db.execute("insert into history values(?,?)", (run, revision))
        db.execute(
            "insert into heads values(?,?,?,?)",
            (b["day"], b["strategy"], b["stage"], revision),
        )
    for (d, code), result in outcomes.items():
        detail = encode(result)
        prev = db.execute(
            "select detail from outcomes where day=? and code=? order by run desc limit 1",
            (d, code),
        ).fetchone()
        if not prev or prev[0] != detail:
            db.execute(
                "insert into outcomes values(?,?,?,?,?,?,?,?)",
                (d, code, run, *(result["returns"][str(h)] for h in HORIZONS), detail),
            )
    if db.execute("pragma foreign_key_check").fetchone():
        raise ValueError("历史库关联校验失败")
    receipt = None
    if publish is not None:
        receipt = publish(db)
        score_id = receipt["score_id"]
    # 幂等性按本次计分窗口核对。升级时顺带转换的更早记录不改变同日重试身份。
    if window_start is not None:
        context = {k: v for k, v in context.items() if k >= window_start}
        hashes = [
            h for b, h in zip(batches, hashes, strict=True) if b["day"] in context
        ]
    digest = fingerprint(
        [score_id, actor, day, context, hashes, sorted(outcomes.items())]
    )
    if latest and latest[0] == digest:
        db.execute("rollback to import_batch")
        added = 0
    else:
        db.execute(
            "update runs set score_id=?,digest=? where id=?", (score_id, digest, run)
        )
    db.execute("release import_batch")
    return added, receipt


def coverage(states):
    active = set(states) - {"skipped"}
    if not active:
        return "skipped" if states else "missing_data"
    if active == {"complete"}:
        return "complete"
    if active.intersection(VALID):
        return "partial"
    return "source_failed" if "source_failed" in active else "missing_data"


def totals(db):
    run = db.execute("select * from runs order by id desc limit 1").fetchone()
    if not run:
        raise ValueError("尚无历史库回执")
    summary = db.execute(
        """select min(day) as start,max(day) as end,count(distinct day) as days,
           count(*) as batches,sum(n) as signals,
           sum(case when origin in ('archive','supplement') then n end) as original,
           sum(case when origin='recomputed' then n end) as recomputed,
           sum(case when origin='review' then n end) as reviews, sum(case when origin='monitor' then n end) as monitors
           from current_batches"""
    ).fetchone()
    states = dict(
        db.execute("select state,count(*) from current_batches group by state")
    )
    return (
        dict(summary)
        | dict(run)
        | {
            "overlap": db.execute("select count(*) from overlap").fetchone()[0],
            "states": states,
            "coverage_status": coverage(states),
        }
    )


def save(output, **kwargs):
    with closing(connect(output, write=True)) as db, db:
        added, _ = record(db, **kwargs)
        result = totals(db)
        return dict(result, new_batches=added)
