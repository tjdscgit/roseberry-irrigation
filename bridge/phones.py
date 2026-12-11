"""Live zone cards on phones running the Roseberry Irrigation Android app.

Each phone registers a UnifiedPush address (through the ntfy app) in irrigation_phones.
Whenever what's watering changes, every phone is sent the full list of cards, so a
missed message is fixed by the next one. Nothing here can start or stop a valve:
the card's Stop button goes through irrigation_commands like the web app's does.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta

import aiohttp

log = logging.getLogger("bridge.phones")

PHONES_REFRESH = timedelta(minutes=2)    # how often to re-read the list of phones
RESEND_EVERY = timedelta(minutes=10)     # re-send while something waters, in case one was missed
RETRY_FIRST = timedelta(minutes=1)       # a phone that refused: wait this long, doubling each time,
RETRY_MAX = timedelta(minutes=10)        # up to this, before trying it again
STUCK_AFTER = timedelta(days=1)          # refusing this long: say so once, by alert


def ms(t: datetime) -> int:
    return int(t.timestamp() * 1000)


def card_for(run, pretend: frozenset[str], offline: frozenset[str] = frozenset()) -> dict | None:
    """One card for one Run. None for pretend (mock) devices. While its controller isn't
    answering, the card says so (the phone shows "controller" on the card's second line)."""
    if run.valve.controller in pretend:
        return None
    ctl = run.valve.controller
    card = {
        "id": run.zone.id if run.zone else str(run.valve),
        "zone": run.zone.id if run.zone else None,
        "title": run.label,
        "controller": f"{ctl} offline – can't confirm" if ctl in offline else ctl,
        "start": ms(run.started_at) if run.known_start else None,
        "end": ms(run.started_at + timedelta(minutes=run.minutes)) if run.minutes else None,
        "by": run.requested_by or ("" if run.command_id else "controller"),
        "stopping": bool(run.stop_requested),
    }
    return card


async def post_ntfy(endpoint: str, body: bytes) -> int:
    timeout = aiohttp.ClientTimeout(total=15)
    async with aiohttp.ClientSession(timeout=timeout) as s:
        async with s.post(endpoint, data=body) as r:
            return r.status


class PhoneCards:
    def __init__(self, store, *, pretend: frozenset[str] = frozenset(),
                 send: Callable[[str, bytes], Awaitable[int]] = post_ntfy,
                 on_stuck: Callable[[str, str], Awaitable[None]] | None = None):
        self.store = store
        self.pretend = pretend
        self.send = send
        self.phones: dict[str, str] = {}          # token -> endpoint
        self._phones_at: datetime | None = None
        self.sent: dict[str, str] = {}            # endpoint -> last body sent
        self.sent_at: dict[str, datetime] = {}
        self.on_stuck = on_stuck                  # (device name, why) -> tell Taylor once
        self.retry_at: dict[str, datetime] = {}   # endpoint -> don't try before this
        self.failing_since: dict[str, datetime] = {}
        self.tries: dict[str, int] = {}           # endpoint -> refusals in a row
        self.told: set[str] = set()               # endpoints already reported as stuck
        self.device: dict[str, str] = {}          # endpoint -> phone model, for messages

    async def _refresh_phones(self, now: datetime) -> None:
        if self._phones_at and now - self._phones_at < PHONES_REFRESH:
            return
        rows = await self.store.phones()
        self.phones = {r["Token"]: r["Endpoint"] for r in rows if r.get("Endpoint")}
        self.device = {r["Endpoint"]: r.get("Device") or "a phone" for r in rows if r.get("Endpoint")}
        self._phones_at = now

    async def sync(self, runs, now: datetime, offline: frozenset[str] = frozenset()) -> None:
        await self._refresh_phones(now)
        cards = [c for c in (card_for(r, self.pretend, offline) for r in runs) if c]
        cards.sort(key=lambda c: c["title"])
        body = json.dumps({"v": 1, "cards": cards}, separators=(",", ":"))
        for endpoint in set(self.phones.values()):
            same = self.sent.get(endpoint) == body
            fresh = endpoint in self.sent_at and now - self.sent_at[endpoint] < RESEND_EVERY
            if same and (fresh or not cards):
                continue
            if endpoint in self.retry_at and now < self.retry_at[endpoint]:
                continue
            try:
                status = await self.send(endpoint, body.encode())
            except Exception as e:  # noqa: BLE001 - a phone problem must never upset the bridge
                await self._failed(endpoint, now, f"couldn't reach it ({e!r})")
                continue
            if status >= 400:
                await self._failed(endpoint, now, f"its push service answered HTTP {status}")
                continue
            self.retry_at.pop(endpoint, None)
            self.failing_since.pop(endpoint, None)
            self.tries.pop(endpoint, None)
            self.told.discard(endpoint)
            self.sent[endpoint] = body
            self.sent_at[endpoint] = now
            log.info("phone cards sent: %s", ", ".join(c["title"] for c in cards) or "nothing watering")

    async def _failed(self, endpoint: str, now: datetime, why: str) -> None:
        """A phone refused: wait before trying it again, and say so once if it goes on a day."""
        first = endpoint not in self.failing_since
        since = self.failing_since.setdefault(endpoint, now)
        self.tries[endpoint] = self.tries.get(endpoint, 0) + 1
        self.retry_at[endpoint] = now + min(RETRY_FIRST * 2 ** min(self.tries[endpoint] - 1, 4), RETRY_MAX)
        name = self.device.get(endpoint, "a phone")
        if first:
            log.warning("%s didn't take its zone cards: %s; trying it less often until it does",
                        name, why)
        if now - since >= STUCK_AFTER and endpoint not in self.told and self.on_stuck:
            self.told.add(endpoint)
            try:
                await self.on_stuck(name, why)
            except Exception as e:  # noqa: BLE001
                log.warning("couldn't send the stuck-phone alert: %r", e)
