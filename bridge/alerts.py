"""Alerts: recorded in irrigation_alerts, pushed to your phone with ntfy.

An alert stays open until the bridge clears it, and the database allows only one
open alert of each kind per device/zone. So a device that drops out for an hour
sends one "offline" message and one "back online", not one per poll.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import datetime
from typing import Protocol

import aiohttp

from bridge.store import Store
from bridge.timeutil import iso, utcnow

log = logging.getLogger("bridge.alerts")

# ntfy's own 1-5 scale: 5 is "urgent" (pierces Do Not Disturb if you allow it in the app).
PRIORITY = {"info": 3, "warning": 4, "critical": 5}


class Notifier(Protocol):
    async def send(self, title: str, message: str, priority: int) -> None: ...


class LogNotifier:
    """Used when no ntfy topic is set: alerts still go to the log and the database."""

    async def send(self, title: str, message: str, priority: int) -> None:
        log.info("(no ntfy topic set) would notify: %s: %s", title, message)


class NtfyNotifier:
    def __init__(self, server: str, topic: str, token: str = ""):
        self.server = server.rstrip("/")
        self.topic = topic
        self.headers = {"Authorization": f"Bearer {token}"} if token else {}

    async def send(self, title: str, message: str, priority: int) -> None:
        body = {"topic": self.topic, "title": title, "message": message,
                "priority": priority, "tags": ["droplet"]}
        timeout = aiohttp.ClientTimeout(total=15)
        async with aiohttp.ClientSession(timeout=timeout) as s:
            async with s.post(self.server, json=body, headers=self.headers) as r:
                if r.status >= 400:
                    raise RuntimeError(f"ntfy answered HTTP {r.status}")


async def ping_watchdog(url: str, body: dict) -> None:
    """POST a heartbeat to the Apps Script watchdog. Google answers a web-app POST with a
    redirect to the result; following it is harmless (the script already ran)."""
    timeout = aiohttp.ClientTimeout(total=30)
    async with aiohttp.ClientSession(timeout=timeout) as s:
        async with s.post(url, json=body) as r:
            if r.status >= 400:
                raise RuntimeError(f"watchdog answered HTTP {r.status}")
            text = await r.text()
            if '"ok":false' in text.replace(" ", ""):
                raise RuntimeError("watchdog rejected the heartbeat (watchdog_secret doesn't match)")


class Alerts:
    def __init__(self, store: Store, notifier: Notifier, *, now: Callable[[], datetime] = utcnow):
        self.store = store
        self.notifier = notifier
        self.now = now

    async def _notify(self, title: str, message: str, severity: str, device: str | None = None) -> bool:
        if device and device.startswith("mock-"):
            title = "[PRETEND] " + title   # so a test alert is never mistaken for a real one
        try:
            await self.notifier.send(title, message, PRIORITY[severity])
            return True
        except Exception as e:   # a failed phone ping must never stop the bridge
            log.warning("couldn't send notification %r: %s", title, e)
            return False

    async def raise_(self, kind: str, title: str, message: str, *, severity: str = "warning",
                     device: str | None = None, zone: str | None = None, command: str | None = None) -> bool:
        """Open an alert and notify. Returns False (and stays quiet) if it was already open."""
        row = {"Kind": kind, "Severity": severity, "Device": device, "Zone": zone,
               "Command": command, "Message": f"{title}: {message}", "Raised at": iso(self.now())}
        try:
            alert_id = await self.store.open_alert(row)
        except Exception as e:
            # Database unreachable: still tell the phone, since this may be exactly why.
            log.error("couldn't record alert %s (%s); notifying anyway", kind, e)
            alert_id = "unrecorded"
        if alert_id is None:
            return False
        log.log(logging.ERROR if severity == "critical" else logging.WARNING, "ALERT %s: %s", title, message)
        if await self._notify(title, message, severity, device) and alert_id != "unrecorded":
            try:
                await self.store.update_alert(alert_id, {"Notified at": iso(self.now())})
            except Exception as e:
                log.warning("couldn't mark alert notified: %s", e)
        return True

    async def notice(self, kind: str, title: str, message: str, *, device: str | None = None,
                     zone: str | None = None) -> None:
        """A one-off heads-up: recorded already closed (so it never blocks a later one) and sent."""
        now = iso(self.now())
        row = {"Kind": kind, "Severity": "warning", "Device": device, "Zone": zone,
               "Message": f"{title}: {message}", "Raised at": now, "Cleared at": now}
        log.warning("NOTICE %s: %s", title, message)
        alert_id = await self._safe_open(row)
        if await self._notify(title, message, "warning", device) and alert_id:
            try:
                await self.store.update_alert(alert_id, {"Notified at": iso(self.now())})
            except Exception as e:
                log.warning("couldn't mark notice notified: %s", e)

    async def _safe_open(self, row: dict) -> str | None:
        try:
            return await self.store.open_alert(row)
        except Exception as e:
            log.error("couldn't record %s: %s", row["Kind"], e)
            return None

    async def clear(self, kind: str, *, device: str | None = None, zone: str | None = None,
                    title: str | None = None, message: str = "") -> bool:
        """Close an open alert. If `title` is given, tell the phone it's resolved."""
        try:
            cleared = await self.store.clear_alerts(kind, device, zone, iso(self.now()))
        except Exception as e:
            log.warning("couldn't clear alert %s: %s", kind, e)
            return False
        if cleared and title:
            log.info("RESOLVED %s: %s", title, message)
            await self._notify(title, message, "info", device)
        return bool(cleared)
