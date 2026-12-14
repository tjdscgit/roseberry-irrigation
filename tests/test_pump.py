"""The pump's power (bridge/pump.py): readings, the app's row and the alerts.

Nothing here reaches Home Assistant, the plug or a controller: the bridge runs against
the pretend controllers and in-memory database from test_core, with a pretend plug.
"""

from datetime import timedelta

import pytest
from aiohttp import web

from bridge import config
from bridge.adapters.base import DeviceError
from bridge.pump import DEVICE, HomeAssistantPump, PumpReading, PumpWatch
from tests.test_core import make_rig


class FakePlug:
    def __init__(self, watts=0.0, switch_on=True):
        self.watts = watts
        self.switch_on = switch_on
        self.down = False
        self.reads = 0

    async def read(self):
        self.reads += 1
        if self.down:
            raise DeviceError("the pump's plug isn't answering Home Assistant")
        return PumpReading(self.watts, 2.5, 227.0, self.switch_on)

    async def close(self):
        pass


async def rig_with_pump(*, pretend=frozenset(), **ha):
    r = make_rig(pretend=pretend, homeassistant={"enabled": True, "token": "x", **ha})
    plug = FakePlug()
    r.bridge.pump = PumpWatch(r.bridge, plug, r.bridge.cfg.homeassistant, now=r.time.now)
    await r.bridge.startup()
    return r, plug


async def tick(r, n=1, every=30):
    for _ in range(n):
        await r.bridge.pump.tick()
        r.time.advance(every)


async def start(r, zone="z3", minutes=30):
    r.request("start", zone, Minutes=minutes)
    await r.run_commands()


def kinds(r):
    return sorted(a["Kind"] for a in r.store.open_alerts())


async def test_watts_reach_the_app_row():
    r, plug = await rig_with_pump()
    plug.watts = 565.3
    await tick(r)
    row = r.store.devices[DEVICE]
    assert row["Online"] is True and row["Watering"] is True
    assert row["Raw"]["watts"] == 565.3 and row["Raw"]["switch_on"] is True
    assert row["Raw"]["feeds"] == ["Rain Bird"]


async def test_row_only_rewritten_when_something_changes():
    r, plug = await rig_with_pump()
    plug.watts = 560
    await tick(r)
    r.store.devices[DEVICE]["Updated at"] = "marker"
    plug.watts = 565                     # small wobble: no write (every write reloads the app)
    await tick(r)
    assert r.store.devices[DEVICE]["Updated at"] == "marker"
    plug.watts = 2                       # pump stopped: written straight away
    await tick(r)
    assert r.store.devices[DEVICE]["Watering"] is False


async def test_zone_watering_with_no_pump_power_alerts_once_then_clears():
    r, plug = await rig_with_pump()
    await start(r)
    plug.watts = 3
    await tick(r, 6)                     # first 3 minutes: the pump is allowed time to start
    assert kinds(r) == []
    await tick(r, 3)
    assert kinds(r) == ["no_pump_power"]
    alert = r.store.open_alerts()[0]
    assert alert["Severity"] == "critical" and alert["Zone"] == "z3"
    assert "Z3" in alert["Message"]
    await tick(r, 4)                     # still off: no repeat messages
    assert len([n for n in r.notes.sent if "pump isn't running" in n[0]]) == 1
    plug.watts = 560
    await tick(r)
    assert kinds(r) == []
    assert r.notes.sent[-1][0] == "The pump is running again"


async def test_one_low_reading_is_not_enough():
    r, plug = await rig_with_pump()
    plug.watts = 560
    await start(r)
    r.time.advance(240)
    plug.watts = 0
    await tick(r)
    plug.watts = 560
    await tick(r)
    assert kinds(r) == []


async def test_plug_switched_off_is_named():
    r, plug = await rig_with_pump()
    plug.watts, plug.switch_on = 0, False
    await start(r)
    r.time.advance(240)
    await tick(r, 2)
    assert "switched off" in r.store.open_alerts()[0]["Message"]


async def test_alert_closes_quietly_when_the_zone_finishes():
    r, plug = await rig_with_pump()
    await start(r, minutes=5)
    r.time.advance(240)
    await tick(r, 2)
    assert kinds(r) == ["no_pump_power"]
    r.time.advance(120)
    await r.bridge.poll("Rain Bird")     # the controller reports the run over
    sent = len(r.notes.sent)
    await tick(r)
    assert kinds(r) == []
    assert len(r.notes.sent) == sent     # nothing to tell: the pump didn't come back


async def test_linktap_zones_are_not_on_the_pump_by_default():
    r, plug = await rig_with_pump()
    await start(r, zone="z13")
    r.time.advance(600)
    await tick(r, 3)
    assert kinds(r) == []


async def test_pump_running_with_no_zone_alerts_after_the_limit():
    r, plug = await rig_with_pump(idle_alert_minutes=60)
    plug.watts = 560
    await tick(r, 120)                   # 60 min
    assert kinds(r) == []
    await tick(r)
    assert kinds(r) == ["pump_no_zone"]
    plug.watts = 1
    await tick(r)
    assert kinds(r) == []
    assert r.notes.sent[-1][0] == "The pump has stopped"


async def test_pump_running_for_a_zone_is_not_idle():
    r, plug = await rig_with_pump(idle_alert_minutes=10)
    plug.watts = 560
    await start(r, minutes=60)
    await tick(r, 40)                    # 20 min
    assert kinds(r) == []


async def test_idle_alert_can_be_switched_off():
    r, plug = await rig_with_pump(idle_alert_minutes=0)
    plug.watts = 560
    await tick(r, 400)
    assert kinds(r) == []


async def test_monitor_offline_shows_quickly_but_alerts_only_after_15_min():
    r, plug = await rig_with_pump()
    plug.watts = 560
    await tick(r)
    plug.down = True
    await tick(r, 3)
    assert r.store.devices[DEVICE]["Online"] is False
    assert kinds(r) == []
    await tick(r, 28)
    assert kinds(r) == ["device_offline"]
    plug.down = False
    await tick(r)
    assert kinds(r) == []
    assert r.store.devices[DEVICE]["Online"] is True
    assert r.notes.sent[-1][0] == "Pump power monitor is back"


async def test_pretend_rain_bird_runs_are_ignored():
    r, plug = await rig_with_pump(pretend=frozenset({"Rain Bird"}))
    await start(r)
    r.time.advance(600)
    await tick(r, 3)
    assert kinds(r) == []


# ---------------------------------------------------------------- talking to Home Assistant

@pytest.fixture
async def fake_ha(aiohttp_unused_port=None):
    states = {"sensor.irrigation_pump_power": "565.3", "sensor.irrigation_pump_current": "3.7",
              "sensor.irrigation_pump_voltage": "226.8", "switch.irrigation_pump": "on"}
    seen = []

    async def handler(request):
        seen.append(request.headers.get("Authorization"))
        if request.headers.get("Authorization") != "Bearer good":
            return web.json_response({"message": "Invalid"}, status=401)
        entity = request.match_info["entity"]
        if entity not in states:
            return web.json_response({"message": "Entity not found."}, status=404)
        return web.json_response({"entity_id": entity, "state": states[entity]})

    app = web.Application()
    app.router.add_get("/api/states/{entity}", handler)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    yield f"http://127.0.0.1:{port}", states, seen
    await runner.cleanup()


def ha_cfg(url, token="good", **over):
    return config.parse({"homeassistant": {"enabled": True, "url": url, "token": token, **over}}).homeassistant


async def test_reads_power_current_voltage_and_switch(fake_ha):
    url, states, seen = fake_ha
    ha = HomeAssistantPump(ha_cfg(url))
    try:
        r = await ha.read()
    finally:
        await ha.close()
    assert r == PumpReading(565.3, 3.7, 226.8, True)
    assert set(seen) == {"Bearer good"}


async def test_unavailable_plug_is_a_failed_read(fake_ha):
    url, states, _ = fake_ha
    states["sensor.irrigation_pump_power"] = "unavailable"
    ha = HomeAssistantPump(ha_cfg(url))
    try:
        with pytest.raises(DeviceError, match="isn't answering"):
            await ha.read()
    finally:
        await ha.close()


async def test_wrong_token_says_so(fake_ha):
    url, _, _ = fake_ha
    ha = HomeAssistantPump(ha_cfg(url, token="bad"))
    try:
        with pytest.raises(DeviceError, match="token"):
            await ha.read()
    finally:
        await ha.close()


async def test_missing_extras_dont_stop_the_reading(fake_ha):
    url, states, _ = fake_ha
    del states["sensor.irrigation_pump_current"], states["switch.irrigation_pump"]
    ha = HomeAssistantPump(ha_cfg(url))
    try:
        r = await ha.read()
    finally:
        await ha.close()
    assert r.watts == 565.3 and r.amps is None and r.switch_on is None


async def test_home_assistant_off_by_default():
    cfg = config.parse({})
    assert cfg.homeassistant.enabled is False
    assert "tok-SECRET-123" not in repr(config.parse({"homeassistant": {"token": "tok-SECRET-123"}}))
