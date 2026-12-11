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


DEFAULT_PUMP_BAR = 3.6   # EsyBox setting for normal irrigation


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
    # One set of flow figures per zone (migrations/20261212_1_zone_flow.sql), shared with the app and
    # the Fertigation tab. Keep this maths in step with zoneFlow / zoneRate in index.html.
    flow_lpm: float | None = None        # "Flow L/min", whole zone, as measured
    flow_bar: float | None = None        # "Flow bar", pump setting when measured
    pump_bar: float | None = None        # "Pump bar", pump setting for normal watering (blank = 3.6)
    area_m2: float | None = None         # "Watered area m2", else Area width m x Area length m
    measured_mmhr: float | None = None   # "Measured precipitation mm/hr" (catch cups), wins over flow
    heads: float | None = None           # old fallback: heads x catalogue flow per head
    head_lph: float | None = None

    @property
    def flow_now(self) -> float | None:
        """L/min when the zone waters normally: measured flow scaled to the pump setting."""
        if not self.flow_lpm or self.flow_lpm <= 0:
            return None
        run = self.pump_bar or DEFAULT_PUMP_BAR
        return self.flow_lpm * (run / self.flow_bar) ** 0.5 if self.flow_bar else self.flow_lpm

    @property
    def mm_per_hour(self) -> float | None:
        if self.measured_mmhr:
            return self.measured_mmhr
        f = self.flow_now
        if self.area_m2 and f:
            return f * 60 / self.area_m2
        if self.area_m2 and self.heads and self.head_lph:
            return self.heads * self.head_lph / self.area_m2
        return None

    def water(self, minutes: float) -> tuple[float | None, float | None]:
        """(litres, mm) for a run of this many minutes; either is None when it can't be worked out."""
        f, r = self.flow_now, self.mm_per_hour
        return (f * minutes if f else None, r * minutes / 60 if r else None)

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
            flow_lpm=num(row.get("Flow L/min")),
            flow_bar=num(row.get("Flow bar")),
            pump_bar=num(row.get("Pump bar")),
            area_m2=num(row.get("Watered area m2"))
                or ((num(row.get("Area width m")) or 0) * (num(row.get("Area length m")) or 0)) or None,
            measured_mmhr=num(row.get("Measured precipitation mm/hr")),
            heads=num(row.get("Heads")),
            head_lph=num(row.get("Head flow L/hr")),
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
