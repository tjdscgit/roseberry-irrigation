-- Quick water when something is already watering (02/11/2026): the app asks whether to
-- water now (programs pause and carry on after) or after the run ahead finishes.
alter table public.irrigation_commands add column if not exists "Mode" text;   -- run_queue only
alter table public.irrigation_commands add constraint irrigation_commands_mode_chk
  check ("Mode" is null or "Mode" in ('now', 'after'));
