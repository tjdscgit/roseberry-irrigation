-- UNDO both 20261031 irrigation bridge migrations (run part 2's undo first, as written here).
-- Only for backing out. It deletes everything the bridge has recorded in its own tables
-- (commands, device status, weather readings, alerts) and the three zones it added.
-- Planner data from before the migrations is untouched. Runs the planner logged
-- itself stay; runs the bridge logged into irrigation_events also stay, minus their
-- Zone / Command / Started at.

-- Part 2
alter publication supabase_realtime drop table
  public.irrigation_commands, public.device_status, public.weather_readings, public.irrigation_alerts;
drop table if exists public.irrigation_alerts;
drop table if exists public.weather_readings;
drop table if exists public.device_status;
drop table if exists public.irrigation_commands;
drop index if exists public.irrigation_events_zone_run_idx;
alter table public.irrigation_events
  drop column if exists "Zone",
  drop column if exists "Command",
  drop column if exists "Started at";

-- Part 1
delete from public.irrigation_zones
 where "Name" in ('Z11 — Greenhouse 3', 'Z12 — Greenhouses 4 & 5', 'Z13 — Nursery');
drop index if exists public.irrigation_zones_rainbird_station_idx;
drop index if exists public.irrigation_zones_linktap_outlet_idx;
alter table public.irrigation_zones
  drop constraint if exists irrigation_zones_controller_chk,
  drop constraint if exists irrigation_zones_station_chk,
  drop constraint if exists irrigation_zones_max_minutes_chk,
  drop column if exists "Controller",
  drop column if exists "Station",
  drop column if exists "Device ID",
  drop column if exists "Max minutes",
  drop column if exists "Automation enabled",
  drop column if exists "Expected flow L/hr";
