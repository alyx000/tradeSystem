"""形态复核专用。固定官方 Responses 接口，在独立进程内恢复 API 网络并限时。"""

import os
import subprocess
import sys

from utils import openai_responses

MODEL = openai_responses.ASTRA_MODEL
NETWORK_KEYS = (
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "ALL_PROXY",
    "NO_PROXY",
    "http_proxy",
    "https_proxy",
    "all_proxy",
    "no_proxy",
)


def network_settings():
    """在国内行情直连环境生效前取快照，仅交给官方 API 子进程。"""
    return {k: os.environ[k] for k in NETWORK_KEYS if k in os.environ}


def request(prompt, timeout, network):
    # 独立进程提供整次调用的硬超时，不改变行情线程的网络设置。
    keys = (
        "OPENAI_API_KEY",
        "OPENAI_MAX_OUTPUT_TOKENS",
        "SSL_CERT_FILE",
        "SSL_CERT_DIR",
        "REQUESTS_CA_BUNDLE",
        "CURL_CA_BUNDLE",
    )
    env = {k: os.environ[k] for k in keys if k in os.environ}
    if not env.get("OPENAI_API_KEY", "").strip():
        raise ValueError("未配置密钥")
    env.update({k: network[k] for k in NETWORK_KEYS if k in network})
    proc = subprocess.run(
        [
            sys.executable,
            "-B",
            openai_responses.__file__,
            "--model",
            MODEL,
            "--timeout",
            str(timeout),
            "--prompt-stdin",
        ],
        check=False,
        env=env,
        input=prompt,
        text=True,
        encoding="utf-8",
        capture_output=True,
        timeout=timeout,
    )
    if proc.returncode:
        raise ValueError("模型请求失败")
    return proc.stdout
