-- Undo 20261104_1_app_open.sql
delete from public.irrigation_commands where "Action" = 'app_open';
alter table public.irrigation_commands drop constraint if exists irrigation_commands_action_chk;
alter table public.irrigation_commands add constraint irrigation_commands_action_chk
  check ("Action" in ('start', 'stop', 'stop_all', 'rain_delay', 'run_program', 'stop_program', 'run_queue'));
