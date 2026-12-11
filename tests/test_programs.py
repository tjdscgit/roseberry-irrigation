"""Programs: the bridge runs app-made programs from its own clock, one zone at a time."""

from datetime import date, datetime, time, timedelta

import pytest

from bridge.models import RAIN_BIRD
from bridge.programs import Program, Scheduler, Step, due_starts
from bridge.timeutil import FARM_TZ

from tests.test_core import ST5, ST6, make_rig


def program_row(start_local: datetime, **over) -> dict:
    row = {"id": "p1", "Name": "Morning field", "Enabled": True,
           "Days": ["mon", "tue", "wed", "thu", "fri", "sat", "sun"],
           "Start times": [f"{start_local:%H:%M}"],
           "Steps": [{"zone": "z3", "minutes": 1}, {"zone": "z4", "minutes": 1}],
           "Retry minutes": 10}
    row.update(over)
    return row


async def program_rig(tmp_path, **over):
    rig = make_rig(programs={"enabled": True, "data_dir": str(tmp_path)})
    # Start the clock on a whole minute so "start time = now" is exact.
    rig.time.base = rig.time.base.replace(second=0)
    local = rig.time.now().astimezone(FARM_TZ)
    rig.store.program_rows = [program_row(local, **over)]
    await rig.bridge.startup()
    return rig


async def step(rig, seconds):
    rig.time.advance(seconds)
    await rig.bridge.poll(RAIN_BIRD)
    await rig.bridge.scheduler.tick()


def rb_starts(rig):
    return [c[1] for c in rig.starts(rig.rb)]


# ---------------------------------------------------------------- when programs are due

def test_due_on_chosen_days_within_the_catch_up_window():
    p = Program.from_row({"id": "p", "Name": "P", "Enabled": True, "Days": ["wed"], "Start times": ["09:00"],
                          "Steps": [{"zone": "z", "minutes": 30}], "Retry minutes": 60})
    wed = datetime(2026, 11, 4, 9, 0, tzinfo=FARM_TZ)     # a Wednesday
    assert [k for _, k, _ in due_starts([p], wed, set())] == ["p@2026-11-04T09:00"]
    assert due_starts([p], wed + timedelta(minutes=89), set())           # still catching up
    assert not due_starts([p], wed + timedelta(minutes=90), set())       # window closed
    assert not due_starts([p], wed - timedelta(minutes=1), set())        # not yet
    assert not due_starts([p], wed + timedelta(days=1), set())           # Thursday
    assert not due_starts([p], wed, {"p@2026-11-04T09:00"})              # already begun


def test_every_n_days_and_switched_off():
    row = {"id": "p", "Name": "P", "Enabled": True, "Every days": 3, "Anchor date": "2026-11-01",
           "Start times": ["05:00"], "Steps": [{"zone": "z", "minutes": 5}]}
    p = Program.from_row(row)
    assert p.runs_on(date(2026, 11, 4)) and not p.runs_on(date(2026, 11, 3))
    off = Program.from_row({**row, "Enabled": False})
    assert not due_starts([off], datetime(2026, 11, 4, 5, 0, tzinfo=FARM_TZ), set())


def test_bad_steps_and_times_are_ignored():
    p = Program.from_row({"id": "p", "Name": "P", "Start times": ["9am", "06:30"],
                          "Steps": [{"zone": "z", "minutes": 0}, {"zone": "z2", "minutes": "x"}, {"zone": "z3", "minutes": 4}]})
    assert p.times == (time(6, 30),) and [s.zone for s in p.steps] == ["z3"]


# ---------------------------------------------------------------- running

async def test_zones_run_one_after_another_and_are_logged(tmp_path):
    rig = await program_rig(tmp_path)
    await rig.bridge.scheduler.tick()
    assert rb_starts(rig) == [ST5]
    [c] = rig.store.command_rows
    assert c["Program"] == "p1" and c["Requested by"] == "program: Morning field (1/2)"

    await step(rig, 61)
    assert rb_starts(rig) == [ST5, ST6]          # the next zone only after the first finished
    await step(rig, 61)
    assert not rig.bridge.scheduler.runs
    assert [e["Zone"] for e in rig.store.events] == ["z3", "z4"]
    assert not rig.store.open_alerts()


async def test_a_restart_never_waters_the_same_start_twice(tmp_path):
    rig = await program_rig(tmp_path)
    await rig.bridge.scheduler.tick()
    again = Scheduler(rig.bridge, str(tmp_path))
    await again.refresh(force=True)
    await again.tick()
    assert not again.runs


async def test_offline_device_is_retried_then_missed_zones_alert(tmp_path):
    rig = await program_rig(tmp_path)
    rig.rb.offline = True
    for _ in range(3):
        await rig.bridge.poll(RAIN_BIRD)
    await rig.bridge.scheduler.tick()
    assert rb_starts(rig) == []

    rig.rb.offline = False                        # back after 5 minutes: catches up
    await step(rig, 5 * 60)
    assert rb_starts(rig) == [ST5]

    rig.rb.offline = True                         # gone again for good
    await step(rig, 61)
    for _ in range(40):
        await step(rig, 60)
    [alert] = [a for a in rig.store.open_alerts() if a["Kind"] == "program_missed"]
    assert "Z4" in alert["Message"] and alert["Severity"] == "critical"


async def test_runs_from_the_saved_copy_when_the_internet_is_down(tmp_path):
    rig = await program_rig(tmp_path)
    await rig.bridge.scheduler.refresh(force=True)   # saves programs.json
    assert (tmp_path / "programs.json").exists()

    fresh = make_rig(programs={"enabled": True, "data_dir": str(tmp_path / "copy")})
    (tmp_path / "copy").mkdir()
    (tmp_path / "copy" / "programs.json").write_bytes((tmp_path / "programs.json").read_bytes())
    fresh.time.base = rig.time.base
    fresh.store.offline = True
    await fresh.bridge.startup()
    await fresh.bridge.scheduler.tick()
    assert rb_starts(fresh) == [ST5]             # started from a local request
    assert fresh.store.command_rows == []


async def test_rain_skip(tmp_path):
    rig = await program_rig(tmp_path, **{"Rain skip mm": 5})
    await rig.bridge.weather_tick()
    rig.bridge.last_weather = type(rig.bridge.last_weather)(**{**rig.bridge.last_weather.__dict__, "rain_day_mm": 8.0})
    await rig.bridge.scheduler.tick()
    await rig.bridge.scheduler.tick()
    assert rb_starts(rig) == []
    assert any(t.startswith("Morning field skipped for rain") for t, _ in rig.notes.sent)


def _temp(rig, c, age_minutes=0):
    w = rig.bridge.last_weather
    rig.bridge.last_weather = type(w)(**{**w.__dict__, "temp_c": c,
                                         "observed_at": rig.time.now() - timedelta(minutes=age_minutes)})


async def test_heat_only_skips_when_mild_and_stays_quiet(tmp_path):
    rig = await program_rig(tmp_path, **{"Min temp C": 32})
    await rig.bridge.weather_tick()
    _temp(rig, 27.4)
    await rig.bridge.scheduler.tick()
    await step(rig, 60)
    assert rb_starts(rig) == []
    assert rig.notes.sent == []          # no phone alert for a mild day


async def test_heat_only_waters_when_hot(tmp_path):
    rig = await program_rig(tmp_path, **{"Min temp C": 32})
    await rig.bridge.weather_tick()
    _temp(rig, 33.5)
    await rig.bridge.scheduler.tick()
    await step(rig, 10)
    assert rb_starts(rig) != []


async def test_heat_only_doesnt_water_blind(tmp_path):
    rig = await program_rig(tmp_path, **{"Min temp C": 32})
    await rig.bridge.weather_tick()
    _temp(rig, 35, age_minutes=45)       # hot, but the reading is too old to trust
    await rig.bridge.scheduler.tick()
    await step(rig, 60)
    assert rb_starts(rig) == []


async def test_stop_all_also_cancels_the_zones_still_to_come(tmp_path):
    rig = await program_rig(tmp_path)
    await rig.bridge.scheduler.tick()
    rig.request("stop_all")
    await rig.run_commands()
    await step(rig, 61)
    await step(rig, 61)
    assert rb_starts(rig) == [ST5]
    assert not rig.store.open_alerts()


async def test_stop_program_and_run_now(tmp_path):
    rig = await program_rig(tmp_path, **{"Start times": []})   # no schedule: only "run now"
    rig.request("run_program", Program="p1")
    await rig.run_commands()
    assert rb_starts(rig) == [ST5]
    rig.request("stop_program", Program="p1")
    await rig.run_commands()
    await step(rig, 61)
    assert rb_starts(rig) == [ST5] and not rig.bridge.runs


async def test_programs_switched_off_by_default(tmp_path):
    rig = make_rig()
    await rig.bridge.startup()
    assert not rig.bridge.scheduler.auto
    cid = rig.request("run_program", Program="p1")
    await rig.run_commands()
    assert rig.cmd(cid)["Status"] == "rejected"


async def test_covered_zones_still_water_after_rain(tmp_path):
    rig = await program_rig(tmp_path, **{"Rain skip mm": 5})
    rig.store.zone_rows = [{**z, "Ignore rain": True} if z["id"] == "z4" else z for z in rig.store.zone_rows]
    await rig.bridge.refresh_zones(force=True)
    await rig.bridge.weather_tick()
    rig.bridge.last_weather = type(rig.bridge.last_weather)(**{**rig.bridge.last_weather.__dict__, "rain_day_mm": 8.0})
    await rig.bridge.scheduler.tick()
    await rig.bridge.scheduler.tick()
    assert rb_starts(rig) == [ST6]               # z3 outdoors skipped, z4 under cover runs
    assert not any(t.startswith("Morning field skipped") for t, _ in rig.notes.sent)


async def test_a_rain_delay_pauses_programs_too(tmp_path):
    rig = await program_rig(tmp_path)
    rig.request("rain_delay", Days=2)
    await rig.run_commands()
    await rig.bridge.poll(RAIN_BIRD)
    await rig.bridge.scheduler.tick()
    await rig.bridge.scheduler.tick()
    assert rb_starts(rig) == []
    assert any(t.startswith("Morning field skipped for rain") for t, _ in rig.notes.sent)


# ---------------------------------------------------------------- quick water

async def test_quick_water_runs_zones_in_a_row_even_with_programs_off(tmp_path):
    rig = make_rig()
    await rig.bridge.startup()
    rig.request("rain_delay", Days=2)          # rain never skips a run you asked for
    await rig.run_commands()
    await rig.bridge.poll(RAIN_BIRD)
    cid = rig.request("run_queue", Steps=[{"zone": "z3", "minutes": 1}, {"zone": "z4", "minutes": 1}])
    await rig.run_commands()
    assert rig.cmd(cid)["Status"] == "done"
    assert rb_starts(rig) == [ST5]
    await step(rig, 61)
    assert rb_starts(rig) == [ST5, ST6]
    await step(rig, 61)
    assert not rig.bridge.scheduler.runs and not rig.store.open_alerts()


async def test_quick_water_checks_every_zone_first(tmp_path):
    rig = make_rig()
    await rig.bridge.startup()
    cid = rig.request("run_queue", Steps=[{"zone": "z3", "minutes": 1}, {"zone": "z4", "minutes": 61}])
    await rig.run_commands()
    assert rig.cmd(cid)["Status"] == "rejected" and "1 to 60" in rig.cmd(cid)["Result"]
    assert rb_starts(rig) == []


async def test_quick_water_and_a_program_take_turns(tmp_path):
    rig = await program_rig(tmp_path, **{"Steps": [{"zone": "z3", "minutes": 1}]})
    cid = rig.request("run_queue", Steps=[{"zone": "z4", "minutes": 1}])
    await rig.run_commands()                    # quick water first: z4 starts
    await rig.bridge.scheduler.tick()           # program due now, but waits its turn
    assert rb_starts(rig) == [ST6]
    await step(rig, 61)
    assert rb_starts(rig) == [ST6, ST5]         # then the program's zone
    await step(rig, 61)
    assert not rig.store.open_alerts()


async def test_quick_water_now_pauses_a_program_then_it_carries_on(tmp_path):
    rig = await program_rig(tmp_path, **{"Steps": [{"zone": "z3", "minutes": 3}]})
    await rig.bridge.scheduler.tick()           # program waters z3
    assert rb_starts(rig) == [ST5]
    await step(rig, 60)
    cid = rig.request("run_queue", Mode="now", Steps=[{"zone": "z4", "minutes": 1}])
    await rig.run_commands()
    assert rig.cmd(cid)["Status"] == "done" and "stopped" in rig.cmd(cid)["Result"]
    assert rb_starts(rig) == [ST5, ST6]         # z3 stepped aside, z4 straight on
    assert rig.bridge.scheduler.snapshot()[0]["note"] == "paused for quick water"
    await step(rig, 61)
    await step(rig, 15)
    assert rb_starts(rig) == [ST5, ST6, ST5]    # then the program carries on with z3
    assert rig.bridge.scheduler.runs[0].steps[0].step.minutes == 2
    for _ in range(3):
        await step(rig, 61)
    assert not rig.bridge.scheduler.runs and not rig.store.open_alerts()


async def test_overlapping_ticks_start_a_zone_only_once(tmp_path):
    import asyncio
    rig = make_rig()
    await rig.bridge.startup()
    rig.bridge.scheduler.run_queue([Step("z3", 1)], "x")
    await asyncio.gather(rig.bridge.scheduler.tick(), rig.bridge.scheduler.tick())
    assert rb_starts(rig) == [ST5]


async def test_app_open_makes_the_rain_bird_checks_quick_for_a_while(tmp_path):
    rig = make_rig()
    await rig.bridge.startup()
    idle = rig.bridge._rainbird_gap()
    cid = rig.request("app_open")
    await rig.run_commands()
    assert rig.cmd(cid)["Status"] == "done"
    assert rig.bridge.rainbird_wake.is_set()
    assert rig.bridge._rainbird_gap() == 30 < idle
    await step(rig, 151)
    assert rig.bridge._rainbird_gap() == idle


async def _offline(rig):
    rig.rb.offline = True
    for _ in range(3):
        await rig.bridge.poll(RAIN_BIRD)


async def test_quick_water_waiting_for_an_offline_rain_bird_gives_up_plainly(tmp_path):
    rig = make_rig()
    await rig.bridge.startup()
    await _offline(rig)
    rig.request("run_queue", Steps=[{"zone": "z3", "minutes": 1}])
    await rig.run_commands()
    [snap] = rig.bridge.scheduler.snapshot()
    assert "offline" in snap["note"] and snap["gives_up"]
    for _ in range(40):
        await step(rig, 60)
    assert rb_starts(rig) == [] and not rig.bridge.scheduler.runs
    [a] = [a for a in rig.store.open_alerts() if a["Kind"] == "program_missed"]
    assert a["Message"].startswith("Quick water gave up") and "Nothing will start later" in a["Message"]
    rig.rb.offline = False                      # back later: nothing surprises anyone
    await step(rig, 60)
    assert rb_starts(rig) == []


async def test_a_newer_quick_water_replaces_one_still_waiting(tmp_path):
    rig = make_rig()
    await rig.bridge.startup()
    await _offline(rig)
    rig.request("run_queue", Steps=[{"zone": "z3", "minutes": 1}])
    await rig.run_commands()
    rig.request("run_queue", Steps=[{"zone": "z4", "minutes": 1}])
    await rig.run_commands()
    assert len([r for r in rig.bridge.scheduler.runs if not r.finished]) == 1
    rig.rb.offline = False
    await step(rig, 60)
    await step(rig, 60)
    assert rb_starts(rig) == [ST6]              # only the newer one waters
    assert not rig.store.open_alerts()


async def test_quick_water_now_replaces_a_running_quick_water(tmp_path):
    rig = make_rig()
    await rig.bridge.startup()
    rig.request("run_queue", Steps=[{"zone": "z3", "minutes": 5}, {"zone": "z3", "minutes": 5}])
    await rig.run_commands()
    assert rb_starts(rig) == [ST5]
    rig.request("run_queue", Mode="now", Steps=[{"zone": "z4", "minutes": 1}])
    await rig.run_commands()
    assert rb_starts(rig) == [ST5, ST6]
    for _ in range(12):
        await step(rig, 60)
    assert rb_starts(rig) == [ST5, ST6]         # the older one doesn't come back


async def test_a_zone_cut_short_by_a_restart_is_topped_up(tmp_path):
    rig = await program_rig(tmp_path, Steps=[{"zone": "z3", "minutes": 10}, {"zone": "z4", "minutes": 1}])
    await rig.bridge.scheduler.tick()
    assert rb_starts(rig) == [ST5]
    await step(rig, 3 * 60)                      # watered 3 min, seen doing it
    rig.rb.offline = True                        # Wi-Fi drops...
    for _ in range(3):
        await step(rig, 30)
    rig.rb._ends.clear()                         # ...and it's switched off at the wall
    rig.rb.offline = False
    await step(rig, 30)                          # back, idle, at about 4.5 min of 10
    assert rb_starts(rig) == [ST5, ST5]          # the missed minutes go straight back on
    assert rig.store.command_rows[-1]["Minutes"] == 7.0
    assert "cut short" in rig.store.command_rows[0]["Result"]
    for _ in range(9):
        await step(rig, 60)
    assert rb_starts(rig) == [ST5, ST5, ST6]     # then the program carries on


async def test_a_zone_that_ran_its_time_while_offline_is_not_topped_up(tmp_path):
    rig = await program_rig(tmp_path, Steps=[{"zone": "z3", "minutes": 3}, {"zone": "z4", "minutes": 1}])
    await rig.bridge.scheduler.tick()
    await step(rig, 60)
    rig.rb.offline = True
    for _ in range(8):
        await step(rig, 30)                      # its time runs out while offline
    rig.rb.offline = False
    for _ in range(3):
        await step(rig, 60)
    assert rb_starts(rig) == [ST5, ST6]


# ---------------------------------------------------------------- snooze

async def snoozed_rig(tmp_path, mode, minutes=30):
    rig = await program_rig(tmp_path, Steps=[{"zone": "z3", "minutes": 10}, {"zone": "z4", "minutes": 1}])
    await rig.bridge.scheduler.tick()
    await step(rig, 4 * 60)                      # 4 min into Z3
    cid = rig.request("snooze", Minutes=minutes, Mode=mode)
    await rig.run_commands()
    assert rig.cmd(cid)["Status"] == "done", rig.cmd(cid)["Result"]
    await step(rig, 30)
    assert not rig.bridge.runs                   # the program's zone stopped
    return rig


async def test_snooze_pauses_programs_but_quick_water_still_runs(tmp_path):
    rig = await snoozed_rig(tmp_path, "catch_up")
    for _ in range(3):
        await step(rig, 60)
    assert rb_starts(rig) == [ST5]               # nothing from the program
    rig.request("run_queue", Steps=[{"zone": "z4", "minutes": 2}])
    await rig.run_commands()
    assert rb_starts(rig) == [ST5, ST6]          # manual watering still goes
    assert rig.bridge.scheduler.snooze_snapshot()["mode"] == "catch_up"


async def test_snooze_catch_up_finishes_the_paused_zone_then_the_rest(tmp_path):
    rig = await snoozed_rig(tmp_path, "catch_up", minutes=20)
    for _ in range(21):
        await step(rig, 60)
    assert rb_starts(rig)[-1] == ST5             # back on Z3 for what was left
    assert rig.store.command_rows[-1]["Minutes"] == 6
    for _ in range(8):
        await step(rig, 60)
    assert rb_starts(rig)[-1] == ST6
    assert any("Snooze over" in a["Message"] for a in rig.store.alerts)


async def test_snooze_skip_drops_what_was_missed(tmp_path):
    rig = await snoozed_rig(tmp_path, "skip", minutes=20)
    for _ in range(30):
        await step(rig, 60)
    assert rb_starts(rig) == [ST5]
    assert not rig.bridge.scheduler.runs
    assert not [a for a in rig.store.open_alerts() if a["Kind"] == "program_missed"]


async def test_a_start_due_during_snooze_runs_afterwards_with_catch_up(tmp_path):
    rig = make_rig(programs={"enabled": True, "data_dir": str(tmp_path)})
    rig.time.base = rig.time.base.replace(second=0)
    later = rig.time.now().astimezone(FARM_TZ) + timedelta(minutes=5)
    rig.store.program_rows = [program_row(later)]
    await rig.bridge.startup()
    rig.request("snooze", Minutes=60, Mode="catch_up")
    await rig.run_commands()
    for _ in range(30):
        await step(rig, 60)
    assert rb_starts(rig) == []
    assert rig.bridge.scheduler.snooze_snapshot()["missed"] == ["Morning field"]
    for _ in range(32):
        await step(rig, 60)
    assert rb_starts(rig) == [ST5, ST6]          # ran once the snooze was over


async def test_snooze_survives_a_restart_and_can_end_early(tmp_path):
    rig = await snoozed_rig(tmp_path, "skip", minutes=120)
    again = Scheduler(rig.bridge, str(tmp_path))
    assert again.snooze and again.snooze["mode"] == "skip"
    cid = rig.request("snooze", Minutes=0)
    await rig.run_commands()
    assert "snooze ended" in rig.cmd(cid)["Result"] and rig.bridge.scheduler.snooze is None
    assert not (tmp_path / "snooze.json").exists()


async def test_finish_message_names_a_zone_that_was_stopped_early(tmp_path):
    rig = await program_rig(tmp_path, Steps=[{"zone": "z3", "minutes": 10}, {"zone": "z4", "minutes": 1}])
    await rig.bridge.scheduler.tick()
    await step(rig, 60)
    rig.request("stop", zone="z3")
    await rig.run_commands()
    for _ in range(4):
        await step(rig, 60)
    [n] = [a for a in rig.store.alerts if a["Kind"] == "program_short"]
    assert "1 of 2 zones got their full time" in n["Message"]
    assert "got 1 of 10 min (stopped" in n["Message"], n["Message"]


async def test_a_full_run_says_so(tmp_path):
    rig = await program_rig(tmp_path, **{"Notify finish": True})
    await rig.bridge.scheduler.tick()
    for _ in range(3):
        await step(rig, 61)
    assert [a["Message"] for a in rig.store.alerts if a["Kind"] == "program_finished"] == \
        ["Morning field finished: All 2 zones got their full time, 2 min in all."]
