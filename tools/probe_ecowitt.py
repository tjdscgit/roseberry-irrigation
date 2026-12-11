"""Read-only: fetch one real-time reading from the Ecowitt cloud and print it.

    venv\\Scripts\\python.exe tools\\probe_ecowitt.py

Uses the keys in config.toml. Changes nothing anywhere.
"""

import asyncio
import json
import sys
from pathlib import Path

import aiohttp

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from bridge import config  # noqa: E402
from bridge.adapters.ecowitt import REAL_TIME_URL, request_params  # noqa: E402


async def main() -> None:
    cfg = config.load()
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=20)) as s:
        async with s.get(REAL_TIME_URL, params=request_params(cfg.ecowitt)) as r:
            data = await r.json(content_type=None)
    sys.stdout.reconfigure(encoding="utf-8")   # Windows consoles default to cp1252: no degree signs
    print(json.dumps(data, indent=2, ensure_ascii=False))


asyncio.run(main())
