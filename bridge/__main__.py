"""Entry point.

    venv\\Scripts\\python.exe -m bridge            run the bridge (Ctrl+C to stop)
    venv\\Scripts\\python.exe -m bridge --check    check config.toml and exit
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import socket
import sys

from bridge import __version__, config, log
from datetime import timedelta

from bridge.adapters.ecowitt import EcowittCloud
from bridge.adapters.linktap import LinkTapMqtt
from bridge.adapters.rainbird import RainBirdLocal
from bridge.adapters.mock import MockValveController, MockWeather
from bridge.alerts import Alerts, LogNotifier, NtfyNotifier
from bridge.core import ECOWITT, Bridge, check_database
from bridge.models import LINKTAP, RAIN_BIRD
from bridge.ha_mqtt import HomeAssistantLinkTap
from bridge.pump import HomeAssistantFlow, HomeAssistantPump
from bridge.restart import HomeAssistantPlug
from bridge.store import StoreError, SupabaseStore

logger = logging.getLogger("bridge")

# How long the LinkTap gateway may stay silent before it counts as offline. It reports
# every 1 min 51 s (measured 31/10/2026), so this is about five missed reports.
LINKTAP_SILENCE = timedelta(minutes=10)


# Only one bridge may run at a time: two copies kick each other off Mosquitto and could
# both act on the same command (04/11/2026). The running bridge holds this local port.
SINGLE_INSTANCE_PORT = 47391


def claim_single_instance(port: int = SINGLE_INSTANCE_PORT) -> socket.socket | None:
    """Returns a socket to keep open while running, or None if another bridge holds it."""
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):   # Windows: no sharing, even across users
        s.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
    try:
        s.bind(("127.0.0.1", port))
        s.listen(1)
    except OSError:
        s.close()
        return None
    return s


def build(cfg: config.Config) -> Bridge:
    pretend = set()
    controllers = {}
    if cfg.rainbird.enabled:
        if cfg.rainbird.mock:
            controllers[RAIN_BIRD] = MockValveController(RAIN_BIRD, max_concurrent=1)
            pretend.add(RAIN_BIRD)
        else:
            controllers[RAIN_BIRD] = RainBirdLocal(cfg.rainbird)
    if cfg.linktap.enabled:
        if cfg.linktap.mock:
            controllers[LINKTAP] = MockValveController(LINKTAP, max_concurrent=10)
            pretend.add(LINKTAP)
        else:
            # Watch-only: it listens to the gateway and never sends anything.
            controllers[LINKTAP] = LinkTapMqtt(cfg.linktap, silence=LINKTAP_SILENCE)
    weather = None
    if cfg.ecowitt.enabled:
        if cfg.ecowitt.mock:
            weather = MockWeather(station="MOCK")
            pretend.add(ECOWITT)
        else:
            weather = EcowittCloud(cfg.ecowitt)

    store = SupabaseStore(cfg.supabase.url, cfg.supabase.service_key)
    notifier = (NtfyNotifier(cfg.alerts.ntfy_server, cfg.alerts.ntfy_topic, cfg.alerts.ntfy_token)
                if cfg.alerts.ntfy_topic else LogNotifier())
    alerts = Alerts(store, notifier)
    ha = cfg.homeassistant
    pump = HomeAssistantPump(ha) if ha.enabled and ha.token and ha.power_entity else None
    flow = HomeAssistantFlow(pump, ha.esybox_prefix) if pump and ha.esybox_prefix else None
    plug = None
    if ha.rainbird_switch and ha.token:
        if RAIN_BIRD in controllers and RAIN_BIRD not in pretend:
            plug = HomeAssistantPlug(ha)
        else:
            logger.warning("homeassistant.rainbird_switch is set, but the Rain Bird is pretend or off: not used")
    share = None
    if ha.share_linktap:
        if LINKTAP in controllers and LINKTAP not in pretend:
            share = HomeAssistantLinkTap(cfg.linktap)
        else:
            logger.warning("homeassistant.share_linktap is on, but the LinkTap is pretend or off: nothing shared")
    return Bridge(cfg, store, controllers, weather, alerts, pretend=frozenset(pretend), pump=pump, flow=flow,
                  rainbird_plug=plug, ha_linktap=share)


async def check_supabase(cfg: config.Config) -> int:
    store = SupabaseStore(cfg.supabase.url, cfg.supabase.service_key, attempts=1)
    try:
        return await check_database(store)
    finally:
        await store.close()


async def run(cfg: config.Config, run_for: float | None) -> None:
    bridge = build(cfg)
    try:
        if run_for:
            try:
                await asyncio.wait_for(bridge.run_forever(), timeout=run_for)
            except TimeoutError:
                logger.info("--run-for %g s finished", run_for)
        else:
            await bridge.run_forever()
    finally:
        for ctl in bridge.controllers.values():
            await ctl.close()
        if bridge.weather:
            await bridge.weather.close()
        if bridge.pump:
            await bridge.pump.reader.close()
        if bridge.restart:
            await bridge.restart.plug.close()
        if bridge.ha_linktap:
            await bridge.ha_linktap.close()
        await bridge.store.close()


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="bridge", description="Roseberry irrigation bridge")
    ap.add_argument("--config", default=str(config.DEFAULT_PATH), help="path to config.toml")
    ap.add_argument("--check", action="store_true", help="check config.toml and exit")
    ap.add_argument("--run-for", type=float, metavar="SECONDS", help="stop after this long (for testing)")
    args = ap.parse_args(argv)

    try:
        cfg = config.load(args.config)
    except config.ConfigError as e:
        print(f"Config problem: {e}", file=sys.stderr)
        return 2

    guard = None
    if not args.check:
        guard = claim_single_instance()
        if guard is None:
            print("The bridge is already running in another window. Use that one, or close it "
                  "first (Task Manager > Details > python.exe) and then start it again.",
                  file=sys.stderr)
            return 3

    log_path = log.setup(cfg.bridge.log_dir, cfg.secrets(), to_file=not args.check)
    logger.info("bridge %s (dry_run=%s), logging to %s", __version__, cfg.bridge.dry_run, log_path)
    for w in cfg.warnings():
        logger.warning(w)
    if not cfg.supabase.service_key:
        logger.error("supabase.service_key is blank; can't run without the database")
        return 2

    # aiomqtt (LinkTap) needs the selector event loop on Windows.
    loop_factory = asyncio.SelectorEventLoop if sys.platform == "win32" else None
    if args.check:
        try:
            zones = asyncio.run(check_supabase(cfg), loop_factory=loop_factory)
        except (config.ConfigError, StoreError) as e:
            logger.error("%s", e)
            return 2
        logger.info("config OK; Supabase key works (%d zones)", zones)
        return 0
    try:
        asyncio.run(run(cfg, args.run_for), loop_factory=loop_factory)
    except KeyboardInterrupt:
        logger.info("stopped with Ctrl+C")
    except config.ConfigError as e:
        logger.error("%s", e)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
