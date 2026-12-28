"""Load and check config.toml.

Every setting has a default in the dataclasses below, so config.toml only has
to hold what differs. Unknown keys are an error rather than silently ignored:
a misspelt `max_run_minute` must not leave the real cap at its default.
"""

from __future__ import annotations

import tomllib
from dataclasses import dataclass, field, fields
from pathlib import Path

DEFAULT_PATH = Path(__file__).resolve().parent.parent / "config.toml"


class ConfigError(Exception):
    pass


def secret(default: str = ""):
    # Kept out of repr() so a config object can never leak a password into a log line.
    return field(default=default, repr=False, metadata={"secret": True})


@dataclass(frozen=True)
class BridgeSection:
    dry_run: bool = True
    heartbeat_seconds: int = 60
    log_dir: str = "C:/irrigation/logs"


@dataclass(frozen=True)
class SafetySection:
    max_run_minutes: float = 120
    command_expiry_seconds: int = 120
    # Only runs the bridge started itself; the controllers' own schedules are left alone.
    stop_own_runs_on_startup: bool = True
    stop_own_runs_on_shutdown: bool = True


@dataclass(frozen=True)
class SupabaseSection:
    url: str = ""
    service_key: str = secret()
    poll_seconds: int = 10


@dataclass(frozen=True)
class RainBirdSection:
    enabled: bool = True
    mock: bool = True   # pretend device until switched off deliberately
    # Stations the bridge lets run at the same time. 1 = one after another (safe default).
    # Raise only after checking the pump can feed them together.
    stations_at_once: int = 1
    host: str = ""
    password: str = secret()
    poll_seconds: int = 120
    timeout_seconds: int = 10
    retries: int = 3


@dataclass(frozen=True)
class LinkTapSection:
    enabled: bool = True
    mock: bool = True
    control: bool = False   # False = watch-only: the bridge never sends the gateway a command
    mqtt_host: str = "127.0.0.1"
    mqtt_port: int = 1883
    mqtt_username: str = "linktap"
    mqtt_password: str = secret()
    gateway_id: str = ""


@dataclass(frozen=True)
class EcowittSection:
    enabled: bool = True
    mock: bool = True
    application_key: str = secret()
    api_key: str = secret()
    mac: str = ""
    poll_seconds: int = 120
    store_every_minutes: int = 10


@dataclass(frozen=True)
class ProgramsSection:
    # Off until tested on site: with it off, programs can be set up in the app but never run.
    enabled: bool = False
    data_dir: str = "C:/irrigation/data"   # the shed PC's copy of the programs, and what has run


@dataclass(frozen=True)
class AlertsSection:
    ntfy_server: str = "https://ntfy.sh"
    ntfy_topic: str = secret()  # anyone who knows a public ntfy topic can read it
    ntfy_token: str = secret()
    watchdog_url: str = secret()
    watchdog_secret: str = secret()
    watchdog_minutes: int = 15


@dataclass(frozen=True)
class HomeAssistantSection:
    # The pump's power, from the Meross plug through Home Assistant. Watch-only: never switches the pump.
    enabled: bool = False
    url: str = "http://127.0.0.1:8123"
    token: str = secret()             # a long-lived access token made in Home Assistant
    power_entity: str = "sensor.irrigation_pump_power"
    switch_entity: str = "switch.irrigation_pump"   # blank = don't read the plug's on/off
    poll_seconds: int = 30
    running_watts: int = 50           # at or above this, the pump is running
    no_power_minutes: int = 3         # a zone on this long with the pump not running: alert
    # The EsyBox's own entities (DAB Pumps integration), for the end-of-cycle water report
    # (bridge/flow.py): everything before "_vf_flowliter". Blank = no report. Needs `enabled`.
    esybox_prefix: str = ""
    idle_alert_minutes: int = 90      # pump running this long with no zone on: alert (0 = never)
    pump_controllers: str = "Rain Bird"   # controllers whose zones the pump feeds, comma separated
    # The Rain Bird's own plug, turned off and on when it stops answering (bridge/restart.py).
    # Blank = never. Works without `enabled`; needs the token.
    rainbird_switch: str = ""
    rainbird_restart_minutes: int = 10    # no answer for this long: restart it
    rainbird_restart_gap_minutes: int = 60   # at least this long between restarts
    # Publish the LinkTap gateway's and valves' status to Home Assistant over MQTT (sensors only,
    # never a switch). Works without `enabled`; needs the real LinkTap (bridge/ha_mqtt.py).
    share_linktap: bool = False


@dataclass(frozen=True)
class Config:
    bridge: BridgeSection = field(default_factory=BridgeSection)
    safety: SafetySection = field(default_factory=SafetySection)
    supabase: SupabaseSection = field(default_factory=SupabaseSection)
    rainbird: RainBirdSection = field(default_factory=RainBirdSection)
    linktap: LinkTapSection = field(default_factory=LinkTapSection)
    ecowitt: EcowittSection = field(default_factory=EcowittSection)
    programs: ProgramsSection = field(default_factory=ProgramsSection)
    alerts: AlertsSection = field(default_factory=AlertsSection)
    homeassistant: HomeAssistantSection = field(default_factory=HomeAssistantSection)

    def secrets(self) -> list[str]:
        """Every non-blank secret value, for scrubbing from log output."""
        out = []
        for f in fields(self):
            section = getattr(self, f.name)
            for sf in fields(section):
                value = getattr(section, sf.name)
                if sf.metadata.get("secret") and value:
                    out.append(value)
        return out

    def warnings(self) -> list[str]:
        """Things that are allowed but probably not what you want yet."""
        out = []
        if not self.supabase.service_key:
            out.append("supabase.service_key is blank: the bridge can't read or write the planner database")
        rb, lt, ew = self.rainbird, self.linktap, self.ecowitt
        if rb.enabled and not rb.mock and not rb.password:
            out.append("rainbird.password is blank but the real Rain Bird is switched on")
        if lt.enabled and not lt.mock and not lt.mqtt_password:
            out.append("linktap.mqtt_password is blank but the real LinkTap is switched on")
        if ew.enabled and not ew.mock and not (ew.application_key and ew.api_key):
            out.append("ecowitt keys are blank but the real Ecowitt is switched on")
        if self.homeassistant.enabled and not self.homeassistant.token:
            out.append("homeassistant.token is blank: the pump's power can't be read")
        if self.homeassistant.rainbird_switch and not self.homeassistant.token:
            out.append("homeassistant.token is blank: the Rain Bird can't be restarted at its plug")
        if not self.alerts.ntfy_topic:
            out.append("alerts.ntfy_topic is blank: no alerts will reach your phone")
        return out


# (section, key) -> (lowest, highest) allowed
_RANGES = {
    ("bridge", "heartbeat_seconds"): (10, 600),
    ("safety", "max_run_minutes"): (1, 240),
    ("safety", "command_expiry_seconds"): (30, 600),
    ("supabase", "poll_seconds"): (2, 300),
    ("rainbird", "poll_seconds"): (30, 600),   # the LNK2 is fragile: never poll faster than 30 s
    ("rainbird", "timeout_seconds"): (2, 60),
    ("rainbird", "retries"): (1, 10),
    ("rainbird", "stations_at_once"): (1, 4),
    ("linktap", "mqtt_port"): (1, 65535),
    ("ecowitt", "poll_seconds"): (60, 900),
    ("ecowitt", "store_every_minutes"): (1, 60),
    ("alerts", "watchdog_minutes"): (1, 60),
    ("homeassistant", "poll_seconds"): (10, 300),
    ("homeassistant", "running_watts"): (5, 2000),
    ("homeassistant", "no_power_minutes"): (1, 30),
    ("homeassistant", "idle_alert_minutes"): (0, 1440),
    ("homeassistant", "rainbird_restart_minutes"): (5, 240),
    ("homeassistant", "rainbird_restart_gap_minutes"): (30, 1440),
}


def _build_section(name: str, cls, raw: dict):
    if not isinstance(raw, dict):
        raise ConfigError(f"[{name}] must be a section")
    known = {f.name: f for f in fields(cls)}
    unknown = set(raw) - set(known)
    if unknown:
        raise ConfigError(f"[{name}] has unknown setting(s): {', '.join(sorted(unknown))}")
    values = {}
    for key, value in raw.items():
        want = known[key].type
        if want == "bool":
            ok = isinstance(value, bool)
        elif want == "int":
            ok = isinstance(value, int) and not isinstance(value, bool)
        elif want == "float":
            ok = isinstance(value, (int, float)) and not isinstance(value, bool)
        else:
            ok = isinstance(value, str)
        if not ok:
            raise ConfigError(f"{name}.{key} should be {want}, got {value!r}")
        bounds = _RANGES.get((name, key))
        if bounds and not bounds[0] <= value <= bounds[1]:
            raise ConfigError(f"{name}.{key} = {value} is outside {bounds[0]}–{bounds[1]}")
        values[key] = value
    return cls(**values)


def parse(raw: dict) -> Config:
    known = {f.name: f for f in fields(Config)}
    unknown = set(raw) - set(known)
    if unknown:
        raise ConfigError(f"unknown section(s): {', '.join(sorted(unknown))}")
    sections = {}
    for name, f in known.items():
        cls = f.default_factory
        sections[name] = _build_section(name, cls, raw.get(name, {}))
    ha = sections["homeassistant"]
    if ha.esybox_prefix and not ha.esybox_prefix.startswith("sensor."):
        raise ConfigError("homeassistant.esybox_prefix should look like sensor.esyboxv2_abc12")
    if ha.rainbird_switch:
        if not ha.rainbird_switch.startswith("switch."):
            raise ConfigError("homeassistant.rainbird_switch should look like switch.rain_bird")
        # Mixing the two up would switch the pump off whenever the Rain Bird dropped out.
        if ha.rainbird_switch in (ha.switch_entity, ha.power_entity.replace("sensor.", "switch.", 1)
                                  .removesuffix("_power")):
            raise ConfigError("homeassistant.rainbird_switch is the pump's plug; it must be the Rain Bird's own")
    return Config(**sections)


def load(path: Path | str = DEFAULT_PATH) -> Config:
    path = Path(path)
    if not path.exists():
        raise ConfigError(f"{path} not found: copy config.example.toml to config.toml and fill it in")
    try:
        with path.open("rb") as fh:
            raw = tomllib.load(fh)
    except tomllib.TOMLDecodeError as e:
        raise ConfigError(f"{path} isn't valid TOML: {e}") from e
    return parse(raw)
