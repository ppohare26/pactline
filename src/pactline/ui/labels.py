"""Status labels (NFR-11): every status is shown as an icon **and** a word, so nothing is
conveyed by colour alone. Pages use these instead of colouring cells."""

from __future__ import annotations

from datetime import datetime
from typing import Any

STATUS = {
    # runs
    "succeeded": "✅ Succeeded",
    "blocked": "⛔ Blocked",
    "no_delivery": "⏸️ Not delivered",
    "nothing_to_replay": "➖ Nothing to replay",
    "failed": "❌ Failed",
    # incidents
    "open": "🔴 Open",
    "acknowledged": "🟡 Acknowledged",
    "resolved": "🟢 Resolved",
    # quarantine batches
    "replayed": "🔁 Replayed",
    "discarded": "🗑️ Discarded",
    "cleared": "🧹 Cleared",
    # alerts
    "logged": "📝 Logged",
    "sent": "📨 Sent",
    "suppressed": "🔕 Suppressed",
    # chaos jobs
    "queued": "⏳ Queued",
    "running": "⏳ Running",
}
SEVERITY = {
    "critical": "🟥 Critical",
    "high": "🟧 High",
    "medium": "🟨 Medium",
    "low": "⬜ Low",
    "error": "🟧 Error",
    "warning": "🟨 Warning",
    "info": "⬜ Info",
}
CHECK = {True: "✅ Passed", False: "❌ Failed", None: "➖ Not evaluated"}
VERDICT = {"breaking": "⛔ Breaking", "non-breaking": "✅ Non-breaking", "no changes": "➖ No changes"}


def status(value: str | None) -> str:
    if value is None:
        return "—"
    return STATUS.get(value, value.replace("_", " ").capitalize())


def severity(value: str | None) -> str:
    if value is None:
        return "—"
    return SEVERITY.get(value, value.capitalize())


def check(passed: bool | None) -> str:
    return CHECK[passed]


def verdict(value: str) -> str:
    return VERDICT.get(value, value)


def when(value: str | None) -> str:
    """An ISO timestamp from the API, shortened for tables (UTC)."""
    if not value:
        return "—"
    try:
        return datetime.fromisoformat(value).strftime("%Y-%m-%d %H:%M UTC")
    except ValueError:
        return value


def score(value: float | None) -> str:
    return "—" if value is None else f"{value:.0%}"


def table(rows: list[dict[str, Any]], columns: dict[str, str]) -> list[dict[str, Any]]:
    """Keep and rename columns for display (`columns`: API field -> heading)."""
    return [{heading: row.get(field) for field, heading in columns.items()} for row in rows]
