"""盘中断板反包的固定模型与隔离运行参数。"""
from dataclasses import replace
import json
import os
from pathlib import Path

from utils.llm_cli import build_prompt_command, resolve_config


MODEL = 'gemini-4-neon-high'
MAX_PROMPT_BYTES = 190_000  # CLI 会截断长用户消息，须在调用前检查。
PART_BYTES = 125_000
MAX_TURNS = 4
SAFE_ENV = frozenset({
    'HOME', 'USER', 'LOGNAME', 'SHELL', 'PATH', 'TMPDIR', 'LANG', 'TERM',
    'HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY', 'NO_PROXY', 'http_proxy',
    'https_proxy', 'all_proxy', 'no_proxy', 'SSL_CERT_FILE', 'SSL_CERT_DIR',
})
SETTINGS = {
    'allowNonWorkspaceAccess': False, 'toolPermission': 'strict', 'agentMode': '',
    'permissions': {'allow': [], 'deny': [
        'read_file(*)', 'write_file(*)', 'command(*)', 'mcp(*)', 'read_url(*)',
        'view_file(*)', 'write_to_file(*)', 'run_command(*)', 'call_mcp_tool(*)',
        'read_url_content(*)', 'execute_url(*)', 'download_url(*)', 'search_web(*)',
    ]},
}


def config(default_timeout):
    resolved = resolve_config(provider='antigravity', default_timeout=default_timeout)
    local_bin = Path.home() / '.local/bin/agy'
    bin_path = str(local_bin) if resolved.bin_path == 'agy' and local_bin.is_file() else resolved.bin_path
    return replace(resolved, bin_path=bin_path, model=MODEL)


def command(config, prompt, *, stream=False):
    command = build_prompt_command(config, prompt, sandbox=True)
    flags = ['--disable-slash-commands', '--settings', json.dumps(SETTINGS)]
    if stream:
        return command[:-2] + flags + ['--input-format', 'stream-json', '--output-format', 'stream-json']
    return command[:-2] + flags + ['--output-format', 'json'] + command[-2:]


def environment():
    return {key: value for key, value in os.environ.items() if key in SAFE_ENV}


def stream_input(prompt):
    message = {'role': 'user', 'content': [{'type': 'text', 'text': prompt}]}
    return json.dumps({'event': 'user', 'message': message}, ensure_ascii=False) + '\n'


def stream_response(stdout, turns=1):
    results = []
    for line in stdout.split('\n'):
        if line.strip():
            event = json.loads(line)
            if isinstance(event, dict) and event.get('event') == 'result':
                results.append(event.get('result'))
    if len(results) != turns or any(not isinstance(result, dict) or result.get('status') != 'SUCCESS'
                                    for result in results):
        raise ValueError('反重力未完成全部输入段')
    if any(str(result.get('response')).strip() != 'ACK' for result in results[:-1]):
        raise ValueError('反重力未确认收到证据分段')
    response = results[-1].get('response')
    if not isinstance(response, str):
        raise ValueError('反重力结果不是文本')
    response = response.strip()
    if response.startswith('```json\n') and response.endswith('\n```'):
        response = response.removeprefix('```json\n').removesuffix('\n```')
    return json.loads(response)
