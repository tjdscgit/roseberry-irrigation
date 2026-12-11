-- Undo 20261102_4_zone_ignore_rain.sql
alter table public.irrigation_zones drop column if exists "Ignore rain";
