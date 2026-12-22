"""Runtime settings, read from environment variables (and a local `.env`) only.

Secrets never live in code or in git: `.env` is git-ignored, `.env.example` documents the variables.
"""

from __future__ import annotations

from datetime import date
from enum import StrEnum
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Environment(StrEnum):
    LOCAL = "local"
    CI = "ci"
    DEMO = "demo"


class Settings(BaseSettings):
    """All Pactline settings. Every field maps to a `PACTLINE_<NAME>` environment variable."""

    model_config = SettingsConfigDict(
        env_prefix="PACTLINE_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        env_ignore_empty=True,  # `PACTLINE_PG_APP_PASSWORD=` in .env means "not set"
    )

    env: Environment = Environment.LOCAL
    log_level: str = Field(default="INFO", pattern="^(DEBUG|INFO|WARNING|ERROR|CRITICAL)$")

    # Metadata store (PostgreSQL). The password has no default on purpose.
    pg_host: str = "localhost"
    pg_port: int = Field(default=5432, ge=1, le=65535)
    pg_db: str = "pactline"
    pg_user: str = "pactline"
    pg_password: SecretStr | None = None
    # Least-privilege login roles (NFR-07). `pactline db upgrade` creates them with these
    # passwords; the app then connects as `pactline_app`. Unset: the app uses `pg_user`.
    pg_app_password: SecretStr | None = None
    pg_readonly_password: SecretStr | None = None
    # Any SQLAlchemy URL overrides PostgreSQL, e.g. `sqlite:///data/metadata.sqlite` for tests and
    # the demo (ADR-0003). It may contain a password: never log it.
    metadata_url: SecretStr | None = None

    # REST API (Stage 6). Write routes need this key in `X-API-Key`; without it they refuse.
    api_key: SecretStr | None = None
    api_host: str = "127.0.0.1"
    api_port: int = Field(default=8000, ge=1, le=65535)

    # Alerts (Stage 8, FR-19). Without a webhook, alerts are logged and stored (shown in the UI).
    # The URL is a secret (it carries the channel's token): never logged or stored.
    alert_webhook_url: SecretStr | None = None
    alert_webhook_format: Literal["auto", "slack", "discord"] = "auto"
    alert_cooldown_minutes: int = Field(default=30, ge=0, le=24 * 60)  # per incident
    alert_max_per_hour: int = Field(default=20, ge=1, le=1000)  # across all incidents

    # UI and Chaos Lab (Stage 8). The UI talks to the API only (ADR-0013).
    ui_url: str = "http://127.0.0.1:8501"  # linked from alerts
    ui_port: int = Field(default=8501, ge=1, le=65535)
    api_url: str = "http://127.0.0.1:8000"  # where the UI finds the API
    chaos_enabled: bool = True  # POST /chaos; always off when env is demo

    # Anomaly detection (Stage 9, FR-16): median +/- k*MAD over the last `window` load runs of
    # each metric, judged only after `min_history` runs. Anomalies open medium incidents only.
    anomaly_enabled: bool = True
    anomaly_k: float = Field(default=3.5, gt=0, le=20)
    anomaly_window: int = Field(default=168, ge=3, le=10_000)  # one week of hourly batches (T-MON-005)
    anomaly_min_history: int = Field(default=14, ge=3, le=10_000)

    # AI incident summaries and drafting (Stage 9, FR-04, FR-20; ADR-0006, ADR-0014). A local Ollama
    # server only; prompts hold metadata, never data rows. Without it, summaries use the template.
    ai_enabled: bool = True
    ollama_url: str = "http://127.0.0.1:11434"
    ai_model: str = "qwen3:4b"  # chosen by `pactline ai eval` (docs/qa/ai-evaluation.md)
    ai_timeout_s: float = Field(default=120.0, gt=0, le=600)
    ai_keep_alive: str = Field(default="0s", pattern=r"^\d+(ms|s|m|h)$")  # unload after answering

    # Warehouse (DuckDB). Memory cap per ADR-0007.
    warehouse_path: Path = Path("data/warehouse/pactline.duckdb")
    duckdb_memory_limit: str = Field(default="1.5GB", pattern=r"^\d+(\.\d+)?(MB|GB)$")

    contracts_dir: Path = Path("contracts")

    # Pipelines (Stage 4). Landing is any fsspec URL or local path (ADR-0005).
    landing_url: str = "data/landing"
    cmapss_dir: Path = Path("data/landing/cmapss")
    dbt_project_dir: Path = Path("transform")
    sim_seed: int = 7
    sim_start: date = date(2026, 1, 1)
    sim_days: int = Field(default=60, ge=1, le=366)
    weather_url: str = "https://archive-api.open-meteo.com/v1/archive"

    @property
    def chaos_allowed(self) -> bool:
        return self.chaos_enabled and self.env is not Environment.DEMO

    def postgres_conninfo(self) -> str:
        """libpq connection string. Contains the password: never log or print it."""
        if self.pg_password is None:
            raise ValueError("PACTLINE_PG_PASSWORD is not set (copy .env.example to .env)")
        return (
            f"host={self.pg_host} port={self.pg_port} dbname={self.pg_db} "
            f"user={self.pg_user} password={self.pg_password.get_secret_value()}"
        )


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
