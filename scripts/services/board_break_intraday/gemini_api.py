"""通过 Google Gemini API 直接请求 Neon High。"""
import json
import os
from pathlib import Path
import subprocess
import sys
import time

import requests
from urllib3.util import Timeout

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from utils.gemini_quota import backup_key, is_quota_error

MODEL = 'gemini-4-neon'
THINKING_LEVEL = 'HIGH'
PROVIDER = 'gemini'
ENDPOINT = f'https://generativelanguage.googleapis.com/v1beta/models/{MODEL}:generateContent'
_CHILD_ENV = frozenset({
    'HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY', 'NO_PROXY',
    'http_proxy', 'https_proxy', 'all_proxy', 'no_proxy', 'SSL_CERT_FILE', 'SSL_CERT_DIR',
    'REQUESTS_CA_BUNDLE', 'CURL_CA_BUNDLE',
})


class GeminiError(ValueError):
    """只携带可写入运行回执的错误分类。"""

    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason


TOKEN_FIELDS = ('promptTokenCount', 'cachedContentTokenCount', 'candidatesTokenCount',
                'thoughtsTokenCount', 'totalTokenCount', 'toolUsePromptTokenCount')


def estimate_usd(usage):
    """2026-12-12 标准价，含推理。未返回计量不推断为免费。"""
    if not isinstance(usage, dict):
        return None
    inputs, outputs, thoughts = (usage.get(k) for k in (
        'promptTokenCount', 'candidatesTokenCount', 'thoughtsTokenCount'))
    cached = usage.get('cachedContentTokenCount', 0)
    if (any(type(n) is not int or n < 0 for n in (inputs, outputs, thoughts, cached))
            or cached > inputs or usage.get('toolUsePromptTokenCount')):
        return None
    return round(((inputs - cached) * 3 + cached * .15 + (outputs + thoughts) * 15) / 1e6, 9)


def _http_error(response):
    code = response.status_code
    try:
        detail = str(response.json().get('error', {})).lower()
    except (ValueError, AttributeError, RecursionError):
        detail = ''
    # 429 也可能只是每分钟限流，按具体配额证据分类，原报错绝不出子进程。
    if is_quota_error(code, detail):
        return 'quota_exhausted'
    if code == 429:
        return 'rate_limited'
    if code in (401, 403) or 'api_key_invalid' in detail:
        return 'auth_failed'
    if code in (404, 503):
        return 'model_unavailable'
    if code in (408, 504):
        return 'timeout'
    return 'invalid_request' if code == 400 else 'model_api_failed'


def _request(prompt, *, timeout, schema, audit=None):
    api_key = os.getenv('GEMINI_API_KEY', '').strip()
    if not api_key:
        raise GeminiError('model_start_failed')
    config = {'thinkingConfig': {'thinkingLevel': THINKING_LEVEL}}
    if schema is not None:
        config.update(responseMimeType='application/json', responseJsonSchema=schema)
    try:
        response = requests.post(
            ENDPOINT,
            headers={'x-goog-api-key': api_key},
            json={
                'contents': [{'role': 'user', 'parts': [{'text': prompt}]}],
                'generationConfig': config,
            },
            timeout=Timeout(total=timeout, connect=min(8, timeout)),
            allow_redirects=False,
        )
    except requests.Timeout:
        raise GeminiError('timeout') from None
    except requests.RequestException:
        raise GeminiError('network_error') from None
    if audit is not None:
        audit['http_status'] = response.status_code
    if response.status_code != 200:
        raise GeminiError(_http_error(response))
    try:
        body = response.json()
        usage = body.get('usageMetadata')
        if audit is not None and isinstance(usage, dict):
            audit['usageMetadata'] = {k: usage[k] for k in TOKEN_FIELDS
                                      if type(usage.get(k)) is int and usage[k] >= 0}
            audit['estimated_usd'] = estimate_usd(audit['usageMetadata'])
        candidates = body['candidates']
        if body.get('modelVersion') != MODEL or len(candidates) != 1:
            raise GeminiError('invalid_structured_response')
        candidate = candidates[0]
        if candidate.get('finishReason') != 'STOP':
            raise GeminiError('invalid_structured_response')
        parts = candidate['content']['parts']
        if any('text' not in part for part in parts if not part.get('thought')):
            raise GeminiError('invalid_structured_response')
        text = ''.join(part['text'] for part in parts if not part.get('thought')).strip()
    except GeminiError:
        raise
    except (ValueError, TypeError, KeyError, AttributeError):
        raise GeminiError('invalid_structured_response') from None
    if not text:
        raise GeminiError('invalid_structured_response')
    return text


def generate(prompt, *, timeout, schema=None, audit=None):
    metrics = audit if audit is not None else {}
    metrics.update(requests=0, prompt_bytes=len(prompt.encode()), usageMetadata=None, estimated_usd=None)
    start = time.monotonic()
    try:
        return _generate(prompt, timeout=timeout, schema=schema, metrics=metrics)
    finally:
        metrics['elapsed_ms'] = round((time.monotonic() - start) * 1000, 2)


def _generate(prompt, *, timeout, schema, metrics):
    api_key = os.getenv('GEMINI_API_KEY', '').strip()
    if not api_key:
        raise GeminiError('model_start_failed')
    try:
        timeout = min(timeout, max(1, int(os.getenv('LLM_TIMEOUT_SECONDS', timeout))))
    except ValueError:
        pass
    metrics['timeout_seconds'] = timeout
    deadline = time.monotonic() + timeout
    try:
        return _run_child(api_key, prompt, timeout, schema, metrics)
    except GeminiError as exc:
        if exc.reason != 'quota_exhausted':
            raise
        backup = backup_key(api_key)
        if not backup:
            raise
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise GeminiError('timeout')
    return _run_child(backup, prompt, remaining, schema, metrics)


def _run_child(api_key, prompt, timeout, schema, metrics):
    # HTTP 读超时按单次收包计算。由父进程对整个 HTTPS 请求计时并终止超时子进程。
    try:
        metrics['requests'] += 1
        metrics.pop('http_status', None)
        env = {key: value for key, value in os.environ.items() if key in _CHILD_ENV}
        env['GEMINI_API_KEY'] = api_key
        run = subprocess.run(
            [sys.executable, str(Path(__file__).resolve())],
            env=env,
            input=json.dumps(dict(prompt=prompt, timeout=timeout, schema=schema), ensure_ascii=False),
            capture_output=True, text=True, encoding='utf-8', timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        raise GeminiError('timeout') from None
    except OSError:
        metrics['requests'] -= 1
        raise GeminiError('model_start_failed') from None
    if run.returncode:
        raise GeminiError('model_api_failed')
    try:
        result = json.loads(run.stdout)
    except (ValueError, RecursionError):
        raise GeminiError('invalid_structured_response') from None
    if not isinstance(result, dict):
        raise GeminiError('invalid_structured_response')
    metrics.update(result.get('audit') or {})
    if 'error' in result:
        raise GeminiError(result['error'])
    if not isinstance(result.get('text'), str):
        raise GeminiError('invalid_structured_response')
    metrics['response_bytes'] = len(result['text'].encode())
    return result['text']


if __name__ == '__main__':
    audit = {}
    try:
        result = {'text': _request(**json.load(sys.stdin), audit=audit)}
    except GeminiError as exc:
        result = {'error': exc.reason}
    print(json.dumps(dict(result, audit=audit), ensure_ascii=False))
