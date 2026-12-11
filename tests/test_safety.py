from datetime import datetime, timedelta, timezone

import pytest

from bridge import safety
from bridge.models import LINKTAP, RAIN_BIRD, ValveRef, Zone

NOW = datetime(2026, 11, 1, 6, 0, tzinfo=timezone.utc)
Z3 = Zone(id="z3", name="Z3 — Plot C", controller=RAIN_BIRD, station=5, max_minutes=60)
ST5, ST6 = ValveRef(RAIN_BIRD, None, 5), ValveRef(RAIN_BIRD, None, 6)
TAP_A, TAP_B = ValveRef(LINKTAP, "A", None), ValveRef(LINKTAP, "B", None)


def start(**over):
    args = dict(zone=Z3, minutes=20, requested_at=NOW, now=NOW, expiry_seconds=120,
                farm_max_minutes=120, controller_online=True, watering=[])
    args.update(over)
    return safety.check_start(**args)


def test_a_normal_request_is_accepted():
    assert start().ok


@pytest.mark.parametrize("age,status", [(119, ""), (121, "expired")])
def test_requests_expire(age, status):
    assert start(requested_at=NOW - timedelta(seconds=age)).status == status


def test_request_from_the_future_is_rejected():
    d = start(requested_at=NOW + timedelta(minutes=5))
    assert d.status == "rejected" and "clock" in d.reason


@pytest.mark.parametrize("minutes", [0, -5, float("nan"), None])
def test_run_time_must_be_positive(minutes):
    assert start(minutes=minutes).status == "rejected"


def test_zone_cap_rejects_rather_than_trims():
    d = start(minutes=61)
    assert d.status == "rejected" and "60" in d.reason
    assert start(minutes=60).ok


def test_farm_wide_cap_applies_even_if_zone_allows_more():
    long_zone = Zone(id="z", name="Z", controller=RAIN_BIRD, station=5, max_minutes=200)
    d = start(zone=long_zone, minutes=150)
    assert d.status == "rejected" and "120" in d.reason


def test_infinite_minutes_rejected():
    assert start(minutes=float("inf")).status == "rejected"


@pytest.mark.parametrize("zone,why", [
    (None, "doesn't exist"),
    (Zone(id="z", name="Z9"), "isn't linked"),
    (Zone(id="z", name="Z", controller=RAIN_BIRD, station=7), "Max minutes"),
])
def test_zone_must_be_known_linked_and_capped(zone, why):
    d = start(zone=zone)
    assert d.status == "rejected" and why in d.reason


def test_offline_controller_rejected():
    d = start(controller_online=False)
    assert d.status == "rejected" and "offline" in d.reason


def test_rain_bird_runs_one_station_at_a_time():
    assert start(watering=[ST6]).status == "rejected"
    assert start(watering=[ST5]).status == "rejected"   # already running: no silent restart
    assert start(watering=[TAP_A]).ok                   # a LinkTap run doesn't block the Rain Bird


def test_linktap_devices_are_independent():
    assert safety.conflict(TAP_A, [TAP_B]) is None
    assert safety.conflict(TAP_A, [TAP_A]) == TAP_A
    multi_1, multi_2 = ValveRef(LINKTAP, "Q1", 1), ValveRef(LINKTAP, "Q1", 2)
    assert safety.conflict(multi_1, [multi_2]) == multi_2   # one outlet at a time per device


def test_stop_is_never_expired_or_blocked():
    assert safety.check_stop(Z3).ok
    assert safety.check_stop(None).status == "rejected"


@pytest.mark.parametrize("days,ok", [(0, True), (3, True), (14, True), (15, False), (-1, False), (1.5, False), (None, False)])
def test_rain_delay_range(days, ok):
    d = safety.check_rain_delay(days=days, requested_at=NOW, now=NOW, expiry_seconds=120, controller_online=True)
    assert d.ok is ok


def test_rain_bird_stations_at_once_setting():
    ST7 = ValveRef(RAIN_BIRD, None, 7)
    assert safety.conflict(ST6, [ST5]) == ST5                          # default: one at a time
    assert safety.conflict(ST6, [ST5], rainbird_at_once=2) is None      # two allowed
    assert safety.conflict(ST7, [ST5, ST6], rainbird_at_once=2) is not None   # never a third
    assert safety.conflict(ST5, [ST5], rainbird_at_once=2) == ST5       # same station: still refused
    assert start(watering=[ST6], rainbird_at_once=2).ok
