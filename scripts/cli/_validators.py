"""Shared argparse validators for scripts/cli/ command modules."""
from __future__ import annotations

import argparse
from datetime import date
import re

_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def positive_int(raw: str, *, message: str = "必须为正整数") -> int:
    try:
        value = int(raw)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(message) from exc
    if value <= 0:
        raise argparse.ArgumentTypeError(message)
    return value


def positive_int_en(raw: str) -> int:
    return positive_int(raw, message="must be a positive integer")


def strict_iso_date(raw: str, *, message: str = "日期必须为 YYYY-MM-DD") -> str:
    try:
        parsed = date.fromisoformat(raw)
    except (TypeError, ValueError) as exc:
        raise argparse.ArgumentTypeError(message) from exc
    if parsed.isoformat() != raw:
        raise argparse.ArgumentTypeError(message)
    return raw


def iso_date_regex(value: str) -> str:
    if not _ISO_DATE_RE.match(value):
        raise argparse.ArgumentTypeError(f"日期须为 YYYY-MM-DD 格式: {value!r}")
    try:
        return date.fromisoformat(value).isoformat()
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"非法日期: {value!r}") from exc
