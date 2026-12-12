"""周度综合复盘只读预聚合 CLI：关联手动复盘档案与本地 trade.db 事实层。"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from services.handwritten_review import DEFAULT_ARCHIVE
from services.weekly_handwritten_audit import DEFAULT_DB, build_weekly_audit, render_markdown_summary


def _atomic_write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", prefix=f".{path.name}.", dir=path.parent, delete=False
    ) as handle:
        temp = Path(handle.name)
        handle.write(content)
    try:
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--start-date", required=True, help="周起始日期 YYYY-MM-DD")
    parser.add_argument("--end-date", required=True, help="周结束日期 YYYY-MM-DD")
    parser.add_argument("--db-path", type=Path, default=DEFAULT_DB, help="只读 SQLite 路径")
    parser.add_argument("--archive-dir", type=Path, default=DEFAULT_ARCHIVE, help="手写/手动复盘档案目录")
    parser.add_argument("--format", choices=("json", "markdown"), default="json", help="输出格式")
    parser.add_argument("--output", type=Path, default=None, help="可选：原子写入文件路径")
    args = parser.parse_args(argv)

    try:
        audit = build_weekly_audit(
            args.start_date,
            args.end_date,
            db_path=args.db_path,
            archive_dir=args.archive_dir,
        )
    except (ValueError, OSError, KeyError, TypeError) as exc:
        print(json.dumps({"status": "source_failed", "error": str(exc)}, ensure_ascii=False))
        return 2

    rendered = (
        json.dumps(audit, ensure_ascii=False, indent=2) + "\n"
        if args.format == "json"
        else render_markdown_summary(audit)
    )
    if args.output is not None:
        _atomic_write(args.output, rendered)
        print(json.dumps({"status": audit["status"], "output": str(args.output.resolve())}, ensure_ascii=False))
    else:
        print(rendered, end="")
    return 0 if audit["status"] in ("complete", "partial", "skipped") else 2


if __name__ == "__main__":
    raise SystemExit(main())
