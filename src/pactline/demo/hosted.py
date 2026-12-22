"""The hosted demo's runtime (ADR-0015): one process. The UI calls the FastAPI app in-process (no
server, no port), over a read-only demo snapshot, with no API key, no chaos and no model."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pydantic import SecretStr

from pactline.config import Environment, Settings
from pactline.demo import snapshot
from pactline.ui.client import ApiClient

BASE_URL = "http://pactline-demo"  # never resolved: requests go straight to the app


@dataclass(frozen=True)
class Demo:
    settings: Settings
    manifest: dict[str, Any]

    @property
    def notice(self) -> str:
        built = str(self.manifest["built_at"]).replace("T", " ").removesuffix("Z")
        return (
            f"Demo snapshot built on {built} UTC from seeded days of the public NASA C-MAPSS data "
            "with injected faults. Read-only: no writes, no chaos, template summaries."
        )


def demo_settings(root: Path) -> Settings:
    """Settings for an unpacked snapshot at `root`: demo mode, which mounts no write route."""
    return Settings(
        env=Environment.DEMO,
        api_key=None,
        metadata_url=SecretStr(f"sqlite:///{root / snapshot.METADATA}"),
        warehouse_path=root / snapshot.WAREHOUSE,
        contracts_dir=root / snapshot.CONTRACTS,
        landing_url=str(root / "landing"),  # nothing is loaded in the demo
        chaos_enabled=False,
        ai_enabled=False,
        alert_webhook_url=None,
        _env_file=None,  # a stray .env must not change the demo  # type: ignore[call-arg]
    )


def prepare(pin_file: Path, cache_dir: Path, *, local: Path | None = None) -> Demo:
    """Fetch and verify the pinned snapshot into `cache_dir`, and return the demo's settings."""
    pin = snapshot.Pin.load(pin_file)
    manifest = snapshot.fetch(pin, cache_dir, local=local)
    return Demo(settings=demo_settings(cache_dir / "snapshot"), manifest=manifest)


def in_process_client(settings: Settings) -> ApiClient:
    """An `ApiClient` whose requests are served by the app in this process."""
    from fastapi.testclient import TestClient  # an httpx.Client that calls an ASGI app directly

    from pactline.api.app import create_app

    http = TestClient(create_app(settings), base_url=BASE_URL, raise_server_exceptions=False)
    return ApiClient(BASE_URL, api_key=None, http=http, hosted_demo=True)
