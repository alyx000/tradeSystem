"""通过 Google Gemini API 直接请求 Neon High。"""
import json
import os
from pathlib import Path
import subprocess
import sys

import requests
from urllib3.util import Timeout

MODEL = 'gemini-4-neon'
THINKING_LEVEL = 'HIGH'
PROVIDER = 'gemini'
ENDPOINT = f'https://generativelanguage.googleapis.com/v1beta/models/{MODEL}:generateContent'
_CHILD_ENV = frozenset({
    'GEMINI_API_KEY', 'HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY', 'NO_PROXY',
    'http_proxy', 'https_proxy', 'all_proxy', 'no_proxy', 'SSL_CERT_FILE', 'SSL_CERT_DIR',
    'REQUESTS_CA_BUNDLE', 'CURL_CA_BUNDLE',
})


class GeminiError(ValueError):
    """只携带可写入运行回执的错误分类。"""

    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason


def _request(prompt, *, timeout, schema):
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
        raise GeminiError('model_api_failed') from None
    if response.status_code != 200:
        raise GeminiError('model_api_failed')
    try:
        body = response.json()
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


def generate(prompt, *, timeout, schema=None):
    if not os.getenv('GEMINI_API_KEY', '').strip():
        raise GeminiError('model_start_failed')
    try:
        timeout = min(timeout, max(1, int(os.getenv('LLM_TIMEOUT_SECONDS', timeout))))
    except ValueError:
        pass
    # HTTP 读超时按单次收包计算。由父进程对整个 HTTPS 请求计时并终止超时子进程。
    try:
        run = subprocess.run(
            [sys.executable, str(Path(__file__).resolve())],
            env={key: value for key, value in os.environ.items() if key in _CHILD_ENV},
            input=json.dumps(dict(prompt=prompt, timeout=timeout, schema=schema), ensure_ascii=False),
            capture_output=True, text=True, encoding='utf-8', timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        raise GeminiError('timeout') from None
    except OSError:
        raise GeminiError('model_start_failed') from None
    if run.returncode:
        raise GeminiError('model_api_failed')
    try:
        result = json.loads(run.stdout)
    except (ValueError, RecursionError):
        raise GeminiError('invalid_structured_response') from None
    if not isinstance(result, dict):
        raise GeminiError('invalid_structured_response')
    if 'error' in result:
        raise GeminiError(result['error'])
    if not isinstance(result.get('text'), str):
        raise GeminiError('invalid_structured_response')
    return result['text']


if __name__ == '__main__':
    try:
        result = {'text': _request(**json.load(sys.stdin))}
    except GeminiError as exc:
        result = {'error': exc.reason}
    print(json.dumps(result, ensure_ascii=False))
