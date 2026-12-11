"""The interface every device adapter implements.

The command loop only ever talks to these, so a mock and a real Rain Bird are
interchangeable. Adapters do what they're told and report what the device says;
deciding whether a request is safe is the safety module's job, not theirs.
"""

from __future__ import annotations

from typing import Protocol

from bridge.models import ControllerStatus, ValveRef, WeatherReading


class DeviceError(Exception):
    """The device answered, but not the way we wanted."""


class DeviceOffline(DeviceError):
    """No answer at all: timeout, refused connection, gateway not linked."""


class DeviceWarmingUp(DeviceError):
    """Just started and hasn't heard from the device yet. Not a fault: the bridge waits,
    and treats the device as not yet available rather than offline."""


class ValveController(Protocol):
    controller: str  # models.RAIN_BIRD or models.LINKTAP

    async def start(self, valve: ValveRef, minutes: float) -> None:
        """Start one outlet. Always sends `minutes` to the device so it stops itself
        even if the bridge dies mid-run."""

    async def stop(self, valve: ValveRef) -> None: ...

    async def stop_all(self) -> None: ...

    async def status(self) -> ControllerStatus:
        """Ask the device what is actually running. This, not the command we sent,
        is the truth."""

    # Rain Bird only; LinkTap adapters don't have it.
    # async def set_rain_delay(self, days: int) -> None: ...

    async def close(self) -> None: ...


class WeatherSource(Protocol):
    async def read(self) -> WeatherReading: ...

    async def close(self) -> None: ...
