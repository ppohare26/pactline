"""The UI's only way to the data: the REST API (ADR-0013). The API key stays on the server side:
it is read from the settings and sent as `X-API-Key`; it never reaches the browser."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import httpx

TIMEOUT_S = 30.0  # replay and discard work on the warehouse


@dataclass
class ApiCallError(Exception):
    """An API error, with the envelope's code and message, or an unreachable API (status 0)."""

    status: int
    code: str
    message: str

    def __str__(self) -> str:
        return f"{self.message} ({self.code}, HTTP {self.status})" if self.status else self.message


class ApiClient:
    def __init__(
        self,
        base_url: str,
        api_key: str | None = None,
        transport: httpx.BaseTransport | None = None,
        http: httpx.Client | None = None,
        hosted_demo: bool = False,
    ) -> None:
        """`http` is a ready-made client, e.g. the hosted demo's in-process one (ADR-0015);
        `hosted_demo` marks that client, which can never write."""
        self.base = base_url.rstrip("/") + "/api/v1"
        self.hosted_demo = hosted_demo
        self.api_key = api_key or None
        self._http = http or httpx.Client(timeout=TIMEOUT_S, transport=transport)

    @property
    def can_write(self) -> bool:
        return self.api_key is not None

    def _call(self, method: str, path: str, *, write: bool = False, **kw: Any) -> Any:
        headers = {"X-API-Key": self.api_key} if write and self.api_key else {}
        try:
            resp = self._http.request(method, self.base + path, headers=headers, **kw)
        except httpx.HTTPError as exc:
            raise ApiCallError(
                0,
                "unreachable",
                f"The API at {self.base} is not reachable ({type(exc).__name__}). Start it with `make api`.",
            ) from exc
        if resp.is_success:
            return resp.json()
        try:
            err = resp.json()["error"]
            code, message = str(err["code"]), str(err["message"])
        except (ValueError, KeyError, TypeError):
            code, message = "http_error", resp.text[:200] or resp.reason_phrase
        raise ApiCallError(resp.status_code, code, message)

    def get(self, path: str, **params: Any) -> Any:
        clean = {k: v for k, v in params.items() if v is not None and v != ""}
        return self._call("GET", path, params=clean)

    def post(self, path: str, body: Any = None, timeout_s: float | None = None) -> Any:
        """A write. `timeout_s` for slow routes (a local model writing a summary)."""
        extra = {"timeout": timeout_s} if timeout_s else {}
        return self._call("POST", path, write=True, json=body, **extra)

    def post_read(self, path: str, body: Any) -> Any:
        """A POST that only reads (validate, diff): no key needed."""
        return self._call("POST", path, json=body)

    def patch(self, path: str, body: Any) -> Any:
        return self._call("PATCH", path, write=True, json=body)

    def items(self, path: str, limit: int = 200, **params: Any) -> list[dict[str, Any]]:
        """The first page of a paginated list."""
        page: dict[str, Any] = self.get(path, limit=limit, **params)
        items: list[dict[str, Any]] = page["items"]
        return items
