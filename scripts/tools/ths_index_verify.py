"""同花顺一手概念 / 地域 / 特色指数 / 行业目录与成分只读核验 CLI。"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

from dotenv import load_dotenv

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))

from services.ths_index_verify import (
    TAGS,
    fetch_catalog,
    fetch_members,
    verify_concepts_against_tushare,
)
from utils.network_env import without_standard_http_proxy


def _build_registry():
    load_dotenv(SCRIPTS / ".env")
    from main import load_config, setup_providers
    reg = setup_providers(load_config())
    reg.initialize_all()
    return reg


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_cat = sub.add_parser("catalog", help="查询同花顺一手指数/板块目录")
    p_cat.add_argument("--tag", choices=(*TAGS, "all"), default="cn_concept")
    p_cat.add_argument("--keyword", default="", help="按名称或代码过滤")
    p_cat.add_argument("--json", action="store_true")

    p_mem = sub.add_parser("members", help="查询单只同花顺指数/板块成分股")
    p_mem.add_argument("--code", required=True, help="指数代码，如 886033.TI")
    p_mem.add_argument("--compare-tushare", action="store_true", help="与 Tushare 当日 ths_member 对账")
    p_mem.add_argument("--json", action="store_true")

    p_ver = sub.add_parser("verify-concepts", help="同花顺概念目录及成分与 Tushare 交叉对账")
    p_ver.add_argument("--codes", default="", help="逗号分隔的 .TI 概念代码，如 886033.TI,885959.TI")
    p_ver.add_argument("--json", action="store_true")

    args = parser.parse_args(argv)
    with without_standard_http_proxy():
        reg = _build_registry()
        if args.cmd == "catalog":
            res = fetch_catalog(reg, args.tag, keyword=args.keyword)
        elif args.cmd == "members":
            res = fetch_members(reg, args.code, compare_tushare=args.compare_tushare)
        else:
            codes = [c.strip() for c in args.codes.split(",") if c.strip()]
            res = verify_concepts_against_tushare(reg, codes=codes)

    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        if args.cmd == "catalog":
            for tag, blk in res["catalogs"].items():
                print(f"[{tag}] status={blk['status']} count={blk.get('count')}/{blk.get('total_count')}")
                for it in (blk.get("items") or [])[:15]:
                    print(f"  {it['thscode']}  {it['name']}")
        elif args.cmd == "members":
            print(f"[{res['code']}] status={res['status']} count={res.get('count')}")
            for it in (res.get("items") or [])[:20]:
                print(f"  {it['thscode']}  {it['name']}")
            comp = res.get("tushare_comparison")
            if comp:
                print("Tushare 对账:", json.dumps(comp, ensure_ascii=False))
        else:
            cc = res["catalog_comparison"]
            print(f"概念目录对账({res['trade_date']}): status={cc.get('status')} "
                  f"hithink={cc.get('hithink_count')} tushare={cc.get('tushare_count')} "
                  f"overlap={cc.get('overlap_count')} only_ht={cc.get('only_in_hithink_count')} "
                  f"only_ts={cc.get('only_in_tushare_count')} name_diffs={cc.get('name_diff_count')}")
            for c, mc in res["member_comparisons"].items():
                print(f"  [{c}] {json.dumps(mc, ensure_ascii=False)}")
    return 0 if res["status"] == "complete" else 2


if __name__ == "__main__":
    raise SystemExit(main())
