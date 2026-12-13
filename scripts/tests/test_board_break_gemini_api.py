import json
import subprocess
from types import SimpleNamespace

import pytest

from services.board_break_intraday import gemini_api


def test_direct_request_pins_model_and_thinking_and_has_no_tools(monkeypatch):
    monkeypatch.setenv('GEMINI_API_KEY', 'test-api-key')

    def post(url, *, headers, json, timeout, allow_redirects):
        assert url == 'https://generativelanguage.googleapis.com/v1beta/models/gemini-4-neon:generateContent'
        assert headers == {'x-goog-api-key': 'test-api-key'}
        assert json == {
            'contents': [{'role': 'user', 'parts': [{'text': '证据'}]}],
            'generationConfig': {'thinkingConfig': {'thinkingLevel': 'HIGH'},
                                 'responseMimeType': 'application/json',
                                 'responseJsonSchema': {'type': 'object'}},
        }
        assert timeout.total == 50 and allow_redirects is False
        return SimpleNamespace(status_code=200, json=lambda: {
            'modelVersion': 'gemini-4-neon',
            'candidates': [{'finishReason': 'STOP', 'content': {'parts': [
                {'thought': True, 'text': '内部思考'}, {'text': '{}'},
            ]}}],
        })

    monkeypatch.setattr(gemini_api.requests, 'post', post)
    assert gemini_api._request('证据', timeout=50, schema={'type': 'object'}) == '{}'


@pytest.mark.parametrize('version,finish', [('gemini-4-hydrogen', 'STOP'), ('gemini-4-neon', 'MAX_TOKENS')])
def test_rejects_other_model_or_incomplete_response(monkeypatch, version, finish):
    monkeypatch.setenv('GEMINI_API_KEY', 'test-api-key')
    monkeypatch.setattr(gemini_api.requests, 'post', lambda *args, **kwargs: SimpleNamespace(
        status_code=200, json=lambda: {'modelVersion': version, 'candidates': [{'finishReason': finish}]}))
    with pytest.raises(gemini_api.GeminiError, match='invalid_structured_response'):
        gemini_api._request('证据', timeout=60, schema=None)


def test_hard_timeout_keeps_credential_out_of_arguments(monkeypatch):
    monkeypatch.setenv('GEMINI_API_KEY', 'test-api-key')
    monkeypatch.setenv('TUSHARE_TOKEN', 'unrelated-credential')
    monkeypatch.setenv('LLM_TIMEOUT_SECONDS', '80')

    def run(command, *, input, env, timeout, **kwargs):
        assert len(command) == 2 and all('test-api-key' not in arg for arg in command)
        assert env['GEMINI_API_KEY'] == 'test-api-key' and 'TUSHARE_TOKEN' not in env
        assert timeout == 9
        assert json.loads(input) == {'prompt': '证据', 'timeout': 9, 'schema': None}
        raise subprocess.TimeoutExpired(command, timeout)

    monkeypatch.setattr(gemini_api.subprocess, 'run', run)
    with pytest.raises(gemini_api.GeminiError, match='timeout'):
        gemini_api.generate('证据', timeout=9)


def test_missing_key_never_launches_model(monkeypatch):
    monkeypatch.delenv('GEMINI_API_KEY', raising=False)
    monkeypatch.setattr(gemini_api.subprocess, 'run', lambda *args, **kwargs: pytest.fail('缺密钥不能启动'))
    with pytest.raises(gemini_api.GeminiError, match='model_start_failed'):
        gemini_api.generate('证据', timeout=9)


@pytest.mark.parametrize('status,message,expected', [
    (429,'Too many requests','rate_limited'), (429,'quota requests_per_day','quota_exhausted'),
    (429,'quota exceeded per minute','rate_limited'), (403,'bad key','auth_failed'),
    (404,'not found','model_unavailable'), (503,'server busy','model_unavailable'),
    (400,'bad request','invalid_request'), (500,'secret','model_api_failed'),
])
def test_safe_http_errors(monkeypatch, status, message, expected):
    monkeypatch.setenv('GEMINI_API_KEY', 'test')
    monkeypatch.setattr(gemini_api.requests, 'post', lambda *a, **kw: SimpleNamespace(
        status_code=status, json=lambda: {'error': {'message': message + ' SECRET'}}))
    with pytest.raises(gemini_api.GeminiError) as exc:
        gemini_api._request('x', timeout=10, schema=None)
    assert str(exc.value) == expected


def test_usage_allowlist_and_price(monkeypatch):
    monkeypatch.setenv('GEMINI_API_KEY', 'test')
    usage = dict(promptTokenCount=1000, cachedContentTokenCount=500, candidatesTokenCount=10,
                 thoughtsTokenCount=90, totalTokenCount=1100)
    monkeypatch.setattr(gemini_api.requests, 'post', lambda *a, **kw: SimpleNamespace(
        status_code=200, json=lambda: {'modelVersion':gemini_api.MODEL, 'usageMetadata':dict(usage, private='secret'),
                                     'candidates':[{'finishReason':'STOP','content':{'parts':[{'text':'ok'}]}}]}))
    audit = {}
    assert gemini_api._request('x',timeout=10,schema=None,audit=audit)=='ok'
    assert audit['usageMetadata']==usage
    assert gemini_api.estimate_usd(usage)==pytest.approx(0.003075)
    assert gemini_api.estimate_usd({}) is None
    assert gemini_api.estimate_usd(dict(usage, cachedContentTokenCount=1001)) is None
    assert gemini_api.estimate_usd(dict(usage, thoughtsTokenCount=None)) is None


def test_network_error_and_child_start_failure(monkeypatch):
    monkeypatch.setenv('GEMINI_API_KEY', 'test')
    def network_error(*args,**kwargs):
        raise gemini_api.requests.ConnectionError('secret')
    monkeypatch.setattr(gemini_api.requests,'post',network_error)
    with pytest.raises(gemini_api.GeminiError,match='network_error'):
        gemini_api._request('test',timeout=20,schema=None)
    def no_process(*args,**kwargs):
        raise OSError('secret')
    monkeypatch.setattr(gemini_api.subprocess,'run',no_process)
    audit={}
    with pytest.raises(gemini_api.GeminiError,match='model_start_failed'):
        gemini_api.generate('test',timeout=20,audit=audit)
    assert audit['requests']==0 and audit['estimated_usd'] is None and 'secret' not in str(audit)


@pytest.mark.parametrize('reason,backup,switched', [
    ('quota_exhausted', 'backup', True), ('quota_exhausted', 'primary', False),
    ('quota_exhausted', '', False), ('auth_failed', 'backup', False),
    ('rate_limited', 'backup', False), ('timeout', 'backup', False),
])
def test_generate_quota_fallback(monkeypatch, reason, backup, switched):
    monkeypatch.setenv('GEMINI_API_KEY', 'primary')
    monkeypatch.setenv('GEMINI_API_KEY_BACK', backup)
    monkeypatch.delenv('LLM_TIMEOUT_SECONDS', raising=False)
    calls = []

    def run(command, *, input, env, timeout, **kwargs):
        assert 'GEMINI_API_KEY_BACK' not in env
        assert 'primary' not in input and 'backup' not in input
        assert 0 < timeout <= 10
        calls.append(env['GEMINI_API_KEY'])
        body = {'error': reason, 'audit': {'http_status': 429}} if len(calls) == 1 else {
            'text': 'ok', 'audit': {'http_status': 200}}
        return SimpleNamespace(returncode=0, stdout=json.dumps(body))

    audit = {}
    monkeypatch.setattr(gemini_api.subprocess, 'run', run)
    if switched:
        assert gemini_api.generate('x', timeout=10, audit=audit) == 'ok'
        assert audit['http_status'] == 200
    else:
        with pytest.raises(gemini_api.GeminiError, match=reason):
            gemini_api.generate('x', timeout=10, audit=audit)
    assert calls == (['primary', 'backup'] if switched else ['primary'])
    assert audit['requests'] == len(calls)
    assert 'primary' not in str(audit) and 'backup' not in str(audit)
    assert gemini_api.os.environ['GEMINI_API_KEY'] == 'primary'


def test_double_quota_failure_has_one_deadline(monkeypatch):
    monkeypatch.setenv('GEMINI_API_KEY', 'primary')
    monkeypatch.setenv('GEMINI_API_KEY_BACK', 'backup')
    monkeypatch.delenv('LLM_TIMEOUT_SECONDS', raising=False)
    elapsed = [0]
    budgets = []

    def run(command, *, input, timeout, **kwargs):
        budgets.append((timeout, json.loads(input)['timeout']))
        elapsed[0] += 3
        return SimpleNamespace(returncode=0, stdout='{"error":"quota_exhausted"}')

    monkeypatch.setattr(gemini_api.time, 'monotonic', lambda: elapsed[0])
    monkeypatch.setattr(gemini_api.subprocess, 'run', run)
    with pytest.raises(gemini_api.GeminiError, match='quota_exhausted'):
        gemini_api.generate('x', timeout=10)
    assert budgets == [(10, 10), (7, 7)]
