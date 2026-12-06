"""Enjaz Comprehensive Test — 1.6 bad numbers in sale invoice lines and POS checkout (request sent directly, bypassing the browser).

Run from /tmp/<x>_kt/src: PYTHONPATH=/tmp/<x>_kt:/tmp/kt_qa .env/bin/python /tmp/kt_qa/fuzz_invoice.py <base_url>
A bad value must be refused (4xx with a clear Arabic message) and leave stock, treasury and invoices unchanged.
"""
import sys
from decimal import Decimal as D

from kt_common import IDS, U, summary, verdict
from apps.sales.models import SaleInvoice
from apps.stocks.models import Stock, StockQuantity
from apps.treasury.models import Treasury

BASE = sys.argv[1]
A, o = IDS['A'], IDS['objs']['a']
stock = Stock.objects.filter(tenant_id=A, is_system_default=True).first() or Stock.objects.filter(tenant_id=A).first()
tre = Treasury.objects.filter(tenant_id=A, is_system_default=True).first()
for k in ('item0', 'item1', 'item2'):
    StockQuantity.objects.filter(tenant_id=A, stock=stock, item_id=o[k]).update(quantity=D('50'), opening_quantity=D('50'))


def state():
    q = tuple(StockQuantity.objects.get(tenant_id=A, stock=stock, item_id=o[k]).quantity for k in ('item0', 'item1', 'item2'))
    return q, Treasury.objects.get(pk=tre.pk).current_balance, SaleInvoice.objects.filter(tenant_id=A).exclude(
        status='cancelled').count()


owner = U(BASE, 'a_owner')
cashier = U(BASE, 'a_cash')
# The owner holds the free-discount power (owner's decision): a discount above 100% / above the total is clamped to a
# zero-value invoice, never a negative one. A cashier must be refused. A tiny quantity (0.0001) is legitimate for both.
FREE_OK = ('discount', 'quantity 0.0001')


def acceptable(who, name, created, inv):
    if not created:
        return None
    if inv is None or inv.grand_total < 0:
        return False
    return 'quantity 0.0001' in name or (who == 'owner' and 'discount' in name)


def line(**kw):
    d = {'item_id': o['item0'], 'quantity': 1, 'unit_price': '100'}
    d.update(kw)
    return d


CASES = [
    ('quantity -3', [line(quantity=-3)], {}),
    ('quantity 0', [line(quantity=0)], {}),
    ('quantity 0.0001', [line(quantity='0.0001')], {}),
    ('quantity 1e9 (more than stock)', [line(quantity='1000000000')], {}),
    ('unit_price -100', [line(unit_price='-100')], {}),
    ('discount_percent 150', [line(discount_percent='150')], {}),
    ('discount_percent -50', [line(discount_percent='-50')], {}),
    ('tax_rate -10', [line(tax_rate='-10')], {}),
    ('tax_rate 1000', [line(tax_rate='1000')], {}),
    ('invoice discount 500 on total 100', [line()], {'invoice_discount_type': 'fixed', 'invoice_discount_value': '500'}),
    ('invoice discount -500', [line()], {'invoice_discount_type': 'fixed', 'invoice_discount_value': '-500'}),
    ('invoice discount 150%', [line()], {'invoice_discount_type': 'percent', 'invoice_discount_value': '150'}),
    ('item of tenant B', [line(item_id=IDS['objs']['b']['item0'])], {}),
    ('quantity NaN', [line(quantity='NaN')], {}),
    ('unit_price Infinity', [line(unit_price='Infinity')], {}),
]

for who, actor in (('cashier', cashier), ('owner', owner)):
  for name, lines, hdr in CASES:
    before = state()
    h = {'customer_id': o['cust'], 'stock_id': stock.pk, 'payment_method': 'cash', 'invoice_date': '2026-12-05'}
    h.update(hdr)
    c, j = actor.js('/sales/create/', {'action': 'confirm', 'header': h, 'lines': lines})
    after = state()
    inv = SaleInvoice.objects.filter(tenant_id=A).order_by('-pk').first()
    created = after[2] != before[2]
    verdict((c in (400, 403, 404) and not created and after == before) or acceptable(who, name, created, inv),
          f'1.6 {who} invoice {name}: refused, no change (owner: free discount clamps to >= 0)',
            f'{c} {str(j.get("message", j.get("_raw", "")))[:110]} | created={created} '
            + (f'last=({inv.invoice_number},{inv.status},total={inv.grand_total}) ' if created else '')
            + f'stock {before[0]}->{after[0]} treasury {before[1]}->{after[1]}')
    if created and inv.status != 'cancelled':
        owner.js(f'/sales/{inv.pk}/cancel/', {'reason': 'kt cleanup'})

# POS: negative cash, cash less than total, negative lines
POS = [
    ('cash_amount -100', [line()], {'payment_method': 'cash', 'cash_amount': '-100'}),
    ('mixed cash -50 bank 150', [line()], {'payment_method': 'mixed', 'cash_amount': '-50', 'bank_amount': '150'}),
    ('discount_value 500 > total', [line()], {'payment_method': 'cash', 'discount_type': 'fixed', 'discount_value': '500'}),
    ('quantity -2', [line(quantity=-2)], {'payment_method': 'cash'}),
]
for who, actor in (('cashier', cashier), ('owner', owner)):
 for name, lines, extra in POS:
     before = state()
     body = {'stock_id': stock.pk, 'lines': lines}
     body.update(extra)
     c, j = actor.js('/sales/pos/api/checkout/', body)
     after = state()
     created = after[2] != before[2]
     verdict((c in (400, 403, 404) and not created and after == before) or (created and who == 'owner' and 'discount' in name),
            f'1.6 {who} POS {name}: refused, no change (owner: free discount)',
             f'{c} {str(j.get("message", j.get("_raw", "")))[:110]} | created={created} '
             f'stock {before[0]}->{after[0]} treasury {before[1]}->{after[1]}')
     if created:
         inv = SaleInvoice.objects.filter(tenant_id=A).order_by('-pk').first()
         print('   POS invoice', inv.invoice_number, inv.status, 'total', inv.grand_total, 'paid', inv.paid_amount)
         owner.js(f'/sales/{inv.pk}/cancel/', {'reason': 'kt cleanup'})

summary('fuzz_invoice')
