from __future__ import annotations

import os
from pathlib import Path

import yaml

DEFAULTS = {
    "llm": {"base_url": "http://localhost:11434/v1", "model": "qwen2.5:3b", "api_key_env": "LLM_API_KEY", "timeout_s": 600},
    "window": {"before_min": 15, "after_min": 2},
    "cooldown_min": 10,
    "sources": [],
    "notify": {"telegram": {"token_env": "TELEGRAM_TOKEN", "chat_id_env": "TELEGRAM_CHAT_ID"}, "reports_dir": "reports"},
}


def load(path: str | None = None) -> dict:
    path = path or os.environ.get("DOZORNY_CONFIG", "config.yaml")
    data = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
    cfg = {}
    for key, default in DEFAULTS.items():
        value = data.get(key, default)
        if isinstance(default, dict):
            value = {**default, **(value or {})}
        cfg[key] = value
    return cfg
