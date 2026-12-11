"""Time helpers. Everything internal is timezone-aware UTC; the farm's local date is
only used for the planner's "Date" column."""

from __future__ import annotations

from datetime import datetime, timezone
from zoneinfo import ZoneInfo

FARM_TZ = ZoneInfo("Australia/Sydney")  # NSW, daylight saving included


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def iso(dt: datetime) -> str:
    """For timestamptz columns."""
    return dt.astimezone(timezone.utc).isoformat()


def iso_z(dt: datetime) -> str:
    """Same shape as the planner's JavaScript toISOString(), for its text "Created at" columns."""
    return dt.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def parse(value: str | None) -> datetime | None:
    if not value:
        return None
    dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def farm_date(dt: datetime) -> str:
    return dt.astimezone(FARM_TZ).date().isoformat()
