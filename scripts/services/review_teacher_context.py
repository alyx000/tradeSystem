"""Shared read-only teacher context; daily leaders defer it until after selection."""
from __future__ import annotations

from datetime import date as Date, timedelta

from db import queries as Q


def load_teacher_notes(conn, date: str) -> list[dict]:
    next_td = Q.get_next_trade_date(conn, date)
    note_end = next_td or (Date.fromisoformat(date) + timedelta(days=3)).isoformat()
    return [dict(row) for row in conn.execute(
        "SELECT n.*, t.name as teacher_name FROM teacher_notes n "
        "JOIN teachers t ON n.teacher_id = t.id "
        "WHERE n.date >= ? AND n.date < ? ORDER BY n.created_at DESC",
        (date, note_end),
    ).fetchall()]
