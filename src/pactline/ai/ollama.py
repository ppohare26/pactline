"""A minimal client for a local Ollama server (ADR-0006): one chat call with a JSON-schema output.

Only the incident's metadata facts are sent, and only to `ollama_url` (this machine by default).
The model is unloaded right after the answer (`keep_alive`), so it holds memory only while it
writes (NFR-04). Sampling is greedy with a fixed seed, so a summary is repeatable.
"""

from __future__ import annotations

from typing import Any

import httpx

from pactline.ai.summary import ModelError
from pactline.config import Settings


class OllamaChat:
    def __init__(
        self,
        base_url: str,
        model: str,
        timeout_s: float = 120.0,
        keep_alive: str = "0s",
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.keep_alive = keep_alive
        self.client = httpx.Client(timeout=timeout_s, transport=transport)

    def __call__(self, messages: list[dict[str, str]], schema: dict[str, Any]) -> str:
        body = {
            "model": self.model,
            "messages": messages,
            "format": schema,
            "stream": False,
            "think": False,  # reasoning models: answer directly
            "keep_alive": self.keep_alive,
            "options": {"temperature": 0, "seed": 7, "num_ctx": 4096},
        }
        try:
            r = self.client.post(f"{self.base_url}/api/chat", json=body)
        except httpx.HTTPError as exc:
            raise ModelError(f"{type(exc).__name__} calling {self.base_url}") from exc
        if r.status_code != 200:
            raise ModelError(f"HTTP {r.status_code}: {r.text[:200]}")
        try:
            content = r.json()["message"]["content"]
        except (ValueError, KeyError, TypeError) as exc:
            raise ModelError("unexpected reply from Ollama") from exc
        if not isinstance(content, str):
            raise ModelError("unexpected reply from Ollama")
        return content

    def available(self) -> bool:
        """The server answers and has the model pulled."""
        try:
            r = self.client.get(f"{self.base_url}/api/tags", timeout=3.0)
            names = {m.get("name") for m in r.json().get("models", [])}
        except (httpx.HTTPError, ValueError, AttributeError):
            return False
        return self.model in names or f"{self.model}:latest" in names


def from_settings(settings: Settings, model: str | None = None) -> OllamaChat | None:
    """The configured model client, or None when AI is off."""
    name = model or settings.ai_model
    if not settings.ai_enabled or not name:
        return None
    return OllamaChat(settings.ollama_url, name, settings.ai_timeout_s, settings.ai_keep_alive)
