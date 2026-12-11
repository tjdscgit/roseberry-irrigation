"""LinkTap gateway over MQTT (Mosquitto on this PC), "Regular MQTT Broker" mode.

Topics, as set on the gateway's admin page:
  /linktap/up_cmd        gateway -> us: status reports (cmd 3), sent on every change and
                         every ~2 minutes otherwise
  /linktap/down_cmd      us -> gateway: commands
  /linktap/down_cmd_ack  gateway -> us: the answer to each command, {"cmd":..,"gw_id":..,"ret":..}
Nothing the gateway sends needs a reply from us (/linktap/up_cmd_ack is optional and unused).

Commands, from LinkTap's Gateway MQTT Client Integration guide V2.1 (topics, replies) and
the message format shared by its local HTTP API, as used by the open-source integrations
sh00t2kill/linktap_local_http_component and LM1LC3N7/gladys-linktap:
  start: {"cmd":6,"gw_id":..,"dev_id":..,"duration":<seconds>}  (the valve stops itself)
  stop:  {"cmd":7,"gw_id":..,"dev_id":..}
  ret:   0 ok, 1 format, 2 unsupported, 3 wrong gateway, 4/5 unknown valve,
         6 gateway internal error, 7 conflicts with the watering plan, 8 busy, 9 bad parameter

Control is off unless [linktap] control = true. LinkTap warns not to start/stop the same
valve from its app and from MQTT at the same time.

Seen from the farm's gateway (31/10/2026): cmd 3 status reports, e.g.
  {"cmd":3,"gw_id":"...","dev_stat":[{"dev_id":"...","is_rf_linked":true,"is_watering":false,
   "remain_duration":0,"total_duration":120,"battery":88,"signal":70,"volume":28.73,
   "is_leak":false,"is_clog":false,"is_fall":false,"is_broken":false,"is_cutoff":false,...}]}
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta

import aiomqtt

from bridge.adapters.base import DeviceError, DeviceOffline, DeviceWarmingUp
from bridge.models import LINKTAP, ControllerStatus, ValveRef
from bridge.timeutil import iso, utcnow

log = logging.getLogger("bridge.linktap")

UP_TOPIC = "/linktap/up_cmd"
DOWN_TOPIC = "/linktap/down_cmd"
DOWN_ACK_TOPIC = "/linktap/down_cmd_ack"
START_CMD, STOP_CMD = 6, 7
FAULT_FLAGS = {"is_leak": "leak", "is_clog": "clog", "is_fall": "fallen over",
               "is_broken": "broken", "is_cutoff": "water cut off"}
RET = {1: "message format error", 2: "command not supported", 3: "gateway id doesn't match",
       4: "valve id error", 5: "valve not found", 6: "gateway internal error",
       7: "it conflicts with the valve's own watering plan", 8: "gateway busy", 9: "bad parameter"}
BUSY = {6, 8}
RECONNECT_SECONDS = 10
ACK_SECONDS = 10


class LinkTapMqtt:
    controller = LINKTAP
    # Radio to the valve takes a few seconds, so check a little more patiently than the Rain Bird.
    verify_delays = (3, 6, 12)

    def __init__(self, section, *, silence: timedelta, now: Callable[[], datetime] = utcnow,
                 sleep: Callable[[float], Awaitable[None]] = asyncio.sleep, ack_seconds: float = ACK_SECONDS):
        self.section = section
        self.can_control = bool(getattr(section, "control", False))
        self.silence = silence          # no message for this long = gateway offline
        self.now = now
        self.sleep = sleep
        self.ack_seconds = ack_seconds
        self.valves: dict[str, dict] = {}   # dev_id -> latest dev_stat entry
        self.valve_seen: dict[str, datetime] = {}
        self.heard_at: datetime | None = None
        self.started_at: datetime | None = None
        self.connected = False
        self.last_error = ""
        self._task: asyncio.Task | None = None
        self._client: aiomqtt.Client | None = None
        self._send_lock = asyncio.Lock()          # one command in flight, as the gateway expects
        self._waiting: asyncio.Future | None = None

    # ------------------------------------------------------------------ listening

    def handle(self, topic: str, payload: bytes) -> None:
        """One MQTT message from the gateway. Public so tests can feed it real messages."""
        if topic not in (UP_TOPIC, DOWN_ACK_TOPIC):
            return
        try:
            msg = json.loads(payload)
        except ValueError:
            log.warning("LinkTap sent something that isn't JSON: %r", payload[:200])
            return
        if not isinstance(msg, dict):
            return
        if self.section.gateway_id and msg.get("gw_id") != self.section.gateway_id:
            return   # someone else's gateway on the same broker
        if topic == DOWN_ACK_TOPIC:
            if self._waiting is not None and not self._waiting.done():
                self._waiting.set_result(msg)
            return
        now = self.now()
        self.heard_at = now
        if msg.get("cmd") == 3:
            for d in msg.get("dev_stat") or []:
                if isinstance(d, dict) and d.get("dev_id"):
                    self.valves[d["dev_id"]] = d
                    self.valve_seen[d["dev_id"]] = now
        else:
            log.debug("LinkTap cmd %s: %s", msg.get("cmd"), msg)

    async def _listen(self) -> None:
        s = self.section
        while True:
            try:
                async with aiomqtt.Client(s.mqtt_host, s.mqtt_port, username=s.mqtt_username,
                                          password=s.mqtt_password, identifier="irrigation-bridge") as client:
                    await client.subscribe(UP_TOPIC)
                    await client.subscribe(DOWN_ACK_TOPIC)
                    self._client = client
                    self.connected, self.last_error = True, ""
                    log.info("connected to the LinkTap gateway via %s:%s (control %s)",
                             s.mqtt_host, s.mqtt_port, "on" if self.can_control else "off")
                    async for m in client.messages:
                        self.handle(str(m.topic), m.payload)
            except asyncio.CancelledError:
                raise
            except aiomqtt.MqttError as e:
                if self.connected or self.last_error != str(e):
                    log.warning("lost Mosquitto connection: %s (retrying every %d s)", e, RECONNECT_SECONDS)
                self.connected, self.last_error = False, str(e)
            finally:
                self._client = None
            await asyncio.sleep(RECONNECT_SECONDS)

    def _ensure_listening(self) -> None:
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._listen())

    # ------------------------------------------------------------------ status

    async def status(self) -> ControllerStatus:
        self._ensure_listening()
        if self.started_at is None:
            self.started_at = self.now()
        # The gateway only reports every couple of minutes, so a fresh start is "waiting",
        # not "offline", until a whole silence period has passed without a word.
        waiting = self.now() - self.started_at < self.silence
        if not self.connected:
            why = f"not connected to Mosquitto{': ' + self.last_error if self.last_error else ''}"
            raise (DeviceWarmingUp if waiting and not self.last_error else DeviceOffline)(why)
        if self.heard_at is None:
            if waiting:
                raise DeviceWarmingUp("waiting for the LinkTap gateway's first report")
            raise DeviceOffline("nothing heard from the LinkTap gateway since the bridge started")
        quiet = self.now() - self.heard_at
        if quiet > self.silence:
            raise DeviceOffline(f"nothing heard from the LinkTap gateway for {quiet.total_seconds() / 60:.0f} min")

        watering, valves = {}, {}
        for dev_id, d in self.valves.items():
            ref = ValveRef(LINKTAP, dev_id, None)
            if d.get("is_watering"):
                watering[ref] = _num(d.get("remain_duration"))
            valves[dev_id] = {
                "valve": ref,
                "online": bool(d.get("is_rf_linked")),
                "watering": bool(d.get("is_watering")),
                "remaining_s": _num(d.get("remain_duration")) if d.get("is_watering") else None,
                "battery_pct": _num(d.get("battery")),
                "signal_pct": _num(d.get("signal")),
                "faults": [name for flag, name in FAULT_FLAGS.items() if d.get(flag)],
                "last_seen": self.valve_seen.get(dev_id),
                "raw": d,
            }
        return ControllerStatus(online=True, watering=watering, sub_devices=valves,
                                raw={"gateway_id": self.section.gateway_id, "heard_at": iso(self.heard_at)})

    # ------------------------------------------------------------------ control

    async def _send(self, body: dict, what: str) -> None:
        if not self.can_control:
            raise DeviceError("LinkTap is watch-only ([linktap] control = false in config.toml)")
        for attempt in (1, 2):
            async with self._send_lock:
                client = self._client
                if client is None or not self.connected:
                    raise DeviceOffline("not connected to Mosquitto")
                self._waiting = asyncio.get_running_loop().create_future()
                try:
                    log.info("LinkTap: %s", what)
                    await client.publish(DOWN_TOPIC, json.dumps(body), qos=1)
                    try:
                        reply = await asyncio.wait_for(self._waiting, self.ack_seconds)
                    except TimeoutError:
                        # The answer topic is optional on the gateway; the bridge confirms
                        # with the valve's own status next, so this isn't a failure by itself.
                        log.warning("no answer from the LinkTap gateway to %s; checking the valve instead", what)
                        return
                except aiomqtt.MqttError as e:
                    raise DeviceOffline(f"couldn't send to Mosquitto: {e}") from e
                finally:
                    self._waiting = None
            ret = reply.get("ret")
            if ret in (0, None):
                return
            if ret in BUSY and attempt == 1:
                await self.sleep(3)
                continue
            raise DeviceError(f"the LinkTap gateway refused to {what}: {RET.get(ret, f'error {ret}')}")

    def _dev(self, valve: ValveRef) -> str:
        if valve.controller != LINKTAP or not valve.device_id:
            raise DeviceError(f"{valve} isn't a LinkTap valve")
        if valve.station is not None:
            # 4-zone ValveLinkers: wait to see how they report before driving their outlets.
            raise DeviceError("multi-outlet LinkTap controllers aren't supported yet")
        return valve.device_id

    async def start(self, valve: ValveRef, minutes: float) -> None:
        dev = self._dev(valve)
        seconds = int(round(minutes * 60))
        if not 3 <= seconds <= 86340:
            raise DeviceError(f"a LinkTap run must be 3 s to 23 h 59 min, not {seconds} s")
        await self._send({"cmd": START_CMD, "gw_id": self.section.gateway_id, "dev_id": dev,
                          "duration": seconds}, f"start {dev} for {seconds} s")

    async def stop(self, valve: ValveRef) -> None:
        dev = self._dev(valve)
        await self._send({"cmd": STOP_CMD, "gw_id": self.section.gateway_id, "dev_id": dev}, f"stop {dev}")

    async def stop_all(self) -> None:
        """The gateway has no "stop everything", so stop each valve that reports watering."""
        for dev_id, d in list(self.valves.items()):
            if d.get("is_watering"):
                await self.stop(ValveRef(LINKTAP, dev_id, None))

    async def close(self) -> None:
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):
                pass


def _num(value) -> float | None:
    try:
        return None if value is None else float(value)
    except (TypeError, ValueError):
        return None
