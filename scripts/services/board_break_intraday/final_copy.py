"""在正式五分钟 PK 完成后，用 Antigravity 生成钉钉首屏摘要。"""
from dataclasses import replace
import json
import os
import re
import subprocess
from tempfile import TemporaryDirectory

from utils.llm_cli import build_prompt_command, resolve_config

from .data import digest


MAX_SECONDS = 45
DEFAULT_MODEL = 'gemini-4-neon-high'
SAFE_ENV = frozenset({
    'HOME', 'USER', 'LOGNAME', 'SHELL', 'PATH', 'TMPDIR', 'LANG', 'TERM',
    'HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY', 'NO_PROXY', 'http_proxy',
    'https_proxy', 'all_proxy', 'no_proxy', 'SSL_CERT_FILE', 'SSL_CERT_DIR',
})
SETTINGS = {
    'allowNonWorkspaceAccess': False, 'toolPermission': 'strict', 'agentMode': '',
    'permissions': {'allow': [], 'deny': ['read_file(*)', 'write_file(*)', 'command(*)', 'mcp(*)', 'read_url(*)']},
}
CONNECTIVES = re.compile(r'(?:本期|本轮|本次|开盘复核|复核结果|其中|同时|目前|当期|截至时点|结果显示|[，。！、（）· ]){0,40}')


def _facts(result):
    evaluation = result.get('evaluation') or {}
    pk = result.get('pk') or {}
    candidates = result.get('candidates') or []
    if (result.get('stage') != 'open-review-5m' or result.get('mode') != 'live'
            or result['status'] not in ('complete', 'partial') or not result['candidate_coverage']
            or result.get('unverified') or not candidates or result['candidate_count'] != len(candidates)
            or pk.get('status') != 'complete' or evaluation.get('status') != 'complete'):
        return {}
    codes = {row['code'] for row in candidates}
    verdicts = (evaluation.get('response') or {})
    rows = pk.get('rows') or []
    if (len(codes) != len(candidates) or len(rows) != len(codes) or {row['code'] for row in rows} != codes
            or {row['code'] for row in verdicts.get('candidates', [])} != codes
            or not set(result['selected_codes']) <= codes):
        return {}
    environment = verdicts.get('environment')
    if environment not in ('适合', '谨慎', '不适合', '证据不足'):
        return {}
    facts = {
        '候选': f"数值候选 {len(candidates)} 只，PK 已完成",
        '环境': f'环境评估「{environment}」',
        '观察': ('正式观察名单未确认' if result['status'] == 'partial'
                 else f"正式观察 {len(result['selected_codes'])} 只"),
    }
    if result.get('excluded'):
        facts['排除'] = f"已核验排除 {len(result['excluded'])} 只"
    return facts


def _validated_text(envelope, facts):
    if not isinstance(envelope, dict) or envelope.get('status') != 'SUCCESS':
        raise ValueError('生成失败')
    template = envelope.get('response')
    if not isinstance(template, str) or len(template) > 100:
        raise ValueError('摘要结构非法')
    template = template.strip().replace('：', '，').replace('；', '，')
    remainder = template
    for key in facts:
        slot = '{{' + key + '}}'
        if template.count(slot) != 1:
            raise ValueError('事实占位符缺失或重复')
        remainder = remainder.replace(slot, '')
    # 衔接语由模型生成，结论、数字与观察状态由程序填入。
    if not CONNECTIVES.fullmatch(remainder):
        raise ValueError('摘要加入了未核验判断')
    for key, value in facts.items():
        template = template.replace('{{' + key + '}}', value)
    return template


def generate(result, remaining_seconds):
    facts = _facts(result)
    if not facts:
        return None, None
    budget = min(MAX_SECONDS, int(remaining_seconds) - 3)
    if budget < 5:
        return None, {'provider': 'antigravity', 'status': 'fallback', 'reason': 'insufficient_time'}
    config = resolve_config(provider='antigravity', default_timeout=MAX_SECONDS)
    config = replace(config, model=config.model or DEFAULT_MODEL,
                     timeout_seconds=min(budget, max(1, config.timeout_seconds)))
    prompt = ('请为开盘五分钟复核写一条简体中文钉钉首屏摘要。仅输出一行纯文本。按候选、排除（若有）、'
              '环境、观察的顺序编排。每个输入事实用同名的双花括号占位符表示，恰好出现一次，'
              '程序将回填真实内容。衔接只用「本期」「本轮」「本次」「开盘复核」「复核结果」「其中」「同时」'
              '「目前」「当期」「截至时点」「结果显示」和中文标点。禁止调用工具或添加新判断。\n'
              '输入事实：' + json.dumps(facts, ensure_ascii=False))
    command = build_prompt_command(config, prompt, sandbox=True)
    command[1:1] = ['--disable-slash-commands', '--settings', json.dumps(SETTINGS), '--output-format', 'json']
    audit = dict(provider='antigravity', model=config.model, status='fallback', evidence_sha256=digest(facts))
    try:
        env = {key: value for key, value in os.environ.items() if key in SAFE_ENV}
        with TemporaryDirectory(prefix='board-break-final-copy-') as cwd:
            proc = subprocess.run(command, cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                                  capture_output=True, text=True, timeout=config.timeout_seconds)
        if proc.returncode:
            return None, dict(audit, reason='model_process_failed')
        summary = _validated_text(json.loads(proc.stdout), facts)
    except subprocess.TimeoutExpired:
        return None, dict(audit, reason='timeout')
    except OSError:
        return None, dict(audit, reason='model_start_failed')
    except (ValueError, TypeError):
        return None, dict(audit, reason='invalid_response')
    return summary, dict(audit, status='complete', summary=summary, summary_sha256=digest(summary))
