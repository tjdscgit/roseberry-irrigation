-- Pump readings (12/12/2026): which injector was in the loop and how the mainline valve was set,
-- because the in/out gauges and the draw depend on both. Run after pump_and_flow_details.sql.
-- "Injector" uses the injector names from the Fertigation tab's settings (Setup → Injector & pump).

alter table public.pump_runs
  add column if not exists "Injector" text,
  add column if not exists "Mainline" text;

alter table public.pump_runs
  add constraint pump_runs_mainline_chk check ("Mainline" is null or "Mainline" in ('shut', 'part', 'open'));

-- The three readings from the notes were all taken in December, on the HR VENTURI-5 (in the loop since 1 Dec).
update public.pump_runs set "Injector" = 'HR VENTURI-5 (20 mm)' where "Injector" is null and "Created at" < '2026-12-13';
update public.pump_runs set "Mainline" = 'shut' where "Mainline" is null and "Label" = 'GH1 alone through the injector';
update public.pump_runs set "Mainline" = 'part' where "Mainline" is null and "Label" = 'GH2 + GH4 + GH5';

-- UNDO:
-- alter table public.pump_runs drop constraint if exists pump_runs_mainline_chk,
--   drop column if exists "Injector", drop column if exists "Mainline";
