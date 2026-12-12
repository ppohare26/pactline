"""Open-Meteo Historical Weather API client (free, no API key, non-commercial use).

One request per day returns 24 hourly values for each of the three fictional maintenance bases,
which sit at public airport coordinates (data-sources §4). Transient failures (HTTP 429/5xx,
timeouts, dropped connections) are retried with exponential backoff, at most 3 retries (FR-12,
DQ-13). Anything else, or running out of retries, raises `WeatherError` and nothing is written.

The landing file is the API's JSON plus the time we fetched it. Bronze rows are parsed from that
file, so re-running a day from landing gives identical rows (DQ-01) without calling the API again.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any

import httpx
from tenacity import (
    retry,
    retry_if_exception,
    stop_after_attempt,
    wait_exponential,
)

ARCHIVE_URL = "https://archive-api.open-meteo.com/v1/archive"
HOURLY = ("temperature_2m", "relative_humidity_2m")
MAX_RETRIES = 3
RETRY_STATUS = frozenset({429, 500, 502, 503, 504})


@dataclass(frozen=True)
class Base:
    code: str
    climate: str
    latitude: float
    longitude: float


# Fictional bases at public airport coordinates (desert, northern, coastal climates).
BASES = (
    Base("BASE-DSRT", "desert", 33.4343, -112.0116),
    Base("BASE-NRTH", "northern", 64.8151, -147.8564),
    Base("BASE-CSTL", "coastal", 38.7742, -9.1342),
)


class WeatherError(RuntimeError):
    pass


class TransientError(WeatherError):
    pass


def _is_transient(exc: BaseException) -> bool:
    return isinstance(exc, TransientError | httpx.TimeoutException | httpx.TransportError)


class OpenMeteoClient:
    def __init__(
        self,
        base_url: str = ARCHIVE_URL,
        transport: httpx.BaseTransport | None = None,
        timeout_s: float = 20.0,
        backoff_s: float = 1.0,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        if not base_url.startswith(("https://", "http://localhost", "http://127.0.0.1")):
            raise ValueError("the weather API must be called over https")
        self.base_url = base_url
        self.transport = transport
        self.timeout_s = timeout_s
        self.backoff_s = backoff_s
        self.attempts = 0
        self._clock = clock or (lambda: datetime.now(UTC).replace(tzinfo=None))

    def fetch_day(self, day: date, bases: tuple[Base, ...] = BASES) -> dict[str, Any]:
        """Hourly weather for `day` (UTC) at every base. Returns the landing document."""

        @retry(
            retry=retry_if_exception(_is_transient),
            stop=stop_after_attempt(MAX_RETRIES + 1),
            wait=wait_exponential(multiplier=self.backoff_s, max=30),
            reraise=True,
        )
        def call() -> Any:
            self.attempts += 1
            with httpx.Client(transport=self.transport, timeout=self.timeout_s) as client:
                resp = client.get(
                    self.base_url,
                    params={
                        "latitude": ",".join(f"{b.latitude}" for b in bases),
                        "longitude": ",".join(f"{b.longitude}" for b in bases),
                        "start_date": day.isoformat(),
                        "end_date": day.isoformat(),
                        "hourly": ",".join(HOURLY),
                        "timezone": "GMT",
                    },
                )
            if resp.status_code in RETRY_STATUS:
                raise TransientError(f"HTTP {resp.status_code} from Open-Meteo")
            if resp.status_code != 200:
                raise WeatherError(f"HTTP {resp.status_code} from Open-Meteo: {resp.text[:200]}")
            return resp.json()

        self.attempts = 0
        try:
            payload = call()
        except TransientError as exc:
            raise WeatherError(f"gave up after {MAX_RETRIES} retries: {exc}") from exc
        except httpx.HTTPError as exc:
            raise WeatherError(f"gave up after {MAX_RETRIES} retries: {exc}") from exc
        locations = payload if isinstance(payload, list) else [payload]
        if len(locations) != len(bases):
            raise WeatherError(f"expected {len(bases)} locations, got {len(locations)}")
        return {
            "source": "open-meteo-archive",
            "day": day.isoformat(),
            "fetched_at": self._clock().isoformat(timespec="seconds"),
            "bases": [b.code for b in bases],
            "responses": locations,
        }


def to_bytes(doc: dict[str, Any]) -> bytes:
    return json.dumps(doc, sort_keys=True, separators=(",", ":")).encode()


def rows(doc: dict[str, Any]) -> list[tuple[str, datetime, float | None, float | None, datetime]]:
    """Parse a landing document into `weather_hourly` rows (contract column order)."""
    fetched = datetime.fromisoformat(doc["fetched_at"])
    day = date.fromisoformat(doc["day"])
    out = []
    for code, loc in zip(doc["bases"], doc["responses"], strict=True):
        hourly = loc.get("hourly") or {}
        times = hourly.get("time") or []
        temps = hourly.get("temperature_2m") or [None] * len(times)
        hums = hourly.get("relative_humidity_2m") or [None] * len(times)
        for t, temp, hum in zip(times, temps, hums, strict=True):
            ts = datetime.fromisoformat(t)
            if ts.date() != day:
                continue
            out.append((code, ts, temp, hum, fetched))
    return out


def day_hours(day: date) -> list[str]:
    start = datetime(day.year, day.month, day.day)
    return [(start + timedelta(hours=h)).strftime("%Y-%m-%dT%H:%M") for h in range(24)]
