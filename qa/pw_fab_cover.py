"""Enjaz Comprehensive Test — KT-35: at the END of each page (max scroll) and of the sidebar, no floating button covers an
interactive element. Usage: python3 pw_fab_cover.py BASE_URL. Prints covered elements per page and width."""
import http.cookiejar, sys, urllib.parse, urllib.request
from playwright.sync_api import sync_playwright
B = sys.argv[1]
PAGES = ('/', '/customers/', '/sales/', '/customers/payments/', '/items/', '/employees/salaries/')
FABS = '#ai-fab, #help-fab, #training-fab'
JS = """(fabs) => {
  const fabEls = [...document.querySelectorAll(fabs)].filter(f => f.offsetParent !== null || getComputedStyle(f).position === 'fixed');
  const rects = fabEls.map(f => f.getBoundingClientRect()).filter(r => r.width && r.top > innerHeight / 2);   // الأزرار العائمة أسفل الشاشة
  const out = [];
  const els = [...document.querySelectorAll('main button, main a[href], main input, main select, .sidebar a, .sidebar button, .sidebar .user-card, .sidebar [class*=user]')]
     .filter(e => !e.closest(fabs) && e.getClientRects().length && getComputedStyle(e).visibility !== 'hidden');
  for (const e of els) {
    const r = e.getBoundingClientRect(); if (!r.width || r.bottom < 0 || r.top > innerHeight) continue;
    // أي تداخل في المساحة (لا مركز العنصر وحده): زر عائم فوق جزء من بند يحجبه
    const hit = rects.find(f => r.left < f.right - 4 && r.right > f.left + 4 && r.top < f.bottom - 4 && r.bottom > f.top + 4);
    if (hit) out.push((e.innerText || e.title || e.getAttribute('aria-label') || e.className).toString().trim().split(String.fromCharCode(10))[0].slice(0, 25) + ' @' + Math.round(r.left) + ',' + Math.round(r.top));
  }
  return out; }"""
cj = http.cookiejar.CookieJar(); op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))
op.open(B + '/accounts/login/'); tok = [c.value for c in cj if c.name == 'csrftoken'][0]
op.open(urllib.request.Request(B + '/accounts/login/', urllib.parse.urlencode({'username': 'a_owner', 'password': 'Kt-Test-2026!x', 'csrfmiddlewaretoken': tok}).encode(), {'Referer': B + '/'}))
sid = [c.value for c in cj if c.name == 'sessionid'][0]
total = 0
with sync_playwright() as p:
    br = p.chromium.launch()
    for w, h in ((390, 844), (768, 1024), (1366, 768)):
        ctx = br.new_context(viewport={'width': w, 'height': h}); ctx.add_cookies([{'name': 'sessionid', 'value': sid, 'url': B}])
        pg = ctx.new_page()
        for path in PAGES:
            pg.goto(B + path); pg.wait_for_timeout(1500)
            last = -1
            for _ in range(20):   # صفحات تحمّل المزيد عند بلوغ النهاية: نكرر حتى يثبت الطول
                height = pg.evaluate("() => { window.scrollTo(0, document.documentElement.scrollHeight); const s = document.querySelector('.sidebar'); if (s) s.scrollTop = s.scrollHeight; return document.documentElement.scrollHeight; }")
                pg.wait_for_timeout(500)
                if height == last:
                    break
                last = height
            pg.wait_for_timeout(1500)   # اكتمال آخر تحميل قبل القياس
            covered = pg.evaluate(JS, FABS)
            total += len(covered)
            print(f'{w:5} {path:22} covered={len(covered)} {covered[:4]}')
        ctx.close()
    br.close()
print('TOTAL covered:', total)
