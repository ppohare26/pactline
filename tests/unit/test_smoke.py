"""The Compose smoke check (`python -m pactline.smoke`, T-NFR-007): UI probe and exit codes."""

from __future__ import annotations

import subprocess  # nosec B404
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from pactline import smoke


@pytest.fixture
def ui() -> Iterator[dict[str, object]]:
    state: dict[str, object] = {"page": b"<!doctype html><html></html>", "status": 200}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            body = b"ok" if self.path == "/_stcore/health" else state["page"]
            self.send_response(int(state["status"]) if self.path == "/_stcore/health" else 200)  # type: ignore[call-overload]
            self.end_headers()
            self.wfile.write(body)  # type: ignore[arg-type]

        def log_message(self, *args: object) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    state["url"] = f"http://127.0.0.1:{server.server_address[1]}"
    yield state
    server.shutdown()


def test_ui_ok(ui: dict[str, object]) -> None:
    assert smoke.ui_ok(str(ui["url"])) is None
    ui["page"] = b"not html"
    assert smoke.ui_ok(str(ui["url"])) == "the first page is not HTML"
    assert (smoke.ui_ok("http://127.0.0.1:9") or "").startswith("not reachable")


def test_exit_codes(ui: dict[str, object], monkeypatch: pytest.MonkeyPatch) -> None:
    codes = iter([0, 1])
    monkeypatch.setattr(smoke.subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, next(codes)))
    assert smoke.main(["--api-url", "http://api", "--ui-url", str(ui["url"])]) == 0
    assert smoke.main(["--api-url", "http://api", "--ui-url", str(ui["url"])]) == 1  # doctor failed
    with pytest.raises(SystemExit):
        smoke.main(["--api-url", "http://api", "--ui-url", "file:///etc/passwd"])
