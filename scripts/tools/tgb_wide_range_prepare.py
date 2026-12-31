"""Apply the MA30 rule to the dated report scripts before they run."""

import argparse
import ast
from pathlib import Path
from datetime import date


RUNS = Path(__file__).resolve().parents[2] / "data/reports/tgb-wide-range/runs"
MARKER = "# wide-range MA30 rule"
GAP_IMPORT = """import sys
sys.path.insert(0, str(next(p for p in r.resolve().parents if p.name == 'runs').parents[3] / 'scripts'))
from tools.tgb_wide_range_factors import checked_listing_gaps, coverage_text
"""


def replace_once(text, old, new):
    if text.count(old) != 1:
        raise ValueError(f"未找到唯一的脚本锚点 {old.strip()}")
    return text.replace(old, new, 1)


def collection_script(text):
    # 保持完整截面原有调用顺序。遇到缺口才提前取一次证券名录，供核验和后续筛选共用。
    if "factor-raw-" in text:
        join = "  f=f.merge(af[['ts_code','adj_factor']],on='ts_code',how='left',validate='one_to_one')"
        check = """  if not set(f.ts_code) <= set(af.ts_code):
   from tools.tgb_wide_range_factors import complete_listing_factors, separate_listing_quotes
   if basic is None:
    basic=pd.DataFrame(call(reg,'get_stock_basic_list',T))
    basic.to_pickle(root/'basic.pkl')
   af=complete_listing_factors(d,f,af,basic,(hist,*frames),reg,receipt,root)
   matched=separate_listing_quotes(d,f,af,basic,(hist,*frames),root)
   listing_gaps[d]=set(f.ts_code)-set(matched.ts_code)
   f=matched
   af.to_pickle(root/('factor-raw-'+d+'.pkl'))
   pd.to_pickle(receipt,root/'source_receipt.pkl')
"""
        if "complete_listing_factors" not in text:
            loop = " for d in dates:"
            fetch = " basic=pd.DataFrame(call(reg,'get_stock_basic_list',T));"
            text = replace_once(text, loop, " basic=None\n listing_gaps={}\n" + loop)
            text = replace_once(text, fetch, " if basic is None:" + fetch + "\n ")
            text = replace_once(text, join, check + join)
            if "for code,g in a.groupby" in text:
                screen = "for code,g in a.groupby('ts_code'):"
                text = replace_once(text, screen, """latest.update(listing_gaps.get(T, set()))
reason['sample_insufficient'] += len(listing_gaps.get(T, set()))
""" + screen)
                text = text.replace("个开放日全市场行情，共{sum(len(f) for f in frames)}行，全部匹配同日复权因子",
                                    "个开放日全市场行情，原始{sum(map(len, frames))+sum(map(len, listing_gaps.values()))}行，"
                                    "联结后{sum(map(len, frames))}行，首日单列{sum(map(len, listing_gaps.values()))}行")
        elif text.count(check + join) != 1:
            raise ValueError("上市首日复权因子核验位置或版本不符")
    # 旧模板已有 MA30 标记也需要接入，必须在保存本期日线和筛选之前完成。
    bind = "a = align_for_run(a, receipt=receipt, folder=root)"
    if "daily.pkl" in text and bind not in text:
        if "align_beijing" in text or "align_for_run" in text:
            raise ValueError("存在其他版本的因子核验，须核对脚本")
        anchor = "a.to_pickle(root/'daily.pkl')"
        text = replace_once(text, anchor, "from tools.factor_cache import align_for_run\n" + bind + "\n" + anchor)
    if "complete_listing_factors" in text and "daily.pkl" in text and "carry_listing_quotes" not in text:
        anchor = "a.to_pickle(root/'daily.pkl')"
        text = replace_once(text, anchor, "from tools.tgb_wide_range_factors import carry_listing_quotes\n"
                            "carry_listing_quotes(a, hist, root, listing_gaps)\n" + anchor)
    if MARKER in text:
        if "ok=legacy_match and ma30_pass" not in text:
            raise ValueError("MA30规则标记与筛选不一致")
        return text
    text = replace_once(text, "\n ok=amp>=10", "\n legacy_match=amp>=10")
    text = replace_once(text, "\n screened.append(", """
 # wide-range MA30 rule
 # g already contains date-ordered, forward-adjusted OHLC.
 recent_closes = g.close.tail(30)
 close_ma30 = float(recent_closes.iloc[-1])
 valid_ma30 = len(recent_closes) == 30 and all(math.isfinite(p) and p > 0 for p in recent_closes)
 ma30 = math.fsum(recent_closes) / 30 if valid_ma30 else None
 ma30_pass = valid_ma30 and (close_ma30 >= ma30 or math.isclose(close_ma30, ma30, rel_tol=1e-12))
 ma30_fields = dict(close_qfq=close_ma30, ma30_qfq=ma30, ma30_pass=ma30_pass, legacy_match=legacy_match)
 ok=legacy_match and ma30_pass
 screened.append(""")
    text = replace_once(text, "\n reason['calculated']+=1", "\n screened[-1].update(ma30_fields)\n reason['calculated']+=1")
    text = replace_once(text, "\nx=pd.DataFrame(result)", "\n result[-1].update(ma30_fields)\nx=pd.DataFrame(result)")
    return replace_once(text, "columns=['code','name','amp5']", "columns=['code','name','amp5','close_qfq','ma30_qfq','ma30_pass','legacy_match']")


def finalization_script(text):
    if MARKER in text:
        if "收盘低于30日均线" not in text:
            raise ValueError("MA30规则标记与排除原因不一致")
        return text
    text = replace_once(text, "\n return '；'.join(reasons)", """
 # wide-range MA30 rule
 if not z.ma30_pass:
  reasons.append('MA30有效数据不足' if pd.isna(z.ma30_qfq) else '收盘低于30日均线')
 return '；'.join(reasons)""")
    return replace_once(text, "\np=r/'report.md';", """
ma30_only = s[s.legacy_match & ~s.ma30_pass]
lines += ['', f'[事实] 收盘须不低于含当日的近30根有效日线前复权收盘均值。其余条件通过但因MA30门槛被排除{len(ma30_only)}只。个股收盘、MA30及判断见full-screen.csv。',
          '[判断] MA30是额外筛选条件。原文的箱体边界与堆量起点成本支撑仍需单独核对。']
p=r/'report.md';""")


def verification_script(text):
    if "verification_history" in text or "daily.pkl" not in text:
        return text
    anchor = "T=a.trade_date.max()"
    return replace_once(text, anchor, "from tools.tgb_wide_range_factors import verification_history\n"
                        "a=verification_history(a)\n" + anchor)


def sector_script(text):
    # 同业涨跌幅无需复权。单列的新股也有真实涨跌幅，使用全量原始截面。
    old = "q=pd.read_pickle(r/('market-'+day+'.pkl'))"
    return text.replace(old, "q=pd.read_pickle(r/('quote-raw-'+day+'.pkl'))")


def recheck_script(text):
    """独立复算只排除已由原始附件重新验明的首日新股。"""
    if "factor-raw-" not in text or "checked_listing_gaps" in text:
        return text
    anchor = "assert q.index.is_unique"
    text = replace_once(text, anchor, GAP_IMPORT + """ipo_gaps = checked_listing_gaps(r, day, a)
q = q.drop(index=ipo_gaps)
""" + anchor)
    text = text.replace("'quotes',len(q),", "'quotes',len(q)+len(ipo_gaps),'matched',len(q),")
    return text.replace("len(set(b.index)-set(q.index))", "len(set(b.index)-set(q.index)-set(ipo_gaps))")


def _audit_coverage(text):
    if "factor-raw-" not in text or "checked_listing_gaps" in text:
        return text
    text = replace_once(text, "latest = set(q.ts_code)", GAP_IMPORT + """ipo_gaps = checked_listing_gaps(r, T, a)
latest = set(q.ts_code) | set(ipo_gaps)""")
    text = replace_once(text, "def status(code):",
                        "counts.update(dict.fromkeys(ipo_gaps, 1))\ndef status(code):\n"
                        "    if code in ipo_gaps:\n        return 'sample_insufficient'")
    text = replace_once(text, "目标日 {len(q)} 条行情与同日 {len(af)} 条唯一因子有效联结率100%",
                        "{coverage_text(ipo_gaps, len(q), len(af))}")
    receipt = "(r / 'verification.txt').write_text("
    return replace_once(text, receipt, """if ipo_gaps:
    assert not set(ipo_gaps).intersection(s.code) and not set(ipo_gaps).intersection(base.code)
    meta.update(status='partial', market_rows=len(latest), matched_rows=len(q),
                factor_coverage='partial', ipo_factor_gap_codes=','.join(ipo_gaps))
""" + receipt)


def audit_script(text, input_by):
    """Insert the presentation step after the run receipt exists and before the report is sealed."""
    text = _audit_coverage(text)
    marker = "# wide-range local report"
    if marker in text:
        calls = [line for line in text.splitlines() if line.startswith("finalize_local_report(_run, ")]
        if len(calls) != 1:
            raise ValueError("核对脚本的本地报告调用不完整")
        return replace_once(text, calls[0], f"finalize_local_report(_run, {input_by!r})")
    positions = []
    for statement in ast.parse(text).body:
        if not isinstance(statement, ast.Expr) or not isinstance(statement.value, ast.Call):
            continue
        target = statement.value.func
        if (isinstance(target, ast.Attribute) and target.attr in {"write_text", "write_bytes"}
                and isinstance(target.value, ast.BinOp) and isinstance(target.value.op, ast.Div)
                and isinstance(target.value.right, ast.Constant)):
            positions.append((target.value.right.value, statement.lineno, statement.end_lineno))
    receipts = [end for name, _, end in positions if name == "verification.txt"]
    seals = [start for name, start, _ in positions if name == "SHA256SUMS"]
    if len(receipts) != 1 or len(seals) != 1 or receipts[0] >= seals[0]:
        raise ValueError("找不到核对回执和封存之间的报告生成位置")
    hook = (
        marker + "\n"
        "import sys\n"
        "from pathlib import Path\n"
        "_run = Path(__file__).resolve().parent\n"
        "_runs = next(parent for parent in _run.parents if parent.name == 'runs')\n"
        "sys.path.insert(0, str(_runs.parents[3] / 'scripts'))\n"
        "from tools.tgb_wide_range_notify import finalize_local_report\n"
        f"finalize_local_report(_run, {input_by!r})\n"
    )
    lines = text.splitlines(keepends=True)
    lines.insert(receipts[0], hook)
    return "".join(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-date", required=True, type=date.fromisoformat)
    parser.add_argument("--input-by", required=True)
    parser.add_argument("--audit-only", action="store_true", help="采集后、封存前准备当期核对脚本")
    parser.add_argument("--retry-dir", type=Path, help="本运行日期下的补采子目录")
    args = parser.parse_args()
    run = RUNS / args.run_date.isoformat()
    if args.retry_dir is not None:
        child = (run / args.retry_dir).resolve()
        if args.retry_dir.is_absolute() or ".." in args.retry_dir.parts or run.resolve() not in child.parents:
            parser.error("补采子目录必须在同一运行日期内")
        run = child
    started = ("collect.log", "attempts.txt", "source_receipt.pkl", "daily.pkl", "screened.pkl",
               "report.md", "verification.txt", "SHA256SUMS")
    if not args.input_by.strip() or (run / "SHA256SUMS").exists():
        parser.error("须提供请求者且日期目录尚未封存")
    audit = run / "audit-run.py"
    if args.audit_only:
        scripts = {}
    else:
        if any((run / name).exists() for name in started):
            parser.error("仅可为未开始采集的日期准备筛选脚本")
        scripts = {run / "collect.py": collection_script, run / "finalize.py": finalization_script}
        for name, transform in (("verify.py", verification_script), ("sector-evidence.py", sector_script)):
            if (run / name).is_file():
                scripts[run / name] = transform
    if audit.exists() or args.audit_only:
        scripts[audit] = lambda text: audit_script(text, args.input_by)
    recheck = run / "screen-recheck.py"
    if recheck.exists() and not (run / "screen-recheck.txt").exists():
        scripts[recheck] = recheck_script
    updated = {path: transform(path.read_text()) for path, transform in scripts.items()}
    for path, content in updated.items():
        compile(content, str(path), "exec")
    for path, content in updated.items():
        if path.read_text() != content:
            path.write_text(content)
    print(f"宽幅震荡脚本已准备 {run.name} input_by={args.input_by}")


if __name__ == "__main__":
    main()
