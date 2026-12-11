# Roseberry Irrigation Bridge — Claude Code Project Brief

## 1. What we're building

A system to control and monitor all irrigation at Roseberry Growers (certified organic market garden, Roseberry Creek near Kyogle NSW) from one app, integrated with the existing **Roseberry Planner** Supabase database.

Three parts:

1. **Bridge** — a Python service on the always-on shed PC (Windows 10). Talks to the devices on the local network, writes state and readings to Supabase, and executes commands it finds in Supabase.
2. **Supabase** — the existing planner project (`xgvmbuqefvpmzfbywqfw`). New tables/columns are added here; no new database.
3. **App UI** — irrigation screens added to the existing planner (`roseberry-planner.html`) or a small companion page. The UI only ever talks to Supabase, never directly to devices, so it works from anywhere without opening ports on the farm network.

Build in phases (section 9). **Mocks before real devices. Safety before features.**

---

## 2. Hardware and network (all confirmed working by manual tests)

| Device | Address | How it's reached |
|---|---|---|
| Shed PC (bridge host) | 10.1.1.52 | Windows 10, WiFi. Also runs solar monitoring software — don't interfere with it |
| Router | 10.1.1.1 | |
| Rain Bird ESP-ME3 + LNK2 | 10.1.1.246 | `pyrainbird` (local, encrypted, needs controller password). In a shed ~50 m away on a WiFi extender |
| LinkTap GW-02 gateway | see LinkTap app | Local MQTT via Mosquitto on the shed PC |
| Ecowitt station | MAC `BC:FF:4D:0F:4D:A1` | Ecowitt cloud API v3 (no local push found yet) |
| Mosquitto broker | 10.1.1.52:1883 | Username `linktap`. Starts at boot via Task Scheduler task "Mosquitto" (SYSTEM) |

DHCP reservations for 10.1.1.52, 10.1.1.246 and the LinkTap gateway are pending — don't hardcode IPs; put them in config.

### Existing environment on the shed PC
- Project folder `C:\irrigation`, Python **3.13** venv at `C:\irrigation\venv` (Python 3.15 is also installed but is too new — PyYAML has no wheel; always use 3.13).
- Installed: `pyrainbird==6.8.0`, `aiohttp`. Pin all dependency versions in `requirements.txt`.
- Mosquitto config: `listener 1883 0.0.0.0`, `allow_anonymous false`, `password_file C:\Program Files\mosquitto\passwords.txt`. Gotcha: SYSTEM needs read access to `passwords.txt` (`icacls passwords.txt /grant SYSTEM:R`), re-apply if the file is recreated.

---

## 3. Device integration details

### 3.1 Rain Bird ESP-ME3 (via `pyrainbird`)
- `create_controller(session, host, password)` from `pyrainbird.async_client`.
- Confirmed: model ESP-ME3, firmware 2.12, **16 stations available**.
- Use: `get_model_and_version()`, `get_available_stations()`, `get_zone_states()`, `irrigate_zone(zone, minutes)`, `stop_irrigation()`, rain delay functions. Check the installed version's API — names vary between versions.
- **The LNK2 is slow and fragile.** Measured ping avg 84 ms with spikes to 2.2 s through the extender.
  - One request at a time — serialise all Rain Bird calls through a single async queue/lock.
  - Poll status no faster than every 30–60 s.
  - ~10 s timeout per request, retry with backoff (e.g. 3 attempts).
  - After every start/stop, verify with `get_zone_states()`; retry or alert on mismatch.
- SimulStations defaults to 1 on the controller (one station at a time). Respect the controller's limits; don't assume concurrent Rain Bird zones work.
- Manual runs started via the LNK2 follow the controller's own rules.

### 3.2 LinkTap GW-02 (MQTT)
- Gateway ID: `08996835004B1200`. One valve paired: `DFC16835004B1200` (name "TapLinker").
- Gateway mode: "Used as a MQTT Client (Beta)" — LinkTap app still works. LinkTap warns not to start/stop the same valve from the app and MQTT simultaneously.
- Topics:
  - `/linktap/up_cmd` — gateway → app (status, hello, etc.)
  - `/linktap/up_cmd_ack` — app → gateway (replies to uplink messages)
  - `/linktap/down_cmd` — app → gateway (commands)
  - `/linktap/down_cmd_ack` — gateway → app (command results, `"ret":0` = OK)
- Messages seen: `cmd:0` hello (gateway info, end device list, `utc_ofs`, `vol_unit`), `cmd:3` device status (`dev_stat` array with `is_watering`, `is_rf_linked`, `total_duration`, `remain_duration`, `speed`, `volume`, `battery`, `signal`, fault flags).
- Start watering: `{"cmd":6,"gw_id":"<gw>","dev_id":"<dev>","duration":<sec>,"volume":0}`. Stop: `cmd:7`.
- **Full message spec**: "LinkTap Gateway MQTT Client Interaction Messages.pdf" (to be obtained from LinkTap). Implement from the spec, including any required replies on `up_cmd_ack` (e.g. hello-back, time sync).
- Gateway **failsafe duration** has been lowered from the 86340 s default. Bridge should also always send an explicit `duration` on start.
- Use `is_watering` (not the command sent) as truth for valve state.

### 3.3 Ecowitt (cloud API v3)
- Endpoint: `https://api.ecowitt.net/api/v3/device/real_time`
- Params: `application_key`, `api_key`, `mac`, `call_back=all`, plus units: `temp_unitid=1` (°C), `pressure_unitid=3` (hPa), `wind_speed_unitid=7` (km/h), `rainfall_unitid=12` (mm), `solar_irradiance_unitid=16` (W/m²).
- Success = `"code": 0`. Each reading has a `time` timestamp.
- Poll every ~1–5 min. Station upload interval to the cloud limits freshness anyway.
- Existing `weather_observations` stores daily summaries with ET0 — note `wind` there is in **m/s**, convert accordingly.
- Future option: local "Customized" upload if the unit supports it (protocol Ecowitt, POST form data to the bridge). Keep the Ecowitt adapter swappable.

### 3.4 DAB Esybox pump — Phase 2 only (don't build yet)
- Esybox with built-in WiFi, DAB H2D app (replaced DConnect/DAB Live). H2D app data is often slow.
- Pump runs on pressure demand — **monitor only, never control**.
- Two candidate routes, design the sensor layer so either can plug in:
  1. Open-source H2D cloud method (unofficial; use a dedicated DAB account).
  2. Own sensors on the 1.5" pump outlet: pressure transducer (0–1.2 MPa, 0.5–4.5 V) + optional DN40 pulse flow meter, read by ESP32/ESPHome (+ADS1115) or Shelly Plus Uni, publishing to Mosquitto.
- Uses: verify flow when a zone is on, leak detection (flow/pump cycling with no zone on), low-pressure / dry-run alerts.

---

## 4. Existing Supabase schema to build on

Planner conventions (follow them for consistency):
- Airtable-migrated style: **text `id` primary keys**, column names with **spaces and mixed case** (must be double-quoted in SQL), e.g. `"Applied mm"`, `"Created at"`.
- Foreign keys are often stored as `text[]` arrays requiring `any()` joins, e.g. `b.id = any(p."Bed")`.
- RLS is enabled on tables. Check existing policies and follow the planner's pattern; the bridge should use the service role key (server-side only, never in the browser).
- `test_data_manifest` lists test rows — ignore.
- Sparse data: empty means "not entered yet".

Relevant existing tables:

- **`blocks`** — `id`, `Name`, map fields, drip/overhead defaults (`Emitter spacing cm`, `Emitter flow L/hr`, `Dripline count`, `Wetted width m`, `Soil type`, `Irrigation method`, `Precipitation rate mm/hr`, `Drip`, `Overhead`, `Overhead zone`).
- **`beds`** — `id`, `Bed`, `Block`, dimensions, `Under tunnel`, same irrigation fields as blocks (bed-level overrides).
- **`irrigation_zones`** (10 rows) — `id`, `Name`, `Block`, `Head model`, `Nozzle`, `Pressure bar`, `Head flow L/hr`, `Heads`, `Laterals`, layout fields, pipe sizes, `Supply`, `Measured precipitation mm/hr`, `Order`, `Notes`. **No controller mapping yet.**
- **`irrigation_events`** (empty) — `id`, `Date`, `Block`, `Bed` (text[]), `Minutes`, `Applied mm`, `Source`, `By`, `Notes`, `Created at`. The bridge writes completed runs here.
- **`irrigation_settings`** (1 row) — `Latitude`, `Elevation m`, `Anemometer height m`, defaults, `Block percentile`, `Overshoot fraction`, `Efficiency`, `Overhead efficiency`, `Pump flow L/hr`, `Balance start`.
- **`weather_observations`** (440 rows) — daily: `Date`, `Station`, temp max/min, RH max/min/mean, `Wind mean m/s`, `Wind gust max m/s`, `Solar mean W/m2`, `Solar MJ/m2`, `Rain mm`, `ET0 mm`, `Method`, `Points`, `Raw` (jsonb).
- Notification infrastructure exists: `push_subscriptions`, `notification_sends` (idempotent sender), `widget_snapshot`. Reuse it for irrigation alerts.

**Before writing migrations:** inspect the live schema, existing RLS policies, and how the planner reads/writes these tables, so new work matches.

---

## 5. Schema changes (proposal — confirm against live schema first)

Keep the planner's naming style. All changes via migration SQL files in the repo.

### 5.1 New columns on `irrigation_zones`
- `"Controller"` text — `rainbird` | `linktap`
- `"Station"` int — Rain Bird station number (1–16)
- `"Device ID"` text — LinkTap `dev_id`
- `"Max minutes"` double — hard cap per run (bridge refuses anything longer)
- `"Automation enabled"` boolean — default false
- `"Expected flow L/min"` double — for pump/hydraulic limits and run verification later

### 5.2 `irrigation_commands` (new)
The app requests actions; the bridge executes them.
- `id`, `"Zone"` (text → irrigation_zones.id), `"Action"` (`start` | `stop` | `stop_all` | `rain_delay`), `"Minutes"`, `"Requested by"`, `"Requested at"`
- `"Status"` — `pending` → `sent` → `running` → `done` | `failed` | `rejected` | `expired`
- `"Result"` text, `"Started at"`, `"Finished at"`, `"Event"` (→ irrigation_events.id once logged)
- Expiry: commands older than N minutes still `pending` are expired, not executed late.

### 5.3 `device_status` (new, one row per device)
- `id` (e.g. `rainbird-lnk2`, `linktap-gw`, `linktap-DFC16835004B1200`, `ecowitt`, `bridge`), `"Kind"`, `"Online"`, `"Last seen"`, `"Watering"`, `"Active zone"`, `"Remaining s"`, `"Battery pct"`, `"Signal pct"`, `"Raw"` (jsonb), `"Updated at"`
- The `bridge` row is a heartbeat so the app can show "bridge offline".

### 5.4 `weather_readings` (new, short-term)
- Ecowitt readings stored **every 5–10 min** (not every poll) to respect free-tier size.
- Keep ~30–60 days, then delete. Daily roll-up into existing `weather_observations` (compute ET0 using `irrigation_settings` latitude/elevation/anemometer height — match the existing `Method`).

### 5.5 `irrigation_events` usage
- One row per completed run. `"Source"` = `bridge-rainbird` / `bridge-linktap` / `manual-app` etc. Fill `Block`, `Bed`, `Minutes`, `Applied mm` (from zone precipitation rate or flow), `Notes`.

---

## 6. Bridge architecture

- Python 3.13, `asyncio` throughout. Suggested libraries: `pyrainbird`, `aiohttp`, an async MQTT client (e.g. `aiomqtt`), `supabase` Python client or plain PostgREST/Realtime over `aiohttp`. Pin versions.
- **Adapters** with a common interface (`start(zone, minutes)`, `stop(zone)`, `stop_all()`, `status()`): `RainBirdAdapter`, `LinkTapAdapter`, `EcowittAdapter`, later `PumpAdapter`. Each has a **mock** implementation.
- **Command loop**: subscribe to `irrigation_commands` inserts (Supabase Realtime) with a polling fallback; validate → execute → verify → update status → log event.
- **Status loops**: Rain Bird poll (30–60 s, queued), LinkTap from MQTT messages, Ecowitt poll (1–5 min), bridge heartbeat (~60 s).
- **Config**: `.env` / `config.toml` for IPs, passwords, keys, intervals. Never commit secrets; add to `.gitignore`. Provide `config.example.toml`.
- **Logging**: rotating log file in `C:\irrigation\logs`.
- **Runs as a background process at boot**: Task Scheduler (like Mosquitto) or NSSM. Auto-restart on crash. Document install/uninstall steps.

---

## 7. Safety rules (non-negotiable, build first)

1. **Hard max run time** per zone (`"Max minutes"`) — reject longer requests.
2. **Every start sends an explicit duration** to the device, so the device stops itself even if the bridge dies.
3. **Verify** every start and stop against device state; retry; if a stop can't be confirmed, keep retrying and raise an alert.
4. **Stop-all** on bridge shutdown and on startup if any zone is unexpectedly running (configurable).
5. **Device offline detection** → mark offline in `device_status`, alert, don't queue blind commands.
6. **Expire stale commands** — never water late because a command sat in a queue.
7. **One Rain Bird request at a time**; respect SimulStations.
8. **Don't fight the native apps**: controllers' own schedules stay as fallback; document conflicts (e.g. LinkTap app + MQTT).
9. **Dry-run mode** flag: bridge logs what it would do without touching devices.
10. Concurrency/hydraulic limit (later, once flows known): cap total expected flow vs `"Pump flow L/hr"` and queue excess zones.

---

## 8. App UI (planner integration)

- Zone list grouped by block: state (idle / watering + time left), controller, last run.
- Start (minutes, capped at max) / Stop per zone; Stop all.
- Device health strip from `device_status` (bridge, Rain Bird, LinkTap gateway, valve battery/signal, Ecowitt).
- Live weather card from latest `weather_readings`.
- Run history from `irrigation_events`.
- Push alerts via existing notification sender: device offline, stop not confirmed, command failed.
- Match the planner's existing look and code style; inspect `roseberry-planner.html` first.

---

## 9. Build order

1. **Inspect** live Supabase schema, RLS, and planner code. Confirm the schema proposal with me before migrating.
2. **Repo scaffold**: structure, config, logging, pinned requirements, mocks.
3. **Migrations**: zone columns, `irrigation_commands`, `device_status`, `weather_readings`.
4. **Bridge core with mocks only**: command loop, status loops, heartbeat, safety rules, dry-run. Tests for safety rules.
5. **Ecowitt adapter** (read-only, safest first) → readings flowing into Supabase, daily roll-up.
6. **LinkTap adapter** read-only (status) → then control, tested with a 60 s run.
7. **Rain Bird adapter** read-only → then control, tested with a 1 min run on a safe zone.
8. **Run as background service** on the shed PC; reboot test.
9. **App UI** in the planner.
10. **Later**: zone↔station mapping data entry, ET-based scheduling + rain skip, pump monitoring (phase 2), soil moisture sensors.

At each real-device step: start read-only, then a single short supervised run, then enable automation.

---

## 10. Open items I still need to provide
- Zone inventory: which Rain Bird station / LinkTap valve waters which `irrigation_zones` row, max minutes, expected flow.
- LinkTap "MQTT Client Interaction Messages" PDF.
- Water control tests (LinkTap 60 s, Rain Bird 1 min) — not yet run.
- DHCP reservations on the router.
- Passwords/keys (Rain Bird controller password, Mosquitto `linktap` password, Ecowitt application + API keys) — I'll enter these into the local config file myself.
