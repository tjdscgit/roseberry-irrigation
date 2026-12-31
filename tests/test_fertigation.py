"""Browser tests for the Fertigation tab, with a stand-in for Supabase (tests/mock_supabase.js).
Run from the repo root:  pip install playwright && python -m playwright install chromium && python tests/test_fertigation.py
Exits non-zero if anything fails. Golden numbers are in tests/fertigation_golden.json."""
import datetime, json, re, subprocess, time, sys, os, shutil
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
GOLD = json.load(open(os.path.join(ROOT, 'tests', 'fertigation_golden.json')))
from playwright.sync_api import sync_playwright

seed = json.loads(re.search(r'\$fert\$(.*)\$fert\$', open(os.path.join(ROOT, 'supabase', 'fertigation_seed.sql')).read(), re.S).group(1))
ZONES = [
 {"id":"d902bde0-31fc-422a-b463-cb83585b406e","Name":"Z1 — AB South","Controller":"Rain Bird","Station":4,"Order":1},
 {"id":"48fea4b9-d2ca-4564-ac9d-f49c4cd80b2f","Name":"Z2 — AB North","Controller":"Rain Bird","Station":3,"Order":2},
 {"id":"688904ef-5fb1-4664-86b6-ed07d96c64a8","Name":"Z3 — Plot C","Controller":"Rain Bird","Station":5,"Order":3},
 {"id":"46d6d00d-e1a6-437f-8646-bdda473fa236","Name":"Z4 — Plot D","Controller":"Rain Bird","Station":6,"Order":4},
 {"id":"2c818364-ebd9-4f78-82e4-2a80416e55da","Name":"Z5 — Plot E","Controller":"Rain Bird","Station":7,"Order":5},
 {"id":"c64b1ff3-1e5d-4739-9afe-5c8eab797951","Name":"Z6 — Plot F","Controller":"Rain Bird","Station":8,"Order":6},
 {"id":"f7ee07b3-8c15-4a92-97c5-2f5a9b4b595f","Name":"Z7 — Plot G","Controller":"Rain Bird","Station":9,"Order":7},
 {"id":"fde175f6-6edd-4b2d-92c1-3a6074786446","Name":"Z8 — Plot H","Controller":"Rain Bird","Station":10,"Order":8},
 {"id":"28a11f71-3b64-4bff-9552-1112a1f274a9","Name":"Z9 — GH-1 & GH-2 (drip)","Controller":"Rain Bird","Station":14,"Order":9},
 {"id":"d098db63-1fb8-4d0d-8b85-7b69bd2f3358","Name":"Z10 — I North","Controller":"Rain Bird","Station":11,"Order":10},
 {"id":"51df90c2-e35c-4ee9-af4c-a5b69a23c418","Name":"Z11 — Greenhouse 3","Controller":"Rain Bird","Station":12,"Order":11},
 {"id":"1fdd0566-4db7-409b-a1e7-ebdd1a660757","Name":"Z12 — Greenhouses 4 & 5","Controller":"Rain Bird","Station":13,"Order":12},
 {"id":"4613aa94-375b-4ba5-abcc-b706f27bd23e","Name":"Z13 — Nursery","Controller":"LinkTap","Station":None,"Order":13}]
# The same zones with the shared flow figures from migrations/20261212_1_zone_flow.sql (parsed, so the test
# follows the migration), plus the Planner's area sizes the irrigation side uses for mm.
FLOWROWS = re.findall(r"\('([0-9a-f-]{36})',\s*([\d.]+),\s*([\d.]+),\s*(null|\d+)(?:::float)?,\s*'([^']*)',\s*(null|\d+)(?:::float)?\)",
                      open(os.path.join(ROOT, 'migrations', '20261212_1_zone_flow.sql')).read())
AREAS = {'46d6d00d-e1a6-437f-8646-bdda473fa236': (25.3, 15), 'fde175f6-6edd-4b2d-92c1-3a6074786446': (22, 15)}
assert len(FLOWROWS) == 12, len(FLOWROWS)
ZONES_FLOW = []
for z in ZONES:
    r = next((r for r in FLOWROWS if r[0] == z['id']), None)
    z2 = dict(z, **{'Max minutes': 60, 'Flow L/min': None, 'Flow bar': None, 'Flow heads': None, 'Flow source': None, 'Pump bar': None, 'Watered area m2': None})
    if r:
        z2.update({'Flow L/min': float(r[1]), 'Flow bar': float(r[2]), 'Flow heads': None if r[3] == 'null' else float(r[3]),
                   'Flow source': r[4], 'Pump bar': 3.6, 'Watered area m2': None if r[5] == 'null' else float(r[5])})
    z2.update({'Flow measured': False, 'Flow measured on': None, 'Fill minutes': None})
    if z['id'] in AREAS: z2['Area width m'], z2['Area length m'] = AREAS[z['id']]
    ZONES_FLOW.append(z2)
# Which zones are measured, and the pump tables, from supabase/pump_and_flow_details.sql
PUMPSQL = open(os.path.join(ROOT, 'supabase', 'pump_and_flow_details.sql')).read()
for zid, d in re.findall(r"\('([0-9a-f-]{36})', '(\d{4}-\d\d-\d\d)'\)", PUMPSQL):
    next(z for z in ZONES_FLOW if z['id'] == zid).update({'Flow measured': True, 'Flow measured on': d})
PUMP = {'id': 'main', 'Pump': 'EsyBox', 'Min flow L/min': None, 'Max flow L/min': float(re.search(r"'EsyBox', (\d+)", PUMPSQL).group(1)), 'Notes': None}
EH = {'id': 'r1', 'Zones': ['2c818364-ebd9-4f78-82e4-2a80416e55da', 'fde175f6-6edd-4b2d-92c1-3a6074786446'], 'Label': 'E + H through the injector',
      'Pump bar': 4.8, 'Flow L/min': 57.3, 'In psi': 60, 'Out psi': 43, 'Draw L/min': 0, 'Measured on': None, 'Notes': None,
      'Injector': 'HR VENTURI-5 (20 mm)', 'Mainline': None, 'Plots': ['E', 'H']}
MOCK = open(os.path.join(ROOT, 'tests', 'mock_supabase.js')).read()
srv = subprocess.Popen([sys.executable, '-m', 'http.server', '8765', '--bind', '127.0.0.1'], cwd=ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
time.sleep(1)
BASE = 'http://127.0.0.1:8765'
fails = []
def check(cond, what):
    print(('PASS ' if cond else 'FAIL ') + what)
    if not cond: fails.append(what)

def ctx(browser, w=1280, h=900, nosession=False, zones=None, tables=None, seed_data=None):
    c = browser.new_context(viewport={'width': w, 'height': h})
    c.add_init_script(f"if(window===window.top){{window.__SEED={json.dumps(seed_data or seed)};window.__ZONES={json.dumps(zones or ZONES)};window.__TABLES={json.dumps(tables or {})};window.__NOSESSION={'true' if nosession else 'false'}}}")
    c.route('**/supabase-js@*/**', lambda r: r.fulfill(body=MOCK, content_type='application/javascript'))
    c.route(re.compile(r'https://fonts\.(googleapis|gstatic)\.com/.*'), lambda r: r.abort())
    return c

PLAN_SUMMARY = """()=>{const p=__E.plan();return JSON.stringify({V:p.V,runs:p.runs.map(r=>({n:r.n,a:r.items.map(i=>i.a.id),inj:Math.round(r.injMin*10)/10,lvl:r.v.lvl})),items:p.items.map(i=>[i.p.id,Math.round(i.total*10)/10])})}"""

with sync_playwright() as pw:
    chrome = shutil.which('google-chrome') or shutil.which('chromium')
    b = pw.chromium.launch(**({'executable_path': chrome} if chrome else {}), args=['--no-sandbox'])

    # 1. Standalone tab page loads settings + zones, shows the phone plan
    c = ctx(b); pg = c.new_page(); errs = []
    pg.on('pageerror', lambda e: errs.append(str(e))); pg.on('console', lambda m: m.type == 'error' and 'ERR_FAILED' not in m.text and errs.append(m.text))
    pg.goto(BASE + '/fertigation.html'); pg.wait_for_selector('h1')
    check(pg.inner_text('h1') == 'Fertigation Mixer', 'page renders the mixer')
    check('GH1, GH2, GH4, GH5' in pg.inner_text('body'), 'plan sent to phone shows as a banner')
    pg.click('#loadplan'); pg.wait_for_timeout(300)
    tab_plan = pg.evaluate(PLAN_SUMMARY)
    body = pg.inner_text('#results')
    check('Rain Bird station 14' in body, 'run sheet names the zone/station for GH1+GH2')
    check('station 13' in body, 'run sheet names the GH4+GH5 zone')
    steps = pg.eval_on_selector('#steps', 'e=>e.innerText')
    zs = pg.evaluate('()=>JSON.stringify(__Z.zoneSteps(__E.plan()))'); print('  zoneSteps', zs)
    check('28a11f71' in zs, 'zoneSteps lists the Z9 solenoid for automation')
    pg.screenshot(path=os.path.join(ROOT, 'tests', 'out_')+'fert_run.png', full_page=False)
    print('  tab plan', tab_plan)
    check(not errs, f'no errors on load ({errs[:3]})')

    # 2. Golden numbers: drum fill, runs, inject minutes and product totals must not change
    sel = dict(seed['plan']['sel']); sel['planSeen'] = seed['plan']['at']
    check(json.loads(tab_plan) == GOLD['tunnel_plan'], 'tunnel plan matches the golden numbers')
    fsel = json.loads(json.dumps(sel))
    for k in fsel['areas']: fsel['areas'][k]['on'] = k in ('D', 'E', 'H')
    fsel['recipe'] = 'mix2a'; fsel['items'] = [i for r in seed['recipes'] if r['id'] == 'mix2a' for i in r['items']]; fsel['auto'] = True; fsel['drumV'] = ''
    pg.evaluate(f"()=>{{localStorage.setItem('fert-sel',{json.dumps(json.dumps(fsel))});}}"); pg.reload(); pg.wait_for_selector('h1')
    a1 = pg.evaluate(PLAN_SUMMARY); print('  field', a1)
    check(json.loads(a1) == GOLD['field_DEH_mix2a'], 'field D+E+H (Mix 2 week A, auto-pair) matches the golden numbers')

    # 3. Logging goes through the rpc with the right shape
    pg.evaluate(f"()=>{{localStorage.setItem('fert-sel',{json.dumps(json.dumps(sel))})}}"); pg.reload(); pg.wait_for_selector('#logbtn')
    pg.click('#logbtn'); pg.wait_for_function("document.querySelector('#logmsg').textContent.startsWith('Logged')", timeout=5000)
    rpc = pg.evaluate('()=>window.__MOCK.rpc'); print('  rpc', json.dumps(rpc)[:600])
    lg = [r for r in rpc if r['fn'] == 'log_fertigation'][0]['args']['p']
    check([t['block'] for t in lg['targets']] == ['GH-1', 'GH-2', 'GH-4', 'GH-5'], 'log targets the four tunnel blocks')
    check(lg['targets'][1]['beds'] == ['GH-2-1', 'GH-2-2', 'GH-2-3', 'GH-2-4', 'GH-2-5', 'GH-2-6'], 'drip beds listed per tunnel')
    check([i['p'] for i in lg['items']] == ['Nutrisea', 'Manganese Liquid'] and lg['volume'] == 80, 'products, Planner names and drum volume')

    # 4. Saving: normal save, then someone else saves, then conflict + keep mine
    pg.goto(BASE + '/fertigation.html#setup'); pg.wait_for_selector('[data-path="injector.rinseL"]')
    st = pg.inner_text('#view')
    check('Plot D\nZ4 — Plot D, Rain Bird station 6' in st, 'Settings lists D on Z4 (read-only)')
    check(pg.locator('[data-path^="areas."], [data-path^="injectors."], [data-path^="nozzles."]').count() == 0, 'Settings has no plot, injector or nozzle fields (they\'re on the Zones tab)')
    check('Zones tab → Pump → Edit' in st, 'Settings says where plots, injectors and nozzles are set')
    pg.fill('[data-path="injector.rinseL"]', '6'); pg.dispatch_event('[data-path="injector.rinseL"]', 'change')
    pg.click('#save'); pg.wait_for_function("document.querySelector('#sb').textContent.includes('Saved')")
    check(pg.evaluate('()=>window.__MOCK.settings.data.injector.rinseL') == 6, 'save writes to the farm database')
    pg.evaluate("()=>{window.__MOCK.settings.updated_at='other-device'}")
    pg.wait_for_timeout(2700)
    pg.fill('[data-path="injector.rinseL"]', '7'); pg.dispatch_event('[data-path="injector.rinseL"]', 'change')
    check(pg.is_visible('#save'), 'save bar comes back with its buttons after a save')
    pg.click('#save'); pg.wait_for_selector('#saveforce')
    check(pg.evaluate('()=>window.__MOCK.settings.data.injector.rinseL') == 6, 'conflict: other device\'s save not overwritten')
    pg.click('#saveforce'); pg.wait_for_function("document.querySelector('#sb').textContent.includes('Saved')")
    check(pg.evaluate('()=>window.__MOCK.settings.data.injector.rinseL') == 7, 'Keep mine overwrites on purpose')
    c.close()

    # 5. Inside the irrigation app: tab, frame, shared client
    c = ctx(b, 390, 844); pg = c.new_page(); errs = []
    pg.on('pageerror', lambda e: errs.append(str(e)))
    pg.goto(BASE + '/index.html'); pg.wait_for_selector('nav.tabs button[data-tab="fert"]')
    check(pg.get_attribute('#fertFrame', 'src') is None, 'mixer not loaded until the tab is opened')
    pg.click('nav.tabs button[data-tab="fert"]')
    fr = pg.frame_locator('#fertFrame'); fr.locator('h1').wait_for()
    check(fr.locator('h1').inner_text() == 'Fertigation Mixer', 'Fertigation tab shows the mixer')
    frame = [f for f in pg.frames if f.url.endswith('fertigation.html')][0]
    check(frame.evaluate('()=>window.__FERT.sb===parent.RB_SB'), 'tab uses the irrigation app\'s sign-in (one client)')
    check(pg.evaluate('()=>window.__MOCK.clients') == 1, 'only one Supabase client created')
    pg.screenshot(path=os.path.join(ROOT, 'tests', 'out_')+'fert_phone.png')
    pg.click('nav.tabs button[data-tab="today"]'); pg.wait_for_timeout(200)
    check(pg.is_hidden('#tab-fert') and pg.is_visible('#tab-today'), 'switching back to Today hides the mixer')
    pg.click('nav.tabs button[data-tab="fert"]')
    check(pg.is_visible('#tab-fert'), 'mixer stays loaded when you come back')
    check(not errs, f'no page errors in the irrigation app ({errs[:3]})')
    pg.screenshot(path=os.path.join(ROOT, 'tests', 'out_')+'irr_nav.png', clip={'x': 0, 'y': 760, 'width': 390, 'height': 84})
    c.close()

    # 6. Pump setting typed on a run card (Taylor, 31 Dec 2026): changes the verdict, gauges, steps and log, never the drum or minutes
    s31 = json.loads(json.dumps(seed)); s31['injector']['active'] = 'Mazzei 878-03 (1")'
    sl = s31['plan']['sel']
    for g in ('GH1', 'GH2', 'GH4', 'GH5'): sl['areas'][g]['lines'] = [[True, True, False, False]] * 6
    R31 = {'id': 'r31', 'Zones': [], 'Label': 'x', 'Pump bar': 4.8, 'Flow L/min': 73, 'In psi': None, 'Out psi': 44, 'Draw L/min': 2.73, 'Measured on': '2026-12-31',
           'Injector': 'Mazzei 878-03 (1")', 'Mainline': None, 'Plots': ['GH1', 'GH2', 'GH4', 'GH5']}
    RUNS = "()=>{const p=__E.plan();return{V:p.V,r:p.runs.map(r=>({bar:r.bar,flow:+r.flow.toFixed(1),min:+r.injMin.toFixed(1),draw:r.draw,level:r.level,s:r.v.s}))}}"
    def bars(shot, readings, sel=sl):
        c = ctx(b, 390, 844, zones=ZONES_FLOW, tables={'pump_settings': [PUMP], 'pump_runs': readings}, seed_data=s31); pg = c.new_page()
        pg.on('pageerror', lambda e: fails.append('page error: ' + str(e)))
        pg.goto(BASE + '/fertigation.html'); pg.wait_for_selector('h1')
        pg.evaluate("s=>localStorage.setItem('fert-sel',JSON.stringify(s))", dict(sel, planSeen=s31['plan']['at'])); pg.reload(); pg.wait_for_selector('.run')
        def setbar(v): pg.fill('[data-bar-set]', v); pg.dispatch_event('[data-bar-set]', 'change'); pg.wait_for_timeout(50); return pg.evaluate(RUNS)
        return c, pg, setbar
    c, pg, setbar = bars('', [])
    was = pg.evaluate(RUNS); now = setbar('4.8'); print('  ', was, now, sep='\n   ')
    check(was['r'][0]['bar'] == 3.6 and now['r'][0]['bar'] == 4.8, 'pump setting can be typed on the run card')
    check(was['V'] == now['V'] and all(was['r'][0][k] == now['r'][0][k] for k in ('min', 'draw', 'level', 'flow')), "typing it doesn't change the drum, minutes or tape flow")
    t = pg.inner_text('.run'); st = pg.inner_text('#steps')
    check('Usually 3.6 bar' in t and '66 psi' in t and '46 psi, down to 42' in t, 'gauges follow the typed setting')
    check('Set the EsyBox to 4.8 bar' in st and '42–46 psi' in st, 'steps follow it')
    check('at 4.8 bar' in pg.evaluate('()=>__L.logJob(__E.plan()).notes') and pg.get_attribute('[data-recfor]', 'data-bar') == '4.8', 'the log note and a recorded reading use it')
    pg.locator('.run').screenshot(path=os.path.join(ROOT, 'tests', 'out_')+'bar_typed.png')
    pg.reload(); pg.wait_for_selector('.run'); check(pg.evaluate(RUNS) == now, 'it is remembered on the device')
    pg.click('[data-bar-reset]'); check(pg.evaluate(RUNS) == was, 'Undo goes back to the usual setting'); c.close()
    c, pg, setbar = bars('', [R31])
    m = pg.evaluate(RUNS)['r'][0]; t = pg.inner_text('.run'); print('  ', m)
    check(m['bar'] == 4.8 and m['s'] == 'Will draw (measured)' and m['draw'] == 2.73, 'a reading that drew brings its own pump setting')
    check('What you had it on for your reading' in t and 'about 44 psi' in pg.inner_text('#steps'), 'card and steps show what worked')
    pg.locator('.run').screenshot(path=os.path.join(ROOT, 'tests', 'out_')+'bar_reading.png')
    x = setbar('3.6')['r'][0]; check(x['s'] != 'Will draw (measured)' and x['min'] == m['min'] and 'Your reading for these plots was at 4.8 bar' in pg.inner_text('.run'), "a reading at another setting isn't used as proof, minutes stay")
    c.close()
    full = json.loads(json.dumps(sl))
    for g in ('GH1', 'GH2', 'GH4', 'GH5'): full['areas'][g]['lines'] = [[True] * 4] * 6
    c, pg, setbar = bars('', [R31], full); x = pg.evaluate(RUNS)['r'][0]; print('  ', x)
    check(x['s'] == 'Too much flow' and x['bar'] == 3.6, "a 2-lines-a-bed reading doesn't clear all 4 lines, which is over the pump's flow"); c.close()
    fD = json.loads(json.dumps(sl))
    for k in fD['areas']: fD['areas'][k]['on'] = k == 'F'
    c, pg, setbar = bars('', [], fD); a = pg.evaluate(RUNS); z = setbar('3.6'); print('  ', a, z)
    check(abs(z['r'][0]['flow'] - a['r'][0]['flow'] * (3.6 / 4.8) ** .5) < .1 and a['V'] == z['V'] and a['r'][0]['min'] == z['r'][0]['min'], 'field heads: flow follows the pressure, drum and minutes stay'); c.close()

    # 7. Shared flow figures on the zones: the mixer takes them and its numbers don't change
    c = ctx(b, zones=ZONES_FLOW, tables={'pump_settings': [PUMP]}); pg = c.new_page(); errs = []
    pg.on('pageerror', lambda e: errs.append(str(e)))
    pg.goto(BASE + '/fertigation.html'); pg.wait_for_selector('h1')
    pg.click('#loadplan'); pg.wait_for_timeout(300)
    zp = pg.evaluate(PLAN_SUMMARY); print('  tunnel plan, zone flows', zp)
    check(json.loads(zp) == GOLD['tunnel_plan'], 'zone flows: tunnel plan still matches the golden numbers')
    pg.evaluate(f"()=>{{localStorage.setItem('fert-sel',{json.dumps(json.dumps(fsel))});}}"); pg.reload(); pg.wait_for_selector('h1')
    zf = pg.evaluate(PLAN_SUMMARY); print('  field, zone flows', zf)
    check(json.loads(zf) == GOLD['field_DEH_mix2a'], 'zone flows: field D+E+H still matches the golden numbers')
    pg.goto(BASE + '/fertigation.html#setup'); pg.wait_for_selector('[data-path="injector.rinseL"]')
    st = pg.text_content('#view')
    check('from Z4 — Plot D: 54.4 L/min at 4.8 bar, 9 heads running' in st, 'Settings shows D\'s flow comes from its zone')
    check("share of Z9 — GH-1 & GH-2 (drip)'s 72.7 L/min" in st, 'Settings shows the GH1+GH2 zone total')
    check('Pump max flow: 90 L/min, from the Pump card' in st and pg.locator('[data-path="injector.pairMax"]').count() == 0, 'Setup shows the pump limit comes from the Pump card')
    check(pg.locator('[data-path="areas.0.flow"]').count() == 0, 'D\'s flow can\'t be typed in Setup any more (one place to change it)')
    # Measuring a zone changes the mixer: Z12 (GH4+GH5) measured at 50 L/min splits 25/25
    check(not errs, f'no page errors with zone flows ({errs[:3]})')
    c.close()
    z12 = [dict(z, **({'Flow L/min': 50} if z['Name'].startswith('Z12') else {})) for z in ZONES_FLOW]
    c = ctx(b, zones=z12); pg = c.new_page(); pg.goto(BASE + '/fertigation.html'); pg.wait_for_selector('h1')
    g4 = pg.evaluate("()=>{const A=window.__FERT.S.areas.find(a=>a.id==='GH4');return __E.active(A,__E.norm(A,__E.defSel(A))).flow}")
    check(abs(g4 - 25) < 0.05, f'a measured zone total flows into the tunnels ({g4:.2f} L/min for GH4)')
    c.close()
    c = ctx(b, zones=ZONES_FLOW, tables={'pump_settings': [dict(PUMP, **{'Max flow L/min': 80})]}); pg = c.new_page(); pg.goto(BASE + '/fertigation.html'); pg.wait_for_selector('h1')
    check(pg.evaluate("()=>window.__FERT.S.injector.pairMax") == 80, 'the mixer takes its pump limit from the pump table')
    c.close()

    # 9. Shed readings feed the mixer: E + H didn't draw on the HR VENTURI-5, so auto-pairing splits them
    RD = [dict(EH, **{'Draw L/min': 0}), {'id': 'r2', 'Plots': ['GH1'], 'Injector': seed['injector']['active'], 'Draw L/min': 1.2, 'In psi': 60, 'Out psi': 45, 'Mainline': 'shut', 'Measured on': '2026-12-03'}]
    c = ctx(b, zones=ZONES_FLOW, tables={'pump_settings': [PUMP], 'pump_runs': RD}); pg = c.new_page(); errs = []
    pg.on('pageerror', lambda e: errs.append(str(e)))
    pg.goto(BASE + '/fertigation.html'); pg.wait_for_selector('h1')
    pg.evaluate(f"()=>localStorage.setItem('fert-sel',{json.dumps(json.dumps(fsel))})"); pg.reload(); pg.wait_for_selector('h1')
    rp = json.loads(pg.evaluate(PLAN_SUMMARY)); print('  field with readings', rp)
    check([r['a'] for r in rp['runs']] == [['D'], ['E'], ['H']], 'a pair that didn\'t draw is no longer suggested (E and H run separately)')
    esel = json.loads(json.dumps(fsel)); esel['auto'] = False
    for k in esel['areas']: esel['areas'][k].update(on=k in ('E', 'H'), run=1 if k in ('E', 'H') else 0)
    pg.evaluate(f"()=>localStorage.setItem('fert-sel',{json.dumps(json.dumps(esel))})"); pg.reload(); pg.wait_for_selector('h1')
    rt = pg.inner_text('#results'); print('  E+H card:', rt[:300].replace('\n', ' | '))
    check("Didn't draw when you ran it" in rt and "Won't run" in rt, 'E + H by hand shows it didn\'t draw last time')
    pg.click('details.rec summary'); pg.fill('[data-rec="in"]', '62'); pg.fill('[data-rec="out"]', '40'); pg.fill('[data-rec="jl"]', '1'); pg.fill('[data-rec="js"]', '60')
    pg.select_option('[data-rec="main"]', 'shut'); pg.click('[data-recsave]'); pg.wait_for_timeout(400)
    nr = pg.evaluate("()=>window.top.__TABLES.pump_runs.at(-1)")
    check(nr['Plots'] == ['E', 'H'] and nr['Draw L/min'] == 1 and nr['Injector'] == seed['injector']['active'] and nr['Pump bar'] == 4.8, 'recording a run from the run sheet saves the reading')
    rt = pg.inner_text('#results')
    print('  E+H after reading:', rt[:900].replace('\n', ' | '))
    check('Drew 1 L/min when you ran it' in rt and 'About 43 psi, opening the mainline up from shut (it drew at 40 psi shut' in rt, 'the new reading is used straight away: draw and out gauge')
    check('Then open it slowly until the out gauge rises to about 43 psi' in rt, 'a mainline-shut reading (62 in / 40 out, a 22 psi drop) says to open the mainline until the out gauge reads 43')
    check(not errs, f'no page errors with readings ({errs[:3]})')
    c.close()

    # 8. Irrigation side: litres and mm per cycle from the same figures
    D = '46d6d00d-e1a6-437f-8646-bdda473fa236'; H = 'fde175f6-6edd-4b2d-92c1-3a6074786446'
    prog = {'id': 'p1', 'Name': 'Morning field', 'Enabled': True, 'Days': ['mon', 'tue', 'wed', 'thu', 'fri', 'sat', 'sun'],
            'Start times': ['23:59'], 'Steps': [{'zone': D, 'minutes': 30}, {'zone': H, 'minutes': 20}], 'Rain skip mm': None}
    c = ctx(b, 390, 844, zones=ZONES_FLOW, tables={'irrigation_programs': [prog], 'pump_settings': [PUMP], 'pump_runs': [EH]}); pg = c.new_page(); errs = []
    pg.on('pageerror', lambda e: errs.append(str(e)))
    pg.goto(BASE + '/index.html'); pg.wait_for_selector('#plan .plan')
    # D: 54.4 L/min at 4.8 bar -> 47.1 at 3.6 bar; 30 min = 1,413 L. H: 39.2 x 20 = 784 L. Total 2,197 L.
    today = pg.inner_text('#plan'); print('  today:', today.replace('\n', ' | '))
    check('80 min' not in today and '50 min · 2,197 L' in today, 'Today shows litres for each program cycle')
    pg.click('nav.tabs button[data-tab="programs"]'); pg.wait_for_timeout(200)
    check('50 min · 2,197 L' in pg.inner_text('#programList'), 'Programs list shows litres per cycle')
    pg.click('[data-edit="p1"]'); pg.wait_for_timeout(200)
    ed = pg.inner_text('#pSteps'); print('  editor:', ed.replace('\n', ' | '))
    check('1,413 L · 3.7 mm' in ed and '784 L · 2.4 mm' in ed, 'program editor shows litres and mm for each zone')
    pg.fill('[data-stepmin="0"]', '60'); pg.dispatch_event('[data-stepmin="0"]', 'input')
    check('2,827 L · 7.4 mm' in pg.inner_text('#pSteps') and '80 min · 3,611 L' in pg.inner_text('#pTotal'), 'editor amounts follow the minutes as you type')
    pg.click('#editBack'); pg.click('nav.tabs button[data-tab="zones"]'); pg.wait_for_timeout(200)
    zt = pg.inner_text('#zones')
    check('47 L/min · 7.4 mm an hour' in zt, 'Zones tab shows D\'s flow and mm an hour')
    check('(paper figure, not measured)' in zt, 'paper figures are marked as not measured')
    check('47 L/min · 7.4 mm an hour (measured 1 Dec)' in zt, 'measured flows show the date taken')
    check(pg.is_hidden('#pumpCard') and pg.is_hidden('#zoneRecent') and [x.strip() for x in pg.locator('#zSub button').all_inner_texts()] == ['Zones', 'Hand valves', 'Pump', 'Recent runs'], 'Zones page has tabs: Zones, Hand valves, Pump, Recent runs')
    pg.screenshot(path=os.path.join(ROOT, 'tests', 'out_')+'zones_tabs.png')
    pg.click('[data-zsub="runs"]'); check(pg.is_visible('#zoneRecent') and pg.is_hidden('#zones'), 'Recent runs tab shows the runs only')
    pg.click('[data-zsub="pump"]'); check(pg.is_visible('#pumpCard') and pg.is_hidden('#zones'), 'Pump tab shows the pump card without scrolling past the zones')
    pt = pg.inner_text('#pumpCard'); print('  pump card:', pt.replace('\n', ' | '))
    check('to 90 L/min' in pt and 'E + H through the injector' in pt and "didn't draw" in pt, 'Pump card shows the range and the E + H reading')
    pg.click('#pumpEdit'); pg.wait_for_timeout(200)
    pg.click('[data-przone="D"]'); pg.click('[data-przone="H"]')
    check(pg.eval_on_selector('#prInj', 'e=>e.value') == seed['injector']['active'], 'new reading defaults to the injector in the loop')
    pg.select_option('#prInj', [o for o in pg.eval_on_selector_all('#prInj option', 'os=>os.map(o=>o.value)') if o.startswith('Mazzei')][0])
    pg.select_option('#prMain', 'part')
    pg.fill('#prLabel', 'D + H'); pg.fill('#prBar', '4.8'); pg.fill('#prFlow', '88'); pg.fill('#prJarL', '1'); pg.fill('#prJarS', '55'); pg.dispatch_event('#prJarS', 'input')
    check(pg.input_value('#prDraw') == '1.09', 'jar test works out the draw (1 L in 55 s = 1.09 L/min)')
    pg.click('#prAdd'); pg.wait_for_timeout(400)
    check('D + H' in pg.inner_text('#puRuns') and 'draws 1.09 L/min (1 L in 55 s)' in pg.inner_text('#puRuns'), 'a new pump reading saves and shows')
    pg.fill('#puMin', '20'); pg.click('#pumpSave'); pg.wait_for_timeout(400)
    pk = pg.inner_text('#pumpCard'); print('  pump card after:', pk.replace('\n', ' | '))
    rk = pk.split('\n'); rk = '\n'.join(rk[[i for i, l in enumerate(rk) if l.startswith('Injectors:')][0] + 1:])
    check('Injectors: HR VENTURI-5 (20 mm) (in the loop) · Mazzei' in pk, 'Pump card lists the injectors, with the one in the loop')
    check('Mazzei' in rk and 'mainline part-open' in rk and rk.index('HR VENTURI-5') < rk.index('E + H') < rk.index('Mazzei') < rk.index('D + H'), 'readings are grouped by injector, with the mainline setting')
    check('in the loop now' in pk, 'the injector in the loop now is marked')
    check('from 20 to 90 L/min' in pg.inner_text('#pumpCard'), 'pump range saves')
    check(pg.is_visible('#pumpCard'), 'saving the pump returns to the Pump tab')
    pg.click('[data-zsub="zones"]'); pg.screenshot(path=os.path.join(ROOT, 'tests', 'out_')+'irr_zones.png', full_page=True)
    pg.click(f'[data-zedit="{D}"]'); pg.wait_for_timeout(200)
    check('At 3.6 bar: 47.1 L/min' in pg.inner_text('#zFlowSum'), 'zone editor shows the flow worked out at the normal pump setting')
    pg.fill('#zFlowLpm', '50'); pg.fill('#zFlowBar', '3.6'); pg.dispatch_event('#zFlowBar', 'input'); pg.fill('#zFill', '3')
    check('At 3.6 bar: 50.0 L/min' in pg.inner_text('#zFlowSum'), 'zone editor summary follows what you type')
    pg.click('#zSave'); pg.wait_for_timeout(400)
    zd = pg.evaluate(f"()=>window.__MOCK.zones.find(z=>z.id==='{D}')")
    check(zd['Flow L/min'] == 50 and zd['Flow bar'] == 3.6 and zd['Flow heads'] == 9 and zd['Fill minutes'] == 3 and zd['Flow measured'] is True, 'saving the zone writes the shared flow figures')
    check('fills in 3 min' in pg.inner_text('#zones'), 'fill-and-flush time shows on the zone card')
    pg.screenshot(path=os.path.join(ROOT, 'tests', 'out_')+'irr_zones_after.png', full_page=True)
    nr = pg.evaluate("()=>window.top.__TABLES.pump_runs.at(-1)")
    check(nr['Plots'] == ['D', 'H'] and sorted(nr['Zones']) == sorted([D, H]) and nr['Jar s'] == 55, 'a reading saves its plots, zones and jar test')
    check(not errs, f'no page errors on the irrigation side ({errs[:3]})')
    c.close()

    # 8b. A zone can be edited while it's watering, and saving doesn't stop it
    now = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())
    dev = {'id': 'rainbird', 'Kind': 'Rain Bird', 'Online': True, 'Watering': True, 'Active zone': D, 'Remaining s': 1500, 'Updated at': now, 'Raw': {}}
    c = ctx(b, 390, 844, zones=ZONES_FLOW, tables={'device_status': [dev], 'pump_settings': [PUMP]}); pg = c.new_page(); errs = []
    pg.on('pageerror', lambda e: errs.append(str(e)))
    pg.goto(BASE + '/index.html'); pg.wait_for_selector('#plan')
    pg.click('nav.tabs button[data-tab="zones"]'); pg.wait_for_timeout(300)
    card = pg.locator('.zonecard.watering')
    check(card.count() == 1 and 'Watering' in card.inner_text(), 'D shows as watering on the Zones tab')
    check(card.locator(f'[data-zedit="{D}"]').count() == 1 and card.locator(f'[data-stop="{D}"]').count() == 1, 'a watering zone shows Edit next to Stop')
    pg.screenshot(path=os.path.join(ROOT, 'tests', 'out_')+'irr_zone_watering.png')
    card.locator(f'[data-zedit="{D}"]').click(); pg.wait_for_timeout(200)
    pg.fill('#zNotes', 'edited mid-run'); pg.click('#zSave'); pg.wait_for_timeout(400)
    zd = pg.evaluate(f"()=>window.__MOCK.zones.find(z=>z.id==='{D}')")
    check(zd.get('Notes') == 'edited mid-run', 'saving a watering zone writes the change')
    check(pg.locator('.zonecard.watering').count() == 1 and not pg.evaluate("()=>(window.top.__TABLES.irrigation_commands||[]).length"), 'saving sends no stop or start: D keeps watering')
    check(not errs, f'no page errors editing a watering zone ({errs[:3]})')
    c.close()

    # 10. One set of settings: plots are edited on Zones → Edit, injectors and nozzles on the Pump screen, and the mixer follows
    D = '46d6d00d-e1a6-437f-8646-bdda473fa236'; Z13 = '4613aa94-375b-4ba5-abcc-b706f27bd23e'
    c = ctx(b, 390, 844, zones=json.loads(json.dumps(ZONES_FLOW)), tables={'pump_settings': [PUMP], 'pump_runs': []}); pg = c.new_page(); errs = []
    pg.on('pageerror', lambda e: errs.append(str(e))); pg.on('dialog', lambda d: d.accept())
    pg.goto(BASE + '/index.html'); pg.wait_for_selector('#plan')
    pg.click('nav.tabs button[data-tab="fert"]'); pg.frame_locator('#fertFrame').locator('h1').wait_for()
    fd = lambda: [f for f in pg.frames if f.url.endswith('fertigation.html')][0]
    DFLOW = "()=>{const A=window.__FERT.S.areas.find(a=>a.id==='D'),x=__E.active(A,__E.norm(A,__E.defSel(A)));return [Math.round(x.flow*10)/10,Math.round(x.area)]}"
    check(fd().evaluate(DFLOW) == [54.4, 231], 'mixer starts with D at 54.4 L/min over 231 m²')
    pg.click('nav.tabs button[data-tab="zones"]'); pg.wait_for_timeout(200)
    pg.click('[data-zsub="hand"]'); hc = pg.inner_text('#handCard'); print('  hand-valve card:', hc.replace('\n', ' | '))
    check('I South' in hc and 'Back Paddock' in hc and 'Plot D' not in hc, 'Zones tab lists the plots with no zone (I South, Back Paddock)')
    pg.click('[data-zsub="zones"]'); pg.click(f'[data-zedit="{D}"]'); pg.wait_for_timeout(200)
    zp = pg.inner_text('#zPlotsCard'); print('  D plots:', zp[:200].replace('\n', ' | '))
    pg.screenshot(path=os.path.join(ROOT, 'tests', 'out_')+'zone_edit_D.png', full_page=True)
    check('14 beds × 15 m × 1.1 m = 231 m² · 3 laterals, 9 of 9 heads normally on' in zp, 'Zones → Edit shows D\'s beds and laterals')
    check(pg.is_checked('#zHeadsNormal') and pg.is_hidden('#zHeadsRow'), 'heads measured = the laterals normally on, so no heads box to type')
    check(pg.input_value('#zArea') == '231' and pg.is_disabled('#zArea'), 'zone area is worked out from the beds (231 m²)')
    check('Through the injector at 4.8 bar: 54.4 L/min' in pg.inner_text('#zFlowSum'), 'zone editor shows the flow the Fertigation tab will use')
    pg.uncheck('[data-pl="0|2|on"]'); pg.wait_for_timeout(100)
    check('6 of 9 heads normally on' in pg.inner_text('#zPlotsCard') and 'Through the injector at 4.8 bar: 54.4 L/min' in pg.inner_text('#zFlowSum'), 'unticking a lateral: still measured with the normal laterals, so the flow stays')
    pg.uncheck('#zHeadsNormal'); pg.wait_for_timeout(100)
    check(pg.is_visible('#zHeadsRow') and 'Through the injector at 4.8 bar: 36.3 L/min (scaled from 9 heads measured to the 6 normally on)' in pg.inner_text('#zFlowSum'), 'measured with 9 heads, 6 normally on: the flow scales down and says why')
    pg.click('#zSave'); pg.wait_for_timeout(500)
    st = pg.evaluate('()=>window.__MOCK.settings.data'); zd = pg.evaluate(f"()=>window.__MOCK.zones.find(z=>z.id==='{D}')")
    dd = next(a for a in st['areas'] if a['id'] == 'D')
    check([l['on'] for l in dd['laterals']] == [True, True, False] and zd['Flow heads'] == 9 and zd['Watered area m2'] == 231, 'saving writes the laterals to the mixer\'s settings and the heads and area to the zone')
    check(len(st['areas']) == len(seed['areas']) and st['products'] == seed['products'], 'the rest of the mixer\'s settings are left as they were')
    pg.click('nav.tabs button[data-tab="fert"]'); pg.wait_for_timeout(300); pg.frame_locator('#fertFrame').locator('h1').wait_for()
    check(fd().evaluate(DFLOW) == [36.3, 154], 'the Fertigation tab reloads and uses the new laterals (36.3 L/min over 154 m²)')
    # Beds change flows through to the area on both sides
    pg.click('nav.tabs button[data-tab="zones"]'); pg.click(f'[data-zedit="{D}"]'); pg.wait_for_timeout(200)
    pg.fill('[data-pf="0|beds"]', '15'); pg.dispatch_event('[data-pf="0|beds"]', 'input')
    check(pg.input_value('#zArea') == '247.5', 'changing beds updates the zone area straight away')
    pg.click('#zSave'); pg.wait_for_timeout(500)
    check(pg.evaluate(f"()=>window.__MOCK.zones.find(z=>z.id==='{D}')['Watered area m2']") == 247.5, 'the zone saves the new area for the watering amounts and the shed PC')
    pg.click('nav.tabs button[data-tab="fert"]'); pg.wait_for_timeout(300); pg.frame_locator('#fertFrame').locator('h1').wait_for()
    check(fd().evaluate(DFLOW)[1] == 165, 'the mixer uses the new bed count')
    # Hand-valve plot: Back Paddock keeps its own flow
    pg.click('nav.tabs button[data-tab="zones"]'); pg.click('[data-zsub="hand"]'); pg.click('[data-xedit="BP"]'); pg.wait_for_timeout(200)
    check(pg.input_value('[data-pf="0|flow"]') == '80', 'Back Paddock\'s own flow shows in its editor')
    pg.fill('[data-pf="0|flow"]', '75'); pg.dispatch_event('[data-pf="0|flow"]', 'input'); pg.click('#xSave'); pg.wait_for_timeout(500)
    check(next(a for a in pg.evaluate('()=>window.__MOCK.settings.data.areas') if a['id'] == 'BP')['flow'] == 75, 'saving a hand-valve plot writes its flow')
    # A new tunnel on a zone that had none
    pg.click('[data-zsub="zones"]'); pg.click(f'[data-zedit="{Z13}"]'); pg.wait_for_timeout(200)
    pg.click('[data-xadd="drip"]'); pg.fill('[data-pf="0|name"]', 'Nursery tunnel'); pg.dispatch_event('[data-pf="0|name"]', 'input')
    check(pg.input_value('#zArea') == '90' and pg.is_hidden('#zHeadsRow'), 'a drip tunnel sets the area from its beds and needs no heads')
    pg.click('#zSave'); pg.wait_for_timeout(500)
    nt = [a for a in pg.evaluate('()=>window.__MOCK.settings.data.areas') if a['name'] == 'Nursery tunnel']
    check(len(nt) == 1 and nt[0]['zoneId'] == Z13 and nt[0]['type'] == 'drip', 'adding a tunnel on a zone saves it for the mixer')
    # Injectors and nozzles on the Pump screen
    pg.click('[data-zsub="pump"]'); pg.click('#pumpEdit'); pg.wait_for_timeout(200); pg.screenshot(path=os.path.join(ROOT, 'tests', 'out_')+'pump_edit.png', full_page=True)
    check(pg.locator('[data-inj$="|name"]').count() == 2 and pg.locator('[data-noz$="|name"]').count() == len(seed['nozzles']), 'Pump screen shows the injectors and the nozzle/tape list')
    pg.check('[data-inj="1|on"]'); pg.fill('[data-inj="1|through"]', '44'); pg.dispatch_event('[data-inj="1|through"]', 'input')
    pg.click('#pumpSave'); pg.wait_for_timeout(500)
    st = pg.evaluate('()=>window.__MOCK.settings.data')
    check(st['injector']['active'].startswith('Mazzei') and st['injectors'][1]['through'] == 44 and st['injector']['rinseL'] == seed['injector']['rinseL'], 'saving the Pump screen sets the injector in the loop, keeping the mixer\'s other settings')
    check('Mazzei 878-03 (1") (in the loop)' in pg.inner_text('#pumpCard'), 'the Pump card shows the new injector in the loop')
    pg.click('nav.tabs button[data-tab="fert"]'); pg.wait_for_timeout(300); pg.frame_locator('#fertFrame').locator('h1').wait_for()
    check(fd().evaluate("()=>window.__FERT.S.injector.active").startswith('Mazzei'), 'the Fertigation tab follows the injector change')
    check(not errs, f'no page errors editing plots on the Zones tab ({errs[:3]})')
    pg.screenshot(path=os.path.join(ROOT, 'tests', 'out_')+'zone_plots.png', full_page=True)
    c.close()
    # Keep mine on the mixer never puts back old plots
    c = ctx(b); pg = c.new_page(); pg.goto(BASE + '/fertigation.html#setup'); pg.wait_for_selector('[data-path="injector.rinseL"]')
    pg.fill('[data-path="injector.rinseL"]', '9'); pg.dispatch_event('[data-path="injector.rinseL"]', 'change')
    pg.evaluate("()=>{const M=window.__MOCK;M.settings.data.areas[0].beds=15;M.settings.updated_at='zones-tab'}")
    pg.click('#save'); pg.wait_for_selector('#saveforce'); pg.click('#saveforce'); pg.wait_for_function("document.querySelector('#sb').textContent.includes('Saved')")
    check(pg.evaluate('()=>[window.__MOCK.settings.data.injector.rinseL, window.__MOCK.settings.data.areas[0].beds]') == [9, 15], 'Keep mine on the mixer keeps the Zones tab\'s plot changes')
    c.close()

    # 11. Venturi tests per plot: D didn't draw on the Mazzei but did on the HR, so with the Mazzei in the loop the run says swap
    MZ = [n['name'] for n in seed['injectors'] if n['name'].startswith('Mazzei')][0]; HR = seed['injector']['active']
    seed_mz = json.loads(json.dumps(seed)); seed_mz['injector']['active'] = MZ
    DT = [{'id': 't1', 'Plots': ['D'], 'Injector': MZ, 'Draw L/min': 0, 'Pump bar': 4.8, 'Mainline': 'shut', 'Measured on': '2026-12-12'},
          {'id': 't2', 'Plots': ['D'], 'Injector': HR, 'Draw L/min': 1.0, 'Pump bar': 4.8, 'In psi': 64, 'Out psi': 40, 'Mainline': 'shut', 'Measured on': '2026-12-12'}]
    dsel = json.loads(json.dumps(fsel)); dsel['auto'] = False
    for k in dsel['areas']: dsel['areas'][k].update(on=k == 'D', run=1 if k == 'D' else 0)
    c = ctx(b, zones=ZONES_FLOW, tables={'pump_settings': [PUMP], 'pump_runs': DT}, seed_data=seed_mz); pg = c.new_page(); errs = []
    pg.on('pageerror', lambda e: errs.append(str(e)))
    pg.goto(BASE + '/fertigation.html'); pg.wait_for_selector('h1')
    pg.evaluate(f"()=>localStorage.setItem('fert-sel',{json.dumps(json.dumps(dsel))})"); pg.reload(); pg.wait_for_selector('h1')
    rt = pg.inner_text('#results'); print('  D on Mazzei:', rt[:700].replace('\n', ' | '))
    check('Will run' in rt and 'Swap to the HR VENTURI-5' in rt and 'on the HR VENTURI-5 (20 mm) on 12 Dec' in rt, 'D: the Mazzei didn\'t draw but the HR did, so the run says swap to the HR')
    check('Then open it slowly until the out gauge rises to about 45 psi' in rt, 'the HR test (64 in / 40 out, mainline shut) says open the mainline until out reads 45')
    check('Swap the venturi to the <b>HR VENTURI-5 (20 mm)</b>' in pg.evaluate("()=>JSON.stringify(document.body.innerHTML)").replace('\\u003c', '<').replace('\\u003e', '>') or 'Swap the venturi to the HR VENTURI-5' in pg.inner_text('body'), 'the steps say to swap venturis')
    pl = json.loads(pg.evaluate("()=>{const p=__E.plan();return JSON.stringify({d:p.runs[0].draw,inj:p.runs[0].inj})}"))
    check(pl == {'d': 1.0, 'inj': HR}, f'the run uses the HR test\'s draw ({pl})')
    check(not errs, f'no page errors with venturi tests ({errs[:3]})')
    c.close()
    # ...and on the Zones tab: the tests show per venturi, and a new one saves for that plot alone
    c = ctx(b, 390, 844, zones=json.loads(json.dumps(ZONES_FLOW)), tables={'pump_settings': [PUMP], 'pump_runs': json.loads(json.dumps(DT))}); pg = c.new_page(); errs = []
    pg.on('pageerror', lambda e: errs.append(str(e))); pg.on('dialog', lambda d: d.accept())
    pg.goto(BASE + '/index.html'); pg.wait_for_selector('#plan')
    pg.click('nav.tabs button[data-tab="zones"]'); pg.click(f'[data-zedit="{D}"]'); pg.wait_for_timeout(200)
    pg.click('[data-plot="D"] details summary')
    vt = pg.inner_text('[data-plot="D"] details'); print('  D venturi tests:', vt[:500].replace('\n', ' | '))
    check("✗ didn't draw" in vt and '✓ drew 1 L/min' in vt and 'rises to about 45 psi' in vt, 'Zones → Edit shows D\'s tests for each venturi, with the mainline advice')
    pg.select_option('[data-pt="0|inj"]', MZ); pg.select_option('[data-pt="0|drew"]', 'yes'); pg.fill('[data-pt="0|jl"]', '1'); pg.fill('[data-pt="0|js"]', '75')
    pg.fill('[data-pt="0|in"]', '50'); pg.fill('[data-pt="0|out"]', '44')
    pg.click('[data-ptsave="0"]'); pg.wait_for_timeout(400)
    nr = pg.evaluate("()=>window.top.__TABLES.pump_runs.at(-1)")
    check(nr['Plots'] == ['D'] and nr['Injector'] == MZ and nr['Draw L/min'] == 0.8 and nr['Mainline'] == 'shut' and nr['Pump bar'] == 4.8, 'a new venturi test saves for D alone on the chosen venturi')
    vt = pg.inner_text('[data-plot="D"] details')
    check(vt.index('✓ drew 0.8 L/min') < vt.index("✗ didn't draw"), 'the newest Mazzei test (drew) is listed first, so it counts')
    check('Mazzei ✓' in vt, 'the summary shows the Mazzei now draws on D')
    pg.screenshot(path=os.path.join(ROOT, 'tests', 'out_')+'venturi_tests.png', full_page=True)
    check(not errs, f'no page errors adding a venturi test ({errs[:3]})')
    c.close()

    # 9. Pump power (from Home Assistant via the bridge) on the Today and Health tabs
    now = datetime.datetime.now(datetime.timezone.utc).isoformat()
    D = '46d6d00d-e1a6-437f-8646-bdda473fa236'
    def devs(pump_watts, running, watering, switch_on=True):
        rows = [{'id': 'bridge', 'Kind': 'Bridge', 'Name': 'Irrigation bridge', 'Online': True, 'Last seen': now, 'Updated at': now,
                 'Raw': {'control': {'Rain Bird': True}, 'runs': [], 'programs_on': True}},
                {'id': 'rainbird', 'Kind': 'Rain Bird', 'Name': 'Rain Bird', 'Online': True, 'Last seen': now, 'Updated at': now,
                 'Watering': watering, 'Active zone': D if watering else None, 'Remaining s': 600 if watering else None, 'Raw': {}},
                {'id': 'pump', 'Kind': 'Pump', 'Name': 'Irrigation pump', 'Online': True, 'Last seen': now, 'Updated at': now,
                 'Watering': running, 'Raw': {'watts': pump_watts, 'switch_on': switch_on, 'feeds': ['Rain Bird']}}]
        return rows
    for label, rows, want in [
            ('a watering zone shows the pump running', devs(565.3, True, True), 'Pump running · 565 W'),
            ('a watering zone with no pump power says so', devs(2, False, True, False), 'Pump not running (2 W): its plug is switched off'),
            ('nothing watering but the pump running is pointed out', devs(560, True, False), 'Pump running · 560 W with no zone on')]:
        c = ctx(b, 390, 844, zones=ZONES_FLOW, tables={'device_status': rows}); pg = c.new_page(); errs = []
        pg.on('pageerror', lambda e: errs.append(str(e)))
        pg.goto(BASE + '/index.html'); pg.wait_for_selector('#nowCards section')
        now_txt = pg.inner_text('#nowCards'); print('  now:', now_txt.replace('\n', ' | ')[:200])
        check(want in now_txt.replace('\n', ' '), label)
        check('offline' not in pg.inner_text('#statusPill').lower(), 'status pill unaffected by the pump')
        if 'plug' in want: pg.screenshot(path=os.path.join(ROOT, 'tests', 'out_')+'pump_no_power.png')
        if 'running ·' in want and 'zone on' not in want:
            pg.screenshot(path=os.path.join(ROOT, 'tests', 'out_')+'pump_running.png')
            pg.click('nav.tabs button[data-tab="health"]'); pg.wait_for_timeout(200)
            check('565 W, running' in pg.inner_text('#devices'), 'Health tab lists the pump with its watts')
        check(not errs, f'no page errors with pump readings ({errs[:3]})')
        c.close()
    old = devs(565, True, True); old[2]['Last seen'] = '2026-01-01T00:00:00+00:00'
    c = ctx(b, 390, 844, zones=ZONES_FLOW, tables={'device_status': old}); pg = c.new_page()
    pg.goto(BASE + '/index.html'); pg.wait_for_selector('#nowCards section')
    check('Pump' not in pg.inner_text('#nowCards'), 'an old pump reading is never shown as live')
    c.close()

    # 10. Water report at the end of a cycle: litres, flow and anything that stopped or changed
    AB, E_, F_ = '48fea4b9-d2ca-4564-ac9d-f49c4cd80b2f', '2c818364-ebd9-4f78-82e4-2a80416e55da', 'c64b1ff3-1e5d-4739-9afe-5c8eab797951'
    t0 = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(hours=2)
    def rw(n, zone, at, minutes, lpm, litres, watts, checks=(), usual=None, run='p1@today', asked=20, ended='finished'):
        return {'id': f'w{n}', 'Zone': zone, 'Started at': (t0 + datetime.timedelta(minutes=at)).isoformat(), 'Finished at': (t0 + datetime.timedelta(minutes=at + minutes)).isoformat(),
                'Program run': run, 'Requested by': f'program: Field (Main Cycle) 1 ({n}/3)' if run else 'Taylor', 'Minutes': minutes, 'Asked minutes': asked, 'Ended': ended,
                'Flow L/min': lpm, 'Usual L/min': usual, 'Pressure bar': 3.6 if lpm else None, 'Litres': litres, 'Pump minutes': minutes, 'Checks': list(checks),
                'Readings': {'flow': [], 'watts': [[m / 2, watts(m / 2)] for m in range(1, int(minutes * 2) + 1)]}}
    rows = [rw(1, AB, 0, 20, 34.9, 698, lambda m: 541 if m > 1 else 640, usual=35),
            rw(2, E_, 21, 20, 23.6, 189, lambda m: 431 if m < 8 else 3, [{'kind': 'stopped', 'at': 8, 'text': 'Flow stopped 8 min in'}], usual=23.5),
            rw(3, F_, 42, 20, None, None, lambda m: 600),
            rw(4, D, -300, 5, 44.0, 220, lambda m: 600, run=None, asked=5)]
    c = ctx(b, 390, 844, zones=ZONES_FLOW, tables={'irrigation_run_water': rows, 'device_status': devs(3, False, False)}); pg = c.new_page(); errs = []
    pg.on('pageerror', lambda e: errs.append(str(e)))
    pg.goto(BASE + '/index.html'); pg.wait_for_selector('#waterLast .cycle')
    wt = pg.inner_text('#waterLast'); print('  report:', wt.replace('\n', ' | '))
    check('Field (Main Cycle) 1' in wt and '887 L (1 zone not measured)' in wt and '60 min' in wt, 'Today shows the last cycle with its total litres')
    check('34.9 L/min · 698 L · 3.6 bar' in wt and 'usually 35 L/min' in wt, 'each zone shows flow, litres, pressure and its usual flow')
    check('Flow stopped 8 min in' in wt and '1 to check' in wt, 'a flow that stopped part-way is flagged')
    check('No flow reading in time' in wt, 'a zone with no reading says so')
    check('The figure on the Zones tab works out at 34 L/min' in wt, 'a measured flow well off the typed-in figure is pointed out')
    pg.locator('#waterCard').scroll_into_view_if_needed(); pg.locator('#waterCard').screenshot(path=os.path.join(ROOT, 'tests', 'out_')+'water_report.png')
    pg.click('#waterLast summary'); pg.evaluate('render()')
    check(pg.locator('#waterLast details[open]').count() == 0, 'a report you shut stays shut when the page refreshes')
    pg.click('#waterLast summary'); pg.evaluate('render()')
    check(pg.locator('#waterLast details[open]').count() == 1, '... and opens again')
    pg.click('#allReports')
    check(pg.is_visible('#reportsCard') and pg.locator('#waterAll .cycle').count() == 2, 'All reports lists every cycle, a zone run by hand on its own')
    pg.click('#waterAll .cycle:nth-child(2) summary'); pg.evaluate('render()')
    check(pg.locator('#waterAll details[open]').count() == 1 and '44.0 L/min' in pg.inner_text('#waterAll'), 'an opened report stays open when the page refreshes')
    pg.screenshot(path=os.path.join(ROOT, 'tests', 'out_')+'water_reports.png', full_page=True)
    check(pg.evaluate('document.documentElement.scrollWidth') <= 390, 'no sideways scroll on a phone')
    check(not errs, f'no page errors with water reports ({errs[:3]})')
    c.close()
    # 200 runs, 4 zones to a cycle: the first page (150) ends half-way through the 38th cycle
    many = [dict(rw(n, AB, -n * 60, 20, 35, 700, lambda m: 541, run=f'c{(n - 1) // 4}'), **{'Requested by': 'program: Old (1/4)'}) for n in range(1, 201)]
    c = ctx(b, 390, 844, zones=ZONES_FLOW, tables={'irrigation_run_water': many}); pg = c.new_page(); errs = []
    pg.on('pageerror', lambda e: errs.append(str(e)))
    pg.goto(BASE + '/index.html'); pg.wait_for_selector('#waterLast .cycle'); pg.click('#allReports')
    check(pg.locator('#waterAll .cycle').count() == 37 and pg.is_visible('#olderReports') and pg.is_hidden('#noOlder'), 'a long list starts with the newest cycles, none cut short')
    pg.evaluate('window.__newer = state.runWater.slice(0, 146)')
    pg.click('#olderReports'); pg.wait_for_selector('#noOlder', state='visible')
    check(pg.locator('#waterAll .cycle').count() == 50 and pg.is_hidden('#olderReports'), 'Show older reports reaches the very first one recorded')
    check(pg.locator('#waterAll .cycle', has_text='2,800 L').count() == 50, '... and every cycle still has all its zones')
    pg.evaluate('state.runWater = window.__newer; render()')
    check(pg.locator('#waterAll .cycle').count() == 50, '... and none drop out when new reports push the first page along')
    check(pg.evaluate('document.documentElement.scrollWidth') <= 390 and not errs, f'no sideways scroll or errors with older reports ({errs[:3]})')
    pg.locator('#olderReports, #noOlder >> visible=true').first.scroll_into_view_if_needed()
    c.close()
    # The page ends inside a program (runs 148-151) that had a zone started by hand (149) and another program (147, 150) in among it
    mixed = [dict(r, **{'Program run': {149: None, 147: 'other', 150: 'other', 148: 'split', 151: 'split', 146: 'split'}.get(n, r['Program run'])}) for n, r in enumerate(many, 1)]
    c = ctx(b, 390, 844, zones=ZONES_FLOW, tables={'irrigation_run_water': mixed}); pg = c.new_page()
    pg.goto(BASE + '/index.html'); pg.wait_for_selector('#waterLast .cycle'); pg.click('#allReports')
    check(pg.locator('#waterAll [data-cycle="split"], #waterAll [data-cycle="other"]').count() == 0, 'programs cut by the end of the page wait for the next one')
    pg.click('#olderReports'); pg.wait_for_selector('#noOlder', state='visible')
    check('2,100 L' in pg.inner_text('#waterAll [data-cycle="split"] summary') and '1,400 L' in pg.inner_text('#waterAll [data-cycle="other"] summary')
          and pg.evaluate('waterRows().length') == 200, '... and then have all their zones, even with a hand run in the middle')
    c.close()
    c = ctx(b, 390, 844, zones=ZONES_FLOW, tables={}); pg = c.new_page(); pg.goto(BASE + '/index.html'); pg.wait_for_selector('#nowCards section')
    check(pg.is_hidden('#waterCard'), 'no reports yet: the card stays hidden')
    c.close()

    # 6. Not signed in
    c = ctx(b, nosession=True); pg = c.new_page(); pg.goto(BASE + '/fertigation.html'); pg.wait_for_selector('h2')
    check('Sign in first' in pg.inner_text('h2'), 'signed out: asks to sign in on the irrigation app')
    c.close()

    # 10. Dismissing alerts: swipe on a phone, cross on a PC
    def al(id, kind, sev, msg, **k):
        return dict({'id': id, 'Kind': kind, 'Severity': sev, 'Message': msg, 'Raised at': now, 'Cleared at': None,
                     'Acknowledged at': None, 'Acknowledged by': None}, **k)
    ALERTS = [al('old', 'program_missed', 'warning', 'Old quick water gave up', **{'Acknowledged at': now, 'Acknowledged by': 'app'}),
              al('miss', 'program_missed', 'warning', 'Quick water gave up'), al('fail', 'command_failed', 'warning', "Plot D didn't start"),
              al('stop', 'stop_unconfirmed', 'critical', "Nursery won't stop")]
    c = b.new_context(viewport={'width': 390, 'height': 844}, has_touch=True, is_mobile=True, device_scale_factor=2)
    c.add_init_script(f"if(window===window.top){{window.__SEED={json.dumps(seed)};window.__ZONES={json.dumps(ZONES_FLOW)};window.__TABLES={json.dumps({'device_status': devs(0, False, False), 'irrigation_alerts': ALERTS})}}}")
    c.route('**/supabase-js@*/**', lambda r: r.fulfill(body=MOCK, content_type='application/javascript'))
    c.route(re.compile(r'https://fonts\.(googleapis|gstatic)\.com/.*'), lambda r: r.abort())
    pg = c.new_page(); errs = []; pg.on('pageerror', lambda e: errs.append(str(e)))
    pg.goto(BASE + '/index.html'); pg.wait_for_selector('#banners [data-alert]')
    cdp = c.new_cdp_session(pg)
    def swipe(sel, dx, dy=0, shot=None):
        bx = pg.locator(sel).bounding_box(); x, y = bx['x'] + bx['width'] / 2, bx['y'] + bx['height'] / 2
        touch = lambda t, pts: cdp.send('Input.dispatchTouchEvent', {'type': t, 'touchPoints': pts})
        touch('touchStart', [{'x': x, 'y': y}])
        for i in range(1, 11):
            touch('touchMove', [{'x': x + dx * i / 10, 'y': y + dy * i / 10}])
        if shot:
            pg.evaluate('()=>render()')   # a refresh mid-swipe
            pg.screenshot(path=os.path.join(ROOT, 'tests', 'out_') + shot)
        touch('touchEnd', []); pg.wait_for_timeout(500)
    row = lambda i: pg.evaluate("i=>window.__TABLES.irrigation_alerts.find(a=>a.id===i)", i)
    today = lambda: pg.inner_text('#banners')
    pg.screenshot(path=os.path.join(ROOT, 'tests', 'out_') + 'alerts.png')
    check('Old quick water' not in today() and pg.locator('#banners [data-alert]').count() == 3, 'an alert already marked seen is off Today')
    swipe('#banners [data-alert="miss"]', 40)
    check('Quick water gave up' in today() and not row('miss')['Acknowledged at'], 'a short swipe springs back')
    swipe('#banners [data-alert="miss"]', 0, -200)
    check('Quick water gave up' in today() and not row('miss')['Acknowledged at'], 'scrolling up over an alert keeps it')
    pg.evaluate('()=>window.scrollTo(0,0)')
    swipe('#banners [data-alert="miss"]', 170, shot='alert_swipe.png')
    check('Quick water gave up' not in today() and row('miss')['Cleared at'], 'swiping right dismisses and closes a missed-run alert')
    swipe('#banners [data-alert="fail"]', -170)
    check("didn't start" not in today() and row('fail')['Cleared at'], 'swiping left works too, and closes a failed start so the next one alerts afresh')
    swipe('#banners [data-alert="stop"]', -170)
    check("won't stop" not in today() and row('stop')['Acknowledged at'] and not row('stop')['Cleared at'], 'an ongoing problem leaves Today but stays open for the bridge')
    check('1 not fixed yet' in pg.inner_text('#statusPill'), 'the pill never says OK while a serious problem is still going')
    pg.evaluate("()=>{const a=window.__TABLES.irrigation_alerts.find(a=>a.id==='stop');a['Cleared at']=a['Raised at'];return load()}")
    check('All systems OK' in pg.inner_text('#statusPill'), 'the pill goes back to OK once it is fixed')
    pg.click('nav.tabs button[data-tab="health"]')
    check('Old quick water' in pg.inner_text('#healthBanners'), 'a dismissed alert that is still open shows on Health')
    pg.click('#healthBanners [data-ack="old"]'); pg.wait_for_timeout(200)
    check('Old quick water' not in pg.inner_text('#healthBanners') and row('old')['Cleared at'], 'the cross clears an old one off Health')
    check(pg.evaluate('()=>document.documentElement.scrollWidth') <= 390, 'no sideways scroll')
    check(not errs, f'no page errors dismissing alerts ({errs[:3]})')
    c.close()
    c = ctx(b, 1000, 700, zones=ZONES_FLOW, tables={'device_status': devs(0, False, False), 'irrigation_alerts': ALERTS}); pg = c.new_page()
    pg.goto(BASE + '/index.html'); pg.wait_for_selector('#banners [data-alert]')
    pg.click('#banners [data-ack="miss"]'); pg.wait_for_timeout(200)
    check('Quick water gave up' not in pg.inner_text('#banners') and pg.locator('#banners [data-alert]').count() == 2, 'on a PC the cross dismisses an alert')
    c.close()

    # 11. A request that's stuck says which device to go and check: the phone, the shed PC or the Rain Bird
    def stuck(status, rainbird=True, pc_quiet_s=0, ahead=False, offline_phone=False, wait=70, shot=None, result=None):
        t0 = datetime.datetime.now(datetime.timezone.utc); iso = lambda s: (t0 + datetime.timedelta(seconds=s)).isoformat()
        cmd = lambda id, st, zone=D, at=0, **k: dict({'id': id, 'Action': 'stop', 'Zone': zone, 'Status': st, 'Result': None, 'Requested at': iso(at), 'Requested by': 'app'}, **k)
        d = devs(652, True, True); d[1]['Online'] = rainbird
        d[0]['Last seen'] = iso(-pc_quiet_s) if pc_quiet_s else iso(wait)
        if not rainbird: d[1]['Error'] = 'no answer to the station check after 3 tries (TimeoutError: )'
        cmds = [cmd('me', status)] + ([cmd('first', 'sent', at=-20)] if ahead else []) + [
            cmd('run', 'running', at=-60, Action='start', Minutes=20, **{'Started at': iso(-60)})]
        al1 = [] if rainbird else [al('off', 'device_offline', 'warning', "Rain Bird is offline: No answer 6 times in a row (no answer to the station check after 3 tries (TimeoutError: )). Runs can't be started until it's back.")]
        c = ctx(b, 390, 844, zones=ZONES_FLOW, tables={'device_status': d, 'irrigation_commands': cmds, 'irrigation_alerts': al1}); pg = c.new_page()
        pg.on('pageerror', lambda e: fails.append('page error: ' + str(e)))
        pg.clock.install(time=t0)
        pg.goto(BASE + '/index.html'); pg.wait_for_selector('#nowCards section')
        if offline_phone: pg.evaluate("()=>{const f=sb.from;sb.from=t=>{const q=f(t),x={};for(const k in q)x[k]=k==='then'?(r=>r({data:null,error:{message:'Failed to fetch'}})):()=>x;return x}}")
        pg.evaluate("()=>{watchRequest('me','Stopping Plot D')}")
        pg.clock.run_for(wait * 1000); pg.wait_for_timeout(50)
        if result:
            pg.evaluate("r=>Object.assign(window.__TABLES.irrigation_commands.find(c=>c.id==='me'),{Status:'failed',Result:r})", result)
            pg.clock.run_for(6000); pg.wait_for_timeout(50)
        pg.evaluate('()=>render()')
        out = {'busy': pg.inner_text('#busyText'), 'now': pg.inner_text('#nowCards'), 'pill': pg.inner_text('#statusPill'), 'banners': pg.inner_text('#banners')}
        if shot: pg.screenshot(path=os.path.join(ROOT, 'tests', 'out_') + shot)
        pg.evaluate("()=>document.querySelector('nav.tabs button[data-tab=\"health\"]').click()"); out['health'] = pg.inner_text('#devices')
        if shot: pg.screenshot(path=os.path.join(ROOT, 'tests', 'out_') + 'health_' + shot)
        check(pg.evaluate('()=>document.documentElement.scrollWidth') <= 390, 'no sideways scroll')
        c.close(); print('  ' + out['busy']); return out
    o = stuck('sent', shot='stuck_rainbird.png')      # what happened on 29 Dec: the Rain Bird still marked online
    check("the Rain Bird hasn't confirmed it. The shed PC is working" in o['busy'] and 'answer from the shed PC' not in o['busy'], 'a slow stop points at the Rain Bird, not the shed PC')
    check('Stop not confirmed: the Rain Bird' in o['now'], 'the Watering now card says so too')
    o = stuck('sent', rainbird=False, wait=30, shot='stuck_rainbird_offline.png')
    check("the Rain Bird isn't answering. The shed PC is working" in o['busy'], 'a Rain Bird marked offline is named')
    check('Rain Bird not answering' in o['pill'] and "Rain Bird isn't answering the shed PC" in o['banners'], 'pill and alert name the Rain Bird')
    check('TimeoutError' not in o['banners'] + o['health'] and 'Not answering' in o['health'], 'no technical wording on Today or Health')
    o = stuck('sent', wait=5); check('telling the Rain Bird' in o['busy'], 'the first few seconds are not called a fault')
    o = stuck('pending', pc_quiet_s=400, shot='stuck_pc.png')
    check("the shed PC isn't answering" in o['busy'] and 'Rain Bird' not in o['busy'], 'a shed PC that has gone quiet is named')
    check('Not known' in o['health'], 'with the shed PC quiet, the Rain Bird is not known rather than OK')
    o = stuck('pending', ahead=True); check("the Rain Bird hasn't confirmed it" in o['busy'], 'a request queued behind a stuck one points at the Rain Bird')
    o = stuck('pending'); check("the shed PC hasn't picked this up yet" in o['busy'], 'a request nobody picked up points at the shed PC')
    o = stuck('sent', offline_phone=True, wait=30); check("this phone can't reach the internet" in o['busy'], 'a phone with no signal says it is the phone')
    o = stuck('sent', wait=90, result="couldn't reach the Rain Bird to stop Z4 — Plot D")
    check(o['busy'].startswith("✗ couldn't reach the Rain Bird"), 'the final answer still shows after more than a minute')
    b.close()
srv.terminate()
print('\n' + ('ALL PASSED' if not fails else f'{len(fails)} FAILED: {fails}'))
sys.exit(1 if fails else 0)
