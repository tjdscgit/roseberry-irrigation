-- UNDO 20261212_1_zone_flow: removes the per-zone flow figures. Nothing else uses these columns;
-- the Fertigation tab falls back to the flows saved in its own settings.
alter table public.irrigation_zones
  drop constraint if exists irrigation_zones_flow_chk,
  drop constraint if exists irrigation_zones_flow_bar_chk,
  drop constraint if exists irrigation_zones_pump_bar_chk,
  drop constraint if exists irrigation_zones_area_chk,
  drop column if exists "Flow L/min",
  drop column if exists "Flow bar",
  drop column if exists "Flow heads",
  drop column if exists "Flow source",
  drop column if exists "Pump bar",
  drop column if exists "Watered area m2";
