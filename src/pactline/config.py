"""Runtime settings, read from environment variables (and a local `.env`) only.

Secrets never live in code or in git: `.env` is git-ignored, `.env.example` documents the variables.
"""

from __future__ import annotations

from datetime import date
from enum import StrEnum
from functools import lru_cache
from pathlib import Path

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
    )

    env: Environment = Environment.LOCAL
    log_level: str = Field(default="INFO", pattern="^(DEBUG|INFO|WARNING|ERROR|CRITICAL)$")

    # Metadata store (PostgreSQL). The password has no default on purpose.
    pg_host: str = "localhost"
    pg_port: int = Field(default=5432, ge=1, le=65535)
    pg_db: str = "pactline"
    pg_user: str = "pactline"
    pg_password: SecretStr | None = None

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
