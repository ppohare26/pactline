"""Open-Meteo client: retries with backoff, at most 3 (FR-12, DQ-13, T-PIPE-004), and parsing."""

from __future__ import annotations

from datetime import date, datetime

import httpx
import pytest

from pactline.sources import weather
from pactline.sources.weather import BASES, OpenMeteoClient, WeatherError
from tests.pipeline_helpers import fixed_clock, weather_transport

DAY = date(2026, 1, 5)


def client(transport: httpx.BaseTransport) -> OpenMeteoClient:
    return OpenMeteoClient(transport=transport, backoff_s=0, clock=fixed_clock)


@pytest.mark.parametrize("status", [429, 500, 502, 503, 504])
def test_transient_status_is_retried_then_succeeds(status: int) -> None:
    calls: list[str] = []
    c = client(weather_transport(fail_first=3, status=status, calls=calls))
    doc = c.fetch_day(DAY)
    assert len(calls) == 4 and c.attempts == 4  # 3 retries, then success
    assert len(weather.rows(doc)) == 72


def test_gives_up_after_three_retries() -> None:
    calls: list[str] = []
    with pytest.raises(WeatherError, match="gave up after 3 retries"):
        client(weather_transport(always=503, calls=calls)).fetch_day(DAY)
    assert len(calls) == 4


def test_timeouts_are_retried() -> None:
    n = {"calls": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        n["calls"] += 1
        if n["calls"] == 1:
            raise httpx.ReadTimeout("slow", request=request)
        return weather_transport().handle_request(request)

    doc = client(httpx.MockTransport(handler)).fetch_day(DAY)
    assert n["calls"] == 2 and doc["day"] == DAY.isoformat()


def test_connection_errors_give_up_cleanly() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    with pytest.raises(WeatherError, match="gave up"):
        client(httpx.MockTransport(handler)).fetch_day(DAY)


@pytest.mark.parametrize("status", [400, 401, 404])
def test_client_errors_fail_without_retry(status: int) -> None:
    calls: list[str] = []
    with pytest.raises(WeatherError, match=f"HTTP {status}"):
        client(weather_transport(always=status, calls=calls)).fetch_day(DAY)
    assert len(calls) == 1


def test_request_asks_for_every_base_in_utc() -> None:
    calls: list[str] = []
    client(weather_transport(calls=calls)).fetch_day(DAY)
    url = httpx.URL(calls[0])
    assert url.params["timezone"] == "GMT"
    assert url.params["start_date"] == url.params["end_date"] == "2026-01-05"
    assert len(url.params["latitude"].split(",")) == len(BASES)
    assert url.params["hourly"] == "temperature_2m,relative_humidity_2m"


def test_wrong_number_of_locations_is_an_error() -> None:
    transport = httpx.MockTransport(lambda r: httpx.Response(200, json={"hourly": {}}))
    with pytest.raises(WeatherError, match="expected 3 locations"):
        client(transport).fetch_day(DAY)


def test_rows_and_landing_document() -> None:
    doc = client(weather_transport()).fetch_day(DAY)
    assert doc["fetched_at"] == "2026-03-05T12:00:00"
    rows = weather.rows(doc)
    assert {r[0] for r in rows} == {b.code for b in BASES}
    assert rows[0][1] == datetime(2026, 1, 5, 0, 0) and rows[0][4] == fixed_clock()
    assert weather.to_bytes(doc) == weather.to_bytes(dict(reversed(list(doc.items()))))  # canonical


def test_rows_skip_hours_outside_the_day() -> None:
    doc = client(weather_transport()).fetch_day(DAY)
    doc["responses"][0]["hourly"]["time"][0] = "2026-01-04T23:00"
    assert len(weather.rows(doc)) == 71


def test_plain_http_is_refused() -> None:
    with pytest.raises(ValueError, match="https"):
        OpenMeteoClient(base_url="http://archive-api.open-meteo.com/v1/archive")
