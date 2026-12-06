import http.cookiejar, sys, urllib.parse, urllib.request, json
from playwright.sync_api import sync_playwright
B = sys.argv[1]; path = sys.argv[2] if len(sys.argv) > 2 else '/'
cj = http.cookiejar.CookieJar(); op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))
op.open(B + '/accounts/login/'); tok = [c.value for c in cj if c.name == 'csrftoken'][0]
op.open(urllib.request.Request(B + '/accounts/login/', urllib.parse.urlencode({'username': 'a_owner', 'password': 'Kt-Test-2026!x', 'csrfmiddlewaretoken': tok}).encode(), {'Referer': B + '/'}))
sid = [c.value for c in cj if c.name == 'sessionid'][0]
JS = """() => {
 const lab = e => (e.getAttribute('aria-label') || e.title || e.innerText || '').trim().slice(0, 25);
 const path = e => { const p = []; for (let x = e; x && p.length < 3; x = x.parentElement) p.push(x.tagName.toLowerCase() + (x.className && typeof x.className === 'string' ? '.' + x.className.trim().split(/\\s+/).slice(0, 2).join('.') : '')); return p.join(' < '); };
 const vis = e => e.getClientRects().length && getComputedStyle(e).visibility !== 'hidden';
 const tiny = [...document.querySelectorAll('body *')].filter(e => vis(e) && e.children.length === 0 && (e.innerText || '').trim().length > 1 && parseFloat(getComputedStyle(e).fontSize) < 12)
   .map(e => [lab(e), getComputedStyle(e).fontSize, path(e)]);
 const targets = [...document.querySelectorAll('a, button, [role=button], input, select')].filter(vis).filter(e => { const r = e.getBoundingClientRect(); return r.width && (r.width < 36 || r.height < 36); })
   .map(e => { const r = e.getBoundingClientRect(); return [lab(e), Math.round(r.width) + 'x' + Math.round(r.height), path(e)]; });
 return {tiny: tiny.slice(0, 25), targets: targets.slice(0, 25)}; }"""
with sync_playwright() as p:
    br = p.chromium.launch(); ctx = br.new_context(viewport={'width': 390, 'height': 844}, has_touch=True, is_mobile=True)
    ctx.add_cookies([{'name': 'sessionid', 'value': sid, 'url': B}]); pg = ctx.new_page(); pg.goto(B + path); pg.wait_for_timeout(1500)
    r = pg.evaluate(JS)
    for k in r:
        print('==', k, len(r[k]))
        for x in r[k]: print('  ', x)
    br.close()
