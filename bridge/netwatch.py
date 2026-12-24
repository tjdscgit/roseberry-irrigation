"""Ping the farm network once a minute, to find out what drops when the Rain Bird does.

Writes logs/network.csv: time, then 1/0 per host. When the Rain Bird goes offline,
the router and extender columns show whether the shed PC's WiFi, the extender or only
the LNK2 went missing. A diagnostic: nothing reads the file but people. The router's result also
tells the bridge not to restart the Rain Bird when it's the WiFi that is down.
"""

from __future__ import annotations

import asyncio
import subprocess
from datetime import datetime
from pathlib import Path

# The extender (10.1.1.133) was found 01/11/2026 by its login page and its MAC prefix,
# which matches the one it gives the Rain Bird.
HOSTS = {"router": "10.1.1.1", "extender": "10.1.1.133"}


def _ping(host: str) -> bool:
    proc = subprocess.run(["ping", "-n", "1", "-w", "2000", host], capture_output=True,
                          timeout=10, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    # Windows ping exits 0 on "Destination host unreachable" too; only a TTL line is a reply.
    return proc.returncode == 0 and b"TTL=" in proc.stdout


async def ping(host: str) -> bool:
    # In a thread: the bridge's selector event loop can't run subprocesses on Windows.
    return await asyncio.to_thread(_ping, host)


class NetWatch:
    def __init__(self, log_dir: str, rainbird_host: str):
        self.hosts = {**HOSTS, "rainbird": rainbird_host}
        self.path = Path(log_dir) / "network.csv"

    async def tick(self) -> dict[str, bool]:
        """Ping each host once, write the line, and return which answered."""
        results = await asyncio.gather(*(ping(h) for h in self.hosts.values()))
        new = not self.path.exists()
        with self.path.open("a", encoding="utf-8") as fh:
            if new:
                fh.write("time," + ",".join(self.hosts) + "\n")
            fh.write(datetime.now().strftime("%Y-%m-%d %H:%M:%S") + ","
                     + ",".join("1" if r else "0" for r in results) + "\n")
        return dict(zip(self.hosts, results))
