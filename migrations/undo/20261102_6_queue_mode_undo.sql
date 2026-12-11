-- Undo 20261102_6_queue_mode.sql
alter table public.irrigation_commands drop constraint if exists irrigation_commands_mode_chk;
alter table public.irrigation_commands drop column if exists "Mode";
