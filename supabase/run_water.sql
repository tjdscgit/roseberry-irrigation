-- End-of-cycle water report: what the EsyBox saw during each finished run (bridge/flow.py).
--
-- The bridge writes one row per run on a zone the pump feeds; the app only reads them.
-- Its own table, not columns on irrigation_events, so a problem here can't lose a run's record.
-- Nothing in here feeds the mm, run-time, drum or pairing maths.

create table if not exists public.irrigation_run_water (
  id text primary key default (gen_random_uuid())::text,
  "Zone" text not null,                  -- irrigation_zones.id
  "Started at" timestamptz not null,
  "Finished at" timestamptz not null,
  "Program run" text,                    -- irrigation_commands."Program run"; blank for a single zone started by hand
  "Requested by" text,
  "Minutes" double precision not null,   -- how long it ran
  "Asked minutes" double precision,
  "Ended" text,                          -- "finished", "stopped by app", ...
  "Flow L/min" double precision,         -- average steady flow by the EsyBox; blank = no reading in time
  "Usual L/min" double precision,        -- typical for this zone at about this pressure; blank until 3 earlier runs
  "Pressure bar" double precision,
  "Litres" double precision,             -- flow x minutes the pump ran
  "Pump minutes" double precision,
  "Checks" jsonb not null default '[]',  -- [{kind, at, text}]: flow stopped, changed, or not as usual
  "Readings" jsonb not null default '{}' -- {flow: [[min in, L/min, bar]], watts: [[min in, W]]}
);
create unique index if not exists irrigation_run_water_run_idx on public.irrigation_run_water ("Zone", "Started at");
create index if not exists irrigation_run_water_time_idx on public.irrigation_run_water ("Started at" desc);

alter table public.irrigation_run_water enable row level security;
create policy authenticated_read on public.irrigation_run_water for select to authenticated using (true);
revoke all on public.irrigation_run_water from anon;

alter publication supabase_realtime add table public.irrigation_run_water;
