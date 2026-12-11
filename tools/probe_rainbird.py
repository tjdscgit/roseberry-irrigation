"""Read-only: ask the Rain Bird what it is and what it's doing. Starts and stops nothing.

    venv\\Scripts\\python.exe tools\\probe_rainbird.py

Uses [rainbird] host and password from config.toml. Don't run it while the bridge is
using the real Rain Bird: the LNK2 copes badly with two talkers at once.
"""

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from bridge import config  # noqa: E402
from bridge.adapters.rainbird import RainBirdLocal  # noqa: E402


async def main() -> None:
    rb = RainBirdLocal(config.load().rainbird)
    try:
        for label, fn in [
            ("model", lambda c: c.get_model_and_version()),
            ("available stations", lambda c: c.get_available_stations()),
            ("controller time", lambda c: c.get_current_time()),
        ]:
            print(f"{label}: {await rb._call(label, fn)}", flush=True)
        st = await rb.status()
        print(f"watering now: {[str(v) for v in st.watering] or 'nothing'}")
        print(f"time left (s): {list(st.watering.values()) or '-'}")
        print(f"rain delay (days): {st.rain_delay_days}")
        print(f"extras: {st.raw}")
    finally:
        await rb.close()


asyncio.run(main())
