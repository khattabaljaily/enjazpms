"""Enjaz Comprehensive Test — pillar 2: build the two ui_sweep.py configs (breadth + depth) from the permission matrix results.
Pages = every GET route that returned 200 for its role in perm_matrix.csv (HTML only), detail pages filled with tenant A's
real objects (objects.json), plus the public pages. Sessions are real logins.
Run like the other scripts: ... build_sweep.py <base_url>   -> out/sweep_breadth.json, out/sweep_depth.json"""
import csv
import json
import os
import re
import sys

from kt_common import ROOT, U
from http_driver import Web
from route_models import resolve_all

BASE = sys.argv[1]
OUT = os.path.join(ROOT, 'out')
NOT_HTML = re.compile(r'(^|/)(api|export|download|print|pdf|sw\.js|manifest\.json|verify|backup)(/|$)|\.json|csv|xlsx|logout|login-as')
rows = list(csv.DictReader(open(os.path.join(OUT, 'perm_matrix.csv'))))
OBJ = json.load(open(os.path.join(OUT, 'objects.json')))


def pages_for(role, need_code='200'):
    out, seen = [], set()
    for r in rows:
        if r['role'] == role and r['method'] == 'GET' and r['code'] == need_code and '<' not in r['pattern'] \
                and not NOT_HTML.search(r['pattern']) and r['path'] not in seen:
            seen.add(r['path'])
            out.append([r['pattern'].strip('/').replace('/', '-') or 'home', r['path']])
    return out


# detail pages with tenant A's real objects (the matrix used dummy ids)
detail = []
for pattern, cb, m in resolve_all():
    if m is None or m._meta.label not in OBJ or NOT_HTML.search(pattern) or pattern.count('<') != 1 or pattern.startswith('system/'):
        continue
    path = '/' + re.sub(r'<int:\w+>', str(OBJ[m._meta.label]['A']), pattern)
    detail.append([pattern.strip('/').replace('/', '-').replace('<int:', '').replace('>', ''), path])

owner = pages_for('a_owner') + detail
cashier = pages_for('a_cash')
anon = [[p.strip('/').replace('/', '-') or 'home', p] for p in ('/accounts/login/', '/accounts/password-reset/', '/accounts/register/step1/',
                                                              '/pricing/', '/about/', '/no-permission/', '/kt-missing-page-404/')]
staff = [['admin-dashboard', '/admin-dashboard/']]


def sess(user):
    return {'sessionid': U(BASE, user).w.cookie('sessionid')}


sessions = {'owner': sess('a_owner'), 'cashier': sess('a_cash'), 'root': sess('kt_root'), 'anon': {}}
root_pages = [[p.strip('/').replace('/', '-'), p] for p in ('/admin-dashboard/', '/system/users/', '/system/backup/', '/tenants/')]
common = {'base': BASE, 'expect_status': {'kt-missing-page-404': 404}, 'ignore_console': ['favicon'], 'settle_ms': 700,
          'allow_text': ['KT', 'kt', 'Amoxicillin', 'Customer', 'Pharmacy Beta', 'SDG', 'PDF', 'Excel', 'CSV', 'POS', 'SKU', 'ENJAZ']}
breadth = dict(common, engines=['chromium', 'webkit', 'firefox'], screens=['desktop', 'mobile'],
               variants=[{'name': 'ar-dark', 'lang': 'ar', 'local_storage': {'theme': 'dark'}}],
               sessions=sessions, pages={'owner': owner, 'cashier': cashier, 'anon': anon, 'root': root_pages})
CORE = ['/', '/sales/', '/sales/create/', '/sales/pos/', '/customers/', '/items/', '/stocks/', '/purchases/', '/purchases/create/',
        '/treasury/', '/expenses/', '/employees/', '/reports/sales/summary/', '/reports/sales/customer-balances/', '/analytics/',
        '/accounts/users/', '/accounts/groups/', '/accounts/profile/', '/notifications/', '/customers/payments/', '/suppliers/',
        '/settings/']
core = [p for p in owner if p[1] in CORE] + [p for p in detail if p[0].startswith(('sales-pk', 'customers-api'))][:3]
depth = dict(common, engines=['chromium', 'webkit', 'firefox'], screens=['desktop', 'laptop', 'tablet-land', 'tablet', 'mobile', 'mobile-small'],
             variants=[{'name': 'ar-dark', 'lang': 'ar', 'local_storage': {'theme': 'dark'}},
                       {'name': 'ar-light', 'lang': 'ar', 'local_storage': {'theme': 'light'}}],
             sessions=sessions, pages={'owner': core, 'cashier': [p for p in cashier if p[1] in CORE], 'anon': anon[:3]})
json.dump(breadth, open(os.path.join(OUT, 'sweep_breadth.json'), 'w'), ensure_ascii=False, indent=1)
json.dump(depth, open(os.path.join(OUT, 'sweep_depth.json'), 'w'), ensure_ascii=False, indent=1)
nb = sum(len(v) for v in breadth['pages'].values())
nd = sum(len(v) for v in depth['pages'].values())
print(f'breadth: {nb} pages (owner {len(owner)} incl. {len(detail)} detail, cashier {len(cashier)}) x 3 engines x 2 screens = {nb * 6} shots')
print(f'depth: {nd} pages x 3 engines x 6 screens x 2 themes = {nd * 36} shots')
