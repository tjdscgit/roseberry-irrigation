-- Pump readings feed the Fertigation tab (12/12/2026). Run after pump_runs_injector.sql.
-- "Plots" are the mixer's plot ids (fertigation_settings areas[].id, e.g. 'E', 'GH1'). A run in the mixer with exactly
-- these plots, on the same injector, uses the newest matching reading: its draw for inject times, its gauges for the
-- run sheet, and a stop if it didn't draw. Zones alone can't say which tunnels were on (Z9 and Z12 are shared), hence plots.
-- "Jar L" / "Jar s": the jar test (litres drawn, seconds), kept so the draw can be checked.

alter table public.pump_runs
  add column if not exists "Plots" text[],
  add column if not exists "Jar L" double precision check ("Jar L" is null or "Jar L" > 0),
  add column if not exists "Jar s" double precision check ("Jar s" is null or "Jar s" > 0);

update public.pump_runs set "Plots" = '{GH1}', "Jar L" = 1, "Jar s" = 50 where "Plots" is null and "Label" = 'GH1 alone through the injector';
update public.pump_runs set "Plots" = '{E,H}' where "Plots" is null and "Label" = 'E + H through the injector';
update public.pump_runs set "Plots" = '{GH2,GH4,GH5}' where "Plots" is null and "Label" = 'GH2 + GH4 + GH5';

-- UNDO:
-- alter table public.pump_runs drop column if exists "Plots", drop column if exists "Jar L", drop column if exists "Jar s";
