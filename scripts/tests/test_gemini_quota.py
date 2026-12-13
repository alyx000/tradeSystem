import io
import json
from urllib.error import HTTPError

import pytest
from utils import gemini_quota


@pytest.mark.parametrize("status,detail,expected", [
    (402, "", True),
    (429, "Quota exceeded: requests_per_day", True),
    (429, "GenerateRequestsPerDayPerProjectPerModel", True),
    (429, "daily quota", True),
    (429, "Quota exceeded", False),
    (429, "Quota exceeded, retry in 5s", False),
    (429, "Quota exceeded for requests/minute", False),
    (429, "spend limit per minute", False),
    (429, "spend limit for a rolling 10-minute window", False),
    (429, "monthly spend limit reached", True),
    (429, "Quota exceeded: tokens/day", True),
    (429, "insufficient credits", True),
    (429, "credit balance exhausted", True),
    (429, "Too many requests", False),
    (429, "RESOURCE_EXHAUSTED", False),
    (429, "Quota exceeded, check your billing details. GenerateRequestsPerMinute", False),
    (429, "Quota exceeded per minute", False),
    (429, "Quota exceeded for requests_per_minute", False),
    (403, "billing disabled", False),
    (401, "daily quota", False),
    (503, "daily quota", False),
])
def test_quota_signals(status, detail, expected):
    assert gemini_quota.is_quota_error(status, detail) is expected


@pytest.mark.parametrize("value,expected", [("", None), (" primary ", None), (" backup ", "backup")])
def test_backup_must_be_distinct(monkeypatch, value, expected):
    monkeypatch.setenv("GEMINI_API_KEY_BACK", value)
    assert gemini_quota.backup_key("primary") == expected
    assert gemini_quota.backup_key("") is None


def test_urllib_quota_details():
    body = json.dumps({"error": {"details": [{"quotaId": "RequestsPerDay"}]}}).encode()
    assert gemini_quota.is_quota_http_error(HTTPError("url", 429, "", {}, io.BytesIO(body)))
    assert not gemini_quota.is_quota_http_error(HTTPError("url", 429, "", {}, io.BytesIO(b"invalid")))


def test_neon_high_config_keeps_output_budget():
    assert gemini_quota.generation_config("gemini-4-neon", 8192) == {
        "thinkingConfig": {"thinkingLevel": "HIGH"}, "maxOutputTokens": 8192,
    }
    assert gemini_quota.generation_config("gemini-2.5-flash", 65536) == {
        "temperature": 0, "maxOutputTokens": 65536,
    }


def test_neon_output_excludes_thoughts_and_rejects_wrong_or_incomplete_response():
    parts = [{"thought": True, "text": "思考摘要"}, {"text": "正文"}]
    candidate = {"finishReason": "STOP", "content": {"parts": parts}}
    response = {"modelVersion": "gemini-4-neon", "candidates": [candidate]}
    assert gemini_quota.generation_text(response, "gemini-4-neon") == "正文"
    with pytest.raises(RuntimeError, match="模型"):
        gemini_quota.generation_text(response | {"modelVersion": "gemini-4-hydrogen"}, "gemini-4-neon")
    candidate["finishReason"] = "MAX_TOKENS"
    with pytest.raises(RuntimeError, match="未完成"):
        gemini_quota.generation_text(response, "gemini-4-neon")
