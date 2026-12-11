-- Quick water (02/11/2026): one request from the app for several zones one after another.
-- The bridge checks each zone like a normal start and runs them in turn with programs.
alter table public.irrigation_commands add column if not exists "Steps" jsonb;   -- run_queue only: [{"zone","minutes"}]
alter table public.irrigation_commands drop constraint if exists irrigation_commands_action_chk;
alter table public.irrigation_commands add constraint irrigation_commands_action_chk
  check ("Action" in ('start', 'stop', 'stop_all', 'rain_delay', 'run_program', 'stop_program', 'run_queue'));
alter table public.irrigation_commands add constraint irrigation_commands_steps_chk
  check ("Action" <> 'run_queue' or jsonb_typeof("Steps") = 'array');
