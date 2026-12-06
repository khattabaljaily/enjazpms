"""Enjaz Comprehensive Test — 1.10/2.6: CDN unreachable (no internet): block every non-local request and open the main pages."""
import http.cookiejar, sys, urllib.parse, urllib.request
from playwright.sync_api import sync_playwright
B = sys.argv[1]
cj = http.cookiejar.CookieJar(); op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))
op.open(B + '/accounts/login/'); tok = [c.value for c in cj if c.name == 'csrftoken'][0]
op.open(urllib.request.Request(B + '/accounts/login/', urllib.parse.urlencode({'username': 'a_owner', 'password': 'Kt-Test-2026!x', 'csrfmiddlewaretoken': tok}).encode(), {'Referer': B + '/'}))
sid = [c.value for c in cj if c.name == 'sessionid'][0]
with sync_playwright() as p:
    br = p.chromium.launch()
    for online in (True, False):
        ctx = br.new_context(viewport={'width': 1366, 'height': 768}); ctx.add_cookies([{'name': 'sessionid', 'value': sid, 'url': B}])
        if not online:
            ctx.route('**/*', lambda r: r.continue_() if r.request.url.startswith(B) else r.abort())
        for path in ('/', '/sales/', '/sales/create/', '/sales/pos/', '/customers/'):
            pg = ctx.new_page(); errs = []
            pg.on('pageerror', lambda e: errs.append(str(e)[:70])); pg.goto(B + path, wait_until='load'); pg.wait_for_timeout(1500)
            rows = pg.evaluate("() => [...document.querySelectorAll('table tbody tr')].filter(e => e.offsetParent !== null).length")
            styled = pg.evaluate("() => getComputedStyle(document.querySelector('.btn, button') || document.body).borderRadius")
            ico = pg.evaluate("() => { const i = document.querySelector('i.fas, i.fa'); return i ? getComputedStyle(i, '::before').content : null }")
            print(f"{'online ' if online else 'OFFLINE'} {path:14} rows={rows:3} jsErrors={len(errs)} {errs[:1]} icon={ico}")
            if path == '/sales/' and not online: pg.screenshot(path=f'/tmp/offline-cdn-{B[-4:]}.png')
            pg.close()
        ctx.close()
    br.close()
