"""The safety rules (BRIEF.md section 7) as plain functions with no I/O.

Every check gets everything it needs as arguments and returns a Decision, so each
rule can be tested on its own and the command loop can't skip one by accident.
Requests that break a rule are refused outright, never trimmed to fit: a
120-minute request on a 60-minute zone is a mistake worth hearing about.
"""

from __future__ import annotations

import math
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta

from bridge.models import RAIN_BIRD, ValveRef, Zone

# How far in the future a request may be stamped before we distrust the clocks.
FUTURE_TOLERANCE = timedelta(seconds=60)
# Rain Bird ESP-ME3 rain delay range.
MAX_RAIN_DELAY_DAYS = 14


@dataclass(frozen=True)
class Decision:
    ok: bool
    status: str = ""   # command Status to record when refused: 'rejected' or 'expired'
    reason: str = ""


ACCEPT = Decision(True)


def _reject(reason: str) -> Decision:
    return Decision(False, "rejected", reason)


def check_age(requested_at: datetime | None, now: datetime, expiry_seconds: float) -> Decision:
    """Rule 6: never act on a request that sat in a queue."""
    if requested_at is None:
        return _reject("the request has no time on it")
    if requested_at - now > FUTURE_TOLERANCE:
        return _reject("the request is dated in the future; check the shed PC's clock")
    age = (now - requested_at).total_seconds()
    if age > expiry_seconds:
        return Decision(False, "expired", f"waited {age:.0f} s, over the {expiry_seconds:.0f} s limit, so it wasn't run late")
    return ACCEPT


def conflict(valve: ValveRef, watering: Iterable[ValveRef], rainbird_at_once: int = 1) -> ValveRef | None:
    """Rule 7: what already running would clash with starting `valve`.

    Rain Bird runs `rainbird_at_once` stations at a time (1 unless deliberately raised in
    config.toml). A LinkTap device runs one outlet at a time; separate LinkTap devices are
    independent. Starting an outlet that is already running counts as a clash too, rather
    than silently restarting its timer.
    """
    others = [w for w in watering if w.controller == valve.controller]
    if valve in others:
        return valve
    if valve.controller == RAIN_BIRD:
        return others[0] if len(others) >= rainbird_at_once else None
    return next((o for o in others if o.device_id == valve.device_id), None)


def check_start(*, zone: Zone | None, minutes: float | None, requested_at: datetime | None,
                now: datetime, expiry_seconds: float, farm_max_minutes: float,
                controller_online: bool, watering: Iterable[ValveRef],
                rainbird_at_once: int = 1) -> Decision:
    age = check_age(requested_at, now, expiry_seconds)
    if not age.ok:
        return age
    if zone is None:
        return _reject("that zone doesn't exist")
    if zone.valve is None:
        return _reject(f"{zone.name} isn't linked to a controller outlet")
    if zone.max_minutes is None:
        return _reject(f"{zone.name} has no Max minutes set")
    if minutes is None or math.isnan(minutes) or minutes <= 0:
        return _reject("the run time must be more than 0 minutes")
    # Rule 1: hard cap per zone, and the farm-wide cap on top.
    cap = min(zone.max_minutes, farm_max_minutes)
    if minutes > cap:
        return _reject(f"{minutes:g} min is over the {cap:g} min limit for {zone.name}")
    # Rule 5: don't send blind commands to a device we can't hear.
    if not controller_online:
        return _reject(f"the {zone.valve.controller} controller is offline")
    clash = conflict(zone.valve, watering, rainbird_at_once)
    if clash is not None:
        return _reject(f"{clash} is already running; stop it first")
    return ACCEPT


def check_stop(zone: Zone | None) -> Decision:
    """Stops are never expired or refused for being offline: stopping is always the safe
    direction, so a stop is always attempted."""
    if zone is None:
        return _reject("that zone doesn't exist")
    if zone.valve is None:
        return _reject(f"{zone.name} isn't linked to a controller outlet")
    return ACCEPT


def check_rain_delay(*, days: float | None, requested_at: datetime | None, now: datetime,
                     expiry_seconds: float, controller_online: bool) -> Decision:
    age = check_age(requested_at, now, expiry_seconds)
    if not age.ok:
        return age
    if days is None or math.isnan(days) or days < 0 or days > MAX_RAIN_DELAY_DAYS or days != int(days):
        return _reject(f"a rain delay must be a whole number of days from 0 to {MAX_RAIN_DELAY_DAYS}")
    if not controller_online:
        return _reject("the Rain Bird controller is offline")
    return ACCEPT
