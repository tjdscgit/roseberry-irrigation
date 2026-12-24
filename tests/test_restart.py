"""Restarting the Rain Bird at its plug (bridge/restart.py).

Nothing here reaches Home Assistant, a plug or a controller: a pretend plug stands in, and
turning it off and on can be made to un-freeze the pretend Rain Bird.
"""

import json

import pytest
from aiohttp import web

from bridge import config
from bridge.adapters.base import DeviceError
from bridge.models import RAIN_BIRD
from bridge.restart import HomeAssistantPlug, RainBirdRestart
from tests.test_core import ST5, make_rig


class FakePlug:
    def __init__(self, rb, fixes=True):
        self.rb, self.fixes = rb, fixes
        self.on = True
        self.down = False          # Home Assistant can't reach it
        self.stuck = False         # ignores "on"
        self.calls = []
        self.when_off = None

    async def is_on(self):
        if self.down:
            raise DeviceError("the Rain Bird's plug isn't answering Home Assistant")
        return self.on

    async def switch(self, on):
        self.calls.append(on)
        if self.down:
            raise DeviceError("the Rain Bird's plug isn't answering Home Assistant")
        if on and self.stuck:
            return
        if on and not self.on and self.fixes:
            self.rb.offline = False
        self.on = on
        if not on and self.when_off:
            self.when_off()

    async def close(self):
        pass


@pytest.fixture
async def rig(tmp_path):
    r = make_rig()
    await r.bridge.startup()
    r.plug = FakePlug(r.rb)
    r.dir = tmp_path
    attach(r)
    return r


def attach(r):
    r.bridge.restart = RainBirdRestart(r.bridge, r.plug, r.bridge.cfg.homeassistant, str(r.dir),
                                       now=r.time.now, sleep=r.time.sleep)
    return r.bridge.restart


async def go(r, minutes, poll=True):
    """Time passes: the restart check every 30 s, a Rain Bird poll every 3 min or when nudged."""
    b, end = r.bridge, r.time.t + minutes * 60
    next_poll = r.time.t
    while r.time.t < end:
        if poll and (r.time.t >= next_poll or b.rainbird_wake.is_set()):
            b.rainbird_wake.clear()
            await b.poll(RAIN_BIRD)
            next_poll = r.time.t + 180
        await b.restart.tick()
        r.time.advance(30)


def titles(r):
    return [t for t, _ in r.notes.sent]


async def test_quiet_rain_bird_is_restarted_and_the_phone_hears(rig):
    rig.rb.offline = True
    await go(rig, 9)
    assert rig.plug.calls == []
    await go(rig, 6)
    assert rig.plug.calls == [False, True] and rig.plug.on
    assert rig.bridge.online[RAIN_BIRD]
    assert "Rain Bird was restarted and is back" in titles(rig)
    assert rig.store.open_alerts() == []


async def test_nothing_happens_while_it_answers_or_after_a_short_gap(rig):
    await go(rig, 60)
    rig.rb.offline = True
    await go(rig, 7)
    rig.rb.offline = False
    await go(rig, 60)
    assert rig.plug.calls == []


async def test_waits_for_a_zone_to_finish(rig):
    rig.request("start", "z3", Minutes=30)
    await rig.run_commands()
    rig.rb.offline = True
    await go(rig, 29)
    assert rig.plug.calls == []
    await go(rig, 10)                       # its own timer has ended it by now
    assert rig.plug.calls == [False, True]


async def test_waits_for_a_run_the_controller_started_itself(rig):
    rig.rb.force_watering(ST5, 20)
    await rig.bridge.poll(RAIN_BIRD)
    rig.rb.offline = True
    await go(rig, 55)                       # Z3's Max minutes is 60: it could be going until then
    assert rig.plug.calls == []


async def test_restart_that_doesnt_help_says_so_and_waits_an_hour(rig):
    rig.plug.fixes = False
    rig.rb.offline = True
    await go(rig, 50)
    assert rig.plug.calls == [False, True]
    assert titles(rig).count("Restarting the Rain Bird didn't bring it back") == 1
    await go(rig, 30)
    assert rig.plug.calls == [False, True] * 2


async def test_no_more_than_four_a_day_even_across_bridge_restarts(rig):
    rig.plug.fixes = False
    rig.rb.offline = True
    await go(rig, 3 * 60)
    attach(rig)
    await go(rig, 12 * 60)
    assert rig.plug.calls == [False, True] * 4
    await go(rig, 12 * 60)
    assert len(rig.plug.calls) > 8          # the next day it may try again


async def test_plug_switched_off_by_hand_is_left_off(rig):
    rig.plug.on = False
    rig.rb.offline = True
    await go(rig, 60)
    assert rig.plug.calls == [] and not rig.plug.on


async def test_plug_that_doesnt_answer_is_not_switched(rig):
    rig.plug.down = True
    rig.rb.offline = True
    await go(rig, 60)
    assert rig.plug.calls == []
    assert "plug isn't answering" in rig.bridge.restart.held


async def test_wifi_down_is_not_the_rain_birds_fault(rig):
    rig.bridge.router_up = False
    rig.rb.offline = True
    await go(rig, 60)
    assert rig.plug.calls == []
    rig.bridge.router_up = True
    await go(rig, 5)
    assert rig.plug.calls == [False, True]


async def test_wrong_password_is_not_fixed_by_a_restart(rig, monkeypatch):
    async def refused():
        raise DeviceError("the Rain Bird rejected the password in config.toml")
    monkeypatch.setattr(rig.rb, "status", refused)
    await go(rig, 60)
    assert rig.plug.calls == []


async def test_dry_run_never_switches(tmp_path):
    r = make_rig(dry_run=True)
    await r.bridge.startup()
    r.plug, r.dir = FakePlug(r.rb), tmp_path
    attach(r)
    r.rb.offline = True
    await go(r, 60)
    assert r.plug.calls == []


async def test_plug_stuck_off_is_critical_and_keeps_trying(rig):
    rig.rb.offline = True
    rig.plug.stuck = True
    await go(rig, 20)
    assert not rig.plug.on
    [alert] = [a for a in rig.store.open_alerts() if a["Kind"] == "rainbird_no_power"]
    assert alert["Severity"] == "critical"
    assert titles(rig).count("The Rain Bird's plug may be stuck off") == 1
    rig.plug.stuck = False
    await go(rig, 5)
    assert rig.plug.on and rig.bridge.online[RAIN_BIRD]
    assert "rainbird_no_power" not in [a["Kind"] for a in rig.store.open_alerts()]
    assert rig.plug.calls.count(False) == 1


async def test_plug_lost_just_after_going_off_is_turned_on_when_it_answers(rig):
    rig.rb.offline = True
    rig.plug.when_off = lambda: setattr(rig.plug, "down", True)
    await go(rig, 20)
    assert not rig.plug.on
    rig.plug.down = False
    await go(rig, 1)
    assert rig.plug.on


async def test_bridge_dying_with_the_plug_off_turns_it_on_at_the_next_start(rig):
    rig.rb.offline = True

    class PowerCut(BaseException):
        pass

    def die():
        raise PowerCut
    rig.plug.when_off = die
    with pytest.raises(PowerCut):
        await go(rig, 20)
    assert not rig.plug.on
    assert json.loads((rig.dir / "rainbird_plug.json").read_text())["power_off"] is True
    attach(rig)                              # the bridge starts again
    await rig.bridge.restart.tick()
    assert rig.plug.on
    assert json.loads((rig.dir / "rainbird_plug.json").read_text())["power_off"] is False


async def test_clean_shutdown_turns_the_plug_back_on(rig):
    rig.plug.on = False
    rig.bridge.restart.power_off = True
    await rig.bridge.shutdown()
    assert rig.plug.on


async def test_unreadable_note_errs_on_the_side_of_power(rig):
    (rig.dir / "rainbird_plug.json").write_text("{half a fi")
    rig.plug.on = False
    await attach(rig).tick()
    assert rig.plug.on


# ---------------------------------------------------------------- settings

def ha(**over):
    return config.parse({"homeassistant": {"token": "good", **over}}).homeassistant


def test_off_by_default():
    assert config.parse({}).homeassistant.rainbird_switch == ""


@pytest.mark.parametrize("over", [
    {"rainbird_switch": "switch.shed_irrigation_pump", "switch_entity": "switch.shed_irrigation_pump"},
    {"rainbird_switch": "switch.shed_irrigation_pump", "switch_entity": "",
     "power_entity": "sensor.shed_irrigation_pump_power"},
])
def test_the_pumps_plug_is_refused(over):
    with pytest.raises(config.ConfigError, match="pump's plug"):
        ha(**over)


def test_only_a_switch_will_do():
    with pytest.raises(config.ConfigError, match="switch."):
        ha(rainbird_switch="sensor.rain_bird_power")


# ---------------------------------------------------------------- talking to Home Assistant

async def test_switches_only_its_own_plug_through_home_assistant():
    states, posts = {"switch.rain_bird": "on"}, []

    async def get(request):
        entity = request.match_info["entity"]
        if entity not in states:
            return web.json_response({}, status=404)
        return web.json_response({"state": states[entity]})

    async def post(request):
        body = await request.json()
        posts.append((request.match_info["what"], body, request.headers["Authorization"]))
        states[body["entity_id"]] = request.match_info["what"].removeprefix("turn_")
        return web.json_response([])

    app = web.Application()
    app.router.add_get("/api/states/{entity}", get)
    app.router.add_post("/api/services/switch/{what}", post)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    url = f"http://127.0.0.1:{site._server.sockets[0].getsockname()[1]}"
    plug = HomeAssistantPlug(ha(url=url, rainbird_switch="switch.rain_bird"))
    missing = HomeAssistantPlug(ha(url=url, rainbird_switch="switch.nope"))
    try:
        assert await plug.is_on()
        await plug.switch(False)
        assert not await plug.is_on()
        await plug.switch(True)
        assert await plug.is_on()
        assert posts == [("turn_off", {"entity_id": "switch.rain_bird"}, "Bearer good"),
                         ("turn_on", {"entity_id": "switch.rain_bird"}, "Bearer good")]
        states["switch.rain_bird"] = "unavailable"
        with pytest.raises(DeviceError, match="isn't answering"):
            await plug.is_on()
        with pytest.raises(DeviceError, match="has no switch.nope"):
            await missing.is_on()
    finally:
        await plug.close()
        await missing.close()
        await runner.cleanup()
