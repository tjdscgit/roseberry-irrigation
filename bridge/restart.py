"""Turns the Rain Bird off and on at its smart plug when it stops answering.

The Rain Bird's WiFi module (LNK2) sometimes freezes until its power is cycled. The Rain Bird
is plugged into its own Meross plug, which Home Assistant can switch; the bridge decides when.

The plug is only switched when all of these are true:
  * the Rain Bird has given no answer at all for `rainbird_restart_minutes`;
  * no zone the bridge knows about could still be watering (it waits for the zone's time to
    run out, since cutting the power would cut the zone short);
  * the shed PC can reach the router (otherwise the fault is the WiFi, not the Rain Bird);
  * the plug answers and is on. A plug someone switched off is left off;
  * it hasn't been restarted within `rainbird_restart_gap_minutes`, or MAX_PER_DAY times
    in the last 24 hours.

The Rain Bird must never be left without power, so a note is saved on this PC before the plug
goes off and removed only once the plug reports it's on. If the bridge or the PC stops in
between, the next start-up finds the note and turns the plug back on.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

import aiohttp

from bridge.adapters.base import DeviceError, DeviceOffline
from bridge.models import RAIN_BIRD
from bridge.timeutil import iso, parse, utcnow

if TYPE_CHECKING:
    from bridge.config import HomeAssistantSection
    from bridge.core import Bridge

log = logging.getLogger("bridge.restart")

TICK_SECONDS = 30
OFF_SECONDS = 15                            # long enough for the controller to lose power fully
MIN_FAILURES = 3                            # polls in a row with no answer, however long it's been
ON_CHECKS = 4                               # tries at turning the plug on before leaving it to the next tick
CHECK_SECONDS = 3                           # between switching the plug and asking whether it did
CHECK_AGAIN_AFTER = timedelta(seconds=90)   # ask the Rain Bird again once it's had time to start up
GIVE_IT = timedelta(minutes=10)             # not back by then: the restart didn't help
MAX_PER_DAY = 4
DAY = timedelta(hours=24)


class Plug(Protocol):
    async def is_on(self) -> bool: ...
    async def switch(self, on: bool) -> None: ...
    async def close(self) -> None: ...


class HomeAssistantPlug:
    """One switch in Home Assistant, by its entity id."""

    def __init__(self, cfg: HomeAssistantSection, *, session: aiohttp.ClientSession | None = None):
        self.url = cfg.url.rstrip("/")
        self.headers = {"Authorization": f"Bearer {cfg.token}"}
        self.entity = cfg.rainbird_switch
        self._session = session

    async def _ask(self, method: str, path: str, **kw):
        if self._session is None:
            self._session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10))
        try:
            async with self._session.request(method, f"{self.url}/api/{path}", headers=self.headers, **kw) as r:
                if r.status == 401:
                    raise DeviceError("Home Assistant rejected the access token (homeassistant.token)")
                if r.status == 404:
                    raise DeviceError(f"Home Assistant has no {self.entity}")
                if r.status >= 400:
                    raise DeviceError(f"Home Assistant answered HTTP {r.status}")
                return await r.json()
        except (aiohttp.ClientError, TimeoutError) as e:
            raise DeviceError(f"can't reach Home Assistant at {self.url}: {e or type(e).__name__}") from e

    async def is_on(self) -> bool:
        state = (await self._ask("GET", f"states/{self.entity}")).get("state")
        if state not in ("on", "off"):      # "unavailable": Home Assistant can't reach the plug
            raise DeviceError("the Rain Bird's plug isn't answering Home Assistant")
        return state == "on"

    async def switch(self, on: bool) -> None:
        await self._ask("POST", f"services/switch/turn_{'on' if on else 'off'}", json={"entity_id": self.entity})

    async def close(self) -> None:
        if self._session is not None:
            await self._session.close()


class RainBirdRestart:
    def __init__(self, bridge: Bridge, plug: Plug, cfg: HomeAssistantSection, data_dir: str, *,
                 now: Callable[[], datetime] = utcnow,
                 sleep: Callable[[float], Awaitable[None]] = asyncio.sleep):
        self.bridge = bridge
        self.plug = plug
        self.after = timedelta(minutes=cfg.rainbird_restart_minutes)
        self.gap = timedelta(minutes=cfg.rainbird_restart_gap_minutes)
        self.now = now
        self.sleep = sleep
        self.path = Path(data_dir) / "rainbird_plug.json"
        self.held: str | None = None               # why it isn't restarting it yet, for the log
        self.watching: datetime | None = None      # a restart whose result isn't known yet
        self.watching_for = 0                      # minutes it had been quiet before that restart
        self.nudged = False
        self.stuck_off = False                     # the "no power" alert is open
        self.power_off, self.history = self._load()

    # ------------------------------------------------------------------ what's remembered

    def _load(self) -> tuple[bool, list[datetime]]:
        """(the plug was turned off and not confirmed back on, when it was restarted)"""
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            return bool(data["power_off"]), [t for x in data["restarts"] if (t := parse(x))]
        except FileNotFoundError:
            return False, []
        except (OSError, ValueError, KeyError, TypeError) as e:
            # Can't tell, so take the safe side: make sure the plug is on.
            log.error("couldn't read %s (%s); making sure the Rain Bird's plug is on", self.path, e)
            return True, []

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"power_off": self.power_off, "restarts": [iso(t) for t in self.history]}),
                       encoding="utf-8")
        tmp.replace(self.path)

    # ------------------------------------------------------------------ deciding

    async def tick(self) -> None:
        if self.power_off:
            await self._power_on()
            return
        b, now = self.bridge, self.now()
        if b.online.get(RAIN_BIRD):
            self.held = None
            if self.watching:
                self.watching = None
                await b.alerts.notice(
                    "rainbird_restarted", "Rain Bird was restarted and is back",
                    f"It hadn't answered for {self.watching_for} min, so its plug was turned off and on.",
                    device=b._dev(RAIN_BIRD))
            return
        if self.watching:
            if not self.nudged and now - self.watching >= CHECK_AGAIN_AFTER:
                self.nudged = True
                b.rainbird_wake.set()       # rather than wait out the slow offline gap
            if now - self.watching < GIVE_IT:
                return
            self.watching = None
            await b.alerts.notice(
                "rainbird_restart_failed", "Restarting the Rain Bird didn't bring it back",
                "Its plug was turned off and on, but it still isn't answering. Check the WiFi at the "
                "Rain Bird and that its screen is on.", device=b._dev(RAIN_BIRD))
        why = self._not_yet(now)
        if why is None:
            why = await self._restart()
        if why != self.held:
            self.held = why
            if why:
                log.info("not restarting the Rain Bird: %s", why)

    def _not_yet(self, now: datetime) -> str | None:
        """Why the plug shouldn't be touched now, or None to go ahead."""
        b = self.bridge
        if b.dry_run:
            return "dry run"
        since = b.failing_since.get(RAIN_BIRD)
        if since is None or b.failures[RAIN_BIRD] < MIN_FAILURES or now - since < self.after:
            return "it hasn't been quiet for long enough yet"
        if not isinstance(b.last_error.get(RAIN_BIRD), DeviceOffline):
            return "it is answering, but with an error a restart won't fix"
        if any(v.controller == RAIN_BIRD for v in b.runs):
            return "a zone may still be watering; waiting for its time to run out"
        if b.router_up is False:
            return "the shed PC can't reach the router, so the WiFi is the problem"
        self.history = [t for t in self.history if now - t < DAY]
        if self.history and now - self.history[-1] < self.gap:
            return "it was restarted a short while ago"
        if len(self.history) >= MAX_PER_DAY:
            return f"it has been restarted {MAX_PER_DAY} times in the last 24 hours"
        return None

    # ------------------------------------------------------------------ switching

    async def _restart(self) -> str | None:
        """Off, wait, on. Returns why not, if it couldn't."""
        b = self.bridge
        async with b.locks[RAIN_BIRD]:      # nothing else talks to the Rain Bird meanwhile
            # A check or a start may have got through while waiting for the lock.
            if b.online.get(RAIN_BIRD) or (why := self._not_yet(self.now())):
                return None if b.online.get(RAIN_BIRD) else why
            try:
                if not await self.plug.is_on():
                    return "its plug is switched off, so it was left alone"
            except DeviceError as e:
                return str(e)
            now = self.now()
            quiet = int((now - b.failing_since[RAIN_BIRD]).total_seconds() // 60)
            self.power_off = True
            self.history.append(now)
            try:
                self._save()                # before the plug goes off: see the top of this file
            except OSError as e:
                self.power_off = False
                self.history.pop()
                return f"couldn't save the note that turns it back on ({e})"
            log.warning("Rain Bird quiet for %d min: turning its plug off for %d s", quiet, OFF_SECONDS)
            try:
                await self.plug.switch(False)
            except DeviceError as e:
                # It may have gone off anyway, so carry on and turn it on.
                log.warning("turning the Rain Bird's plug off: %s", e)
            await self.sleep(OFF_SECONDS)
            self.watching, self.watching_for, self.nudged = self.now(), quiet, False
            await self._power_on()
        return None

    async def _power_on(self) -> None:
        """Turn the plug on and don't take its word for it. Tried again every tick until it is."""
        err = "the plug still shows off"
        for _ in range(ON_CHECKS):
            try:
                await self.plug.switch(True)
                await self.sleep(CHECK_SECONDS)
                if await self.plug.is_on():
                    break
            except DeviceError as e:
                err = str(e)
                await self.sleep(CHECK_SECONDS)
        else:
            log.error("the Rain Bird's plug isn't back on yet: %s", err)
            if not self.stuck_off:
                self.stuck_off = True
                await self.bridge.alerts.raise_(
                    "rainbird_no_power", "The Rain Bird's plug may be stuck off",
                    f"It was turned off to restart the Rain Bird and hasn't confirmed it's back on ({err}). "
                    "The bridge keeps trying. If the Rain Bird's screen is blank, press the button on the plug.",
                    severity="critical", device=self.bridge._dev(RAIN_BIRD))
            return
        log.info("the Rain Bird's plug is on")
        self.power_off = False
        try:
            self._save()
        except OSError as e:                # harmless: the next start-up turns on a plug that's on
            log.warning("couldn't update %s: %s", self.path, e)
        self.stuck_off = False
        # Also closes one left open by an earlier run of the bridge.
        await self.bridge.alerts.clear("rainbird_no_power", device=self.bridge._dev(RAIN_BIRD),
                                       title="The Rain Bird's plug is back on", message="It has power again.")

    async def finish(self) -> None:
        """On the way out: don't leave the Rain Bird off if a restart was interrupted."""
        if self.power_off:
            await self._power_on()
