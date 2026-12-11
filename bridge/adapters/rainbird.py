"""Rain Bird ESP-ME3 through its LNK2 WiFi module, using pyrainbird (local, encrypted).

The LNK2 is slow and fragile (84 ms average ping, spikes to 2.2 s, via a WiFi extender),
so every request goes through one lock, one at a time, with a timeout and retries with
growing pauses. Stations are checked with get_zone_states(), the per-station on/off mask,
which is the truth the bridge relies on. The combined state call is used only for the
extras (time left, rain delay): its active_station field is unfinished in pyrainbird.

Rain Bird has no "stop one station" command, only "stop irrigation", so stop() first
checks that the station asked about is the one running and leaves anything else alone.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable

import aiohttp
from pyrainbird.async_client import create_controller
from pyrainbird.exceptions import (RainbirdApiException, RainbirdAuthException,
                                   RainbirdDeviceNackError)

from bridge.adapters.base import DeviceError, DeviceOffline
from bridge.models import RAIN_BIRD, ControllerStatus, ValveRef

log = logging.getLogger("bridge.rainbird")

STATIONS = range(1, 17)       # ESP-ME3 with the station modules fitted: 16
MIN_GAP_SECONDS = 1.0         # pyrainbird's own minimum pause between requests
RAIN_DELAY_EVERY = 3600       # seconds between rain delay reads: it changes rarely
SIGNAL_EVERY = 3600           # seconds between WiFi signal reads
# The LNK2 kept freezing again ~7 minutes after it came back (03/11/2026), so after a
# dropout only the station check is asked for this long before the extras resume.
QUIET_AFTER_RECOVERY = 900


class RainBirdLocal:
    controller = RAIN_BIRD
    can_control = True
    # The LNK2 drops out for a minute or two now and then (31/10/2026). Wait about six
    # minutes of failed polls before telling your phone, so hiccups don't cry wolf.
    alert_after_failures = 6

    def __init__(self, section, *, factory=create_controller,
                 sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
                 clock: Callable[[], float] = time.monotonic):
        self.section = section
        self.factory = factory
        self.sleep = sleep
        self.clock = clock
        self._lock = asyncio.Lock()   # rule 7: one request at a time, whoever asks
        self._session: aiohttp.ClientSession | None = None
        self._ctl = None
        self._extras_ok = True        # combined state call supported by this firmware
        self._rain_delay: int | None = None
        self._rain_delay_at: float | None = None
        self._rssi: int | None = None
        self._signal_at: float | None = None
        self._signal_ok = True        # firmware answers getWifiParams
        self._failing = False         # the last status check got no answer
        self._confirm_delay = False   # a rain delay was just set and must be read back
        self._quiet_until = 0.0       # no extra questions before this (clock time)

    async def _call(self, what: str, fn, *, read: bool = False):
        """One request, with retries. `read=True` for status reads: a busy LNK2 answers
        those with a NACK too, so for reads a NACK is retried like a timeout."""
        s = self.section
        last: Exception | None = None
        async with self._lock:
            for attempt in range(1, s.retries + 1):
                try:
                    if self._ctl is None:
                        if self._session is None:
                            self._session = aiohttp.ClientSession()
                        self._ctl = await asyncio.wait_for(
                            self.factory(self._session, s.host, s.password, min_delay=MIN_GAP_SECONDS),
                            timeout=s.timeout_seconds * 2)   # first contact also works out http/https
                    return await asyncio.wait_for(fn(self._ctl), timeout=s.timeout_seconds)
                except RainbirdAuthException as e:
                    self._ctl = None
                    raise DeviceError("the Rain Bird rejected the password in config.toml") from e
                except RainbirdDeviceNackError as e:
                    if not read:
                        # A command the controller understood and said no to: retrying won't help.
                        raise DeviceError(f"the Rain Bird refused {what}: {e}") from e
                    last = e
                except (RainbirdApiException, asyncio.TimeoutError, aiohttp.ClientError, OSError) as e:
                    # Keep the same connection: setting up a new one costs the LNK2 extra
                    # requests (it re-tests https, then http) just when it's struggling.
                    last = e
                if attempt < s.retries:
                    await self.sleep(2 ** attempt)
        raise DeviceOffline(f"no answer to {what} after {s.retries} tries ({last.__class__.__name__}: {last})")

    async def status(self) -> ControllerStatus:
        try:
            states = await self._call("the station check", lambda c: c.get_zone_states(), read=True)
        except DeviceOffline:
            self._failing = True
            raise
        if self._failing:
            self._failing = False
            self._quiet_until = self.clock() + QUIET_AFTER_RECOVERY
            log.info("Rain Bird answering again; only the station check for the next %d min",
                     QUIET_AFTER_RECOVERY // 60)
        quiet = self.clock() < self._quiet_until
        active = sorted(n for n in states.active_set if n in STATIONS)
        watering: dict[ValveRef, float | None] = {ValveRef(RAIN_BIRD, None, n): None for n in active}
        raw = {"active_stations": active}
        rain_delay = None
        if self._extras_ok and not quiet:
            try:
                cs = await self._call("the controller state", lambda c: c.get_combined_controller_state())
                rain_delay = cs.delay_setting
                raw.update(remaining_s=cs.remaining_runtime, rain_sensor=cs.sensor_state,
                           seasonal_adjust=cs.seasonal_adjust, device_time=str(cs.device_time))
                if len(watering) == 1 and cs.remaining_runtime:
                    watering[next(iter(watering))] = float(cs.remaining_runtime)
            except DeviceOffline as e:
                log.info("Rain Bird extras skipped this time: %s", e)   # the station check worked
            except DeviceError as e:
                log.info("this Rain Bird doesn't support the combined state call; skipping it (%s)", e)
                self._extras_ok = False
        now = self.clock()
        # Just set from the app: read it back even in the quiet spell, so it's confirmed.
        if rain_delay is None and (not quiet or self._confirm_delay):
            # A second request every poll doubled the LNK2's load; the rain delay rarely changes.
            if self._rain_delay_at is None or now - self._rain_delay_at >= RAIN_DELAY_EVERY:
                try:
                    self._rain_delay = await self._call("the rain delay", lambda c: c.get_rain_delay(), read=True)
                    self._rain_delay_at = now
                    self._confirm_delay = False
                except DeviceError:
                    pass
        if rain_delay is None:
            rain_delay = self._rain_delay
        if not quiet and self._signal_ok and (self._signal_at is None or now - self._signal_at >= SIGNAL_EVERY):
            await self._read_signal(now)
        if self._rssi is not None:
            raw["rssi_dbm"] = self._rssi
        return ControllerStatus(online=True, watering=watering, rain_delay_days=rain_delay,
                                signal_pct=rssi_to_pct(self._rssi), raw=raw)

    async def _read_signal(self, now: float) -> None:
        """The LNK2's WiFi signal. Its reply also carries the WiFi password, so only the
        signal number is kept: the rest is never logged, stored or passed on."""
        try:
            rssi = await self._call("the WiFi signal", lambda c: _rssi_only(c), read=True)
        except DeviceOffline:
            return
        except DeviceError as e:
            log.info("this Rain Bird doesn't report its WiFi signal; not asking again (%s)", e)
            self._signal_ok = False
            return
        self._signal_at = now
        if rssi is not None:
            self._rssi = int(rssi)
            log.info("Rain Bird WiFi signal %d dBm (%s)", self._rssi, signal_words(self._rssi))

    async def start(self, valve: ValveRef, minutes: float) -> None:
        station = _station(valve)
        if minutes != int(minutes) or not 1 <= minutes <= 240:
            raise DeviceError(f"the Rain Bird runs whole minutes from 1 to 240, not {minutes:g}")
        log.info("Rain Bird: start station %d for %d min", station, int(minutes))
        await self._call(f"start station {station}", lambda c: c.irrigate_zone(station, int(minutes)))

    async def stop(self, valve: ValveRef) -> None:
        station = _station(valve)
        states = await self._call("the station check", lambda c: c.get_zone_states(), read=True)
        if station not in states.active_set:
            log.info("Rain Bird: station %d isn't running; nothing to stop", station)
            return
        log.info("Rain Bird: stop (station %d is the one running)", station)
        await self._call("stop", lambda c: c.stop_irrigation())

    async def stop_all(self) -> None:
        log.info("Rain Bird: stop all")
        await self._call("stop", lambda c: c.stop_irrigation())

    async def set_rain_delay(self, days: int) -> None:
        log.info("Rain Bird: rain delay %d day(s)", days)
        await self._call("the rain delay", lambda c: c.set_rain_delay(days))
        self._rain_delay_at = None   # read it back on the next status, so it can be confirmed
        self._confirm_delay = True

    async def close(self) -> None:
        if self._session is not None:
            await self._session.close()


async def _rssi_only(ctl) -> int | None:
    params = await ctl.get_wifi_params()
    return params.rssi   # nothing else from this reply leaves here (it includes the WiFi password)


def rssi_to_pct(rssi: int | None) -> float | None:
    """dBm to a rough 0-100 %: -50 dBm or better is 100 %, -100 dBm is 0 %."""
    if rssi is None:
        return None
    return float(max(0, min(100, 2 * (rssi + 100))))


def signal_words(rssi: int) -> str:
    if rssi >= -60:
        return "good"
    if rssi >= -70:
        return "fair"
    if rssi >= -80:
        return "weak"
    return "very weak: expect drop-outs"


def _station(valve: ValveRef) -> int:
    if valve.controller != RAIN_BIRD or valve.station not in STATIONS:
        raise DeviceError(f"{valve} isn't a Rain Bird station 1-16")
    return valve.station
