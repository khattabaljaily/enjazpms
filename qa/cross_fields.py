"""Enjaz Comprehensive Test — 3.4: tenant B ids inside the FIELDS that tenant A's owner submits. Must be refused with no change.

Run from /tmp/<x>_kt/src: PYTHONPATH=/tmp/<x>_kt:/tmp/kt_qa .env/bin/python /tmp/kt_qa/cross_fields.py <base_url>
"""
import sys
from decimal import Decimal as D

from kt_common import IDS, U, summary, verdict
from apps.customers.models import Customer
from apps.sales.models import CustomerLedger, SaleInvoice
from apps.stocks.models import Stock, StockQuantity
from apps.treasury.models import Treasury

BASE = sys.argv[1]
A, B = IDS['A'], IDS['B']
a, b = IDS['objs']['a'], IDS['objs']['b']
sA = Stock.objects.filter(tenant_id=A).first()
sB = Stock.objects.filter(tenant_id=B).first()
tB = Treasury.objects.filter(tenant_id=B).first()
for k in ('item0',):
    StockQuantity.objects.filter(tenant_id=A, stock=sA, item_id=a[k]).update(quantity=D('50'))
    StockQuantity.objects.filter(tenant_id=B, stock=sB, item_id=b[k]).update(quantity=D('50'))


def fingerprint():
    return (SaleInvoice.objects.filter(tenant_id=B).count(), CustomerLedger.objects.filter(customer__tenant_id=B).count(),
            tuple(StockQuantity.objects.filter(tenant_id=B).values_list('quantity', flat=True).order_by('pk')),
            tuple(Treasury.objects.filter(tenant_id=B).values_list('current_balance', flat=True).order_by('pk')),
            SaleInvoice.objects.filter(tenant_id=A).count())


ow = U(BASE, 'a_owner')
line = {'item_id': a['item0'], 'quantity': 1, 'unit_price': '100'}
CASES = [
    ('invoice with customer of B', '/sales/create/', {'action': 'confirm', 'lines': [line], 'header': {
        'customer_id': b['cust'], 'stock_id': sA.pk, 'payment_method': 'credit', 'invoice_date': '2026-12-05'}}),
    ('invoice with stock of B', '/sales/create/', {'action': 'confirm', 'lines': [line], 'header': {
        'customer_id': a['cust'], 'stock_id': sB.pk, 'payment_method': 'cash', 'invoice_date': '2026-12-05'}}),
    ('customer payment to customer of B', '/customers/payments/create/', {
        'customer_id': b['cust'], 'amount': '10', 'method': 'cash'}),
    ('customer payment into treasury of B', '/customers/payments/create/', {
        'customer_id': a['cust'], 'amount': '10', 'method': 'cash', 'treasury_id': tB.pk if tB else 0}),
    ('POS with customer of B', '/sales/pos/api/checkout/', {
        'stock_id': sA.pk, 'lines': [line], 'payment_method': 'credit', 'customer_id': b['cust']}),
]
for name, path, body in CASES:
    before = fingerprint()
    c, j = ow.js(path, body)
    after = fingerprint()
    touchedB = before[:4] != after[:4]
    madeA = after[4] != before[4]
    verdict(not touchedB and not madeA and c in (400, 403, 404), f'3.4 {name}: refused, nothing changes',
            f'{c} {str(j.get("message", j.get("_raw", "")))[:120]} | B changed={touchedB} A invoice made={madeA}')
    if madeA:
        inv = SaleInvoice.objects.filter(tenant_id=A).order_by('-pk').first()
        print('   created', inv.invoice_number, inv.status, 'customer tenant:', inv.customer and inv.customer.tenant_id,
              'stock tenant:', inv.stock.tenant_id)
before = fingerprint()
c, j = ow.js('/customers/payments/create/', {'customer_id': a['cust'], 'amount': '10', 'method': 'cash',
                                                       'treasury_id': Treasury.objects.filter(tenant_id=A, is_system_default=True).first().pk})
verdict(c == 200 and j.get('success'), 'control: customer payment with own customer succeeds on the same route',
        f'{c} {str(j.get("message", ""))[:80]}')
summary('cross_fields')
