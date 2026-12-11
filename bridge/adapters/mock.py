"""Pretend devices, for running the bridge and its tests without touching water.

The mocks can be told to misbehave (go offline, ignore a stop, ignore a start) so
the safety rules can be tested against exactly the failures they exist for.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from datetime import datetime, timezone

from bridge.adapters.base import DeviceError, DeviceOffline
from bridge.models import ControllerStatus, ValveRef, WeatherReading


class MockValveController:
    def __init__(self, controller: str, *, max_concurrent: int = 1,
                 clock: Callable[[], float] = time.monotonic):
        self.controller = controller
        self.max_concurrent = max_concurrent
        self.clock = clock
        self._ends: dict[ValveRef, float] = {}  # running outlet -> clock time it stops itself
        self.calls: list[tuple] = []            # every request, for tests to inspect
        # Failure switches
        self.offline = False
        self.ignore_stop = False
        self.ignore_start = False
        self.ignore_duration = False   # a valve that doesn't stop itself when its time is up
        self.rain_delay_days = 0

    def _check(self, *call) -> None:
        self.calls.append(call)
        if self.offline:
            raise DeviceOffline(f"mock {self.controller} is offline")

    def _expire(self) -> None:
        if self.ignore_duration:
            return
        now = self.clock()
        for valve in [v for v, end in self._ends.items() if end <= now]:
            del self._ends[valve]

    async def start(self, valve: ValveRef, minutes: float) -> None:
        self._check("start", valve, minutes)
        if valve.controller != self.controller:
            raise DeviceError(f"{valve} doesn't belong to {self.controller}")
        if minutes <= 0:
            raise DeviceError("a run needs a positive duration")
        self._expire()
        if valve not in self._ends and len(self._ends) >= self.max_concurrent:
            raise DeviceError(f"{self.controller} is already running {self.max_concurrent} outlet(s)")
        if not self.ignore_start:
            self._ends[valve] = self.clock() + minutes * 60

    async def stop(self, valve: ValveRef) -> None:
        self._check("stop", valve)
        if not self.ignore_stop:
            self._ends.pop(valve, None)

    async def stop_all(self) -> None:
        self._check("stop_all")
        if not self.ignore_stop:
            self._ends.clear()

    async def set_rain_delay(self, days: int) -> None:
        self._check("rain_delay", days)
        self.rain_delay_days = days

    async def status(self) -> ControllerStatus:
        self._check("status")
        self._expire()
        now = self.clock()
        return ControllerStatus(
            online=True,
            watering={v: max(0, round(end - now)) for v, end in self._ends.items()},
            rain_delay_days=self.rain_delay_days,
            raw={"mock": True},
        )

    def force_watering(self, valve: ValveRef, minutes: float) -> None:
        """Tests: pretend the controller started a run by itself (its own schedule)."""
        self._ends[valve] = self.clock() + minutes * 60

    async def close(self) -> None:
        pass


class MockWeather:
    def __init__(self, station: str = "MOCK", *, offline: bool = False):
        self.station = station
        self.offline = offline

    async def read(self) -> WeatherReading:
        if self.offline:
            raise DeviceOffline("mock weather station is offline")
        return WeatherReading(
            station=self.station,
            observed_at=datetime.now(timezone.utc).replace(microsecond=0),
            temp_c=22.0, rh_pct=65.0, dew_point_c=15.1,
            wind_ms=1.2, wind_gust_ms=2.5, wind_dir_deg=90.0,
            solar_wm2=450.0, uv_index=4.0,
            rain_rate_mmhr=0.0, rain_day_mm=0.0, rain_event_mm=0.0,
            pressure_hpa=1013.0,
        )

    async def close(self) -> None:
        pass
