"""Everything the bridge reads from or writes to the planner database.

`SupabaseStore` talks to PostgREST over aiohttp with the secret key. `MemoryStore`
behaves the same way in memory, for the tests and for `--offline` trial runs.
The bridge only ever uses the methods below, so the two are interchangeable.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from typing import Protocol
from urllib.parse import quote

import aiohttp
from yarl import URL

log = logging.getLogger("bridge.store")

OPEN_STATUSES = ("pending", "sent", "running")


class StoreError(Exception):
    pass


class Store(Protocol):
    async def zones(self) -> list[dict]: ...
    async def commands(self, statuses: tuple[str, ...]) -> list[dict]: ...
    async def claim_command(self, command_id: str) -> dict | None:
        """pending -> sent, only if still pending. None if someone else got there first."""
    async def update_command(self, command_id: str, fields: dict) -> None: ...
    async def insert_command(self, row: dict) -> dict:
        """A request the bridge makes itself (a program's zone). Returns the stored row."""
    async def command_status(self, command_id: str) -> str | None: ...
    async def programs(self) -> list[dict]: ...
    async def insert_event(self, row: dict) -> str | None:
        """None if this run was already logged (same zone and start time)."""
    async def insert_run_water(self, row: dict) -> None: ...
    async def recent_run_water(self, zone: str) -> list[dict]:
        """The zone's last few water reports, newest first (bridge/flow.py)."""
    async def upsert_device(self, row: dict) -> None: ...
    async def delete_devices_with_prefix(self, prefix: str) -> None: ...
    async def insert_weather(self, row: dict) -> bool: ...
    async def open_alert(self, row: dict) -> str | None:
        """None if the same kind of alert is already open for that device/zone."""
    async def update_alert(self, alert_id: str, fields: dict) -> None: ...
    async def clear_alerts(self, kind: str, device: str | None, zone: str | None, cleared_at: str) -> int: ...
    async def phones(self) -> list[dict]: ...
    async def close(self) -> None: ...


# ---------------------------------------------------------------------------- Supabase

def _enc(text: str) -> str:
    # Spaces -> %20 and '+' -> %2B (PostgREST would read a bare '+' as a space, which
    # corrupts timestamps like ...+00:00). Dots, commas and brackets stay readable.
    return quote(text, safe=".,()")


def _col(name: str) -> str:
    """Column names with spaces are double-quoted, as PostgREST expects."""
    return f'"{name}"' if " " in name else name


def build_query(params: list[tuple[str, str]]) -> str:
    return "&".join(f"{_enc(k)}={_enc(v)}" for k, v in params)


class SupabaseStore:
    def __init__(self, url: str, key: str, *, session: aiohttp.ClientSession | None = None,
                 timeout_seconds: float = 15, attempts: int = 3):
        self.base = url.rstrip("/") + "/rest/v1/"
        self.headers = {"apikey": key, "Content-Type": "application/json"}
        # Legacy service_role keys are JWTs and also go in Authorization; the newer
        # sb_secret_ keys must only be sent as `apikey`.
        if key.startswith("eyJ"):
            self.headers["Authorization"] = f"Bearer {key}"
        self._session = session
        self._own_session = session is None
        self.timeout = aiohttp.ClientTimeout(total=timeout_seconds)
        self.attempts = attempts

    async def _sess(self) -> aiohttp.ClientSession:
        if self._session is None:
            self._session = aiohttp.ClientSession(timeout=self.timeout)
        return self._session

    async def _request(self, method: str, table: str, params: list[tuple[str, str]] | None = None,
                       body=None, prefer: str | None = None, ok_conflict: bool = False):
        url = URL(self.base + table + ("?" + build_query(params) if params else ""), encoded=True)
        headers = dict(self.headers)
        if prefer:
            headers["Prefer"] = prefer
        session = await self._sess()
        for attempt in range(1, self.attempts + 1):
            try:
                async with session.request(method, url, json=body, headers=headers, timeout=self.timeout) as r:
                    text = await r.text()
                    if r.status == 409 and ok_conflict:
                        return None
                    if r.status >= 400:
                        raise StoreError(f"{method} {table} -> HTTP {r.status}: {text[:300]}")
                    if not text:
                        return []
                    return await r.json(content_type=None)
            except (aiohttp.ClientError, asyncio.TimeoutError) as e:
                if attempt == self.attempts:
                    raise StoreError(f"{method} {table} failed after {attempt} tries: {e!r}") from e
                await asyncio.sleep(2 ** attempt)

    async def zones(self) -> list[dict]:
        return await self._request("GET", "irrigation_zones", [("select", "*")])

    async def commands(self, statuses: tuple[str, ...]) -> list[dict]:
        return await self._request("GET", "irrigation_commands", [
            ("select", "*"),
            ("Status", f"in.({','.join(statuses)})"),
            ("order", f"{_col('Requested at')}.asc"),
        ])

    async def claim_command(self, command_id: str) -> dict | None:
        rows = await self._request("PATCH", "irrigation_commands",
                                   [("id", f"eq.{command_id}"), ("Status", "eq.pending")],
                                   body={"Status": "sent"}, prefer="return=representation")
        return rows[0] if rows else None

    async def update_command(self, command_id: str, fields: dict) -> None:
        await self._request("PATCH", "irrigation_commands", [("id", f"eq.{command_id}")], body=fields)

    async def insert_command(self, row: dict) -> dict:
        rows = await self._request("POST", "irrigation_commands", body=row, prefer="return=representation")
        return rows[0]

    async def command_status(self, command_id: str) -> str | None:
        rows = await self._request("GET", "irrigation_commands",
                                   [("select", "Status"), ("id", f"eq.{command_id}")])
        return rows[0]["Status"] if rows else None

    async def programs(self) -> list[dict]:
        return await self._request("GET", "irrigation_programs", [("select", "*")])

    async def phones(self) -> list[dict]:
        return await self._request("GET", "irrigation_phones", [("select", "*")])

    async def insert_event(self, row: dict) -> str | None:
        rows = await self._request("POST", "irrigation_events", body=row,
                                   prefer="return=representation", ok_conflict=True)
        return rows[0]["id"] if rows else None

    async def insert_run_water(self, row: dict) -> None:
        await self._request("POST", "irrigation_run_water", body=row, ok_conflict=True)

    async def recent_run_water(self, zone: str) -> list[dict]:
        return await self._request("GET", "irrigation_run_water", [
            ("select", f'{_col("Flow L/min")},{_col("Pressure bar")}'), ("Zone", f"eq.{zone}"),
            (_col("Flow L/min"), "not.is.null"), ("order", f'{_col("Started at")}.desc'), ("limit", "10")])

    async def upsert_device(self, row: dict) -> None:
        await self._request("POST", "device_status", [("on_conflict", "id")], body=row,
                            prefer="resolution=merge-duplicates")

    async def delete_devices_with_prefix(self, prefix: str) -> None:
        await self._request("DELETE", "device_status", [("id", f"like.{prefix}*")])

    async def insert_weather(self, row: dict) -> bool:
        await self._request("POST", "weather_readings",
                            [("on_conflict", f"{_col('Station')},{_col('Observed at')}")],
                            body=row, prefer="resolution=ignore-duplicates")
        return True

    async def open_alert(self, row: dict) -> str | None:
        rows = await self._request("POST", "irrigation_alerts", body=row,
                                   prefer="return=representation", ok_conflict=True)
        return rows[0]["id"] if rows else None

    async def update_alert(self, alert_id: str, fields: dict) -> None:
        await self._request("PATCH", "irrigation_alerts", [("id", f"eq.{alert_id}")], body=fields)

    async def clear_alerts(self, kind: str, device: str | None, zone: str | None, cleared_at: str) -> int:
        params = [("Kind", f"eq.{kind}"), (_col("Cleared at"), "is.null"),
                  ("Device", f"eq.{device}" if device else "is.null"),
                  ("Zone", f"eq.{zone}" if zone else "is.null")]
        rows = await self._request("PATCH", "irrigation_alerts", params,
                                   body={"Cleared at": cleared_at}, prefer="return=representation")
        return len(rows or [])

    async def close(self) -> None:
        if self._own_session and self._session is not None:
            await self._session.close()


# ---------------------------------------------------------------------------- in memory

class MemoryStore:
    def __init__(self, zones: list[dict] | None = None):
        self.zone_rows = [dict(z) for z in (zones or [])]
        self.command_rows: list[dict] = []
        self.events: list[dict] = []
        self.devices: dict[str, dict] = {}
        self.run_water: list[dict] = []
        self.weather: list[dict] = []
        self.alerts: list[dict] = []
        self.program_rows: list[dict] = []
        self.phone_rows: list[dict] = []
        self.offline = False   # tests: programs and bridge-made requests fail like a lost internet

    def add_command(self, **fields) -> dict:
        row = {"id": str(uuid.uuid4()), "Status": "pending", **fields}
        self.command_rows.append(row)
        return row

    def command(self, command_id: str) -> dict:
        return next(c for c in self.command_rows if c["id"] == command_id)

    def open_alerts(self) -> list[dict]:
        return [a for a in self.alerts if not a.get("Cleared at")]

    async def zones(self) -> list[dict]:
        return [dict(z) for z in self.zone_rows]

    async def commands(self, statuses: tuple[str, ...]) -> list[dict]:
        rows = [dict(c) for c in self.command_rows if c["Status"] in statuses]
        return sorted(rows, key=lambda c: c.get("Requested at") or "")

    async def claim_command(self, command_id: str) -> dict | None:
        c = self.command(command_id)
        if c["Status"] != "pending":
            return None
        c["Status"] = "sent"
        return dict(c)

    async def update_command(self, command_id: str, fields: dict) -> None:
        self.command(command_id).update(fields)

    async def insert_command(self, row: dict) -> dict:
        if self.offline:
            raise StoreError("pretend database is unreachable")
        return dict(self.add_command(**row))

    async def command_status(self, command_id: str) -> str | None:
        c = next((c for c in self.command_rows if c["id"] == command_id), None)
        return c["Status"] if c else None

    async def programs(self) -> list[dict]:
        if self.offline:
            raise StoreError("pretend database is unreachable")
        return [dict(p) for p in self.program_rows]

    async def phones(self) -> list[dict]:
        if self.offline:
            raise StoreError("pretend database is unreachable")
        return [dict(p) for p in self.phone_rows]

    async def insert_event(self, row: dict) -> str | None:
        if row.get("Zone") and any(e.get("Zone") == row["Zone"] and e.get("Started at") == row.get("Started at")
                                   for e in self.events):
            return None
        row = {"id": str(uuid.uuid4()), **row}
        self.events.append(row)
        return row["id"]

    async def insert_run_water(self, row: dict) -> None:
        self.run_water.append(dict(row))

    async def recent_run_water(self, zone: str) -> list[dict]:
        return [r for r in reversed(self.run_water) if r["Zone"] == zone and r.get("Flow L/min")][:10]

    async def upsert_device(self, row: dict) -> None:
        self.devices.setdefault(row["id"], {}).update(row)

    async def delete_devices_with_prefix(self, prefix: str) -> None:
        for key in [k for k in self.devices if k.startswith(prefix)]:
            del self.devices[key]

    async def insert_weather(self, row: dict) -> bool:
        if not any(w["Station"] == row["Station"] and w["Observed at"] == row["Observed at"] for w in self.weather):
            self.weather.append(dict(row))
        return True

    async def open_alert(self, row: dict) -> str | None:
        for a in self.open_alerts():
            if (a["Kind"], a.get("Device"), a.get("Zone")) == (row["Kind"], row.get("Device"), row.get("Zone")):
                return None
        row = {"id": str(uuid.uuid4()), **row}
        self.alerts.append(row)
        return row["id"]

    async def update_alert(self, alert_id: str, fields: dict) -> None:
        next(a for a in self.alerts if a["id"] == alert_id).update(fields)

    async def clear_alerts(self, kind: str, device: str | None, zone: str | None, cleared_at: str) -> int:
        n = 0
        for a in self.open_alerts():
            if (a["Kind"], a.get("Device"), a.get("Zone")) == (kind, device, zone):
                a["Cleared at"] = cleared_at
                n += 1
        return n

    async def close(self) -> None:
        pass
