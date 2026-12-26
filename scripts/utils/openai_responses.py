"""OpenAI 纯文本 Responses 适配器；stdout 仅成功正文，失败非零且不输出密钥/响应原文。"""
from __future__ import annotations

import argparse
import os
import re
import sys

import requests

ENDPOINT = "https://api.openai.com/v1/responses"
ASTRA_MODEL = "gpt-6.3-astra"


class ResponseFailure(Exception):
    """只携带可安全记录的固定诊断。"""


def generate(prompt: str, *, model: str, timeout: int) -> str:
    return response_text(request_payload(prompt, model=model, timeout=timeout), model=model)


def request_payload(prompt: str, *, model: str, timeout: int, output_cap: int | None = None,
                    service_tier: str | None = None, reasoning_effort: str | None = None,
                    response_schema: dict | None = None) -> dict:
    """仅在内存中返回回包，供限额任务独立核算 usage。禁止记录原文。"""
    key = (os.getenv("OPENAI_API_KEY") or "").strip()
    if not key:
        raise ResponseFailure("not authenticated: OPENAI_API_KEY missing")
    if not model.strip() or timeout <= 0:
        raise ResponseFailure("misconfigured: LLM_MODEL and positive timeout required")
    try:
        limit = int(os.getenv("OPENAI_MAX_OUTPUT_TOKENS", "4096"))
    except ValueError:
        raise ResponseFailure("misconfigured: OPENAI_MAX_OUTPUT_TOKENS invalid") from None
    if not 1 <= limit <= 32768:
        raise ResponseFailure("misconfigured: OPENAI_MAX_OUTPUT_TOKENS outside 1..32768")
    if output_cap is not None:
        if type(output_cap) is not int or output_cap < 1:
            raise ResponseFailure("misconfigured: invalid output cap")
        limit = min(limit, output_cap)
    body = {"model": model.strip(), "input": prompt, "store": False, "max_output_tokens": limit}
    if service_tier is not None:
        body["service_tier"] = service_tier
    if reasoning_effort is not None:
        body["reasoning"] = {"effort": reasoning_effort}
    if response_schema is not None:
        body["text"] = {"format": {"type": "json_schema", "name": "structured_result",
                                   "strict": True, "schema": response_schema}}
    try:
        # 固定官方 HTTPS；禁止重定向，避免凭据被配置或重定向送到其它主机。
        _observe_request()
        response = requests.post(
            ENDPOINT,
            headers={"Authorization": f"Bearer {key}"},
            json=body,
            timeout=timeout,
            allow_redirects=False,
        )
    except requests.Timeout:
        raise ResponseFailure("timeout: OpenAI request timed out") from None
    except requests.RequestException:
        raise ResponseFailure("source_failed: OpenAI network error") from None
    if response.status_code in (401, 403):
        raise ResponseFailure("not authenticated: OpenAI access denied")
    if response.status_code == 429:
        raise ResponseFailure("code 429: OpenAI quota or rate limit exceeded")
    if response.status_code != 200:
        raise ResponseFailure(f"source_failed: OpenAI HTTP {response.status_code}")
    try:
        payload = response.json()
    except ValueError:
        raise ResponseFailure("source_failed: invalid OpenAI JSON response") from None
    if not isinstance(payload, dict):
        raise ResponseFailure("source_failed: invalid OpenAI JSON response")
    _observe_request(model, payload)
    return payload


def _observe_request(model=None, payload=None):
    if not os.environ.get("TRADE_METER_ID"):
        return
    try:
        # 兼容作为独立脚本启动的调用方。
        if __package__:
            from . import schedule_meter
        else:
            import schedule_meter
        if payload is None:
            schedule_meter.count("ai")
        else:
            schedule_meter.tokens(model, payload)
    except Exception:
        pass


def check_response_model(payload: dict, *, model: str) -> None:
    if not isinstance(payload, dict):
        raise ResponseFailure("source_failed: invalid OpenAI JSON response")
    if model.strip() == ASTRA_MODEL and not re.fullmatch(
        re.escape(ASTRA_MODEL) + r"(?:-\d{4}-\d{2}-\d{2})?", str(payload.get("model", ""))
    ):
        raise ResponseFailure("source_failed: unexpected OpenAI response model")


def response_text(payload: dict, *, model: str) -> str:
    """仅接受完成、未拒答且符合模型身份约束的正文。"""
    check_response_model(payload, model=model)
    if payload.get("status") != "completed":
        raise ResponseFailure("source_failed: OpenAI response not completed")
    output = payload.get("output")
    if not isinstance(output, list):
        raise ResponseFailure("source_failed: invalid OpenAI output")
    texts = []
    for item in output:
        if not isinstance(item, dict) or item.get("type") != "message":
            continue
        if item.get("status") != "completed" or not isinstance(item.get("content"), list):
            raise ResponseFailure("source_failed: incomplete OpenAI message")
        for part in item["content"]:
            if not isinstance(part, dict):
                raise ResponseFailure("source_failed: invalid OpenAI content")
            if part.get("type") == "refusal":
                raise ResponseFailure("source_failed: OpenAI refusal")
            if part.get("type") == "output_text" and isinstance(part.get("text"), str):
                texts.append(part["text"])
    text = "\n".join(texts).strip()
    if not text:
        raise ResponseFailure("source_failed: empty OpenAI output")
    return text


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--provider", default="openai")
    parser.add_argument("--model", required=True)
    parser.add_argument("--timeout", type=int, default=180)
    prompts = parser.add_mutually_exclusive_group(required=True)
    prompts.add_argument("--prompt")
    prompts.add_argument("--prompt-stdin", action="store_true")
    parser.add_argument("--unsupported-local-files", action="store_true")
    args = parser.parse_args(argv)
    try:
        if args.provider != "openai":
            raise ResponseFailure("misconfigured: unsupported LLM_PROVIDER")
        if args.unsupported_local_files:
            raise ResponseFailure("source_failed: local files unavailable in text API")
        print(generate(sys.stdin.read() if args.prompt_stdin else args.prompt, model=args.model, timeout=args.timeout))
    except ResponseFailure as exc:
        print(str(exc), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
