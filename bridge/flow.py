"""What the EsyBox saw during each run: flow, pressure, litres, and whether the flow stopped or changed.

Watch-only. Home Assistant reads the EsyBox through DAB's cloud and only gets fresh figures every
5 to 6 minutes, so a 20-minute run has about three flow readings. The pump's plug is read every
30 s, and at a steady pressure its watts move with the flow, so the plug is what notices a flow
that stopped or changed part-way; the EsyBox says how many litres a minute it was.

One row per finished run goes in irrigation_run_water (supabase/run_water.sql). It has its own table
so trouble here can never lose the run's own record in irrigation_events. It never changes a zone's
flow figure, mm, or run time, and never raises an alert: the app shows the report.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from statistics import mean, median
from typing import TYPE_CHECKING, Protocol

from bridge.timeutil import iso

if TYPE_CHECKING:
    from bridge.core import Run

log = logging.getLogger("bridge.flow")

SETTLE_MIN = 2.0          # pipes fill and heads come up first; readings before this aren't the steady flow
STOP_READS = 2            # "pump not running" readings in a row before it counts as stopped
END_SLACK_MIN = 1.0       # the pump stopping this close to the end is just the run finishing
WATTS_BASE_READS = 3      # readings that set the run's normal pump power
WATTS_CHANGE = 0.10       # power this far off it (about 20% flow on this pump) ...
WATTS_CHANGE_READS = 4    # ... for this many readings in a row (2 min) = the flow changed
FLOW_CHANGE = 0.15        # flow this far from the run's first reading, or from usual, is worth a look
FLOW_CHANGE_LPM = 3.0     # ... and at least this much, so small drip zones don't trip on rounding
USUAL_RUNS = 3            # earlier runs needed before "usual" means anything
SAME_BAR = 0.3            # only compared with runs at about the same pressure (fertigating runs higher)


@dataclass(frozen=True)
class FlowReading:
    at: datetime          # when Home Assistant got it
    lpm: float
    bar: float | None = None


class FlowReader(Protocol):
    async def read(self) -> FlowReading | None: ...


@dataclass
class Trace:
    """Readings gathered while one run is going."""

    power: list[tuple[float, float]] = field(default_factory=list)          # (minutes in, watts)
    flow: list[tuple[float, float, float | None]] = field(default_factory=list)   # (minutes in, L/min, bar)
    shared: list[tuple[float, float]] = field(default_factory=list)   # spells another valve was open too
    last_at: datetime | None = None

    def alone(self, m: float) -> bool:
        """False while (or just after) another valve took water too: the figures aren't this zone's."""
        return not any(a - 0.5 <= m <= b + 1 for a, b in self.shared)


def _off(value: float, base: float) -> bool:
    return abs(value - base) >= max(FLOW_CHANGE * base, FLOW_CHANGE_LPM)


def usual(rows: list[dict], bar: float | None, lpm: float) -> float | None:
    """The zone's typical flow over its earlier runs at about this pressure. A burst or an extra
    valve drags the pressure down, so a run with more flow at less pressure is compared with them all."""
    rows = [r for r in rows if r.get("Flow L/min")]
    bars = [float(r["Pressure bar"]) for r in rows if r.get("Pressure bar") is not None]
    if bar is not None and bars and bar < median(bars) - SAME_BAR and lpm > median(float(r["Flow L/min"]) for r in rows):
        bar = None
    same = [float(r["Flow L/min"]) for r in rows
            if bar is None or r.get("Pressure bar") is None or abs(float(r["Pressure bar"]) - bar) <= SAME_BAR]
    return round(median(same), 1) if len(same) >= USUAL_RUNS else None


def summarise(trace: Trace, minutes: float, running_watts: float, earlier: list[dict] = (),
              stop_asked: float | None = None) -> dict:
    """The report for one run. `minutes` is how long it ran; readings after that are ignored.
    `stop_asked` is how far in someone asked it to stop: the flow ending after that is expected."""
    power = [p for p in trace.power if p[0] <= minutes]
    on = [p for p in power if p[1] >= running_watts]
    steady = [f for f in trace.flow if SETTLE_MIN <= f[0] <= minutes and f[1] > 0 and trace.alone(f[0])]
    lpm = round(mean(f[1] for f in steady), 1) if steady else None
    bars = [f[2] for f in steady if f[2] is not None]
    bar = round(mean(bars), 1) if bars else None
    pump_min = round(_running_minutes(power, minutes, running_watts), 1) if power else None
    norm = usual(list(earlier), bar, lpm) if lpm else None

    checks: list[dict] = []
    until = minutes if stop_asked is None else min(minutes, stop_asked)
    if power and not on:
        if sum(1 for m, _ in power if m <= until) > STOP_READS:
            checks.append({"kind": "no_pump", "text": "The pump never ran"})
    else:
        stops = _stops(power, until, running_watts)
        if len(stops) > 1 and pump_min < until / 2:
            # Pressure leaking away with nowhere for water to go: the zone's valve probably isn't open.
            stops = [{"kind": "no_flow", "at": stops[0]["at"], "text":
                      f"Hardly any water: the pump only ran {pump_min:.0f} of {minutes:.0f} min. Check the zone's valve is opening"}]
        checks += stops
        if (c := _change([p for p in on if trace.alone(p[0])], steady)) is not None:
            checks.append(c)
        if lpm and norm and _off(lpm, norm):
            low = lpm < norm
            checks.append({"kind": "low" if low else "high", "text":
                           f"{'Lower' if low else 'Higher'} than usual: {lpm:g} L/min, usually about {norm:g}"})
    return {
        "Flow L/min": lpm, "Pressure bar": bar, "Usual L/min": norm,
        "Litres": round(lpm * pump_min) if lpm and pump_min is not None else None,
        "Pump minutes": pump_min, "Checks": checks,
        "Readings": {"flow": [[round(m, 1), f, b] for m, f, b in trace.flow if m <= minutes],
                     "watts": [[round(m, 1), round(w)] for m, w in power]},
    }


def _running_minutes(power: list[tuple[float, float]], minutes: float, running_watts: float) -> float:
    """How long the pump ran: each reading speaks for the time since the one before it."""
    total = before = 0.0
    for m, w in power:
        if w >= running_watts:
            total += m - before
        before = m
    if power[-1][1] >= running_watts:
        total += minutes - before
    return total


def _stops(power: list[tuple[float, float]], minutes: float, running_watts: float) -> list[dict]:
    """Times the pump stopped after it had been running, well before the run's end."""
    out, started, gap = [], False, []
    for m, w in [*(p for p in power if p[0] < minutes), (minutes, None)]:
        if w is not None and w < running_watts:
            if started:
                gap.append(m)
            continue
        if len(gap) >= STOP_READS and gap[0] < minutes - END_SLACK_MIN:
            back = "" if w is None else f", and started again at {m:.0f} min"
            out.append({"kind": "stopped", "at": round(gap[0], 1),
                        "text": f"Flow stopped {gap[0]:.0f} min in{back}"})
        gap, started = [], True
    return out


def _change(on: list[tuple[float, float]], steady: list[tuple[float, float, float | None]]) -> dict | None:
    """The first lasting change in flow part-way through, by the EsyBox's readings or the pump's power."""
    first = steady[0] if steady else None
    by_flow = next((f for f in steady[1:] if _off(f[1], first[1])), None)
    settled = [p for p in on if p[0] >= SETTLE_MIN]
    by_power, up = None, False
    if len(settled) > WATTS_BASE_READS:
        base = median(w for _, w in settled[:WATTS_BASE_READS])
        streak: list[float] = []
        for m, w in settled[WATTS_BASE_READS:]:
            if abs(w - base) < WATTS_CHANGE * base:
                streak = []
                continue
            if streak and (w > base) != up:
                streak = []
            up = w > base
            streak.append(m)
            if len(streak) == WATTS_CHANGE_READS:
                by_power = streak[0]
                break
    if by_flow is None and by_power is None:
        return None
    at = min(x for x in (by_flow[0] if by_flow else None, by_power) if x is not None)
    if by_flow:
        text = f"Flow {'rose' if by_flow[1] > first[1] else 'dropped'} from {first[1]:g} to {by_flow[1]:g} L/min about {at:.0f} min in"
    else:
        text = f"The pump started working {'harder' if up else 'less'} about {at:.0f} min in, so the flow probably {'rose' if up else 'dropped'}"
    return {"kind": "changed", "at": round(at, 1), "text": text}


class FlowWatch:
    def __init__(self, reader: FlowReader, running_watts: float):
        self.reader = reader
        self.running_watts = running_watts
        self.traces: dict[tuple, Trace] = {}
        self._failing = False

    @staticmethod
    def _key(run: Run) -> tuple:
        return (run.valve, run.started_at)

    async def tick(self, runs: list[Run], watts: float, now: datetime, others: int = 0) -> None:
        """Called after each good plug reading, with the runs the pump is feeding. `others` is how
        many more valves are open (the Nursery's LinkTap is on the same pump)."""
        going = [r for r in runs if r.confirmed and r.known_start]
        keep = {self._key(r) for r in going}
        for key in [k for k in self.traces if k not in keep and now - k[1] > timedelta(hours=6)]:
            del self.traces[key]
        if not going:
            return
        for run in going:
            t, m = self.traces.setdefault(self._key(run), Trace()), (now - run.started_at).total_seconds() / 60
            if others or len(going) > 1:
                if t.shared and t.shared[-1][1] == (t.power[-1][0] if t.power else None):
                    t.shared[-1] = (t.shared[-1][0], m)     # still the same spell
                else:
                    t.shared.append((m, m))
            t.power.append((m, watts))
        try:
            r = await self.reader.read()
        except Exception as e:
            if not self._failing:
                log.warning("EsyBox reading failed (watering isn't affected): %s", e)
            self._failing = True
            return
        self._failing = False
        if r is None:
            return
        for run in going:
            t = self.traces[self._key(run)]
            if r.at < run.started_at or (t.last_at and r.at <= t.last_at):
                continue        # left over from before this run, or already noted
            t.last_at = r.at
            t.flow.append(((r.at - run.started_at).total_seconds() / 60, r.lpm, r.bar))

    async def finish(self, store, run: Run, minutes: float, how: str, now: datetime) -> dict | None:
        """The run is over: work out its report and save it. None when nothing was read."""
        trace = self.traces.pop(self._key(run), None)
        if trace is None or run.zone is None:
            return None
        try:
            earlier = await store.recent_run_water(run.zone.id)
        except Exception as e:
            log.warning("couldn't load earlier runs to compare with: %s", e)
            earlier = []
        row = {
            "Zone": run.zone.id, "Started at": iso(run.started_at), "Finished at": iso(now),
            "Program run": run.program_run, "Requested by": run.requested_by,
            "Minutes": round(minutes, 1), "Asked minutes": run.minutes, "Ended": how,
            **summarise(trace, minutes, self.running_watts, earlier,
                        (run.stop_asked_at - run.started_at).total_seconds() / 60 if run.stop_asked_at else None),
        }
        try:
            await store.insert_run_water(row)
        except Exception as e:
            log.error("couldn't save the water report for %s: %s", run.label, e)
        return row
