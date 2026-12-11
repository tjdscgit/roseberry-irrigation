import asyncio
import json
from datetime import datetime, timedelta, timezone

from bridge.core import Run
from bridge.models import LINKTAP, RAIN_BIRD, ValveRef, Zone
from bridge.phones import PhoneCards
from bridge.store import MemoryStore

T0 = datetime(2026, 11, 13, 6, 0, tzinfo=timezone.utc)
Z4 = Zone("z4", "Z4 — Plot D", RAIN_BIRD, station=4)


def setup(pretend=frozenset()):
    store = MemoryStore()
    store.phone_rows = [{"Token": "t1", "Endpoint": "https://ntfy.sh/upABC?up=1"}]
    sent = []

    async def send(endpoint, body):
        sent.append((endpoint, json.loads(body)))
        return 200

    return PhoneCards(store, pretend=pretend, send=send), sent


def run(**kw):
    return Run(Z4.valve, Z4, T0, minutes=20, command_id="c1", requested_by="Taylor", **kw)


def test_start_then_stop_sends_card_then_empty():
    pc, sent = setup()
    asyncio.run(pc.sync([run()], T0))
    asyncio.run(pc.sync([run()], T0 + timedelta(seconds=5)))     # no change: nothing new
    asyncio.run(pc.sync([], T0 + timedelta(minutes=20)))
    assert len(sent) == 2
    card = sent[0][1]["cards"][0]
    assert card["title"] == "Z4 — Plot D" and card["zone"] == "z4"
    assert card["end"] - card["start"] == 20 * 60 * 1000
    assert sent[1][1]["cards"] == []


def test_resends_while_watering_but_not_when_idle():
    pc, sent = setup()
    asyncio.run(pc.sync([], T0))
    asyncio.run(pc.sync([], T0 + timedelta(minutes=30)))
    assert len(sent) == 1
    asyncio.run(pc.sync([run()], T0 + timedelta(minutes=31)))
    asyncio.run(pc.sync([run()], T0 + timedelta(minutes=42)))
    assert len(sent) == 3


def test_pretend_devices_never_reach_phones():
    pc, sent = setup(pretend=frozenset({RAIN_BIRD}))
    asyncio.run(pc.sync([run()], T0))
    assert sent[0][1]["cards"] == []


def test_controller_run_has_no_end_and_phone_error_is_harmless():
    pc, sent = setup()
    lt = Run(ValveRef(LINKTAP, "abc", None), None, T0, confirmed=True, known_start=False)

    async def boom(endpoint, body):
        raise OSError("no network")

    pc.send = boom
    asyncio.run(pc.sync([lt], T0))           # must not raise
    pc.send = lambda e, b: _ok(sent, e, b)
    asyncio.run(pc.sync([lt], T0 + timedelta(minutes=1)))   # tried again a minute later
    card = sent[0][1]["cards"][0]
    assert card["end"] is None and card["start"] is None and card["by"] == "controller"


async def _ok(sent, e, b):
    sent.append((e, json.loads(b)))
    return 200


def refusing_rig(**phones):
    store = MemoryStore()
    store.phone_rows = [{"Token": "t1", "Endpoint": "https://ntfy.sh/upOLD?up=1", "Device": "SM-G996B"},
                        {"Token": "t2", "Endpoint": "https://ntfy.sh/upNEW?up=1", "Device": "Pixel 9"}]
    tries, stuck = [], []

    async def send(endpoint, body):
        tries.append(endpoint)
        return 507 if "OLD" in endpoint else 200

    async def on_stuck(name, why):
        stuck.append((name, why))

    return PhoneCards(store, send=send, on_stuck=on_stuck), tries, stuck


def test_a_refusing_phone_is_tried_less_often_and_the_other_still_gets_cards():
    pc, tries, stuck = refusing_rig()
    for s in range(0, 30 * 60, 6):                         # half an hour of 6-second rounds, watering
        asyncio.run(pc.sync([run()], T0 + timedelta(seconds=s)))
    old = [t for t in tries if "OLD" in t]
    assert len(old) <= 7, len(old)                        # was 300 before: every round
    assert any("NEW" in t for t in tries)
    assert stuck == []


def test_a_phone_refusing_for_a_day_is_reported_once():
    pc, tries, stuck = refusing_rig()
    for m in range(0, 26 * 60, 5):
        asyncio.run(pc.sync([run()], T0 + timedelta(minutes=m)))
    assert stuck == [("SM-G996B", "its push service answered HTTP 507")]


def test_a_blip_only_delays_a_card_a_minute():
    store = MemoryStore()
    store.phone_rows = [{"Token": "t1", "Endpoint": "https://ntfy.sh/upABC?up=1"}]
    answers, sent = [500], []

    async def send(endpoint, body):
        sent.append(json.loads(body))
        return answers.pop(0) if answers else 200

    pc = PhoneCards(store, send=send)
    asyncio.run(pc.sync([run()], T0))
    asyncio.run(pc.sync([run()], T0 + timedelta(seconds=30)))     # still waiting
    asyncio.run(pc.sync([run()], T0 + timedelta(seconds=61)))     # tried again, and taken
    assert len(sent) == 2 and sent[1]["cards"][0]["zone"] == "z4"
    assert not pc.retry_at
