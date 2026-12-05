import http.cookiejar, urllib.parse, urllib.request
from playwright.sync_api import sync_playwright
B='http://127.0.0.1:8766'
cj=http.cookiejar.CookieJar(); op=urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))
op.open(B+'/accounts/login/'); tok=[c.value for c in cj if c.name=='csrftoken'][0]
op.open(urllib.request.Request(B+'/accounts/login/', urllib.parse.urlencode({'username':'a_owner','password':'Kt-Test-2026!x','csrfmiddlewaretoken':tok}).encode(), {'Referer':B+'/'}))
sid=[c.value for c in cj if c.name=='sessionid'][0]
with sync_playwright() as p:
    br=p.chromium.launch(); ctx=br.new_context(viewport={'width':390,'height':844}, has_touch=True); ctx.add_cookies([{'name':'sessionid','value':sid,'url':B}])
    pg=ctx.new_page(); pg.goto(B+'/customers/'); pg.wait_for_timeout(1500)
    r=pg.evaluate("""() => { const out = []; const btns = [...document.querySelectorAll('#customersTable tbody tr button, #customersTable tbody tr a, .customer-card button, [class*=card] button')].filter(e => e.offsetParent !== null);
      for (const b of btns.slice(0, 40)) { b.scrollIntoView({block: 'end'}); const r = b.getBoundingClientRect(); const x = r.left + r.width / 2, y = r.top + r.height / 2;
        const top = document.elementFromPoint(x, y); if (top && !b.contains(top) && !top.contains(b)) out.push([(b.title || b.innerText || b.className).toString().slice(0, 20), (top.id || top.className || top.tagName).toString().slice(0, 40), Math.round(x), Math.round(y)]); }
      return [btns.length, out]; }""")
    print('أزرار فحصت:', r[0], '| أزرار يغطيها عنصر آخر عند التمرير لأسفل الشاشة:', len(r[1])); [print('  ', x) for x in r[1][:6]]
    ctx.close(); br.close()
