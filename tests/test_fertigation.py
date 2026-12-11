"""Browser tests for the Fertigation tab, with a stand-in for Supabase (tests/mock_supabase.js).
Run from the repo root:  pip install playwright && python -m playwright install chromium && python tests/test_fertigation.py
Exits non-zero if anything fails. Golden numbers are in tests/fertigation_golden.json."""
import json, re, subprocess, time, sys, os, shutil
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

def ctx(browser, w=1280, h=900, nosession=False, zones=None, tables=None):
    c = browser.new_context(viewport={'width': w, 'height': h})
    c.add_init_script(f"if(window===window.top){{window.__SEED={json.dumps(seed)};window.__ZONES={json.dumps(zones or ZONES)};window.__TABLES={json.dumps(tables or {})};window.__NOSESSION={'true' if nosession else 'false'}}}")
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
    zsel = pg.eval_on_selector('[data-path="areas.0.zoneId"]', 'e=>e.selectedOptions[0].textContent'); print('  D zone picker:', zsel)
    check(zsel == 'Z4 — Plot D, Rain Bird station 6', 'Setup shows the zone picker with D on Z4')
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
    check('Flow from the Zones tab (Z4 — Plot D): 54.4 L/min at 4.8 bar, 9 heads running' in st, 'Setup shows D\'s flow comes from the Zones tab')
    check('72.7 L/min for Z9' in st, 'Setup shows the GH1+GH2 zone total')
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
    check('Drew 1 L/min when you ran it' in rt and 'About 40 psi (what worked' in rt and 'Fully shut, as when it drew' in rt, 'the new reading is used straight away: draw, out gauge and mainline')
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
    check('Mazzei' in pk and 'mainline part-open' in pk and pk.index('HR VENTURI-5') < pk.index('E + H') < pk.index('Mazzei') < pk.index('D + H'), 'readings are grouped by injector, with the mainline setting')
    check('in the loop now' in pk, 'the injector in the loop now is marked')
    check('from 20 to 90 L/min' in pg.inner_text('#pumpCard'), 'pump range saves')
    pg.screenshot(path=os.path.join(ROOT, 'tests', 'out_')+'irr_zones.png', full_page=True)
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

    # 6. Not signed in
    c = ctx(b, nosession=True); pg = c.new_page(); pg.goto(BASE + '/fertigation.html'); pg.wait_for_selector('h2')
    check('Sign in first' in pg.inner_text('h2'), 'signed out: asks to sign in on the irrigation app')
    c.close(); b.close()
srv.terminate()
print('\n' + ('ALL PASSED' if not fails else f'{len(fails)} FAILED: {fails}'))
sys.exit(1 if fails else 0)
