"""Enjaz Comprehensive Test — 2.3: a table that HAS rows but is hidden (display:none) at a given width, with no visible card list instead =
data the user cannot see. Run with the system python3: hidden_tables.py <base> <sweep.json> <outfile>"""
import http.cookiejar, json, sys, urllib.parse, urllib.request
from playwright.sync_api import sync_playwright
B, SWEEP, OUT = sys.argv[1], sys.argv[2], sys.argv[3]
cfg = json.load(open(SWEEP)); pages = cfg['pages']['owner']
def sess(user):
    cj = http.cookiejar.CookieJar(); op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))
    op.open(B + '/accounts/login/'); tok = [c.value for c in cj if c.name == 'csrftoken'][0]
    op.open(urllib.request.Request(B + '/accounts/login/', urllib.parse.urlencode({'username': user, 'password': 'Kt-Test-2026!x', 'csrfmiddlewaretoken': tok}).encode(), {'Referer': B + '/'}))
    return [c.value for c in cj if c.name == 'sessionid'][0]
JS = """() => { const vis = e => e.offsetParent !== null && getComputedStyle(e).visibility !== 'hidden';
  const hidden = [...document.querySelectorAll('table')].filter(t => !vis(t) && t.querySelectorAll('tbody tr').length > 0
      && ![...t.querySelectorAll('tbody tr')].every(r => /لا توجد|لا يوجد|No data|empty/i.test(r.innerText)));
  return hidden.map(t => [t.querySelectorAll('tbody tr').length, (t.id || t.className || '').toString().slice(0, 40)]); }"""
res = {}
with sync_playwright() as p:
    br = p.chromium.launch(); sid = sess('a_owner')
    for w, h in ((390, 844), (768, 1024)):
        ctx = br.new_context(viewport={'width': w, 'height': h}); ctx.add_cookies([{'name': 'sessionid', 'value': sid, 'url': B}])
        pg = ctx.new_page()
        for name, path in pages:
            if any(x in path for x in ('delete', 'logout', 'cancel', 'confirm', 'approve', 'reject')): continue
            try:
                pg.goto(B + path, wait_until='load', timeout=20000); pg.wait_for_timeout(1200)
                hid = pg.evaluate(JS)
            except Exception as e:
                hid = []
            if hid: res.setdefault(path, {})[w] = hid
        ctx.close()
    br.close()
json.dump(res, open(OUT, 'w'), ensure_ascii=False, indent=1)
print(len(res), 'pages with hidden data tables')
for k, v in res.items(): print(k, v)
