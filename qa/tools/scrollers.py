import http.cookiejar, sys, urllib.parse, urllib.request
from playwright.sync_api import sync_playwright
B, path, w, h = sys.argv[1], sys.argv[2], int(sys.argv[3]), int(sys.argv[4])
cj = http.cookiejar.CookieJar(); op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))
op.open(B + '/accounts/login/'); tok = [c.value for c in cj if c.name == 'csrftoken'][0]
op.open(urllib.request.Request(B + '/accounts/login/', urllib.parse.urlencode({'username': 'a_owner', 'password': 'Kt-Test-2026!x', 'csrfmiddlewaretoken': tok}).encode(), {'Referer': B + '/'}))
sid = [c.value for c in cj if c.name == 'sessionid'][0]
with sync_playwright() as p:
    br = p.chromium.launch(); ctx = br.new_context(viewport={'width': w, 'height': h}); ctx.add_cookies([{'name': 'sessionid', 'value': sid, 'url': B}])
    pg = ctx.new_page(); pg.goto(B + path); pg.wait_for_timeout(1800)
    print(pg.evaluate("""() => [...document.querySelectorAll('*')].filter(e => { const s = getComputedStyle(e); return /(auto|scroll)/.test(s.overflowY) && e.scrollHeight > e.clientHeight + 5; })
        .map(e => (e.tagName + '.' + e.className).slice(0, 60) + ' sh=' + e.scrollHeight + ' ch=' + e.clientHeight)"""))
    print('doc', pg.evaluate("() => [document.scrollingElement.scrollHeight, document.scrollingElement.clientHeight, getComputedStyle(document.body).overflowY, getComputedStyle(document.documentElement).overflowY]"))
    br.close()
