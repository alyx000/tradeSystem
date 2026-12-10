"""用已核验的扫描事实撰写和复核钉钉简报。"""
from collections import Counter
from dataclasses import replace
from datetime import datetime
import json
import os
import subprocess
from tempfile import TemporaryDirectory

from utils.llm_cli import build_prompt_command, resolve_config

from .data import TZ, digest
from . import copy_check, push_report, status_report


MAX_SECONDS = 45
DEFAULT_MODEL = 'gemini-4-neon-low'
SAFE_ENV = frozenset({
    'HOME', 'USER', 'LOGNAME', 'SHELL', 'PATH', 'TMPDIR', 'LANG', 'TERM',
    'HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY', 'NO_PROXY', 'http_proxy',
    'https_proxy', 'all_proxy', 'no_proxy', 'SSL_CERT_FILE', 'SSL_CERT_DIR',
})
SETTINGS = {
    'allowNonWorkspaceAccess': False, 'toolPermission': 'strict', 'agentMode': '',
    'permissions': {'allow': [], 'deny': ['read_file(*)', 'write_file(*)', 'command(*)', 'mcp(*)', 'read_url(*)']},
}


def _facts(result, delayed):
    candidates = result['candidates']
    codes = {stock['code'] for stock in candidates}
    unverified = result.get('unverified') or []
    verified = (result.get('candidate_coverage') is True and not unverified
                and result.get('candidate_count') == len(candidates) == len(codes))
    pk = result.get('pk') or {}
    rows = pk.get('rows') or []
    ranked = (verified and codes and pk.get('status') == 'complete'
              and len(rows) == len(codes) and {row['code'] for row in rows} == codes)
    selected = set(result.get('selected_codes') or [])
    totals = {
        '数值候选': len(candidates) if verified else None,
        '正式观察': len(selected) if result['status'] == 'complete' else None,
    }
    if candidates and not verified:
        totals['初筛通过'] = len(candidates)
    if result.get('excluded'):
        totals['已核验排除'] = len(result['excluded'])
    if unverified:
        totals['待核'] = len(unverified)
    if ranked and not delayed and type(pk.get('total')) is int:
        totals['PK场次'] = pk['total']
    pk_status = '已完成' if ranked else '无需 PK' if verified and not codes else 'PK 排名未计算'

    evaluation = result.get('evaluation') or {}
    response = (evaluation.get('response') or {}) if evaluation.get('status') == 'complete' else {}
    sector = (pk.get('evidence') or {}).get('sector') or {}
    stamp = sector.get('captured_at')
    sector_time = datetime.fromisoformat(stamp).astimezone(TZ).strftime('%H:%M:%S') if stamp and not delayed else None
    omissions = status_report.pending_lines(result)
    for gap in result.get('gaps', []):
        if unverified and gap == f'{len(unverified)}只原始对象证据未完成，候选总数未计算':
            continue
        if gap == 'LLM未完成有效结构化评估':
            if evaluation.get('status') == 'not_run':
                gap = '模型未运行'
            elif evaluation.get('error') in status_report.MODEL_ERRORS:
                gap = '模型评估' + status_report.MODEL_ERRORS[evaluation['error']]
        omissions.append(gap)
    if ranked and len(rows) > 1 and not stamp and not delayed:
        omissions.append(sector.get('reason') or '行业快照未取得')
    if not delayed:
        omissions.extend(line.removeprefix('缺口｜') for line in push_report.data_gap_lines(pk))

    ranking = []
    if ranked and not delayed:
        tied = Counter(row['rank'] for row in rows)
        standings = {row['code']: row for row in rows}
        opponents = push_report._opponents(pk)
        industries = sector.get('by_code') or {}
        verdicts = {row['code']: row['assessment'] for row in response.get('candidates', [])}
        for row in rows:
            code, rank = row['code'], row['rank']
            assessment = verdicts.get(code, '观察判断未核验')
            if assessment == '观察':
                assessment = '纳入正式观察' if code in selected else '仅本轮观察'
            ranking.append(dict(
                名次=rank, 并列=tied[rank] > 1, 名称=row['name'], 代码=code,
                胜场=row['wins'], 负场=row['losses'], 观察=assessment,
                排名依据=push_report._rank_basis(row, opponents[code], standings, industries),
            ))

    first_screen = push_report.comparison_lines(result) if not delayed else []
    if not delayed and result['status'] == 'complete' and not selected:
        explanation = push_report._empty_observation(result, response) if response and candidates else ''
        if explanation:
            first_screen.append(explanation.removeprefix('观察为空｜'))
        elif not candidates:
            first_screen.append('本期无数值候选可供观察')
    comparison = (result.get('opening_comparison') or {}) if not delayed else {}
    missing_compared = len(comparison.get('gaps') or [])
    if comparison.get('status') == 'unavailable':
        omissions.extend(push_report.comparison_lines(result))
    return {
        '日期': result['date'], '时点': result['cutoff'][11:16], '阶段': push_report.STAGES[result['stage']],
        '状态': status_report.LABELS[result['status']], '延迟': delayed, '汇总': totals, 'PK状态': pk_status,
        '环境评估': response.get('environment') if not delayed else None, '行业快照': sector_time,
        '数据缺口': list(dict.fromkeys(omissions)), 'PK名次': ranking, '补充事实': first_screen,
        **({'跨时点缺可比分钟的股票数': missing_compared} if missing_compared else {}),
    }


def generate(result, remaining_seconds, delayed=False):
    """将本次核验事实交给反重力，合格正文直接用于发送。"""
    facts = _facts(result, delayed)
    audit = dict(provider='antigravity', status='fallback', evidence_sha256=digest(facts))
    budget = min(MAX_SECONDS, int(remaining_seconds) - 3)
    if budget < 5:
        return None, dict(audit, reason='insufficient_time')
    prompt = (
        '请用这些已核验的扫描结果写一条精简、适合钉钉阅读的简报。按你觉得清楚的方式组织，'
        '交代本期汇总、每只股票的 PK 名次和并列关系、已知缺口及原因。汇总里的空值表示尚未核实。'
        '补充事实可以省略，跨时点缺可比分钟的股票数如有则交代。正文避免重复数字和展开逐场依据。'
        '保持原事实，不补猜，不给交易建议。直接给正文。\n\n'
        + json.dumps(facts, ensure_ascii=False)
    )
    if len(prompt.encode()) > 48_000:
        return None, dict(audit, reason='input_too_large')
    config = resolve_config(provider='antigravity', default_timeout=MAX_SECONDS)
    config = replace(config, model=config.model or DEFAULT_MODEL,
                     timeout_seconds=min(budget, max(1, config.timeout_seconds)))
    audit['model'] = config.model
    command = build_prompt_command(config, prompt, sandbox=True)
    command[1:1] = ['--disable-slash-commands', '--settings', json.dumps(SETTINGS), '--output-format', 'json']
    try:
        env = {key: value for key, value in os.environ.items() if key in SAFE_ENV}
        with TemporaryDirectory(prefix='board-break-final-copy-') as cwd:
            proc = subprocess.run(command, cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                                  capture_output=True, text=True, timeout=config.timeout_seconds)
        if proc.returncode:
            return None, dict(audit, reason='model_process_failed')
        rendered = copy_check.check(json.loads(proc.stdout), facts, push_report.MAX_BODY_BYTES)
    except subprocess.TimeoutExpired:
        return None, dict(audit, reason='timeout')
    except OSError:
        return None, dict(audit, reason='model_start_failed')
    except (ValueError, TypeError, RecursionError):
        return None, dict(audit, reason='invalid_response')
    return rendered, dict(audit, status='complete', body_sha256=digest(rendered))
