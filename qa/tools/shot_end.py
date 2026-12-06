import http.cookiejar, sys, urllib.parse, urllib.request
from playwright.sync_api import sync_playwright
B, path, out, w, h = sys.argv[1], sys.argv[2], sys.argv[3], int(sys.argv[4]), int(sys.argv[5])
cj = http.cookiejar.CookieJar(); op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))
op.open(B + '/accounts/login/'); tok = [c.value for c in cj if c.name == 'csrftoken'][0]
op.open(urllib.request.Request(B + '/accounts/login/', urllib.parse.urlencode({'username': 'a_owner', 'password': 'Kt-Test-2026!x', 'csrfmiddlewaretoken': tok}).encode(), {'Referer': B + '/'}))
sid = [c.value for c in cj if c.name == 'sessionid'][0]
with sync_playwright() as p:
    br = p.chromium.launch(); ctx = br.new_context(viewport={'width': w, 'height': h}); ctx.add_cookies([{'name': 'sessionid', 'value': sid, 'url': B}])
    pg = ctx.new_page(); pg.goto(B + path); pg.wait_for_timeout(1800)
    last = -1
    for _ in range(20):
        info = pg.evaluate("() => { const se = document.scrollingElement; window.scrollTo(0, se.scrollHeight); const s=document.querySelector('.sidebar'); if (s) s.scrollTop = s.scrollHeight; return [se.scrollHeight, innerHeight, getComputedStyle(document.querySelector('main .content')||document.body).paddingBottom]; }")
        pg.wait_for_timeout(500)
        if info[0] == last: break
        last = info[0]
    pg.wait_for_timeout(400); pg.screenshot(path=out); print(info); br.close()
