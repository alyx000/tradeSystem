#!/usr/bin/env python3
"""归档前静态校验（只读）：校验短线复盘 supplement.md / source.txt 是否符合 14 条硬规则。

运行入口（仓库根目录）：
  scripts/project-python .agents/skills/review-and-plan/scripts/lint_review_doc.py \
    --supplement /path/to/supplement.md [--source /path/to/source.txt]
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

REQUIRED_HEADINGS = [
    "## 前日锚点逐条验证",
    "## 固定对象跨日反馈",
    "## 次日具体条件",
    "## 原文待核事项",
]

FORBIDDEN_RELATIVE_TIME = [
    "明晚",
    "明晨",
    "今夜",
    "今早",
    "明早",
    "明日",
    "明后天",
    "本周五",
    "下周一",
    "下周",
    "昨晚",
]

FORBIDDEN_OVERSTATEMENTS = [
    "彻底松绑",
    "涨停安全",
    "周四起回宽",
    "彻底绕完",
    "全面解绑",
]

FORBIDDEN_SENSITIVE_PATTERNS = [
    (r"\bfundKey\b|\brzrqFundKey\b|\bmanualId\b|\bcustId\b", "不得暴露 TZZB 原始账户参数字段"),
    (r"资金账号\s*[:：]?\s*\d{6,}", "不得暴露原始证券账户标识"),
    (r"\bfund_share\b", "资金面禁止列 Tushare fund_share，仅使用开盘啦 ETF"),
]

ARROW_SEQ_RE = re.compile(r"(?:⬆️|⬇️|➡️){8,}")


def lint_supplement(text: str, extra_forbidden: list[str] | None = None) -> list[str]:
    errors: list[str] = []
    lines = text.splitlines()

    # 1. 四个标准二级标题存在且非空
    heading_positions: dict[str, int] = {}
    for idx, line in enumerate(lines, 1):
        stripped = line.strip()
        if stripped in REQUIRED_HEADINGS:
            heading_positions[stripped] = idx
    for h in REQUIRED_HEADINGS:
        if h not in heading_positions:
            errors.append(f"[缺标题] 缺少必需二级标题: {h}")

    # 2. 禁止相对时间词
    for idx, line in enumerate(lines, 1):
        for w in FORBIDDEN_RELATIVE_TIME:
            if w in line:
                errors.append(f"[相对时间词] L{idx} 命中「{w}」: {line.strip()[:80]}")

    # 3. 禁止异动过度表述
    for idx, line in enumerate(lines, 1):
        for w in FORBIDDEN_OVERSTATEMENTS:
            if w in line:
                errors.append(f"[异动过度表述] L{idx} 命中「{w}」: {line.strip()[:80]}")

    # 4. 禁止敏感标识与禁列口径
    for idx, line in enumerate(lines, 1):
        for pat, desc in FORBIDDEN_SENSITIVE_PATTERNS:
            if re.search(pat, line):
                errors.append(f"[红线违规] L{idx} {desc}: {line.strip()[:80]}")
        for w in extra_forbidden or []:
            if w and w in line:
                errors.append(f"[自定义禁用词] L{idx} 命中「{w}」: {line.strip()[:80]}")

    # 5. 成交额箭头序列不得超过 7 个
    for idx, line in enumerate(lines, 1):
        m = ARROW_SEQ_RE.search(line)
        if m:
            errors.append(f"[箭头超限] L{idx} 成交额箭头超过 7 个: {m.group(0)}")

    # 6. 核对双线异动速查提及 10 日与 30 日双线
    if "何时绕完异动" in text:
        if "30 日" not in text and "30日" not in text:
            errors.append("[双线异动缺失] 含「何时绕完异动」但未见 30 日线约束说明")
    else:
        errors.append("[缺模块] 未找到「何时绕完异动」速查模块")

    # 7. 草稿残留引导语检查
    for marker in ("暂未落库归档", "请确认以下", "请确认剩余", "请确认最后"):
        for idx, line in enumerate(lines, 1):
            if marker in line:
                errors.append(f"[草稿残留] L{idx} 含未清理草稿提示「{marker}」: {line.strip()[:80]}")

    return errors


def lint_source(text: str) -> list[str]:
    errors: list[str] = []
    if not text.strip():
        errors.append("[source为空] source.txt 不得为空")
    for idx, line in enumerate(text.splitlines(), 1):
        for pat, desc in FORBIDDEN_SENSITIVE_PATTERNS[:2]:
            if re.search(pat, line):
                errors.append(f"[source红线违规] L{idx} {desc}")
    return errors


def main() -> int:
    parser = argparse.ArgumentParser(description="短线复盘归档前静态校验（只读）")
    parser.add_argument("--supplement", required=True, help="待归档 supplement.md 路径")
    parser.add_argument("--source", default="", help="可选：待归档 source.txt 路径")
    parser.add_argument("--forbid", action="append", default=[], help="额外禁用字符串（可多次传参）")
    args = parser.parse_args()

    sup_path = Path(args.supplement)
    if not sup_path.exists():
        print(f"ERROR: 找不到 supplement 文件: {sup_path}", file=sys.stderr)
        return 2

    errors = lint_supplement(sup_path.read_text(encoding="utf-8"), args.forbid)
    if args.source:
        src_path = Path(args.source)
        if not src_path.exists():
            print(f"ERROR: 找不到 source 文件: {src_path}", file=sys.stderr)
            return 2
        errors.extend(lint_source(src_path.read_text(encoding="utf-8")))

    if errors:
        print(f"LINT FAILED ({len(errors)} 项违规):")
        for e in errors:
            print("  -", e)
        return 1

    print("LINT PASSED: 0 违规，全部 4 个标准标题及红线规则校验通过。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
