"""Enjaz Comprehensive Test — 2.3: for each page whose data table is hidden at a width, is the FIRST ROW's content visible some other way
(cards)? Takes distinct cell texts (>=3 chars) of the first row and checks them in the VISIBLE text. Run with system python3."""
import http.cookiejar, json, sys, urllib.parse, urllib.request
from playwright.sync_api import sync_playwright
B, HID, OUT = sys.argv[1], sys.argv[2], sys.argv[3]
pages = [p for p in json.load(open(HID)) if not p.startswith('/sales/1/') and 'settings' not in p]
cj = http.cookiejar.CookieJar(); op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))
op.open(B + '/accounts/login/'); tok = [c.value for c in cj if c.name == 'csrftoken'][0]
op.open(urllib.request.Request(B + '/accounts/login/', urllib.parse.urlencode({'username': 'a_owner', 'password': 'Kt-Test-2026!x', 'csrfmiddlewaretoken': tok}).encode(), {'Referer': B + '/'}))
sid = [c.value for c in cj if c.name == 'sessionid'][0]
JS = """() => { const vis = e => { for (let x = e; x; x = x.parentElement) { const s = getComputedStyle(x); if (s.display === 'none' || s.visibility === 'hidden') return false; } return true; };
  const t = [...document.querySelectorAll('table')].find(t => t.querySelectorAll('tbody tr').length && ![...t.querySelectorAll('tbody tr')].every(r => /لا توجد|لا يوجد/.test(r.innerText)));
  if (!t) return null;
  const cells = [...t.querySelector('tbody tr').querySelectorAll('td')].map(c => c.innerText.trim().split('\\n')[0]).filter(x => x.length >= 3 && !/^[\\d.,\\s-]+$/.test(x));
  const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT); let vtext = '';
  while (walker.nextNode()) { const n = walker.currentNode; const el = n.parentElement; if (n.textContent.trim() && vis(el) && !el.closest('option, select, nav, header, aside, script, style')) vtext += ' ' + n.textContent; }
  return {cells: cells.slice(0, 6), found: cells.slice(0, 6).filter(c => vtext.includes(c)).length}; }"""
res = {}
with sync_playwright() as p:
    br = p.chromium.launch()
    for w, h in ((1366, 768), (768, 1024), (390, 844)):
        ctx = br.new_context(viewport={'width': w, 'height': h}); ctx.add_cookies([{'name': 'sessionid', 'value': sid, 'url': B}])
        pg = ctx.new_page()
        for path in pages:
            pg.goto(B + path); pg.wait_for_timeout(1500)
            r = pg.evaluate(JS)
            if r: res.setdefault(path, {})[w] = (r['found'], len(r['cells']))
        ctx.close()
    br.close()
json.dump(res, open(OUT, 'w'), ensure_ascii=False, indent=1)
bad = {k: v for k, v in res.items() if v.get(1366, (0, 0))[0] > 0 and (v.get(390, (0, 0))[0] == 0 or v.get(768, (0, 0))[0] == 0)}
print(f'{len(res)} list pages; first-row data visible on desktop but NOT on a smaller width: {len(bad)}')
for k, v in res.items(): print(('!! ' if k in bad else '   ') + k, 'desktop/tablet/mobile found-of-total:', v.get(1366), v.get(768), v.get(390))
