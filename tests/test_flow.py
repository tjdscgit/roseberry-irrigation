"""The end-of-cycle water report (bridge/flow.py), including a replay of the real 29 Dec 2026 readings.

Nothing here reaches Home Assistant, the pump or a controller.
"""

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from aiohttp import web

from bridge import config
from bridge.flow import FlowReading, Trace, summarise
from bridge.programs import water_words
from bridge.pump import HomeAssistantFlow, HomeAssistantPump, PumpWatch
from tests.test_core import make_rig
from tests.test_pump import FakePlug

REAL = json.loads((Path(__file__).parent / "data" / "esybox_2026-12-29.json").read_text())


def clock(text):
    return datetime.fromisoformat(f"2026-12-28T{text}+00:00")


def real_trace(start, minutes, shared=()):
    """What the bridge would have gathered: the plug every 30 s, the EsyBox at each of its refreshes."""
    t0 = clock(start)
    mins = lambda s: (clock(s) - t0).total_seconds() / 60
    held = lambda key, s: next(v for at, v in reversed(REAL[key]) if at <= s)
    t = Trace(shared=list(shared))
    t.power = [(mins(s), w) for s, w in REAL["watts"] if 0 <= mins(s) <= minutes + 2]
    t.flow = [(mins(s), held("flow", s), held("bar", s)) for s in REAL["refreshes"] if 0 <= mins(s) <= minutes + 2]
    return t


def kinds(rep):
    return [c["kind"] for c in rep["Checks"]]


def test_real_greenhouse_run_is_steady():
    rep = summarise(real_trace("21:00:09", 15), 15, 50)
    assert rep["Flow L/min"] == pytest.approx(37.4) and rep["Pressure bar"] == 3.6
    assert 520 <= rep["Litres"] <= 565
    assert rep["Checks"] == []          # the higher power while the tape fills isn't a "change"


def test_real_plot_e_run_is_steady():
    rep = summarise(real_trace("22:21:51", 20), 20, 50)
    assert rep["Flow L/min"] == pytest.approx(23.6, abs=0.1) and rep["Checks"] == []
    assert rep["Litres"] == pytest.approx(470, abs=20)


def test_real_ab_north_allows_for_the_nursery_on_the_same_pump():
    # The Nursery shared the pump for the first 5 min, and the stop was asked for about 11 min in.
    rep = summarise(real_trace("22:00:07", 15.7, shared=[(0.1, 4.9)]), 15.7, 50, stop_asked=11.2)
    assert rep["Flow L/min"] == pytest.approx(34.85, abs=0.1) and rep["Checks"] == []
    assert rep["Pump minutes"] == pytest.approx(11.8, abs=0.2)   # only the minutes the pump really ran count as litres


def test_real_nursery_finishing_would_look_like_a_change_if_it_were_not_known():
    assert kinds(summarise(real_trace("22:00:07", 15.7), 15.7, 50, stop_asked=11.2)) == ["changed"]


def steady(minutes=20, watts=430.0, lpm=23.5):
    t = Trace()
    t.power = [(m / 2, watts) for m in range(1, int(minutes * 2) + 1)]
    t.flow = [(m, lpm, 3.6) for m in (4, 9.5, 15)]
    return t


def test_flow_stopping_part_way():
    t = steady()
    t.power = [(m, w if m < 8 else 3.0) for m, w in t.power]
    t.flow = [(4, 23.5, 3.6), (9.5, 0.0, 3.9), (15, 0.0, 3.9)]
    rep = summarise(t, 20, 50)
    assert kinds(rep) == ["stopped"] and rep["Checks"][0]["text"] == "Flow stopped 8 min in"
    assert rep["Litres"] == pytest.approx(23.5 * 7.5, abs=1)


def test_flow_stopping_and_coming_back():
    t = steady()
    t.power = [(m, 3.0 if 8 <= m < 11 else w) for m, w in t.power]
    assert summarise(t, 20, 50)["Checks"][0]["text"] == "Flow stopped 8 min in, and started again at 11 min"


def test_one_odd_reading_and_the_normal_end_are_not_a_stop():
    t = steady()
    t.power = [(m, 0.0 if m == 8 or m >= 19.5 else w) for m, w in t.power]
    assert summarise(t, 20, 50)["Checks"] == []


def test_pump_never_ran():
    rep = summarise(Trace(power=[(m / 2, 3.0) for m in range(1, 20)]), 10, 50)
    assert kinds(rep) == ["no_pump"] and rep["Litres"] is None


@pytest.mark.parametrize("after, word", [(520.0, "harder"), (350.0, "less")])
def test_a_lasting_power_change_is_flagged(after, word):
    t = steady()
    t.power = [(m, w if m < 10 else after) for m, w in t.power]
    (c,) = summarise(t, 20, 50)["Checks"]
    assert c["kind"] == "changed" and word in c["text"] and c["at"] == 10


def test_measured_change_gives_both_figures():
    t = steady()
    t.flow = [(4, 23.5, 3.6), (9.5, 23.6, 3.6), (15, 31.0, 3.6)]
    assert summarise(t, 20, 50)["Checks"][0]["text"] == "Flow rose from 23.5 to 31 L/min about 15 min in"


def test_compared_with_usual_at_the_same_pressure():
    before = [{"Flow L/min": f, "Pressure bar": 3.6} for f in (33, 34, 33.5)]
    rep = summarise(steady(), 20, 50, before)
    assert kinds(rep) == ["low"] and rep["Usual L/min"] == 33.5
    assert summarise(steady(), 20, 50, before[:2])["Checks"] == []        # too few runs to know
    other = [{**r, "Pressure bar": 4.8} for r in before]                  # fertigating runs higher
    assert summarise(steady(), 20, 50, other)["Usual L/min"] is None


def test_a_burst_that_drags_the_pressure_down_is_still_compared():
    before = [{"Flow L/min": f, "Pressure bar": 3.6} for f in (44.5, 44.4, 44.7)]
    t = steady(watts=1300.0)
    t.flow = [(m, 96.5, 2.9) for m in (4, 9.5, 15)]      # Plot D, 28 Dec
    assert kinds(summarise(t, 20, 50, before)) == ["high"]


def test_a_valve_that_never_opened():
    t = steady()                                          # Plot C, 25-27 Dec: a short burst every 4 min
    t.power = [(m, 400.0 if m % 4 == 1 else 3.0) for m, _ in t.power]
    t.flow = []
    (c,) = summarise(t, 20, 50)["Checks"]
    assert c["kind"] == "no_flow" and "Hardly any water" in c["text"]


def test_a_run_cut_off_within_a_minute_is_not_a_pump_fault():
    assert summarise(Trace(power=[(0.3, 3.0)]), 0.4, 50, stop_asked=0.2)["Checks"] == []


def test_finish_message_words():
    rows = [{"Zone": "a", "Litres": 470, "Checks": []},
            {"Zone": "b", "Litres": None, "Checks": [{"kind": "stopped", "text": "Flow stopped 8 min in"}]}]
    assert water_words(rows, 2, str.upper) == " About 470 L pumped (1 zone(s) not measured). Check B: Flow stopped 8 min in."
    assert water_words([], 2, str) == ""


# ------------------------------------------------------------------ through the bridge

class FakeEsyBox:
    def __init__(self, time):
        self.time, self.lpm, self.at, self.broken = time, 30.0, None, False

    async def read(self):
        if self.broken:
            raise RuntimeError("no such sensor")
        return FlowReading(self.at or self.time.now(), self.lpm, 3.6)


async def rig():
    r = make_rig(homeassistant={"enabled": True, "token": "x"})
    r.plug, r.esy = FakePlug(watts=430.0), FakeEsyBox(r.time)
    r.bridge.pump = PumpWatch(r.bridge, r.plug, r.bridge.cfg.homeassistant, now=r.time.now, flow=r.esy)
    await r.bridge.startup()
    return r


async def water(r, minutes):
    r.request("start", "z3", Minutes=minutes, **{"Program run": "p1@x"})
    await r.run_commands()
    for _ in range(int(minutes * 2)):
        r.time.advance(30)
        await r.bridge.pump.tick()


async def test_a_run_saves_a_report_and_keeps_its_own_record():
    r = await rig()
    await water(r, 10)
    await r.bridge.process_commands()
    run = next(iter(r.bridge.runs.values()))
    await r.bridge._end_run(run, "finished")
    (row,) = r.store.run_water
    assert row["Zone"] == "z3" and row["Program run"] == "p1@x" and row["Flow L/min"] == 30
    assert row["Litres"] == pytest.approx(300, abs=5) and row["Checks"] == []
    assert len(r.store.events) == 1 and not r.bridge.pump.flow.traces


async def test_a_reading_from_before_the_run_is_not_used():
    r = await rig()
    r.esy.at = r.time.now() - timedelta(minutes=3)
    await water(r, 5)
    await r.bridge._end_run(next(iter(r.bridge.runs.values())), "finished")
    assert r.store.run_water[0]["Flow L/min"] is None


async def test_trouble_with_the_esybox_or_table_never_touches_the_run():
    r = await rig()
    r.esy.broken = True

    async def no_table(row):
        raise RuntimeError("no such table")
    r.store.insert_run_water = no_table
    await water(r, 5)
    assert r.store.devices["pump"]["Online"] is True
    await r.bridge._end_run(next(iter(r.bridge.runs.values())), "finished")
    assert len(r.store.events) == 1


async def test_a_slow_database_never_holds_up_the_next_zone(monkeypatch):
    import asyncio
    monkeypatch.setattr("bridge.core.REPORT_SECONDS", 0.05)
    r = await rig()
    await water(r, 5)
    real = asyncio.sleep

    async def stuck(zone):
        await real(30)
    r.store.recent_run_water = stuck
    await asyncio.wait_for(r.bridge._end_run(next(iter(r.bridge.runs.values())), "finished"), 5)
    assert len(r.store.events) == 1


async def test_reads_home_assistant():
    states = {"sensor.esy_so_poweronseconds": ("100", "2026-12-28T22:28:11.403Z"),
              "sensor.esy_vf_flowliter": ("23.6", "2026-12-28T22:20:00Z"), "sensor.esy_vp_pressurebar": ("3.6", "x")}

    async def state(req):
        s, at = states[req.match_info["e"]]
        return web.json_response({"state": s, "last_updated": at})
    app = web.Application()
    app.router.add_get("/api/states/{e}", state)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    plug = HomeAssistantPump(config.HomeAssistantSection(url=f"http://127.0.0.1:{site._server.sockets[0].getsockname()[1]}"))
    try:
        got = await HomeAssistantFlow(plug, "sensor.esy").read()
        # Stamped with the refresh, not with when the flow last happened to change.
        assert got == FlowReading(datetime(2026, 12, 28, 22, 28, 11, 403000, timezone.utc), 23.6, 3.6)
        states["sensor.esy_vf_flowliter"] = ("unavailable", "x")
        assert await HomeAssistantFlow(plug, "sensor.esy").read() is None
    finally:
        await plug.close()
        await runner.cleanup()


def test_prefix_is_checked():
    with pytest.raises(config.ConfigError):
        config.parse({"homeassistant": {"esybox_prefix": "esyboxv2"}})
