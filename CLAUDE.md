# Roseberry Irrigation — notes for Claude Code

This repo is Taylor's irrigation controller app for Roseberry Growers, a certified-organic (ACO) market garden at Roseberry Creek near Kyogle, NSW. It's a web app (installable on a phone), hosted from `main` by GitHub Pages, plus the bridge program on the shed PC that drives the Rain Bird and LinkTap. The app is backed by the farm's Supabase project `xgvmbuqefvpmzfbywqfw`. The same database also backs the Roseberry Planner.

**Who you're working with.** Taylor builds apps by describing what he wants. He doesn't read or debug code, so:
- explain changes in plain words, in terms of what he'll see on screen;
- test changes yourself before handing them over;
- never leave him a half-working state to sort out.

## Files

| File | What it is |
|---|---|
| `index.html` | The irrigation controller. Tabs: Today, Programs, Zones, Health, and **Fertigation**. Signs in with the farm password via supabase-js; storage key `roseberry_irrigation_auth`. |
| `fertigation.html` | The Fertigation tab: the mixer, shown in an `<iframe id="fertFrame">` inside `index.html`. |
| `plots.js` | Shared by both pages: Planner block list, crop-rule tags, plot area/heads maths, and which parts of `fertigation_settings` the Zones tab owns (`OWNED`, `takeOwned`). |
| `supabase/fertigation_migration.sql` | The tables and functions the tab uses. **Already applied** to the live database on 9 Dec 2026. |
| `supabase/fertigation_seed.sql` | The settings as first moved in. **Already applied.** Only inserts when no row exists, so it can't overwrite later saves. |
| `tests/` | Browser tests for the Fertigation tab (`test_fertigation.py`, with a stand-in for Supabase and golden numbers), plus the bridge's own tests (`test_*.py`, run with pytest). See *Testing*. |
| `bridge/`, `service/`, `tools/`, `migrations/`, `config.example.toml` | The irrigation bridge that runs on the shed PC. See *The irrigation bridge*. |
| `android/` | The phone app: the web app in an Android wrapper, with live zone cards. |
| `README.md`, `BRIEF.md`, `docs/` | The bridge's fuller notes and original brief. |

## Flow figures: one set per zone

Each zone's flow lives in `irrigation_zones` (added by `migrations/20261212_1_zone_flow.sql`): `Flow L/min` (whole zone, running normally), `Flow bar` (pump setting when measured), `Flow heads` (overhead: heads on when measured; blank = all), `Flow source`, `Pump bar` (normal watering, blank = 3.6) and `Watered area m2` (blank = `Area width m` × `Area length m`). Taylor edits them on Zones → Edit.

- **Irrigation side** (`zoneFlow`, `zoneRate`, `waterFor` in `index.html`): flow at the pump setting = Flow L/min × √(Pump bar ÷ Flow bar); mm/h = that × 60 ÷ area. A catch-cup `Measured precipitation mm/hr` wins over it; zones with no flow fall back to heads × `Head flow L/hr`. Today, Programs (list and editor), Quick water and Zones show litres and mm per run or cycle.
- **Bridge** (`Zone.flow_now`, `Zone.mm_per_hour` in `bridge/models.py`, same maths): fills `Applied mm` and puts litres in `Notes` on each finished run in `irrigation_events`.
- **Fertigation tab** (`zoneSync()` in `fertigation.html`): an overhead plot on a zone with a flow takes `Flow L/min`, `Flow bar`, `Flow heads` and `Flow source` from the zone. Normal watering pressure (`normalBar`) is the most common zone `Pump bar`. Drip tunnels sharing a zone keep their tape figures for the split, scaled (factor rounded to 0.001) so they add up to the zone's flow. Plots with no zone (hand-valve plots) use their own figures; a plot on a zone with no flow yet falls back to its old figures in the settings.
- `supabase/pump_and_flow_details.sql` adds `Flow measured` (measured vs paper figure), `Flow measured on` and `Fill minutes` (fill-and-flush) to each zone, plus `pump_settings` (one row: the EsyBox's comfortable min/max flow) and `pump_runs` (readings for zones run together: pump bar, flow, gauges, dipstick draw). The Zones tab shows and edits them (Pump card). The mixer takes `pairMax` from `pump_settings."Max flow L/min"` when it's set; `pump_runs` and `Fill minutes` aren't used in any maths yet.
- `supabase/pump_runs_injector.sql` adds `Injector` (name from the mixer's injector list) and `Mainline` (`shut`/`part`/`open`) to `pump_runs`, because gauges and draw depend on both. The Pump card groups readings by injector; the app reads the injector list from `fertigation_settings`.
- **Shed readings feed the mixer** (`supabase/pump_runs_plots.sql`: `Plots` = mixer plot ids, `Jar L`/`Jar s` = jar test). `READ(items)` in `fertigation.html` finds the newest reading with exactly the run's plots on the injector in the loop (or no injector noted). If it drew: verdict "Will draw (measured)", its draw sets inject minutes (a draw typed on the Run tab still wins), and the run sheet shows its in gauge, out gauge target and mainline. If it didn't draw (draw 0): verdict stop, cost 99, so auto-pairing avoids it. Readings are entered on each run card ("Record what you saw on this run") or on the Pump card (plot chips). Readings with no `Plots` aren't matched.
- **Pump setting on the run card** (Taylor, 31 Dec 2026): each run card's Pump row can be typed (`SEL.bars`, per device, keyed by the run's plots like `SEL.draws`; `r.bar` / `r.barSet` in `E.plan`). The injector's flow, verdict, gauges, steps, timeline, log note and "Record what you saw" follow it. Left alone, it's the usual setting (`runBar`), or the matching reading's `Pump bar` if that reading drew. Pairing, drum fill and inject minutes never depend on it. Field flow scales by √pressure; tape flow only drops below the usual setting. The out gauge target scales with inlet psi. Readings only prove a run within 0.25 bar of the typed setting, and never one that takes over 1.25× the reading's flow and more than the pump holds (`fitsFlow`: GH1+2+4+5 was read on 31 Dec with 2 of 4 lines open: 4.8 bar set, 73 L/min, out 44 psi, 2.73 L/min draw).
- Shared valves (Z9, Z12) are split by tape flow (length × lines × each tunnel's tape rating), not tape length alone, so GH1's measured 309 L/h per 100 m still counts.
- The first figures were copied exactly from the mixer's settings, so the golden numbers didn't change. `tests/test_fertigation.py` checks the golden numbers both with and without zone flows.

## One set of settings (Dec 2026): who edits what

Taylor asked that the app not feel like two apps with two sets of settings. Every figure has one place it's typed:
- **Zones → Edit** (`index.html`, "What it waters" card): each plot on that zone, i.e. its entry in `fertigation_settings.data.areas`: name, zone, Planner block/beds, group, beds, bed length, pitch / bed width, drip lines, tape, nozzle, laterals (heads, normally on), crop-rule tags, and the per-plot shed test (jug-test draw, gauges, tested setting). Plots with no controller zone (Back Paddock, I South) are on the **Plots on hand valves** card and keep their own flow there.
- The zone's `Watered area m2` is written from its plots' area when saved (overhead: beds × length × pitch; drip: bed area), so the irrigation side, the bridge and the mixer use one area. "Measured with the normal laterals on" (ticked) saves `Flow heads` = heads on normally ticked laterals.
- **Zones → Pump → Edit**: injectors (and which is in the loop, `injector.active`) and the nozzle/tape list.
- **Fertigation → Settings** (`#setup`): only mixer settings (pressures, thresholds, timings, drum and ruler, backup) plus a read-only plot table.
- The Zones tab saves with `saveFert()` (guarded by `updated_at`, re-applies its change on a clash) and sets `fertChanged`, so the mixer frame reloads next time the tab opens (unless it has unsaved changes). The mixer's *Keep mine* and its "newer copy on this device" both take `areas`, `nozzles`, `injectors` and `injector.active` from the database (`RP.takeOwned`), so they can't undo a Zones-tab change.
- **Venturi tests** (Zones → Edit → each plot): readings in `pump_runs` with just that plot (`Plots = [id]`), one per venturi: drew or not (jar test), pump bar, in/out gauge, mainline. Saved straight away, separate from the zone's Save. The plot's `draw` is only the "draw to assume with no test"; the old `tested` setting shows only on plots that still have it (GH1) and still wins when set.
- **Which venturi a run uses** (`ALT()` and `E.verdict` in `fertigation.html`): the injector in the loop, unless its newest reading for exactly those plots didn't draw (or it has none and the estimate isn't "Will draw") and another venturi's newest reading drew. Then the verdict is "Will draw (swap venturi)", the run uses that reading's draw and gauges, `r.inj` names it, and the steps say "Swap the venturi to …". Taylor asked for this on 12 Dec (D drew on the HR but not the Mazzei).
- **Mainline advice from a mainline-shut reading** (`RP.shutAdvice` in `plots.js`): drop = in − out with the mainline shut (the biggest drop you can get). ≤ 13 psi: won't draw, pair it or raise the pump. Under 22: keep it shut. 22 or more: open slowly until the out gauge reads in − 19 psi. An in gauge pegged at exactly 50 psi is replaced by the inlet worked out from the pump setting. Shown on the run sheet (Mainline valve, Out gauge target, steps) and under each test.

## Alerts on Today

Swiping an alert sideways (touch), or its ✕ (mouse), dismisses it (`dismissAlert` in `index.html`) for every device by setting `Acknowledged at`; dismissed alerts leave Today. Ones about something that's over (`overAndDone`: `program_missed`, `command_failed`) are also closed (`Cleared at`), so the next failure is a new alert. Every other kind stays open and on Health until the bridge clears it: closing one early would make the bridge raise it and message the phone again. While a dismissed critical alert is still open the Today pill says "not fixed yet, see Health". Live status banners (shed PC not checking in, snooze, dry run, pretend device) can't be dismissed.

## Which device isn't answering

Taylor wants every message to name the device to go and check (29 Dec 2026). A request goes phone → internet → shed PC → Rain Bird or LinkTap. `stuckAt()` in `index.html` works out where it's stuck: this phone (reads failing), the shed PC (`bridgeAlive()` false, or a `pending` request nobody picked up), or the controller (request `sent`, or `pending` behind one that is). A `sent` request proves the shed PC has it, so never blame the PC for it; the Rain Bird's `Online` flag lags by minutes. `plain()` turns the bridge's technical errors into plain words, and the bridge's own alerts use `RAINBIRD_SILENT` (`bridge/core.py`). With the shed PC quiet, other devices show "Not known".

## Fertigation tab — how it fits together

- **Origin.** It started as a Claude artifact called "Fertigation Mixer" and was moved into this repo on 9 Dec 2026. That old artifact is no longer the source; edit `fertigation.html` here. Changes made in the artifact don't reach this app.
- **Sign-in.** `index.html` sets `window.RB_SB = sb`. The frame uses that client, so there's one sign-in and one token refresher; don't create a second client inside the frame. Opened on its own (outside the frame), `fertigation.html` creates its own client with the same storage key.
- **Loading.**
  - `index.html` sets the frame's `src` the first time the tab is opened; it isn't loaded before then.
  - The boot script (`<script id="boot">`, at the end of the file) loads the settings row and `irrigation_zones`, puts them on `window.__FERT`, then runs the main code from `<script type="text/plain" id="main">`.
  - With no signal it falls back to the last copy on the device: localStorage keys `fert-state` and `fert-zones`.
  - The run selection is kept per device under `fert-sel`.
- **Settings live in the database, not in code.** `public.fertigation_settings`, one row with `id = 'main'`, holds plots, nozzles, injectors (edited on the Zones tab), and products, recipes, drum and pressure settings (edited in the mixer). A shared "plan sent to phone" lives inside that same data under `plan`.
  - Saving is an update guarded by `updated_at`. If another device saved first, Taylor is asked *Load theirs* / *Keep mine*.
  - A trigger copies every replaced version into `fertigation_settings_history`. To restore one, copy its `data` back into `main`.
  - **Don't hard-code farm data in the code.** Change it in the settings row, or let Taylor change it on the Zones tab or in Settings. `migrate()` in the main script adds defaults for any new fields.
- **Access.** Row-level security is on. The farm login (`authenticated`) can read and write the settings and read the history; `anon` gets nothing.
- **Logging to the Planner** goes through two database functions; the browser never sends raw SQL.
  - `fertigation_log_check(p jsonb)` returns rows `(k, v)`. `k='dup'` is a fertigation already logged on those beds that day; `k='found'` is a product name that exists in `spray_products`.
  - `log_fertigation(p jsonb)` inserts **one `spray_applications` row per drum**, with `"Application method" = 'Fertigation'`, plus one `spray_application_items` row per product.
  - **Fertigation is logged as a spray record, never as a fertiliser record** (Taylor's rule).
  - It fills in Beds and the active Plantings (In ground or Harvesting, not Failed or Skipped) and their Crops. WHP is the largest of the products'; where a product name appears twice, the active row is used.
  - Payload shape: `{date, by, reason, label, loc, notes, volume, minutes, targets:[{block, beds:[...]|null}], items:[{p, u, t, o}]}`. `beds: null` means the whole block. Drip plots send `GH-1-1`…`GH-1-6` style names for beds with any line on.
  - Products map to Planner names through each product's `sprayName`, for example Supa K30 → `Supa-K`, Manganese Essentials → `Manganese Liquid`, Tri-Kelp → `Kelp`. Molasses and Copper Essentials have no Planner product yet, so they're left off the record.

## Ground rules

1. **Don't change the calculations without checking.** The drum fill, pairing, will-it-run verdict, pressures and run times come from measurements Taylor made in the shed.
   - After any edit, run `python tests/test_fertigation.py`. The golden numbers in `tests/fertigation_golden.json` must still match.
   - If a change is meant to alter the numbers, show Taylor the before and after, and update the golden file only once he agrees.
2. **Organic compliance.** Every product must be allowed under ACO. Products tagged `restricted` (Manganese Essentials) always carry the ACO caution: only for a documented or observed need.
3. **Keep it simple on screen.** Taylor has asked for:
   - run timings as **minutes only, never clock times**;
   - drum switch levels shown as **litres, ruler cm and estimated run minutes** together;
   - plain language, nothing cluttered ("that's too confusing" was the feedback that shaped the Run tab).
4. **Database changes.** New tables and functions go in a new `supabase/*.sql` file in the repo as well as being applied. Keep RLS on (`authenticated` only). Remember the Planner shares these tables.
5. **Never write to the Planner tables from code paths other than the logging functions** without asking Taylor.

## The shed injector setup (what the maths models)

- **The loop.** One 200 L drum feeds a venturi injector in a loop in the shed. A part-open **mainline valve** runs alongside the injector, with **in and out pressure gauges** either side of the venturi. The pump is an **EsyBox**, set in bar. All field plots, the Back Paddock and the tunnels GH1–GH5 run off this same injector and drum.
- **Injector in use: HR VENTURI-5 (20 mm)**, the old "Fertigator", in the loop since 1 Dec 2026.
  - It passes about **32 L/min at 4.8 bar** (about 28 at 3.6 bar), scaled by √(inlet psi). Inlet psi is pump bar × 14.5 minus about 4 psi filter loss.
  - **It only draws at 4.8 bar.** At 3.6 bar Taylor saw 52 in / 41 out with no suction.
  - At 4.8 bar the inlet is about 63 psi. Set the out gauge to **45 psi (40 at the lowest)**, keeping a 15–20 psi drop.
  - **A drop of 13 psi or less doesn't draw; about 18 psi draws 1.0–1.3 L/min.**
  - The in gauge maxes at 50 psi (a 0–100 psi gauge would read it properly). The sight-glass float is missing, so draw is read off a dipstick.
- **Mazzei 878-03 (1")** was retired on 1 Dec. It passes about 43 L/min at about 48 psi in, so no single field plot gave it enough flow.
- **How a venturi draws.** It only sucks when the zone needs **more** flow than the injector passes. The extra goes through the part-open mainline, and closing the mainline down raises the pressure drop across the injector.
- **The verdict** (`E.verdict`). Q is what the injector passes at that pressure; the extra flow is zone flow minus Q.

  | Zone flow | Verdict |
  |---|---|
  | ≥ Q + `margin` (12) | Will draw |
  | ≥ Q + `edge` (3) | Marginal, expect a slow draw |
  | Lower | Won't draw |
  | Above `pairMax` (90 L/min) | Too much for the pump |

  A plot marked `tested` uses its tested setting instead.
- **Pressures.**
  - Field: fertigate at 4.8 bar (`fertBar`), out gauge 40–45 psi.
  - Drip tunnels: `dripBar` 3.6 bar, out gauge 31–34 psi.
  - Normal irrigation: 3.6 bar (`normalBar`).
  - BAM's label says max 60 psi, which gives a caution at 4.8 bar.
- **GH1 tested on 3 Dec:** pump 4.8 bar, **mainline fully shut**, 33.5 L/min, in 60+ / out 45 psi, 1 L in 50 s (1.2 L/min draw). Tape flow stays near normal because the injector takes up the extra pressure.
- **Earlier tunnel reading (Dec):** GH2 + GH4 + GH5 at 3.6 bar, mainline part-open, pump 52 L/min, in 49 / out 36 psi.
- **Low-pressure warning.** Closing the mainline further gave 30 L/min with 16 psi out. That under-pressures the tape; the out gauge should sit near 32 psi.
- **Measured draws (L/min):** D 1.0, F 1.33, H 1.2, E 0.36, GH1 1.2. The default when unmeasured is 1.2.
- **E + H paired didn't draw** at pump 57.3 L/min, in about 60 / out 43 psi. Likely causes:
  - the drop was too small at that inlet pressure, or there's a suction-side blockage;
  - to check: the out gauge should read 38–40, check the loop valves, a thumb test on the suction line, and Sili-Cal residue.
  - **Still unresolved.**

## How the calculator works

- **Flow per plot.** (Comes from the plot's irrigation zone when it has a flow; see *Flow figures*.)
  - Overhead plots use the measured `flow` at `flowBar`, scaled to the fertigation pressure by √(fertBar / flowBar) and by heads on ÷ heads measured. Each lateral has its own hand valve.
  - Drip plots: lines on × bed length × tape L/h per 100 m ÷ 6000. GH1 is measured at 309 L/h per 100 m; the others use the 340 tape rating.
- **Dose area.**
  - Overhead dose on the **whole plot area**: beds × bed length × 1.1 m pitch, scaled by heads on.
  - Drip dose on **bed area only** (0.75 m beds, no paths), counting only beds with a line on.
  - Rates are per 100 m², so the drum total = rate × total area ÷ 100.
- **Pairing** (`E.suggest`). An exact search over every grouping:
  - at most `maxPerRun` (3) plots per run, field and drip never mixed;
  - cost = verdict cost + 2.5 for each extra plot + an evenness penalty.
- **Paired runs split product by flow, not area.** Each plot's dose = its share of the flow ÷ its share of the area. A plot more than `unevenTol` (±15%) off gets a dose-evenness warning.
- **Drum fill.** Sized so the shortest run still injects for at least `minInject` (10) minutes, rounded to 5 L, capped at 200 L. It also respects each product's minimum dilution (`minDil`). Taylor can type his own fill instead.
- **Run sequence.** Each run gets its share of the drum. It injects for stock ÷ draw minutes and switches at a drum level.
  - The drum is 57 cm across, with a stick-on ruler reading 1 cm at the base and 88 cm at the top. cm = 1 + litres × 1000 ÷ (π × 28.5²). Calibration marks (`marks`) override this.
  - Times added to the run: mix 10 min, pre-wet (overhead 8 / drip 10 min) before the first run only, changeover 2 min, rinse 5 L.
  - After the run, field plots go back to normal irrigation (`flushMode: irrigate`) and drip gets a 15 min flush.
- **Rate sources.** Each product shows its label range (`fertMin`–`fertMax` L or kg/ha) and Alan's figure (`alan`, from the agronomist's program), with preset buttons, so Taylor can see where a rate came from. A rate above the label maximum for any plot is a stop.

## Mixing rules (`/* rules */` in `E.plan`)

**Stops:**

| Combination | Why |
|---|---|
| BAM + any sulphate (SO4) or copper | Kills the microbes |
| Boron Essentials + acidic inputs, Cu or SO4 trace elements | Label: not compatible |
| Copper + soluble Ca or P | Label: not compatible |
| Manganese Essentials + soluble Ca or P | Label: not compatible |
| Tri-Kelp + acidic inputs | Label: incompatible |
| Any product needing a label rate it doesn't have | No rate on file |
| Drum fill below the dilution minimum | Too concentrated |

**Cautions:**
- acidic + alkaline in one mix: jar test first;
- potassium citrate (Supa K30, K-Rich) with copper;
- Rapid-Cal must run alone;
- two boron sources in one mix;
- ACO restricted input;
- field and tunnels sharing one drum get the same mix;
- BAM above 60 psi.

**Plot tags give cautions only**, because the soil tests are over a year old and Taylor asked for the old hard bans to go:
- `noN`: check EC or sap nitrate first;
- `noP`: only with a recent test or a clear reason;
- `noBoron`, `halfBoron`: under a roof boron builds up;
- `pShort`: the I Block P note.

Sili-Cal (B) carries boron, so Alan's Mix 2 alternates week A (with Sili-Cal B) and week B (without).

**Current programs, for context:**
- **Field:** Alan's Mix 2 with Nutri-Sea: Nutri-Sea 100 + Sili-Cal B 70 + molasses 50 + BAM 50 mL per 100 m², alternating weeks.
- **Tunnels:** a two-week rotation. Week A: Monday Nutri-Sea + Sili-Cal B, Wednesday Supa K. Week B: Monday Nutri-Sea + Gyp-Life.
- **Tunnel K:** Supa K30 at 30 L/ha per fortnight, on bed area. Either 150 mL per 100 m² weekly or 300 fortnightly, never both.
- **Manganese:** Manganese Essentials added after Mn deficiency was seen. Label 3–7 L/ha.

## Plots, Planner blocks and irrigation zones

Each plot in the settings has a `zoneId` pointing at `irrigation_zones.id`. Its zone is picked on the plot (Zones → Edit), and the run sheet shows the zone and its Rain Bird station.

| Plot | Planner block | Zone | Controller |
|---|---|---|---|
| D (14 beds × 15 m, lavender, 54.4 L/min at 4.8 bar) | D | Z4 | Rain Bird station 6 |
| E (21 beds, one lateral off) | E | Z5 | Rain Bird station 7 |
| F (20 beds, lavender since Dec, 60 L/min at 4.8 bar) | F | Z6 | Rain Bird station 8 |
| G (20 beds, design flow only) | G | Z7 | Rain Bird station 9 |
| H (20 beds) | H | Z8 | Rain Bird station 10 |
| AB South / AB North (12 + 12 × 30 m) | AB | Z1 / Z2 | Rain Bird station 4 / 3 |
| C (16 × 30 m) | C | Z3 | Rain Bird station 5 |
| I North | I | Z10 | Rain Bird station 11 |
| I South | I | none | Its old solenoid (Z9) now feeds the GH1/GH2 drip. Check whether this zone still exists. |
| Back Paddock (own pump, 4.2 bar, ~80 L/min) | not set | none | Ball valve, opened by hand |
| GH1, GH2 (28 m, 6 beds × 4 lines) | GH-1, GH-2 | **Z9, shared solenoid** | Rain Bird station 14 |
| GH3 (20 m) | GH-3 | Z11 | Rain Bird station 12 (moving to LinkTap) |
| GH4, GH5 (20 m) | GH-4, GH-5 | **Z12, shared solenoid** | Rain Bird station 13 (moving to LinkTap) |

- **Shared solenoids.** Opening Z9 waters both GH1 and GH2, and Z12 waters both GH4 and GH5. `zoneWarn()` flags a shared tunnel that's in a different run, or not ticked (shut its hand valves).
- **Design figures.** Plots marked "Design figure" haven't been measured, and the app asks Taylor to measure them.

## Automatic zone control (planned next step)

Taylor wants fertigation runs to open and close the zones themselves. What's ready:
- every plot has its `zoneId`;
- `zoneSteps(plan)` (exposed as `window.__Z.zoneSteps`) returns, for each run, the zones it opens, the plots needing a hand valve, and rough minutes (pre-wet + inject + flush).

Before building it:
- **Taylor has said he can't run multiple Rain Bird stations at once.** Paired runs (for example E + H, or GH1 + GH2 + GH4 + GH5) open two or more stations together. Find out how the controller and bridge handle that before relying on it. It may need the stations run sequentially, which changes the pairing maths.
- **Read how `index.html` builds `irrigation_commands`** (the `Steps` jsonb, `Program`, `Mode`) and send fertigation runs the same way the app already sends programs. Respect each zone's `Max minutes`.
- **Drum changeovers still need a person** (switching levels, the mainline valve, stirring), so automation should prompt and wait rather than run the whole sequence blind.
- **Show Taylor exactly what will open, and for how long, before anything starts.**

## Open items (waiting on Taylor)

- Bed counts differ from the Planner:
  - C is 24 beds in the Planner and 16 in the mixer;
  - AB is 22 in the Planner and 12 + 12 in the mixer;
  - I is 12 in the Planner and 26 in the mixer.
- GH2–GH5 flows are tape-rating estimates. Measure them (enter the zone total on Zones → Edit), and confirm the drip lines per bed in each.
- Overhead mm uses the Planner's zone area (width × length). For D that's 25.3 × 15 m (looks like the DXF's 23 beds) while the mixer uses 14 beds; confirm, then set `Watered area m2` if needed.
- The Back Paddock's Planner block and true layout: 12 × 45 m, or the 5 × 60 m in the potato notes? It may need splitting into B and C if they have separate valves.
- Whether I South still exists as an overhead zone.
- Whether to add Molasses (and Copper Essentials) to the Planner's `spray_products`, so they appear on logged records.
- The E + H paired run not drawing (see above).

## The irrigation bridge

The bridge is the program on the shed PC that actually turns water on and off. The web app never talks to the controllers; it only writes requests to Supabase.

- **What it does.**
  - Picks up requests from `irrigation_commands` (start, stop, quick water, run a queue of zones, snooze), checks them against the safety rules in `bridge/safety.py`, sends them to the Rain Bird (ESP-ME3 + LNK2, stations) or the LinkTap gateway (over MQTT, via Mosquitto), and marks each request done, rejected or failed with a plain reason.
  - Runs the programs saved in `irrigation_programs` (`bridge/programs.py`), including rain skip, heat-only programs and topping up a zone a controller restart cut short.
  - Records each finished run in `irrigation_events`, reports controller status in `device_status`, reads the Ecowitt weather station, and sends alerts by ntfy only (no email).
  - Every start is sent with its run time, so a zone still stops by itself if the bridge or the PC dies.
  - **One Rain Bird station at a time** (`rainbird_at_once = 1` in `config.toml`); a second start is refused with "already running; stop it first". Rain Bird has no "stop one station" command, only "stop everything". This matters for paired fertigation runs.
- **Where it runs.** On the shed PC, from `C:\irrigation`, using the Python in `C:\irrigation\venv`. Keep the bridge files at the paths they're at in this repo (`bridge/`, `service/`, etc.); the scheduled task runs `venv\Scripts\python.exe -m bridge` from that folder.
- **Starting and restarting.**
  - It runs as a Windows scheduled task, **"Irrigation Bridge"**, as SYSTEM. It starts with the PC and the task re-starts it within 10 minutes if it dies. Set up once with `service\install-task.ps1` (Admin PowerShell).
  - It reads its code and `config.toml` when it starts, so **pulling new code or changing settings does nothing until it restarts**. To restart: Task Scheduler > "Irrigation Bridge" > End, then Run (or restart the PC). Check on it with `service\status.ps1`, or the Health tab in the app.
  - Only one copy can run at once; a second copy refuses to start.
  - **Don't restart it, or run anything against the real Rain Bird or LinkTap, without asking Taylor first**, and never while he's not on site.
- **`config.toml` stays on the shed PC.** It holds the Rain Bird password, LinkTap/MQTT login, the Supabase service key and the ntfy topic/token. It's in `.gitignore` and must never be committed (this repo is public). `config.example.toml` is the blank template; add new settings there with empty values. `logs/`, `data/` and `scratch/` also stay local.
- **Pump power from Home Assistant** (`bridge/pump.py`, `[homeassistant]` in `config.toml`, off by default). Home Assistant runs in VirtualBox on the shed PC and reads the pump's Meross MSS310 plug; the bridge reads its watts every 30 s, writes the `pump` row in `device_status` (shown on Today and Health) and alerts on "zone watering, no pump power" and "pump running, no zone". Watch-only: never switches the plug. Home Assistant only watches; the app and bridge stay in charge of water (Taylor's decision), so don't add Home Assistant's Rain Bird or LinkTap integrations.
- **Water reports** (`bridge/flow.py`, `[homeassistant] esybox_prefix`, blank = off; table `irrigation_run_water` from `supabase/run_water.sql`). While a zone the pump feeds is running, the bridge notes the plug's watts (30 s) and the EsyBox's own flow and pressure from Home Assistant's DAB Pumps integration, which only refreshes every 5–6 min. When the run ends it saves one row: average steady flow (after 2 min of filling), litres, pressure, and checks (flow stopped, changed part-way, pump never ran, hardly any flow, or 15% off the zone's usual at the same pressure). The Nursery's LinkTap is on the same pump, so readings taken while another valve is open aren't used. Today shows the last cycle; Zones → Recent runs shows them all, newest first, about two weeks at a time ("Show older reports"); a program's finish message adds the litres and anything to check. Read-only: it never changes a zone's flow figure or `Applied mm`, and raises no alerts. The integration also has buttons and settings for the pump; never call them.
- **Restarting the Rain Bird at its plug** (`bridge/restart.py`, `[homeassistant] rainbird_switch`, blank = off by default). Taylor put a second Meross plug on the Rain Bird (24 Dec 2026) and asked for it to be turned off and on when it stops answering. The bridge decides; Home Assistant only passes the switch on, so its watch-only role for water stands. After 10 min with no answer: off 15 s, on, confirm. Never while a run could still be going, with the router unreachable, or with the plug already off; an hour apart, 4 a day. `data/rainbird_plug.json` is written before the plug goes off so an interrupted restart is finished at the next start-up. `config.py` refuses the pump's plug here.
- **LinkTap status to Home Assistant** (`bridge/ha_mqtt.py`, `[homeassistant] share_linktap`, off by default). After each LinkTap poll the bridge publishes retained MQTT discovery sensors on Mosquitto: device "LinkTap gateway" (Online, Last report) and one device per valve named after its zone (Watering, Radio link, Problem, Battery, Signal, Flow, Water this run, Time left, Last seen). Sensors only: no switch or command topic, and it subscribes to nothing. Bridge stops → its MQTT will makes everything unavailable; gateway silent → valve entities unavailable. Needs Home Assistant's MQTT integration pointed at the shed PC's Mosquitto.
- **Testing the bridge.** `venv\Scripts\python.exe -m pytest` runs its tests against stand-in controllers; nothing is sent to the real ones.

## Testing

```
pip install playwright && python -m playwright install chromium
python tests/test_fertigation.py
```

The bridge's tests: `venv\Scripts\python.exe -m pytest` (needs `requirements-dev.txt`).

The test serves the repo locally and replaces supabase-js with `tests/mock_supabase.js`. It checks:
- the tab loads;
- the phone plan and zone labels show;
- the golden numbers match;
- logging sends the right payload;
- save, conflict and keep-mine work;
- the tab works inside `index.html` with one shared client;
- signed out shows the sign-in message.

It uses the settings in `supabase/fertigation_seed.sql` as its fixture, so it doesn't depend on the live database. To check the database functions without leaving records, run them inside a transaction that ends in an exception, so everything is rolled back.

## Deploying

Merge to `main` and the app updates; reopen it on the phone to pick up the change. Work on a branch and open a pull request for anything non-trivial, so Taylor can look before it goes live.
