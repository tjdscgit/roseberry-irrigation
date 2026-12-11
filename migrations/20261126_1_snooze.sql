-- Snooze (26/11/2026): pause the app's programs for a while (say while fertigating).
-- Mode says what happens to programs missed meanwhile: 'catch_up' or 'skip'.
alter table public.irrigation_commands drop constraint if exists irrigation_commands_action_chk;
alter table public.irrigation_commands add constraint irrigation_commands_action_chk
  check ("Action" in ('start', 'stop', 'stop_all', 'rain_delay', 'run_program', 'stop_program', 'run_queue', 'app_open', 'snooze'));
alter table public.irrigation_commands drop constraint if exists irrigation_commands_mode_chk;
alter table public.irrigation_commands add constraint irrigation_commands_mode_chk
  check ("Mode" is null or "Mode" in ('now', 'after', 'catch_up', 'skip'));
