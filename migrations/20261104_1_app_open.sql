-- "The app is open" (04/11/2026): the app sends this every minute while it's on screen,
-- so the bridge checks the Rain Bird every 30 s instead of every 2 min.
alter table public.irrigation_commands drop constraint if exists irrigation_commands_action_chk;
alter table public.irrigation_commands add constraint irrigation_commands_action_chk
  check ("Action" in ('start', 'stop', 'stop_all', 'rain_delay', 'run_program', 'stop_program', 'run_queue', 'app_open'));
