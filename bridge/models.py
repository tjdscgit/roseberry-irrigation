"""Plain data shapes shared by the command loop, the adapters and the tests."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

RAIN_BIRD = "Rain Bird"
LINKTAP = "LinkTap"
CONTROLLERS = (RAIN_BIRD, LINKTAP)


@dataclass(frozen=True)
class ValveRef:
    """One physical outlet.

    Rain Bird: device_id is None and station is 1-16.
    LinkTap: device_id is the end device's dev_id; station is the outlet number on a
    multi-zone controller, or None for a single-outlet valve like the TapLinker.
    """

    controller: str
    device_id: str | None
    station: int | None

    def __str__(self) -> str:
        if self.controller == RAIN_BIRD:
            return f"Rain Bird station {self.station}"
        if self.station is None:
            return f"LinkTap {self.device_id}"
        return f"LinkTap {self.device_id} outlet {self.station}"


@dataclass(frozen=True)
class Zone:
    """A row of irrigation_zones, reduced to what the bridge needs."""

    id: str
    name: str
    controller: str | None = None
    station: int | None = None
    device_id: str | None = None
    max_minutes: float | None = None
    block: str = ""
    ignore_rain: bool = False      # under cover: programs water it even after rain or during a rain delay

    @property
    def valve(self) -> ValveRef | None:
        """None when the zone isn't mapped to a real outlet, i.e. not controllable."""
        if self.controller == RAIN_BIRD and self.station is not None:
            return ValveRef(RAIN_BIRD, None, self.station)
        if self.controller == LINKTAP and self.device_id:
            return ValveRef(LINKTAP, self.device_id, self.station)
        return None

    @classmethod
    def from_row(cls, row: dict) -> Zone:
        def num(v):
            return None if v is None or v == "" else float(v)

        station = num(row.get("Station"))
        return cls(
            id=row["id"],
            name=row.get("Name") or "",
            controller=row.get("Controller") or None,
            station=int(station) if station is not None else None,
            device_id=row.get("Device ID") or None,
            max_minutes=num(row.get("Max minutes")),
            block=row.get("Block") or "",
            ignore_rain=bool(row.get("Ignore rain")),
        )


@dataclass
class ControllerStatus:
    """What a controller reports right now. `watering` maps each running outlet to
    its seconds remaining (None when the device doesn't say)."""

    online: bool
    watering: dict[ValveRef, float | None] = field(default_factory=dict)
    rain_delay_days: float | None = None
    battery_pct: float | None = None
    signal_pct: float | None = None
    error: str | None = None
    raw: dict = field(default_factory=dict)
    # Individual valves behind a gateway (LinkTap), by device id: keys valve, online,
    # watering, remaining_s, battery_pct, signal_pct, faults (list of words), last_seen, raw.
    sub_devices: dict[str, dict] = field(default_factory=dict)


@dataclass
class WeatherReading:
    station: str
    observed_at: datetime
    temp_c: float | None = None
    rh_pct: float | None = None
    dew_point_c: float | None = None
    wind_ms: float | None = None
    wind_gust_ms: float | None = None
    wind_dir_deg: float | None = None
    solar_wm2: float | None = None
    uv_index: float | None = None
    rain_rate_mmhr: float | None = None
    rain_day_mm: float | None = None
    rain_event_mm: float | None = None
    pressure_hpa: float | None = None
    extra: dict = field(default_factory=dict)
