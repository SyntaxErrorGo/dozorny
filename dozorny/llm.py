"""Вызов модели по OpenAI-совместимому API: Ollama, vLLM, YandexGPT через шлюз и так далее."""
from __future__ import annotations

import os
from dataclasses import dataclass

import httpx

SYSTEM = """Ты помощник дежурного инженера. Тебе дают алерт и данные, собранные вокруг него: метрики и логи.
Правила:
- Опирайся только на данные ниже. Ничего не выдумывай. Если данных мало, так и скажи.
- Каждую мысль подтверждай цитатой из данных: строкой лога или числом из метрик.
- Отвечай по-русски, коротко, без вступлений.
Формат ответа строго такой:
Вероятная причина: одно-два предложения.
Доказательства: 2-4 пункта с цитатами.
Что проверить: 2-4 пункта с конкретными командами.
Уверенность: низкая, средняя или высокая, и почему."""


@dataclass
class Answer:
    text: str
    prompt_tokens: int
    completion_tokens: int


class LLM:
    def __init__(self, cfg: dict):
        self.base_url = cfg["base_url"].rstrip("/")
        self.model = cfg["model"]
        self.timeout = float(cfg.get("timeout_s", 600))
        self.api_key = os.environ.get(cfg.get("api_key_env", "LLM_API_KEY"), "")

    async def ask(self, user_prompt: str) -> Answer:
        headers = {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}
        payload = {
            "model": self.model,
            "temperature": 0.1,
            "stream": False,
            "messages": [{"role": "system", "content": SYSTEM}, {"role": "user", "content": user_prompt}],
        }
        async with httpx.AsyncClient(timeout=self.timeout) as client:
            r = await client.post(f"{self.base_url}/chat/completions", json=payload, headers=headers)
            r.raise_for_status()
        data = r.json()
        usage = data.get("usage") or {}
        return Answer(
            text=data["choices"][0]["message"]["content"].strip(),
            prompt_tokens=int(usage.get("prompt_tokens", 0)),
            completion_tokens=int(usage.get("completion_tokens", 0)),
        )
