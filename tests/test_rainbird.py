import asyncio
from types import SimpleNamespace

import pytest
from pyrainbird.data import States
from pyrainbird.exceptions import (RainbirdAuthException, RainbirdDeviceBusyException,
                                   RainbirdDeviceNackError)

from bridge.adapters.base import DeviceError, DeviceOffline
from bridge.adapters.rainbird import RainBirdLocal
from bridge.models import LINKTAP, RAIN_BIRD, ValveRef

ST = {n: ValveRef(RAIN_BIRD, None, n) for n in range(1, 17)}


def mask(*stations):
    bits = sum(1 << (n - 1) for n in stations)
    return States(bits.to_bytes(4, "little").hex())   # same shape the controller sends


class FakeController:
    def __init__(self):
        self.active: set[int] = set()
        self.calls: list = []
        self.fail: list[Exception] = []   # raised one per call, in order
        self.combined_supported = True
        self.rain_delay = 0
        self.rssi = -74

    def _maybe_fail(self):
        if self.fail:
            raise self.fail.pop(0)

    async def get_zone_states(self):
        self.calls.append("states"); self._maybe_fail()
        return mask(*self.active)

    async def get_combined_controller_state(self):
        self.calls.append("combined"); self._maybe_fail()
        if not self.combined_supported:
            raise RainbirdDeviceNackError("not supported")
        return SimpleNamespace(delay_setting=self.rain_delay, remaining_runtime=95 if self.active else 0,
                               sensor_state=0, seasonal_adjust=100, device_time="2026-11-01 06:00")

    async def get_rain_delay(self):
        self.calls.append("rain_delay"); self._maybe_fail()
        return self.rain_delay

    async def irrigate_zone(self, zone, minutes):
        self.calls.append(("irrigate", zone, minutes)); self._maybe_fail()
        self.active = {zone}

    async def stop_irrigation(self):
        self.calls.append("stop"); self._maybe_fail()
        self.active = set()

    async def get_wifi_params(self):
        self.calls.append("wifi"); self._maybe_fail()
        return SimpleNamespace(rssi=self.rssi, wifi_password="secret-wifi-pw", wifi_ssid="field_2.4ghz")

    async def set_rain_delay(self, days):
        self.calls.append(("rain_delay", days)); self._maybe_fail()
        self.rain_delay = days


@pytest.fixture
async def rig():
    fake = FakeController()
    made = []

    async def factory(session, host, password, min_delay=0.0):
        made.append((host, min_delay))
        return fake

    async def no_sleep(_):
        pass

    section = SimpleNamespace(host="10.1.1.246", password="pw", timeout_seconds=10, retries=3)
    rb = RainBirdLocal(section, factory=factory, sleep=no_sleep)
    yield SimpleNamespace(rb=rb, fake=fake, made=made)
    await rb.close()


async def test_status_reads_stations_time_left_and_rain_delay(rig):
    rig.fake.active, rig.fake.rain_delay = {5}, 2
    st = await rig.rb.status()
    assert st.watering == {ST[5]: 95.0}
    assert st.rain_delay_days == 2
    assert rig.made == [("10.1.1.246", 1.0)]          # requests spaced by the library too


async def test_idle_controller(rig):
    st = await rig.rb.status()
    assert st.watering == {}


async def test_start_sends_whole_minutes(rig):
    await rig.rb.start(ST[5], 1.0)
    assert ("irrigate", 5, 1) in rig.fake.calls


@pytest.mark.parametrize("minutes", [1.5, 0, 241])
async def test_odd_run_times_refused_before_sending(rig, minutes):
    with pytest.raises(DeviceError, match="whole minutes"):
        await rig.rb.start(ST[5], minutes)
    assert not any(isinstance(c, tuple) and c[0] == "irrigate" for c in rig.fake.calls)


async def test_only_rain_bird_stations(rig):
    with pytest.raises(DeviceError):
        await rig.rb.start(ValveRef(RAIN_BIRD, None, 17), 1)
    with pytest.raises(DeviceError):
        await rig.rb.start(ValveRef(LINKTAP, "X", None), 1)


async def test_stop_never_stops_a_different_station(rig):
    rig.fake.active = {6}
    await rig.rb.stop(ST[5])
    assert "stop" not in rig.fake.calls and rig.fake.active == {6}
    await rig.rb.stop(ST[6])
    assert "stop" in rig.fake.calls and rig.fake.active == set()


async def test_busy_controller_is_retried(rig):
    rig.fake.fail = [RainbirdDeviceBusyException("busy"), RainbirdDeviceBusyException("busy")]
    await rig.rb.start(ST[5], 2)
    assert rig.fake.active == {5}


async def test_no_answer_after_retries_is_offline(rig):
    rig.fake.fail = [asyncio.TimeoutError()] * 3
    with pytest.raises(DeviceOffline, match="3 tries"):
        await rig.rb.status()


async def test_wrong_password_is_not_retried(rig):
    rig.fake.fail = [RainbirdAuthException("bad")]
    with pytest.raises(DeviceError, match="password"):
        await rig.rb.status()
    assert rig.fake.calls == ["states"]


async def test_refusal_is_not_retried(rig):
    rig.fake.fail = [RainbirdDeviceNackError("nope")]
    with pytest.raises(DeviceError, match="refused"):
        await rig.rb.start(ST[5], 1)
    assert len([c for c in rig.fake.calls if isinstance(c, tuple)]) == 1


async def test_older_firmware_without_combined_state(rig):
    rig.fake.combined_supported, rig.fake.rain_delay, rig.fake.active = False, 3, {4}
    st = await rig.rb.status()
    assert st.watering == {ST[4]: None} and st.rain_delay_days == 3
    rig.fake.calls.clear()
    await rig.rb.status()
    assert "combined" not in rig.fake.calls          # stops asking once it knows


async def test_requests_never_overlap(rig):
    in_flight, worst = 0, 0
    real = rig.fake.get_zone_states

    async def slow_states():
        nonlocal in_flight, worst
        in_flight += 1; worst = max(worst, in_flight)
        await asyncio.sleep(0.01)
        in_flight -= 1
        return await real()
    rig.fake.get_zone_states = slow_states
    await asyncio.gather(rig.rb.status(), rig.rb.status(), rig.rb.stop(ST[3]))
    assert worst == 1


async def test_rain_delay(rig):
    await rig.rb.set_rain_delay(3)
    assert rig.fake.rain_delay == 3


async def test_busy_nack_on_a_status_read_is_retried(rig):
    rig.fake.fail = [RainbirdDeviceNackError("busy"), RainbirdDeviceNackError("busy")]
    st = await rig.rb.status()
    assert st.watering == {}


async def test_connection_is_kept_through_errors(rig):
    from pyrainbird.exceptions import RainbirdConnectionError
    rig.fake.fail = [RainbirdConnectionError("x"), RainbirdConnectionError("x")]
    await rig.rb.status()
    assert len(rig.made) == 1          # no fresh http/https probing while it struggles


async def test_rain_delay_read_hourly_not_every_poll():
    fake, t = FakeController(), [0.0]
    fake.combined_supported = False

    async def factory(*a, **k):
        return fake

    async def no_sleep(_):
        pass
    rb = RainBirdLocal(SimpleNamespace(host="h", password="p", timeout_seconds=10, retries=3),
                       factory=factory, sleep=no_sleep, clock=lambda: t[0])
    await rb.status()
    fake.calls.clear()
    t[0] = 45
    await rb.status()
    assert "rain_delay" not in fake.calls       # one request per poll
    t[0] = 3601
    await rb.status()
    assert "rain_delay" in fake.calls
    await rb.set_rain_delay(2)
    fake.calls.clear()
    st = await rb.status()                      # read straight back so it can be confirmed
    assert "rain_delay" in fake.calls and st.rain_delay_days == 2
    await rb.close()


async def test_wifi_signal_reported_and_password_never_kept(rig, caplog):
    import logging
    caplog.set_level(logging.DEBUG)
    st = await rig.rb.status()
    assert st.raw["rssi_dbm"] == -74 and st.signal_pct == 52.0
    assert "secret-wifi-pw" not in repr(st) and "secret-wifi-pw" not in caplog.text
    assert "-74 dBm (weak)" in caplog.text


async def test_wifi_signal_read_hourly():
    fake, t = FakeController(), [0.0]

    async def factory(*a, **k):
        return fake

    async def no_sleep(_):
        pass
    rb = RainBirdLocal(SimpleNamespace(host="h", password="p", timeout_seconds=10, retries=3),
                       factory=factory, sleep=no_sleep, clock=lambda: t[0])
    await rb.status()
    fake.calls.clear()
    t[0] = 300
    st = await rb.status()
    assert "wifi" not in fake.calls and st.raw["rssi_dbm"] == -74   # last reading kept
    t[0] = 3601
    await rb.status()
    assert "wifi" in fake.calls
    await rb.close()


def test_signal_words():
    from bridge.adapters.rainbird import rssi_to_pct, signal_words
    assert signal_words(-55) == "good" and signal_words(-85).startswith("very weak")
    assert rssi_to_pct(-50) == 100 and rssi_to_pct(-100) == 0 and rssi_to_pct(None) is None


async def test_after_a_dropout_only_the_station_check_for_a_while():
    import asyncio
    from bridge.adapters.base import DeviceOffline
    fake, t = FakeController(), [0.0]

    async def factory(*a, **k):
        return fake

    async def no_sleep(_):
        pass
    rb = RainBirdLocal(SimpleNamespace(host="h", password="p", timeout_seconds=10, retries=3),
                       factory=factory, sleep=no_sleep, clock=lambda: t[0])
    await rb.status()
    fake.fail = [asyncio.TimeoutError()] * 3
    t[0] = 4000
    try:
        await rb.status()
        assert False, "should be offline"
    except DeviceOffline:
        pass
    fake.calls.clear()
    t[0] = 4200
    await rb.status()                           # back: just the one question
    assert fake.calls == ["states"]
    fake.calls.clear()
    t[0] = 4200 + 901
    await rb.status()
    assert len(fake.calls) > 1                  # extras resume after the quiet spell
    await rb.close()


async def test_rain_delay_is_confirmed_even_just_after_a_dropout():
    import asyncio
    from bridge.adapters.base import DeviceOffline
    fake, t = FakeController(), [0.0]
    fake.combined_supported = False

    async def factory(*a, **k):
        return fake

    async def no_sleep(_):
        pass
    rb = RainBirdLocal(SimpleNamespace(host="h", password="p", timeout_seconds=10, retries=3),
                       factory=factory, sleep=no_sleep, clock=lambda: t[0])
    await rb.status()
    fake.fail = [asyncio.TimeoutError()] * 3
    try:
        await rb.status()
    except DeviceOffline:
        pass
    await rb.status()                           # back, quiet spell begins
    await rb.set_rain_delay(2)
    st = await rb.status()
    assert st.rain_delay_days == 2
    await rb.close()
