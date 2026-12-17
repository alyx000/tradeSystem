"""Archive 开盘啦 避雷啦 exports and incremental UI timeline events locally."""
import argparse
import re
import sys
from datetime import date, datetime
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import BadZipFile

from openpyxl import load_workbook

from kaipanla_daily import archive_lock, save, seal, write_csv
from kaipanla_evidence import SHANGHAI, digest, read, require, shanghai, verify_manifest

ROOT = Path(__file__).resolve().parents[2] / "data/reports/kaipanla-daily/risk"
EVENT = ["event_date", "action", "name", "code", "tag"]
STOCK = ["name", "code", "category", "reason"]
MANIFEST = "artifact-sha256.txt"


def day(value):
    require(date.fromisoformat(value).isoformat() == value, "日期须为 YYYY-MM-DD")
    return value


def read_book(raw, source):
    book = load_workbook(BytesIO(raw), read_only=True, data_only=True)
    try:
        require(len(book.worksheets) == 1, "工作表数量改变，请核查")
        rows = iter(book.active.values)
        title = str(next(rows, ("",))[0]).strip()
        require(title == "开盘啦——避雷啦潜在风险股票" + source.replace("-", "."), "表内标题或来源日期不符")
        header = next((r for r in rows if any(r)), ())
        require(tuple(header) == ("股票名称", "股票代码", "预警类别", "细分类别"), "名单列名不符")
        parsed = {}
        for row in rows:
            if not any(row):
                continue
            name, code, category, reason = [str(c or "").strip() for c in row]
            key = code, category, reason
            require(name and re.fullmatch(r"[0-9]{6}", code) and reason and category in {"ST预警", "退市预警"},
                    "缺少名称、六位代码或风险类别")
            require(key not in parsed, f"预警身份重复 {key}")
            parsed[key] = dict(zip(STOCK, [name, code, category, reason]))
        require({r["category"] for r in parsed.values()} == {"ST预警", "退市预警"}, "两类名单未核齐")
        return list(parsed.values())
    finally:
        book.close()


def load_day(folder):
    verify_manifest(folder, MANIFEST, {"receipt.md", "timeline.csv", "events.csv"})
    info = dict(line.split("=", 1) for line in (folder / "receipt.md").read_text().splitlines() if "=" in line)
    require(info["observed_date"] == folder.name and info["status"] == "complete", "避雷啦验收记录错位")
    source_folder = folder.parent / day(info["snapshot_day"])
    verify_manifest(source_folder, MANIFEST, {"risks.csv", "source.xlsx"})
    require(info["snapshot_sha256"] == digest(source_folder / "source.xlsx"), "基线哈希不匹配")
    return info


def previous(root, fact):
    folders = sorted(p for p in root.glob("????-??-??") if p.is_dir() and p.name < fact)
    if not folders:
        return {}, []
    folder = folders[-1]
    info = load_day(folder)
    anchor = [r for r in read(folder / "timeline.csv") if r["event_date"] == info["latest_event"]]
    require(anchor, "上次增量边界缺失")
    return info, anchor


def event_key(row):
    return row["event_date"], row["action"], row["name"]


def parse_events(text, fact):
    result = {}
    for line in text.splitlines():
        if not line.strip():
            continue
        parts = [v.strip() for v in line.split("|")]
        require(len(parts) == len(EVENT), "每行应为 事件日|新加入预警或新移除预警|名称|代码|角标")
        dt, action, name, code, tag = parts
        require(day(dt) <= fact and action in {"新加入预警", "新移除预警"} and name not in {"", "--"}
                and (not code or re.fullmatch("[0-9]{6}", code)), "时间线日期、名称、方向或代码无效")
        row = dict(zip(EVENT, parts))
        key = event_key(row)
        require(key not in result or result[key] == row, f"时间线重复且冲突 {key}")
        result[key] = row
    require(result, "未读到时间线，不能视为无变动")
    return result


def changes(prior, current):
    def index(rows):
        return {(r["code"], r["category"], r["reason"]): r for r in rows}
    old, new = index(prior), index(current)
    for label, a, b in (("新增", new, old), ("移除", old, new)):
        for key in sorted(a.keys() - b.keys()):
            yield dict(action=label, **a[key])


def verify_counts(rows, counts):
    actual = {}
    for dt, action, _ in rows:
        actual.setdefault(dt, [0, 0])[int(action == "新移除预警")] += 1
    expected = ",".join(f"{dt}:{actual[dt][0]}/{actual[dt][1]}" for dt in sorted(actual, reverse=True))
    require(counts == expected, "必须按屏幕逐日清点新增和移除数，核到完整重叠日")


def check_overlap(rows, anchor):
    seen = set()
    for old in anchor:
        key = event_key(old)
        by_code = [k for k, r in rows.items() if old["code"] and k[:2] == key[:2] and r["code"] == old["code"]]
        require(len(by_code) <= 1, "同一代码有多个名称，须复核")
        match = by_code[0] if by_code else key
        row = rows.get(match)
        require(row and match not in seen and (not old["code"] or not row["code"] or row["code"] == old["code"]),
                f"未覆盖上次完整事件日或身份冲突 {key}")
        seen.add(match)
        if not row["code"]:
            row["code"] = old["code"]
    codes = [(k[:2], r["code"]) for k, r in rows.items() if r["code"]]
    require(len(codes) == len(set(codes)), "时间线同日同向代码重复")
    return seen


def staged_text(path):
    chunks = []
    for file in sorted(path.glob("*.txt")):
        raw = file.read_bytes()
        require(sha256(raw).hexdigest() == file.stem, "待续批次哈希异常")
        chunks.append(raw.decode().split("\n", 1)[1])
    return "".join(chunks)


def record(root, fact, observed, source, text, actor, xlsx=None, *, counts="", partial=False):
    require(day(source) <= day(fact) == shanghai(observed).date().isoformat(), "读取日、表格日错位")
    require(actor.strip() and len(actor.splitlines()) == 1, "请求者无效")
    root.mkdir(parents=True, exist_ok=True)
    with archive_lock(root):
        folder = root / fact
        if folder.exists():
            return load_day(folder)
        require(not any(p.name > fact for p in root.glob("????-??-??") if p.is_dir()), "不能逆序重写历史")
        prior, anchor = previous(root, fact)
        staging = root / ".staging" / fact / source
        require(text.strip(), "不能用空输入验收断点")
        if prior:
            require(source >= prior["source_date"], "来源表日期回退")
        combined = staged_text(staging) + text.strip() + "\n"
        rows = parse_events(combined, fact)
        if partial:
            staging.mkdir(parents=True, exist_ok=True)
            payload = f"{observed} {actor} {source}\n{text.strip()}\n"
            save(staging / (sha256(payload.encode()).hexdigest() + ".txt"), payload)
            return {"status": "partial", "captured": len(rows)}
        verify_counts(rows, counts)
        old = check_overlap(rows, anchor)
        if not prior:
            require(min(k[0] for k in rows) <= source, "首次需核至导出表当日或更早的完整日期")
        edge = prior.get("latest_event", source)
        timeline = sorted(rows.values(), key=lambda v: v["event_date"], reverse=True)
        events = [r for r in timeline if r["event_date"] > edge or
                  (r["event_date"] == edge and (prior or edge == fact) and event_key(r) not in old)]
        refresh = source != prior.get("source_date")
        if prior:
            stocks = read(root / prior["snapshot_day"] / "risks.csv")
        if refresh or xlsx:
            require(xlsx and source.replace("-", ".") in xlsx.name, "首次或新版须提供同日期的原始导出文件")
            raw = xlsx.read_bytes()
            updated = read_book(raw, source)
            if not refresh:
                require(updated == stocks, "同版表内容变化，待核实修订")
        with TemporaryDirectory(dir=root) as scratch:
            out = Path(scratch) / "capture"
            out.mkdir()
            if refresh:
                (out / "source.xlsx").write_bytes(raw)
                write_csv(out / "risks.csv", updated, STOCK)
                if prior:
                    write_csv(out / "changes.csv", changes(stocks, updated), ["action", *STOCK])
                stocks = updated
            write_csv(out / "timeline.csv", timeline, EVENT)
            write_csv(out / "events.csv", events, EVENT)
            info = dict(status="complete", observed_date=fact, observed_at=observed, input_by=actor,
                        previous=prior.get("observed_date", ""), counts=counts, latest_event=timeline[0]["event_date"],
                        source_date=source, snapshot_day=fact if refresh else prior["snapshot_day"],
                        snapshot_sha256=digest(out / "source.xlsx") if refresh else prior["snapshot_sha256"],
                        risk_rows=len(stocks), stocks=len({r["code"] for r in stocks}),
                        added=sum(r["action"] == "新加入预警" for r in events),
                        removed=sum(r["action"] == "新移除预警" for r in events))
            save(out / "receipt.md", "# 开盘啦避雷啦 · 本地增量\n\n" +
                 "".join(f"{k}={v}\n" for k, v in info.items()))
            seal(out)
            out.rename(folder)
        return load_day(folder)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    subs = parser.add_subparsers(dest="action", required=True)
    status = subs.add_parser("status")
    update = subs.add_parser("record")
    for sub in (status, update):
        sub.add_argument("--date", required=True)
    update.add_argument("--source-date", required=True)
    update.add_argument("--observed-at", required=True)
    update.add_argument("--input-by", required=True)
    update.add_argument("--snapshot", type=Path)
    update.add_argument("--counts", default="", help="时间线逐日加入/移除数，格式 YYYY-MM-DD:1/0,YYYY-MM-DD:0/1")
    update.add_argument("--partial", action="store_true")
    try:
        args = parser.parse_args()
        fact = day(args.date)
        require(fact <= datetime.now(SHANGHAI).date().isoformat(), "不能采未来日期")
        if args.action == "status":
            if (ROOT / fact).exists():
                print(load_day(ROOT / fact))
            else:
                last, anchor = previous(ROOT, fact)
                print("previous", last, "required_overlap", anchor)
                for staged in (ROOT / ".staging" / fact).glob("????-??-??"):
                    print("partial", staged.name, staged_text(staged))
        else:
            info = record(ROOT, fact, args.observed_at, args.source_date, sys.stdin.read(),
                          args.input_by, args.snapshot, counts=args.counts, partial=args.partial)
            print(info)
            if info["status"] == "complete" and fact == datetime.now(SHANGHAI).date().isoformat():
                # 先封存独立归档，再更新本机展示。选股直接校验原件，不依赖此页。
                try:
                    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
                    from tools.selection_risk import refresh_local_report

                    refresh_local_report(fact)
                except (ImportError, OSError, ValueError, KeyError, TypeError) as exc:
                    print(f"避雷啦已归档，选股核对页更新失败 {type(exc).__name__}", file=sys.stderr)
    except (OSError, ValueError, KeyError, BadZipFile) as exc:
        print(f"避雷啦未通过 {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
