"""Enjaz Comprehensive Test — pillar 3 live probes (3.3 login/sessions, 3.4 isolation, 3.5 XSS/CSRF/redirects).

Run: python3 sec_live.py <base_url> <ids.json>     (server on the isolated DB, data from s00_setup.py)
Prints one line per probe: PASS / FAIL / INFO with the evidence. Changes only test data.
"""
import json
import re
import sys
import urllib.request

sys.path.insert(0, '/home/khattab/LocalServer/Enjaz-Comprehensive-Test/tools')
from http_driver import Web  # noqa: E402

BASE, IDS = sys.argv[1], json.load(open(sys.argv[2]))
PW, BAD = 'Kt-Test-2026!x', 'wrong-password-1'
LOGIN = '/accounts/login/'
res = []


def out(status, probe, evidence=''):
    res.append((status, probe, evidence))
    print(f'{status:5} {probe} :: {evidence}'[:400], flush=True)


def web():
    return Web(BASE, login_path=LOGIN)


def logged(u):
    w = web().login(u, PW)
    code, _ = w.req('/', follow=False)
    return w, code


# ---------- 3.3 login ----------
w, c = logged('a_owner')
out('PASS' if c == 200 else 'FAIL', 'control: owner login reaches dashboard', f'/ -> {c} {w.location}')

# suspended user
w = web()
w.login('a_off', PW)
c, _ = w.req('/', follow=False)
out('PASS' if c in (302, 403) and 'login' in (w.location or '') else 'FAIL', '3.3 suspended user cannot log in',
    f'/ -> {c} {w.location}')

# session id rotates on login
w = web()
w.get(LOGIN)
before = w.cookie('sessionid')
w.req(LOGIN, {'username': 'a_cash', 'password': PW}, follow=False)
out('PASS' if w.cookie('sessionid') and w.cookie('sessionid') != before else 'FAIL', '3.3 new session id after login',
    f'before={before is not None} after_changed={w.cookie("sessionid") != before}')

# logout kills the server session
w, _ = logged('a_cash')
sid = w.cookie('sessionid')
w.req('/accounts/logout/', {}, follow=False)
w3 = web()
w3.jar = w.jar
for ck in w3.jar:
    if ck.name == 'sessionid':
        ck.value = sid
w3.op = w.op
c, _ = w3.req('/', follow=False)
out('PASS' if c == 302 and 'login' in (w3.location or '') else 'FAIL', '3.3 logout ends the server session (old cookie replayed)',
    f'replayed / -> {c} {w3.location}')

# open redirect after login
for nxt in ('https://evil.example/x', '//evil.example/x', '/\\evil.example'):
    w = web()
    w.get(LOGIN)
    c, _ = w.req(LOGIN + '?next=' + urllib.request.quote(nxt, safe=''), {'username': 'a_cash', 'password': PW, 'next': nxt},
                 follow=False)
    bad = bool(w.location) and 'evil.example' in w.location
    out('FAIL' if bad else 'PASS', f'3.5 open redirect after login next={nxt}', f'{c} Location={w.location}')

# password reset: reachable by a visitor? does it reveal whether an account exists?
w = web()
c, t = w.req('/accounts/password-reset/', follow=False)
out('PASS' if c == 200 else 'FAIL', '3.3 password reset page reachable by a visitor', f'GET -> {c} {w.location}')
if c == 200:
    c1, t1 = w.req('/accounts/password-reset/', {'email': 'nobody-here@kt.test'})
    c2, t2 = w.req('/accounts/password-reset/', {'email': 'a_cash@kt.test'})
    leak = ('لا يوجد حساب' in t1) != ('لا يوجد حساب' in t2)
    out('FAIL' if leak else 'PASS', '3.3 reset does not reveal account existence', f'unknown={c1} known={c2} differs={leak}')

# ---------- 3.5 CSRF ----------
w, _ = logged('a_owner')
import urllib.parse  # noqa: E402
req = urllib.request.Request(BASE + '/accounts/profile/', urllib.parse.urlencode({'action': 'profile', 'first_name': 'x'}).encode(),
                             {'Referer': BASE + '/'})
try:
    c = w.op.open(req, timeout=30).getcode()
except urllib.error.HTTPError as e:
    c = e.code
out('PASS' if c == 403 else 'FAIL', '3.5 POST without CSRF token rejected', f'-> {c}')

# ---------- 3.5 stored XSS: user's own name into the owner's permissions page ----------
PAY = '</script><script>window.KT_XSS=1</script>'
w, _ = logged('a_none')
c, t = w.req('/accounts/profile/', {'action': 'profile', 'first_name': PAY, 'last_name': 'x', 'email': 'a_none@kt.test', 'phone': ''})
wo, _ = logged('a_owner')
c, page = wo.req('/accounts/groups/')
hit = PAY in page
out('FAIL' if hit else 'PASS', '3.5 stored XSS: user with NO permissions sets own name -> owner opens /accounts/groups/',
    f'profile POST -> {c}; raw payload in owner page: {hit}')
c, page = wo.req('/accounts/users/')
out('FAIL' if PAY in page else 'PASS', '3.5 same payload on /accounts/users/', f'{c} raw={PAY in page}')

# ---------- 3.4 isolation: tenant A users on tenant B objects ----------
b = IDS['objs']['b']
probes = [('/customers/api/%d/detail/' % b['cust'], 'customer detail'), ('/items/api/%d/detail/' % b['item0'], 'item detail'),
          ('/suppliers/api/%d/detail/' % b['supp'], 'supplier detail'), ('/customers/api/%d/transactions/' % b['cust'], 'customer transactions')]
# control: the same probe on A's own object must succeed, or the probe proves nothing
a = IDS['objs']['a']
c, t = wo.req('/customers/api/%d/detail/' % a['cust'], follow=False)
out('PASS' if c == 200 and 'عميل a' in __import__('json').loads(t)['data']['name'] else 'FAIL', 'control: owner A opens own customer via the same route', f'{c}')
for path, what in probes:
    c, t = wo.req(path, follow=False)
    leak = 'Customer b two' in t or 'مورد b' in t or 'عميل b' in t
    out('FAIL' if (c == 200 and leak) else 'PASS', f'3.4 tenant A owner opens tenant B {what} {path}', f'{c} leak={leak}')


# ---------- 3.3 brute force: آخر السكربت، لأن الحد يقفل a_cash وkt_root 15 دقيقة فيفسد ما بعده ----------
# brute force: 30 wrong passwords, then the right one
w = web()
w.get(LOGIN)
codes = [w.req(LOGIN, {'username': 'a_cash', 'password': BAD}, follow=False)[0] for _ in range(30)]
w2 = web()
w2.get(LOGIN)
c, _ = w2.req(LOGIN, {'username': 'a_cash', 'password': PW}, follow=False)
locked = c != 302
out('PASS' if locked else 'FAIL', '3.3 login brute force limit (30 wrong then right)',
    f'wrong codes={sorted(set(codes))}; correct password after 30 failures -> {c} {w2.location}')

# same on the JSON login API
w = web()
w.get(LOGIN)
codes = [w.req('/accounts/api/login/', {'username': 'a_cash', 'password': BAD}, follow=False)[0] for _ in range(30)]
out('PASS' if 429 in codes or 403 in codes else 'FAIL', '3.3 login API brute force limit', f'codes={sorted(set(codes))}')

# Django admin login
w = web()
c, t = w.req('/DDQR9KHA/login/', follow=False)
csrf = w.cookie('csrftoken')
codes = [w.req('/DDQR9KHA/login/?next=/DDQR9KHA/', {'username': 'kt_root', 'password': BAD}, follow=False)[0]
         for _ in range(30)]
out('PASS' if 429 in codes or 403 in codes else 'FAIL', '3.3 admin login brute force limit', f'GET={c}; codes={sorted(set(codes))}')

print(json.dumps({'fail': sum(1 for r in res if r[0] == 'FAIL'), 'pass': sum(1 for r in res if r[0] == 'PASS')}))
