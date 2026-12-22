"""Gemini 直连请求共用的模型配置、额度识别和备用密钥选择。"""
import json
import os
import re
import urllib.request
from http.client import HTTPException
from urllib.error import HTTPError

DEFAULT_MODEL = "gemini-4-neon"
THINKING_LEVEL = "HIGH"


def generation_config(model: str, max_tokens: int) -> dict:
    if model == DEFAULT_MODEL:
        return {"maxOutputTokens": max_tokens, "thinkingConfig": {"thinkingLevel": THINKING_LEVEL}}
    return {"maxOutputTokens": max_tokens, "temperature": 0}


def generation_text(response: dict, model: str) -> str:
    if model == DEFAULT_MODEL and response.get("modelVersion") not in (None, model):
        raise RuntimeError("Gemini 返回模型与请求的 Neon 不一致")
    chunks = []
    for candidate in response.get("candidates", []):
        if model == DEFAULT_MODEL and candidate.get("finishReason") not in (None, "STOP"):
            raise RuntimeError("Neon 输出未完成")
        for part in candidate.get("content", {}).get("parts", []):
            if part.get("text") and not part.get("thought"):
                chunks.append(part["text"])
    return "\n".join(chunks).strip()


def model_metadata(model: str) -> dict:
    if model == DEFAULT_MODEL:
        return {"model": model, "thinking_level": THINKING_LEVEL}
    return {"model": model}


def backup_key(primary: str) -> str | None:
    backup = os.getenv("GEMINI_API_KEY_BACK", "").strip()
    if primary.strip() and backup and backup != primary.strip():
        return backup
    return None


def is_quota_error(status: int, detail: str) -> bool:
    if status == 402:
        return True
    if status != 429:
        return False
    # 429 的通用提示也会提到 billing。优先看具体的额度周期。
    detail = detail.lower()
    return bool(re.search(
        r"per[ _-]?(?:day|month)|/(?:day|month)|(?:daily|monthly) (?:quota|spend(?:ing)? (?:limit|cap)|limit)"
        r"|insufficient credits?|credit balance (?:exhausted|depleted)|out of credits",
        detail,
    ))


def is_quota_http_error(exc: HTTPError) -> bool:
    detail = ""
    if exc.code == 429:
        try:
            detail = str(json.loads(exc.read(65536)).get("error", {}))
        except (OSError, HTTPException, ValueError, AttributeError, RecursionError):
            pass
    return is_quota_error(exc.code, detail)


class GeminiQuotaError(RuntimeError):
    """只保留错误分类，避免上游响应进入失败记录。"""


def open_gemini(request: urllib.request.Request, timeout: int):
    try:
        return urllib.request.urlopen(request, timeout=timeout)
    except HTTPError as exc:
        # 清理失败不能导致再次上传和生成。
        if request.get_method() != "DELETE" and is_quota_http_error(exc):
            raise GeminiQuotaError(f"quota_exhausted (HTTP {exc.code})") from None
        raise
