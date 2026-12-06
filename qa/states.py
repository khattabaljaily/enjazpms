"""Enjaz Comprehensive Test — 1.5 state machine: every action on a document in every status, sent directly (bypassing hidden buttons).
The expected table is written here BEFORE running (from the statuses' meaning; anything the owner may decide otherwise is
marked 'policy'). A forbidden action must be refused AND leave the document, stock, treasury and ledgers unchanged.
Run like ops.py (changes test data; not during a UI sweep)."""
import contextlib
import io
import json
import sys
from decimal import Decimal as D

from kt_common import IDS, U, summary, verdict
from django.db.models import Sum
from apps.sales.models import CustomerLedger, SaleInvoice
from apps.stocks.models import Stock, StockQuantity
from apps.treasury.models import Treasury

BASE = sys.argv[1]
A, o = IDS['A'], IDS['objs']['a']
stock = Stock.objects.filter(tenant_id=A, is_system_default=True).first() or Stock.objects.filter(tenant_id=A).first()
tre = Treasury.objects.filter(tenant_id=A, is_system_default=True).first()
StockQuantity.objects.filter(tenant_id=A, stock=stock, item_id=o['item0']).update(quantity=D('200'))
own = U(BASE, 'a_owner')


def world():
    return (StockQuantity.objects.get(tenant_id=A, stock=stock, item_id=o['item0']).quantity,
            Treasury.objects.get(pk=tre.pk).current_balance,
            CustomerLedger.objects.filter(customer_id=o['cust']).aggregate(x=Sum('amount'))['x'])


def new_invoice(status, pm='credit'):
    """a sale invoice of 2 x 100 brought to `status` through the real actions"""
    body = {'action': 'save_draft' if status == 'draft' else 'confirm',
            'header': {'customer_id': o['cust'], 'stock_id': stock.pk, 'payment_method': pm, 'invoice_date': '2026-12-05'},
            'lines': [{'item_id': o['item0'], 'quantity': 2, 'unit_price': '100'}]}
    own.js('/sales/create/', body)
    inv = SaleInvoice.objects.filter(tenant_id=A).order_by('-pk').first()
    if status == 'cancelled':
        own.js(f'/sales/{inv.pk}/cancel/', {'reason': 'kt'})
    if status == 'returned':
        ln = inv.lines.first()
        own.js(f'/sales/{inv.pk}/return/', {'action': 'confirm', 'header': {'refund_method': 'balance'},
                                            'lines': [{'invoice_line_id': ln.pk, 'returned_quantity': '2'}]})
    inv.refresh_from_db()
    return inv


ACTIONS = {
    'confirm': lambda i: own.js(f'/sales/{i.pk}/confirm/', {}),
    'cancel': lambda i: own.js(f'/sales/{i.pk}/cancel/', {'reason': 'kt'}),
    'pay 50': lambda i: own.js(f'/sales/{i.pk}/pay/', {'amount': '50', 'method': 'cash'}),
    'edit qty 3': lambda i: own.js(f'/sales/{i.pk}/edit/', {'action': 'confirm', 'header': {'customer_id': o['cust'], 'stock_id': stock.pk,
                                   'payment_method': 'credit', 'invoice_date': '2026-12-05'},
                                   'lines': [{'item_id': o['item0'], 'quantity': 3, 'unit_price': '100'}]}),
    'delete draft': lambda i: own.js(f'/sales/{i.pk}/delete-draft/', {}),
    'return 1': lambda i: own.js(f'/sales/{i.pk}/return/', {'action': 'confirm', 'header': {'refund_method': 'balance'},
                                 'lines': [{'invoice_line_id': i.lines.first().pk, 'returned_quantity': '1'}]}),
}
# expected: True = allowed, False = must be refused with no effect ('policy' = owner decides; recorded, not judged)
EXPECT = {
    'draft':     {'confirm': True, 'cancel': 'policy', 'pay 50': False, 'edit qty 3': True, 'delete draft': True, 'return 1': False},
    'confirmed': {'confirm': False, 'cancel': True, 'pay 50': True, 'edit qty 3': True, 'delete draft': False, 'return 1': True},
    'cancelled': {'confirm': False, 'cancel': False, 'pay 50': False, 'edit qty 3': False, 'delete draft': False, 'return 1': False},
    'returned':  {'confirm': False, 'cancel': 'policy', 'pay 50': False, 'edit qty 3': False, 'delete draft': False, 'return 1': False},
}
table = []
for status, row in EXPECT.items():
    for action, allowed in row.items():
        inv = new_invoice(status)
        if inv.status != status:
            verdict(False, f'setup: invoice brought to {status}', inv.status)
            continue
        w0 = world()
        c, j = ACTIONS[action](inv)
        ok = c == 200 and j.get('success', '_raw' not in j)
        still = SaleInvoice.objects.filter(pk=inv.pk).first()
        w1 = world()
        table.append([status, action, allowed, c, still.status if still else 'deleted'])
        msg = f'{c} {str(j.get("message", j.get("_raw", "")))[:80]} | status {status}->{still.status if still else "deleted"} | world {w0}->{w1}'
        if allowed is False:
            verdict(not ok and w0 == w1 and (still and still.status == status), f'1.5 {status} + {action}: refused, nothing changes', msg)
        elif allowed is True:
            verdict(ok, f'1.5 {status} + {action}: allowed', msg)
        else:
            print(f'POLICY {status} + {action}: {msg}')
json.dump(table, open('/dev/null', 'w'))
summary('states')
