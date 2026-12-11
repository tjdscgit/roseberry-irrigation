"""Listen-only: print every LinkTap MQTT message for a while. Sends nothing.

    venv\\Scripts\\python.exe tools\\probe_linktap.py [seconds]

Connects to Mosquitto with the [linktap] login in config.toml and subscribes to
/linktap/#. It never publishes, so the gateway and valves can't be affected.
"""

import asyncio
import json
import sys
from datetime import datetime
from pathlib import Path

import aiomqtt

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from bridge import config  # noqa: E402


async def main(seconds: float) -> None:
    lt = config.load().linktap
    async with aiomqtt.Client(lt.mqtt_host, lt.mqtt_port, username=lt.mqtt_username,
                              password=lt.mqtt_password, identifier="irrigation-probe") as client:
        await client.subscribe("/linktap/#")
        print(f"listening for {seconds:g} s ...", flush=True)
        try:
            async with asyncio.timeout(seconds):
                async for msg in client.messages:
                    body = msg.payload.decode(errors="replace")
                    try:
                        body = json.dumps(json.loads(body))
                    except ValueError:
                        pass
                    print(f"{datetime.now():%H:%M:%S} {msg.topic} {body}", flush=True)
        except TimeoutError:
            print("done")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    asyncio.run(main(float(sys.argv[1]) if len(sys.argv) > 1 else 120),
                loop_factory=asyncio.SelectorEventLoop)
