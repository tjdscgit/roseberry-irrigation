"""LinkTap status shared with Home Assistant: read-only sensors over MQTT discovery."""

import json
from datetime import timedelta
from types import SimpleNamespace

from bridge.adapters.linktap import UP_TOPIC, LinkTapMqtt
from bridge.ha_mqtt import BRIDGE_AVAIL, GATEWAY_STATE, HomeAssistantLinkTap
from bridge.models import LINKTAP, ValveRef
from test_core import make_rig
from test_linktap import DEV, GW, REAL, Clock, report

BROKER = SimpleNamespace(mqtt_host="127.0.0.1", mqtt_port=1883, mqtt_username="linktap",
                         mqtt_password="x", gateway_id=GW)


class FakeClient:
    def __init__(self):
        self.published = []

    async def publish(self, topic, payload, qos=0, retain=False):
        self.published.append((topic, payload, retain))


async def linktap_status(msg=REAL):
    a = LinkTapMqtt(SimpleNamespace(gateway_id=GW), silence=timedelta(minutes=10), now=Clock())
    a.connected = True
    a._ensure_listening = lambda: None
    a.handle(UP_TOPIC, msg)
    return await a.status()


async def shared(msg=REAL):
    st = await linktap_status(msg)
    ha = HomeAssistantLinkTap(BROKER)
    ha.update_ok(GW, st.raw["heard_at"], st.sub_devices, lambda v: "Z13 — Nursery")
    return ha


def configs(ha):
    return {t: json.loads(p) for t, p in ha.wanted.items() if t.endswith("/config")}


async def test_only_sensors_never_anything_home_assistant_could_switch():
    ha = await shared()
    cfgs = configs(ha)
    assert len(cfgs) == 11                                       # 2 gateway + 9 valve entities
    assert {t.split("/")[1] for t in cfgs} == {"sensor", "binary_sensor"}
    for c in cfgs.values():
        assert not any("command" in k for k in c), c            # no command_topic of any kind
    names = sorted(c["name"] for c in cfgs.values() if c["device"]["name"] == "Z13 — Nursery")
    assert names == ["Battery", "Flow", "Last seen", "Problem", "Radio link", "Signal",
                     "Time left", "Water this run", "Watering"]
    assert cfgs[next(t for t in cfgs if t.endswith("/watering/config"))]["default_entity_id"] == "binary_sensor.linktap_z13_nursery_watering"


async def test_valve_readings_from_a_real_gateway_report():
    ha = await shared()
    v = json.loads(ha.wanted[f"roseberry/linktap/{DEV}"])
    assert v["watering"] == "OFF" and v["linked"] == "ON" and v["problem"] == "OFF"
    assert v["battery"] == 88 and v["signal"] == 70 and v["flow"] == 0.0 and v["volume"] == 28.73
    assert v["last_seen"]
    assert json.loads(ha.wanted[GATEWAY_STATE])["online"] == "ON"
    assert ha.wanted[f"roseberry/linktap/{DEV}/availability"] == "online"


async def test_watering_and_faults_show():
    ha = await shared(report(is_watering=True, remain_duration=300, speed=6.5, is_clog=True))
    v = json.loads(ha.wanted[f"roseberry/linktap/{DEV}"])
    assert v["watering"] == "ON" and v["remaining"] == 300 and v["flow"] == 6.5
    assert v["problem"] == "ON" and v["faults"] == "clog"


async def test_gateway_silent_shows_offline_and_valve_unavailable():
    ha = await shared()
    heard = json.loads(ha.wanted[GATEWAY_STATE])["heard_at"]
    ha.update_offline(GW)
    assert json.loads(ha.wanted[GATEWAY_STATE]) == {"online": "OFF", "heard_at": heard}
    assert ha.wanted[f"roseberry/linktap/{DEV}/availability"] == "offline"


async def test_everything_retained_and_only_changes_resent():
    ha = await shared()
    c = FakeClient()
    n = await ha.flush(c)
    assert n == len(ha.wanted) and all(retain for _, _, retain in c.published)
    assert await ha.flush(c) == 0                                # nothing changed
    st = await linktap_status(report(battery=60))
    ha.update_ok(GW, st.raw["heard_at"], st.sub_devices, lambda v: "Z13 — Nursery")
    c.published.clear()
    await ha.flush(c)
    assert [t for t, _, _ in c.published] == [f"roseberry/linktap/{DEV}"]


async def test_bridge_offline_will_makes_entities_unavailable():
    ha = await shared()
    for c in configs(ha).values():
        assert {"topic": BRIDGE_AVAIL} in c["availability"] and c["availability_mode"] == "all"


async def test_bridge_poll_feeds_home_assistant_and_marks_it_offline_on_failure():
    rig = make_rig()
    await rig.bridge.startup()
    ha = HomeAssistantLinkTap(BROKER)
    rig.bridge.ha_linktap = ha
    rig.lt.force_watering(ValveRef(LINKTAP, DEV, None), 30)
    await rig.bridge.poll(LINKTAP)
    assert json.loads(ha.wanted[GATEWAY_STATE])["online"] == "ON"
    rig.lt.offline = True
    await rig.bridge.poll(LINKTAP)
    assert json.loads(ha.wanted[GATEWAY_STATE])["online"] == "OFF"
