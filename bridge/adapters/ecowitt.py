"""Ecowitt weather station via the Ecowitt cloud API (v3). Read-only.

The station uploads to Ecowitt's servers about once a minute; this asks those servers
for the latest values. If the station stops uploading, the API keeps returning the
old reading, so the bridge checks each reading's own timestamp for staleness.
Kept swappable: a local "customized upload" receiver could replace this later.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone

import aiohttp

from bridge.adapters.base import DeviceError, DeviceOffline
from bridge.models import WeatherReading

REAL_TIME_URL = "https://api.ecowitt.net/api/v3/device/real_time"

# Ask Ecowitt for the units the planner already uses, so nothing needs converting.
UNITS = {
    "temp_unitid": 1,               # degC
    "pressure_unitid": 3,           # hPa
    "wind_speed_unitid": 6,         # m/s (weather_observations stores wind in m/s)
    "rainfall_unitid": 12,          # mm
    "solar_irradiance_unitid": 16,  # W/m2
}
# What the replies must say, so a change on Ecowitt's side can't slip in km/h unnoticed.
EXPECTED_UNITS = {("outdoor", "temperature"): "℃", ("wind", "wind_speed"): "m/s",
                  ("rainfall", "daily"): "mm", ("pressure", "relative"): "hPa"}


def request_params(section) -> dict:
    return {"application_key": section.application_key, "api_key": section.api_key,
            "mac": section.mac, "call_back": "all", **UNITS}


def parse_reading(payload: dict, station: str) -> WeatherReading:
    if payload.get("code") != 0:
        raise DeviceError(f"Ecowitt said: {payload.get('msg') or payload.get('code')}")
    d = payload.get("data")
    if not isinstance(d, dict) or not d:
        raise DeviceError("Ecowitt returned no data (is the station uploading?)")

    for (group, key), unit in EXPECTED_UNITS.items():
        got = ((d.get(group) or {}).get(key) or {}).get("unit")
        if got is not None and got != unit:
            raise DeviceError(f"Ecowitt sent {group}.{key} in {got!r}, expected {unit!r}")

    def val(group: str, key: str) -> float | None:
        item = (d.get(group) or {}).get(key)
        try:
            return float(item["value"])
        except (TypeError, KeyError, ValueError):
            return None

    times = [int(item["time"]) for g in d.values() if isinstance(g, dict)
             for item in g.values() if isinstance(item, dict) and str(item.get("time", "")).isdigit()]
    if not times:
        raise DeviceError("Ecowitt reading has no timestamp")

    extra = {k: v for k, v in {
        "indoor_temp_c": val("indoor", "temperature"),
        "indoor_rh_pct": val("indoor", "humidity"),
        "rain_week_mm": val("rainfall", "weekly"),
        "sensor_battery": val("battery", "sensor_array"),
    }.items() if v is not None}

    return WeatherReading(
        station=station,
        observed_at=datetime.fromtimestamp(max(times), timezone.utc),
        temp_c=val("outdoor", "temperature"),
        rh_pct=val("outdoor", "humidity"),
        dew_point_c=val("outdoor", "dew_point"),
        wind_ms=val("wind", "wind_speed"),
        wind_gust_ms=val("wind", "wind_gust"),
        wind_dir_deg=val("wind", "wind_direction"),
        solar_wm2=val("solar_and_uvi", "solar"),
        uv_index=val("solar_and_uvi", "uvi"),
        rain_rate_mmhr=val("rainfall", "rain_rate"),
        rain_day_mm=val("rainfall", "daily"),
        rain_event_mm=val("rainfall", "event"),
        pressure_hpa=val("pressure", "relative"),
        extra=extra,
    )


class EcowittCloud:
    def __init__(self, section, *, timeout_seconds: float = 20):
        self.section = section
        self.timeout = aiohttp.ClientTimeout(total=timeout_seconds)
        self._session: aiohttp.ClientSession | None = None

    async def read(self) -> WeatherReading:
        if self._session is None:
            self._session = aiohttp.ClientSession(timeout=self.timeout)
        try:
            async with self._session.get(REAL_TIME_URL, params=request_params(self.section)) as r:
                if r.status >= 400:
                    raise DeviceOffline(f"Ecowitt answered HTTP {r.status}")
                payload = await r.json(content_type=None)
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as e:
            raise DeviceOffline(f"couldn't reach Ecowitt: {e.__class__.__name__}") from e
        return parse_reading(payload, self.section.mac)

    async def close(self) -> None:
        if self._session is not None:
            await self._session.close()
