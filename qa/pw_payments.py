"""Enjaz Comprehensive Test — 2.5/2.6: does a list that loads by AJAX show its rows in a real browser (mobile and desktop, Chromium and
Firefox), and when? Run with the SYSTEM python3 (Playwright lives there). Usage: python3 pw_payments.py <base> <path> <user>"""
import http.cookiejar
import sys
import time
import urllib.parse
import urllib.request

from playwright.sync_api import sync_playwright

B, PATH, USER = sys.argv[1], sys.argv[2], sys.argv[3]
PW = 'Kt-Test-2026!x'


def session(user):
    cj = http.cookiejar.CookieJar()
    op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))
    op.open(B + '/accounts/login/')
    tok = [c.value for c in cj if c.name == 'csrftoken'][0]
    op.open(urllib.request.Request(B + '/accounts/login/', urllib.parse.urlencode(
        {'username': user, 'password': PW, 'csrfmiddlewaretoken': tok}).encode(), {'Referer': B + '/'}))
    return [c.value for c in cj if c.name == 'sessionid'][0]


sid = session(USER)
COUNT = """() => { const t = document.querySelectorAll('table tbody tr, [class*=card] [class*=row], [data-id], [data-payment-id]');
  const vis = [...t].filter(e => e.offsetParent !== null && e.innerText.trim().length > 0);
  return [vis.length, document.body.innerText.length, /SAL-0000|PUR-0000/.test(document.body.innerText)]; }"""
with sync_playwright() as p:
    for eng in ('chromium', 'firefox'):
        br = getattr(p, eng).launch()
        for name, (w, h) in {'mobile': (390, 844), 'desktop': (1366, 768)}.items():
            ctx = br.new_context(viewport={'width': w, 'height': h})
            ctx.add_cookies([{'name': 'sessionid', 'value': sid, 'url': B}])
            pg = ctx.new_page()
            pg.goto(B + PATH)
            t0 = time.time()
            out = []
            for at in (0.7, 3, 6):
                time.sleep(max(0, at - (time.time() - t0)))
                out.append((at, pg.evaluate(COUNT)))
            print(eng, name, ' | '.join(f'{a}s rows={v[0]} text={v[1]} invoiceNo={v[2]}' for a, v in out))
            ctx.close()
        br.close()
