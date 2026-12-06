"""Enjaz Comprehensive Test — 3.4 level 2: tenant B's owner on tenant A's REAL objects, every <int:> route, GET and POST.
Control: A's owner on the same route/object. A leak = B gets 200 with A's data, or B's POST changes A's row.
Run after s01_objects.py: PYTHONPATH=/tmp/<x>_kt:/tmp/kt_qa .env/bin/python /tmp/kt_qa/cross_tenant.py <base_url>
"""
import csv
import json
import os
import re
import sys

from kt_common import IDS, ROOT, U, summary, verdict
from django.forms.models import model_to_dict
from route_models import resolve_all

BASE = sys.argv[1]
OBJ = json.load(open(os.path.join(ROOT, 'out', 'objects.json')))
SESSION = re.compile(r'logout|login-as|exit-impersonation|^system/|^tenants/|^catalog/|^admin-dashboard')
TOK = re.compile(r'<int:(\w+)>')
a, b = U(BASE, 'a_owner'), U(BASE, 'b_owner')
rows, leaks, changed, tested, skipped = [], [], [], 0, []


def row_of(m, pk):
    o = m.objects.filter(pk=pk).first()
    return json.dumps(model_to_dict(o), default=str, sort_keys=True) if o else None


def marker(m, pk):
    o = m.objects.get(pk=pk)
    for f in ('invoice_number', 'number', 'name', 'title', 'code', 'reference_number'):
        v = getattr(o, f, None)
        if isinstance(v, str) and len(v) >= 4:
            return v
    return None


for pattern, cb, m in resolve_all():
    if SESSION.search(pattern):
        continue
    if m is None or m._meta.label not in OBJ or 'A' not in OBJ[m._meta.label]:
        skipped.append((pattern, m._meta.label if m else '?'))
        continue
    pkA = OBJ[m._meta.label]['A']
    names = TOK.findall(pattern)
    path = '/' + pattern
    for i, n in enumerate(names):
        path = path.replace(f'<int:{n}>', str(pkA if i == 0 else 1), 1)
    path = re.sub(r'<[^>]+>', 'kt-x', path)
    mk = marker(m, pkA)
    tested += 1
    ca, ta = a.w.req(path, follow=False)
    cb_, tb = b.w.req(path, follow=False)
    leak = cb_ == 200 and ((mk and mk in tb) or (ca == 200 and ta == tb and len(ta) > 200))
    rows.append([pattern, m._meta.label, pkA, 'GET', ca, cb_, mk or '', leak])
    if leak:
        leaks.append(('GET', path, ca, cb_, mk))
    before = row_of(m, pkA)
    cpost, tpost = b.w.req(path, {}, follow=False)
    after = row_of(m, pkA)
    rows.append([pattern, m._meta.label, pkA, 'POST', '', cpost, mk or '', before != after])
    if before != after:
        changed.append(('POST', path, cpost))
    if cpost == 200 and mk and mk in tpost:
        leaks.append(('POST', path, '', cpost, mk))

with open(os.path.join(ROOT, 'out', 'cross_tenant.csv'), 'w', newline='') as f:
    w = csv.writer(f)
    w.writerow(['pattern', 'model', 'pkA', 'method', 'ownerA_code', 'ownerB_code', 'marker', 'leak_or_changed'])
    w.writerows(rows)
print(f'routes tested on real objects: {tested} · skipped (no model/object): {len(skipped)}')
verdict(not leaks, f'3.4 owner B never sees owner A objects ({tested} routes)', leaks)
verdict(not changed, f'3.4 owner B POST never changes owner A objects ({tested} routes)', changed)
json.dump(skipped, open(os.path.join(ROOT, 'out', 'cross_tenant_skipped.json'), 'w'), indent=1)
summary('cross_tenant')
