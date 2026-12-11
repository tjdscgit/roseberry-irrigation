import copy
import json
from pathlib import Path

import pytest

from bridge.adapters.base import DeviceError
from bridge.adapters.ecowitt import parse_reading

# A real reply from the farm's station (31/10/2026), saved by tools/probe_ecowitt.py.
REAL = json.loads((Path(__file__).parent / "data" / "ecowitt_real_time.json").read_text(encoding="utf-8"))
MAC = "BC:FF:4D:0F:4D:A1"


def test_real_reply_parses_into_planner_units():
    r = parse_reading(REAL, MAC)
    assert r.station == MAC
    assert r.temp_c is not None and -10 < r.temp_c < 50
    assert r.rh_pct is not None and 0 <= r.rh_pct <= 100
    assert r.wind_ms is not None and r.rain_day_mm is not None and r.pressure_hpa > 900
    assert r.observed_at.tzinfo is not None
    assert "indoor_temp_c" in r.extra


def test_error_code_is_a_device_error():
    with pytest.raises(DeviceError, match="bad key"):
        parse_reading({"code": 40010, "msg": "bad key"}, MAC)


def test_empty_data_means_station_not_uploading():
    with pytest.raises(DeviceError, match="no data"):
        parse_reading({"code": 0, "msg": "success", "data": []}, MAC)


def test_unexpected_units_are_refused():
    bad = copy.deepcopy(REAL)
    bad["data"]["wind"]["wind_speed"]["unit"] = "km/h"
    with pytest.raises(DeviceError, match="km/h"):
        parse_reading(bad, MAC)


def test_missing_sensor_is_just_blank():
    partial = copy.deepcopy(REAL)
    del partial["data"]["solar_and_uvi"]
    r = parse_reading(partial, MAC)
    assert r.solar_wm2 is None and r.temp_c is not None
