-- Irrigation programs (option A design, 01/11/2026).
--
-- The app writes programs; the bridge reads them, keeps a copy on the shed PC and runs
-- them from its own clock, one zone after another. Each zone it starts still goes through
-- irrigation_commands, so every safety rule applies to program runs too.
--
-- Access: signed-in farm users can read and edit programs (they are settings, like
-- irrigation_zones). The bridge uses the secret key. anon gets nothing.

create table if not exists public.irrigation_programs (
  id text primary key default (gen_random_uuid())::text,
  "Name" text not null,
  "Enabled" boolean not null default false,             -- new programs start switched off
  "Days" text[] not null default '{}',                  -- 'mon'..'sun'; ignored when "Every days" is set
  "Every days" integer check ("Every days" between 2 and 14),
  "Anchor date" date,                                   -- with "Every days": a day it runs
  "Start times" text[] not null default '{}',           -- 'HH:MM', farm time (NSW)
  "Steps" jsonb not null default '[]',                  -- [{"zone": "<irrigation_zones.id>", "minutes": 20}, ...] in order
  "Rain skip mm" double precision check ("Rain skip mm" >= 0),   -- skip if this much rain fell today
  "Retry minutes" integer not null default 60 check ("Retry minutes" between 0 and 240),
  "Notify finish" boolean not null default false,
  "Updated at" timestamptz not null default now(),
  "Updated by" text,
  constraint irrigation_programs_steps_chk check (jsonb_typeof("Steps") = 'array')
);

alter table public.irrigation_programs enable row level security;
create policy authenticated_all on public.irrigation_programs
  for all to authenticated using (true) with check (true);
revoke all on public.irrigation_programs from anon;
alter publication supabase_realtime add table public.irrigation_programs;

-- Which program a command came from, so the app can say "Morning field · zone 3 of 6".
alter table public.irrigation_commands
  add column if not exists "Program" text,              -- irrigation_programs.id
  add column if not exists "Program run" text;          -- '<program id>@<date>T<HH:MM>'

-- Two new requests from the app: run a program now, and stop a running program.
alter table public.irrigation_commands drop constraint if exists "irrigation_commands_Action_check";
alter table public.irrigation_commands add constraint irrigation_commands_action_chk
  check ("Action" in ('start', 'stop', 'stop_all', 'rain_delay', 'run_program', 'stop_program'));
alter table public.irrigation_commands add constraint irrigation_commands_program_chk
  check ("Action" not in ('run_program', 'stop_program') or "Program" is not null);
