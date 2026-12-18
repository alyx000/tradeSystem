"""在新批次缓存组装脚本写盘前接入共用因子核验，不改已生成的缓存或回执。"""
import argparse
from datetime import date
from pathlib import Path


RUNS = Path(__file__).resolve().parents[2] / "data/reports/volume-buildup/runs"


def prepare(folder):
    path = folder / "assemble_cache.py"
    if (path.is_symlink() or folder.is_symlink() or
            any((folder / n).exists() for n in ("cache/daily.pkl", "report.json", "run-receipt.json"))):
        raise ValueError("只可准备尚未组装的新批次")
    text = path.read_text(encoding="utf-8")
    hook = ("import sys\nsys.path.insert(0, str(root / 'scripts'))\n"
            "from tools.factor_cache import align_for_run\n"
            "factor_checks = []\n"
            "daily = align_for_run(daily, receipt=factor_checks, folder=Path(__file__).resolve().parent)\n")
    anchor = "assert sha(history_path) == history_hash"
    proof = "provenance = dict("
    if text.count(proof) != 1 or text.find(proof) <= text.find(anchor):
        raise ValueError("找不到组装后的来源收据")
    if text.count(anchor) != 1 or text.index(anchor) < text.index("daily = pd.concat("):
        raise ValueError("找不到组装后、写入前的唯一历史缓存校验位置")
    if hook + anchor in text and proof + "factor_checks=factor_checks, " in text:
        return
    if "align_beijing" in text or "align_for_run" in text:
        raise ValueError("存在其他版本的因子核验，须核对脚本")
    updated = text.replace(anchor, hook + anchor).replace(proof, proof + "factor_checks=factor_checks, ")
    compile(updated, str(path), "exec")
    path.write_text(updated, encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-date", required=True, type=date.fromisoformat)
    parser.add_argument("--input-by", required=True)
    args = parser.parse_args()
    if not args.input_by.strip():
        parser.error("必须提供请求者")
    prepare(RUNS / args.run_date.isoformat())
    print(f"已核对堆量因子接入 {args.run_date} input_by={args.input_by}")
