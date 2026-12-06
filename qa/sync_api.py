"""Enjaz Comprehensive Test — ims offline sync API (sync/api/*): device key, tenant isolation inside the payload, bad numbers, replay.
Run from /tmp/ims_kt/src after: manage.py create_offline_device --tenant-id <A> (key passed as argv[2])."""
import json, sys, uuid, urllib.error, urllib.request
from decimal import Decimal as D
from kt_common import IDS, summary, verdict
from apps.sales.models import SaleInvoice, CustomerLedger
from apps.stocks.models import Stock, StockQuantity
from apps.accounts.models import User
BASE, KEY = sys.argv[1], sys.argv[2]
A, B, a, b = IDS['A'], IDS['B'], IDS['objs']['a'], IDS['objs']['b']
stock = Stock.objects.filter(tenant_id=A, is_system_default=True).first() or Stock.objects.filter(tenant_id=A).first()
StockQuantity.objects.filter(tenant_id=A, stock=stock, item_id=a['item0']).update(quantity=D('50'))
owner = User.objects.get(username='a_owner')
def call(path, body=None, key=KEY):
    h = {'X-Device-Key': key, 'Content-Type': 'application/json'}
    req = urllib.request.Request(BASE + path, json.dumps(body).encode() if body is not None else None, h)
    try: r = urllib.request.urlopen(req, timeout=60)
    except urllib.error.HTTPError as e: r = e
    t = r.read().decode('utf-8', 'replace')
    try: return r.getcode(), json.loads(t)
    except ValueError: return r.getcode(), {'_raw': t[:200]}
def sale(lines, **kw):
    p = {'stock_id': stock.pk, 'user_id': owner.pk, 'lines': lines, 'payment_method': 'cash', 'customer_id': a['cust']}
    p.update(kw)
    return {'client_uuid': str(uuid.uuid4()), 'type': 'sale_invoice', 'payload': p}
def push(*ops):
    c, j = call('/sync/api/push/', {'operations': list(ops)})
    return c, j.get('results', j)
c, _ = call('/sync/api/bootstrap/', key='WRONG-KEY-00000')
verdict(c == 401, '3.4 sync: wrong device key -> 401', c)
c, j = call('/sync/api/snapshot/')
txt = json.dumps(j, ensure_ascii=False)
verdict(c == 200 and 'Customer b two' not in txt and 'مورد b' not in txt and 'عميل a الأول' in txt,
        '3.4 sync: snapshot has tenant A data and nothing of tenant B', f'{c} size={len(txt)}')
n0 = SaleInvoice.objects.filter(tenant_id=A).count()
op = sale([{'item_id': a['item0'], 'quantity': 2, 'unit_price': '100'}])
c, r = push(op)
verdict(SaleInvoice.objects.filter(tenant_id=A).count() == n0 + 1, 'control: device pushes a normal sale', f'{c} {str(r)[:140]}')
c, r = push(op)
verdict(SaleInvoice.objects.filter(tenant_id=A).count() == n0 + 1, '1.7 sync: the same client_uuid pushed again is not applied twice', f'{c} {str(r)[:120]}')
n0 = SaleInvoice.objects.filter(tenant_id=A).count()
for name, o in (('item of tenant B', sale([{'item_id': b['item0'], 'quantity': 1, 'unit_price': '1'}])),
                ('customer of tenant B', sale([{'item_id': a['item0'], 'quantity': 1, 'unit_price': '1'}], customer_id=b['cust'])),
                ('user of tenant B', sale([{'item_id': a['item0'], 'quantity': 1, 'unit_price': '1'}], user_id=User.objects.get(username='b_owner').pk))):
    c, r = push(o)
    made = SaleInvoice.objects.filter(tenant_id=A).count() != n0
    verdict(not made and SaleInvoice.objects.filter(tenant_id=B, notes__icontains='').count() >= 0, f'3.4 sync: sale with {name} rejected',
            f'{c} {str(r)[:140]} made={made}')
    n0 = SaleInvoice.objects.filter(tenant_id=A).count()
q0 = StockQuantity.objects.get(tenant_id=A, stock=stock, item_id=a['item0']).quantity
c, r = push(sale([{'item_id': a['item0'], 'quantity': -3, 'unit_price': '100'}]))
q1 = StockQuantity.objects.get(tenant_id=A, stock=stock, item_id=a['item0']).quantity
verdict(q1 <= q0, '1.6 sync: sale with quantity -3 does not raise stock', f'{c} {str(r)[:120]} stock {q0}->{q1}')
bal = lambda: sum(x.amount for x in CustomerLedger.objects.filter(customer_id=a['cust']))
b0 = bal()
c, r = call('/sync/api/push/', {'operations': [{'client_uuid': str(uuid.uuid4()), 'type': 'customer_payment',
                                               'payload': {'customer_id': a['cust'], 'amount': '-500', 'method': 'cash'}}]})
verdict(bal() == b0, '1.6 sync: customer payment of -500 rejected', f'{c} {str(r)[:140]} ledger {b0}->{bal()}')
from apps.sync.models import OfflineDevice
OfflineDevice.objects.filter(tenant_id=A).update(is_active=False)
c, _ = call('/sync/api/snapshot/')
verdict(c == 401, '3.4 sync: a deactivated device is refused at once', c)
OfflineDevice.objects.filter(tenant_id=A).update(is_active=True)
summary('sync_api')
