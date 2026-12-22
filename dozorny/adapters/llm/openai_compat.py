"""Модель по OpenAI-совместимому API: Ollama, vLLM, llama.cpp, шлюзы к YandexGPT и GigaChat."""

from __future__ import annotations

import httpx

from ...core.models import Answer, Redacted


class OpenAICompatReasoner:
    def __init__(self, base_url: str, model: str, api_key: str = "", timeout_s: float = 600):
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.api_key = api_key
        self.timeout_s = timeout_s

    async def ask(self, system: str, prompt: Redacted) -> Answer:
        headers = {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}
        payload = {
            "model": self.model,
            "temperature": 0.1,
            "stream": False,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": prompt.text}],
        }
        async with httpx.AsyncClient(timeout=self.timeout_s) as client:
            r = await client.post(f"{self.base_url}/chat/completions", json=payload, headers=headers)
            r.raise_for_status()
        data = r.json()
        usage = data.get("usage") or {}
        return Answer(
            text=str(data["choices"][0]["message"]["content"]).strip(),
            prompt_tokens=int(usage.get("prompt_tokens", 0)),
            completion_tokens=int(usage.get("completion_tokens", 0)),
        )
