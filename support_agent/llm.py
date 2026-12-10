"""Minimal OpenRouter chat client, restricted to free models.

The API key is read from OPENROUTER_API_KEY (process environment first, then the
Windows user environment). It is never logged, printed or written to disk.
"""

from __future__ import annotations

import json
import os
import sys
import time
from typing import Any

import httpx

API_URL = "https://openrouter.ai/api/v1/chat/completions"
KEY_URL = "https://openrouter.ai/api/v1/key"


class LLMError(RuntimeError):
    pass


def _api_key() -> str:
    key = os.environ.get("OPENROUTER_API_KEY")
    if not key and sys.platform == "win32":
        import winreg

        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as k:
                key, _ = winreg.QueryValueEx(k, "OPENROUTER_API_KEY")
        except OSError:
            key = None
    if not key:
        raise LLMError("OPENROUTER_API_KEY is not set")
    return key


def require_free(model: str) -> str:
    if not model.endswith(":free"):
        raise LLMError(f"Only free models are allowed; {model!r} does not end in ':free'")
    return model


def free_requests_remaining() -> int | None:
    """Free-model requests left today for this key, or None if unknown."""
    r = httpx.get(KEY_URL, headers={"Authorization": f"Bearer {_api_key()}"}, timeout=30)
    r.raise_for_status()
    quota = r.json().get("data", {}).get("free_model_daily_requests") or {}
    return quota.get("remaining")


def chat_json(
    model: str,
    system: str,
    user: str,
    *,
    schema: dict[str, Any] | None = None,
    max_tokens: int = 8000,
    retries: int = 2,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Send one chat request and parse a JSON object from the reply.

    Returns (parsed_json, meta). Each attempt costs one free request, so retries
    are kept low and only happen on rate limits or server errors.
    """
    require_free(model)
    body: dict[str, Any] = {
        "model": model,
        "temperature": 0,
        "max_tokens": max_tokens,
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
    }
    if schema is not None:
        body["response_format"] = {
            "type": "json_schema",
            "json_schema": {"name": "routing", "strict": True, "schema": schema},
        }
    headers = {"Authorization": f"Bearer {_api_key()}", "X-Title": "Lisbon incident support agent"}

    last_error = ""
    for attempt in range(retries + 1):
        try:
            r = httpx.post(API_URL, json=body, headers=headers, timeout=300)
        except httpx.HTTPError as e:
            last_error = f"network error: {type(e).__name__}"
            time.sleep(5 * (attempt + 1))
            continue
        if r.status_code == 429 or r.status_code >= 500:
            last_error = f"HTTP {r.status_code}: {r.text[:200]}"
            time.sleep(10 * (attempt + 1))
            continue
        if r.status_code != 200:
            raise LLMError(f"HTTP {r.status_code}: {r.text[:300]}")
        data = r.json()
        if "error" in data:
            raise LLMError(f"OpenRouter error: {json.dumps(data['error'])[:300]}")
        content = data["choices"][0]["message"].get("content") or ""
        meta = {"model": data.get("model", model), "usage": data.get("usage", {}), "attempts": attempt + 1}
        return _parse_json(content), meta
    raise LLMError(f"Gave up after {retries + 1} attempts: {last_error}")


def _parse_json(text: str) -> dict[str, Any]:
    text = text.strip()
    if text.startswith("```"):
        text = text.split("\n", 1)[1] if "\n" in text else text
        text = text.rsplit("```", 1)[0]
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end == -1:
        raise LLMError(f"No JSON object in model reply: {text[:200]!r}")
    return json.loads(text[start : end + 1])
