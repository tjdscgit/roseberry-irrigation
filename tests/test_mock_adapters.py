import pytest

from bridge.adapters.base import DeviceError, DeviceOffline
from bridge.adapters.mock import MockValveController, MockWeather
from bridge.models import LINKTAP, RAIN_BIRD, ValveRef, Zone


class FakeClock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


ST3 = ValveRef(RAIN_BIRD, None, 3)
ST4 = ValveRef(RAIN_BIRD, None, 4)


@pytest.fixture
def clock():
    return FakeClock()


@pytest.fixture
def rb(clock):
    return MockValveController(RAIN_BIRD, clock=clock)


async def test_run_stops_itself_after_its_duration(rb, clock):
    await rb.start(ST3, 2)
    assert ST3 in (await rb.status()).watering
    clock.t = 119
    assert (await rb.status()).watering[ST3] == 1
    clock.t = 120
    assert (await rb.status()).watering == {}


async def test_one_station_at_a_time(rb):
    await rb.start(ST3, 5)
    with pytest.raises(DeviceError):
        await rb.start(ST4, 5)


async def test_stop_and_stop_all(rb):
    await rb.start(ST3, 5)
    await rb.stop(ST3)
    assert (await rb.status()).watering == {}
    await rb.start(ST4, 5)
    await rb.stop_all()
    assert (await rb.status()).watering == {}


async def test_ignored_stop_keeps_watering(rb):
    rb.ignore_stop = True
    await rb.start(ST3, 5)
    await rb.stop(ST3)
    assert ST3 in (await rb.status()).watering


async def test_offline_raises_and_records_the_attempt(rb):
    rb.offline = True
    with pytest.raises(DeviceOffline):
        await rb.start(ST3, 5)
    assert rb.calls == [("start", ST3, 5)]


async def test_wrong_controller_is_refused(rb):
    with pytest.raises(DeviceError):
        await rb.start(ValveRef(LINKTAP, "DFC16835004B1200", None), 1)


async def test_mock_weather():
    r = await MockWeather().read()
    assert r.temp_c is not None
    with pytest.raises(DeviceOffline):
        await MockWeather(offline=True).read()


def test_zone_from_planner_row():
    z = Zone.from_row({"id": "z1", "Name": "Z2 — AB North", "Controller": "Rain Bird",
                       "Station": 3, "Max minutes": 60, "Block": "AB"})
    assert z.valve == ST3 and z.max_minutes == 60


def test_unmapped_zone_is_not_controllable():
    assert Zone.from_row({"id": "z", "Name": "Z9"}).valve is None
    assert Zone.from_row({"id": "z", "Controller": "Rain Bird"}).valve is None
    assert Zone.from_row({"id": "z", "Controller": "LinkTap"}).valve is None


def test_linktap_single_and_multi_outlet():
    single = Zone.from_row({"id": "n", "Controller": "LinkTap", "Device ID": "DFC16835004B1200"})
    assert single.valve == ValveRef(LINKTAP, "DFC16835004B1200", None)
    multi = Zone.from_row({"id": "g", "Controller": "LinkTap", "Device ID": "ABC", "Station": 2})
    assert str(multi.valve) == "LinkTap ABC outlet 2"
