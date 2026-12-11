# Programs in the app: agreed plan (parked)

Agreed with the farm on 31/10/2026, to come back to. Nothing here is built yet.

## Goal

Create and run all watering programs from the irrigation app, with no 4-program limit
(the Rain Bird app's limit), mixing Rain Bird and LinkTap zones, and reliable enough to
leave the farm without worrying that nothing ran.

## Design

1. **Programs live in the app.** Any number. Each has: name, days (or every N days),
   start time(s), zones in order with minutes each, on/off, and optional rain skip or
   shortening.
2. **They run without the internet.** The bridge on the shed PC keeps its own copy of every
   program and runs them from its own clock over the farm network. Edits sync when the
   internet is back. Watering records made while offline are kept on the PC and uploaded
   later.
3. **Short drop-outs are retried.** If a device can't be reached at start time, the bridge
   keeps trying for a catch-up window (e.g. 60 min). Zones queue and run in order (one Rain
   Bird station at a time unless that changes). Zones still not run in the window raise an
   alert naming them.
4. **If the shed PC dies, the controllers take over by themselves.** Keep simple backup
   programs on the Rain Bird and LinkTap as now. While the bridge is healthy it keeps them
   paused: a 1-day Rain Bird rain delay and a 1-day LinkTap plan pause (cmd 18), renewed
   daily. If the bridge stops renewing, the pause runs out and the controllers' own programs
   resume with nothing needing to reach the farm.
5. **Morning ntfy summary:** what watered and for how long, what was skipped (and why) and
   anything missed.

## Still depends on

- The off-site watchdog (essential before relying on this).
- Mains power at the farm (a UPS on the shed PC and network gear covers short cuts).
- Windows on the shed PC set to never sleep, with updates outside watering times.

## Order

1. Off-site watchdog (Healthchecks.io; the farm creates the free account).
2. Program scheduler in the bridge: local copy, catch-up retries, missed-zone alerts.
   Tested on pretend devices first.
3. Programs screen in the app.
4. Automatic fallback to the controllers' own programs (rain delay / plan pause), tested
   on site including deliberately stopping the bridge.
5. Morning summary, rain skip.
