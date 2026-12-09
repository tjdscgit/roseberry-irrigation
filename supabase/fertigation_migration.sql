-- Fertigation tab: settings table (with automatic history) and the two logging functions.
-- Run this first, then fertigation_seed.sql.

-- Fertigation Mixer settings, moved out of the Claude artifact into the farm database.
create table if not exists public.fertigation_settings (
  id text primary key default 'main',
  data jsonb not null,
  updated_at timestamptz not null default now(),
  updated_by text
);
create table if not exists public.fertigation_settings_history (
  id bigint generated always as identity primary key,
  settings_id text not null,
  data jsonb not null,
  saved_at timestamptz not null,
  saved_by text,
  replaced_at timestamptz not null default now()
);
alter table public.fertigation_settings enable row level security;
alter table public.fertigation_settings_history enable row level security;
drop policy if exists authenticated_all on public.fertigation_settings;
create policy authenticated_all on public.fertigation_settings for all to authenticated using (true) with check (true);
drop policy if exists authenticated_read on public.fertigation_settings_history;
create policy authenticated_read on public.fertigation_settings_history for select to authenticated using (true);
grant select, insert, update on public.fertigation_settings to authenticated;
grant select on public.fertigation_settings_history to authenticated;
revoke all on public.fertigation_settings, public.fertigation_settings_history from anon;

-- Every save stamps the time and keeps the version it replaced.
create or replace function public.fertigation_settings_keep()
returns trigger language plpgsql security definer set search_path = public as $$
begin
  new.updated_at := now();
  if tg_op = 'UPDATE' then
    insert into fertigation_settings_history (settings_id, data, saved_at, saved_by)
    values (old.id, old.data, old.updated_at, old.updated_by);
  end if;
  return new;
end $$;
revoke all on function public.fertigation_settings_keep() from public, anon, authenticated;
drop trigger if exists fertigation_settings_keep on public.fertigation_settings;
create trigger fertigation_settings_keep before insert or update on public.fertigation_settings
  for each row execute function public.fertigation_settings_keep();

-- Pre-log check: same-day fertigation already on these beds, and which Planner spray products exist.
-- p = {date, targets:[{block, beds:[...] | null}], products:[names]}
create or replace function public.fertigation_log_check(p jsonb)
returns table (k text, v text) language sql stable security invoker set search_path = public as $$
  with b as (
    select coalesce(array_agg(bd.id), '{}') ids from beds bd
    where exists (select 1 from jsonb_array_elements(p->'targets') t
      where bd."Block" = t->>'block'
        and (coalesce(jsonb_typeof(t->'beds'), 'null') <> 'array'
             or bd."Bed" in (select jsonb_array_elements_text(t->'beds')))))
  select 'dup', a."Name" from spray_applications a, b
   where a."Application method" = 'Fertigation' and a."Date" = (p->>'date')::date and a."Beds" && b.ids
  union all
  select 'found', sp."Name" from spray_products sp
   where sp."Name" in (select jsonb_array_elements_text(coalesce(p->'products', '[]')))
$$;

-- Log one drum as one spray record (method Fertigation) plus one item per Planner product.
-- p = {date, by, reason, label, loc, notes, volume, minutes, targets:[...], items:[{p, u, t, o}]}
create or replace function public.log_fertigation(p jsonb)
returns jsonb language plpgsql security invoker set search_path = public as $$
declare
  v_date date := (p->>'date')::date;
  v_beds text[]; v_n int; v_pl text[]; v_cr text[]; v_whp float8; v_app text; v_items int := 0;
begin
  select coalesce(array_agg(bd.id order by bd."Block", bd."Order in block"), '{}'), count(*) into v_beds, v_n
  from beds bd
  where exists (select 1 from jsonb_array_elements(p->'targets') t
    where bd."Block" = t->>'block'
      and (coalesce(jsonb_typeof(t->'beds'), 'null') <> 'array'
           or bd."Bed" in (select jsonb_array_elements_text(t->'beds'))));
  if v_n = 0 then return jsonb_build_object('apps', 0, 'beds', 0, 'items', 0); end if;

  select coalesce(array_agg(pl.id), '{}') into v_pl from plantings pl
   where pl."Bed" && v_beds and pl."Status" in ('In ground', 'Harvesting')
     and not coalesce(pl."Failed", false) and not coalesce(pl."Skipped", false);
  select coalesce(array_agg(distinct c), '{}') into v_cr
    from plantings pl cross join lateral unnest(pl."Crop") c where pl.id = any(v_pl);

  -- WHP from the same product row the items use (active first)
  select coalesce(max(sp.whp), 0) into v_whp
    from jsonb_array_elements(coalesce(p->'items', '[]')) i
    cross join lateral (select s."WHP days" whp from spray_products s where s."Name" = i->>'p'
                        order by coalesce(s."Active", true) desc limit 1) sp;

  insert into spray_applications ("Name", "Date", "Sprayed by", "Beds", "Crops", "Planting", "Location note",
    "Application method", "Sprayer", "Amount sprayed", "Amount unit", "Mix volume L", "Run minutes",
    "Reason / target", "WHP days", "Notes", "Status")
  values (to_char(v_date, 'YYYY-MM-DD') || ' · Fertigation · ' || coalesce(p->>'label', ''), v_date, p->>'by',
    v_beds, v_cr, v_pl, p->>'loc', 'Fertigation', 'Fertigation', (p->>'volume')::float8, 'L',
    (p->>'volume')::float8, round((p->>'minutes')::numeric), p->>'reason', v_whp, p->>'notes', 'Logged')
  returning id into v_app;

  insert into spray_application_items ("Name", "Application", "Product", "Rate", "Unit", "Order")
  select to_char(v_date, 'YYYY-MM-DD') || ' — ' || (i->>'p'), array[v_app], array[sp.id],
         round((i->>'t')::numeric, 1)::float8, i->>'u', (i->>'o')::float8
  from jsonb_array_elements(coalesce(p->'items', '[]')) i
  cross join lateral (select s.id from spray_products s where s."Name" = i->>'p'
                      order by coalesce(s."Active", true) desc limit 1) sp
  where coalesce(i->>'p', '') <> '';
  get diagnostics v_items = row_count;

  return jsonb_build_object('apps', 1, 'beds', v_n, 'items', v_items, 'id', v_app);
end $$;

revoke all on function public.fertigation_log_check(jsonb) from public, anon;
revoke all on function public.log_fertigation(jsonb) from public, anon;
grant execute on function public.fertigation_log_check(jsonb) to authenticated;
grant execute on function public.log_fertigation(jsonb) to authenticated;
