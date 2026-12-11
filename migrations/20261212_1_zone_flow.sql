-- One set of measured flow figures per zone (12/12/2026).
--
-- The irrigation app (Today, Programs, Zones), the Fertigation tab and the bridge all read
-- these, so a flow measured once is used everywhere:
--   * irrigation: litres and mm for each run and each program cycle;
--   * fertigation: each overhead plot's flow (and drip tunnels are scaled to the zone total);
--   * bridge: "Applied mm" and litres on each finished run in irrigation_events.
--
-- Flow is what the zone takes running normally (hand valves as usual, not injecting), at the
-- pump pressure it was measured at. Anything else is worked out from it:
--   flow at the normal pump setting = Flow L/min x sqrt(Pump bar / Flow bar)
--   mm = litres / watered area (Watered area m2, else Area width m x Area length m)
--
-- The planner patches zones with only the fields it knows about, so it leaves these alone.

alter table public.irrigation_zones
  add column if not exists "Flow L/min" double precision,     -- measured (or design) flow, whole zone
  add column if not exists "Flow bar" double precision,       -- EsyBox setting when it was measured
  add column if not exists "Flow heads" double precision,     -- overhead: heads running when measured (blank = all)
  add column if not exists "Flow source" text,                -- where the figure came from, and when
  add column if not exists "Pump bar" double precision,       -- EsyBox setting for normal irrigation of this zone
  add column if not exists "Watered area m2" double precision; -- area for mm; blank = Area width m x Area length m

alter table public.irrigation_zones
  add constraint irrigation_zones_flow_chk check ("Flow L/min" is null or ("Flow L/min" >= 0 and "Flow L/min" <= 500)),
  add constraint irrigation_zones_flow_bar_chk check ("Flow bar" is null or ("Flow bar" > 0 and "Flow bar" <= 10)),
  add constraint irrigation_zones_pump_bar_chk check ("Pump bar" is null or ("Pump bar" > 0 and "Pump bar" <= 10)),
  add constraint irrigation_zones_area_chk check ("Watered area m2" is null or "Watered area m2" > 0);

-- First figures: copied exactly from the Fertigation tab's plots (fertigation_settings, 9 Dec),
-- so its numbers don't change. Drip zones are the sum of their tunnels; their watered area is
-- bed area only (0.75 m beds), the same area the mixer doses on. Only fills blanks.
update public.irrigation_zones as z
   set "Flow L/min" = coalesce(z."Flow L/min", m.flow),
       "Flow bar"   = coalesce(z."Flow bar", m.bar),
       "Flow heads" = coalesce(z."Flow heads", m.heads),
       "Flow source" = coalesce(z."Flow source", m.src),
       "Pump bar"   = coalesce(z."Pump bar", 3.6),
       "Watered area m2" = coalesce(z."Watered area m2", m.area)
  from (values
    ('d902bde0-31fc-422a-b463-cb83585b406e', 46.5, 3.6, 10::float, 'Design figure — not yet measured', null::float),           -- Z1  AB South
    ('48fea4b9-d2ca-4564-ac9d-f49c4cd80b2f', 46.5, 3.6, 10, 'Design figure — not yet measured', null),                           -- Z2  AB North
    ('688904ef-5fb1-4664-86b6-ed07d96c64a8', 46.5, 3.6, 10, 'Design figure — not yet measured', null),                           -- Z3  Plot C
    ('46d6d00d-e1a6-437f-8646-bdda473fa236', 54.4, 4.8,  9, 'Measured 1 Dec at 4.8 bar: 54.4 normal, ~36 while injecting (VENTURI-5, out ~45 psi). At 3.6 bar: 46.6', null), -- Z4 Plot D
    ('2c818364-ebd9-4f78-82e4-2a80416e55da', 33.5, 3.6,  6, 'Measured 20 Nov at 3.6 bar, 2 of 3 laterals (32 with bypass shut)', null), -- Z5 Plot E
    ('c64b1ff3-1e5d-4739-9afe-5c8eab797951', 60,   4.8,  9, 'Measured 1 Dec at 4.8 bar with lavender: 60 normal, 43.5 while injecting (VENTURI-5). At 3.8 bar: 50.4', null), -- Z6 Plot F
    ('f7ee07b3-8c15-4a92-97c5-2f5a9b4b595f', 41.9, 3.6,  9, 'Design figure from irrigation plan v6 — not yet measured', null), -- Z7  Plot G
    ('fde175f6-6edd-4b2d-92c1-3a6074786446', 39.2, 3.6,  9, 'Measured 20 Nov at 3.6 bar (37 with bypass shut)', null),        -- Z8  Plot H
    ('28a11f71-3b64-4bff-9552-1112a1f274a9', 72.7, 3.6, null, 'GH1 measured 3 Dec (34.6 L/min, 309 L/h per 100 m) + GH2 from tape rating (38.1 L/min). Not yet measured together', 252), -- Z9 GH1+GH2 drip
    ('d098db63-1fb8-4d0d-8b85-7b69bd2f3358', 46.5, 3.6, 10, 'Design figure — not yet measured', null),                           -- Z10 I North
    ('51df90c2-e35c-4ee9-af4c-a5b69a23c418', 27.2, 3.6, null, 'From tape rating (340 L/h per 100 m), 6 beds x 4 lines x 20 m — not yet measured', 90),  -- Z11 GH3 drip
    ('1fdd0566-4db7-409b-a1e7-ebdd1a660757', 54.4, 3.6, null, 'From tape rating (340 L/h per 100 m), GH4 + GH5, 6 beds x 4 lines x 20 m each — not yet measured', 180) -- Z12 GH4+GH5 drip
  ) as m(id, flow, bar, heads, src, area)
 where z.id = m.id;
