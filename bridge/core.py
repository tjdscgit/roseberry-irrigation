"""The bridge itself: requests in, devices driven, results out.

Four jobs run side by side:
  * commands  - picks up new requests from irrigation_commands, checks them against the
                safety rules, carries them out, confirms with the device that it really
                happened, and records the outcome;
  * status    - asks each controller what is running (the device is the truth), notices
                runs ending, keeps retrying stops that didn't take, spots runs the bridge
                didn't start, and flags devices that stop answering;
  * heartbeat - stamps the 'bridge' row so the app can show "bridge offline";
  * weather   - reads the weather station and stores a reading every ~10 minutes.

In mock mode nothing is written to the farm's own records (irrigation_events,
weather_readings), so pretend watering can never reach the planner's water balance.
"""

from __future__ import annotations

import asyncio
import logging
import socket
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timedelta

from bridge import __version__, safety
from bridge.adapters.base import DeviceError, DeviceOffline, DeviceWarmingUp, ValveController, WeatherSource
from bridge.alerts import Alerts, ping_watchdog
from bridge.config import Config, ConfigError
from bridge.netwatch import NetWatch
from bridge.phones import PhoneCards
from bridge.programs import Scheduler, Step
from bridge.models import LINKTAP, RAIN_BIRD, ControllerStatus, ValveRef, WeatherReading, Zone
from bridge.store import Store, StoreError
from bridge.timeutil import FARM_TZ, farm_date, iso, iso_z, parse, utcnow

log = logging.getLogger("bridge")

ECOWITT = "Ecowitt"
DEVICE_IDS = {RAIN_BIRD: "rainbird", LINKTAP: "linktap-gw", ECOWITT: "ecowitt"}

VERIFY_DELAYS = (2, 4, 8)            # seconds between "did it really start/stop?" checks
OFFLINE_AFTER = 2                    # failed polls in a row before a device shows offline
ALERT_OFFLINE_AFTER = 3              # ... and before your phone hears about it
OVERRUN_GRACE = timedelta(minutes=2) # a run still going this long past its time gets stopped
STALE_WEATHER = timedelta(minutes=30)
ZONES_REFRESH = timedelta(minutes=1)
LINKTAP_POLL_SECONDS = 15            # LinkTap status arrives over MQTT; this just reads it
LOW_BATTERY_PCT = 20
PROGRAM_TICK_SECONDS = 15
PHONE_CARDS_SECONDS = 5   # how quickly a phone's card follows a start or stop
MAX_QUEUE_STEPS = 20
REPORT_SECONDS = 10
RAINBIRD_WATERING_POLL_SECONDS = 30
RAINBIRD_OFFLINE_POLL_SECONDS = 180
APP_OPEN_SECONDS = 150    # the app says "I'm open" every minute; fast checks last this long after


@dataclass
class Run:
    """Something watering right now, as far as the bridge knows."""

    valve: ValveRef
    zone: Zone | None
    started_at: datetime
    minutes: float | None = None       # what was asked for; None for runs the bridge didn't start
    command_id: str | None = None
    requested_by: str = ""
    confirmed: bool = False            # the device has reported it watering at least once
    stop_requested: bool = False       # we want it stopped and keep telling the device so
    end_status: str | None = "done"    # what its command becomes when it ends (None: leave as is)
    known_start: bool = True           # False if it was already going when the bridge started
    last_seen: datetime | None = None  # last time the device reported it watering
    lost_contact: bool = False         # the device stopped answering while this ran
    stop_asked_at: datetime | None = None   # first time a stop was sent, whether or not it got through
    program_run: str | None = None     # which program start (or quick water) it's part of

    @property
    def label(self) -> str:
        return self.zone.name if self.zone else str(self.valve)


def _clock(dt: datetime) -> str:
    """'9:21 am' in farm time."""
    return dt.astimezone(FARM_TZ).strftime("%I:%M %p").lstrip("0").lower()


def _silent(name: str, e: Exception) -> bool:
    """The Rain Bird itself gave no answer. (LinkTap's errors already say what's wrong, and
    can be the shed PC's own Mosquitto rather than the gateway.)"""
    return name == RAIN_BIRD and isinstance(e, DeviceOffline)


RAINBIRD_SILENT = "The Rain Bird isn't answering the shed PC. Check the Rain Bird's screen is on, and its WiFi."


def _num(value) -> float | None:
    try:
        return None if value is None or value == "" else float(value)
    except (TypeError, ValueError):
        return None


class Bridge:
    def __init__(self, cfg: Config, store: Store, controllers: dict[str, ValveController],
                 weather: WeatherSource | None, alerts: Alerts, *,
                 pretend: frozenset[str] = frozenset(),
                 pump=None,
                 flow=None,
                 rainbird_plug=None,
                 ha_linktap=None,
                 now: Callable[[], datetime] = utcnow,
                 sleep: Callable[[float], Awaitable[None]] = asyncio.sleep):
        self.cfg = cfg
        self.store = store
        self.controllers = controllers
        self.weather = weather
        self.alerts = alerts
        # Device keys (RAIN_BIRD, LINKTAP, ECOWITT) that are pretend. Their runs and readings
        # never reach irrigation_events / weather_readings, and their status rows are "mock-...".
        self.pretend = pretend
        self.now = now
        self.sleep = sleep
        self.dry_run = cfg.bridge.dry_run
        # The pump's power (bridge/pump.py): a reader, or None when [homeassistant] is off.
        self.pump = None
        if pump is not None:
            from bridge.pump import PumpWatch
            self.pump = PumpWatch(self, pump, cfg.homeassistant, now=now, flow=flow)

        # Turns the Rain Bird off and on at its plug when it freezes (bridge/restart.py), or None.
        self.restart = None
        if rainbird_plug is not None:
            from bridge.restart import RainBirdRestart
            self.restart = RainBirdRestart(self, rainbird_plug, cfg.homeassistant, cfg.programs.data_dir,
                                           now=now, sleep=sleep)

        # Shares the LinkTap's status with Home Assistant, read-only (bridge/ha_mqtt.py), or None.
        self.ha_linktap = ha_linktap

        self.zones: dict[str, Zone] = {}
        self._zones_loaded: datetime | None = None
        self.runs: dict[ValveRef, Run] = {}
        # command id -> minutes a run missed because its controller restarted mid-run
        # (power cut or someone switching it off); programs water these again.
        self.cut_short: dict[str, float] = {}
        # command id -> (minutes it really ran, how it ended), for programs to report.
        self.ended: dict[str, tuple[float, str]] = {}
        # program run key -> water reports of its finished zones (bridge/flow.py), for the finish message.
        self.run_water: dict[str, list[dict]] = {}
        # Someone has the app open: check the Rain Bird quickly until then, so a zone its
        # own program started shows up (and can be stopped) within seconds.
        self.app_open_until: datetime | None = None
        self.rainbird_wake = asyncio.Event()
        self.locks = {name: asyncio.Lock() for name in controllers}   # rule 7: one request at a time
        self._starting = False
        keys = list(controllers) + ([ECOWITT] if weather else [])
        self.online = {k: False for k in keys}
        self.failures = {k: 0 for k in keys}
        self.failing_since: dict[str, datetime] = {}   # first failed poll of the current gap
        self.last_error: dict[str, Exception] = {}     # ... and what the latest one said
        self.router_up: bool | None = None             # last network check; None = not known
        # Devices that have answered since start-up; the first answer also closes an
        # offline alert left open by an earlier run of the bridge.
        self._answered: set[str] = set()
        # Whether the device answered at all during the last stop/start check: a stop that
        # "didn't work" because the device was unreachable is told apart from one it ignored.
        self.verify_answered: dict[str, bool] = {}
        self._weather_stored: datetime | None = None
        self.last_weather: WeatherReading | None = None   # programs' rain skip reads this
        self.rain_delay_days: float | None = None          # last Rain Bird rain delay; programs respect it
        self._watchdog_at: datetime | None = None
        # Always there for "quick water"; programs only start by themselves when switched on.
        self.scheduler = Scheduler(self, cfg.programs.data_dir, auto=cfg.programs.enabled)
        # Live "watering now" cards on phones with the Android app.
        self.phone_cards = PhoneCards(store, pretend=pretend, on_stuck=self._phone_stuck)

    async def _phone_stuck(self, name: str, why: str) -> None:
        await self.alerts.notice(
            "phone_cards_stuck", f"{name} isn't getting zone cards",
            f"For a day now ({why}). Open the Roseberry Irrigation app on it, and check the ntfy "
            f"app is installed. If it's an old phone, it can be removed from the phone list.")

    async def update_phones(self) -> None:
        offline = frozenset(n for n in self.controllers if not self.online.get(n))
        await self.phone_cards.sync(list(self.runs.values()), self.now(), offline)

    # ------------------------------------------------------------------ helpers

    def _dev(self, key: str) -> str:
        # Pretend devices get their own rows, so they can never be mistaken for the real ones.
        return ("mock-" if key in self.pretend else "") + DEVICE_IDS[key]

    def _name(self, key: str) -> str:
        return key + (" (pretend)" if key in self.pretend else "")

    def zone_for_valve(self, valve: ValveRef) -> Zone | None:
        return next((z for z in self.zones.values() if z.valve == valve), None)

    async def _safe(self, coro: Awaitable, what: str):
        """Database writes that mustn't take the bridge down if Supabase hiccups."""
        try:
            return await coro
        except Exception as e:
            log.error("couldn't %s: %s", what, e)
            return None

    async def _finish(self, command_id: str, status: str, result: str, **extra) -> None:
        now = iso(self.now())
        fields = {"Status": status, "Result": result, "Updated at": now, **extra}
        if status in ("done", "failed", "rejected", "expired"):
            fields.setdefault("Finished at", now)
        log.info("command %s -> %s: %s", command_id[:8], status, result)
        await self._safe(self.store.update_command(command_id, fields), f"update command {command_id}")

    async def refresh_zones(self, force: bool = False) -> None:
        now = self.now()
        if not force and self._zones_loaded and now - self._zones_loaded < ZONES_REFRESH:
            return
        try:
            rows = await self.store.zones()
        except Exception as e:
            log.error("couldn't load zones (keeping the last list): %s", e)
            return
        self.zones = {r["id"]: Zone.from_row(r) for r in rows}
        self._zones_loaded = now

    async def _verify(self, name: str, ok: Callable[[ControllerStatus], bool]) -> bool:
        """Ask the device until it agrees, with growing pauses. Rule 3."""
        ctl = self.controllers[name]
        self.verify_answered[name] = False
        for delay in getattr(ctl, "verify_delays", VERIFY_DELAYS):
            await self.sleep(delay)
            try:
                st = await ctl.status()
            except DeviceError as e:
                log.warning("%s didn't answer a check: %s", name, e)
                continue
            self.verify_answered[name] = True
            if ok(st):
                # Show it straight away rather than at the next routine poll (45 s for the
                # Rain Bird), so the app's Watering/Stop appear as soon as a run is confirmed.
                await self._write_device(name, st)
                return True
        return False

    # ------------------------------------------------------------------ start-up / shutdown

    async def startup(self) -> None:
        devices = list(self.controllers) + ([ECOWITT] if self.weather else [])
        log.info("starting up: dry_run=%s, devices=%s", self.dry_run,
                 ", ".join(self._name(k) for k in devices) or "none")
        await check_database(self.store)
        for key in devices:
            if key not in self.pretend:   # real now: its old pretend row would only confuse the app
                await self._safe(self.store.delete_devices_with_prefix("mock-" + DEVICE_IDS[key]),
                                 "tidy up pretend device rows")
        await self.refresh_zones(force=True)
        self._starting = True
        try:
            for name in self.controllers:
                await self.poll(name)
        finally:
            self._starting = False

        # Rule 4, as agreed 31/10/2026: stop only what the bridge itself started before it
        # restarted (requests still marked sent/running). Anything else watering is the
        # controller's own schedule or app, which stays as the backup and is left alone.
        stale = await self._safe(self.store.commands(("sent", "running")), "load unfinished commands") or []
        for c in stale:
            zone = self.zones.get(c.get("Zone"))
            valve = zone.valve if zone else None
            result = "the bridge restarted before this finished"
            if (c.get("Action") == "start" and valve in self.runs and self.cfg.safety.stop_own_runs_on_startup
                    and self._can_control(valve.controller)):
                if self.dry_run:
                    log.warning("dry run: would stop %s, left running from before a restart", zone.name)
                elif await self._stop_valve(valve, "left running from before the bridge restarted"):
                    result += ", so it was stopped"
                    await self.alerts.notice("stopped_at_startup", f"Stopped {zone.name}",
                                             "The bridge had started it before restarting, so it was stopped.",
                                             device=self._dev(valve.controller), zone=zone.id)
            await self._finish(c["id"], "failed", result)

    async def shutdown(self) -> None:
        log.info("shutting down")
        if self.restart:
            try:
                await asyncio.wait_for(self.restart.finish(), timeout=30)
            except Exception as e:
                log.error("couldn't turn the Rain Bird's plug back on while shutting down; "
                          "the next start-up will: %s", e)
        if self.cfg.safety.stop_own_runs_on_shutdown and not self.dry_run:
            # Only the bridge's own runs; the controllers' schedules carry on.
            for run in [r for r in self.runs.values() if r.command_id]:
                if not self._can_control(run.valve.controller):
                    continue
                try:
                    await asyncio.wait_for(self._stop_valve(run.valve, "bridge shutting down"), timeout=30)
                except Exception as e:
                    log.error("couldn't stop %s while shutting down: %s", run.label, e)
        now = iso(self.now())
        await self._safe(self.store.upsert_device({
            "id": "bridge", "Online": False, "Error": "stopped", "Updated at": now}), "mark bridge stopped")

    # ------------------------------------------------------------------ commands

    async def process_commands(self) -> None:
        await self.refresh_zones()
        pending = await self.store.commands(("pending",))
        for c in pending:
            try:
                await self.handle(c)
            except Exception as e:
                log.exception("command %s crashed", c.get("id"))
                await self._finish(c["id"], "failed", f"bridge error: {e}")

    async def handle(self, c: dict) -> None:
        claimed = await self.store.claim_command(c["id"])
        if claimed is None:
            return   # no longer pending: something else already dealt with it
        zone_id = claimed.get("Zone")
        if zone_id and zone_id not in self.zones:
            await self.refresh_zones(force=True)
        zone = self.zones.get(zone_id) if zone_id else None
        action = claimed.get("Action")
        if action == "start":
            await self._cmd_start(claimed, zone)
        elif action == "stop":
            await self._cmd_stop(claimed, zone)
        elif action == "stop_all":
            await self._cmd_stop_all(claimed)
        elif action == "rain_delay":
            await self._cmd_rain_delay(claimed)
        elif action in ("run_program", "stop_program"):
            await self._cmd_program(claimed, action)
        elif action == "run_queue":
            await self._cmd_queue(claimed)
        elif action == "snooze":
            await self._cmd_snooze(claimed)
        elif action == "app_open":
            first = not self.app_open_until or self.now() >= self.app_open_until
            self.app_open_until = self.now() + timedelta(seconds=APP_OPEN_SECONDS)
            if first:
                self.rainbird_wake.set()   # check now rather than at the end of the idle gap
            await self._finish(claimed["id"], "done", "checking the controllers quickly while the app is open")
        else:
            await self._finish(claimed["id"], "rejected", f"unknown action {action!r}")

    def _can_control(self, name: str) -> bool:
        """False for a watch-only adapter (LinkTap until its spec arrives)."""
        return getattr(self.controllers[name], "can_control", True)

    def _disabled(self, zone: Zone | None) -> str | None:
        if zone and zone.valve:
            name = zone.valve.controller
            if name not in self.controllers:
                return f"{name} is switched off in config.toml"
            if not self._can_control(name):
                return f"{name} is watch-only for now: the bridge can see it but not start or stop it"
        return None

    async def _cmd_start(self, c: dict, zone: Zone | None) -> None:
        cid, minutes = c["id"], _num(c.get("Minutes"))
        if (why := self._disabled(zone)) is not None:
            return await self._finish(cid, "rejected", why)
        name = zone.valve.controller if zone and zone.valve else None
        d = safety.check_start(
            zone=zone, minutes=minutes, requested_at=parse(c.get("Requested at")), now=self.now(),
            expiry_seconds=self.cfg.safety.command_expiry_seconds,
            farm_max_minutes=self.cfg.safety.max_run_minutes,
            controller_online=bool(name and self.online.get(name)), watering=list(self.runs),
            rainbird_at_once=self.cfg.rainbird.stations_at_once)
        if not d.ok:
            return await self._finish(cid, d.status, d.reason)

        valve, label = zone.valve, f"{zone.name} for {minutes:g} min"
        if self.dry_run:
            log.info("dry run: would start %s", label)
            return await self._finish(cid, "done", f"dry run: would have started {label}")

        ctl = self.controllers[name]
        async with self.locks[name]:
            try:
                await ctl.start(valve, minutes)   # rule 2: the device gets the duration too
            except DeviceError as e:
                silent = _silent(name, e)
                log.warning("start %s: %s", label, e)
                await self._finish(cid, "failed", f"the {name} isn't answering, so the start didn't get through"
                                   if silent else f"{name} refused the start: {e}")
                await self.alerts.raise_("command_failed", f"{zone.name} didn't start",
                                         RAINBIRD_SILENT if silent else str(e),
                                         device=self._dev(name), zone=zone.id, command=cid)
                return
            started = await self._verify(name, lambda st: valve in st.watering)

        now = self.now()
        if not started:
            # It may still start late, so tell it to stop and keep checking until it's quiet.
            async with self.locks[name]:
                try:
                    await ctl.stop(valve)
                except DeviceError as e:
                    log.warning("stop after unconfirmed start failed: %s", e)
            self.runs[valve] = Run(valve, zone, now, minutes, cid, c.get("Requested by") or "",
                                   stop_requested=True, end_status=None)
            await self._finish(cid, "failed", "the controller didn't confirm the start, so a stop was sent to be safe")
            await self.alerts.raise_("command_failed", f"{zone.name} didn't start",
                                     "The controller never reported it watering. A stop was sent to be safe.",
                                     device=self._dev(name), zone=zone.id, command=cid)
            return

        old = self.runs.get(valve)
        if old and old.command_id and old.command_id != cid:
            # A newer start took over this outlet; close the older request so it isn't left "running".
            await self._safe(self.store.update_command(old.command_id, {
                "Status": "done", "Finished at": iso(now), "Result": "replaced by a newer start of the same zone",
                "Updated at": iso(now)}), "close replaced command")
        self.runs[valve] = Run(valve, zone, now, minutes, cid, c.get("Requested by") or "", confirmed=True,
                               program_run=c.get("Program run"))
        note =" (pretend device)" if name in self.pretend else ""
        await self._safe(self.store.update_command(cid, {
            "Status": "running", "Started at": iso(now), "Result": f"running {label}{note}",
            "Updated at": iso(now)}), "mark command running")
        log.info("started %s", label)
        await self.alerts.clear("command_failed", device=self._dev(name), zone=zone.id)

    async def _cmd_stop(self, c: dict, zone: Zone | None) -> None:
        cid = c["id"]
        if (why := self._disabled(zone)) is not None:
            return await self._finish(cid, "rejected", why)
        d = safety.check_stop(zone)
        if not d.ok:
            return await self._finish(cid, d.status, d.reason)
        if self.dry_run:
            return await self._finish(cid, "done", f"dry run: would have stopped {zone.name}")
        who = c.get("Requested by") or "the app"
        if await self._stop_valve(zone.valve, f"stopped by {who}"):
            await self._finish(cid, "done", f"stopped {zone.name}")
        elif not self.verify_answered.get(zone.valve.controller, True):
            await self._finish(cid, "failed", f"couldn't reach the {zone.valve.controller} to stop {zone.name}; "
                                              "it still turns off on the controller's own timer; still retrying")
        else:
            await self._finish(cid, "failed", f"stop sent, but the {zone.valve.controller} still shows watering on {zone.name}; still retrying")

    async def _cmd_stop_all(self, c: dict) -> None:
        cid = c["id"]
        if self.dry_run:
            return await self._finish(cid, "done", "dry run: would have stopped everything")
        who = c.get("Requested by") or "the app"
        if self.scheduler:
            self.scheduler.cancel()   # or the next zone of a program would start straight after
        names = [n for n in self.controllers if self._can_control(n)]
        skipped = [n for n in self.controllers if n not in names]
        note = f" ({', '.join(skipped)} is watch-only and wasn't touched)" if skipped else ""
        results = [await self._stop_all_on(name, f"stop all by {who}") for name in names]
        if all(results):
            await self._finish(cid, "done", "everything stopped" + note)
        elif unreachable := [n for n, ok in zip(names, results) if not ok and not self.verify_answered.get(n, True)]:
            await self._finish(cid, "failed", f"couldn't reach the {', '.join(unreachable)} to stop it; anything "
                                              "watering still turns off on the controller's own timer; still retrying" + note)
        else:
            await self._finish(cid, "failed", "stop sent but something still shows watering; still retrying" + note)

    async def _cmd_program(self, c: dict, action: str) -> None:
        cid, pid = c["id"], c.get("Program")
        if action == "run_program" and not self.cfg.programs.enabled:
            return await self._finish(cid, "rejected", "programs are switched off in config.toml")
        if action == "run_program":
            age = safety.check_age(parse(c.get("Requested at")), self.now(),
                                   self.cfg.safety.command_expiry_seconds)
            if not age.ok:
                return await self._finish(cid, age.status, age.reason)
            await self.scheduler.refresh(force=True)
            why = self.scheduler.run_now(pid)
            if why:
                return await self._finish(cid, "rejected", why)
            await self.scheduler.tick()
            return await self._finish(cid, "done", "program started")
        # stop_program: no more zones from it, and stop the one it is watering now.
        running = [r for r in self.runs.values() if r.command_id and any(
            pr.program.id == pid and any(s.command_id == r.command_id for s in pr.steps)
            for pr in self.scheduler.runs)]
        names = self.scheduler.cancel(pid)
        for r in running:
            await self._stop_valve(r.valve, f"program stopped by {c.get('Requested by') or 'the app'}")
        await self._finish(cid, "done", f"stopped {', '.join(names)}" if names else "that program wasn't running")

    async def _cmd_queue(self, c: dict) -> None:
        """Quick water: several zones one after another, each checked like a normal start."""
        cid = c["id"]
        age = safety.check_age(parse(c.get("Requested at")), self.now(), self.cfg.safety.command_expiry_seconds)
        if not age.ok:
            return await self._finish(cid, age.status, age.reason)
        raw = c.get("Steps")
        if not isinstance(raw, list) or not 1 <= len(raw) <= MAX_QUEUE_STEPS:
            return await self._finish(cid, "rejected", f"pick 1 to {MAX_QUEUE_STEPS} zones")
        await self.refresh_zones(force=True)
        steps = []
        for s in raw:
            zone = self.zones.get(str((s or {}).get("zone")))
            minutes = _num((s or {}).get("minutes"))
            if (why := self._disabled(zone)) is not None:
                return await self._finish(cid, "rejected", why)
            if zone is None or zone.valve is None or zone.max_minutes is None:
                return await self._finish(cid, "rejected", "a zone isn't linked or has no Max minutes")
            cap = min(zone.max_minutes, self.cfg.safety.max_run_minutes)
            if minutes is None or not 0 < minutes <= cap:
                return await self._finish(cid, "rejected", f"{zone.name}: enter 1 to {cap:g} minutes")
            steps.append(Step(zone.id, minutes))
        mode = c.get("Mode") or ""
        pid, paused = self.scheduler.run_queue(steps, cid, mode)
        note = ""
        if mode == "now":
            # Anything else in the way stops: paused programs carry on afterwards; a
            # controller's own schedule can't be paused, so it just ends.
            valves = [z.valve for s in steps if (z := self.zones.get(s.zone)) and z.valve]
            ahead = [r for r in list(self.runs.values()) if any(
                safety.conflict(v, [r.valve], self.cfg.rainbird.stations_at_once) is not None for v in valves)]
            who = c.get("Requested by") or "the app"
            for r in ahead:
                how = "paused for quick water" if r.valve in paused else f"stopped for quick water by {who}"
                if not self.dry_run:
                    await self._stop_valve(r.valve, how)
            if ahead:
                note = f"; stopped {', '.join(r.label for r in ahead)} first"
        await self.scheduler.tick()
        n = len(steps)
        await self._finish(cid, "done", f"quick water begun: {n} zone{'s' if n > 1 else ''}, "
                                        f"{sum(s.minutes for s in steps):g} min in all{note} (stop it as {pid})")

    async def _cmd_snooze(self, c: dict) -> None:
        """Snooze programs for Minutes (0 ends a snooze now). Mode "catch_up" runs what was
        missed when it ends; "skip" drops it. Quick waters and manual starts still work."""
        from .programs import MAX_SNOOZE_HOURS
        cid, minutes, mode = c["id"], _num(c.get("Minutes")), c.get("Mode") or "catch_up"
        sch = self.scheduler
        if mode not in ("catch_up", "skip"):
            return await self._finish(cid, "rejected", "choose catch up or skip")
        if not minutes:
            async with sch._lock:
                what = await sch.end_snooze()
            await sch.tick()
            return await self._finish(cid, "done", f"snooze ended: {what}")
        if not 0 < minutes <= MAX_SNOOZE_HOURS * 60:
            return await self._finish(cid, "rejected", f"snooze for up to {MAX_SNOOZE_HOURS} hours")
        until = self.now() + timedelta(minutes=minutes)
        async with sch._lock:
            valves = sch.start_snooze(until, mode, c.get("Requested by") or "app")
        for v in valves:
            if not self.dry_run:
                await self._stop_valve(v, "paused for snooze")
        after = "missed programs run afterwards" if mode == "catch_up" else "missed programs are skipped"
        await self._finish(cid, "done", f"programs snoozed until {_clock(until)}; {after}")

    async def _cmd_rain_delay(self, c: dict) -> None:
        cid, days = c["id"], _num(c.get("Days"))
        ctl = self.controllers.get(RAIN_BIRD)
        if ctl is None or not hasattr(ctl, "set_rain_delay"):
            return await self._finish(cid, "rejected", "rain delay needs the Rain Bird, which is switched off")
        d = safety.check_rain_delay(days=days, requested_at=parse(c.get("Requested at")), now=self.now(),
                                    expiry_seconds=self.cfg.safety.command_expiry_seconds,
                                    controller_online=self.online.get(RAIN_BIRD, False))
        if not d.ok:
            return await self._finish(cid, d.status, d.reason)
        days = int(days)
        if self.dry_run:
            return await self._finish(cid, "done", f"dry run: would have set a {days}-day rain delay")
        async with self.locks[RAIN_BIRD]:
            try:
                await ctl.set_rain_delay(days)
            except DeviceError as e:
                return await self._finish(cid, "failed", f"Rain Bird refused the rain delay: {e}")
            ok = await self._verify(RAIN_BIRD, lambda st: st.rain_delay_days == days)
        if ok:
            await self._finish(cid, "done", f"rain delay set to {days} day(s)")
        else:
            await self._finish(cid, "failed", "the Rain Bird didn't confirm the rain delay")

    # ------------------------------------------------------------------ stopping

    async def _stop_valve(self, valve: ValveRef, how: str) -> bool:
        name = valve.controller
        ctl = self.controllers[name]
        if (going := self.runs.get(valve)) and not going.stop_asked_at:
            going.stop_asked_at = self.now()
        async with self.locks[name]:
            try:
                await ctl.stop(valve)
            except DeviceError as e:
                log.warning("stop %s: %s", valve, e)
            ok = await self._verify(name, lambda st: valve not in st.watering)
        run = self.runs.get(valve)
        if ok:
            if run:
                await self._end_run(run, how)
            await self._stop_resolved(valve)
            return True
        if run is None:
            run = self.runs[valve] = Run(valve, self.zone_for_valve(valve), self.now(), confirmed=True)
        run.stop_requested = True
        await self._stop_unconfirmed(run, reachable=self.verify_answered.get(name, True))
        return False

    async def _stop_all_on(self, name: str, how: str) -> bool:
        ctl = self.controllers[name]
        for run in self.runs.values():
            if run.valve.controller == name and not run.stop_asked_at:
                run.stop_asked_at = self.now()
        async with self.locks[name]:
            try:
                await ctl.stop_all()
            except DeviceError as e:
                log.warning("stop all on %s: %s", name, e)
            ok = await self._verify(name, lambda st: not st.watering)
        mine = [r for r in self.runs.values() if r.valve.controller == name]
        if ok:
            for run in mine:
                await self._end_run(run, how)
                await self._stop_resolved(run.valve)
            return True
        for run in mine:
            run.stop_requested = True
            await self._stop_unconfirmed(run, reachable=self.verify_answered.get(name, True))
        return False

    def _due_end(self, run: Run) -> datetime | None:
        """When the controller's own timer ends this run: what was asked for, or for a run
        the bridge didn't start, the zone's Max minutes as an upper bound."""
        minutes = run.minutes or (run.zone.max_minutes if run.zone else None)
        return run.started_at + timedelta(minutes=minutes) if minutes else None

    async def _stop_unconfirmed(self, run: Run, reachable: bool = True) -> None:
        name = run.valve.controller
        if not reachable:
            end = self._due_end(run)
            at = f" (by about {_clock(end)})" if end else ""
            await self.alerts.raise_(
                "stop_unconfirmed", f"Can't reach the {name} to stop {run.label}",
                f"The {name} isn't answering, so the stop couldn't get through. The {name} still turns "
                f"{run.label} off by itself when its run time ends{at}. The bridge keeps trying and "
                "confirms once it can.",
                severity="warning", device=self._dev(name), zone=run.zone.id if run.zone else None)
            return
        await self.alerts.raise_(
            "stop_unconfirmed", f"{run.label} won't stop",
            "A stop was sent but the controller still shows it watering. The bridge keeps "
            "retrying every poll, and the controller should still stop it when its run time ends.",
            severity="critical", device=self._dev(run.valve.controller),
            zone=run.zone.id if run.zone else None)

    async def _stop_resolved(self, valve: ValveRef) -> None:
        zone = self.zone_for_valve(valve)
        label = zone.name if zone else str(valve)
        for kind in ("stop_unconfirmed", "overrun"):
            await self.alerts.clear(kind, device=self._dev(valve.controller), zone=zone.id if zone else None,
                                    title=f"{label} has stopped", message="The controller now shows it off.")

    async def _end_run(self, run: Run, how: str) -> None:
        self.runs.pop(run.valve, None)
        now = self.now()
        minutes = (now - run.started_at).total_seconds() / 60
        if run.minutes:
            # Polls are tens of seconds apart; never credit more than was asked for.
            minutes = min(minutes, run.minutes)
        event_id = None
        if run.confirmed and run.zone:
            log.info("%s finished after %.1f min (%s)", run.label, minutes, how)
            # A run found already going has no real start time; better no record than a wrong one.
            if run.valve.controller not in self.pretend and run.known_start:
                event_id = await self._log_event(run, minutes, how)
                if self.pump and self.pump.flow:
                    row = await self._safe(asyncio.wait_for(   # never hold up the next zone if the database is slow
                        self.pump.flow.finish(self.store, run, minutes, how, now), REPORT_SECONDS), "save the water report")
                    if row and run.program_run:
                        self.run_water.setdefault(run.program_run, []).append(row)
                        if len(self.run_water) > 50:
                            self.run_water.pop(next(iter(self.run_water)))
        if run.command_id:
            self.ended[run.command_id] = (minutes, how)
            if len(self.ended) > 200:          # only programs read these; drop the oldest
                self.ended.pop(next(iter(self.ended)))
            fields = {"Finished at": iso(now), "Updated at": iso(now)}
            if event_id:
                fields["Event"] = event_id
            if run.end_status:
                fields["Status"] = run.end_status
                fields["Result"] = f"ran {minutes:.1f} min ({how})"
            await self._safe(self.store.update_command(run.command_id, fields), "update finished command")

    async def _log_event(self, run: Run, minutes: float, how: str) -> str | None:
        z = run.zone
        litres, mm = z.water(minutes)
        amount = ", ".join(x for x in (f"about {litres:,.0f} L" if litres else "",
                                       f"{mm:.1f} mm" if mm else "") if x)
        row = {
            "Date": farm_date(run.started_at), "Block": z.block, "Bed": [],
            "Minutes": round(minutes, 1), "Applied mm": round(mm, 1) if mm else None,
            "Source": "bridge" if run.command_id else "bridge-observed",
            "By": run.requested_by,
            "Notes": f"{z.name}: {minutes:.0f} min, {how}. "
                     + (f"{amount[0].upper()}{amount[1:]} (from the zone's flow figures)." if amount
                        else "Depth (mm) not worked out: no flow figures for this zone yet."),
            "Created at": iso_z(self.now()),
            "Zone": z.id, "Command": run.command_id, "Started at": iso(run.started_at),
        }
        try:
            return await self.store.insert_event(row)
        except Exception as e:
            log.error("couldn't log this run, so here it is in full: %s (%s)", row, e)
            return None

    # ------------------------------------------------------------------ status

    async def poll(self, name: str) -> None:
        ctl = self.controllers[name]
        async with self.locks[name]:
            try:
                st = await ctl.status()
            except DeviceWarmingUp as e:
                # Not a failure: stays "not yet available" (so no runs start), no alert.
                log.info("%s: %s", name, e)
                return
            except Exception as e:
                if not isinstance(e, DeviceError):
                    log.exception("unexpected error reading %s", name)
                await self._device_failed(name, e)
                if name == LINKTAP and self.ha_linktap:
                    self.ha_linktap.update_offline(self.cfg.linktap.gateway_id)
                return
        await self._device_ok(name)
        if name == RAIN_BIRD:
            self.rain_delay_days = st.rain_delay_days
        await self._reconcile(name, st)
        await self._write_device(name, st)
        if name == LINKTAP and self.ha_linktap:
            self.ha_linktap.update_ok(self.cfg.linktap.gateway_id, st.raw.get("heard_at"),
                                      st.sub_devices, self._valve_label)

    async def _device_failed(self, key: str, err: Exception) -> None:
        self.failures[key] += 1
        self.failing_since.setdefault(key, self.now())
        self.last_error[key] = err
        n = self.failures[key]
        log.warning("%s didn't answer (%d in a row): %s", key, n, err)
        if n >= OFFLINE_AFTER and self.online[key]:
            self.online[key] = False
        if n >= OFFLINE_AFTER:
            for run in self.runs.values():
                if run.valve.controller == key:
                    run.lost_contact = True
            await self._safe(self.store.upsert_device({
                "id": self._dev(key), "Kind": key, "Online": False, "Error": str(err)[:300],
                "Updated at": iso(self.now())}), f"mark {key} offline")
        if n == self._alert_after(key):
            why = RAINBIRD_SILENT if _silent(key, err) else f"No answer {n} times in a row ({err})."
            after = "Runs can't be started until it's back." if key in self.controllers else "Watering still works."
            await self.alerts.raise_("device_offline", f"{key} is offline", f"{why} {after}",
                                     device=self._dev(key))
        if key in self.controllers:
            await self._end_overdue_unreachable(key)

    async def _end_overdue_unreachable(self, name: str) -> None:
        """A controller that has gone quiet still stops each zone on its own timer. Once
        that time (plus a little) is up, stop showing the zone as watering instead of
        leaving a card ticking until the device answers again. If it is in fact still
        going, the next answer picks it up again as a run the bridge didn't start."""
        now = self.now()
        for valve, run in list(self.runs.items()):
            if valve.controller != name:
                continue
            end = self._due_end(run)
            if end is None or now < end + OVERRUN_GRACE:
                continue
            if run.minutes is None:
                run.known_start = False     # its real length isn't known: no history record
            log.info("%s: %s is offline past its end time; assuming its own timer stopped it", run.label, name)
            await self._end_run(run, f"assumed finished: {name} offline at its end time")
            zone = run.zone
            for kind in ("stop_unconfirmed", "overrun"):
                await self.alerts.clear(kind, device=self._dev(name), zone=zone.id if zone else None,
                                        title=f"{run.label} should have stopped",
                                        message=f"Its run time is up, so the {name} will have turned it off "
                                                "by itself. Not confirmed yet: the controller still isn't answering.")
            if not any(r.valve.controller == name for r in self.runs.values()):
                await self._safe(self.store.upsert_device({
                    "id": self._dev(name), "Watering": False, "Active zone": None, "Remaining s": None,
                    "Updated at": iso(now)}), f"clear {name} watering")

    def _alert_after(self, key: str) -> int:
        """Failed polls in a row before the phone hears; a flaky device can ask for more."""
        return getattr(self.controllers.get(key), "alert_after_failures", ALERT_OFFLINE_AFTER)

    async def _device_ok(self, key: str) -> None:
        was_alerted = self.failures[key] >= self._alert_after(key) or key not in self._answered
        self._answered.add(key)
        self.failures[key] = 0
        self.failing_since.pop(key, None)
        self.last_error.pop(key, None)
        self.online[key] = True
        if was_alerted:
            await self.alerts.clear("device_offline", device=self._dev(key),
                                    title=f"{key} is back online", message="It's answering again.")

    async def _reconcile(self, name: str, st: ControllerStatus) -> None:
        now = self.now()
        ctl = self.controllers[name]
        for valve, run in list(self.runs.items()):
            if valve.controller != name:
                continue
            if valve in st.watering:
                run.confirmed = True
                run.last_seen = now
                if not run.stop_requested and run.minutes and \
                        now - run.started_at > timedelta(minutes=run.minutes) + OVERRUN_GRACE:
                    run.stop_requested = True
                    await self.alerts.raise_(
                        "overrun", f"{run.label} ran past its time",
                        f"Asked for {run.minutes:g} min but still watering. The bridge is stopping it.",
                        severity="critical", device=self._dev(name), zone=run.zone.id if run.zone else None)
                if run.stop_requested and not self.dry_run:
                    # Rule 3: keep at it until the device agrees.
                    async with self.locks[name]:
                        try:
                            await ctl.stop(valve)
                        except DeviceError as e:
                            log.warning("retrying stop on %s: %s", run.label, e)
                continue
            if run.stop_requested:
                await self._stop_resolved(valve)
                await self._end_run(run, "stopped by the bridge")
            elif (left := self._missed_minutes(run, now)) is not None:
                # Back after a gap and no longer watering well before its time: it was
                # restarted (power) mid-run. Credit only what was seen watering.
                log.info("%s was cut short while the %s was offline; %.1f min still to give",
                         run.label, name, left)
                if run.command_id:
                    self.cut_short[run.command_id] = left
                await self._end_run(run, f"cut short: {name} went offline mid-run, {left:.0f} min missed")
            else:
                await self._end_run(run, "finished")

        unmapped = []
        for valve in st.watering:
            if valve in self.runs:
                continue
            zone = self.zone_for_valve(valve)
            if zone is None:
                unmapped.append(str(valve))
                continue
            log.info("%s is watering but the bridge didn't start it (controller schedule or app)", zone.name)
            self.runs[valve] = Run(valve, zone, now, confirmed=True, known_start=not self._starting)
        if unmapped:
            await self.alerts.raise_(
                "unmapped_outlet", f"{', '.join(unmapped)} is watering",
                "It isn't linked to any zone, so the bridge can't log or limit it.",
                device=self._dev(name))
        else:
            await self.alerts.clear("unmapped_outlet", device=self._dev(name))

    @staticmethod
    def _missed_minutes(run: Run, now: datetime) -> float | None:
        """Minutes a run still owes, if it ended early during a gap in contact."""
        if not (run.lost_contact and run.minutes and run.confirmed):
            return None
        if now >= run.started_at + timedelta(minutes=run.minutes - 1):
            return None                              # ended about on time
        got = ((run.last_seen or run.started_at) - run.started_at).total_seconds() / 60
        left = round(run.minutes - got, 1)
        return left if left >= 1 else None

    async def _write_device(self, name: str, st: ControllerStatus) -> None:
        now = iso(self.now())
        active = next(iter(st.watering.items()), None)
        zone = self.zone_for_valve(active[0]) if active else None
        await self._safe(self.store.upsert_device({
            "id": self._dev(name), "Kind": name,
            "Name": self._name(name),
            "Online": True, "Last seen": now, "Watering": bool(st.watering),
            "Active zone": zone.id if zone else None,
            "Remaining s": active[1] if active else None,
            "Battery pct": st.battery_pct, "Signal pct": st.signal_pct,
            "Rain delay days": st.rain_delay_days, "Error": None,
            "Raw": {**st.raw, "watering": [str(v) for v in st.watering]},
            "Updated at": now}), f"write {name} status")
        for sub_id, sub in st.sub_devices.items():
            await self._write_valve(name, sub_id, sub)

    async def _write_valve(self, name: str, sub_id: str, sub: dict) -> None:
        """One valve behind a gateway (LinkTap): its own status row and its own alerts."""
        dev = ("mock-" if name in self.pretend else "") + f"{name.lower().replace(' ', '')}-{sub_id}"
        zone = self.zone_for_valve(sub["valve"])
        label = zone.name if zone else f"{name} valve {sub_id}"
        seen = sub.get("last_seen")
        faults = sub.get("faults") or []
        await self._safe(self.store.upsert_device({
            "id": dev, "Kind": f"{name} valve", "Name": label + (" (pretend)" if name in self.pretend else ""),
            "Online": sub.get("online"), "Last seen": iso(seen) if seen else None,
            "Watering": sub.get("watering"), "Active zone": zone.id if zone and sub.get("watering") else None,
            "Remaining s": sub.get("remaining_s"), "Battery pct": sub.get("battery_pct"),
            "Signal pct": sub.get("signal_pct"), "Error": ", ".join(faults) or None,
            "Raw": sub.get("raw") or {}, "Updated at": iso(self.now())}), f"write {label} status")

        zone_id = zone.id if zone else None
        if sub.get("online") is False:
            await self.alerts.raise_("device_offline", f"{label} has lost its radio link",
                                     "The gateway can't reach this valve.", device=dev, zone=zone_id)
        else:
            await self.alerts.clear("device_offline", device=dev, zone=zone_id,
                                    title=f"{label} is linked again", message="The gateway can reach it.")
        if faults:
            serious = {"leak", "broken"} & set(faults)
            await self.alerts.raise_("valve_fault", f"{label}: {', '.join(faults)}",
                                     "Reported by the valve. Check it on site.",
                                     severity="critical" if serious else "warning", device=dev, zone=zone_id)
        else:
            await self.alerts.clear("valve_fault", device=dev, zone=zone_id,
                                    title=f"{label} fault has cleared", message="The valve reports no faults.")
        battery = sub.get("battery_pct")
        if battery is not None and battery < LOW_BATTERY_PCT:
            await self.alerts.raise_("low_battery", f"{label} battery is low",
                                     f"{battery:.0f}%. Replace the batteries soon.", device=dev, zone=zone_id)
        elif battery is not None and battery >= LOW_BATTERY_PCT + 5:   # a little slack so it doesn't flap
            await self.alerts.clear("low_battery", device=dev, zone=zone_id)

    def _valve_label(self, sub: dict) -> str:
        """What a LinkTap valve is called on screen: its zone (e.g. "Z13 Nursery")."""
        zone = self.zone_for_valve(sub["valve"])
        return zone.name if zone else f"LinkTap valve {sub['valve'].device_id}"

    async def heartbeat(self) -> None:
        now = iso(self.now())
        await self._safe(self.store.upsert_device({
            "id": "bridge", "Kind": "Bridge", "Name": "Irrigation bridge", "Online": True,
            "Last seen": now, "Watering": bool(self.runs), "Error": None,
            "Raw": {"version": __version__, "host": socket.gethostname(),
                    "dry_run": self.dry_run, "pretend": sorted(self.pretend),
                    # Which controllers the app may offer Start/Stop for (False = watch-only).
                    "control": {n: self._can_control(n) for n in self.controllers},
                    "max_run_minutes": self.cfg.safety.max_run_minutes,
                    # "since_start" False: it was already going when the bridge started.
                    "runs": [{"zone": r.label, "zone_id": r.zone.id if r.zone else None,
                              "started": iso(r.started_at), "minutes": r.minutes,
                              "since_start": r.known_start} for r in self.runs.values()],
                    "programs_on": self.cfg.programs.enabled,
                    # What each running program (or quick water) is up to.
                    "programs": self.scheduler.snapshot(),
                    "snooze": self.scheduler.snooze_snapshot()},
            "Updated at": now}), "write heartbeat")

        # The off-site watchdog (Google Apps Script) alerts you if these stop arriving.
        a = self.cfg.alerts
        due = self._watchdog_at is None or \
            self.now() - self._watchdog_at >= timedelta(minutes=a.watchdog_minutes)
        if a.watchdog_url and due:
            try:
                await ping_watchdog(a.watchdog_url, {"kind": "heartbeat", "secret": a.watchdog_secret,
                                                     "host": socket.gethostname(), "at": now})
                self._watchdog_at = self.now()
            except Exception as e:
                log.warning("couldn't reach the watchdog: %s", e)

    # ------------------------------------------------------------------ weather

    async def weather_tick(self) -> None:
        try:
            r = await self.weather.read()
            if self.now() - r.observed_at > STALE_WEATHER:
                raise DeviceError(f"no new reading since {r.observed_at:%H:%M} UTC")
        except Exception as e:
            await self._device_failed(ECOWITT, e)
            return
        await self._device_ok(ECOWITT)
        self.last_weather = r
        now = iso(self.now())
        await self._safe(self.store.upsert_device({
            "id": self._dev(ECOWITT), "Kind": ECOWITT,
            "Name": self._name(ECOWITT),
            "Online": True, "Last seen": iso(r.observed_at), "Error": None,
            "Raw": {"temp_c": r.temp_c, "rh_pct": r.rh_pct, "wind_ms": r.wind_ms,
                    "rain_rate_mmhr": r.rain_rate_mmhr},
            "Updated at": now}), "write weather station status")
        every = timedelta(minutes=self.cfg.ecowitt.store_every_minutes)
        # A little slack so a reading a few seconds early isn't skipped for a whole interval.
        if self._weather_stored and r.observed_at - self._weather_stored < every - timedelta(seconds=30):
            return
        if ECOWITT in self.pretend:
            log.debug("pretend weather reading not stored")
            self._weather_stored = r.observed_at
            return
        if await self._safe(self.store.insert_weather(weather_row(r)), "store weather reading") is not None:
            self._weather_stored = r.observed_at

    # ------------------------------------------------------------------ running

    async def _every(self, seconds, job: Callable[[], Awaitable[None]], what: str,
                     wake: asyncio.Event | None = None) -> None:
        """Run `job` over and over; `seconds` is a number or a function giving the next gap."""
        while True:
            try:
                await job()
            except asyncio.CancelledError:
                raise
            except StoreError as e:   # database trouble: one line, not a traceback every round
                log.error("%s failed; trying again next round: %s", what, e)
            except Exception:
                log.exception("%s failed; trying again next round", what)
            gap = seconds() if callable(seconds) else seconds
            if wake is None:
                await asyncio.sleep(gap)
            else:
                try:
                    await asyncio.wait_for(wake.wait(), timeout=gap)
                except asyncio.TimeoutError:
                    pass
                wake.clear()

    def _rainbird_gap(self) -> float:
        """The LNK2 freezes when asked too often: check it quickly only while something on
        it is watering (so stops are confirmed fast), slowly when idle, slower still while
        it isn't answering."""
        if any(v.controller == RAIN_BIRD for v in self.runs):
            return RAINBIRD_WATERING_POLL_SECONDS
        if not self.online.get(RAIN_BIRD, True):
            return RAINBIRD_OFFLINE_POLL_SECONDS
        if self.app_open_until and self.now() < self.app_open_until:
            return RAINBIRD_WATERING_POLL_SECONDS
        return self.cfg.rainbird.poll_seconds

    async def run_forever(self) -> None:
        await self.startup()
        polls = {RAIN_BIRD: self._rainbird_gap, LINKTAP: LINKTAP_POLL_SECONDS}
        jobs = [self._every(self.cfg.supabase.poll_seconds, self.process_commands, "checking for requests"),
                self._every(self.cfg.bridge.heartbeat_seconds, self.heartbeat, "heartbeat")]
        for name in self.controllers:
            jobs.append(self._every(polls[name], lambda n=name: self.poll(n), f"{name} status",
                                    wake=self.rainbird_wake if name == RAIN_BIRD else None))
        if self.weather:
            jobs.append(self._every(self.cfg.ecowitt.poll_seconds, self.weather_tick, "weather"))
        jobs.append(self._every(PROGRAM_TICK_SECONDS, self.scheduler.tick, "programs"))
        jobs.append(self._every(PHONE_CARDS_SECONDS, self.update_phones, "phone cards"))
        if self.pump:
            jobs.append(self._every(self.cfg.homeassistant.poll_seconds, self.pump.tick, "pump power"))
        rb = self.cfg.rainbird
        if rb.enabled and not rb.mock and rb.host:
            watch = NetWatch(self.cfg.bridge.log_dir, rb.host)

            async def check_network() -> None:
                self.router_up = (await watch.tick())["router"]
            jobs.append(self._every(60, check_network, "network check"))
        if self.restart:
            from bridge.restart import TICK_SECONDS
            jobs.append(self._every(TICK_SECONDS, self.restart.tick, "Rain Bird restart"))
        if self.ha_linktap:
            self.ha_linktap.start()
        tasks = [asyncio.create_task(j) for j in jobs]
        try:
            await asyncio.gather(*tasks)
        finally:
            for t in tasks:
                t.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            await self.shutdown()


async def check_database(store: Store) -> int:
    """Fail fast on a wrong key rather than retrying forever. Returns the zone count."""
    try:
        return len(await store.zones())
    except StoreError as e:
        if "HTTP 401" in str(e):
            raise ConfigError("Supabase rejected supabase.service_key. Copy the secret key "
                              "(sb_secret_...) from this project's API Keys page again") from e
        raise


def weather_row(r: WeatherReading) -> dict:
    return {
        "Station": r.station, "Observed at": iso(r.observed_at),
        "Temp C": r.temp_c, "RH pct": r.rh_pct, "Dew point C": r.dew_point_c,
        "Wind m/s": r.wind_ms, "Wind gust m/s": r.wind_gust_ms, "Wind dir deg": r.wind_dir_deg,
        "Solar W/m2": r.solar_wm2, "UV index": r.uv_index,
        "Rain rate mm/hr": r.rain_rate_mmhr, "Rain day mm": r.rain_day_mm, "Rain event mm": r.rain_event_mm,
        "Pressure hPa": r.pressure_hpa, "Extra": r.extra or None,
    }
