import http.cookiejar, sys, urllib.parse, urllib.request
from playwright.sync_api import sync_playwright
B, USER = 'http://127.0.0.1:8766', 'a_owner'
cj = http.cookiejar.CookieJar(); op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))
op.open(B + '/accounts/login/'); tok = [c.value for c in cj if c.name == 'csrftoken'][0]
op.open(urllib.request.Request(B + '/accounts/login/', urllib.parse.urlencode({'username': USER, 'password': 'Kt-Test-2026!x', 'csrfmiddlewaretoken': tok}).encode(), {'Referer': B + '/'}))
sid = [c.value for c in cj if c.name == 'sessionid'][0]
with sync_playwright() as p:
    br = p.chromium.launch()
    for path in sys.argv[1:]:
        for name, (w, h) in {'mobile': (390, 844), 'desktop': (1366, 768)}.items():
            ctx = br.new_context(viewport={'width': w, 'height': h}); ctx.add_cookies([{'name': 'sessionid', 'value': sid, 'url': B}])
            pg = ctx.new_page(); errs = []; reqs = []
            pg.on('console', lambda m: errs.append(m.text[:140]) if m.type == 'error' else None)
            pg.on('pageerror', lambda e: errs.append('PAGEERR ' + str(e)[:140]))
            pg.on('response', lambda r: reqs.append((r.status, r.url.split('127.0.0.1:8766')[-1][:60])) if '/api' in r.url else None)
            pg.goto(B + path); pg.wait_for_timeout(2500)
            info = pg.evaluate("""() => { const vis = e => e && e.offsetParent !== null;
              const tb = [...document.querySelectorAll('table')].map(t => [vis(t), t.querySelectorAll('tbody tr').length]);
              const cards = [...document.querySelectorAll('[class*=mobile], [class*=cards], [id*=cards], [id*=mobile], [id*=list]')]
                .map(e => [e.id || e.className.toString().slice(0, 30), vis(e), e.children.length]).slice(0, 6);
              return {tables: tb, containers: cards}; }""")
            print(f'## {path} {name}: api={reqs[:3]} errors={errs[:3]}\n   {info}')
            pg.screenshot(path=f'/tmp/pms_kt/out/mlist-{path.strip("/").replace("/", "-")}-{name}.png', full_page=True)
            ctx.close()
    br.close()
