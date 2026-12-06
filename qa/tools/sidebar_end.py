import http.cookiejar, sys, urllib.parse, urllib.request
from playwright.sync_api import sync_playwright
B = sys.argv[1]
cj = http.cookiejar.CookieJar(); op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))
op.open(B + '/accounts/login/'); tok = [c.value for c in cj if c.name == 'csrftoken'][0]
op.open(urllib.request.Request(B + '/accounts/login/', urllib.parse.urlencode({'username': 'a_owner', 'password': 'Kt-Test-2026!x', 'csrfmiddlewaretoken': tok}).encode(), {'Referer': B + '/'}))
sid = [c.value for c in cj if c.name == 'sessionid'][0]
with sync_playwright() as p:
    br = p.chromium.launch(); ctx = br.new_context(viewport={'width': 1366, 'height': 768}); ctx.add_cookies([{'name': 'sessionid', 'value': sid, 'url': B}])
    pg = ctx.new_page(); pg.goto(B + '/sales/create/'); pg.wait_for_timeout(1500)
    print(pg.evaluate("""() => { const s = document.querySelector('.sidebar'); s.scrollTop = s.scrollHeight;
      const items = [...s.querySelectorAll('a, button')].filter(e => e.getClientRects().length);
      const last = items[items.length - 1]; const r = last.getBoundingClientRect(); const f = document.querySelector('#help-fab').getBoundingClientRect();
      const top = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
      const overlap = !(r.right < f.left || r.left > f.right || r.bottom < f.top || r.top > f.bottom);
      return {last: last.innerText.trim().slice(0, 20), lastRect: [Math.round(r.left), Math.round(r.top), Math.round(r.right), Math.round(r.bottom)],
              fab: [Math.round(f.left), Math.round(f.top), Math.round(f.right), Math.round(f.bottom)], overlap, centerHitsFab: !!(top && top.closest('#help-fab'))}; }"""))
    pg.screenshot(path=f'/tmp/kt_tools/sidebar_end_{B[-4:]}.png', clip={'x': 1066, 'y': 568, 'width': 300, 'height': 200}); br.close()
