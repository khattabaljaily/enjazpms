"""Enjaz Comprehensive Test — KT-39: tiny text (<12px) and small touch targets (<36px) on 10 main pages at 390px. Usage: python3 pw_small_mobile.py BASE_URL"""
import http.cookiejar, sys, urllib.parse, urllib.request
from playwright.sync_api import sync_playwright
B = sys.argv[1]
PAGES = ['/', '/sales/', '/sales/create/', '/customers/', '/items/', '/reports/sales/by-customer/', '/customers/payments/', '/stocks/', '/settings/tenant/', '/employees/salaries/']
cj = http.cookiejar.CookieJar(); op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))
op.open(B + '/accounts/login/'); tok = [c.value for c in cj if c.name == 'csrftoken'][0]
op.open(urllib.request.Request(B + '/accounts/login/', urllib.parse.urlencode({'username': 'a_owner', 'password': 'Kt-Test-2026!x', 'csrfmiddlewaretoken': tok}).encode(), {'Referer': B + '/'}))
sid = [c.value for c in cj if c.name == 'sessionid'][0]
JS = """() => { const vis = e => e.getClientRects().length && getComputedStyle(e).visibility !== 'hidden';
 const tiny = [...document.querySelectorAll('body *')].filter(e => vis(e) && e.children.length === 0 && (e.innerText || '').trim().length > 1 && parseFloat(getComputedStyle(e).fontSize) < 12).length;
 const targets = [...document.querySelectorAll('a, button, [role=button], input, select')].filter(vis).filter(e => { const r = e.getBoundingClientRect(); return r.width && (r.width < 36 || r.height < 36) && !e.closest('.ai-panel, .help-panel, .training-panel, .modal:not(.show)'); }).length;
 return [tiny, targets]; }"""
tt = [0, 0]
with sync_playwright() as p:
    br = p.chromium.launch(); ctx = br.new_context(viewport={'width': 390, 'height': 844}, has_touch=True, is_mobile=True)
    ctx.add_cookies([{'name': 'sessionid', 'value': sid, 'url': B}]); pg = ctx.new_page()
    for path in PAGES:
        pg.goto(B + path); pg.wait_for_timeout(1200); a, b = pg.evaluate(JS); tt[0] += a; tt[1] += b
        print(f'{path:32} tinyText={a:3} smallTargets={b:3}')
    br.close()
print('TOTAL tinyText', tt[0], 'smallTargets', tt[1])
