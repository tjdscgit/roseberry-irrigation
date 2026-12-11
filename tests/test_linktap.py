import asyncio
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from bridge.adapters.base import DeviceError, DeviceOffline, DeviceWarmingUp
from bridge.adapters.linktap import DOWN_ACK_TOPIC, DOWN_TOPIC, UP_TOPIC, LinkTapMqtt
from bridge.models import LINKTAP, ValveRef

# A real status report from the farm's gateway (31/10/2026), heard by tools/probe_linktap.py.
REAL = (Path(__file__).parent / "data" / "linktap_cmd3.json").read_bytes()
GW, DEV = "08996835004B1200", "DFC16835004B1200"
NURSERY = ValveRef(LINKTAP, DEV, None)


class Clock:
    def __init__(self):
        self.t = datetime(2026, 11, 1, 6, 0, tzinfo=timezone.utc)

    def __call__(self):
        return self.t


@pytest.fixture
def lt():
    clock = Clock()
    a = LinkTapMqtt(SimpleNamespace(gateway_id=GW), silence=timedelta(minutes=10), now=clock)
    a.clock = clock
    a.connected = True
    a._ensure_listening = lambda: None   # no real broker in tests
    return a


def report(**changes):
    msg = json.loads(REAL)
    msg["dev_stat"][0].update(changes)
    return json.dumps(msg).encode()


async def test_real_report_gives_valve_status(lt):
    lt.handle(UP_TOPIC, REAL)
    st = await lt.status()
    assert st.watering == {}
    v = st.sub_devices[DEV]
    assert v["online"] is True and v["battery_pct"] == 88 and v["signal_pct"] == 70 and v["faults"] == []


async def test_watering_valve_reported_with_time_left(lt):
    lt.handle(UP_TOPIC, report(is_watering=True, remain_duration=45))
    st = await lt.status()
    assert st.watering == {NURSERY: 45.0}


async def test_faults_are_named(lt):
    lt.handle(UP_TOPIC, report(is_leak=True, is_clog=True))
    assert (await lt.status()).sub_devices[DEV]["faults"] == ["leak", "clog"]


async def test_silence_means_offline(lt):
    lt.handle(UP_TOPIC, REAL)
    lt.clock.t += timedelta(minutes=31)
    with pytest.raises(DeviceOffline, match="31 min"):
        await lt.status()


async def test_fresh_start_waits_for_first_report_instead_of_crying_offline(lt):
    # The gateway reports every ~2 minutes; the bridge polls every 15 s.
    with pytest.raises(DeviceWarmingUp):
        await lt.status()
    lt.clock.t += timedelta(minutes=9)
    with pytest.raises(DeviceWarmingUp):
        await lt.status()
    lt.clock.t += timedelta(minutes=2)
    with pytest.raises(DeviceOffline, match="since the bridge started"):
        await lt.status()


async def test_first_report_ends_the_wait(lt):
    with pytest.raises(DeviceWarmingUp):
        await lt.status()
    lt.handle(UP_TOPIC, REAL)
    assert (await lt.status()).online


async def test_broker_refusing_is_offline_straight_away(lt):
    lt.connected, lt.last_error = False, "connection refused"
    with pytest.raises(DeviceOffline, match="Mosquitto"):
        await lt.status()


async def test_other_gateways_and_junk_ignored(lt):
    lt.handle(UP_TOPIC, REAL.replace(GW.encode(), b"SOMEONEELSE00000"))
    lt.handle(UP_TOPIC, b"not json")
    lt.handle("/linktap/down_cmd", REAL)
    assert lt.heard_at is None


@pytest.mark.parametrize("call", ["start", "stop", "stop_all"])
async def test_watch_only_never_sends(lt, call):
    lt.handle(UP_TOPIC, report(is_watering=True, remain_duration=40))   # something to stop
    args = {"start": (NURSERY, 1), "stop": (NURSERY,), "stop_all": ()}[call]
    with pytest.raises(DeviceError, match="watch-only"):
        await getattr(lt, call)(*args)


# ---------------------------------------------------------------- control

class FakeBroker:
    """Stands in for the MQTT client: records what's published and, if told to, has the
    gateway answer on the down_cmd_ack topic the way the real one does."""

    def __init__(self, lt, answers):
        self.lt, self.answers, self.sent = lt, list(answers), []

    async def publish(self, topic, payload, qos=0):
        self.sent.append((topic, json.loads(payload)))
        if self.answers:
            ret = self.answers.pop(0)
            if ret is not None:
                reply = {"cmd": json.loads(payload)["cmd"], "gw_id": GW, "ret": ret}
                asyncio.get_running_loop().call_soon(self.lt.handle, DOWN_ACK_TOPIC, json.dumps(reply).encode())


def controllable(lt, *answers):
    lt.can_control = True
    lt.ack_seconds = 0.2

    async def no_sleep(_):
        pass
    lt.sleep = no_sleep
    lt._client = FakeBroker(lt, answers)
    return lt._client


async def test_start_sends_seconds_and_waits_for_ok(lt):
    broker = controllable(lt, 0)
    await lt.start(NURSERY, 1)
    assert broker.sent == [(DOWN_TOPIC, {"cmd": 6, "gw_id": GW, "dev_id": DEV, "duration": 60})]


async def test_stop(lt):
    broker = controllable(lt, 0)
    await lt.stop(NURSERY)
    assert broker.sent == [(DOWN_TOPIC, {"cmd": 7, "gw_id": GW, "dev_id": DEV})]


async def test_refusal_is_explained(lt):
    controllable(lt, 7)
    with pytest.raises(DeviceError, match="watering plan"):
        await lt.start(NURSERY, 5)


async def test_busy_gateway_gets_one_more_try(lt):
    broker = controllable(lt, 8, 0)
    await lt.start(NURSERY, 5)
    assert len(broker.sent) == 2


async def test_no_answer_leaves_it_to_the_status_check(lt):
    broker = controllable(lt, None)
    await lt.start(NURSERY, 5)          # no exception: the bridge confirms via the valve's status
    assert len(broker.sent) == 1


async def test_not_connected_is_offline(lt):
    controllable(lt, 0)
    lt.connected = False
    with pytest.raises(DeviceOffline):
        await lt.start(NURSERY, 5)


@pytest.mark.parametrize("minutes", [0, 0.01, 2000])
async def test_run_length_limits(lt, minutes):
    broker = controllable(lt, 0)
    with pytest.raises(DeviceError, match="3 s to 23 h"):
        await lt.start(NURSERY, minutes)
    assert broker.sent == []


async def test_multi_outlet_controllers_not_driven_yet(lt):
    broker = controllable(lt, 0)
    with pytest.raises(DeviceError, match="multi-outlet"):
        await lt.start(ValveRef(LINKTAP, "Q1", 2), 5)
    assert broker.sent == []


async def test_stop_all_stops_each_watering_valve(lt):
    lt.handle(UP_TOPIC, report(is_watering=True, remain_duration=40))
    broker = controllable(lt, 0)
    await lt.stop_all()
    assert broker.sent == [(DOWN_TOPIC, {"cmd": 7, "gw_id": GW, "dev_id": DEV})]


async def test_answers_from_another_gateway_ignored(lt):
    broker = controllable(lt, None)
    lt._waiting = asyncio.get_running_loop().create_future()
    lt.handle(DOWN_ACK_TOPIC, json.dumps({"cmd": 6, "gw_id": "OTHER", "ret": 0}).encode())
    assert not lt._waiting.done()
