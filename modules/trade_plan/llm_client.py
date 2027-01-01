"""Module 2 Pluggable OpenAI-Compatible LLM Client (Zero Exchange Keys)."""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.request
from typing import Any


class OpenAICompatibleLLMClient:
    """Implements `LLMClientPort` against any OpenAI-compatible `/chat/completions` API.

    Supports OpenAI, DeepSeek, Qwen, OpenRouter, Gemini OpenAI-compat, and local vLLM/Ollama.
    API key is read from config in memory and never logged.
    """

    def __init__(
        self,
        base_url: str,
        api_key: str,
        model: str,
        enable_web_search: bool = True,
        timeout: float = 45.0,
    ) -> None:
        self.base_url = (base_url or "https://api.openai.com/v1").rstrip("/")
        self.api_key = api_key
        self.model = model or "gpt-4o-mini"
        self.enable_web_search = enable_web_search
        self.timeout = timeout

    @property
    def is_configured(self) -> bool:
        return bool(self.api_key and self.api_key.strip())

    def generate_json(
        self,
        system_prompt: str,
        user_prompt: str,
        schema: dict[str, Any],
    ) -> dict[str, Any]:
        if not self.is_configured:
            raise RuntimeError("未配置 QUANTX_LLM_API_KEY")

        endpoint = (
            self.base_url
            if self.base_url.endswith("/chat/completions")
            else f"{self.base_url}/chat/completions"
        )
        payload: dict[str, Any] = {
            "model": self.model,
            "temperature": 0.2,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
        }
        # Enable native web search option when using models that accept web_search_options
        if self.enable_web_search and any(k in self.model.lower() for k in ("search", "sonar", "online")):
            payload["web_search_options"] = {"search_context_size": "medium"}

        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(
            endpoint,
            data=body,
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {self.api_key}",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                raw = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")[:300]
            raise RuntimeError(f"LLM HTTP {exc.code}: {detail}") from exc
        except Exception as exc:
            raise RuntimeError(f"LLM 请求失败: {exc}") from exc

        choices = raw.get("choices") or []
        if not choices:
            raise RuntimeError("LLM 响应为空")
        content = ((choices[0].get("message") or {}).get("content") or "").strip()
        return _extract_json_object(content)


def _extract_json_object(text: str) -> dict[str, Any]:
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    try:
        parsed = json.loads(cleaned)
        if isinstance(parsed, dict):
            return parsed
        if isinstance(parsed, list):
            return {"plans": parsed}
    except json.JSONDecodeError:
        pass
    m = re.search(r"\{[\s\S]*\}", cleaned)
    if m:
        parsed = json.loads(m.group(0))
        if isinstance(parsed, dict):
            return parsed
    raise ValueError("无法从 LLM 输出解析合法 JSON 对象")
