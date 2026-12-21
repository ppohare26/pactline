"""The Ollama client (ADR-0006): request shape, errors, availability. No real server."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest

from pactline.ai.ollama import OllamaChat
from pactline.ai.summary import ModelError


def _client(handler: Any, model: str = "m:1") -> OllamaChat:
    return OllamaChat("http://ollama.test/", model, 5, "0s", transport=httpx.MockTransport(handler))


def test_chat_sends_a_greedy_json_schema_request_and_unloads() -> None:
    seen: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url == "http://ollama.test/api/chat"
        seen.append(json.loads(request.content))
        return httpx.Response(200, json={"message": {"role": "assistant", "content": '{"claims": []}'}})

    reply = _client(handler)([{"role": "user", "content": "Facts:"}], {"type": "object"})
    assert reply == '{"claims": []}'
    body = seen[0]
    assert body["model"] == "m:1" and body["format"] == {"type": "object"} and body["stream"] is False
    assert body["keep_alive"] == "0s" and body["think"] is False
    assert body["options"]["temperature"] == 0 and body["options"]["seed"] == 7


@pytest.mark.parametrize(
    ("response", "message"),
    [
        (httpx.Response(404, text="model 'm:1' not found"), "HTTP 404: model 'm:1' not found"),
        (httpx.Response(200, text="not json"), "unexpected reply from Ollama"),
        (httpx.Response(200, json={"message": {}}), "unexpected reply from Ollama"),
        (httpx.Response(200, json={"message": {"content": 3}}), "unexpected reply from Ollama"),
    ],
)
def test_errors_become_model_errors(response: httpx.Response, message: str) -> None:
    with pytest.raises(ModelError, match=message):
        _client(lambda r: response)([], {})


def test_a_connection_failure_is_a_model_error() -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    with pytest.raises(ModelError, match=r"ConnectError calling http://ollama\.test"):
        _client(refuse)([], {})


def test_available_checks_the_model_is_pulled() -> None:
    tags = {"models": [{"name": "m:1"}, {"name": "phi4-mini:latest"}]}
    assert _client(lambda r: httpx.Response(200, json=tags)).available()
    assert _client(lambda r: httpx.Response(200, json=tags), "phi4-mini").available()
    assert not _client(lambda r: httpx.Response(200, json=tags), "other").available()
    assert not _client(lambda r: httpx.Response(200, text="?")).available()

    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    assert not _client(refuse).available()
