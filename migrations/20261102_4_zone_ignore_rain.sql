-- Zones under cover (02/11/2026): programs still water them after rain or during a rain delay.
alter table public.irrigation_zones
  add column if not exists "Ignore rain" boolean not null default false;
