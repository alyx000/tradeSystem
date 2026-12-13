"""盘中三项任务共用的 Astra Responses 请求，父进程限制总耗时。"""
import json
import os
from pathlib import Path
import subprocess
import sys
import time

if __name__ == '__main__':
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from utils import openai_responses as api

MODEL = api.ASTRA_MODEL
REASONING_EFFORT = 'high'
PROVIDER = 'openai'
_CHILD_ENV = frozenset({
    'OPENAI_API_KEY', 'OPENAI_MAX_OUTPUT_TOKENS', 'HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY', 'NO_PROXY',
    'http_proxy', 'https_proxy', 'all_proxy', 'no_proxy', 'SSL_CERT_FILE', 'SSL_CERT_DIR',
    'REQUESTS_CA_BUNDLE', 'CURL_CA_BUNDLE',
})


class AstraError(ValueError):
    """只携带可写入运行回执的错误分类。"""

    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason


def _request(prompt, *, timeout, schema, audit=None):
    try:
        payload = api.request_payload(prompt, model=MODEL, timeout=timeout,
                                      reasoning_effort=REASONING_EFFORT, response_schema=schema)
    except api.ResponseFailure as exc:
        category = {'timeout': 'timeout', 'not authenticated': 'auth_failed',
                    'code 429': 'rate_limited', 'misconfigured': 'invalid_request'}
        reason = category.get(str(exc).partition(':')[0], 'model_api_failed')
        if str(exc) == 'source_failed: OpenAI network error':
            reason = 'network_error'
        raise AstraError(reason) from None
    if audit is not None:
        audit['http_status'] = 200
        usage = payload.get('usage')
        if isinstance(usage, dict):
            audit['usageMetadata'] = {k: usage[k] for k in ('input_tokens', 'output_tokens', 'total_tokens')
                                      if type(usage.get(k)) is int and usage[k] >= 0} or None
    try:
        return api.response_text(payload, model=MODEL)
    except api.ResponseFailure:
        raise AstraError('invalid_structured_response') from None


def generate(prompt, *, timeout, schema=None, audit=None):
    metrics = audit if audit is not None else {}
    metrics.update(requests=0, prompt_bytes=len(prompt.encode()), usageMetadata=None, estimated_usd=None)
    start = time.monotonic()
    try:
        return _generate(prompt, timeout=timeout, schema=schema, metrics=metrics)
    finally:
        metrics['elapsed_ms'] = round((time.monotonic() - start) * 1000, 2)


def _generate(prompt, *, timeout, schema, metrics):
    if not os.getenv('OPENAI_API_KEY', '').strip():
        raise AstraError('model_start_failed')
    try:
        timeout = min(timeout, max(1, int(os.getenv('LLM_TIMEOUT_SECONDS', timeout))))
    except ValueError:
        pass
    # HTTP 读超时按单次收包计算。由父进程对整个 HTTPS 请求计时并终止超时子进程。
    try:
        metrics.update(requests=1, timeout_seconds=timeout)
        run = subprocess.run(
            [sys.executable, '-B', str(Path(__file__).resolve())],
            env={key: value for key, value in os.environ.items() if key in _CHILD_ENV},
            input=json.dumps(dict(prompt=prompt, timeout=timeout, schema=schema), ensure_ascii=False),
            capture_output=True, text=True, encoding='utf-8', timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        raise AstraError('timeout') from None
    except OSError:
        metrics['requests'] = 0
        raise AstraError('model_start_failed') from None
    if run.returncode:
        raise AstraError('model_api_failed')
    try:
        result = json.loads(run.stdout)
    except (ValueError, RecursionError):
        raise AstraError('invalid_structured_response') from None
    if not isinstance(result, dict):
        raise AstraError('invalid_structured_response')
    metrics.update(result.get('audit') or {})
    if 'error' in result:
        raise AstraError(result['error'])
    if not isinstance(result.get('text'), str):
        raise AstraError('invalid_structured_response')
    metrics['response_bytes'] = len(result['text'].encode())
    return result['text']


if __name__ == '__main__':
    audit = {}
    try:
        result = {'text': _request(**json.load(sys.stdin), audit=audit)}
    except AstraError as exc:
        result = {'error': exc.reason}
    print(json.dumps(dict(result, audit=audit), ensure_ascii=False))
