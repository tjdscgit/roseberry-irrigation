"""The bridge core against pretend devices and an in-memory database.

Time is faked: `rig.time.advance(seconds)` moves both the bridge's clock and the
pretend controllers', and the bridge's pauses advance it too, so nothing waits.
"""

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

import pytest

from bridge import config
from bridge.adapters.base import DeviceOffline
from bridge.adapters.mock import MockValveController, MockWeather
from bridge.alerts import Alerts
from bridge.core import ECOWITT, Bridge
from bridge.models import LINKTAP, RAIN_BIRD, ValveRef
from bridge.store import MemoryStore
from bridge.timeutil import iso

ZONES = [
    {"id": "z3", "Name": "Z3 — Plot C", "Block": "C", "Controller": "Rain Bird", "Station": 5, "Max minutes": 60},
    {"id": "z4", "Name": "Z4 — Plot D", "Block": "D", "Controller": "Rain Bird", "Station": 6, "Max minutes": 60,
     "Flow L/min": 54.4, "Flow bar": 4.8, "Pump bar": 3.6, "Area width m": 25.3, "Area length m": 15},
    {"id": "z13", "Name": "Z13 — Nursery", "Block": "", "Controller": "LinkTap",
     "Device ID": "DFC16835004B1200", "Max minutes": 120},
    {"id": "z99", "Name": "Z99 — unlinked"},
]
ST1, ST5, ST6 = (ValveRef(RAIN_BIRD, None, n) for n in (1, 5, 6))


class FakeTime:
    def __init__(self):
        self.base = datetime.now(timezone.utc).replace(microsecond=0)
        self.t = 0.0

    def now(self):
        return self.base + timedelta(seconds=self.t)

    def mono(self):
        return self.t

    def advance(self, seconds):
        self.t += seconds

    async def sleep(self, seconds):
        self.t += seconds


@dataclass
class FakeNotifier:
    sent: list = field(default_factory=list)

    async def send(self, title, message, priority):
        self.sent.append((title, priority))


@dataclass
class Rig:
    bridge: Bridge
    store: MemoryStore
    rb: MockValveController
    lt: MockValveController
    weather: MockWeather
    notes: FakeNotifier
    time: FakeTime

    def request(self, action, zone=None, age=0, **fields):
        row = {"Action": action, "Zone": zone, "Requested by": "tester",
               "Requested at": iso(self.time.now() - timedelta(seconds=age)), **fields}
        return self.store.add_command(**row)["id"]

    def cmd(self, command_id):
        return self.store.command(command_id)

    def starts(self, ctl):
        return [c for c in ctl.calls if c[0] == "start"]

    async def run_commands(self):
        await self.bridge.process_commands()


def make_rig(*, dry_run=False, pretend=frozenset(), **cfg_over) -> Rig:
    raw = {"bridge": {"dry_run": dry_run}}
    for section, values in cfg_over.items():
        raw.setdefault(section, {}).update(values)
    cfg = config.parse(raw)
    t = FakeTime()
    rb = MockValveController(RAIN_BIRD, max_concurrent=1, clock=t.mono)
    lt = MockValveController(LINKTAP, max_concurrent=10, clock=t.mono)
    store = MemoryStore(ZONES)
    notes = FakeNotifier()
    weather = MockWeather()
    alerts = Alerts(store, notes, now=t.now)
    bridge = Bridge(cfg, store, {RAIN_BIRD: rb, LINKTAP: lt}, weather, alerts,
                    pretend=pretend, now=t.now, sleep=t.sleep)
    return Rig(bridge, store, rb, lt, weather, notes, t)


@pytest.fixture
async def rig():
    r = make_rig()
    await r.bridge.startup()
    return r


# ---------------------------------------------------------------- starting and finishing

async def test_start_runs_then_logs_the_finished_run(rig):
    cid = rig.request("start", "z3", Minutes=20)
    await rig.run_commands()
    assert rig.cmd(cid)["Status"] == "running"
    assert rig.starts(rig.rb) == [("start", ST5, 20.0)]   # the duration goes to the device

    rig.time.advance(20 * 60 + 1)
    await rig.bridge.poll(RAIN_BIRD)
    c = rig.cmd(cid)
    assert c["Status"] == "done" and c["Event"]
    [event] = rig.store.events
    assert event["Zone"] == "z3" and event["Block"] == "C" and event["Minutes"] == 20.0
    assert event["Source"] == "bridge" and event["By"] == "tester" and event["Applied mm"] is None
    assert "no flow figures" in event["Notes"]


async def test_finished_run_records_litres_and_mm_from_the_zone_flow(rig):
    # Plot D: 54.4 L/min measured at 4.8 bar -> 47.1 L/min at 3.6 bar; 30 min = 1,413 L over 379.5 m2 = 3.7 mm
    rig.request("start", "z4", Minutes=30)
    await rig.run_commands()
    rig.time.advance(30 * 60 + 1)
    await rig.bridge.poll(RAIN_BIRD)
    [event] = rig.store.events
    assert event["Applied mm"] == 3.7
    assert "About 1,413 L, 3.7 mm" in event["Notes"]


async def test_over_the_zone_limit_is_refused_and_device_untouched(rig):
    cid = rig.request("start", "z3", Minutes=61)
    await rig.run_commands()
    assert rig.cmd(cid)["Status"] == "rejected"
    assert rig.starts(rig.rb) == []


async def test_farm_wide_cap():
    rig = make_rig(safety={"max_run_minutes": 30})
    await rig.bridge.startup()
    cid = rig.request("start", "z13", Minutes=45)
    await rig.run_commands()
    assert rig.cmd(cid)["Status"] == "rejected" and "30" in rig.cmd(cid)["Result"]


async def test_stale_request_expires_instead_of_running_late(rig):
    cid = rig.request("start", "z3", Minutes=10, age=121)
    await rig.run_commands()
    assert rig.cmd(cid)["Status"] == "expired"
    assert rig.starts(rig.rb) == []


@pytest.mark.parametrize("zone", ["nope", "z99", None])
async def test_unknown_or_unlinked_zone_refused(rig, zone):
    cid = rig.request("start", zone, Minutes=10)
    await rig.run_commands()
    assert rig.cmd(cid)["Status"] == "rejected"


async def test_dry_run_never_touches_devices():
    rig = make_rig(dry_run=True)
    await rig.bridge.startup()
    ids = [rig.request("start", "z3", Minutes=10), rig.request("stop", "z3"), rig.request("stop_all")]
    await rig.run_commands()
    for cid in ids:
        assert rig.cmd(cid)["Status"] == "done" and rig.cmd(cid)["Result"].startswith("dry run")
    assert [c for c in rig.rb.calls + rig.lt.calls if c[0] != "status"] == []


async def test_already_claimed_request_is_left_alone(rig):
    cid = rig.request("start", "z3", Minutes=10)
    rig.cmd(cid)["Status"] = "sent"           # e.g. a second bridge got there first
    await rig.bridge.handle(rig.cmd(cid))
    assert rig.starts(rig.rb) == []


# ---------------------------------------------------------------- one at a time

async def test_rain_bird_one_station_at_a_time(rig):
    first = rig.request("start", "z3", Minutes=10)
    second = rig.request("start", "z4", Minutes=10)
    await rig.run_commands()
    assert rig.cmd(first)["Status"] == "running"
    assert rig.cmd(second)["Status"] == "rejected" and "already running" in rig.cmd(second)["Result"]


async def test_linktap_runs_alongside_rain_bird(rig):
    a = rig.request("start", "z3", Minutes=10)
    b = rig.request("start", "z13", Minutes=10)
    await rig.run_commands()
    assert rig.cmd(a)["Status"] == rig.cmd(b)["Status"] == "running"


# ---------------------------------------------------------------- stopping

async def test_stop_confirms_and_logs(rig):
    start = rig.request("start", "z3", Minutes=30)
    await rig.run_commands()
    rig.time.advance(5 * 60)
    stop = rig.request("stop", "z3")
    await rig.run_commands()
    assert rig.cmd(stop)["Status"] == "done"
    assert rig.cmd(start)["Status"] == "done"
    [event] = rig.store.events
    assert 5 <= event["Minutes"] < 5.5


async def test_stop_that_doesnt_take_alerts_and_keeps_retrying(rig):
    rig.request("start", "z3", Minutes=30)
    await rig.run_commands()
    rig.rb.ignore_stop = True
    stop = rig.request("stop", "z3")
    await rig.run_commands()
    assert rig.cmd(stop)["Status"] == "failed"
    [alert] = rig.store.open_alerts()
    assert alert["Kind"] == "stop_unconfirmed" and alert["Severity"] == "critical"
    assert rig.notes.sent[-1][1] == 5          # urgent on the phone

    stops_before = len([c for c in rig.rb.calls if c[0] == "stop"])
    await rig.bridge.poll(RAIN_BIRD)
    assert len([c for c in rig.rb.calls if c[0] == "stop"]) == stops_before + 1   # retried

    rig.rb.ignore_stop = False
    await rig.bridge.poll(RAIN_BIRD)           # retry works this time
    await rig.bridge.poll(RAIN_BIRD)           # ... and the next poll sees it off
    assert rig.store.open_alerts() == []
    assert "has stopped" in rig.notes.sent[-1][0]
    assert len(rig.store.events) == 1
    assert rig.bridge.runs == {}


async def test_unconfirmed_start_is_stopped_and_not_logged(rig):
    rig.rb.ignore_start = True
    cid = rig.request("start", "z3", Minutes=10)
    await rig.run_commands()
    assert rig.cmd(cid)["Status"] == "failed"
    assert ("stop", ST5) in rig.rb.calls
    assert [a["Kind"] for a in rig.store.open_alerts()] == ["command_failed"]
    await rig.bridge.poll(RAIN_BIRD)
    assert rig.bridge.runs == {} and rig.store.events == []
    assert rig.cmd(cid)["Status"] == "failed"   # not flipped to done later


async def test_successful_start_clears_an_earlier_failure(rig):
    rig.rb.ignore_start = True
    rig.request("start", "z3", Minutes=10)
    await rig.run_commands()
    await rig.bridge.poll(RAIN_BIRD)
    rig.rb.ignore_start = False
    rig.request("start", "z3", Minutes=10)
    await rig.run_commands()
    assert rig.store.open_alerts() == []


async def test_run_past_its_time_is_stopped(rig):
    rig.rb.ignore_duration = True             # a valve that doesn't stop itself
    cid = rig.request("start", "z3", Minutes=10)
    await rig.run_commands()
    rig.time.advance(13 * 60)
    await rig.bridge.poll(RAIN_BIRD)
    assert [a["Kind"] for a in rig.store.open_alerts()] == ["overrun"]
    assert rig.rb.calls[-1] == ("stop", ST5)
    await rig.bridge.poll(RAIN_BIRD)
    assert rig.store.open_alerts() == []
    assert rig.store.events[0]["Minutes"] == 10.0   # credited what was asked, not the overrun
    assert rig.cmd(cid)["Status"] == "done"


async def test_stop_all(rig):
    rig.request("start", "z3", Minutes=10)
    rig.request("start", "z13", Minutes=10)
    await rig.run_commands()
    cid = rig.request("stop_all")
    await rig.run_commands()
    assert rig.cmd(cid)["Status"] == "done"
    assert rig.bridge.runs == {} and len(rig.store.events) == 2


# ---------------------------------------------------------------- offline devices

async def test_offline_device_refuses_starts_and_alerts_once(rig):
    rig.rb.offline = True
    for _ in range(2):
        await rig.bridge.poll(RAIN_BIRD)
    assert rig.store.devices["rainbird"]["Online"] is False
    cid = rig.request("start", "z3", Minutes=10)
    await rig.run_commands()
    assert rig.cmd(cid)["Status"] == "rejected" and "offline" in rig.cmd(cid)["Result"]
    assert rig.starts(rig.rb) == []            # no blind command sent

    for _ in range(5):
        await rig.bridge.poll(RAIN_BIRD)
    assert [a["Kind"] for a in rig.store.open_alerts()] == ["device_offline"]
    assert len(rig.notes.sent) == 1            # one message, not one per poll

    rig.rb.offline = False
    await rig.bridge.poll(RAIN_BIRD)
    assert rig.store.open_alerts() == []
    assert "back online" in rig.notes.sent[-1][0]
    assert rig.store.devices["rainbird"]["Online"] is True


async def test_one_missed_poll_isnt_offline(rig):
    rig.rb.offline = True
    await rig.bridge.poll(RAIN_BIRD)
    rig.rb.offline = False
    cid = rig.request("start", "z3", Minutes=5)
    await rig.run_commands()
    assert rig.cmd(cid)["Status"] == "running"


# ---------------------------------------------------------------- start-up and shutdown

async def test_startup_stops_the_bridges_own_leftover_run():
    rig = make_rig()
    rig.rb.force_watering(ST5, 30)              # the bridge started this, then restarted
    old = rig.request("start", "z3", Minutes=30)
    rig.cmd(old)["Status"] = "running"
    await rig.bridge.startup()
    assert ("stop", ST5) in rig.rb.calls and ("stop_all",) not in rig.rb.calls
    assert rig.bridge.runs == {}
    assert rig.cmd(old)["Status"] == "failed" and "stopped" in rig.cmd(old)["Result"]
    assert any("Stopped" in title for title, _ in rig.notes.sent)
    assert rig.store.events == []             # start time unknown, so no made-up record


async def test_startup_leaves_the_controllers_own_schedule_alone():
    rig = make_rig()
    rig.rb.force_watering(ST6, 30)              # Rain Bird's own schedule
    await rig.bridge.startup()
    assert [c for c in rig.rb.calls if c[0] != "status"] == []
    assert ST6 in rig.bridge.runs and rig.notes.sent == []


async def test_startup_in_dry_run_only_reports():
    rig = make_rig(dry_run=True)
    rig.rb.force_watering(ST5, 30)
    old = rig.request("start", "z3", Minutes=30)
    rig.cmd(old)["Status"] = "running"
    await rig.bridge.startup()
    assert [c for c in rig.rb.calls if c[0] != "status"] == []
    assert rig.cmd(old)["Status"] == "failed"


async def test_shutdown_stops_only_the_bridges_runs(rig):
    rig.request("start", "z3", Minutes=30)
    await rig.run_commands()
    rig.lt.force_watering(ValveRef(LINKTAP, "DFC16835004B1200", None), 30)   # nursery's own schedule
    await rig.bridge.poll(LINKTAP)
    await rig.bridge.shutdown()
    assert ("stop", ST5) in rig.rb.calls
    assert not any(c[0] in ("stop", "stop_all") for c in rig.lt.calls)
    assert ST5 not in rig.bridge.runs
    assert rig.store.devices["bridge"]["Online"] is False


# ---------------------------------------------------------------- runs the bridge didn't start

async def test_controller_schedule_runs_are_logged(rig):
    rig.rb.force_watering(ST6, 15)
    await rig.bridge.poll(RAIN_BIRD)
    rig.time.advance(15 * 60)
    await rig.bridge.poll(RAIN_BIRD)
    [event] = rig.store.events
    assert event["Zone"] == "z4" and event["Source"] == "bridge-observed" and event["Command"] is None


async def test_watering_on_an_unlinked_station_alerts(rig):
    rig.rb.force_watering(ST1, 5)
    await rig.bridge.poll(RAIN_BIRD)
    [alert] = rig.store.open_alerts()
    assert alert["Kind"] == "unmapped_outlet" and "station 1" in alert["Message"]
    rig.time.advance(5 * 60)
    await rig.bridge.poll(RAIN_BIRD)
    assert rig.store.open_alerts() == []


# ---------------------------------------------------------------- mock mode, rain delay, heartbeat, weather

async def test_pretend_runs_never_reach_the_farm_records():
    rig = make_rig(pretend=frozenset({RAIN_BIRD, LINKTAP, ECOWITT}))
    await rig.bridge.startup()
    rig.request("start", "z3", Minutes=5)
    await rig.run_commands()
    rig.time.advance(6 * 60)
    await rig.bridge.poll(RAIN_BIRD)
    await rig.bridge.weather_tick()
    assert rig.store.events == [] and rig.store.weather == []


async def test_rain_delay(rig):
    ok = rig.request("rain_delay", Days=3)
    bad = rig.request("rain_delay", Days=20)
    await rig.run_commands()
    assert rig.cmd(ok)["Status"] == "done" and rig.rb.rain_delay_days == 3
    assert rig.cmd(bad)["Status"] == "rejected"


async def test_heartbeat(rig):
    await rig.bridge.heartbeat()
    row = rig.store.devices["bridge"]
    assert row["Online"] is True and row["Raw"]["pretend"] == []
    assert row["Raw"]["control"] == {RAIN_BIRD: True, LINKTAP: True}
    assert row["Raw"]["max_run_minutes"] == 120


async def test_weather_stored_every_ten_minutes(rig):
    await rig.bridge.weather_tick()
    await rig.bridge.weather_tick()           # same reading again: not stored twice
    assert len(rig.store.weather) == 1
    assert rig.store.devices["ecowitt"]["Online"] is True


async def test_weather_station_offline(rig):
    rig.weather.offline = True
    for _ in range(3):
        await rig.bridge.weather_tick()
    assert [a["Kind"] for a in rig.store.open_alerts()] == ["device_offline"]


async def test_pretend_devices_are_labelled_everywhere():
    rig = make_rig(pretend=frozenset({RAIN_BIRD}))
    await rig.bridge.startup()
    assert rig.store.devices["mock-rainbird"]["Name"] == "Rain Bird (pretend)"
    assert "linktap-gw" in rig.store.devices          # LinkTap here is "real"
    rig.rb.offline = True
    for _ in range(3):
        await rig.bridge.poll(RAIN_BIRD)
    assert rig.notes.sent[-1][0].startswith("[PRETEND] ")


class WatchOnly(MockValveController):
    can_control = False


def watch_only_rig():
    rig = make_rig()
    rig.lt.__class__ = WatchOnly
    return rig


async def test_watch_only_controller_refuses_runs_without_touching_it():
    rig = watch_only_rig()
    await rig.bridge.startup()
    ids = [rig.request("start", "z13", Minutes=5), rig.request("stop", "z13")]
    await rig.run_commands()
    for cid in ids:
        assert rig.cmd(cid)["Status"] == "rejected" and "watch-only" in rig.cmd(cid)["Result"]
    assert [c for c in rig.lt.calls if c[0] != "status"] == []


async def test_watch_only_schedule_run_is_left_alone_but_logged():
    rig = watch_only_rig()
    nursery = ValveRef(LINKTAP, "DFC16835004B1200", None)
    rig.lt.force_watering(nursery, 3)            # the valve's own schedule
    await rig.bridge.startup()
    assert ("stop_all",) not in rig.lt.calls      # not stopped at start-up
    assert rig.store.open_alerts() == []
    rig.lt.force_watering(ValveRef(LINKTAP, "OTHER", None), 0)  # noise: an instantly-finished outlet
    rig.time.advance(10 * 60)
    await rig.bridge.poll(LINKTAP)
    rig.lt.calls.clear()
    stop_all = rig.request("stop_all")
    await rig.run_commands()
    assert "watch-only" in rig.cmd(stop_all)["Result"]
    assert [c for c in rig.lt.calls if c[0] != "status"] == []


async def test_valve_faults_battery_and_link_alert_once_and_clear(rig):
    from bridge.models import ControllerStatus
    nursery = ValveRef(LINKTAP, "DFC16835004B1200", None)

    def status(online=True, faults=(), battery=88):
        return ControllerStatus(online=True, sub_devices={"DFC16835004B1200": {
            "valve": nursery, "online": online, "watering": False, "battery_pct": battery,
            "signal_pct": 70, "faults": list(faults), "last_seen": rig.time.now(), "raw": {}}})

    for _ in range(2):
        await rig.bridge._write_device(LINKTAP, status(online=False, faults=["leak"], battery=15))
    kinds = sorted(a["Kind"] for a in rig.store.open_alerts())
    assert kinds == ["device_offline", "low_battery", "valve_fault"]
    assert len(rig.notes.sent) == 3                            # once each, not every poll
    assert rig.store.devices["linktap-DFC16835004B1200"]["Name"] == "Z13 — Nursery"
    assert [a for a in rig.store.open_alerts() if a["Kind"] == "valve_fault"][0]["Severity"] == "critical"

    await rig.bridge._write_device(LINKTAP, status(battery=22))   # within the slack: stays low
    assert [a["Kind"] for a in rig.store.open_alerts()] == ["low_battery"]
    await rig.bridge._write_device(LINKTAP, status(battery=90))
    assert rig.store.open_alerts() == []


async def test_warming_up_device_is_unavailable_but_not_alerted(rig):
    from bridge.adapters.base import DeviceWarmingUp

    async def warming():
        raise DeviceWarmingUp("waiting for first report")
    rig.lt.status = warming
    rig.bridge.online[LINKTAP] = False
    for _ in range(10):
        await rig.bridge.poll(LINKTAP)
    assert rig.store.open_alerts() == [] and rig.notes.sent == []
    cid = rig.request("start", "z13", Minutes=5)
    await rig.run_commands()
    assert rig.cmd(cid)["Status"] == "rejected"     # still no blind commands


async def test_status_row_updates_as_soon_as_a_start_or_stop_is_confirmed(rig):
    rig.request("start", "z3", Minutes=10)
    await rig.run_commands()                       # no routine poll in between
    row = rig.store.devices["rainbird"]
    assert row["Watering"] is True and row["Active zone"] == "z3"
    rig.request("stop", "z3")
    await rig.run_commands()
    assert rig.store.devices["rainbird"]["Watering"] is False


async def test_a_flaky_device_can_wait_longer_before_alerting(rig):
    rig.rb.alert_after_failures = 6
    rig.rb.offline = True
    for _ in range(5):
        await rig.bridge.poll(RAIN_BIRD)
    assert rig.store.open_alerts() == [] and rig.notes.sent == []
    assert rig.bridge.online[RAIN_BIRD] is False          # but no starts while it's unreachable
    await rig.bridge.poll(RAIN_BIRD)
    assert [a["Kind"] for a in rig.store.open_alerts()] == ["device_offline"]
    rig.rb.offline = False
    await rig.bridge.poll(RAIN_BIRD)
    assert rig.store.open_alerts() == []


async def test_two_rain_bird_stations_when_allowed():
    rig = make_rig(rainbird={"stations_at_once": 2})
    rig.rb.max_concurrent = 2
    await rig.bridge.startup()
    a, b = rig.request("start", "z3", Minutes=2), rig.request("start", "z4", Minutes=2)
    await rig.run_commands()
    assert rig.cmd(a)["Status"] == rig.cmd(b)["Status"] == "running"
    c = rig.request("start", "z3", Minutes=2)
    await rig.run_commands()
    assert rig.cmd(c)["Status"] == "rejected"


# ---------------------------------------------------------------- a stop that can't get through

async def test_stop_to_an_unreachable_controller_says_so(rig):
    rig.request("start", "z3", Minutes=10)
    await rig.run_commands()
    rig.rb.offline = True
    cid = rig.request("stop", "z3")
    await rig.run_commands()
    c = rig.cmd(cid)
    assert c["Status"] == "failed" and "couldn't reach the Rain Bird" in c["Result"]
    [a] = [a for a in rig.store.open_alerts() if a["Kind"] == "stop_unconfirmed"]
    assert "Can't reach the Rain Bird" in a["Message"] and a["Severity"] == "warning"


async def test_stop_the_controller_ignores_still_says_wont_stop(rig):
    rig.request("start", "z3", Minutes=10)
    await rig.run_commands()
    rig.rb.ignore_stop = True
    cid = rig.request("stop", "z3")
    await rig.run_commands()
    assert "the Rain Bird still shows watering" in rig.cmd(cid)["Result"]
    [a] = [a for a in rig.store.open_alerts() if a["Kind"] == "stop_unconfirmed"]
    assert "won't stop" in a["Message"]


async def test_run_is_assumed_finished_once_its_time_is_up_while_offline(rig):
    cid = rig.request("start", "z3", Minutes=10)
    await rig.run_commands()
    rig.rb.offline = True
    rig.time.advance(5 * 60)
    await rig.bridge.poll(RAIN_BIRD)
    assert rig.bridge.runs                      # not yet: its time isn't up
    rig.time.advance(8 * 60)                    # past 10 min + grace
    await rig.bridge.poll(RAIN_BIRD)
    assert rig.bridge.runs == {}
    assert rig.cmd(cid)["Status"] == "done" and "assumed finished" in rig.cmd(cid)["Result"]
    assert rig.store.devices["rainbird"]["Watering"] is False
    assert rig.store.events[0]["Minutes"] == 10.0


async def test_a_rain_bird_that_doesnt_answer_is_named_in_plain_words(rig, monkeypatch):
    async def silent(valve, minutes):
        raise DeviceOffline("no answer to start station 6 after 3 tries (TimeoutError: )")
    monkeypatch.setattr(rig.rb, "start", silent)
    cid = rig.request("start", "z3", Minutes=10)
    await rig.run_commands()
    assert rig.cmd(cid)["Result"] == "the Rain Bird isn't answering, so the start didn't get through"
    rig.rb.offline = True
    for _ in range(3):
        await rig.bridge.poll(RAIN_BIRD)
    said = [a["Message"] for a in rig.store.open_alerts()]
    assert len(said) == 2 and all("isn't answering the shed PC" in m and "tries" not in m for m in said)
