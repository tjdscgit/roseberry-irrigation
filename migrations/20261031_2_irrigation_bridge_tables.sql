-- Irrigation bridge, part 2 of 2: the tables the bridge and the planner talk through.
--
-- Access, in plain terms:
--   * The bridge on the shed PC uses the secret (service role) key, which skips these rules.
--   * Signed-in planner users can READ everything here, and can REQUEST a run by adding a
--     'pending' command. They can't mark a command started/done or fake device status, so
--     the screen always shows what the devices actually reported.
--   * The publishable (anon) key gets nothing.
--
-- Timestamps the bridge relies on are timestamptz (real times, compared by the database),
-- unlike the planner's older text "Created at" columns.

-- 1. irrigation_events: say which zone and command a run came from.
--    The planner keeps writing these rows as before; the new columns are just blank on its rows.
alter table public.irrigation_events
  add column if not exists "Zone" text,                 -- irrigation_zones.id
  add column if not exists "Command" text,              -- irrigation_commands.id, blank for runs nobody asked the bridge for
  add column if not exists "Started at" timestamptz;
-- Lets the bridge re-log a run after a crash without making a duplicate.
create unique index if not exists irrigation_events_zone_run_idx
  on public.irrigation_events ("Zone", "Started at") where "Zone" is not null;


-- 2. irrigation_commands: the app asks, the bridge does.
create table if not exists public.irrigation_commands (
  id text primary key default (gen_random_uuid())::text,
  "Zone" text,                                          -- irrigation_zones.id; blank for stop_all / rain_delay
  "Action" text not null check ("Action" in ('start', 'stop', 'stop_all', 'rain_delay')),
  "Minutes" double precision,                           -- start only
  "Days" double precision,                              -- rain_delay only (Rain Bird)
  "Requested by" text,
  "Requested at" timestamptz not null default now(),    -- the database's clock, not the phone's
  "Status" text not null default 'pending'
    check ("Status" in ('pending', 'sent', 'running', 'done', 'failed', 'rejected', 'expired')),
  "Result" text,                                        -- why it was rejected/failed, or what the device said
  "Started at" timestamptz,
  "Finished at" timestamptz,
  "Event" text,                                         -- irrigation_events.id once the run is logged
  "Updated at" timestamptz not null default now(),
  constraint irrigation_commands_start_chk check ("Action" <> 'start' or ("Zone" is not null and "Minutes" > 0)),
  constraint irrigation_commands_stop_chk check ("Action" <> 'stop' or "Zone" is not null),
  constraint irrigation_commands_rain_delay_chk check ("Action" <> 'rain_delay' or "Days" >= 0)
);
create index if not exists irrigation_commands_open_idx
  on public.irrigation_commands ("Requested at") where "Status" in ('pending', 'sent', 'running');

alter table public.irrigation_commands enable row level security;
create policy authenticated_read on public.irrigation_commands
  for select to authenticated using (true);
-- A request must arrive as 'pending' and stamped "now": a command dated in the future
-- could otherwise sit in the queue and water late, which is exactly what expiry prevents.
create policy authenticated_request on public.irrigation_commands
  for insert to authenticated
  with check ("Status" = 'pending'
              and "Requested at" between now() - interval '1 minute' and now() + interval '1 minute');
revoke all on public.irrigation_commands from anon;


-- 3. device_status: one row per device, overwritten as things change.
--    ids: 'bridge' (heartbeat), 'rainbird', 'linktap-gw', 'linktap-<dev_id>', 'ecowitt'.
create table if not exists public.device_status (
  id text primary key,
  "Kind" text,                                          -- 'Bridge' | 'Rain Bird' | 'LinkTap gateway' | 'LinkTap valve' | 'Ecowitt'
  "Name" text,
  "Online" boolean,
  "Last seen" timestamptz,
  "Watering" boolean,
  "Active zone" text,                                   -- irrigation_zones.id
  "Remaining s" double precision,
  "Battery pct" double precision,
  "Signal pct" double precision,
  "Rain delay days" double precision,
  "Error" text,
  "Raw" jsonb,                                          -- the device's own words, for troubleshooting
  "Updated at" timestamptz not null default now()
);
alter table public.device_status enable row level security;
create policy authenticated_read on public.device_status
  for select to authenticated using (true);
revoke all on public.device_status from anon;


-- 4. weather_readings: Ecowitt every ~10 min, kept indefinitely (~15-25 MB a year).
--    Daily totals and ET0 stay in weather_observations, written by weather/ingest.js as now.
create table if not exists public.weather_readings (
  id text primary key default (gen_random_uuid())::text,
  "Station" text not null,                              -- station MAC, same as weather_observations."Station"
  "Observed at" timestamptz not null,
  "Temp C" double precision,
  "RH pct" double precision,
  "Dew point C" double precision,
  "Wind m/s" double precision,
  "Wind gust m/s" double precision,
  "Wind dir deg" double precision,
  "Solar W/m2" double precision,
  "UV index" double precision,
  "Rain rate mm/hr" double precision,
  "Rain day mm" double precision,
  "Rain event mm" double precision,
  "Pressure hPa" double precision,
  "Extra" jsonb,                                        -- any extra sensors fitted later (soil moisture etc.)
  "Created at" timestamptz not null default now()
);
create unique index if not exists weather_readings_station_time_idx
  on public.weather_readings ("Station", "Observed at");
alter table public.weather_readings enable row level security;
create policy authenticated_read on public.weather_readings
  for select to authenticated using (true);
revoke all on public.weather_readings from anon;


-- 5. irrigation_alerts: one open row per problem (sent to your phone via ntfy).
--    The bridge raises and clears them; you can mark one acknowledged from the app.
create table if not exists public.irrigation_alerts (
  id text primary key default (gen_random_uuid())::text,
  "Kind" text not null,                                 -- 'device_offline' | 'stop_unconfirmed' | 'command_failed' | ...
  "Severity" text not null default 'warning' check ("Severity" in ('info', 'warning', 'critical')),
  "Device" text,                                        -- device_status.id
  "Zone" text,                                          -- irrigation_zones.id
  "Command" text,                                       -- irrigation_commands.id
  "Message" text,
  "Raised at" timestamptz not null default now(),
  "Cleared at" timestamptz,
  "Notified at" timestamptz,
  "Acknowledged by" text,
  "Acknowledged at" timestamptz
);
-- At most one OPEN alert of each kind per device/zone, so a flaky device alerts once, not every poll.
create unique index if not exists irrigation_alerts_open_idx
  on public.irrigation_alerts ("Kind", coalesce("Device", ''), coalesce("Zone", '')) where "Cleared at" is null;
alter table public.irrigation_alerts enable row level security;
create policy authenticated_read on public.irrigation_alerts
  for select to authenticated using (true);
create policy authenticated_acknowledge on public.irrigation_alerts
  for update to authenticated using (true) with check (true);
revoke all on public.irrigation_alerts from anon;


-- Live updates to the planner screen (and to the bridge, for new commands).
alter publication supabase_realtime add table
  public.irrigation_commands, public.device_status, public.weather_readings, public.irrigation_alerts;
