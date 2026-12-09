from __future__ import annotations

import logging
import shutil
import sqlite3
import uuid
from dataclasses import asdict
from datetime import datetime
from pathlib import Path
from typing import Any

from db import queries

from .models import ConflictRow, ErrorRow, ImportReport, NormalizedRow, RowSummary

logger = logging.getLogger(__name__)

# 非键字段比对集合（仅用于键命中后再比对内容）。
# broker_contract_no / broker_trade_no 不在此集合：它们已属于 UNIQUE 键的一部分
# （含 COALESCE NULL → '' 处理），命中 UNIQUE 已表示编号一致；如果一方有编号一方
# 为空，UNIQUE 不命中、走 INSERT 分支，不会进入此比对路径。
_COMPARE_FIELDS = [
    "stock_name",
    "market",
    "net_amount",
    "balance_after",
    "commission",
    "stamp_duty",
    "transfer_fee",
    "exchange_fee",
    "regulatory_fee",
    "other_fees",
    "total_fees",
]

_FLOAT_FIELDS = {
    "net_amount",
    "commission",
    "stamp_duty",
    "transfer_fee",
    "exchange_fee",
    "regulatory_fee",
    "other_fees",
    "total_fees",
}


def import_executions(
    conn: sqlite3.Connection,
    normalized_rows: list[NormalizedRow],
    *,
    source_file: str,
    source_format: str,
    input_by: str,
    account_id: str = "default",
    dry_run: bool = False,
    report_root: Path = Path("tmp/import-reports"),
    archive_root: Path = Path("tmp/imports"),
    pre_errors: list[ErrorRow] | None = None,
    enforce_strict_thesis: bool = False,
    allow_orphan_buy: bool = False,
    auto_close: bool = True,
) -> ImportReport:
    import_run_id = uuid.uuid4().hex[:12]
    for row in normalized_rows:
        row.import_run_id = import_run_id
        row.input_by = input_by
        row.account_id = account_id

    started_at = datetime.utcnow().isoformat()
    ts = datetime.utcnow().strftime("%Y-%m-%d_%H%M%S")
    basename = Path(source_file).name
    errors = list(pre_errors or [])
    report = ImportReport(
        source_file=source_file,
        source_format=source_format,
        import_run_id=import_run_id,
        parsed=len(normalized_rows) + len(errors),
        errors=errors,
        started_at=started_at,
        dry_run=dry_run,
    )

    # plan I 系列:thesis 中间层触发检测(纯查询,dry-run 与实写都跑;
    # dry-run 也填 report.thesis_triggers 是设计意图 —— 让 CLI 在 dry-run 阶段
    # 给用户看到可执行的 db thesis-open 命令模板,即"预演 + 触发提示")。
    # 严格模式 + 不允许 orphan + 有 buy 无 open thesis → 整批 reject
    rows_to_process = list(normalized_rows)
    if _trade_thesis_available(conn):
        from services.trade_thesis import lifecycle as _thesis_lifecycle  # noqa: WPS433
        triggers = _thesis_lifecycle.detect_thesis_triggers(conn, rows_to_process)
        report.thesis_triggers = triggers
        if enforce_strict_thesis and not allow_orphan_buy:
            opens_needed = [t for t in triggers if t["action"] == "open"]
            if opens_needed:
                for t in opens_needed:
                    report.errors.append(ErrorRow(
                        row_index=t["row_index"],
                        reason=(
                            f"严格模式:股票 {t['stock_code']} 在账户 {t['account_id']} "
                            f"没有 open thesis,请先执行: {t['command_template']}"
                        ),
                        raw={"stock_code": t["stock_code"]},
                    ))
                rows_to_process = []

    # 把 thesis_id 关联收进主事务,避免"INSERT 成功 + link 崩溃"导致 thesis_id 永久 NULL
    # —— 重跑同批 INSERT 会被 dedupe 跳过,孤儿行无法自动修复(codex review 严重 1)。
    # auto_close 仍放事务外:它只读 broker_executions 状态,只写 trade_thesis 单表,
    # 失败时 broker_executions 已落库且 thesis_id 已正确,下次 import 重跑 auto_close 自然幂等。
    thesis_lifecycle_module = None
    if _trade_thesis_available(conn):
        from services.trade_thesis import lifecycle as thesis_lifecycle_module  # noqa: WPS433

    # 跨批次上游账户绑定检查：同一本地 account_id 仅允许绑定唯一一个 tzzb:<fund_key>，防止串账
    if rows_to_process:
        incoming_tzzb_codes = sorted(
            {
                row.broker_code
                for row in rows_to_process
                if row.source_format == "tzzb-json"
                and row.broker_code
                and row.broker_code.startswith("tzzb:")
            }
        )
        if len(incoming_tzzb_codes) > 1:
            report.errors.append(
                ErrorRow(
                    row_index=-1,
                    reason=f"account_fund_key_mismatch: 单批快照包含多个上游账户 {incoming_tzzb_codes}",
                    raw={"account_id": account_id},
                )
            )
            rows_to_process = []
        elif len(incoming_tzzb_codes) == 1:
            bound_codes = queries.list_bound_tzzb_broker_codes(conn, account_id)
            if bound_codes and incoming_tzzb_codes[0] not in bound_codes:
                report.errors.append(
                    ErrorRow(
                        row_index=-1,
                        reason=(
                            f"account_fund_key_mismatch: 本地账户 {account_id} 已绑定 "
                            f"{bound_codes}，拒绝导入不同上游账户 {incoming_tzzb_codes[0]}"
                        ),
                        raw={"account_id": account_id},
                    )
                )
                rows_to_process = []

    # 统计本批次内 TZZB 各 (account, date, code, dir, shares, price) 桶大小，
    # 仅严格唯一（桶大小==1）时才允许 T+0→T+1 自动补写清算费用，避免等量拆单重排重复计费。
    batch_tzzb_bucket_sizes: dict[tuple[str, str, str, str, int, int], int] = {}
    for row in rows_to_process:
        if row.source_format == "tzzb-json":
            bkey = _tzzb_bucket_key(row)
            batch_tzzb_bucket_sizes[bkey] = batch_tzzb_bucket_sizes.get(bkey, 0) + 1

    consumed_cross_source_ids: set[int] = set()
    superseded_voided = 0

    try:
        conn.execute("BEGIN")
        for row in rows_to_process:
            summary = _row_summary(row)
            existing = queries.find_broker_execution_by_dedupe(
                conn,
                row.account_id,
                row.biz_date,
                row.stock_code,
                row.direction,
                row.shares,
                row.price,
                row.broker_contract_no,
                row.broker_trade_no,
            )
            if existing is None:
                is_tzzb = row.source_format == "tzzb-json"
                cross_rows = [
                    r for r in queries.list_cross_source_executions(
                        conn,
                        row.account_id,
                        row.biz_date,
                        row.stock_code,
                        row.direction,
                        is_tzzb_source=is_tzzb,
                    )
                    if int(r["id"]) not in consumed_cross_source_ids
                ]
                exact_matches = [
                    r for r in cross_rows
                    if int(r["shares"] or 0) == row.shares
                    and abs(float(r["price"] or 0.0) - row.price) < 1e-4
                ]
                if exact_matches:
                    if is_tzzb:
                        # 已有更完整的券商 TSV 对应成交：优先按费用一致消耗 1 个配额，不漏掉同日其他拆单
                        chosen = _pick_cross_match(exact_matches, row.total_fees, allow_any_fee=True)
                        assert chosen is not None
                        consumed_cross_source_ids.add(int(chosen["id"]))
                        report.skipped.append(summary)
                        continue
                    # 先导 TZZB、后导更精确的券商 TSV：若存在多笔等量异费 TZZB，仅费用匹配时才作废对应行
                    chosen = _pick_cross_match(exact_matches, row.total_fees, allow_any_fee=False)
                    if chosen is None:
                        report.conflicts.append(
                            ConflictRow(
                                summary=summary,
                                diffs={
                                    "cross_source_fee_ambiguity": (
                                        [float(r.get("total_fees") or 0.0) for r in exact_matches],
                                        row.total_fees,
                                    )
                                },
                            )
                        )
                        continue
                    consumed_cross_source_ids.add(int(chosen["id"]))
                    queries.insert_broker_execution(conn, **_row_to_insert_dict(row))
                    superseded_voided += queries.void_broker_execution(
                        conn, int(chosen["id"]), "superseded_by_broker_tsv",
                    )
                    report.inserted.append(summary)
                else:
                    # 若同日同股同向存在同价但不同股数的其他来源流水（拆单 vs 汇总歧义），
                    # 不静默双记，单列 conflict 交由人工核查
                    same_price_cross = [
                        r for r in cross_rows
                        if abs(float(r["price"] or 0.0) - row.price) < 1e-4
                        and int(r["shares"] or 0) != row.shares
                    ]
                    if same_price_cross:
                        report.conflicts.append(
                            ConflictRow(
                                summary=summary,
                                diffs={
                                    "cross_source_ambiguity": (
                                        f"{same_price_cross[0]['source_format']}:{same_price_cross[0]['shares']}股@{same_price_cross[0]['price']}",
                                        f"{row.source_format}:{row.shares}股@{row.price}",
                                    )
                                },
                            )
                        )
                        continue
                    queries.insert_broker_execution(conn, **_row_to_insert_dict(row))
                    report.inserted.append(summary)
            else:
                # 若命中此前已被券商 TSV 替代作废的 TZZB 行，需同步消耗对应的 1 个 TSV 配额，
                # 防止后续新增的同桶等量拆单误把同一笔 TSV 当成重叠而漏记。
                if (
                    row.source_format == "tzzb-json"
                    and int(existing.get("is_void") or 0) == 1
                    and existing.get("void_reason") == "superseded_by_broker_tsv"
                ):
                    cross_rows = [
                        r for r in queries.list_cross_source_executions(
                            conn,
                            row.account_id,
                            row.biz_date,
                            row.stock_code,
                            row.direction,
                            is_tzzb_source=True,
                        )
                        if int(r["id"]) not in consumed_cross_source_ids
                        and int(r["shares"] or 0) == row.shares
                        and abs(float(r["price"] or 0.0) - row.price) < 1e-4
                    ]
                    chosen = _pick_cross_match(cross_rows, float(existing.get("total_fees") or 0.0), allow_any_fee=True)
                    if chosen is not None:
                        consumed_cross_source_ids.add(int(chosen["id"]))
                    report.skipped.append(summary)
                    continue
                diffs = _diff_existing(existing, row)
                if diffs:
                    can_settle = (
                        _is_tzzb_fee_settlement_update(existing, row, diffs)
                        and batch_tzzb_bucket_sizes.get(_tzzb_bucket_key(row), 0) == 1
                        and queries.count_active_tzzb_bucket_rows(
                            conn,
                            row.account_id,
                            row.biz_date,
                            row.stock_code,
                            row.direction,
                            row.shares,
                            row.price,
                        )
                        == 1
                    )
                    if can_settle:
                        settled_notes = (
                            f"{row.notes}; settled_run={import_run_id}"
                            if row.notes
                            else f"settled_run={import_run_id}"
                        )
                        affected = queries.update_broker_execution_settled_fees(
                            conn,
                            int(existing["id"]),
                            other_fees=row.other_fees,
                            total_fees=row.total_fees,
                            net_amount=row.net_amount,
                            notes=settled_notes,
                            raw_payload_json=row.raw_payload_json,
                        )
                        if affected == 1:
                            report.updated.append(summary)
                        else:
                            report.conflicts.append(ConflictRow(summary=summary, diffs=diffs))
                    else:
                        report.conflicts.append(ConflictRow(summary=summary, diffs=diffs))
                else:
                    report.skipped.append(summary)
            if row._dedupe_mode == "degraded":
                report.degraded.append(summary)

        # link 放在主 COMMIT 之前:保证 broker_executions INSERT 与 thesis_id 回填要么
        # 同时成功要么同时回滚;dry-run 时 link 也跑(只 UPDATE 本 run 的内存行),最终 ROLLBACK
        # 不会污染。
        if thesis_lifecycle_module is not None and rows_to_process:
            thesis_lifecycle_module.link_thesis_to_executions(
                conn, import_run_id=import_run_id,
            )
            from services.broker_executions.repair import void_semantic_duplicates  # noqa: WPS433
            report.voided_execution_rows = superseded_voided + void_semantic_duplicates(
                conn,
                account_id=account_id,
                date_from=min(row.biz_date for row in rows_to_process),
                date_to=max(row.biz_date for row in rows_to_process),
            )
            thesis_lifecycle_module.sync_holdings_from_executions(
                conn, import_run_id=import_run_id,
            )
        elif superseded_voided:
            report.voided_execution_rows = superseded_voided

        if dry_run:
            conn.execute("ROLLBACK")
        else:
            conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise

    # auto_close 放在 broker_executions 主事务之外:它只读 broker_executions 状态、
    # 只写 trade_thesis 单表,与主事务无强耦合;失败时下次 import 重跑会自然幂等
    # (auto_close_zero_balance_thesis 检查 status=='open' 才动手)。
    if not dry_run and thesis_lifecycle_module is not None and rows_to_process and auto_close:
        report.auto_closed_thesis_ids = (
            thesis_lifecycle_module.auto_close_zero_balance_thesis(
                conn, import_run_id=import_run_id,
            )
        )

    if dry_run:
        report.archive_path = None
    else:
        archive_path = _archive_source_file(source_file, archive_root, ts, basename)
        if archive_path is not None:
            report.archive_path = str(archive_path)
            queries.update_broker_execution_archive_path(conn, import_run_id, str(archive_path))
            conn.commit()

    report_path = report_root / f"{ts}_{basename}.md"
    report.report_path = str(report_path)
    report.finished_at = datetime.utcnow().isoformat()
    report_root.mkdir(parents=True, exist_ok=True)
    report_path.write_text(report.to_markdown(), encoding="utf-8")
    return report


def _row_summary(row: NormalizedRow) -> RowSummary:
    return RowSummary(
        row_index=row.row_index,
        biz_date=row.biz_date,
        exec_time=row.exec_time,
        stock_code=row.stock_code,
        stock_name=row.stock_name,
        direction=row.direction,
        shares=row.shares,
        price=row.price,
        broker_trade_no=row.broker_trade_no,
    )


def _row_to_insert_dict(row: NormalizedRow) -> dict[str, Any]:
    data = asdict(row)
    data.pop("row_index", None)
    data.pop("_dedupe_mode", None)
    return data


def _diff_existing(existing: dict[str, Any], row: NormalizedRow) -> dict[str, tuple[Any, Any]]:
    diffs: dict[str, tuple[Any, Any]] = {}
    incoming = _row_to_insert_dict(row)
    # TZZB 费用精度为 4 位小数（如 0.005 元），避免被 0.01 容差吞掉
    tol = 1e-4 if (existing.get("source_format") == "tzzb-json" and row.source_format == "tzzb-json") else 0.01
    for field_name in _COMPARE_FIELDS:
        old = existing.get(field_name)
        new = incoming.get(field_name)
        if field_name in _FLOAT_FIELDS:
            if _float_equal(old, new, tol=tol):
                continue
        elif old == new:
            continue
        diffs[field_name] = (old, new)
    return diffs


def _pick_cross_match(
    candidates: list[dict[str, Any]],
    incoming_fee: float,
    *,
    allow_any_fee: bool,
) -> dict[str, Any] | None:
    """跨源等量匹配选择器：优先按费用一致精确匹配；TSV 替代多笔异费 TZZB 时避免错作废。"""
    if not candidates:
        return None
    fee_matches = [
        r for r in candidates
        if abs(float(r.get("total_fees") or 0.0) - incoming_fee) < 1e-4
    ]
    if fee_matches:
        return fee_matches[0]
    if allow_any_fee:
        return candidates[0]
    # 仅当候选唯一（或全部候选费用同值，如均处于 T+0 未清算 0 费用）时才允许无歧义替代
    distinct_fees = {round(float(r.get("total_fees") or 0.0), 4) for r in candidates}
    if len(candidates) == 1 or len(distinct_fees) == 1:
        return candidates[0]
    return None


def _tzzb_bucket_key(row: NormalizedRow) -> tuple[str, str, str, str, int, int]:
    return (
        row.account_id,
        row.biz_date,
        row.stock_code,
        row.direction,
        row.shares,
        int(round(row.price * 10000)),
    )


def _is_tzzb_fee_settlement_update(
    existing: dict[str, Any],
    row: NormalizedRow,
    diffs: dict[str, tuple[Any, Any]],
) -> bool:
    """仅允许 TZZB 同源有效记录从 T+0 未清算（total_fees==0）受控补写为 T+1 已清算费用。"""
    if existing.get("source_format") != "tzzb-json" or row.source_format != "tzzb-json":
        return False
    if int(existing.get("is_void") or 0) != 0:
        return False
    old_fee = float(existing.get("total_fees") or 0.0)
    if abs(old_fee) >= 1e-9 or row.total_fees <= 0.0:
        return False
    return set(diffs.keys()).issubset({"total_fees", "other_fees", "net_amount"})


def _float_equal(left: Any, right: Any, *, tol: float = 0.01) -> bool:
    if left is None and right is None:
        return True
    if left is None or right is None:
        return False
    try:
        return abs(float(left) - float(right)) < tol
    except (TypeError, ValueError):
        return False


def _trade_thesis_available(conn: sqlite3.Connection) -> bool:
    """v24 之前的旧库没有 trade_thesis 表,要兜住向后兼容."""
    row = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name='trade_thesis'"
    ).fetchone()
    return row is not None


def _archive_source_file(
    source_file: str,
    archive_root: Path,
    ts: str,
    basename: str,
) -> Path | None:
    archive_root.mkdir(parents=True, exist_ok=True)
    archive_path = archive_root / f"{ts}_{basename}"
    try:
        shutil.copy2(source_file, archive_path)
    except OSError as exc:
        logger.warning("failed to archive broker execution source file: %s", exc)
        return None
    return archive_path
