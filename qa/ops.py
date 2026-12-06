"""Enjaz Comprehensive Test — pillar 1: the purchase/return/payment/expense/transfer cycle under dbdiff with numbers computed beforehand,
plus bad numbers on each money/stock field, plus the reconciliation equations after every step (1.3).

Run from /tmp/<x>_kt/src: PYTHONPATH=/tmp/<x>_kt:/tmp/kt_qa .env/bin/python /tmp/kt_qa/ops.py <base_url>
Each step: snap -> ONE HTTP action -> snap -> diff; the deltas are compared with the expected ones.
"""
import contextlib
import io
import os
import sys
from decimal import Decimal as D

from kt_common import IDS, ROOT, U, summary, verdict
import dbdiff
from django.db.models import Sum
from apps.customers.models import Customer
from apps.expenses.models import ExpenseCategory
from apps.purchases.models import PurchaseInvoice, SupplierLedger
from apps.sales.models import CustomerLedger, SaleInvoice
from apps.stocks.models import Stock, StockQuantity
from apps.suppliers.models import Supplier
from apps.treasury.models import Treasury, TreasuryMovement

BASE = sys.argv[1]
A, o = IDS['A'], IDS['objs']['a']
OUT = os.path.join(ROOT, 'out', 'ops')
os.makedirs(OUT, exist_ok=True)
stock = Stock.objects.filter(tenant_id=A, is_system_default=True).first() or Stock.objects.filter(tenant_id=A).first()
tre = Treasury.objects.filter(tenant_id=A, is_system_default=True).first()
for k in ('item0', 'item1', 'item2'):
    StockQuantity.objects.filter(tenant_id=A, stock=stock, item_id=o[k]).update(quantity=D('50'), opening_quantity=D('50'))
cat, _ = ExpenseCategory.objects.get_or_create(tenant_id=A, name='KT مصروفات', defaults={'is_active': True})
t2 = Treasury.objects.filter(tenant_id=A, name='KT خزينة 2').first() or Treasury.objects.create(
    tenant_id=A, name='KT خزينة 2', current_balance=D('0'))
own = U(BASE, 'a_owner')
n = [0]


def q(k):
    return StockQuantity.objects.get(tenant_id=A, stock=stock, item_id=o[k]).quantity


def bal(t=None):
    return Treasury.objects.get(pk=(t or tre).pk).current_balance


def supp_bal():
    s = Supplier.objects.get(pk=o['supp'])
    return s.opening_balance + (SupplierLedger.objects.filter(supplier=s).aggregate(x=Sum('amount'))['x'] or 0)


def cust_bal():
    c = Customer.objects.get(pk=o['cust'])
    return c.opening_balance + (CustomerLedger.objects.filter(customer=c).aggregate(x=Sum('amount'))['x'] or 0)


def reconcile(tag):
    """1.3: each treasury's balance = signed sum of its movements' effect, checked via the last running_balance
    and via receipts - disbursements since the script started."""
    for t in Treasury.objects.filter(tenant_id=A):
        last = TreasuryMovement.objects.filter(treasury=t).order_by('-pk').first()
        if last is not None:
            verdict(last.running_balance == t.current_balance, f'1.3 [{tag}] treasury "{t.name}" balance = last movement running balance',
                    (t.current_balance, last.running_balance))
        verdict(t.current_balance >= 0, f'1.3 [{tag}] treasury "{t.name}" not negative', t.current_balance)
    for inv in SaleInvoice.objects.filter(tenant_id=A).exclude(status='cancelled'):
        verdict(inv.paid_amount <= inv.grand_total, f'1.3 [{tag}] sale {inv.invoice_number} paid <= total', (inv.paid_amount, inv.grand_total))
    neg = StockQuantity.objects.filter(tenant_id=A, quantity__lt=0).count()
    verdict(neg == 0, f'1.3 [{tag}] no negative stock quantity', neg)


def step(label, fn):
    n[0] += 1
    a, b = f'{OUT}/{n[0]:02d}a.json', f'{OUT}/{n[0]:02d}b.json'
    with contextlib.redirect_stdout(io.StringIO()):
        dbdiff.snap(a)
    r = fn()
    with contextlib.redirect_stdout(io.StringIO()):
        dbdiff.snap(b)
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        dbdiff.diff(a, b, ('accounts.UserActivity', 'core.ActivityLog'))
    open(f'{OUT}/{n[0]:02d}-{label}.diff.txt', 'w').write(buf.getvalue())
    print(f'--- {n[0]} {label}: {str(r)[:160]}\n    ' + ' '.join(ln[3:] for ln in buf.getvalue().splitlines() if ln.startswith('== ')), flush=True)
    return r


def expect(label, before, after, want):
    for k, v in want.items():
        got = after[k] - before[k]
        verdict(got == D(str(v)), f'1.2 {label}: {k} changes by {v}', f'got {got}')


def state():
    return {'item0': q('item0'), 'item1': q('item1'), 'item2': q('item2'), 'tre': bal(), 'tre2': bal(t2),
            'supp': supp_bal(), 'cust': cust_bal()}


def sale(lines, pm='cash', **h):
    hdr = {'customer_id': o['cust'], 'stock_id': stock.pk, 'payment_method': pm, 'invoice_date': '2026-12-05'}
    hdr.update(h)
    return own.js('/sales/create/', {'action': 'confirm', 'header': hdr, 'lines': lines})


def purchase(lines, pm='cash', **h):
    hdr = {'supplier_id': o['supp'], 'stock_id': stock.pk, 'payment_method': pm, 'invoice_date': '2026-12-05'}
    hdr.update(h)
    return own.js('/purchases/create/', {'action': 'confirm', 'header': hdr, 'lines': lines})


reconcile('start')
# S1 cash sale 15 x item0 @100 = 1500 -> money for the purchases
s0 = state()
step('sale-cash-1500', lambda: sale([{'item_id': o['item0'], 'quantity': 15, 'unit_price': '100'}]))
expect('cash sale 15 x 100', s0, state(), {'item0': -15, 'tre': 1500, 'cust': 0})
sale1 = SaleInvoice.objects.filter(tenant_id=A).order_by('-pk').first()

# P1 cash purchase 10 x item1 @120 = 1200
s0 = state()
step('purchase-cash-1200', lambda: purchase([{'item_id': o['item1'], 'quantity': 10, 'unit_cost': '120'}], cash_amount='1200'))
expect('cash purchase 10 x 120', s0, state(), {'item1': 10, 'tre': -1200, 'supp': 0})
p1 = PurchaseInvoice.objects.filter(tenant_id=A).order_by('-pk').first()
reconcile('after P1')

# P2 credit purchase 5 x item2 @75.50 = 377.50
s0 = state()
step('purchase-credit-377.50', lambda: purchase([{'item_id': o['item2'], 'quantity': 5, 'unit_cost': '75.50'}], pm='credit'))
expect('credit purchase 5 x 75.50', s0, state(), {'item2': 5, 'tre': 0, 'supp': '377.50'})
p2 = PurchaseInvoice.objects.filter(tenant_id=A).order_by('-pk').first()

# P3 supplier payment 100 cash
s0 = state()
step('supplier-payment-100', lambda: own.js('/suppliers/payments/create/', {
    'supplier_id': o['supp'], 'amount': '100', 'method': 'cash', 'treasury_id': tre.pk}))
expect('supplier payment 100', s0, state(), {'tre': -100, 'supp': -100})
# P4 bad supplier payments
for amt in ('-100', '0', 'NaN', '99999999', 'abc'):
    s0 = state()
    c, j = own.js('/suppliers/payments/create/', {'supplier_id': o['supp'], 'amount': amt, 'method': 'cash', 'treasury_id': tre.pk})
    verdict(400 <= c < 500 and state() == s0, f'1.6 supplier payment amount={amt!r} refused, no change',
            f'{c} {str(j.get("message", j.get("_raw", "")))[:100]} treasury {s0["tre"]}->{bal()}')
reconcile('after supplier payments')

# P5 purchase return 2 x item1 of P1, cash refund -> stock -2, treasury +240
line1 = p1.lines.first()
rp = '/purchases/%d/return/' % p1.pk
s0 = state()
step('purchase-return-2', lambda: own.js(rp, {'action': 'confirm', 'header': {'refund_method': 'cash', 'return_date': '2026-12-05'},
                                              'lines': [{'invoice_line_id': line1.pk, 'returned_quantity': '2'}]}))
expect('purchase return 2 x 120', s0, state(), {'item1': -2, 'tre': 240})
for qty in ('20', '-1', '0'):
    s0 = state()
    c, j = own.js(rp, {'action': 'confirm', 'header': {'refund_method': 'cash'}, 'lines': [{'invoice_line_id': line1.pk, 'returned_quantity': qty}]})
    verdict(400 <= c < 500 and state() == s0, f'1.6 purchase return qty={qty} refused (bought 10, returned 2)',
            f'{c} {str(j.get("message", j.get("_raw", "")))[:100]}')

# P6 bad purchase lines
for name, ln, h in (('quantity -3', {'quantity': -3, 'unit_cost': '10'}, {}), ('unit_cost -10', {'quantity': 1, 'unit_cost': '-10'}, {}),
                    ('tax -10', {'quantity': 1, 'unit_cost': '10', 'tax_rate': '-10'}, {}), ('quantity 0', {'quantity': 0, 'unit_cost': '10'}, {}),
                    ('cash 5000 on total 10', {'quantity': 1, 'unit_cost': '10'}, {'cash_amount': '5000'})):
    s0 = state()
    nb = PurchaseInvoice.objects.filter(tenant_id=A).exclude(status='cancelled').count()
    c, j = purchase([dict({'item_id': o['item2']}, **ln)], **h)
    made = PurchaseInvoice.objects.filter(tenant_id=A).exclude(status='cancelled').count() != nb
    # a cash amount above the total is ignored for cash purchases: the treasury pays the invoice total only (10)
    overpay = name.startswith('cash 5000')
    verdict((not made and c >= 400) or (overpay and made and s0['tre'] - bal() == D('10')), f'1.6 purchase {name} refused or capped at the total',
            f'{c} {str(j.get("message", j.get("_raw", "")))[:100]} made={made} item2 {s0["item2"]}->{q("item2")} tre {s0["tre"]}->{bal()}')
    if made:
        pi = PurchaseInvoice.objects.filter(tenant_id=A).order_by('-pk').first()
        print('   made', pi.invoice_number, pi.status, 'total', pi.grand_total)
        own.js(f'/purchases/{pi.pk}/cancel/', {'reason': 'kt cleanup'})

# P7 cancel the credit purchase P2 (supplier already paid 100 on account)
s0 = state()
step('cancel-credit-purchase', lambda: own.js(f'/purchases/{p2.pk}/cancel/', {'reason': 'kt'}))
expect('cancel credit purchase', s0, state(), {'item2': -5, 'supp': '-377.50', 'tre': 0})
reconcile('after P7')

# S2 sale return 1 x item0 of S1, cash refund -> stock +1, treasury -100
sl = sale1.lines.first()
s0 = state()
step('sale-return-1', lambda: own.js(f'/sales/{sale1.pk}/return/', {'action': 'confirm', 'header': {'refund_method': 'cash'},
                                                                   'lines': [{'invoice_line_id': sl.pk, 'returned_quantity': '1'}]}))
expect('sale return 1 x 100', s0, state(), {'item0': 1, 'tre': -100})
for qty in ('30', '-1'):
    s0 = state()
    c, j = own.js(f'/sales/{sale1.pk}/return/', {'action': 'confirm', 'header': {'refund_method': 'cash'},
                                                'lines': [{'invoice_line_id': sl.pk, 'returned_quantity': qty}]})
    verdict(400 <= c < 500 and state() == s0, f'1.6 sale return qty={qty} refused (sold 15, returned 1)', f'{c} {str(j.get("message", j.get("_raw", "")))[:100]}')

# E1 expense 50 cash
s0 = state()
step('expense-50', lambda: own.js('/expenses/api/create/', {'category_id': cat.pk, 'amount': '50', 'payment_method': 'cash',
                                                           'treasury_id': tre.pk, 'description': 'kt', 'expense_date': '2026-12-05'}))
after = state()
if after['tre'] == s0['tre']:
    print('   expense created as draft? trying confirm')
    from apps.expenses.models import Expense
    ex = Expense.objects.filter(tenant_id=A).order_by('-pk').first()
    step('expense-confirm', lambda: own.js(f'/expenses/{ex.pk}/confirm/', {}))
expect('expense 50', s0, state(), {'tre': -50})
for amt in ('-50', '0', '1e20'):
    s0 = state()
    c, j = own.js('/expenses/api/create/', {'category_id': cat.pk, 'amount': amt, 'payment_method': 'cash', 'treasury_id': tre.pk,
                                           'description': 'kt', 'expense_date': '2026-12-05'})
    verdict(400 <= c < 500 and state() == s0, f'1.6 expense amount={amt} refused', f'{c} {str(j.get("message", j.get("_raw", "")))[:100]}')

# T1 treasury transfer 100 -> treasury 2
s0 = state()
step('treasury-transfer-100', lambda: own.js('/treasury/api/transfer/', {'from_treasury': tre.pk, 'to_treasury': t2.pk, 'from_amount': '100',
                                                                        'to_amount': '100', 'exchange_rate': '1', 'transfer_date': '2026-12-05'}))
expect('treasury transfer 100', s0, state(), {'tre': -100, 'tre2': 100})
for name, body in (('negative', {'from_amount': '-100', 'to_amount': '-100'}), ('to itself', {'to_treasury': tre.pk}),
                   ('more than balance', {'from_amount': '99999999', 'to_amount': '99999999'}),
                   ('to_amount differs (same currency)', {'from_amount': '10', 'to_amount': '1000'})):
    s0 = state()
    b = {'from_treasury': tre.pk, 'to_treasury': t2.pk, 'from_amount': '10', 'to_amount': '10', 'exchange_rate': '1', 'transfer_date': '2026-12-05'}
    b.update(body)
    c, j = own.js('/treasury/api/transfer/', b)
    verdict(400 <= c < 500 and state() == s0, f'1.6 treasury transfer {name} refused', f'{c} {str(j.get("message", j.get("_raw", "")))[:100]} '
            f'tre {s0["tre"]}->{bal()} tre2 {s0["tre2"]}->{bal(t2)}')

# C1 customer payment 30 then cancel -> symmetric
s0 = state()
r = step('customer-payment-30', lambda: own.js('/customers/payments/create/', {'customer_id': o['cust'], 'amount': '30', 'method': 'cash',
                                                                              'treasury_id': tre.pk}))
mid = state()
expect('customer payment 30', s0, mid, {'tre': 30, 'cust': -30})
cp = CustomerLedger.objects.filter(customer_id=o['cust'], entry_type='payment').order_by('-pk').first()
step('customer-payment-cancel', lambda: own.js(f'/customers/payments/{cp.pk}/cancel/', {'reason': 'kt'}))
expect('cancel customer payment (symmetry with before payment)', s0, state(), {'tre': 0, 'cust': 0})
reconcile('end')
summary('ops')
