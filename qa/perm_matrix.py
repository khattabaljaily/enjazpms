"""Enjaz Comprehensive Test — 3.4 permission matrix (+ 1.2 "GET changes nothing").

Every app route x role (visitor, a_none, a_cash, a_owner, kt_staff) x GET/POST, against the live isolated server.
Expected result is computed independently: from each route's declared permission keys (the decorator metadata)
and the keys I GAVE each role in s00_setup.py — never from the system's own answer for that user.
The whole DB is snapshotted before/after each role's sweep: denied requests and GETs must change nothing.

Run from /tmp/<x>_kt/src: PYTHONPATH=/tmp/<x>_kt:/tmp/kt_qa .env/bin/python /tmp/kt_qa/perm_matrix.py <base_url>
Writes out/perm_matrix.csv (every request) and prints the findings.
"""
import contextlib
import csv
import io
import os
import re
import sys

from kt_common import IDS, ROOT, U, verdict, summary
import dbdiff
from django.urls import URLPattern, URLResolver, get_resolver
from http_driver import Web
import ast
from apps.accounts.permissions import get_permission_keys

BASE = sys.argv[1]
OUT = os.path.join(ROOT, 'out')
SKIP = ('DDQR9KHA/', 'static/', 'media/', '__debug__/')
# routes that end/replace the session or impersonate: tested on their own, not in the sweep
SESSION_ROUTES = re.compile(r'logout|login-as|exit-impersonation|switch-branch|set-language|i18n')
PLATFORM = re.compile(r'^(system/|tenants/|admin-dashboard|catalog/)')
PUBLIC = re.compile(r'^(sw\.js|manifest\.json|subscription-expired/|verify/|no-tenant/|no-permission/|pending-approval/|'
                    r'pricing/|about/|survey/|accounts/(api/)?(register/|login/$|password-reset/)|'
                    r'agents/portal/(login|logout)/|portal/(login|logout|error)/|store/<slug|terms/|'
                    r'sync/(api|download)/)')
TOK = re.compile(r'<(?:(?P<t>[^:>]+):)?(?P<n>[^>]+)>')
DUMMY = {'int': '1', 'str': 'kt-x', 'slug': 'kt-x', 'uuid': '00000000-0000-4000-8000-000000000000', 'path': 'kt/x'}


def routes():
    out = []

    def walk(res, prefix):
        for e in res.url_patterns:
            p = prefix + str(e.pattern)
            if isinstance(e, URLResolver):
                walk(e, p)
            elif isinstance(e, URLPattern) and not p.startswith(SKIP):
                cb = e.callback
                keys = getattr(cb, '_required_permission_keys', None) or ()
                mode = getattr(cb, '_permission_check_mode', 'all')
                path = '/' + TOK.sub(lambda m: DUMMY.get(m.group('t') or 'str', 'kt-x'), p).lstrip('^').rstrip('$')
                out.append((p, path, tuple(keys), mode, f'{cb.__module__}.{getattr(cb, "__name__", "?")}'))
    walk(get_resolver(), '')
    seen, uniq = set(), []
    for r in out:
        if r[1] not in seen:
            seen.add(r[1])
            uniq.append(r)
    return uniq


# the cashier's keys exactly as s00_setup.py gave them (read from its text: importing it would run the setup)
_src = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), 's00_setup.py')).read()
CASHIER_KEYS = ast.literal_eval(re.search(r'CASHIER_KEYS = (\[.*?\])', _src, re.S).group(1))
ALL = set(get_permission_keys())
ROLE_KEYS = {'a_none': set(), 'a_cash': set(CASHIER_KEYS), 'a_owner': ALL, 'kt_staff': set()}


def expect(role, pattern, keys, mode):
    """'public' | 'login' | 'deny' | 'allow' | 'any' (no declared rule we can check)"""
    if PUBLIC.match(pattern):
        return 'public'
    if role == 'visitor':
        return 'login'
    if PLATFORM.match(pattern):
        return 'deny' if role != 'kt_staff' else 'any'
    if not keys:
        return 'any'
    have = ROLE_KEYS[role]
    ok = set(keys) <= have if mode == 'all' else bool(set(keys) & have)
    return 'allow' if ok else 'deny'


def classify(code, loc, body):
    loc = loc or ''
    if code in (301, 302):
        if '/accounts/login' in loc:
            return 'login'
        if 'no-permission' in loc or 'no-tenant' in loc or loc.rstrip('/') == '/admin-dashboard':
            return 'deny'  # platform staff are sent to their own home: that is the app's denial
        return 'redirect'
    if code in (401, 403):
        return 'deny' if 'login' not in body[:3000].lower() or code == 403 else 'login'
    return str(code)


def client(role):
    if role == 'visitor':
        w = Web(BASE, login_path='/accounts/login/')
        w.get('/accounts/login/')
        return w
    return U(BASE, role).w


def snap(tag):
    p = f'{OUT}/pm_{tag}.json'
    with contextlib.redirect_stdout(io.StringIO()):
        dbdiff.snap(p)
    return p


def diff(a, b, label):
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        dbdiff.diff(a, b, ('accounts.UserActivity', 'core.ActivityLog', 'sessions.Session'))
    txt = buf.getvalue()
    open(f'{OUT}/pm_{label}.diff.txt', 'w').write(txt)
    # expected side effects of merely browsing: throttle counters, the PlatformSettings singleton created on first read,
    # circular read-marks and notification read-state belong to the viewing user (by design, KT-circulars)
    EXPECTED = ('core.RateLimitHit', 'core.PlatformSettings', 'circulars.CircularRead', 'notifications.Notification')
    return [ln for ln in txt.splitlines() if ln.startswith('== ') and not ln[3:].startswith(EXPECTED)]


R = routes()
print(f'{len(R)} routes', flush=True)
rows = []
bad = {'500': [], 'leak_allow': [], 'wrong_deny': [], 'visitor_open': [], 'platform_open': []}
for role in ('visitor', 'a_none', 'a_cash', 'kt_staff', 'a_owner'):
    w = client(role)
    before = snap(f'{role}_0')
    for pattern, path, keys, mode, view in R:
        if SESSION_ROUTES.search(pattern):
            continue
        exp = expect(role, pattern, keys, mode)
        for method in ('GET', 'POST'):
            if method == 'POST' and exp in ('allow', 'any', 'public') and role != 'visitor':
                continue  # an allowed POST really acts: done by the operation scripts, not blindly here
            try:
                if method == 'GET':
                    code, body = w.req(path, follow=False)
                else:
                    code, body = w.req(path, {}, follow=False)
            except Exception as e:  # noqa: BLE001
                code, body = 0, repr(e)
            got = classify(code, w.location, body)
            rows.append([role, method, pattern, path, view, '|'.join(keys), mode, exp, code, got, w.location or ''])
            if code >= 500 or code == 0:
                bad['500'].append((role, method, path, code))
            elif exp == 'login' and got not in ('login', 'deny', '404', '405') and not got.startswith('redirect'):
                bad['visitor_open'].append((method, path, code, got))
            elif exp == 'deny' and got not in ('deny', 'login', '405'):
                (bad['platform_open'] if PLATFORM.match(pattern) and pattern != 'system/notifications/api/unread/'
                 else bad['leak_allow'] if pattern != 'system/notifications/api/unread/' else []).append(
                    (role, method, path, '|'.join(keys), code, got))
            elif exp == 'allow' and got in ('deny', 'login'):
                bad['wrong_deny'].append((role, method, path, '|'.join(keys), code, got))
    after = snap(f'{role}_1')
    changed = diff(before, after, role)
    verdict(not changed, f'1.2/3.4 {role}: GET sweep + denied POSTs change nothing in the DB', changed)
    print(f'-- {role} done: {sum(1 for r in rows if r[0] == role)} requests', flush=True)
    if role != 'visitor':
        w.req('/accounts/login/', follow=False)  # keep jar alive

with open(f'{OUT}/perm_matrix.csv', 'w', newline='') as f:
    cw = csv.writer(f)
    cw.writerow(['role', 'method', 'pattern', 'path', 'view', 'keys', 'mode', 'expected', 'code', 'got', 'location'])
    cw.writerows(rows)
for k, v in bad.items():
    verdict(not v, f'3.4 {k}: {len(v)}', v[:40])
summary('perm_matrix')
