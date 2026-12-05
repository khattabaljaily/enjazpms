import http.cookiejar, sys, urllib.parse, urllib.request
from playwright.sync_api import sync_playwright
B = sys.argv[1]
cj = http.cookiejar.CookieJar(); op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))
op.open(B + '/accounts/login/'); tok = [c.value for c in cj if c.name == 'csrftoken'][0]
op.open(urllib.request.Request(B + '/accounts/login/', urllib.parse.urlencode({'username': 'a_owner', 'password': 'Kt-Test-2026!x', 'csrfmiddlewaretoken': tok}).encode(), {'Referer': B + '/'}))
sid = [c.value for c in cj if c.name == 'sessionid'][0]
JS = """() => [...document.querySelectorAll('input:not([type=hidden]):not([type=submit]):not([type=button]), select, textarea')].filter(e => e.offsetParent !== null).map(e => {
  const lab = (e.id && document.querySelector('label[for="' + CSS.escape(e.id) + '"]')) || e.closest('label');
  const ok = lab || e.getAttribute('aria-label') || e.getAttribute('aria-labelledby') || e.title;
  return [ok ? 1 : 0, e.id || e.name || e.type, e.getAttribute('placeholder') || '']; })"""
with sync_playwright() as p:
    br = p.chromium.launch(); ctx = br.new_context(viewport={'width': 1366, 'height': 768}); ctx.add_cookies([{'name': 'sessionid', 'value': sid, 'url': B}]); pg = ctx.new_page()
    tot = bad = 0
    for path in ('/settings/tenant/', '/customers/payments/', '/stocks/opening-balances/', '/stocks/transfers/', '/sales/create/', '/customers/', '/items/', '/accounts/users/'):
        pg.goto(B + path); pg.wait_for_timeout(1200); r = pg.evaluate(JS)
        b = [x for x in r if not x[0]]; tot += len(r); bad += len(b)
        print(f'{path:28} حقول مرئية {len(r):3} بلا ربط بعنوان {len(b):3} {[(x[1], x[2][:18]) for x in b[:4]]}')
    print('المجموع:', tot, 'بلا عنوان:', bad)
    br.close()
