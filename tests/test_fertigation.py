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
MOCK = open(os.path.join(ROOT, 'tests', 'mock_supabase.js')).read()
srv = subprocess.Popen([sys.executable, '-m', 'http.server', '8765', '--bind', '127.0.0.1'], cwd=ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
time.sleep(1)
BASE = 'http://127.0.0.1:8765'
fails = []
def check(cond, what):
    print(('PASS ' if cond else 'FAIL ') + what)
    if not cond: fails.append(what)

def ctx(browser, w=1280, h=900, nosession=False):
    c = browser.new_context(viewport={'width': w, 'height': h})
    c.add_init_script(f"if(window===window.top){{window.__SEED={json.dumps(seed)};window.__ZONES={json.dumps(ZONES)};window.__NOSESSION={'true' if nosession else 'false'}}}")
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

    # 6. Not signed in
    c = ctx(b, nosession=True); pg = c.new_page(); pg.goto(BASE + '/fertigation.html'); pg.wait_for_selector('h2')
    check('Sign in first' in pg.inner_text('h2'), 'signed out: asks to sign in on the irrigation app')
    c.close(); b.close()
srv.terminate()
print('\n' + ('ALL PASSED' if not fails else f'{len(fails)} FAILED: {fails}'))
sys.exit(1 if fails else 0)
