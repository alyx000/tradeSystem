"""采集底座服务：围绕接口注册表和原始事实层审计。"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta
import hashlib
import json
from sqlite3 import Connection
from typing import Any
from uuid import uuid4

from contextlib import closing
from db.connection import get_db, get_readonly_connection
from ingest.coverage import audit
from ingest.health import failure_group, summarize_health
from ingest.projections import ENTITY_INTERFACES, fact_entities, market_snapshot, snapshot_key
from db.migrate import migrate
from ingest.labels import (
    bool_label,
    error_type_label,
    health_status_label,
    health_status_reason,
    provider_label,
    remediation_hint,
    restriction_label,
    restriction_reason,
    retryable_label,
    short_interface_meaning,
    stage_label,
    status_label,
)
from ingest.registry import get_interface, list_interfaces
from providers.base import DataResult
from providers.raw_payload_meta import build_compact_source_meta


_INACTIVE_RUN = "采集批次已结束或启动时间变化，未保存本次结果"


# 错误记录里的日期和阶段必须能回指原失败批次。早期记录允许没有 target_date。
_MATCHING_FAILURE = """
    EXISTS (
        SELECT 1 FROM ingest_runs AS original
        WHERE original.run_id = ingest_errors.run_id
          AND original.status = 'failed'
          AND original.interface_name = ingest_errors.interface_name
          AND original.stage = ingest_errors.stage
          AND original.biz_date = ingest_errors.biz_date
          AND (original.target_date IS NULL OR original.target_date = ingest_errors.biz_date)
    )
"""


def _can_retry(group: dict[str, Any]) -> bool:
    interface = get_interface(group["interface_name"])
    if not interface or interface["stage"] != group["stage"]:
        return False
    try:
        return date.fromisoformat(group["biz_date"]).isoformat() == group["biz_date"]
    except (TypeError, ValueError):
        return False


def _retry_day_matches(interface: dict[str, Any], row: Any, day: str) -> bool:
    if not isinstance(row, dict):
        return False
    name = interface["interface_name"]
    dates = (day, day.replace("-", ""))
    if name == "margin" and "requested_date" in row:
        # 两融汇总按请求日查最近已披露日，不能强求披露日等于请求日。
        raw = str(row.get("trade_date"))
        try:
            disclosed = date.fromisoformat(raw)
            requested = date.fromisoformat(day)
        except ValueError:
            return False
        return (str(row["requested_date"]) in dates and disclosed <= requested
                and raw in (disclosed.isoformat(), disclosed.isoformat().replace("-", "")))
    field = "date" if name == "research_report_list" else interface["params_policy"]
    return str(row.get(field)) in dates


@dataclass
class IngestService:
    db_path: str | None = None
    registry: Any | None = None
    repair_only: bool = False

    def _classify_provider_error(self, error_message: str) -> tuple[str, int]:
        msg = str(error_message or "")
        if any(token in msg for token in ("权限不足", "积分不足", "token不对", "未配置 token", "未配置")):
            return "provider", 0
        return "provider", 1

    def list_interfaces(self) -> list[dict[str, Any]]:
        return [self._enrich_interface_record(dict(item)) for item in list_interfaces()]

    def _interface_meta(self, interface_name: str | None) -> dict[str, Any]:
        if not interface_name:
            return {}
        return dict(get_interface(interface_name) or {})

    def _enrich_interface_record(self, item: dict[str, Any]) -> dict[str, Any]:
        note = item.get("notes")
        stage = item.get("stage")
        enabled_by_default = item.get("enabled_by_default")
        return {
            **item,
            "interface_label": short_interface_meaning(item.get("interface_name"), note),
            "stage_label": stage_label(stage),
            "enabled_by_default_label": bool_label(enabled_by_default)
            if enabled_by_default is not None
            else None,
        }

    def _enrich_run_record(self, item: dict[str, Any]) -> dict[str, Any]:
        meta = self._interface_meta(item.get("interface_name"))
        note = meta.get("notes")
        stage = item.get("stage") or meta.get("stage")
        return {
            **item,
            "interface_note": note,
            "interface_label": short_interface_meaning(item.get("interface_name"), note),
            "stage_label": stage_label(stage),
            "status_label": status_label(item.get("status")),
            "provider_label": provider_label(item.get("provider")),
        }

    def _enrich_error_record(self, item: dict[str, Any]) -> dict[str, Any]:
        meta = self._interface_meta(item.get("interface_name"))
        note = meta.get("notes")
        stage = item.get("stage") or meta.get("stage")
        return {
            **item,
            "interface_note": note,
            "interface_label": short_interface_meaning(item.get("interface_name"), note),
            "stage_label": stage_label(stage),
            "error_type_label": error_type_label(item.get("error_type")),
            "retryable_label": retryable_label(item.get("retryable")),
            "restriction_label": restriction_label(item.get("error_message")),
            "restriction_reason": restriction_reason(item.get("error_message")),
            "action_hint": remediation_hint(
                error_type=item.get("error_type"),
                error_message=item.get("error_message"),
                retryable=item.get("retryable"),
            ),
        }

    def _enrich_retry_group(self, item: dict[str, Any]) -> dict[str, Any]:
        meta = self._interface_meta(item.get("interface_name"))
        note = meta.get("notes")
        stage = item.get("stage") or meta.get("stage")
        return {
            **item,
            "interface_note": note,
            "interface_label": short_interface_meaning(item.get("interface_name"), note),
            "stage_label": stage_label(stage),
        }

    def inspect(
        self,
        target_date: str,
        interface_name: str | None = None,
        stage: str | None = None,
    ) -> dict[str, Any]:
        with get_db(self.db_path) as conn:
            migrate(conn)
            run_where = "biz_date = ?"
            run_params: list[Any] = [target_date]
            error_where = "biz_date = ?"
            error_params: list[Any] = [target_date]
            if interface_name:
                run_where += " AND interface_name = ?"
                run_params.append(interface_name)
                error_where += " AND interface_name = ?"
                error_params.append(interface_name)
            if stage:
                run_where += " AND stage = ?"
                run_params.append(stage)
                error_where += " AND stage = ?"
                error_params.append(stage)
            runs = [
                self._enrich_run_record(dict(row))
                for row in conn.execute(
                    f"""
                    SELECT run_id, interface_name, provider, stage, biz_date, target_date,
                           status, row_count, started_at, finished_at, duration_ms,
                           triggered_by, input_by, notes
                    FROM ingest_runs
                    WHERE {run_where}
                    ORDER BY started_at DESC, run_id DESC
                    """,
                    tuple(run_params),
                ).fetchall()
            ]
            errors = [
                self._enrich_error_record(dict(row))
                for row in conn.execute(
                    f"""
                    SELECT id, run_id, interface_name, biz_date, stage, error_type,
                           error_message, retryable, created_at, resolved_at
                    FROM ingest_errors
                    WHERE {error_where}
                    ORDER BY created_at DESC, id DESC
                    """,
                    tuple(error_params),
                ).fetchall()
            ]
        return {
            "date": target_date,
            "interface_name": interface_name,
            "stage": stage,
            "run_count": len(runs),
            "error_count": len(errors),
            "runs": runs,
            "errors": errors,
        }

    def health_summary(
        self,
        *,
        end_date: str,
        days: int = 7,
        limit: int = 10,
        stage: str | None = None,
        interface_name: str | None = None,
    ) -> dict[str, Any]:
        end_dt = datetime.strptime(end_date, "%Y-%m-%d")
        start_date = (end_dt - timedelta(days=max(days - 1, 0))).strftime("%Y-%m-%d")
        from pathlib import Path
        from db.connection import _DEFAULT_DB_PATH
        path = Path(self.db_path or _DEFAULT_DB_PATH)
        uninitialized = dict(start_date=start_date, end_date=end_date, days=days, stage=stage,
                             interface_name=interface_name, total_runs=None, total_failures=None,
                             unresolved_failures=None, failed_interface_count=None, never_succeeded_count=None,
                             failure_rate=None, status_label="未核验", status_reason="采集库未初始化或表不全，请核查 db init 状态。",
                             coverage=None, top_failed_interfaces=[], daily_failures=[])
        if not path.is_file():
            return uninitialized
        with closing(get_readonly_connection(path)) as conn:
            conn.execute("BEGIN")
            tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if not {"ingest_runs", "ingest_errors", "trade_calendar", "raw_interface_payloads"} <= tables:
                return uninitialized
            coverage = audit(conn, start_date, end_date, stage, interface_name)
            failed_where = "e.biz_date BETWEEN ? AND ?"
            failed_params: list[Any] = [start_date, end_date]
            success_stage_clause = ""
            success_interface_clause = ""
            if stage:
                failed_where += " AND e.stage = ?"
                failed_params.append(stage)
                success_stage_clause = "AND r.stage = ?"
            if interface_name:
                failed_where += " AND e.interface_name = ?"
                failed_params.append(interface_name)
                success_interface_clause = "AND r.interface_name = ?"
            failed_query_params: list[Any] = []
            if stage:
                failed_query_params.append(stage)
            if interface_name:
                failed_query_params.append(interface_name)
            failed_query_params.append(end_date)
            failed_query_params.extend(failed_params)
            failed_groups = [
                dict(row)
                for row in conn.execute(
                    f"""
                    SELECT
                        e.interface_name,
                        COUNT(*) AS failure_count,
                        SUM(CASE WHEN e.resolved_at IS NULL THEN 1 ELSE 0 END) AS unresolved_count,
                        GROUP_CONCAT(DISTINCT e.biz_date) AS failure_dates_csv,
                        MAX(e.biz_date) AS last_failure_biz_date,
                        (
                            SELECT MAX(r.biz_date)
                            FROM ingest_runs r
                            WHERE r.interface_name = e.interface_name
                              AND r.status = 'success'
                              {success_stage_clause}
                              {success_interface_clause}
                              AND r.biz_date <= ?
                        ) AS last_success_biz_date
                    FROM ingest_errors e
                    WHERE {failed_where}
                    GROUP BY e.interface_name
                    ORDER BY failure_count DESC, unresolved_count DESC, e.interface_name ASC
                    """,
                    tuple(failed_query_params),
                ).fetchall()
            ]
            daily_where = "biz_date BETWEEN ? AND ?"
            daily_params: list[Any] = [start_date, end_date]
            if stage:
                daily_where += " AND stage = ?"
                daily_params.append(stage)
            if interface_name:
                daily_where += " AND interface_name = ?"
                daily_params.append(interface_name)
            daily_rows = [
                dict(row)
                for row in conn.execute(
                    f"""
                    SELECT biz_date, COUNT(*) AS error_count
                    FROM ingest_errors
                    WHERE {daily_where}
                    GROUP BY biz_date
                    ORDER BY biz_date ASC
                    """,
                    tuple(daily_params),
                ).fetchall()
            ]
            runs_where = "biz_date BETWEEN ? AND ?"
            runs_params: list[Any] = [start_date, end_date]
            if stage:
                runs_where += " AND stage = ?"
                runs_params.append(stage)
            if interface_name:
                runs_where += " AND interface_name = ?"
                runs_params.append(interface_name)
            total_runs = conn.execute(
                f"""
                SELECT COUNT(*) AS cnt
                FROM ingest_runs
                WHERE {runs_where}
                """,
                tuple(runs_params),
            ).fetchone()["cnt"]
        groups = [
            failure_group(
                item, note=self._interface_meta(item.get("interface_name")).get("notes"), end_date=end_dt.date(),
            )
            for item in failed_groups
        ]
        return summarize_health(
            groups=groups, daily_rows=daily_rows, total_runs=total_runs, coverage=coverage,
            start_date=start_date, end_date=end_date, days=days, limit=limit,
            stage=stage, interface_name=interface_name,
        )

    def dashboard_health_summary(
        self,
        *,
        end_date: str,
        days: int = 7,
        limit: int = 10,
    ) -> dict[str, Any]:
        return {
            "core": self.health_summary(
                end_date=end_date,
                days=days,
                limit=limit,
                stage="post_core",
            ),
            "extended": self.health_summary(
                end_date=end_date,
                days=days,
                limit=limit,
                stage="post_extended",
            ),
        }

    def retry_summary(
        self,
        interface_name: str | None = None,
        stage: str | None = None,
    ) -> dict[str, Any]:
        retryables = self._list_retryable_groups(interface_name=interface_name, stage=stage)
        retryable_count = sum(item["error_count"] for item in retryables)
        failed_interface_count = len({item["interface_name"] for item in retryables})
        return {
            "interface_name": interface_name,
            "stage": stage,
            "retryable_count": retryable_count,
            "failed_interface_count": failed_interface_count,
            "status_label": health_status_label(
                unresolved_failures=retryable_count,
                failed_interface_count=failed_interface_count,
                total_failures=retryable_count,
            ),
            "status_reason": health_status_reason(
                unresolved_failures=retryable_count,
                failed_interface_count=failed_interface_count,
                total_failures=retryable_count,
            ),
            "groups": [
                {key: value for key, value in group.items() if key != "max_error_id"}
                for group in retryables
            ],
        }

    def _list_retryable_groups(
        self,
        interface_name: str | None = None,
        stage: str | None = None,
        *,
        for_execution: bool = False,
    ) -> list[dict[str, Any]]:
        with get_db(self.db_path) as conn:
            migrate(conn)
            where = "retryable = 1 AND resolved_at IS NULL"
            if for_execution:
                where += " AND " + _MATCHING_FAILURE
            params: list[Any] = []
            if interface_name:
                where += " AND interface_name = ?"
                params.append(interface_name)
            if stage:
                where += " AND stage = ?"
                params.append(stage)
            rows = conn.execute(
                f"""
                SELECT interface_name, biz_date, stage, COUNT(*) AS error_count, MAX(id) AS max_error_id
                FROM ingest_errors
                WHERE {where}
                GROUP BY interface_name, biz_date, stage
                ORDER BY biz_date DESC, interface_name ASC
                """,
                tuple(params),
            ).fetchall()
        return [self._enrich_retry_group(dict(row)) for row in rows if get_interface(row["interface_name"])]

    def _resolve_retryable_errors(
        self, *, interface_name: str, target_date: str, stage: str, max_error_id: int
    ) -> int:
        # 只关闭选组时已存在的错误，避免把重试期间同组新增的失败也标成已恢复。
        with get_db(self.db_path) as conn:
            migrate(conn)
            cursor = conn.execute(
                f"""
                UPDATE ingest_errors
                SET resolved_at = datetime('now')
                WHERE interface_name = ?
                  AND biz_date = ?
                  AND retryable = 1
                  AND resolved_at IS NULL
                  AND stage = ?
                  AND id <= ?
                  AND {_MATCHING_FAILURE}
                """,
                (interface_name, target_date, stage, max_error_id),
            )
        return int(cursor.rowcount or 0)

    def retry_unresolved_groups(
        self,
        *,
        limit: int | None = None,
        triggered_by: str = "api",
        input_by: str | None = None,
    ) -> dict[str, Any]:
        # 摘要仍展示未解决的历史记录。无法安全重试的组不发请求，也不消耗限额。
        groups = [g for g in self._list_retryable_groups(for_execution=True) if _can_retry(g)]
        selected = groups[:max(0, limit)] if limit is not None else groups
        runs: list[dict[str, Any]] = []
        resolved_errors = 0
        for group in selected:
            interface_name = group["interface_name"]
            target_date = group["biz_date"]
            result = self.execute_interface(
                interface_name,
                target_date,
                triggered_by=triggered_by,
                input_by=input_by,
                _batch_retry=True,
            )
            run = result.get("run")
            if isinstance(run, dict):
                runs.append(run)
                if (not self.repair_only and run.get("status") == "success"
                        and run.get("interface_name") == interface_name and run.get("stage") == group["stage"]
                        and run.get("biz_date") == run.get("target_date") == target_date):
                    resolved_errors += self._resolve_retryable_errors(
                        interface_name=interface_name,
                        target_date=target_date,
                        stage=group["stage"],
                        max_error_id=group["max_error_id"],
                    )
        return {
            "requested_groups": len(selected),
            "attempted_groups": len(runs),
            "resolved_errors": resolved_errors,
            "runs": runs,
        }

    def reconcile_stale_runs(self, *, stale_minutes: int = 5) -> dict[str, Any]:
        cutoff = datetime.now() - timedelta(minutes=stale_minutes)
        reconciled: list[dict[str, Any]] = []
        with get_db(self.db_path) as conn:
            migrate(conn)
            rows = conn.execute(
                """
                SELECT run_id, interface_name, provider, stage, biz_date, started_at, input_by
                FROM ingest_runs
                WHERE status = 'running' AND finished_at IS NULL
                ORDER BY started_at ASC, run_id ASC
                """
            ).fetchall()
            for row in rows:
                started_at = row["started_at"]
                try:
                    started_dt = datetime.fromisoformat(started_at)
                except (TypeError, ValueError):
                    started_dt = None
                if started_dt is None or started_dt > cutoff:
                    continue
                finished_at = datetime.now().isoformat(timespec="seconds")
                duration_ms = max(
                    0,
                    int((datetime.fromisoformat(finished_at) - started_dt).total_seconds() * 1000),
                )
                note = "stale running record reconciled after interrupted ingest"
                # 候选查询之后，原请求可能已经完成，或被另一清理任务接管。
                updated = conn.execute(
                    """
                    UPDATE ingest_runs
                    SET status = 'failed', row_count = 0, finished_at = ?, duration_ms = ?, notes = ?
                    WHERE run_id = ? AND status = 'running' AND finished_at IS NULL AND started_at = ?
                    """,
                    (finished_at, duration_ms, note, row["run_id"], started_at),
                )
                if updated.rowcount != 1:
                    continue
                conn.execute(
                    """
                    INSERT INTO ingest_errors
                    (run_id, interface_name, biz_date, stage, error_type, error_message, retryable, context_json)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        row["run_id"],
                        row["interface_name"],
                        row["biz_date"],
                        row["stage"],
                        "provider",
                        note,
                        0,
                        json.dumps({"provider": row["provider"], "input_by": row["input_by"]}, ensure_ascii=False),
                    ),
                )
                reconciled.append(
                    {
                        "run_id": row["run_id"],
                        "interface_name": row["interface_name"],
                        "biz_date": row["biz_date"],
                        "stage": row["stage"],
                        "started_at": started_at,
                        "finished_at": finished_at,
                    }
                )
        return {
            "stale_minutes": stale_minutes,
            "reconciled_count": len(reconciled),
            "runs": reconciled,
        }

    def _interfaces_for_stage(self, stage: str) -> list[dict[str, Any]]:
        return [
            dict(item)
            for item in list_interfaces()
            if item["stage"] == stage and item["enabled_by_default"]
        ]

    def _quarter_end_for_date(self, target_date: str) -> str:
        dt = datetime.strptime(target_date, "%Y-%m-%d")
        if dt.month <= 3:
            return f"{dt.year - 1}1231"
        if dt.month <= 6:
            return f"{dt.year}0331"
        if dt.month <= 9:
            return f"{dt.year}0630"
        return f"{dt.year}0930"

    def _default_params(self, interface: dict[str, Any], target_date: str) -> dict[str, Any]:
        policy = interface["params_policy"]
        if policy == "trade_date":
            return {"trade_date": target_date.replace("-", "")}
        if policy == "date_range_day":
            return {"start_date": target_date.replace("-", ""), "end_date": target_date.replace("-", "")}
        if policy == "date_range_snapshot":
            lookback_days = max(0, int(interface.get("lookback_calendar_days", 0) or 0))
            end_policy = str(interface.get("end_policy") or "target")
            target_dt = datetime.strptime(target_date, "%Y-%m-%d")
            effective_date = target_date
            if end_policy == "next_open":
                with get_db(self.db_path) as conn:
                    migrate(conn)
                    row = conn.execute(
                        """
                        SELECT date
                        FROM trade_calendar
                        WHERE date > ? AND is_open = 1
                        ORDER BY date
                        LIMIT 1
                        """,
                        (target_date,),
                    ).fetchone()
                    if row is not None:
                        effective_date = str(row["date"] if hasattr(row, "keys") else row[0])
                    else:
                        effective_date = ""
            return {
                "start_date": (target_dt - timedelta(days=lookback_days)).strftime("%Y%m%d"),
                "end_date": effective_date.replace("-", ""),
            }
        if policy == "float_date":
            return {"float_date": target_date.replace("-", "")}
        if policy == "quarter_end":
            return {"end_date": self._quarter_end_for_date(target_date)}
        return {}

    def _begin_run(
        self,
        interface: dict[str, Any],
        target_date: str,
        *,
        triggered_by: str,
        input_by: str | None,
        notes: str,
    ) -> tuple[str, str, dict[str, Any], int]:
        started_at = datetime.now().isoformat(timespec="microseconds")
        run_id = f"ingest_{interface['interface_name']}_{uuid4().hex[:12]}"
        params = self._default_params(interface, target_date)
        with get_db(self.db_path) as conn:
            migrate(conn)
            if self.repair_only:
                from ingest.operations import claim
                claim(conn, target_date, interface["interface_name"], input_by)
                notes = "ops-repair:" + notes
            conn.execute(
                """
                INSERT INTO ingest_runs
                (run_id, interface_name, provider, stage, biz_date, target_date, params_json,
                 status, row_count, started_at, triggered_by, input_by, notes)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run_id,
                    interface["interface_name"],
                    interface["provider_method"],
                    interface["stage"],
                    target_date,
                    target_date,
                    json.dumps(params, ensure_ascii=False),
                    "running",
                    0,
                    started_at,
                    triggered_by,
                    input_by,
                    notes,
                ),
            )
            # 在创建本次运行的同一事务内锁定上限。请求期间新增的失败留待下次核验。
            max_error_id = conn.execute(
                f"""SELECT COALESCE(MAX(id), 0) FROM ingest_errors
                    WHERE interface_name = ? AND biz_date = ? AND stage = ?
                      AND retryable = 1 AND resolved_at IS NULL AND {_MATCHING_FAILURE}""",
                (interface["interface_name"], target_date, interface["stage"]),
            ).fetchone()[0]
        return run_id, started_at, params, max_error_id

    def _finalize_run(
        self,
        conn: Connection,
        run_id: str,
        *,
        provider: str,
        status: str,
        row_count: int,
        notes: str,
        started_at: str,
    ) -> bool:
        finished_at = datetime.now().isoformat(timespec="microseconds")
        duration_ms = max(
            0,
            int(
                (
                    datetime.fromisoformat(finished_at)
                    - datetime.fromisoformat(started_at)
                ).total_seconds()
                * 1000
            ),
        )
        if self.repair_only:
            notes = "ops-repair:" + notes
        # 数据源请求在事务外，返回前原运行可能已被超时清理。
        updated = conn.execute(
            """
            UPDATE ingest_runs
            SET provider = ?, status = ?, row_count = ?, finished_at = ?, duration_ms = ?, notes = ?
            WHERE run_id = ? AND started_at = ? AND status = 'running' AND finished_at IS NULL
            """,
            (provider, status, row_count, finished_at, duration_ms, notes, run_id, started_at),
        )
        return updated.rowcount == 1

    def _record_error(
        self,
        conn: Connection,
        run_id: str,
        interface: dict[str, Any],
        target_date: str,
        *,
        error_type: str,
        error_message: str,
        context: dict[str, Any] | None = None,
        retryable: int = 1,
    ) -> None:
        conn.execute(
            """
            INSERT INTO ingest_errors
            (run_id, interface_name, biz_date, stage, error_type, error_message, retryable, context_json)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                run_id,
                interface["interface_name"],
                target_date,
                interface["stage"],
                error_type,
                error_message,
                retryable,
                json.dumps(context or {}, ensure_ascii=False),
            ),
        )

    def _normalize_rows(self, data: Any) -> list[Any]:
        if data is None:
            return []
        if isinstance(data, list):
            return data
        return [data]

    def _store_payload(
        self,
        conn: Connection,
        interface: dict[str, Any],
        target_date: str,
        *,
        provider: str,
        params: dict[str, Any],
        result: DataResult,
        repair_run_id: str | None = None,
    ) -> tuple[str, int]:
        rows = self._normalize_rows(result.data)
        name = interface["interface_name"]
        # 只有明确的空列表可撤销旧事实。缺失回包和无效行不能当成空榜。
        if name in ENTITY_INTERFACES or snapshot_key(name) is not None:
            if result.data is None or any(not isinstance(row, dict) or not row for row in rows):
                raise ValueError("派生事实需要结构化记录")
            if name == "margin" and rows and not isinstance(result.data, dict):
                raise ValueError("两融汇总应为单条记录")
        payload = {
            "interface_name": interface["interface_name"],
            "provider": provider,
            "biz_date": target_date,
            "params": params,
            "rows": rows,
            "summary": {"row_count": len(rows)},
        }
        payload_json = json.dumps(payload, ensure_ascii=False, sort_keys=True)
        payload_hash = hashlib.sha256(payload_json.encode("utf-8")).hexdigest()
        dedupe_key = self._build_payload_dedupe_key(interface, target_date, params)
        # 「空结果不抹非空 payload」保护按接口 opt-in（codex review 2026-06-13）：
        # 仅对显式声明 preserve_nonempty_on_empty 的接口（如 earnings_forecast/express，
        # 公告一经发布不会缩回空、同日返空必是数据源瞬时空窗）生效；其余接口保持默认
        # 覆盖语义，否则合法的「非空→空」修正（口径变更/坏导入纠错）会被永久挡住。
        # 下方 _payload_set 仅由该 bool 在两段固定字面量间二选一，无外部输入、无注入。
        if interface.get("preserve_nonempty_on_empty"):
            _keep_old = "excluded.row_count = 0 AND raw_interface_payloads.row_count > 0"
            _upsert_set = f"""
                    provider = CASE WHEN {_keep_old}
                                    THEN raw_interface_payloads.provider ELSE excluded.provider END,
                    stage = CASE WHEN {_keep_old}
                                 THEN raw_interface_payloads.stage ELSE excluded.stage END,
                    target_date = CASE WHEN {_keep_old}
                                       THEN raw_interface_payloads.target_date ELSE excluded.target_date END,
                    raw_table = CASE WHEN {_keep_old}
                                     THEN raw_interface_payloads.raw_table ELSE excluded.raw_table END,
                    payload_json = CASE WHEN {_keep_old}
                                        THEN raw_interface_payloads.payload_json ELSE excluded.payload_json END,
                    payload_hash = CASE WHEN {_keep_old}
                                        THEN raw_interface_payloads.payload_hash ELSE excluded.payload_hash END,
                    row_count = CASE WHEN {_keep_old}
                                     THEN raw_interface_payloads.row_count ELSE excluded.row_count END,
                    status = CASE WHEN {_keep_old}
                                  THEN raw_interface_payloads.status ELSE excluded.status END,
                    params_json = CASE WHEN {_keep_old}
                                       THEN raw_interface_payloads.params_json ELSE excluded.params_json END,
                    source_meta_json = CASE WHEN {_keep_old}
                                            THEN raw_interface_payloads.source_meta_json ELSE excluded.source_meta_json END,
                    inserted_at = CASE WHEN {_keep_old}
                                       THEN raw_interface_payloads.inserted_at ELSE datetime('now') END"""
        else:
            _upsert_set = """
                    provider = excluded.provider,
                    stage = excluded.stage,
                    target_date = excluded.target_date,
                    raw_table = excluded.raw_table,
                    payload_json = excluded.payload_json,
                    payload_hash = excluded.payload_hash,
                    row_count = excluded.row_count,
                    status = excluded.status,
                    params_json = excluded.params_json,
                    source_meta_json = excluded.source_meta_json,
                    inserted_at = datetime('now')"""
        if interface.get("params_policy") == "date_range_snapshot":
            effective_raw = str(params.get("end_date") or "").replace("-", "")
            effective_date = (
                f"{effective_raw[:4]}-{effective_raw[4:6]}-{effective_raw[6:8]}"
                if len(effective_raw) == 8
                else target_date
            )
            query = {
                "request": {
                    "start_date": params.get("start_date"),
                    "end_date": params.get("end_date"),
                },
                "snapshot_date": target_date,
                "effective_trading_date": effective_date,
            }
        else:
            query = {"request": dict(params), "snapshot_date": target_date}
        source_meta = build_compact_source_meta(result, rows, payload_hash, query)
        if self.repair_only:
            from ingest.operations import Blocked, has_payload
            if not conn.in_transaction:
                conn.execute("BEGIN IMMEDIATE")
            if not repair_run_id or conn.execute(
                """SELECT 1 FROM ingest_runs WHERE (biz_date=? OR target_date=?)
                   AND status='running' AND run_id!=? LIMIT 1""",
                (target_date, target_date, repair_run_id),
            ).fetchone():
                raise Blocked("出现并发采集，未保存新回包")
            if has_payload(conn, target_date, interface["interface_name"]) or conn.execute(
                "SELECT 1 FROM raw_interface_payloads WHERE interface_name=? AND dedupe_key=?",
                (interface["interface_name"], dedupe_key),
            ).fetchone():
                raise Blocked("补采期间出现回包，已保留原件")
        payload_status = "success" if rows else "empty"
        if interface["interface_name"] == "margin_detail":
            from providers.margin_detail import preserve_previous_rows, verified_receipt
            note = verified_receipt(rows, source_meta, target_date)
            if not note:
                raise ValueError("逐证券两融回执未核验")
            if note["status"] == "partial":
                payload_status = "partial"
            if not conn.in_transaction:
                conn.execute("BEGIN IMMEDIATE")
            prior = conn.execute(
                "SELECT payload_json,payload_hash,source_meta_json FROM raw_interface_payloads WHERE interface_name=? AND dedupe_key=?",
                ("margin_detail", dedupe_key),
            ).fetchone()
            if prior and preserve_previous_rows(prior[0], prior[1], prior[2], rows, target_date):
                return dedupe_key, len(rows)
        conn.execute(
            f"""
            INSERT INTO raw_interface_payloads
            (interface_name, provider, stage, biz_date, target_date, raw_table, dedupe_key,
             payload_json, payload_hash, row_count, status, params_json, source_meta_json)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(interface_name, dedupe_key) DO UPDATE SET{_upsert_set}
            """,
            (
                interface["interface_name"],
                provider,
                interface["stage"],
                target_date,
                target_date,
                interface["raw_table"],
                dedupe_key,
                payload_json,
                payload_hash,
                len(rows),
                payload_status,
                json.dumps(params, ensure_ascii=False),
                json.dumps(source_meta, ensure_ascii=False),
            ),
        )
        return dedupe_key, len(rows)

    def _build_payload_dedupe_key(
        self,
        interface: dict[str, Any],
        target_date: str,
        params: dict[str, Any],
    ) -> str:
        dedupe_fields = interface.get("dedupe_keys") or []
        dedupe_payload = {
            key: params[key]
            for key in dedupe_fields
            if key in params
        }
        if not dedupe_payload:
            dedupe_payload = dict(params)
        if "trade_date" not in dedupe_payload:
            dedupe_payload["trade_date"] = target_date.replace("-", "")
        dedupe_payload_json = json.dumps(dedupe_payload, ensure_ascii=False, sort_keys=True)
        params_hash = hashlib.sha256(dedupe_payload_json.encode("utf-8")).hexdigest()[:16]
        return f"{interface['interface_name']}:{target_date}:{params_hash}"

    def _upsert_market_fact_snapshot(
        self,
        conn: Connection,
        *,
        biz_date: str,
        fact_type: str,
        subject_type: str,
        subject_code: str | None,
        subject_name: str | None,
        facts: dict[str, Any],
        source_interfaces: list[str],
        confidence: str = "high",
    ) -> str:
        subject_code = subject_code or ""
        snapshot_id = f"{biz_date}:{fact_type}:{subject_type}:{subject_code}"
        conn.execute(
            """
            INSERT INTO market_fact_snapshots
            (snapshot_id, biz_date, fact_type, subject_type, subject_code, subject_name,
             facts_json, source_interfaces_json, confidence, inserted_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, datetime('now'), datetime('now'))
            ON CONFLICT(biz_date, fact_type, subject_type, subject_code) DO UPDATE SET
                subject_name = excluded.subject_name,
                facts_json = excluded.facts_json,
                source_interfaces_json = excluded.source_interfaces_json,
                confidence = excluded.confidence,
                updated_at = datetime('now')
            """,
            (
                snapshot_id,
                biz_date,
                fact_type,
                subject_type,
                subject_code or None,
                subject_name,
                json.dumps(facts, ensure_ascii=False, sort_keys=True),
                json.dumps(source_interfaces, ensure_ascii=False),
                confidence,
            ),
        )
        return snapshot_id

    def _replace_fact_entities(
        self,
        conn: Connection,
        *,
        biz_date: str,
        interface_name: str,
        entities: list[dict[str, Any]],
    ) -> int:
        conn.execute(
            "DELETE FROM fact_entities WHERE biz_date = ? AND interface_name = ?",
            (biz_date, interface_name),
        )
        for entity in entities:
            conn.execute(
                """
                INSERT INTO fact_entities
                (biz_date, interface_name, entity_type, entity_code, entity_name, role, attributes_json)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    biz_date,
                    interface_name,
                    entity["entity_type"],
                    entity.get("entity_code"),
                    entity["entity_name"],
                    entity["role"],
                    json.dumps(entity.get("attributes", {}), ensure_ascii=False, sort_keys=True),
                ),
            )
        return len(entities)

    def _derive_snapshots(
        self,
        conn: Connection,
        interface: dict[str, Any],
        *,
        target_date: str,
        result: DataResult,
    ) -> list[str]:
        name = interface["interface_name"]
        snapshot = market_snapshot(name, result.data, target_date=target_date)
        if snapshot is None:
            key = snapshot_key(name)
            if key is not None:
                conn.execute(
                    """DELETE FROM market_fact_snapshots
                       WHERE biz_date=? AND fact_type=? AND subject_type='market'
                         AND subject_code=? AND source_interfaces_json=?""",
                    (target_date, *key, json.dumps([name], ensure_ascii=False)),
                )
            return []
        snapshot_id = self._upsert_market_fact_snapshot(
            conn,
            biz_date=target_date,
            fact_type=snapshot.fact_type,
            subject_type="market",
            subject_code=snapshot.subject_code,
            subject_name=snapshot.subject_name,
            facts=snapshot.facts,
            source_interfaces=[name],
        )
        return [snapshot_id]

    def _derive_fact_entities(
        self,
        conn: Connection,
        interface: dict[str, Any],
        *,
        target_date: str,
        result: DataResult,
    ) -> int:
        name = interface["interface_name"]
        if name not in ENTITY_INTERFACES:
            return 0
        return self._replace_fact_entities(
            conn,
            biz_date=target_date,
            interface_name=name,
            entities=fact_entities(name, result.data),
        )

    def _call_registered_interface(
        self,
        interface: dict[str, Any],
        target_date: str,
        params: dict[str, Any],
    ) -> DataResult:
        method_name = interface["provider_method"]
        if self.registry is None:
            return DataResult(data=None, source="ingest_service", error="provider registry 未注入")
        if not any(provider.supports(method_name) for provider in self.registry.providers):
            return DataResult(data=None, source="ingest_service", error=f"当前 provider 未实现 {method_name}")
        if interface.get("params_policy") == "date_range_snapshot":
            if not params.get("end_date"):
                return DataResult(
                    data=None,
                    source="calendar:trade_calendar",
                    error="next open trade date unavailable",
                )
            return self.registry.call(
                method_name,
                start_date=params["start_date"],
                end_date=params["end_date"],
            )
        result = self.registry.call(method_name, target_date)
        if interface["interface_name"] == "margin_detail" and result.success:
            from providers.margin_detail import verified_receipt
            if not verified_receipt(result.data, result.to_dict(), target_date):
                return DataResult(None, result.source, error="逐证券两融来源、日期或分页回执未核验")
        return result

    def execute_stage(
        self,
        stage: str,
        target_date: str,
        *,
        triggered_by: str = "cli",
        input_by: str | None = None,
    ) -> dict[str, Any]:
        interfaces = self._interfaces_for_stage(stage)
        runs = [
            self._execute_interface_config(
                interface,
                target_date,
                triggered_by=triggered_by,
                input_by=input_by,
            )
            for interface in interfaces
        ]
        return {
            "status": "ok",
            "message": "采集任务已执行并写入审计表",
            "stage": stage,
            "stage_label": stage_label(stage),
            "date": target_date,
            "interface_count": len(interfaces),
            "recorded_runs": len(runs),
            "runs": runs,
        }

    def execute_interface(
        self,
        name: str,
        target_date: str,
        *,
        triggered_by: str = "cli",
        input_by: str | None = None,
        _batch_retry: bool = False,
    ) -> dict[str, Any]:
        interface = get_interface(name)
        if not interface:
            return {
                "status": "not_found",
                "message": f"接口未注册: {name}",
                "name": name,
                "date": target_date,
            }
        run = self._execute_interface_config(
            dict(interface),
            target_date,
            triggered_by=triggered_by,
            input_by=input_by,
            batch_retry=_batch_retry,
        )
        return {
            "status": run["status"],
            "message": "单接口执行完成并写入审计表",
            "name": name,
            "date": target_date,
            "run": run,
        }

    def _persist_result(
        self,
        interface: dict[str, Any],
        target_date: str,
        *,
        run_id: str,
        started_at: str,
        params: dict[str, Any],
        result: DataResult,
        provider: str,
    ) -> dict[str, Any]:
        # _begin_run 已初始化表。请求在事务外，回包、派生表和完成回执一起提交。
        with get_db(self.db_path) as conn:
            dedupe_key, row_count = self._store_payload(
                conn, interface, target_date, provider=provider, params=params, result=result,
                repair_run_id=run_id if self.repair_only else None,
            )
            status = "success" if row_count > 0 else "empty"
            notes = "provider execution complete"
            snapshot_ids, entity_count = [], 0
            if not (row_count == 0 and interface.get("preserve_nonempty_on_empty")):
                if self.repair_only:
                    conn.execute("SAVEPOINT projections")
                try:
                    snapshot_ids = self._derive_snapshots(conn, interface, target_date=target_date, result=result)
                    entity_count = self._derive_fact_entities(conn, interface, target_date=target_date, result=result)
                except Exception:
                    if not self.repair_only:
                        raise
                    # 受限补采保留唯一一次原始回包，撤回所有未完成的派生写入。
                    conn.execute("ROLLBACK TO projections")
                    snapshot_ids, entity_count = [], 0
                    status, notes = "partial", "原始回包已保存，派生结果未核验"
                if self.repair_only:
                    conn.execute("RELEASE projections")
            if interface["interface_name"] == "margin_detail":
                detail = json.loads(result.note)
                if detail["status"] == "partial":
                    status = "partial"
                notes = f"逐证券披露状态={detail['status']}；交易所明细条数={detail['exchanges']}"
            if not self._finalize_run(
                conn, run_id, provider=provider, status=status, row_count=row_count,
                notes=notes, started_at=started_at,
            ):
                conn.rollback()
                return {"status": "failed", "row_count": 0, "error": _INACTIVE_RUN}
        return {
            "status": status,
            "row_count": row_count,
            "dedupe_key": dedupe_key,
            "snapshot_ids": snapshot_ids,
            "entity_count": entity_count,
        }

    def _execute_interface_config(
        self,
        interface: dict[str, Any],
        target_date: str,
        *,
        triggered_by: str,
        input_by: str | None,
        batch_retry: bool = False,
    ) -> dict[str, Any]:
        run_id, started_at, params, max_error_id = self._begin_run(
            interface,
            target_date,
            triggered_by=triggered_by,
            input_by=input_by,
            notes="Executing ingest interface",
        )
        if self.repair_only:
            from ingest.operations import Blocked
            try:
                result = self._call_registered_interface(interface, target_date, params)
                if result.success and any(
                    not isinstance(row, dict)
                    or str(row.get("trade_date", "")) not in (target_date, target_date.replace("-", ""))
                    for row in self._normalize_rows(result.data)
                ):
                    raise Blocked("补采回包缺少目标交易日或日期错位")
            except Exception as exc:
                message = str(exc) if isinstance(exc, Blocked) else "补采请求或存储异常"
                result = DataResult(None, interface["provider_method"], error=message)
        else:
            result = self._call_registered_interface(interface, target_date, params)
        provider = result.source or interface["provider_method"]
        wrong_day = (
            (batch_retry or max_error_id > 0) and not self.repair_only and result.success
            and interface["params_policy"] in {"trade_date", "float_date"}
            and any(not _retry_day_matches(interface, row, target_date)
                    for row in self._normalize_rows(result.data))
        )
        if wrong_day:
            result = DataResult(None, provider, error="重试回包日期缺失或与业务日期不符")
        if result.success:
            try:
                outcome = self._persist_result(
                    interface, target_date, run_id=run_id, started_at=started_at,
                    params=params, result=result, provider=provider,
                )
            except Exception as exc:
                # 不记录异常原文，避免回包字段进入日志和响应。校验和落库异常均不自动重试。
                invalid = isinstance(exc, (ValueError, TypeError, OverflowError))
                message = "原始回包或派生字段格式异常" if invalid else "原始回包或派生结果保存失败"
                if self.repair_only and isinstance(exc, Blocked):
                    message = str(exc)
                result = DataResult(None, provider, error=message)
                error_type, retryable = ("validation" if invalid else "storage"), 0
        else:
            error_type, retryable = ("validation", 0) if wrong_day else self._classify_provider_error(result.error)

        if not result.success:
            with get_db(self.db_path) as conn:
                finalized = self._finalize_run(
                    conn, run_id, provider=provider, status="failed", row_count=0,
                    notes=result.error, started_at=started_at,
                )
                if finalized:
                    self._record_error(
                        conn, run_id, interface, target_date, error_type=error_type, error_message=result.error,
                        context={"provider_method": interface["provider_method"]}, retryable=retryable,
                    )
            outcome = {"status": "failed", "row_count": 0, "error": result.error if finalized else _INACTIVE_RUN}
        elif not batch_retry and not self.repair_only and outcome["status"] == "success" and max_error_id:
            self._resolve_retryable_errors(
                interface_name=interface["interface_name"], target_date=target_date,
                stage=interface["stage"], max_error_id=max_error_id,
            )
        return self._enrich_run_record({
            "run_id": run_id,
            "interface_name": interface["interface_name"],
            "provider": provider,
            "stage": interface["stage"],
            "biz_date": target_date,
            "target_date": target_date,
            "params": params,
            **outcome,
        })
