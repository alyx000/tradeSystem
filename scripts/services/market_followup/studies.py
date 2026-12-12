"""逐日生成可回验的观察，最后单独绑定结果，禁止把观察后的结果传给分类器。"""

from collections import defaultdict
from datetime import datetime, time
from statistics import median

from services import stock_ticks
from services.board_break_intraday.data import TZ

from .analysis import auction, breadth, minutes, pct, profile, response
from .capture import validate_tick
from .history import BAD, series, value
from .patterns import classify, expectation, lifecycle, tape_patterns
from .sources import events, read, sample, volume_rows


def load(root, source, day):
    try:
        r = read(root / source / (day + ".json"), day)
        if r["schema"] == source + "-v1" and r["status"] in (
            "complete",
            "partial",
            "ok",
        ):
            return r
    except BAD:
        pass
    return {}


def frozen(roster, day, previous):
    try:
        cutoff = datetime.fromisoformat(roster["cutoff_at"])
        if cutoff.tzinfo:
            cutoff = cutoff.astimezone(TZ)
        return (
            previous
            and roster["as_of_date"] == previous
            and roster["trade_date"] == day
            and cutoff.date().isoformat() == day
            and cutoff.time() <= time(9, 15)
            and len({r["code"] for r in roster["members"]}) == len(roster["members"])
        )
    except BAD:
        return False


def basket(data, day, previous):
    """竞价按板型和前日涨停状态匹配，不依赖当日收盘及分钟是否齐全。"""
    src = data["course-opening-auction"]
    roster = src.get("selection", {})
    if not frozen(roster, day, previous):
        return {}
    result = {}
    for m in roster["members"]:
        c = m["code"]
        try:
            q = src["observations"][c]
            ref = src["independent_daily_reference"][c]
            if (
                ref["trade_date"] != day
                or q["trade_date"] != day
                or ref["code"] != c
                or q["status"] != "matched"
                or c in src.get("reference_conflicts", {})
                or c in src.get("auction_source_conflicts", {})
                or q["price"] != ref["open"]
                or q["pre_close"] != ref["pre_close"]
                or type(m.get("previous_limit_up")) is not bool
            ):
                continue
            board = (
                "北交"
                if c.endswith(".BJ")
                else "双创"
                if c.startswith(("30", "68"))
                else "主板"
            )
            result[c] = (
                board + ("昨涨停" if m["previous_limit_up"] else "非昨涨停"),
                pct(q["price"], q["pre_close"]),
                m["name"],
            )
        except BAD:
            continue
    return result


def opening(data, day, previous, prior, emit):
    quotes = basket(data, day, previous)
    feedback = {r[0].split()[-1]: r for r in auction(data, day, previous, [])}
    rows = []
    for c, (group, opening_pct, name) in quotes.items():
        samples = {
            d: [q[1] for q in items.values() if q[0] == group] for d, items in prior
        }
        forecast = expectation(samples, opening_pct)
        check = feedback.get(c)
        if forecast:
            emit("竞价·" + forecast[2], c)
        rows.append(
            [
                name + " " + c,
                group,
                f"{sum(bool(v) for v in samples.values())}日/{sum(map(len, samples.values()))}只次",
                opening_pct,
                *(forecast or [None] * 3),
                check[5] if check else None,
                check[6] if check else None,
            ]
        )
    return quotes, rows


def leadership(data, day, previous, emit):
    groups = data["theme-intraday-breadth"]
    rows = []
    if groups.get("previous_date") != previous:
        return rows
    paths = dict(events(data["course-board-events"]))
    for group in groups["groups"].values():
        try:
            seq = profile(group, day, previous)
        except BAD:
            continue
        full = group["kind"] == "previous_session_full_concept"
        for c, stock in paths.items():
            if c not in group["members"]:
                continue
            at = stock["events"][0]["time"]
            n = len(seq[0][1]) - 1
            pts = response(seq, c, at)
            label = pre = post = keep = trace = None
            if pts and pts[2]:
                left, after, later = pts
                earlier = [
                    t
                    for t in breadth(seq, c)
                    if 8 <= minutes(left[0]) - minutes(t[0]) <= 12
                ]
                if earlier:
                    values = [p[1:] for p in (earlier[-1], left, after, later)]
                    label = classify(values, n)
                    trace = " → ".join(
                        f"{t} {up}家 {med:+.2f}%"
                        for t, up, med in (earlier[-1], left, after, later)
                    )
                    pre = left[1] - earlier[-1][1]
                    post = after[1] - left[1]
                    keep = later[1] - left[1]
                    if label:
                        emit(("概念·" if full else "点名组·") + label, c)
            rows.append(
                [
                    stock["name"] + " " + c,
                    group["name"] + ("（概念）" if full else "（点名）"),
                    at,
                    n if pts else None,
                    pre,
                    post,
                    keep,
                    trace,
                    label,
                ]
            )
    return sorted(rows, key=lambda row: row[2])


def tape(root, data, day, previous, emit):
    rows = []
    pool, _ = sample(data, previous, [])
    for c, name in pool.items():
        try:
            p = stock_ticks.load_archived_stock_ticks(
                c, day, archive_root=root / "stock-ticks"
            )["payload"]
            validate_tick(p, day, c)
            found = tape_patterns(p["ticks"])
            if found is None:
                raise ValueError("无相邻窗口")
        except BAD:
            rows.append([name + " " + c, None, None, None, None])
            continue
        for label, (at, move, proof) in found.items():
            rows.append([name + " " + c, label, at, move, proof])
            emit(label, c)
        if not found:
            rows.append([name + " " + c, "可比较窗口未命中", "—", "—", "—"])
    return rows


def flow(frame, code):
    row = frame.get("themes", {}).get(code)
    return (
        (value(row.get("pct_change")), value(row.get("net_amount_yi"))) if row else None
    )


def leading(frame, code):
    """同日完整概念成分内，以连板高度定位前排，同高度保留所有并列。"""
    if code not in frame.get("lists", {}) or frame.get("limits") is None:
        return None
    names = frame["lists"][code][1]
    hits = {k: v for k, v in frame["limits"].items() if k in names}
    if any(
        r.get("limit_times_verified") is not True
        or not (value(r.get("limit_times")) or 0) > 0
        for r in hits.values()
    ):
        return None
    high = max((r["limit_times"] for r in hits.values()), default=0)
    return {c for c, r in hits.items() if r["limit_times"] == high}


def roles(frame, code, hots):
    if code not in frame.get("lists", {}):
        return {}
    names = frame["lists"][code][1]
    sets = {}
    head = leading(frame, code)
    if head:
        sets["高度"] = head
    if frame.get("limits") is not None:
        first = {}
        for c, row in frame["limits"].items():
            if c in names:
                try:
                    first[c] = datetime.strptime(
                        str(row["first_time"]).zfill(6), "%H%M%S"
                    ).time()
                except BAD:
                    first = {}
                    break
        if first:
            sets["先锋"] = {c for c, t in first.items() if t == min(first.values())}
    for label, values in (
        ("人气", {c: -r["rank"] for c, r in hots.items() if c in names}),
        (
            "上涨容量",
            {
                c: a
                for c, a in frame["amount"].items()
                if c in names and (a or 0) > 0 and (frame["pct"].get(c) or 0) > 0
            },
        ),
    ):
        if values:
            best = max(values.values())
            sets[label] = {c for c, v in values.items() if v == best}
    return sets


def comparable(frame, names):
    return {
        c
        for c in names
        if frame["pct"].get(c) is not None
        and (frame["pct"][c] <= 0 or (frame["amount"].get(c) or 0) > 0)
    }


def transition(old, new):
    if not old or not new:
        return None
    if old == new:
        return "保持"
    return "部分更替" if old & new else "全部更替"


def describe(names, codes):
    if codes is None:
        return None
    return "、".join(names[c] + " " + c for c in sorted(codes)) or "无涨停"


def track(frames, days, i, hots, emit):
    d = days[i]
    current = frames.get(d, {})
    prev = frames.get(days[i - 1], {})
    stages, positions = [], []
    for code, (name, names) in current.get("lists", {}).items():
        window = (
            [flow(frames.get(x, {}), code) for x in days[i - 2 : i + 1]]
            if i >= 2
            else []
        )
        label = lifecycle(window)
        prior = (
            lifecycle([flow(frames.get(x, {}), code) for x in days[i - 3 : i]])
            if i >= 3
            else None
        )
        stages.append(
            [
                name + " " + code,
                *[p[0] if p else None for p in (window or [None] * 3)],
                window[-1][1] if window and window[-1] else None,
                prior,
                label,
            ]
        )
        today_roles = roles(current, code, hots.get(d, {}))
        old_roles = roles(prev, code, hots.get(days[i - 1], {}))
        for kind in ("高度", "先锋", "上涨容量", "人气"):
            new = today_roles.get(kind)
            old = old_roles.get(kind)
            state = transition(old, new)
            prior_names = prev.get("lists", {}).get(code, (None, {}))[1]
            if state and (not old.issubset(names) or not new.issubset(prior_names)):
                state = None
            scope = "—"
            if kind == "上涨容量":
                left = comparable(prev, prior_names)
                right = comparable(current, names)
                scope = (
                    f"{len(left)}/{len(prior_names)}" if prior_names else "缺档"
                ) + f" → {len(right)}/{len(names)}"
                if state and not (old | new).issubset(left & right):
                    state = None
            if new:
                for c in new:
                    emit(kind + "前排", c)
                    if label and kind == "高度":
                        emit("阶段·" + label + "·高度前排", c)
                    if state and c not in old:
                        emit(kind + "新进入", c)
            if state:
                for c in old - new:
                    if c in names:
                        emit(kind + "退出", c)
            positions.append(
                [
                    name,
                    kind,
                    describe(prior_names, old),
                    describe(names, new),
                    scope,
                    state,
                ]
            )
    return stages, positions


def replay(frames, days, signals):
    """每个模式每只股票每日一次；末端未成熟不计入可观察分母。"""
    results = []
    for (kind, state), events_set in sorted(signals.items()):
        row = [kind, state, len(events_set)]
        for horizon in (1, 3, 5):
            mature = [(i, c) for i, c in events_set if i + horizon < len(days)]
            points = [(i, series(frames, days, i, c, horizon)) for i, c in mature]
            valid = [(i, v) for i, v in points if v is not None]
            n = len(valid)
            dates = len({i for i, _ in valid})
            text = f"{n}/{len(mature)} · {dates}日"
            if n >= 5 and dates >= 3:
                text += f" · 中位 {median(v for _, v in valid):+.2f}% · 上涨 {sum(v > 0 for _, v in valid) / n:.0%}"
            else:
                text += " · 未计算"
            row.append(text)
        results.append(row)
    return results


def evaluate(root, frames, days, hots, chip_reader, factors):
    cohorts = defaultdict(set)
    records = []
    prior = []
    observations = []
    today = {}
    availability = defaultdict(list)
    for i in range(1, len(days)):
        day = days[i]
        previous = days[i - 1]
        if i <= len(days) - 26:
            # 只预热左端的历史样本，不计入观察和结果。
            key = "course-opening-auction"
            try:
                items = basket({key: load(root, key, day)}, day, previous)
            except BAD:
                items = {}
            prior.append((day, items))
            continue
        frame = frames.get(day, {})

        def emit(kind, code, i=i, frame=frame):
            cohorts[kind, "全部"].add((i, code))
            if frame.get("state"):
                cohorts[kind, frame["state"]].add((i, code))

        data = {
            k: load(root, k, day)
            for k in (
                "course-opening-auction",
                "course-core-minutes",
                "course-board-events",
                "theme-intraday-breadth",
            )
        }
        for src, source in data.items():
            if source:
                availability[src].append(day)
        q, expect = open_safe(
            data, day, previous, prior[-10:] if len(prior) >= 10 else [], emit
        )
        prior.append((day, q))
        if day != days[-1]:
            observations.extend((day, r[6], r[7], r[8]) for r in expect if r[6])

        def run(name, fn, *args, day=day, emit=emit):
            # 某一日某来源内部结构异常时，仅丢弃这一批的标签，避免部分写入。
            batch = []

            def record(kind, code):
                batch.append((kind, code))

            try:
                result = fn(*args, record)
            except BAD:
                availability[name + "-invalid"].append(day)
                return ([], []) if name == "roles" else []
            for kind, code in batch:
                emit(kind, code)
            return result

        phases, change = run("roles", track, frames, days, i, hots)
        leaders = run("leadership", leadership, data, day, previous)
        moves = run("tape", tape, root, data, day, previous)
        migration = run("chips", chips, root, days, i, chip_reader, factors)
        if day == days[-1]:
            today = {
                "auction": expect,
                "phase": phases,
                "positions": change,
                "leadership": leaders,
                "tape": moves,
                "chips": migration,
            }
    for (mode, state), pairs in sorted(cohorts.items()):
        if state == "全部":
            records.extend(
                [mode, days[i], c, frames.get(days[i], {}).get("state")]
                for i, c in sorted(pairs)
            )
    today["continuation"] = continuation(observations)
    return today, replay(frames, days, cohorts), records, dict(availability)


def open_safe(data, day, previous, prior, emit):
    try:
        return opening(data, day, previous, prior, emit)
    except BAD:
        return {}, []


def chips(root, days, i, chip_reader, factors, emit):
    try:
        rows = volume_rows(root, days[i])[:5]
    except BAD:
        return []
    out = []
    for row in rows:
        code = row["code"]
        samples = []
        for d in days[max(0, i - 2) : i + 1]:
            try:
                a = chip_reader(root, d, code)
                if a["missing"] or a["fallback"] or a["window_turnover_warning"]:
                    raise ValueError
                peak = a["peak_price"] * factors[d][code] / factors[days[i]][code]
                samples.append((a["concentration_70_pct"], round(peak, 4)))
            except BAD:
                break
        label = None
        if len(samples) == 3:
            c0, c1, c2 = [p[0] for p in samples]
            p0, p1, p2 = [p[1] for p in samples]
            if None not in (c0, c1, c2, p0, p1, p2):
                contraction = (
                    "连续收敛"
                    if c0 > c1 > c2
                    else "连续发散"
                    if c0 < c1 < c2
                    else "震荡"
                )
                peak = (
                    "峰上移"
                    if p0 < p1 < p2
                    else "峰下移"
                    if p0 > p1 > p2
                    else "峰平移或反复"
                )
                label = contraction + "·" + peak
                emit("堆量·" + label, code)
        emit("堆量样本", code)
        out.append(
            [
                row["name"] + " " + code,
                len(samples),
                *(
                    [" → ".join(str(r[k]) for r in samples) for k in (0, 1)]
                    if label
                    else [None, None]
                ),
                label,
            ]
        )
    return out


def continuation(observations):
    rows = []
    for label in sorted({r[1] for r in observations}):
        group = [r for r in observations if r[1] == label]
        valid = [r for r in group if None not in r[2:]]
        dates = len({r[0] for r in valid})
        metrics = []
        for index in (2, 3):
            vals = [r[index] for r in valid]
            metrics.extend(
                [
                    round(100 * sum(v > 0 for v in vals) / len(vals), 1),
                    round(median(vals), 2),
                ]
                if dates >= 3 and len(vals) >= 5
                else [None, None]
            )
        rows.append([label, len(group), len(valid), dates, *metrics])
    return rows


def popularity(frames, days, hots):
    rows = []
    d = days[-1]
    for code, item in sorted(hots.get(d, {}).items(), key=lambda x: x[1]["rank"]):
        ranks = [hots.get(date, {}).get(code, {}).get("rank") for date in days[-6:]]
        price = frames.get(d, {}).get("pct", {}).get(code)
        label = None
        if None not in (*ranks[-2:], price):
            delta = ranks[-2] - ranks[-1]
            label = (
                "人气升、价格跌"
                if delta > 0 and price < 0
                else "人气降、价格涨"
                if delta < 0 and price > 0
                else "未见反向"
            )
        rows.append(
            [
                item["name"] + " " + code,
                " → ".join(
                    str(rank) if rank else "榜外" if date in hots else "缺档"
                    for date, rank in zip(days[-6:], ranks, strict=True)
                ),
                price,
                label,
            ]
        )
    return rows
