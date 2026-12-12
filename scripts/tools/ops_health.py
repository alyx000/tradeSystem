"""本机运行健康。默认只读，--repair 只使用受限单接口服务。"""
import argparse
from datetime import date
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from ingest.operations import overview, repair


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--date", required=True)
    parser.add_argument("--repair", action="store_true")
    parser.add_argument("--input-by")
    args = parser.parse_args(argv)
    try:
        if date.fromisoformat(args.date).isoformat() != args.date:
            raise ValueError
    except ValueError:
        parser.error("日期须为 YYYY-MM-DD")
    if args.repair and not (args.input_by or "").strip():
        parser.error("--repair 要求 --input-by")
    view = overview(args.date, post_only=args.repair)
    if not args.repair:
        payload = view
    elif view["gate"]:
        payload = dict(status="blocked", reason=view["gate"], attempts=[], after=view)
    elif not any(not issue["hold"] for issue in view["coverage"]["issues"]):
        status = "ok" if view["coverage"]["status"] == "稳定" else "partial"
        payload = dict(status=status, attempts=[], after=view)
    else:
        from main import load_config, setup_providers
        from services.ingest_service import IngestService
        from utils.network_env import without_standard_http_proxy
        with without_standard_http_proxy():
            registry = setup_providers(load_config())
            registry.initialize_all()
            payload = repair(args.date, args.input_by.strip(), IngestService(registry=registry, repair_only=True))
    print(json.dumps(payload, ensure_ascii=False))
    if args.repair:
        return 0 if payload["status"] == "ok" else 2
    return 0 if view["coverage"] and view["jobs"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
