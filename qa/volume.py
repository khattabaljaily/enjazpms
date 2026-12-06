"""Enjaz Comprehensive Test — 1.11 volume: tenant C with a year of activity built through the system's own services
(200 items, 300 customers, 3000 confirmed sale invoices over 365 days, cash/credit, plus customer payments), then every main
page is timed (RUN ALONE: MySQL 'Questions' is server-wide, so any other test or script running at the same time inflates the counts) and its SQL queries counted (MySQL 'Questions' around the single request; the test DB has no other traffic).

  build:   PYTHONPATH=/tmp/<x>_kt:/tmp/kt_qa .env/bin/python /tmp/kt_qa/volume.py build
  measure: PYTHONPATH=/tmp/<x>_kt:/tmp/kt_qa .env/bin/python /tmp/kt_qa/volume.py measure <base_url>
"""
import datetime
import json
import os
import random
import sys
import time
from decimal import Decimal as D

from kt_common import PW, ROOT, U, summary, verdict
from django.conf import settings
from django.db import connection, transaction
from django.utils import timezone

MODE = sys.argv[1]
OUT = os.path.join(ROOT, 'out', 'volume.json')

if MODE == 'build':
    from apps.accounts.models import PermissionGroup, User
    from apps.core.models import BusinessType, Tenant
    from apps.core.test_utils import make_customer, make_item
    from apps.sales.services import build_invoice_from_post, confirm_sale_invoice, record_customer_payment
    from apps.stocks.models import Stock, StockQuantity
    random.seed(20261205)
    bt = BusinessType.objects.get(slug='kt-pharmacy')
    lim = Tenant.PLAN_LIMITS['pro']
    T = Tenant.objects.create(name='صيدلية ثقيلة C', business_type=bt, subscription_plan='pro', version_type='single_store',
                              max_stocks=lim['max_stocks'], max_branches=lim['max_branches'], currency='SDG', hard_currency_mode=False,
                              timezone=settings.TIME_ZONE, terms_version=settings.TERMS_VERSION, terms_accepted_at=timezone.now())
    owner = User.objects.create_user(username='c_owner', password=PW, tenant=T, is_tenant_admin=True, email='c_owner@kt.test')
    PermissionGroup.create_owner_group(T).users.add(owner)
    stock = Stock.objects.filter(tenant=T, is_system_default=True).first() or Stock.objects.filter(tenant=T).first()
    items = [make_item(T, name=f'صنف {i} {random.choice(["أقراص", "شراب", "حقن", "مرهم"])}', cost_price=str(random.randint(5, 400)),
                       selling_price=str(random.randint(450, 900))) for i in range(200)]
    StockQuantity.objects.filter(tenant=T, stock=stock).update(quantity=D('100000'), opening_quantity=D('100000'))
    custs = [make_customer(T, name=f'عميل رقم {i}', credit_limit='10000000') for i in range(300)]
    start = datetime.date(2026, 1, 1)
    t0 = time.time()
    for k in range(3000):
        day = start + datetime.timedelta(days=random.randint(0, 337))
        pm = random.choice(['cash', 'cash', 'credit'])
        lines = [{'item_id': it.pk, 'quantity': D(random.randint(1, 5)), 'unit_price': it.selling_price, 'discount_percent': D(0),
                  'tax_rate': D(0)} for it in random.sample(items, random.randint(1, 4))]
        with transaction.atomic():
            inv = build_invoice_from_post(T, stock, {'customer_id': random.choice(custs).pk, 'payment_method': pm,
                                                     'invoice_date': day.isoformat(), 'invoice_discount_type': 'fixed',
                                                     'invoice_discount_value': D(0)}, lines, owner)
            confirm_sale_invoice(inv, owner)
            if pm == 'credit' and random.random() < 0.6:
                record_customer_payment(inv, (inv.grand_total / 2).quantize(D('0.01')), 'cash', day.isoformat(), '', '', owner)
        if k % 500 == 0:
            print(k, round(time.time() - t0), 's', flush=True)
    print('built tenant', T.pk, 'in', round(time.time() - t0), 's')
    sys.exit(0)

BASE = sys.argv[2]
PAGES = ['/', '/sales/', '/sales/api/?page=1', '/customers/', '/customers/api/table/', '/items/', '/items/api/table/',
         '/reports/sales/summary/', '/reports/sales/by-customer/', '/reports/sales/customer-balances/', '/reports/sales/by-item/',
         '/reports/sales/profit-margin/', '/treasury/', '/analytics/', '/stocks/', '/notifications/', '/customers/payments/',
         '/reports/accounting/income-statement/', '/reports/sales/customer-balances/export/', '/customers/api/export/']


def questions():
    with connection.cursor() as c:
        c.execute("SHOW GLOBAL STATUS LIKE 'Questions'")
        return int(c.fetchone()[1])


u = U(BASE, 'c_owner')
res = []
for p in PAGES:
    u.w.req(p, follow=False)  # warm
    q0, t0 = questions(), time.time()
    code, body = u.w.req(p, follow=False)
    dt, nq = time.time() - t0, questions() - q0 - 1
    res.append({'page': p, 'code': code, 'seconds': round(dt, 2), 'queries': nq, 'kb': len(body) // 1024})
    print(f'{code} {dt:6.2f}s {nq:6d} q {len(body)//1024:6d} KB  {p}', flush=True)
json.dump(res, open(OUT, 'w'), indent=1)
for r in res:
    verdict(r['code'] == 200 and r['seconds'] <= 3, f"1.11 {r['page']} under 3 s with a year of data", f"{r['code']} {r['seconds']} s")
    verdict(r['queries'] <= 150, f"1.11 {r['page']} no N+1 (<=150 queries)", f"{r['queries']} queries")
summary('volume')
