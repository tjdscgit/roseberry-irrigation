"""Shares the LinkTap gateway's and valves' status with Home Assistant, read-only.

Home Assistant only watches (Taylor's decision, 13 Dec 2026): the app and the bridge stay in
charge of water. So this publishes sensors and nothing else. No switch, button or valve
entity, no command topic, and nothing here subscribes to anything Home Assistant sends.

How: MQTT discovery on the Mosquitto broker on the shed PC (the one the LinkTap gateway already
uses). Home Assistant's MQTT integration, pointed at that broker, finds the entities by itself:

  device "LinkTap gateway"   Online (the bridge hears its reports), Last report
  one device per valve       Watering, Radio link, Problem, Battery, Signal, Flow,
  (named after its zone)     Water this run, Time left, Last seen

Everything is retained, so Home Assistant has the latest values straight after it restarts.
If the bridge stops, Mosquitto publishes its "offline" (the MQTT will) and every entity shows
as unavailable; if the gateway goes quiet, the valve entities show as unavailable too, rather
than keep showing stale readings.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Callable
from datetime import datetime

import aiomqtt

from bridge.timeutil import iso

log = logging.getLogger("bridge.ha_mqtt")

DISCOVERY = "homeassistant"
BASE = "roseberry/linktap"
BRIDGE_AVAIL = "roseberry/bridge/ha_status"
GATEWAY_STATE = f"{BASE}/gateway"
RECONNECT_SECONDS = 15
ORIGIN = {"name": "Roseberry irrigation bridge"}


def _valve_state_topic(dev_id: str) -> str:
    return f"{BASE}/{dev_id}"


def _valve_avail_topic(dev_id: str) -> str:
    return f"{BASE}/{dev_id}/availability"


def _onoff(v) -> str:
    return "ON" if v else "OFF"


class HomeAssistantLinkTap:
    """Keeps a set of retained MQTT messages up to date on the broker.

    `update_*` work out what the messages should be; a background task connects to Mosquitto
    and sends only the ones that changed (all of them again after a reconnect)."""

    def __init__(self, section, *, client_factory: Callable[..., aiomqtt.Client] = aiomqtt.Client,
                 identifier: str = "irrigation-bridge-ha"):
        self.section = section            # the [linktap] settings: same broker and login
        self.client_factory = client_factory
        self.identifier = identifier
        self.wanted: dict[str, str] = {}  # topic -> retained payload it should have
        self.sent: dict[str, str] = {}    # what this connection has already published
        self.connected = False
        self.last_error = ""
        self._changed = asyncio.Event()
        self._task: asyncio.Task | None = None
        self._gateway_announced = False
        self._valves_announced: dict[str, str] = {}   # dev_id -> name used in its discovery

    # ------------------------------------------------------------------ what to publish

    def _set(self, topic: str, payload) -> None:
        text = payload if isinstance(payload, str) else json.dumps(payload, sort_keys=True)
        if self.wanted.get(topic) != text:
            self.wanted[topic] = text
            self._changed.set()

    def _avail(self, *extra: str) -> dict:
        topics = [{"topic": BRIDGE_AVAIL}] + [{"topic": t} for t in extra]
        return {"availability": topics, "availability_mode": "all"}

    def _announce_gateway(self, gateway_id: str) -> None:
        if self._gateway_announced:
            return
        device = {"identifiers": [f"linktap_gw_{gateway_id}"], "name": "LinkTap gateway",
                  "manufacturer": "LinkTap", "model": "Gateway"}
        uid = f"roseberry_linktap_gw_{gateway_id}"
        self._set(f"{DISCOVERY}/binary_sensor/{uid}/online/config", {
            "name": "Online", "unique_id": f"{uid}_online", "default_entity_id": "binary_sensor.linktap_gateway_online",
            "device_class": "connectivity", "state_topic": GATEWAY_STATE,
            "value_template": "{{ value_json.online }}", "device": device, "origin": ORIGIN,
            **self._avail()})
        self._set(f"{DISCOVERY}/sensor/{uid}/heard/config", {
            "name": "Last report", "unique_id": f"{uid}_heard", "default_entity_id": "sensor.linktap_gateway_last_report",
            "device_class": "timestamp", "state_topic": GATEWAY_STATE,
            "value_template": "{{ value_json.heard_at }}", "device": device, "origin": ORIGIN,
            "entity_category": "diagnostic", **self._avail()})
        self._gateway_announced = True

    def _announce_valve(self, gateway_id: str, dev_id: str, name: str) -> None:
        if self._valves_announced.get(dev_id) == name:
            return
        uid = f"roseberry_linktap_{dev_id}"
        slug = "linktap_" + "_".join("".join(c if c.isalnum() else " " for c in name.lower()).split())
        device = {"identifiers": [f"linktap_{dev_id}"], "name": name, "manufacturer": "LinkTap",
                  "model": "Valve", "via_device": f"linktap_gw_{gateway_id}"}
        state, avail = _valve_state_topic(dev_id), self._avail(_valve_avail_topic(dev_id))

        def entity(component: str, key: str, label: str, template: str, **more) -> None:
            self._set(f"{DISCOVERY}/{component}/{uid}/{key}/config", {
                "name": label, "unique_id": f"{uid}_{key}", "default_entity_id": f"{component}.{slug}_{key}",
                "state_topic": state, "value_template": template, "device": device,
                "origin": ORIGIN, **avail, **more})

        entity("binary_sensor", "watering", "Watering", "{{ value_json.watering }}",
               device_class="running", icon="mdi:water")
        entity("binary_sensor", "linked", "Radio link", "{{ value_json.linked }}",
               device_class="connectivity", entity_category="diagnostic")
        entity("binary_sensor", "problem", "Problem", "{{ value_json.problem }}", device_class="problem",
               json_attributes_topic=state, json_attributes_template="{{ {'faults': value_json.faults} | tojson }}")
        entity("sensor", "battery", "Battery", "{{ value_json.battery }}", device_class="battery",
               unit_of_measurement="%", state_class="measurement", entity_category="diagnostic")
        entity("sensor", "signal", "Signal", "{{ value_json.signal }}", unit_of_measurement="%",
               state_class="measurement", icon="mdi:signal", entity_category="diagnostic")
        entity("sensor", "flow", "Flow", "{{ value_json.flow }}", unit_of_measurement="L/min",
               device_class="volume_flow_rate", state_class="measurement")
        entity("sensor", "volume", "Water this run", "{{ value_json.volume }}", unit_of_measurement="L",
               device_class="water", state_class="total_increasing")
        entity("sensor", "remaining", "Time left", "{{ value_json.remaining }}", unit_of_measurement="s",
               device_class="duration")
        entity("sensor", "seen", "Last seen", "{{ value_json.last_seen }}", device_class="timestamp",
               entity_category="diagnostic")
        self._valves_announced[dev_id] = name

    def update_ok(self, gateway_id: str, heard_at: str | None, valves: dict[str, dict],
                  name_for: Callable[[dict], str]) -> None:
        """The gateway is reporting. `valves` is ControllerStatus.sub_devices from LinkTapMqtt."""
        gw = gateway_id or "gateway"
        self._announce_gateway(gw)
        self._set(GATEWAY_STATE, {"online": "ON", "heard_at": heard_at})
        for dev_id, v in valves.items():
            self._announce_valve(gw, dev_id, name_for(v))
            raw = v.get("raw") or {}
            seen: datetime | None = v.get("last_seen")
            self._set(_valve_state_topic(dev_id), {
                "watering": _onoff(v.get("watering")),
                "linked": _onoff(v.get("online")),
                "problem": _onoff(v.get("faults")),
                "faults": ", ".join(v.get("faults") or []) or "none",
                "battery": v.get("battery_pct"),
                "signal": v.get("signal_pct"),
                "flow": _num(raw.get("speed")),
                "volume": _num(raw.get("volume")),
                "remaining": v.get("remaining_s") or 0,
                "last_seen": iso(seen) if seen else None,
            })
            self._set(_valve_avail_topic(dev_id), "online")

    def update_offline(self, gateway_id: str) -> None:
        """The bridge can't hear the gateway: show it offline and its valves unavailable."""
        gw = gateway_id or "gateway"
        self._announce_gateway(gw)
        last = json.loads(self.wanted.get(GATEWAY_STATE, "{}"))
        self._set(GATEWAY_STATE, {"online": "OFF", "heard_at": last.get("heard_at")})
        for dev_id in self._valves_announced:
            self._set(_valve_avail_topic(dev_id), "offline")

    # ------------------------------------------------------------------ sending

    def start(self) -> None:
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._run())

    async def _run(self) -> None:
        s = self.section
        while True:
            try:
                will = aiomqtt.Will(BRIDGE_AVAIL, "offline", qos=1, retain=True)
                async with self.client_factory(s.mqtt_host, s.mqtt_port, username=s.mqtt_username,
                                               password=s.mqtt_password, identifier=self.identifier,
                                               will=will) as client:
                    self.sent = {}
                    await client.publish(BRIDGE_AVAIL, "online", qos=1, retain=True)
                    if not self.connected:
                        log.info("sharing LinkTap status with Home Assistant via %s:%s (read-only)",
                                 s.mqtt_host, s.mqtt_port)
                    self.connected, self.last_error = True, ""
                    while True:
                        self._changed.clear()
                        await self.flush(client)
                        await self._changed.wait()
            except asyncio.CancelledError:
                raise
            except aiomqtt.MqttError as e:
                if self.connected or self.last_error != str(e):
                    log.warning("can't share LinkTap status with Home Assistant: %s (retrying every %d s)",
                                e, RECONNECT_SECONDS)
                self.connected, self.last_error = False, str(e)
            await asyncio.sleep(RECONNECT_SECONDS)

    async def flush(self, client) -> int:
        """Publish every message that changed since this connection last sent it."""
        n = 0
        for topic, payload in list(self.wanted.items()):
            if self.sent.get(topic) != payload:
                await client.publish(topic, payload, qos=1, retain=True)
                self.sent[topic] = payload
                n += 1
        return n

    async def close(self) -> None:
        """On a clean shutdown: say "offline" (so entities show unavailable) and disconnect."""
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):
                pass
        if not self.connected:
            return
        s = self.section
        try:
            async with self.client_factory(s.mqtt_host, s.mqtt_port, username=s.mqtt_username,
                                           password=s.mqtt_password, identifier=self.identifier) as client:
                await client.publish(BRIDGE_AVAIL, "offline", qos=1, retain=True)
        except Exception as e:
            log.debug("couldn't say offline to Home Assistant: %s", e)


def _num(value) -> float | None:
    try:
        return None if value is None else float(value)
    except (TypeError, ValueError):
        return None
