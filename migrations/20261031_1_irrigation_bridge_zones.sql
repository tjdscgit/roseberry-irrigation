-- Irrigation bridge, part 1 of 2: which controller outlet each zone is, and its safety cap.
--
-- Adds bridge-only columns to irrigation_zones. The planner patches zones with only the
-- fields it knows about, so editing a zone in the planner leaves these alone.
--
-- A zone is controllable only when it has a Controller, an outlet (Station for Rain Bird,
-- Device ID for LinkTap) AND a Max minutes. Anything missing = the bridge refuses to run it.
-- Rain Bird stations 1 (Old Greenhouse), 2 (Seedlings), 15 and 16 get no zone, so the
-- bridge will never run them.

alter table public.irrigation_zones
  add column if not exists "Controller" text,               -- 'Rain Bird' | 'LinkTap'
  add column if not exists "Station" integer,               -- Rain Bird station 1-16, or outlet on a multi-zone LinkTap
  add column if not exists "Device ID" text,                -- LinkTap end-device dev_id
  add column if not exists "Max minutes" double precision,  -- per-zone cap; the bridge also has a 120 min farm-wide cap
  add column if not exists "Automation enabled" boolean default false,  -- for later scheduled watering; manual runs ignore it
  add column if not exists "Expected flow L/hr" double precision;       -- for pump limits and run checks, once measured

alter table public.irrigation_zones
  add constraint irrigation_zones_controller_chk check ("Controller" in ('Rain Bird', 'LinkTap')),
  add constraint irrigation_zones_station_chk check ("Station" between 1 and 16),
  add constraint irrigation_zones_max_minutes_chk check ("Max minutes" > 0 and "Max minutes" <= 240);

-- One zone per physical outlet, so two zones can never both claim station 4.
create unique index if not exists irrigation_zones_rainbird_station_idx
  on public.irrigation_zones ("Station") where "Controller" = 'Rain Bird';
create unique index if not exists irrigation_zones_linktap_outlet_idx
  on public.irrigation_zones ("Device ID", coalesce("Station", 0)) where "Controller" = 'LinkTap';

-- Existing zones -> Rain Bird stations (from the Rain Bird app, 31/10/2026).
-- Overhead field zones capped at 60 min (~7 mm at ~7 mm/hr); drip at 120.
update public.irrigation_zones as z
   set "Controller" = 'Rain Bird', "Station" = m.station, "Max minutes" = m.max_minutes
  from (values
    ('d902bde0-31fc-422a-b463-cb83585b406e',  4,  60),  -- Z1  AB South
    ('48fea4b9-d2ca-4564-ac9d-f49c4cd80b2f',  3,  60),  -- Z2  AB North
    ('688904ef-5fb1-4664-86b6-ed07d96c64a8',  5,  60),  -- Z3  Plot C
    ('46d6d00d-e1a6-437f-8646-bdda473fa236',  6,  60),  -- Z4  Plot D
    ('2c818364-ebd9-4f78-82e4-2a80416e55da',  7,  60),  -- Z5  Plot E
    ('c64b1ff3-1e5d-4739-9afe-5c8eab797951',  8,  60),  -- Z6  Plot F
    ('f7ee07b3-8c15-4a92-97c5-2f5a9b4b595f',  9,  60),  -- Z7  Plot G
    ('fde175f6-6edd-4b2d-92c1-3a6074786446', 10,  60),  -- Z8  Plot H
    ('28a11f71-3b64-4bff-9552-1112a1f274a9', 14, 120),  -- Z9  Tunnels 1 & 2 drip (Rain Bird calls it "I South")
    ('d098db63-1fb8-4d0d-8b85-7b69bd2f3358', 11,  60)   -- Z10 I North
  ) as m(id, station, max_minutes)
 where z.id = m.id;

-- New zones. Block is left blank: the greenhouses are moving to LinkTap 4-zone controllers
-- soon, so they aren't tied to planner beds yet (a blank Block also keeps them off the
-- planner's per-block zone cards).
insert into public.irrigation_zones ("Name", "Block", "Controller", "Station", "Device ID", "Max minutes", "Order", "Notes")
select v.name, '', v.controller, v.station, v.device_id, v.max_minutes, v.ord, v.notes
  from (values
    ('Z11 — Greenhouse 3',      'Rain Bird', 12, null::text,         120, 11, 'Rain Bird station 12 ("GH 1"). Moving to a LinkTap 4-zone controller.'),
    ('Z12 — Greenhouses 4 & 5', 'Rain Bird', 13, null::text,         120, 12, 'Rain Bird station 13 ("GH 2"). Moving to a LinkTap 4-zone controller.'),
    ('Z13 — Nursery',           'LinkTap',   null::int, 'DFC16835004B1200', 120, 13, 'LinkTap TapLinker valve on gateway 08996835004B1200.')
  ) as v(name, controller, station, device_id, max_minutes, ord, notes)
 where not exists (select 1 from public.irrigation_zones z where z."Name" = v.name);
