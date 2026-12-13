import json
import subprocess
from types import SimpleNamespace

import pytest

from services.board_break_intraday import astra_api


def test_direct_request_pins_model_and_thinking_and_has_no_tools(monkeypatch):
    monkeypatch.setenv('OPENAI_API_KEY', 'test-api-key')

    monkeypatch.setenv('OPENAI_MAX_OUTPUT_TOKENS', '4096')

    def post(url, *, headers, json, timeout, allow_redirects):
        assert url == 'https://api.openai.com/v1/responses'
        assert headers == {'Authorization': 'Bearer test-api-key'}
        assert json == {
            'model': 'gpt-6.3-astra', 'input': '证据', 'max_output_tokens': 4096, 'store': False,
            'reasoning': {'effort': 'high'},
            'text': {'format': {'type': 'json_schema', 'name': 'structured_result',
                                'strict': True, 'schema': {'type': 'object'}}},
        }
        assert timeout == 50 and allow_redirects is False
        return SimpleNamespace(status_code=200, json=lambda: {
            'model': 'gpt-6.3-astra-2026-12-01', 'status': 'completed',
            'output': [{'type': 'message', 'status': 'completed',
                        'content': [{'type': 'output_text', 'text': '{}'}]}],
        })

    monkeypatch.setattr(astra_api.api.requests, 'post', post)
    assert astra_api._request('证据', timeout=50, schema={'type': 'object'}) == '{}'


@pytest.mark.parametrize('version,finish', [('other', 'completed'), ('gpt-6.3-astra', 'incomplete')])
def test_rejects_other_model_or_incomplete_response(monkeypatch, version, finish):
    monkeypatch.setenv('OPENAI_API_KEY', 'test-api-key')
    monkeypatch.setattr(astra_api.api.requests, 'post', lambda *args, **kwargs: SimpleNamespace(
        status_code=200, json=lambda: {'model': version, 'status': finish}))
    with pytest.raises(astra_api.AstraError, match='invalid_structured_response'):
        astra_api._request('证据', timeout=60, schema=None)


def test_hard_timeout_keeps_credential_out_of_arguments(monkeypatch):
    monkeypatch.setenv('OPENAI_API_KEY', 'test-api-key')
    monkeypatch.setenv('TUSHARE_TOKEN', 'unrelated-credential')
    monkeypatch.setenv('LLM_TIMEOUT_SECONDS', '80')

    def run(command, *, input, env, timeout, **kwargs):
        assert len(command) == 3 and all('test-api-key' not in arg for arg in command)
        assert env['OPENAI_API_KEY'] == 'test-api-key' and 'TUSHARE_TOKEN' not in env
        assert timeout == 9
        assert json.loads(input) == {'prompt': '证据', 'timeout': 9, 'schema': None}
        raise subprocess.TimeoutExpired(command, timeout)

    monkeypatch.setattr(astra_api.subprocess, 'run', run)
    with pytest.raises(astra_api.AstraError, match='timeout'):
        astra_api.generate('证据', timeout=9)


def test_missing_key_never_launches_model(monkeypatch):
    monkeypatch.delenv('OPENAI_API_KEY', raising=False)
    monkeypatch.setattr(astra_api.subprocess, 'run', lambda *args, **kwargs: pytest.fail('缺密钥不能启动'))
    with pytest.raises(astra_api.AstraError, match='model_start_failed'):
        astra_api.generate('证据', timeout=9)
