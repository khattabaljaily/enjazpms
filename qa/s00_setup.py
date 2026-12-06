"""Enjaz Comprehensive Test — phase 0: two tenants and every role on the isolated DB (kt_pms / kt_ims).

Run:  cd /tmp/<pms|ims>_kt/src && PYTHONPATH=/tmp/<x>_kt:/tmp/kt_qa .env/bin/python /tmp/kt_qa/s00_setup.py
Fake passwords only. Writes /tmp/<x>_kt/out/ids.json for the other scripts.
"""
import json
import os
import sys
from decimal import Decimal

sys.path.insert(0, os.getcwd())
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'kt_settings')
import django  # noqa: E402

django.setup()
from django.conf import settings  # noqa: E402
from django.db import transaction  # noqa: E402
from django.utils import timezone  # noqa: E402

from apps.accounts.models import PermissionGroup, User  # noqa: E402
from apps.core.models import BusinessType, Tenant  # noqa: E402
from apps.core.test_utils import make_customer, make_item, make_supplier  # noqa: E402

PW = 'Kt-Test-2026!x'
OUT = os.path.join(os.path.dirname(os.getcwd()), 'out', 'ids.json')
CASHIER_KEYS = ['view_dashboard', 'add_sales', 'view_sales', 'view_customers', 'add_customers',
                'view_customer_payments', 'add_customer_payments', 'view_items']


def tenant(name, slug):
    bt, _ = BusinessType.objects.get_or_create(slug='kt-pharmacy', defaults={'name': 'kt', 'name_ar': 'صيدلية'})
    lim = Tenant.PLAN_LIMITS['pro']
    t = Tenant.objects.create(
        name=name, business_type=bt, subscription_plan='pro', version_type='single_store',
        max_stocks=lim['max_stocks'], max_branches=lim['max_branches'], currency='SDG',
        hard_currency_mode=False, timezone=settings.TIME_ZONE,
        terms_version=settings.TERMS_VERSION, terms_accepted_at=timezone.now(),
    )
    return t


def user(username, t, **kw):
    u = User.objects.create_user(username=username, password=PW, tenant=t, email=f'{username}@kt.test',
                                 first_name=username, **kw)
    return u


with transaction.atomic():
    if User.objects.filter(username='a_owner').exists():
        sys.exit('already set up')
    A = tenant('صيدلية ألف للاختبار', 'a')
    B = tenant('Pharmacy Beta KT', 'b')
    ids = {'A': A.pk, 'B': B.pk, 'users': {}, 'objs': {}}
    for t, p in ((A, 'a'), (B, 'b')):
        owner = user(f'{p}_owner', t, is_tenant_admin=True)
        PermissionGroup.create_owner_group(t).users.add(owner) if hasattr(PermissionGroup, 'create_owner_group') else None
        cash = user(f'{p}_cash', t)
        g = PermissionGroup.objects.create(tenant=t, name='كاشير')
        g.set_permission_keys(CASHIER_KEYS)
        g.save()
        g.users.add(cash)
        none = user(f'{p}_none', t)
        PermissionGroup.objects.create(tenant=t, name='بلا صلاحيات').users.add(none)
        off = user(f'{p}_off', t, is_active=False)
        for u in (owner, cash, none, off):
            ids['users'][u.username] = u.pk
        objs = {}
        for i, (nm, cost, sell) in enumerate([('باراسيتامول 500', '40', '100'), ('Amoxicillin 250', '120', '200'),
                                               ('شراب كحة', '75.5', '130.25')]):
            objs[f'item{i}'] = make_item(t, name=nm, cost_price=cost, selling_price=sell).pk
        objs['cust'] = make_customer(t, name=f'عميل {p} الأول', credit_limit='100000', phone='0912345678').pk
        objs['cust2'] = make_customer(t, name=f'Customer {p} two', credit_limit='0').pk
        objs['supp'] = make_supplier(t, name=f'مورد {p}', credit_limit='0').pk
        ids['objs'][p] = objs
    root = User.objects.create_superuser(username='kt_root', password=PW, email='root@kt.test')
    staff = User.objects.create_user(username='kt_staff', password=PW, email='staff@kt.test', is_platform_staff=True)
    ids['users'].update(kt_root=root.pk, kt_staff=staff.pk)

json.dump(ids, open(OUT, 'w'), ensure_ascii=False, indent=1)
print(json.dumps(ids, ensure_ascii=False))
