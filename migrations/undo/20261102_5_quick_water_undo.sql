-- Undo 20261102_5_quick_water.sql
alter table public.irrigation_commands drop constraint if exists irrigation_commands_steps_chk;
delete from public.irrigation_commands where "Action" = 'run_queue';
alter table public.irrigation_commands drop constraint if exists irrigation_commands_action_chk;
alter table public.irrigation_commands add constraint irrigation_commands_action_chk
  check ("Action" in ('start', 'stop', 'stop_all', 'rain_delay', 'run_program', 'stop_program'));
alter table public.irrigation_commands drop column if exists "Steps";
