import http.cookiejar, sys, urllib.parse, urllib.request
from playwright.sync_api import sync_playwright
B, out = sys.argv[1], sys.argv[2]
cj = http.cookiejar.CookieJar(); op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))
op.open(B + '/accounts/login/'); tok = [c.value for c in cj if c.name == 'csrftoken'][0]
op.open(urllib.request.Request(B + '/accounts/login/', urllib.parse.urlencode({'username': 'a_owner', 'password': 'Kt-Test-2026!x', 'csrfmiddlewaretoken': tok}).encode(), {'Referer': B + '/'}))
sid = [c.value for c in cj if c.name == 'sessionid'][0]
with sync_playwright() as p:
    br = p.chromium.launch(); ctx = br.new_context(viewport={'width': 390, 'height': 844}, has_touch=True, is_mobile=True)
    ctx.add_cookies([{'name': 'sessionid', 'value': sid, 'url': B}]); pg = ctx.new_page(); pg.goto(B + '/sales/'); pg.wait_for_timeout(1500)
    pg.click('.sidebar-toggle'); pg.wait_for_timeout(600); pg.screenshot(path=out); br.close()
