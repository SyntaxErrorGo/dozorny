"""Модель по OpenAI-совместимому API: Ollama, vLLM, llama.cpp, шлюзы к YandexGPT и GigaChat."""

from __future__ import annotations

import logging
from typing import Any

import httpx

from ...core.models import Answer, Redacted

log = logging.getLogger("dozorny.llm")


class OpenAICompatReasoner:
    def __init__(
        self, base_url: str, model: str, api_key: str = "", timeout_s: float = 600, structured: str = "json_schema"
    ):
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.api_key = api_key
        self.timeout_s = timeout_s
        self.structured = structured  # json_schema, json_object или none

    def _response_format(self, schema: dict[str, Any] | None) -> dict[str, Any] | None:
        if schema is None or self.structured == "none":
            return None
        if self.structured == "json_object":
            return {"type": "json_object"}
        return {"type": "json_schema", "json_schema": {"name": "diagnosis", "strict": True, "schema": schema}}

    async def ask(self, system: str, prompt: Redacted, schema: dict[str, Any] | None = None) -> Answer:
        headers = {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}
        payload: dict[str, Any] = {
            "model": self.model,
            "temperature": 0.1,
            "stream": False,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": prompt.text}],
        }
        response_format = self._response_format(schema)
        if response_format:
            payload["response_format"] = response_format
        url = f"{self.base_url}/chat/completions"
        async with httpx.AsyncClient(timeout=self.timeout_s) as client:
            r = await client.post(url, json=payload, headers=headers)
            if r.status_code == 400 and response_format:
                # сервер не умеет строгий формат: просим обычным текстом, ответ всё равно разберём и проверим
                log.warning("сервер модели отклонил response_format, повторяю без него: %s", r.text[:200])
                del payload["response_format"]
                r = await client.post(url, json=payload, headers=headers)
            r.raise_for_status()
        data = r.json()
        usage = data.get("usage") or {}
        return Answer(
            text=str(data["choices"][0]["message"]["content"]).strip(),
            prompt_tokens=int(usage.get("prompt_tokens", 0)),
            completion_tokens=int(usage.get("completion_tokens", 0)),
        )
