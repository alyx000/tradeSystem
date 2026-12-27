"""当晚只修复已发布盘后信封中就绪检查点名的失败来源。"""
from __future__ import annotations

import json
import logging
import re
import sqlite3
from datetime import date as calendar_date, timedelta
from pathlib import Path

import yaml

from db.dual_write import parse_post_market_envelope
from providers.base import source_failure_kind
from services.daily_leaders.readiness import (
    DATED_BLOCKS, DataNotReady, is_open_day, now_shanghai, validate_source_block,
)
from services.daily_leaders.retry import check_window
from services.low_price_effect_history import DEFAULT_DAILY_DIR
from utils.post_archive import archive_lock, atomic_write_archive, read_archive

logger = logging.getLogger(__name__)
DATED_SOURCES = {
    'limit_step': 'tushare:limit_step', 'limit_cpt_list': 'tushare:limit_cpt_list',
    'sector_moneyflow_ths': 'tushare:moneyflow_ind_ths', 'concept_moneyflow_ths': 'tushare:moneyflow_cnt_ths',
    'sector_moneyflow_dc': 'tushare:moneyflow_ind_dc', 'concept_moneyflow_dc': 'tushare:moneyflow_ind_dc:concept',
}
RANKING_SOURCES = {'sector_industry': 'tushare:sw_daily', 'sector_concept': 'tushare:ths_daily'}


def _matches_retirement_window(conn, day, reference):
    """从目标日逐个自然日回查，遇到缺口即停止，不把未知日期当作休市。"""
    if conn is None:
        return False
    try:
        end = calendar_date.fromisoformat(day)
        rows = conn.execute(
            "SELECT date,is_open FROM trade_calendar WHERE exchange='SSE' AND date BETWEEN ? AND ? "
            "ORDER BY date DESC", ((end-timedelta(days=45)).isoformat(), day),
        ).fetchall()
        opened = []
        for offset, (stamp, flag) in enumerate(rows):
            if stamp != (end-timedelta(days=offset)).isoformat() or type(flag) is not int or flag not in (0, 1):
                return False
            if flag:
                opened.append(stamp.replace("-", ""))
                if len(opened) == 6:
                    return (opened[0] == day.replace("-", "") and opened == reference
                            and (offset + 1 == len(rows) or rows[offset + 1][0] != stamp))
    except (sqlite3.Error, TypeError, ValueError, OverflowError):
        pass
    return False


def verified_recovery_block(conn, date, key, block):
    if key not in (*DATED_SOURCES, *RANKING_SOURCES):
        return False
    try:
        validate_source_block(conn, date, key, block)
    except DataNotReady:
        return False
    if key in RANKING_SOURCES:
        bottom = block.get('bottom')
        top = block['data']
        if (block['_source'] != RANKING_SOURCES[key] or not isinstance(bottom, list)
                or len(top) != 30 or len(bottom) != 5
                or not isinstance(block.get('universe_count'), int) or block['universe_count'] < 35):
            return False
        try:
            validate_source_block(conn, date, key, {**block, 'data': bottom})
        except DataNotReady:
            return False
        rows = top + bottom
        codes = [r.get('ts_code') for r in rows]
        gains = [float(r['change_pct']) for r in top]
        losses = [float(r['change_pct']) for r in bottom]
        retired = block.get('retired_codes')
        if retired is not None:
            if (key != 'sector_concept' or not isinstance(retired, list) or not 1 <= len(retired) <= 20
                    or any(not isinstance(c, str) or not re.fullmatch(r'[0-9]{6}\.TI', c) for c in retired)
                    or len(set(retired)) != len(retired) or set(retired) & set(codes)):
                return False
            if not _matches_retirement_window(conn, date, block.get("retirement_days")):
                return False
        return (all(isinstance(code, str) and code.strip() for code in codes) and len(set(codes)) == 35
                and gains == sorted(gains, reverse=True) and losses == sorted(losses) and min(gains) >= max(losses)
                and all(isinstance(row.get('name'), str) and row['name'].strip() for row in rows)
                and all(str(row.get('trade_date', '')).replace('-', '') == date.replace('-', '') for row in rows))
    return block['_source'] == DATED_SOURCES[key]


def _fetch(registry, date, key, issue):
    provider = registry.get_provider('tushare') if registry else None
    if provider is None or not provider.initialize():
        issue.recovery_reason = '来源未连接'
        return None
    if key in RANKING_SOURCES:
        result = provider.get_sector_rankings(date, key.removeprefix('sector_'), require_dated=True)
        if result.success and isinstance(result.data, dict) and result.source == RANKING_SOURCES[key]:
            block = {'_source': result.source, 'data': result.data.get('top'), 'bottom': result.data.get('bottom'),
                     'universe_count': result.data.get('universe_count')}
            if result.data.get('query_mode') in ('trade_date', 'start_date=end_date'):
                block['query_mode'] = result.data['query_mode']
            if result.data.get('retired_codes') is not None:
                block['retired_codes'] = result.data['retired_codes']
                block['retirement_days'] = result.data.get('retirement_days')
            return block
    elif key in DATED_BLOCKS:
        result = getattr(provider, 'get_' + key)(date)
        if result.success and result.source:
            return {'_source': result.source, 'data': result.data}
    issue.recovery_reason = source_failure_kind(result.error)
    if isinstance(result.error, str):
        kinds = '(连接失败|目标日无数据|日期或目录覆盖未通过|来源不可用)'
        pair = r'trade_date=' + kinds + r' \| start_date=end_date='
        coverage = r'概念日线未完整覆盖目录 [0-9]{1,5}/[0-9]{1,5}，缺 [0-9]{6}\.TI(?:、[0-9]{6}\.TI){0,4}'
        if re.fullmatch(pair + kinds, result.error) or (
            key == 'sector_concept' and result.source == RANKING_SOURCES[key]
            and re.fullmatch('(?:' + pair + ')?' + coverage, result.error)
        ):
            issue.recovery_reason = result.error
    return None


def _matching_version(envelope, date, issue):
    return (isinstance(envelope, dict) and envelope.get('date') == date
            and envelope.get('generated_at') == issue.generated_at
            and isinstance(envelope.get('raw_data'), dict) and envelope['raw_data'].get('date') == date)


def recover_source(conn, date, issue, registry, *, input_by, daily_dir=DEFAULT_DAILY_DIR, now=now_shanghai):
    """锁外定向取数，锁内核对两端旧版本；已有成功侧先用于补齐失败侧。"""
    key = issue.key
    if input_by != 'launchd' or key not in (*DATED_BLOCKS, *RANKING_SOURCES):
        return False
    check_window(date, now())
    path = Path(daily_dir) / date / 'post-market.yaml'
    try:
        original = read_archive(path)
        if not _matching_version(original, date, issue):
            return False
        file_block = original['raw_data'].get(key)
        if verified_recovery_block(conn, date, key, file_block):
            block = file_block
        elif file_block != issue.block:
            return False
        else:
            block = _fetch(registry, date, key, issue)
            if not verified_recovery_block(conn, date, key, block):
                if not getattr(issue, 'recovery_reason', None):
                    issue.recovery_reason = '补采未通过来源、日期或覆盖核验'
                return False
            block['_recovery'] = {'fact_date': date, 'input_by': input_by, 'fetched_at': now().isoformat()}
        with archive_lock(path), conn:
            conn.execute('BEGIN IMMEDIATE')
            current = read_archive(path)
            row = conn.execute('SELECT raw_data FROM daily_market WHERE date=?', (date,)).fetchone()
            db_env = parse_post_market_envelope(row[0]) if row else None
            if not (_matching_version(current, date, issue) and _matching_version(db_env, date, issue)
                    and is_open_day(conn, date)):
                return False
            if db_env['raw_data'].get(key) != issue.block or current['raw_data'].get(key) != file_block:
                return False
            if block.get("retired_codes") and not verified_recovery_block(conn, date, key, block):
                issue.recovery_reason = "补采期间概念停更证据或交易日历有变化"
                return False
            check_window(date, now())
            if block != file_block:
                current['raw_data'][key] = block
                atomic_write_archive(path, current)
            db_env['raw_data'][key] = block
            conn.execute('UPDATE daily_market SET raw_data=? WHERE date=?', (json.dumps(db_env, ensure_ascii=False), date))
    except (OSError, ValueError, sqlite3.Error, yaml.YAMLError) as exc:
        if isinstance(exc, TimeoutError):
            raise
        logger.warning('每日最票补采未发布 date=%s source=%s error=%s', date, key, type(exc).__name__)
        return False
    logger.info('每日最票已补齐当日来源 date=%s source=%s input_by=%s', date, key, input_by)
    return True
