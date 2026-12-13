"""Ask Antigravity to phrase a short card within its verified facts."""

import fcntl
import hashlib
import json
import os
from dataclasses import replace
from pathlib import Path
import subprocess
import tempfile

from .enrich import read, sha
from .final_comparison import immutable
from tools.volume_buildup_recent import encode
from utils.llm_cli import build_prompt_command, resolve_config

MODEL = 'gemini-4-hydrogen-low'
TIMEOUT_SECONDS = 65


def request_wording(brief):
    prompt = (
        '为钉钉堆量观察短卡选择适合手机阅读的中文措辞。'
        'template 是正文版式，choices 的每个键是一处可调整的句子。'
        '从每个键对应的备选句中选一条完整复制，保留数字、加粗和标点。'
        '开头两行分别说三日递增及其中连续至少两日达 2 倍。'
        '只输出由这些键及所选整句组成的 JSON 对象，不用代码围栏。'
        '不调用工具，不查资料，不读取文件，不实际发消息。\n'
        + encode(brief)
    )
    config = replace(resolve_config(provider='antigravity'), model=MODEL,
                     timeout_seconds=TIMEOUT_SECONDS)
    command = build_prompt_command(config, prompt, sandbox=True)
    command.insert(1, '--disable-slash-commands')
    env = {name: os.environ[name] for name in ('HOME', 'PATH', 'TMPDIR', 'LANG', 'LC_ALL', 'LC_CTYPE')
           if name in os.environ}
    try:
        with tempfile.TemporaryDirectory(prefix='volume-card-wording-') as cwd:
            process = subprocess.run(command, cwd=cwd, env=env, capture_output=True,
                                     text=True, encoding='utf-8', check=True,
                                     timeout=TIMEOUT_SECONDS + 10)
    except subprocess.TimeoutExpired:
        raise RuntimeError('反重力生成短卡超时') from None
    except (OSError, subprocess.CalledProcessError) as exc:
        detail = f'退出码 {exc.returncode}' if isinstance(exc, subprocess.CalledProcessError) else type(exc).__name__
        raise RuntimeError(f'反重力生成短卡失败（{detail}）') from None
    try:
        return json.loads(process.stdout)
    except json.JSONDecodeError:
        raise ValueError('反重力短卡未返回 JSON 对象') from None


def verify_phrases(choices, phrases):
    if not isinstance(phrases, dict) or phrases.keys() != choices.keys():
        raise ValueError('反重力短卡文案缺少或添加了内容')
    for slot, options in choices.items():
        if phrases[slot] not in options:
            raise ValueError(f'反重力短卡措辞与已核验事实不符（{slot}）')


def select(folder, template, choices, *, allow_template=False):
    brief = dict(template=template, choices=choices)
    facts_sha = hashlib.sha256(encode(brief).encode()).hexdigest()
    fixed = {key: options[0] for key,options in choices.items()}
    path = folder / 'wording' / (facts_sha + '.json')
    path.parent.mkdir(parents=True, exist_ok=True)
    # Preparing and sending the same facts must bind the same generated wording.
    with path.with_suffix('.lock').open('a+') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if path.exists():
            saved = read(path)
            if saved['facts_sha256'] != facts_sha or saved['provider'] not in ('antigravity','verified_template'):
                raise ValueError('反重力短卡文案回执与事实不符')
            verify_phrases(choices, saved['phrases'])
        else:
            try:
                phrases = request_wording(brief)
                verify_phrases(choices, phrases)
            except (RuntimeError, ValueError, OSError) as error:
                if not allow_template:
                    raise
                # Discard the entire response. Only prevalidated literal options can be used.
                verify_phrases(choices, fixed)
                saved = dict(facts_sha256=facts_sha, provider='verified_template', model=None,
                             failed_provider='antigravity', failed_model=MODEL,
                             failure_type=type(error).__name__, phrases=fixed)
            else:
                saved = dict(facts_sha256=facts_sha, provider='antigravity', model=MODEL, phrases=phrases)
            immutable(path, encode(saved).encode())
        if saved['provider']=='verified_template' and (not allow_template or saved['phrases']!=fixed
                or saved['model'] is not None or saved.get('failed_provider')!='antigravity'):
            raise ValueError('固定模板或降级回执不符')
        proof = dict(provider=saved['provider'], model=saved['model'], facts_sha256=facts_sha,
                     wording_sha256=sha(path))
    return saved['phrases'], proof
