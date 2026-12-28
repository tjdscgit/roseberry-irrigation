"""The pump's power, read from Home Assistant (the Meross plug the pump is plugged into).

Watch-only: the bridge reads the plug's watts and never switches it. From the readings:
  * the app shows the pump's watts (device_status row "pump");
  * if a zone the pump feeds is watering but the pump draws no power for a while (tripped,
    unplugged, power cut, plug switched off), your phone hears about it;
  * if the pump runs for a long time with no zone on (a hand valve left open, or a burst
    pipe), your phone hears about that too.

Home Assistant runs in VirtualBox on the shed PC. Its address and a long-lived access
token go in config.toml under [homeassistant]; it is off until switched on there.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Protocol

import aiohttp

from bridge.adapters.base import DeviceError
from bridge.flow import FlowReader, FlowReading, FlowWatch
from bridge.timeutil import iso, parse, utcnow

if TYPE_CHECKING:
    from bridge.config import HomeAssistantSection
    from bridge.core import Bridge

log = logging.getLogger("bridge.pump")

DEVICE = "pump"                         # device_status row and alert device
OFFLINE_AFTER = 3                       # failed reads in a row before the Health tab shows it offline
ALERT_OFFLINE_AFTER = timedelta(minutes=15)   # ... and before your phone hears (its WiFi is weak)
LOW_READS = 2                           # "no power" readings in a row before the alert (no one-off blips)
WRITE_EVERY = timedelta(minutes=5)      # the row is rewritten at least this often ("last seen")
WATTS_CHANGE = 20                       # ... and whenever the watts move by this much


@dataclass(frozen=True)
class PumpReading:
    watts: float
    amps: float | None = None
    volts: float | None = None
    switch_on: bool | None = None       # the plug's own on/off; None when not known


class PumpReader(Protocol):
    async def read(self) -> PumpReading: ...
    async def close(self) -> None: ...


def _float(value) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


class HomeAssistantPump:
    """Reads the plug's sensors through Home Assistant's REST API."""

    def __init__(self, cfg: HomeAssistantSection, *, session: aiohttp.ClientSession | None = None):
        self.url = cfg.url.rstrip("/")
        self.headers = {"Authorization": f"Bearer {cfg.token}"}
        self.power = cfg.power_entity
        self.siblings = {k: v for k, v in {
            "amps": cfg.power_entity.replace("_power", "_current"),
            "volts": cfg.power_entity.replace("_power", "_voltage"),
        }.items() if cfg.power_entity.endswith("_power")}
        self.switch = cfg.switch_entity
        self._session = session

    async def _state(self, entity: str) -> str | None:
        return (await self._entity(entity)).get("state")

    async def _entity(self, entity: str) -> dict:
        if self._session is None:
            self._session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10))
        try:
            async with self._session.get(f"{self.url}/api/states/{entity}", headers=self.headers) as r:
                if r.status == 401:
                    raise DeviceError("Home Assistant rejected the access token (homeassistant.token)")
                if r.status == 404:
                    raise DeviceError(f"Home Assistant has no {entity}")
                if r.status >= 400:
                    raise DeviceError(f"Home Assistant answered HTTP {r.status}")
                return await r.json()
        except (aiohttp.ClientError, TimeoutError) as e:
            raise DeviceError(f"can't reach Home Assistant at {self.url}: {e or type(e).__name__}") from e

    async def read(self) -> PumpReading:
        watts = _float(await self._state(self.power))
        if watts is None:
            # "unavailable": Home Assistant can't reach the plug (its WiFi).
            raise DeviceError("the pump's plug isn't answering Home Assistant")
        extra = {}
        for key, entity in self.siblings.items():
            try:
                extra[key] = _float(await self._state(entity))
            except DeviceError:
                extra[key] = None
        switch_on = None
        if self.switch:
            try:
                s = await self._state(self.switch)
                switch_on = {"on": True, "off": False}.get(s or "")
            except DeviceError:
                pass
        return PumpReading(watts, extra.get("amps"), extra.get("volts"), switch_on)

    async def close(self) -> None:
        if self._session is not None:
            await self._session.close()


class HomeAssistantFlow:
    """The EsyBox's own flow and pressure, from the DAB Pumps integration. Shares the plug's connection."""

    def __init__(self, plug: HomeAssistantPump, prefix: str):
        self.plug = plug
        self.prefix = prefix.rstrip("_")

    async def read(self) -> FlowReading | None:
        # The pump's power-on counter moves with every fresh set of figures, even when the flow
        # hasn't changed, so its time is the reading's time.
        clock = await self.plug._entity(f"{self.prefix}_so_poweronseconds")
        lpm = _float(await self.plug._state(f"{self.prefix}_vf_flowliter"))
        if _float(clock.get("state")) is None or lpm is None:
            return None                     # "unavailable": no fresh figures
        return FlowReading(parse(clock["last_updated"]), lpm,
                           _float(await self.plug._state(f"{self.prefix}_vp_pressurebar")))


class PumpWatch:
    def __init__(self, bridge: Bridge, reader: PumpReader, cfg: HomeAssistantSection, *,
                 now: Callable[[], datetime] = utcnow, flow: FlowReader | None = None):
        self.bridge = bridge
        self.flow = FlowWatch(flow, cfg.running_watts) if flow else None
        self.reader = reader
        self.cfg = cfg
        self.now = now
        self.feeds = {c.strip() for c in cfg.pump_controllers.split(",") if c.strip()}
        self.failures = 0
        self.failing_since: datetime | None = None
        self.offline_alerted = False
        self.last: PumpReading | None = None
        self._written: tuple | None = None
        self._written_at: datetime | None = None
        self.low_reads = 0
        self.no_power_open = False
        self.no_power_zone: str | None = None     # zone the open "no pump power" alert is about
        self.idle_since: datetime | None = None
        self.idle_alerted = False

    # ------------------------------------------------------------------ reading

    async def tick(self) -> None:
        now = self.now()
        try:
            r = await self.reader.read()
        except Exception as e:
            await self._failed(e, now)
            return
        await self._ok(now)
        self.last = r
        running = r.watts >= self.cfg.running_watts
        await self._write(r, running, now)
        await self._check_no_power(r, running, now)
        await self._check_no_zone(r, running, now)
        if self.flow:
            mine = self._pump_runs()
            others = sum(1 for run in self.bridge.runs.values()
                         if run not in mine and run.valve.controller not in self.bridge.pretend)
            await self.flow.tick(mine, r.watts, now, others)

    async def _failed(self, err: Exception, now: datetime) -> None:
        self.failures += 1
        self.failing_since = self.failing_since or now
        log.warning("pump power reading failed (%d in a row): %s", self.failures, err)
        if self.failures == OFFLINE_AFTER:
            self._written = None
            await self.bridge._safe(self.bridge.store.upsert_device({
                "id": DEVICE, "Kind": "Pump", "Name": "Irrigation pump", "Online": False,
                "Error": str(err)[:300], "Updated at": iso(now)}), "mark pump monitor offline")
        if not self.offline_alerted and now - self.failing_since >= ALERT_OFFLINE_AFTER:
            await self.bridge.alerts.raise_(
                "device_offline", "Pump power monitor isn't answering",
                f"No reading for {int((now - self.failing_since).total_seconds() // 60)} min ({err}). "
                "Watering still works; only the pump checks are paused. Check the pump's plug and "
                "that Home Assistant is running on the shed PC.", device=DEVICE)
            self.offline_alerted = True

    async def _ok(self, now: datetime) -> None:
        if self.offline_alerted:
            await self.bridge.alerts.clear("device_offline", device=DEVICE,
                                           title="Pump power monitor is back", message="Readings are coming in again.")
        self.failures = 0
        self.failing_since = None
        self.offline_alerted = False

    async def _write(self, r: PumpReading, running: bool, now: datetime) -> None:
        key = (running, r.switch_on)
        moved = self._written is None or key != self._written[:2] or abs(r.watts - self._written[2]) >= WATTS_CHANGE
        if not moved and self._written_at and now - self._written_at < WRITE_EVERY:
            return   # every write reloads open apps, so only write when something changed
        await self.bridge._safe(self.bridge.store.upsert_device({
            "id": DEVICE, "Kind": "Pump", "Name": "Irrigation pump", "Online": True,
            "Last seen": iso(now), "Watering": running, "Error": None,
            "Raw": {"watts": round(r.watts, 1), "amps": r.amps, "volts": r.volts,
                    "switch_on": r.switch_on, "running_watts": self.cfg.running_watts,
                    "feeds": sorted(self.feeds)},
            "Updated at": iso(now)}), "write pump status")
        self._written = (running, r.switch_on, r.watts)
        self._written_at = now

    # ------------------------------------------------------------------ checks

    def _pump_runs(self) -> list:
        """Real runs on controllers the pump feeds (pretend devices don't use the pump)."""
        return [run for run in self.bridge.runs.values()
                if run.valve.controller in self.feeds and run.valve.controller not in self.bridge.pretend]

    async def _check_no_power(self, r: PumpReading, running: bool, now: datetime) -> None:
        grace = timedelta(minutes=self.cfg.no_power_minutes)
        due = [run for run in self._pump_runs()
               if run.confirmed and not run.stop_requested and now - run.started_at >= grace]
        self.low_reads = self.low_reads + 1 if due and not running else 0
        if self.no_power_open and (running or not due):
            # Pump's back, or the zone has finished: close it (tell the phone only if the pump is back).
            await self.bridge.alerts.clear(
                "no_pump_power", device=DEVICE, zone=self.no_power_zone,
                title="The pump is running again" if running else None,
                message=f"Drawing {r.watts:.0f} W.")
            self.no_power_open = False
            self.no_power_zone = None
        if self.low_reads >= LOW_READS and not self.no_power_open:
            run = due[0]
            plug = " Its plug is switched off." if r.switch_on is False else ""
            await self.bridge.alerts.raise_(
                "no_pump_power", f"{run.label} is watering but the pump isn't running",
                f"The pump is drawing {r.watts:.0f} W.{plug} The zone's valve is open but it isn't "
                "getting water. Check the pump's power and the EsyBox.",
                severity="critical", device=DEVICE, zone=run.zone.id if run.zone else None)
            self.no_power_open = True
            self.no_power_zone = run.zone.id if run.zone else None

    async def _check_no_zone(self, r: PumpReading, running: bool, now: datetime) -> None:
        limit = self.cfg.idle_alert_minutes
        if running and not self._pump_runs():
            self.idle_since = self.idle_since or now
            minutes = (now - self.idle_since).total_seconds() / 60
            if limit and minutes >= limit and not self.idle_alerted:
                await self.bridge.alerts.raise_(
                    "pump_no_zone", f"The pump has run for {minutes:.0f} min with no zone on",
                    f"It's drawing {r.watts:.0f} W. Fine if you're watering by hand. Otherwise check "
                    "for a hand valve left open or a burst pipe.", device=DEVICE)
                self.idle_alerted = True
            return
        self.idle_since = None
        if self.idle_alerted:
            await self.bridge.alerts.clear(
                "pump_no_zone", device=DEVICE,
                title="The pump has stopped" if not running else "A zone is on now",
                message=f"Drawing {r.watts:.0f} W.")
            self.idle_alerted = False
