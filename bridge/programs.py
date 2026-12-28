"""Watering programs: the bridge runs them from its own clock.

A program is a list of zones with minutes each, started on chosen days at chosen times
(farm time). The bridge keeps a copy of every program on the shed PC, so programs still
run when the internet is down, and remembers which starts it has already done, so a
restart never waters twice.

Each zone goes through the bridge's normal start path (a command row when the database
can be reached, a local one when it can't), so every safety rule applies. Zones run one
after another. A zone that can't start (device offline, another zone still running) is
retried until the program's catch-up window runs out; then the phone hears which zones
were missed.
"""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import TYPE_CHECKING

from bridge import safety
from bridge.timeutil import FARM_TZ, iso

if TYPE_CHECKING:
    from bridge.core import Bridge

log = logging.getLogger("bridge.programs")

DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
REFRESH = timedelta(minutes=1)
RETRY_EVERY = timedelta(minutes=2)    # between attempts at a zone that couldn't start
SNOOZE = "snooze"                     # paused_for value while programs are snoozed
MAX_SNOOZE_HOURS = 24
QUICK_RETRY_MINUTES = 30    # quick water waits up to this long for a program or run ahead of it
AFTER_WAIT_MINUTES = 240    # "water after it finishes": waits this long for the run ahead (Rain Bird programs run long)
HEAT_READING_MAX_AGE = timedelta(minutes=30)   # heat-only programs trust a temperature this old
KEEP_DONE = timedelta(days=3)        # how long a finished start is remembered


@dataclass(frozen=True)
class Step:
    zone: str
    minutes: float


@dataclass(frozen=True)
class Program:
    id: str
    name: str
    enabled: bool = False
    days: frozenset[int] = frozenset()      # 0 = Monday
    every_days: int | None = None
    anchor: date | None = None
    times: tuple[time, ...] = ()
    steps: tuple[Step, ...] = ()
    rain_skip_mm: float | None = None
    retry_minutes: int = 60
    notify_finish: bool = False
    min_temp_c: float | None = None   # heat-only: water only if it's at least this hot at start time
    rain_checks: bool = True     # False for "quick water": you asked for it, so rain doesn't skip it

    @classmethod
    def from_row(cls, r: dict) -> Program:
        times = []
        for t in r.get("Start times") or []:
            try:
                times.append(time.fromisoformat(str(t)[:5]))
            except ValueError:
                log.warning("program %s: ignoring start time %r", r.get("Name"), t)
        steps = []
        for s in r.get("Steps") or []:
            try:
                if s.get("zone") and float(s.get("minutes")) > 0:
                    steps.append(Step(str(s["zone"]), float(s["minutes"])))
            except (TypeError, ValueError, AttributeError):
                log.warning("program %s: ignoring step %r", r.get("Name"), s)
        anchor = r.get("Anchor date")
        return cls(
            id=str(r["id"]), name=r.get("Name") or "Program",
            enabled=bool(r.get("Enabled")),
            days=frozenset(DAYS.index(d) for d in (r.get("Days") or []) if d in DAYS),
            every_days=r.get("Every days") or None,
            anchor=date.fromisoformat(anchor) if anchor else None,
            times=tuple(sorted(times)), steps=tuple(steps),
            rain_skip_mm=r.get("Rain skip mm"),
            retry_minutes=int(r.get("Retry minutes") if r.get("Retry minutes") is not None else 60),
            notify_finish=bool(r.get("Notify finish")),
            min_temp_c=float(r["Min temp C"]) if r.get("Min temp C") is not None else None,
        )

    def runs_on(self, d: date) -> bool:
        if self.every_days:
            return self.anchor is not None and (d - self.anchor).days % self.every_days == 0
        return d.weekday() in self.days

    @property
    def total_minutes(self) -> float:
        return sum(s.minutes for s in self.steps)


def due_starts(programs: list[Program], now: datetime, done: set[str]) -> list[tuple[Program, str, datetime]]:
    """Starts that should be under way now and haven't been begun: (program, key, start time).

    A start is due from its time until its catch-up window closes (total run time plus the
    retry minutes), so a bridge that was down at 9:00 but back at 9:20 still waters.
    """
    local = now.astimezone(FARM_TZ)
    out = []
    for p in programs:
        if not (p.enabled and p.steps and p.times):
            continue
        window = timedelta(minutes=p.total_minutes + p.retry_minutes)
        for d in (local.date() - timedelta(days=1), local.date()):   # yesterday: windows past midnight
            if not p.runs_on(d):
                continue
            for t in p.times:
                start = datetime.combine(d, t, FARM_TZ)
                key = f"{p.id}@{d.isoformat()}T{t:%H:%M}"
                if key not in done and start <= local < start + window:
                    out.append((p, key, start))
    return sorted(out, key=lambda x: x[2])


def water_words(rows: list[dict], zones_ran: int, name) -> str:
    """The water report's part of a finish message: litres, and any zone worth checking."""
    litres = sum(r["Litres"] for r in rows if r.get("Litres"))
    unread = zones_ran - len({r["Zone"] for r in rows if r.get("Litres")})
    out = f" About {litres:,.0f} L pumped{f' ({unread} zone(s) not measured)' if unread > 0 else ''}." if litres else ""
    checks = [f"{name(r['Zone'])}: {c['text']}" for r in rows for c in r["Checks"]]
    return out + (f" Check {'; '.join(checks)}." if checks else "")


@dataclass
class StepState:
    step: Step
    status: str = "waiting"            # waiting | running | done | skipped | missed
    command_id: str | None = None
    attempts: int = 0
    next_try: datetime | None = None
    note: str = ""
    asked: float = 0                   # minutes the program asked for (step.minutes shrinks on a top-up)
    ran: float | None = None           # minutes it really ran, added up over top-ups; None: not known
    how: str = ""                      # how its last run ended ("finished", "stopped by app", ...)


@dataclass
class ProgramRun:
    program: Program
    key: str
    started: datetime
    deadline: datetime
    steps: list[StepState] = field(default_factory=list)
    cancelled: bool = False
    paused_for: str | None = None      # key of the quick water it stepped aside for

    @property
    def current(self) -> StepState | None:
        return next((s for s in self.steps if s.status in ("waiting", "running")), None)

    @property
    def finished(self) -> bool:
        return self.current is None


class Scheduler:
    def __init__(self, bridge: Bridge, data_dir: str, auto: bool = True):
        self.bridge = bridge
        self.auto = auto                    # False: programs never start on their own (config off)
        self.dir = Path(data_dir)
        self.programs: list[Program] = []
        self._loaded: datetime | None = None
        self.runs: list[ProgramRun] = []
        self.done: dict[str, str] = {}     # key -> when it was begun (ISO), saved to disk
        # The timed tick and a tick straight after an app request must never overlap, or
        # both see the same zone waiting and start it twice.
        self._lock = asyncio.Lock()
        # Snooze (say while fertigating): no programs start or carry on until it ends;
        # quick waters and manual starts still work. Kept on disk so a restart keeps it.
        # {"until": iso, "mode": "catch_up"|"skip", "by": str, "missed": [{program, name, at}]}
        self.snooze: dict | None = None
        self._load_state()
        self._load_snooze()

    # ------------------------------------------------------------------ files on the shed PC

    @property
    def _cache(self) -> Path:
        return self.dir / "programs.json"

    @property
    def _state(self) -> Path:
        return self.dir / "program_state.json"

    def _write(self, path: Path, data) -> None:
        try:
            self.dir.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps(data, indent=1, default=str), encoding="utf-8")
            tmp.replace(path)
        except OSError as e:
            log.error("couldn't save %s: %s", path.name, e)

    def _load_state(self) -> None:
        try:
            self.done = json.loads(self._state.read_text(encoding="utf-8"))
        except FileNotFoundError:
            self.done = {}
        except (OSError, ValueError) as e:
            log.error("couldn't read %s (%s); starting with no memory of earlier starts", self._state, e)
            self.done = {}

    @property
    def _snooze_file(self) -> Path:
        return self.dir / "snooze.json"

    def _load_snooze(self) -> None:
        try:
            self.snooze = json.loads(self._snooze_file.read_text(encoding="utf-8"))
        except FileNotFoundError:
            self.snooze = None
        except (OSError, ValueError) as e:
            log.error("couldn't read %s (%s); no snooze", self._snooze_file, e)
            self.snooze = None

    def _save_snooze(self) -> None:
        if self.snooze:
            self._write(self._snooze_file, self.snooze)
        else:
            try:
                self._snooze_file.unlink(missing_ok=True)
            except OSError as e:
                log.error("couldn't remove %s: %s", self._snooze_file, e)

    def start_snooze(self, until: datetime, mode: str, by: str) -> list:
        """Snooze programs until `until`. Programs part-way through step aside with the
        minutes left on their zone. Returns the valves to stop. Asking again while snoozed
        changes the end time and the choice, and keeps the list of what was missed."""
        b, now, out = self.bridge, self.bridge.now(), []
        missed = (self.snooze or {}).get("missed", [])
        self.snooze = {"until": iso(until), "mode": mode, "by": by, "missed": missed}
        self._save_snooze()
        for run in self.runs:
            if run.cancelled or run.program.id.startswith("quick-") or run.paused_for == SNOOZE:
                continue
            s = run.current
            if s is None:
                continue
            run.paused_for = SNOOZE
            if s.status == "running":
                z = b.zones.get(s.step.zone)
                r = b.runs.get(z.valve) if z and z.valve else None
                done = (now - r.started_at).total_seconds() / 60 if r else 0
                left = max(1, round(s.step.minutes - done))
                s.step, s.status, s.command_id = Step(s.step.zone, left), "waiting", None
                if z and z.valve:
                    out.append(z.valve)
            s.note, s.next_try = "snoozed", None
            log.info("program %s snoozed", run.program.name)
        log.info("programs snoozed until %s (%s afterwards)", until, mode)
        return out

    async def end_snooze(self) -> str:
        """Snooze over (its time is up, or ended early from the app). Returns a summary."""
        if not self.snooze:
            return "nothing was snoozed"
        b, now = self.bridge, self.bridge.now()
        mode, missed = self.snooze.get("mode"), self.snooze.get("missed", [])
        self.snooze = None
        self._save_snooze()
        paused = [r for r in self.runs if r.paused_for == SNOOZE and not r.cancelled]
        # Each program once, even if a start came round several times while snoozed.
        names: dict[str, str] = {}
        for m in missed:
            names[m["program"]] = m["name"]
        names.update({r.program.id: r.program.name for r in paused})
        if mode == "catch_up":
            for r in paused:
                r.paused_for = None
                left = sum(s.step.minutes for s in r.steps if s.status == "waiting")
                r.deadline = now + timedelta(minutes=left + r.program.retry_minutes)
                if r.current:
                    r.current.note = ""
            for pid in names:
                if any(r.program.id == pid for r in self.runs):
                    continue
                p = next((p for p in self.programs if p.id == pid and p.enabled and p.steps), None)
                if p:
                    self._begin(p, f"{p.id}@catchup-{now:%Y%m%dT%H%M%S}", now, remember=False)
            what = f"catching up {', '.join(names.values())}" if names else "nothing was missed"
        else:
            for r in paused:
                r.cancelled = True
                for st in r.steps:
                    if st.status == "waiting":
                        st.status, st.note = "skipped", "snoozed"
            what = f"skipped {', '.join(names.values())}" if names else "nothing was missed"
        log.info("snooze over: %s", what)
        await b.alerts.notice("snooze_over", "Snooze over", f"Programs are back on; {what}.", device="programs")
        return what

    def _remember(self, key: str) -> None:
        now = self.bridge.now()
        self.done[key] = iso(now)
        cutoff = now - KEEP_DONE
        self.done = {k: v for k, v in self.done.items() if datetime.fromisoformat(v) >= cutoff}
        self._write(self._state, self.done)

    async def refresh(self, force: bool = False) -> None:
        now = self.bridge.now()
        if not force and self._loaded and now - self._loaded < REFRESH:
            return
        self._loaded = now
        try:
            rows = await self.bridge.store.programs()
        except Exception as e:
            if not self.programs:
                try:
                    rows = json.loads(self._cache.read_text(encoding="utf-8"))
                    log.warning("database unreachable (%s); using the programs saved on this PC", e)
                except (OSError, ValueError):
                    log.error("database unreachable (%s) and no saved programs on this PC", e)
                    return
            else:
                log.warning("database unreachable (%s); keeping the programs already loaded", e)
                return
        else:
            self._write(self._cache, rows)
        self.programs = [Program.from_row(r) for r in rows]

    # ------------------------------------------------------------------ the loop

    async def tick(self) -> None:
        async with self._lock:
            await self._tick()

    async def _tick(self) -> None:
        await self.refresh()
        now = self.bridge.now()
        if self.snooze and now >= datetime.fromisoformat(self.snooze["until"]):
            await self.end_snooze()
        for p, key, start in (due_starts(self.programs, now, set(self.done)) if self.auto else []):
            if self.snooze:
                self._remember(key)
                self.snooze["missed"].append({"program": p.id, "name": p.name, "at": iso(start)})
                self._save_snooze()
                log.info("program %s due but snoozed", p.name)
                continue
            self._begin(p, key, start)
        for run in list(self.runs):
            await self._advance(run)
            if run.finished:
                self.runs.remove(run)
                await self._wrap_up(run)

    def run_now(self, program_id: str) -> str | None:
        """'Run now' from the app. Returns why not, or None when it has begun."""
        p = next((p for p in self.programs if p.id == program_id), None)
        if p is None:
            return "that program doesn't exist"
        if not p.steps:
            return f"{p.name} has no zones"
        if any(r.program.id == p.id for r in self.runs):
            return f"{p.name} is already running"
        now = self.bridge.now()
        self._begin(p, f"{p.id}@manual-{now:%Y%m%dT%H%M%S}", now, remember=False)
        return None

    def run_queue(self, steps: list[Step], ref: str, mode: str = "") -> tuple[str, list]:
        """'Quick water': zones one after another, asked for in the app.

        It runs like a program (so it and programs take turns instead of clashing), but
        rain never skips it and nothing is saved, so a restart doesn't pick it up again.
        mode "after": wait (up to AFTER_WAIT_MINUTES) for whatever is watering to finish.
        mode "now": programs in the way step aside and carry on afterwards, with what was
        left of the zone they were on. Returns its id and the valves to stop for "now".
        """
        now = self.bridge.now()
        p = Program(id=f"quick-{ref}", name="Quick water", enabled=True, steps=tuple(steps),
                    retry_minutes=AFTER_WAIT_MINUTES if mode == "after" else QUICK_RETRY_MINUTES,
                    rain_checks=False)
        key = f"{p.id}@{now:%Y%m%dT%H%M%S}"
        if mode != "after":
            self._replace_quick(p, mode)
        paused = self._pause_for(key, p) if mode == "now" else []
        self._begin(p, key, now, remember=False)
        return p.id, paused

    def _replace_quick(self, quick: Program, mode: str) -> None:
        """A newer quick water replaces older ones rather than queuing behind them, so a
        quick water left waiting (say for an offline Rain Bird) can't start later out of
        the blue. One still waiting for its turn is dropped; with "now", one watering a
        zone in the way is dropped too (that zone is then stopped like any other in the way)."""
        b = self.bridge
        valves = [z.valve for s in quick.steps if (z := b.zones.get(s.zone)) and z.valve]
        for run in self.runs:
            s = run.current
            if run.cancelled or s is None or not run.program.id.startswith("quick-"):
                continue
            z = b.zones.get(s.step.zone)
            in_way = bool(z and z.valve and any(
                safety.conflict(v, [z.valve], b.cfg.rainbird.stations_at_once) is not None for v in valves))
            if s.status == "waiting" or (mode == "now" and in_way):
                run.cancelled = True
                for st in run.steps:
                    if st.status == "waiting":
                        st.status, st.note = "skipped", "replaced by a newer quick water"
                log.info("an earlier quick water (%s) is replaced by a newer one", run.key)

    def _pause_for(self, key: str, quick: Program) -> list:
        """Programs watering a zone the quick water would clash with step aside: the zone
        goes back to waiting with its minutes left, and the program waits for `key`."""
        b, now, out = self.bridge, self.bridge.now(), []
        valves = [z.valve for s in quick.steps if (z := b.zones.get(s.zone)) and z.valve]
        for run in self.runs:
            if run.cancelled:
                continue
            s = run.current
            z = b.zones.get(s.step.zone) if s else None
            if not (s and z and z.valve) or not any(
                    safety.conflict(v, [z.valve], b.cfg.rainbird.stations_at_once) is not None for v in valves):
                continue
            if s.status == "waiting":           # between zones: it just waits its turn
                run.paused_for = key
                run.deadline += timedelta(minutes=quick.total_minutes + QUICK_RETRY_MINUTES)
                continue
            r = b.runs.get(z.valve)
            done = (now - r.started_at).total_seconds() / 60 if r else 0
            left = max(1, round(s.step.minutes - done))
            s.step, s.status, s.command_id = Step(s.step.zone, left), "waiting", None
            s.note, s.next_try = "paused for quick water", None
            run.paused_for = key
            run.deadline += timedelta(minutes=quick.total_minutes + QUICK_RETRY_MINUTES)
            out.append(z.valve)
            log.info("program %s pauses at %s (%g min left) for quick water", run.program.name, z.name, left)
        return out

    def cancel(self, program_id: str | None = None) -> list[str]:
        """Stop working through the zones still to come (Stop all, or Stop program)."""
        names = []
        for run in self.runs:
            if program_id is None or run.program.id == program_id:
                run.cancelled = True
                for s in run.steps:
                    if s.status == "waiting":
                        s.status, s.note = "skipped", "program stopped"
                names.append(run.program.name)
        return names

    def _begin(self, p: Program, key: str, start: datetime, remember: bool = True) -> None:
        now = self.bridge.now()
        run = ProgramRun(p, key, now, deadline=start + timedelta(minutes=p.total_minutes + p.retry_minutes),
                         steps=[StepState(s, asked=s.minutes) for s in p.steps])
        if remember:
            self._remember(key)
        cool = self._heat_reason(p)
        reason = self._rain_reason(p) if p.rain_checks else None
        if cool:
            # Heat-only program and it isn't hot enough: nothing waters this time. No phone
            # alert, so a cooling program with many starts a day stays quiet on mild days.
            for s in run.steps:
                s.status, s.note = "skipped", cool
            log.info("program %s: %s, skipped", p.name, cool)
        elif reason:
            # Zones marked "Ignore rain" (under cover) still water; the rest are skipped.
            for s in run.steps:
                z = self.bridge.zones.get(s.step.zone)
                if not (z and z.ignore_rain):
                    s.status, s.note = "skipped", reason
            log.info("program %s: %s, outdoor zones skipped", p.name, reason)
        else:
            log.info("program %s begins (%s)", p.name, key)
        self.runs.append(run)

    def _heat_reason(self, p: Program) -> str | None:
        """Why a heat-only program shouldn't water now, if it shouldn't. Without a recent
        reading it doesn't water: better a missed cool-down than watering blind."""
        if p.min_temp_c is None:
            return None
        w = getattr(self.bridge, "last_weather", None)
        if w is None or w.temp_c is None or self.bridge.now() - w.observed_at > HEAT_READING_MAX_AGE:
            return f"no recent temperature reading (needs {p.min_temp_c:g}°C)"
        if w.temp_c < p.min_temp_c:
            return f"only {w.temp_c:.1f}°C (needs {p.min_temp_c:g}°C)"
        return None

    def _rain_reason(self, p: Program) -> str | None:
        """Why outdoor zones should be skipped today, if they should."""
        rain = getattr(self.bridge, "last_weather", None)
        rain_mm = rain.rain_day_mm if rain else None
        if p.rain_skip_mm is not None and rain_mm is not None and rain_mm >= p.rain_skip_mm:
            return f"{rain_mm:g} mm rain today"
        delay = getattr(self.bridge, "rain_delay_days", None)
        if delay:
            return f"Rain Bird rain delay on ({delay:g} day(s))"
        return None

    async def _advance(self, run: ProgramRun) -> None:
        b, now = self.bridge, self.bridge.now()
        s = run.current
        if s is None:
            return
        zone = b.zones.get(s.step.zone)
        if s.status == "running":
            valve = zone.valve if zone else None
            r = b.runs.get(valve) if valve else None
            # A device that went quiet mid-run still stops on its own timer, so once that
            # time is up move on (the next zone then waits for it to answer).
            timed_out = (r is not None and not b.online.get(valve.controller)
                         and now >= r.started_at + timedelta(minutes=r.minutes or 0) + RETRY_EVERY)
            if r is None and (ended := b.ended.pop(s.command_id, None)):
                s.ran = (s.ran or 0) + ended[0]
                s.how = ended[1]
            left = b.cut_short.pop(s.command_id, None) if r is None else None
            if left:
                # The controller restarted mid-zone: water the minutes it missed, then go on.
                s.step, s.status, s.command_id = Step(s.step.zone, left), "waiting", None
                s.note, s.next_try = f"topping up {left:g} min missed when the controller restarted", None
                run.deadline += timedelta(minutes=left)
                log.info("program %s tops up %s with %g min", run.program.name, zone.name if zone else s.step.zone, left)
                await self._advance(run)
                return
            if r is None or r.command_id != s.command_id or timed_out:
                s.status = "done"
                await self._advance(run)   # go straight on to the next zone
            return

        # waiting
        if run.paused_for == SNOOZE:
            if self.snooze:
                s.note = "snoozed"
                return
            run.paused_for = None
        if run.paused_for:
            if any(o.key == run.paused_for for o in self.runs):
                s.note = "paused for quick water"
                return
            run.paused_for, s.note = None, ""
        if now >= run.deadline:
            for later in run.steps:
                if later.status == "waiting":
                    later.status = "missed"
                    later.note = later.note or "couldn't start before the catch-up window closed"
            return
        if s.next_try and now < s.next_try:
            return
        if zone is None or zone.valve is None or zone.max_minutes is None:
            s.status, s.note = "skipped", "zone missing, unlinked or has no Max minutes"
            return await self._advance(run)
        name = zone.valve.controller
        if not b.online.get(name):
            s.note, s.next_try = f"{name} offline; waiting for it to come back", now + RETRY_EVERY
            return
        if safety.conflict(zone.valve, list(b.runs), b.cfg.rainbird.stations_at_once) is not None:
            s.note = "waiting for the zone before it to finish"
            return
        if any(o is not run and (c := o.current) and c.status == "running"
               and (z := b.zones.get(c.step.zone)) and z.valve
               and safety.conflict(zone.valve, [z.valve], b.cfg.rainbird.stations_at_once) is not None
               for o in self.runs):
            s.note = "waiting for another program"
            return

        s.attempts += 1
        cid = await self._start(run, zone, s.step.minutes)
        s.command_id = cid
        r = b.runs.get(zone.valve)
        if r is not None and r.command_id == cid and r.confirmed:
            s.status, s.note = "running", ""
            return
        status = await self._command_status(cid)
        if status == "done" and b.dry_run:
            s.status, s.note = "done", "dry run"
        elif status == "rejected":
            s.status, s.note = "skipped", "refused by the safety rules"
        else:
            s.note, s.next_try = "didn't start; trying again", now + RETRY_EVERY

    async def _start(self, run: ProgramRun, zone, minutes: float) -> str:
        b = self.bridge
        index = next(i for i, s in enumerate(run.steps) if s.status == "waiting") + 1
        row = {"Zone": zone.id, "Action": "start", "Minutes": minutes,
               "Requested by": f"program: {run.program.name} ({index}/{len(run.steps)})",
               "Program": run.program.id, "Program run": run.key, "Requested at": iso(b.now())}
        try:
            c = await b.store.insert_command(row)
        except Exception as e:
            # No database: start it anyway from a local request. Its records are logged
            # when they can be (the bridge's writes never stop a run).
            log.warning("database unreachable (%s); starting %s from the local copy", e, zone.name)
            c = {**row, "id": "local-" + uuid.uuid4().hex, "Status": "sent"}
            await b._cmd_start(c, zone)
            return c["id"]
        await b.handle(c)
        return c["id"]

    async def _command_status(self, cid: str) -> str | None:
        try:
            return await self.bridge.store.command_status(cid)
        except Exception:
            return None

    async def _wrap_up(self, run: ProgramRun) -> None:
        a, p = self.bridge.alerts, run.program
        water = self.bridge.run_water.pop(run.key, [])
        missed = [s for s in run.steps if s.status == "missed"]
        zone_name = lambda s: (z.name if (z := self.bridge.zones.get(s.step.zone)) else s.step.zone)
        if missed and p.id.startswith("quick-"):
            # Gave up after waiting: say so plainly, and that nothing will start later.
            await a.raise_("program_missed", "Quick water gave up",
                           f"{', '.join(zone_name(s) for s in missed)} didn't water "
                           f"({missed[0].note or 'it couldn’t start in time'}). "
                           "Nothing will start later; start it again when you're ready.",
                           severity="warning", device=f"program-{p.id}")
            return
        if missed:
            await a.raise_("program_missed", f"{p.name}: {len(missed)} zone(s) didn't water",
                           ", ".join(f"{zone_name(s)} ({s.note})" for s in missed), severity="critical",
                           device=f"program-{p.id}")
            return
        await a.clear("program_missed", device=f"program-{p.id}")
        if run.cancelled:
            return
        rainy = [s for s in run.steps if s.note.endswith("rain today") or s.note.startswith("Rain Bird rain delay")]
        if rainy and all(s.status == "skipped" for s in run.steps):
            await a.notice("program_skipped", f"{p.name} skipped for rain", rainy[0].note,
                           device=f"program-{p.id}")
        else:
            ran = [s for s in run.steps if s.status == "done"]
            water = water_words(water, len({s.step.zone for s in ran}),
                                lambda zid: z.name if (z := self.bridge.zones.get(zid)) else zid)
            got = lambda s: s.asked if s.ran is None else min(s.ran, s.asked)
            short = [s for s in ran if got(s) < s.asked - 0.5]
            total, asked = sum(got(s) for s in ran), sum(s.asked for s in run.steps)
            if short:
                why = "; ".join(f"{zone_name(s)} got {got(s):.0f} of {s.asked:g} min ({s.how or 'ended early'})"
                                for s in short)
                await a.notice("program_short", f"{p.name} finished, {len(short)} zone(s) short",
                               f"{len(ran) - len(short)} of {len(run.steps)} zones got their full time, "
                               f"{total:.0f} of {asked:g} min in all. Short: {why}.{water}", device=f"program-{p.id}")
            elif p.notify_finish:
                await a.notice("program_finished", f"{p.name} finished",
                               f"All {len(ran)} zones got their full time, {total:.0f} min in all.{water}",
                               device=f"program-{p.id}")

    def snooze_snapshot(self) -> dict | None:
        if not self.snooze:
            return None
        return {"until": self.snooze["until"], "mode": self.snooze["mode"], "by": self.snooze.get("by", ""),
                "missed": [m["name"] for m in self.snooze["missed"]]}

    def snapshot(self) -> list[dict]:
        """For the heartbeat, so the app can show 'Morning field · zone 3 of 6'."""
        out = []
        for run in self.runs:
            cur = run.current
            out.append({"program": run.program.id, "name": run.program.name, "key": run.key,
                        "step": run.steps.index(cur) + 1 if cur else len(run.steps),
                        "of": len(run.steps), "zone": cur.step.zone if cur else None,
                        "status": cur.status if cur else "finished", "note": cur.note if cur else "",
                        "gives_up": iso(run.deadline),
                        "next": [{"zone": s.step.zone, "minutes": s.step.minutes}
                                 for s in run.steps if s.status == "waiting" and s is not cur]})
        return out
