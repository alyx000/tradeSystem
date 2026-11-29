"""从同一指数、同一东财5分钟来源找回本次观察之前已经取得的同窗金额。"""
from datetime import date, datetime, timedelta

from services.intraday_monitor.guards import shanghai_now
from .bar_archive import ENDS, load_archive
from .core import calendar_basis, checked_window_total, compare_window, money
from .receipt_baseline import read_slot
from .rules import INDEX_NAMES, INDEX_VOLUME_GROWTH


class ArchiveFallback:
    def __init__(self, root, as_of, *, db_path=None):
        self.root = root
        self.as_of = shanghai_now(as_of)
        self.db_path = db_path
        self.days = {}
        self.calendars = {}
        self.receipts = {}

    def read_day(self, day):
        if day not in self.days:
            path = self.root / f"{day}.json"
            try:
                archive = load_archive(path, day)
                if (archive.get("source") != "eastmoney:index_5min" or archive.get("amount_unit") != "CNY"
                        or archive.get("timezone") != "Asia/Shanghai" or archive.get("bar_time") != "收盘时刻"):
                    archive = {}
                self.days[day] = archive
            except (OSError, TypeError, ValueError, AttributeError):
                self.days[day] = {}
        return self.days[day]

    def _calendar(self, day):
        if day not in self.calendars:
            self.calendars[day] = calendar_basis(day, self.db_path)
        return self.calendars[day]

    def _daily_bar(self, code, day, label):
        item = self.read_day(day).get("indices", {}).get(code, {})
        if item.get("name") != INDEX_NAMES[code]:
            return None
        stamp = f"{day} {label}"
        conflict = item.get("conflicts", {}).get(label)
        if conflict is not None:
            try:
                recorded = datetime.fromisoformat(conflict["captured_at"])
            except (TypeError, KeyError, ValueError):
                recorded = None
            if recorded is None or recorded.tzinfo is None or recorded <= self.as_of:
                raise ValueError(f"同源日档原值有冲突：{stamp}")
        saved = item.get("bars", {}).get(label)
        if saved is None:
            return None
        taken = datetime.fromisoformat(saved["captured_at"])
        closed = datetime.fromisoformat(stamp).replace(tzinfo=self.as_of.tzinfo)
        if taken.tzinfo is None or not closed <= taken <= self.as_of:
            return None
        return {"trade_time": stamp, "captured_at": taken.isoformat(), "amount": str(money(saved["amount"])),
                "amount_unit": "CNY", "archive": f"ohlcv-5m/{day}.json"}

    def _receipts_at(self, day, label, rule, period=5):
        key = (day, label, rule, period)
        if key not in self.receipts:
            status, previous = self._calendar(day)
            self.receipts[key] = (read_slot(self.root.parent / day, day, label, previous, self.as_of, rule, period)
                                  if status == "complete" else ({}, set()))
        return self.receipts[key]

    def compare(self, code, period, end, previous, live, primary_error, rule):
        labels = [(end-timedelta(minutes=offset)).strftime("%H:%M") for offset in range(0, period, 5)]
        live_rows = {row["trade_time"]: row for row in live}
        rows, evidence = [], []
        whole = None
        used_whole = False
        live_current = False
        # 先核实当天原值。缺了当窗成交额，前日回执无法独立构成比较。
        for day in (end.date().isoformat(), previous):
            if day == previous and period == 15:
                totals, conflicts = self._receipts_at(day, end.strftime("%H:%M"), rule, period=15)
                if code in conflicts:
                    raise ValueError(f"同源上日15分钟整窗回执有冲突：{day} {end:%H:%M}")
                whole = totals.get(code)
            for label in labels:
                stamp = f"{day} {label}"
                archived = self._daily_bar(code, day, label)
                receipt = None
                if day == previous:
                    receipts, conflicts = self._receipts_at(day, label, rule)
                    if code in conflicts:
                        raise ValueError(f"同源历史回执金额冲突：{stamp}")
                    receipt = receipts.get(code)
                amounts = {money(row["amount"]) for row in (live_rows.get(stamp), archived, receipt)
                           if row is not None}
                if len(amounts) > 1:
                    raise ValueError(f"实时与同源日档或回执金额冲突：{stamp}")
                row = live_rows.get(stamp)
                if row is None:
                    use = archived or receipt
                    if use is None:
                        if day == previous and whole is not None:
                            used_whole = True
                            continue
                        raise ValueError(f"无当时可用的同源日档或回执：{stamp}")
                    evidence.append(use)
                    row = {"ts_code": code, "trade_time": stamp, "period_minutes": 5,
                           "amount": use["amount"], "amount_unit": "CNY"}
                elif day != previous:
                    live_current = True
                rows.append(row)
        result = compare_window(code, period, end, previous, rows, rule=rule,
                                previous_window_amount=whole["amount"] if whole is not None else None)
        archive_only = not live_current if used_whole else len(evidence) == len(rows)
        result["data_origin"] = {"kind": "archive_only" if archive_only else "live_and_archive",
                                 "primary_error": primary_error, "archive_rows": evidence}
        if used_whole:
            result["data_origin"]["previous_window_receipt"] = whole
        return result

    def baseline_coverage(self, day, rule=INDEX_VOLUME_GROWTH):
        """只读核算下一开放日可复用的五分钟与十五分钟分母。"""
        status, _ = self._calendar(day) if date.fromisoformat(day) <= self.as_of.date() else ("future_date", None)
        fields = ("expected_5m", "available_5m", "archive_5m", "receipt_5m", "overlap_agree_5m",
                  "conflicts_5m", "zero_5m", "missing_5m", "expected_15m", "available_15m",
                  "from_5m_15m", "receipt_15m", "overlap_agree_15m", "conflicts_15m", "zero_15m", "missing_15m")
        summary = {"trade_date": day, "as_of": self.as_of.isoformat(), "status": status,
                   **dict.fromkeys(fields), "by_index": {}}
        if status != "complete":
            return summary
        by_index = summary["by_index"]
        for code in rule.codes:
            counts = dict.fromkeys(fields, 0)
            by_index[code] = counts
            counts["expected_5m"] = len(ENDS)
            native, conflicted = {}, set()
            for label in ENDS:
                receipts, conflicts = self._receipts_at(day, label, rule)
                receipt = receipts.get(code) if code not in conflicts else None
                counts["receipt_5m"] += int(receipt is not None)
                try:
                    archived = self._daily_bar(code, day, label)
                except (ValueError, TypeError, AttributeError, KeyError, OverflowError):
                    counts["conflicts_5m"] += 1
                    conflicted.add(label)
                    continue
                counts["archive_5m"] += int(archived is not None)
                if code in conflicts:
                    counts["conflicts_5m"] += 1
                    conflicted.add(label)
                    continue
                if archived and receipt:
                    if money(archived["amount"]) != money(receipt["amount"]):
                        counts["conflicts_5m"] += 1
                        conflicted.add(label)
                        continue
                    counts["overlap_agree_5m"] += 1
                value = archived or receipt
                if value is not None:
                    native[label] = money(value["amount"])
                    field = "available_5m" if native[label] > 0 else "zero_5m"
                    counts[field] += 1
            counts["missing_5m"] = counts["expected_5m"] - counts["available_5m"]
            if 15 in rule.periods:
                self._count_fifteen(counts, day, code, rule, native, conflicted)
        summary.update({key: sum(counts[key] for counts in by_index.values()) for key in fields})
        if summary["missing_5m"] or summary["missing_15m"]:
            summary["status"] = "partial"
        return summary

    def _count_fifteen(self, counts, day, code, rule, native, conflicted):
        for start in range(0, len(ENDS), 3):
            labels = ENDS[start:start + 3]
            counts["expected_15m"] += 1
            rows, conflicts = self._receipts_at(day, labels[-1], rule, period=15)
            whole = money(rows[code]["amount"]) if code in rows and code not in conflicts else None
            parts = [native.get(label) for label in labels]
            complete = None not in parts
            counts["from_5m_15m"] += int(complete and sum(parts) > 0)
            counts["receipt_15m"] += int(whole is not None and whole > 0)
            if code in conflicts or conflicted.intersection(labels):
                counts["conflicts_15m"] += 1
                continue
            try:
                total = checked_window_total(parts, whole)
            except ValueError:
                counts["conflicts_15m"] += 1
                continue
            if total is not None:
                counts["available_15m" if total > 0 else "zero_15m"] += 1
                counts["overlap_agree_15m"] += int(complete and whole is not None and total > 0)
        counts["missing_15m"] = counts["expected_15m"] - counts["available_15m"]
