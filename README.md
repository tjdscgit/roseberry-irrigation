# Roseberry irrigation bridge

Runs on the shed PC. Talks to the Rain Bird, the LinkTap gateway and the Ecowitt
station on the farm network, and passes everything through the planner's Supabase
database. The planner (and your phone) only ever talks to Supabase, never to the
devices. The full design is in [BRIEF.md](BRIEF.md).

**Status:** live since 31/10/2026. Real Rain Bird and LinkTap control from the app (both
tested on site), real Ecowitt weather, running at start-up as a scheduled task. Not yet:
the off-site watchdog (Google's servers can't reliably reach ntfy.sh), "mm applied" for
bridge runs, and driving 4-zone LinkTap ValveLinkers.

## The app

**https://tjdscgit.github.io/roseberry-irrigation/**, signed in with the planner's farm
password. On a phone, open it and choose "Add to Home screen". Its files sit at the top
of this repo (`index.html`, `fertigation.html`, `manifest.json`, `icon.svg`), and GitHub
Pages serves them straight from `main`: merge a change into `main` and the app updates.
To try changes first, `.claude/launch.json` serves the repo on http://localhost:8765.

## Running it

```
venv\Scripts\python.exe -m bridge --check     (checks config.toml and the Supabase key)
venv\Scripts\python.exe -m bridge             (runs until Ctrl+C)
```

## Settings

All settings live in `config.toml` in this folder. It's private: git never saves
it, so passwords and keys stay on this PC. `config.example.toml` is the template
and explains each setting.

Each device has its own `mock` switch: `true` uses a pretend device, `false` the
real one. `dry_run = true` means no start or stop is ever sent, even to a real
device (status and weather are still read). Switch things to real one at a time,
and only during a supervised test.

Check the settings file with:

```
venv\Scripts\python.exe -m bridge --check
```

## Logs

`C:\irrigation\logs\bridge.log`. Each file is capped at 5 MB, and the 10 most
recent are kept. Passwords and keys are blanked out (`***`) if they ever show up.

## Tests

```
venv\Scripts\python.exe -m pip install -r requirements-dev.txt
venv\Scripts\python.exe -m pytest
```

Always use the Python 3.13 venv in `C:\irrigation\venv`, not Python 3.15.

## Layout

| Path | What it is |
|---|---|
| `bridge/config.py` | Loads and checks `config.toml` |
| `bridge/log.py` | Rotating log file and secret blanking |
| `bridge/models.py` | Zones, outlets, device status, weather readings |
| `bridge/safety.py` | The safety rules (BRIEF.md section 7), one function each |
| `bridge/core.py` | The bridge: requests, status polling, heartbeat, weather |
| `bridge/store.py` | Reading and writing Supabase (plus an in-memory copy for tests) |
| `bridge/alerts.py` | Alerts in the database and on your phone (ntfy) |
| `bridge/adapters/base.py` | The interface every device adapter follows |
| `bridge/adapters/mock.py` | Pretend devices, including ones that misbehave on purpose |
| `bridge/adapters/rainbird.py` | The real Rain Bird ESP-ME3 via its LNK2 (pyrainbird), one request at a time |
| `tools/probe_rainbird.py` | Prints the Rain Bird's model and status (read-only) |
| `bridge/adapters/ecowitt.py` | The real weather station, via Ecowitt's website (read-only) |
| `bridge/adapters/linktap.py` | The real LinkTap gateway over MQTT; start/stop when `[linktap] control = true` |
| `tools/probe_linktap.py` | Prints every LinkTap MQTT message for a while (listen-only) |
| `tools/probe_ecowitt.py` | Prints one live reading from the station (read-only) |
| `migrations/` | Database changes, applied to Supabase in filename order (`undo/` backs them out) |
| `tests/` | Automated checks |
| `scratch/` | Old hand-written test scripts and generated files with secrets (not saved in git) |
| `service/` | Start-with-the-PC task (install, uninstall, status) and the watchdog script |
| `tools/make_watchdog_script.py` | Fills in the watchdog script with your secret and ntfy topic |


## Starting with the PC

The bridge runs as a Windows scheduled task, "Irrigation Bridge", as SYSTEM (like
Mosquitto). It starts with the PC, whether or not anyone logs in, and is restarted
within 10 minutes if it ever stops. Install it once, as Administrator:

```
powershell -ExecutionPolicy Bypass -File C:\irrigation\service\install-task.ps1
```

Check on it any time (from an Admin PowerShell to see the task itself):

```
powershell -ExecutionPolicy Bypass -File C:\irrigation\service\status.ps1
```

`service\uninstall-task.ps1` stops and removes it. The bridge reads `config.toml`
when it starts, so after changing it, restart the task: in Task Scheduler,
right-click "Irrigation Bridge", then End, then Run.

## Watchdog

If the shed PC, its internet or the bridge stops, nothing on the PC can tell you. So
the bridge checks in every 15 minutes with a small Google Apps Script, which runs on
Google's servers and sends an urgent ntfy alert after 45 minutes of silence (and an
"is back" message when check-ins resume). It's a separate script from the Outback
Monitor's watchdog, so one can't hide the other going quiet.

1. Run `venv\Scripts\python.exe tools\make_watchdog_script.py`. It writes
   `scratch\irrigation-watchdog.gs` with your ntfy topic and a new secret (also saved
   in `config.toml`).
2. Go to script.google.com, choose **New project**, name it "Irrigation watchdog", and
   replace everything in the editor with the contents of that file. Save.
3. Choose `testNotification` from the function list and press **Run**. Allow the
   permissions Google asks for. Your phone should get a test message.
4. **Deploy**, then **New deployment**, type **Web app**, Execute as **Me**, Who has
   access **Anyone**. Deploy and copy the web app URL.
5. Paste that URL into `watchdog_url` in `config.toml`.
6. In the script, open **Triggers** (the clock icon), then **Add trigger**: function
   `checkHeartbeat`, time-driven, every 10 minutes. Save.
7. Restart the bridge task. The log should show no "couldn't reach the watchdog"
   lines.

## How a run works

1. The app adds a `start` row to `irrigation_commands` (status `pending`).
2. The bridge claims it (`sent`) and checks the safety rules. Anything wrong makes it
   `rejected` or `expired`, with the reason in `Result`.
3. The bridge sends the start to the controller *with the run time*, so the controller
   stops by itself even if the bridge dies. It then asks the controller until it
   confirms the zone is watering (`running`).
4. When the controller shows the zone off, the run is recorded in `irrigation_events`
   and the command becomes `done`.

Stops are confirmed the same way. A stop that doesn't take raises an urgent alert,
and the bridge keeps re-sending it every poll. Runs the bridge didn't start (the
controller's own schedule, or its app) are noticed and recorded too.

Pretend devices never write to `irrigation_events` or `weather_readings`, so
pretend watering never reaches the planner. Their status rows are named `mock-…`
and their phone alerts start with `[PRETEND]`.

## Weather

Every 2 minutes the bridge reads the station's latest values from Ecowitt's website,
and every 10 minutes it saves one to `weather_readings`, kept indefinitely. Units
match the planner: °C, %, m/s, mm, W/m², hPa. A reading more than 30 minutes old
means the station has stopped uploading, and counts as offline. The daily summary
and ET0 in `weather_observations` are still made by the planner's own morning job.

## Restarting the Rain Bird at its plug

The Rain Bird's WiFi module sometimes freezes. It has its own Meross plug (not the pump's),
which Home Assistant can switch. Set `rainbird_switch` under `[homeassistant]` in `config.toml`
to that plug's name in Home Assistant and restart the bridge; blank means off.

- After 10 minutes with no answer, the bridge turns the plug off for 15 seconds and on again.
- It holds off while a zone's time is still running, when the shed PC can't reach the router,
  and when the plug is already off or not answering.
- At least an hour between restarts, and no more than 4 in 24 hours.
- Your phone hears whether the restart worked. If the plug doesn't confirm it's back on, that
  is a critical alert and the bridge keeps trying.
- If the bridge or PC stops with the plug off, the plug is turned on at the next start-up
  (the note is `data/rainbird_plug.json`).

## Pump power (Home Assistant)

The pump is plugged into a Meross smart plug (MSS310) that measures its power. Home
Assistant (in VirtualBox on this PC) reads the plug; the bridge reads the watts from
Home Assistant every 30 seconds. It never switches the plug. Off until `[homeassistant]`
in `config.toml` is switched on with an access token (Home Assistant > your name >
Security > Long-lived access tokens).

- The app shows the pump's watts on the Today tab (with each Rain Bird zone that's
  watering) and on the Health tab, from the `pump` row in `device_status`.
- A Rain Bird zone watering for 3 minutes with the pump drawing under 50 W (two
  readings in a row) sends a critical alert: tripped, unplugged, power cut or plug
  switched off. It clears when the pump runs again.
- The pump running for 90 minutes with no zone on sends a warning: a hand valve left
  open, or a burst pipe. Fine when watering by hand.
- With `esybox_prefix` set (the start of the EsyBox's sensor names in Home Assistant) and
  `supabase/run_water.sql` applied, each cycle gets a water report: flow, litres and pressure
  per zone, and a note if the flow stopped or changed part-way.
- If the plug or Home Assistant stops answering, the Health tab shows it offline after
  three missed readings, and your phone hears after 15 minutes. Watering carries on.
