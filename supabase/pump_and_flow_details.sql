-- Step-1 plan, part 2 (12/12/2026): the rest of the shared pump and flow data.
-- Run after migrations/20261212_1_zone_flow.sql. Undo at the bottom (commented out).
--
-- 1. On each zone: is the flow a measurement or a paper figure, when it was taken, and how long
--    the zone takes to fill and flush (valve open until every head is spraying / every tape full).
-- 2. pump_settings: one row ('main') of pump-wide figures for the EsyBox. The Fertigation tab takes
--    its "too much for the pump" limit from "Max flow L/min" (90, the same as its own setting).
-- 3. pump_runs: readings for zones run together (or alone through the injector): pump setting,
--    flow off the pump, gauges and dipstick draw. Shown on the Zones tab; not used in any maths yet.
-- The Planner doesn't use any of these. RLS on: the farm login (authenticated) only.

alter table public.irrigation_zones
  add column if not exists "Flow measured" boolean not null default false,   -- false = paper / design / tape rating
  add column if not exists "Flow measured on" date,
  add column if not exists "Fill minutes" double precision;                   -- fill-and-flush time

alter table public.irrigation_zones
  add constraint irrigation_zones_fill_chk check ("Fill minutes" is null or ("Fill minutes" >= 0 and "Fill minutes" <= 60));

-- The zones whose flow is a shed measurement (dates from the Fertigation tab's notes).
update public.irrigation_zones as z
   set "Flow measured" = true, "Flow measured on" = coalesce(z."Flow measured on", m.d::date)
  from (values
    ('46d6d00d-e1a6-437f-8646-bdda473fa236', '2026-12-01'),  -- Z4 Plot D
    ('2c818364-ebd9-4f78-82e4-2a80416e55da', '2026-11-20'),  -- Z5 Plot E
    ('c64b1ff3-1e5d-4739-9afe-5c8eab797951', '2026-12-01'),  -- Z6 Plot F
    ('fde175f6-6edd-4b2d-92c1-3a6074786446', '2026-11-20')   -- Z8 Plot H
  ) as m(id, d)
 where z.id = m.id;

create table if not exists public.pump_settings (
  id text primary key default 'main' check (id = 'main'),
  "Pump" text,
  "Min flow L/min" double precision check ("Min flow L/min" is null or "Min flow L/min" >= 0),
  "Max flow L/min" double precision check ("Max flow L/min" is null or "Max flow L/min" > 0),
  "Notes" text,
  "Updated at" timestamptz not null default now()
);

create table if not exists public.pump_runs (
  id uuid primary key default gen_random_uuid(),
  "Zones" text[] not null default '{}',            -- irrigation_zones ids run together
  "Label" text,                                    -- e.g. 'E + H through the injector'
  "Pump bar" double precision check ("Pump bar" is null or ("Pump bar" > 0 and "Pump bar" <= 10)),
  "Flow L/min" double precision check ("Flow L/min" is null or "Flow L/min" >= 0),
  "In psi" double precision,
  "Out psi" double precision,
  "Draw L/min" double precision check ("Draw L/min" is null or "Draw L/min" >= 0),  -- dipstick; 0 = didn't draw
  "Measured on" date,
  "Notes" text,
  "Created at" timestamptz not null default now()
);

alter table public.pump_settings enable row level security;
alter table public.pump_runs enable row level security;
drop policy if exists authenticated_all on public.pump_settings;
create policy authenticated_all on public.pump_settings for all to authenticated using (true) with check (true);
drop policy if exists authenticated_all on public.pump_runs;
create policy authenticated_all on public.pump_runs for all to authenticated using (true) with check (true);
revoke all on public.pump_settings, public.pump_runs from anon;

insert into public.pump_settings (id, "Pump", "Max flow L/min", "Notes")
values ('main', 'EsyBox', 90, 'Max is the Fertigation tab''s limit (90 L/min). Lowest comfortable flow not measured yet.')
on conflict (id) do nothing;

-- Readings already in the notes (CLAUDE.md, Dec 2026). Only added once.
insert into public.pump_runs ("Zones", "Label", "Pump bar", "Flow L/min", "In psi", "Out psi", "Draw L/min", "Measured on", "Notes")
select v.zones, v.label, v.bar, v.flow, v.psi_in, v.psi_out, v.draw, v.d::date, v.notes
  from (values
    (array['28a11f71-3b64-4bff-9552-1112a1f274a9'], 'GH1 alone through the injector', 4.8, 33.5, 60, 45, 1.2, '2026-12-03',
     'Mainline fully shut. In gauge past its 50 psi max. 1 L in 50 s.'),
    (array['2c818364-ebd9-4f78-82e4-2a80416e55da', 'fde175f6-6edd-4b2d-92c1-3a6074786446'], 'E + H through the injector', 4.8, 57.3, 60, 43, 0, null,
     'Didn''t draw. Unresolved: drop too small, or a suction-side blockage.'),
    (array['28a11f71-3b64-4bff-9552-1112a1f274a9', '1fdd0566-4db7-409b-a1e7-ebdd1a660757'], 'GH2 + GH4 + GH5', 3.6, 52, 49, 36, null, null,
     'Mainline part-open. GH1 hand valves shut. Draw not recorded.')
  ) as v(zones, label, bar, flow, psi_in, psi_out, draw, d, notes)
 where not exists (select 1 from public.pump_runs);

-- UNDO:
-- drop table if exists public.pump_runs; drop table if exists public.pump_settings;
-- alter table public.irrigation_zones drop constraint if exists irrigation_zones_fill_chk,
--   drop column if exists "Flow measured", drop column if exists "Flow measured on", drop column if exists "Fill minutes";
