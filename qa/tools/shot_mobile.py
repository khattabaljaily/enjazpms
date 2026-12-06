import http.cookiejar, sys, urllib.parse, urllib.request
from playwright.sync_api import sync_playwright
B, path, out = sys.argv[1], sys.argv[2], sys.argv[3]
w = int(sys.argv[4]) if len(sys.argv) > 4 else 390
cj = http.cookiejar.CookieJar(); op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))
op.open(B + '/accounts/login/'); tok = [c.value for c in cj if c.name == 'csrftoken'][0]
op.open(urllib.request.Request(B + '/accounts/login/', urllib.parse.urlencode({'username': 'a_owner', 'password': 'Kt-Test-2026!x', 'csrfmiddlewaretoken': tok}).encode(), {'Referer': B + '/'}))
sid = [c.value for c in cj if c.name == 'sessionid'][0]
with sync_playwright() as p:
    br = p.chromium.launch(); ctx = br.new_context(viewport={'width': w, 'height': 844}, device_scale_factor=1)
    ctx.add_cookies([{'name': 'sessionid', 'value': sid, 'url': B}]); pg = ctx.new_page()
    pg.goto(B + path); pg.wait_for_timeout(1800)
    sel = sys.argv[5] if len(sys.argv) > 5 else '.cx-table-wrap--stack'
    el = pg.query_selector(sel)
    if el: el.scroll_into_view_if_needed(); pg.wait_for_timeout(300)
    pg.screenshot(path=out); br.close()
