-- Undo 20261101_3_irrigation_programs.sql
alter table public.irrigation_commands drop constraint if exists irrigation_commands_program_chk;
alter table public.irrigation_commands drop constraint if exists irrigation_commands_action_chk;
delete from public.irrigation_commands where "Action" in ('run_program', 'stop_program');
alter table public.irrigation_commands add constraint "irrigation_commands_Action_check"
  check ("Action" in ('start', 'stop', 'stop_all', 'rain_delay'));
alter table public.irrigation_commands drop column if exists "Program run", drop column if exists "Program";
drop table if exists public.irrigation_programs;
