"""Enjaz Comprehensive Test — pillar 1.2/1.3/1.7: the sales money cycle under dbdiff, with expected numbers computed beforehand.

Run from /tmp/<x>_kt/src:  PYTHONPATH=/tmp/<x>_kt:/tmp/kt_qa .env/bin/python /tmp/kt_qa/ripple.py <base_url>
Each step = snap -> ONE HTTP action as a real user -> snap -> diff (full DB). Expected effects are written before the action.
"""
import io
import json
import os
import sys
import contextlib
from decimal import Decimal as D

sys.path.insert(0, os.getcwd())
sys.path.insert(0, '/home/khattab/LocalServer/Enjaz-Comprehensive-Test/tools')
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'kt_settings')
import django  # noqa: E402

django.setup()
import dbdiff  # noqa: E402
from http_driver import Web, simultaneous  # noqa: E402
from apps.sales.models import SaleInvoice  # noqa: E402
from apps.stocks.models import Stock, StockQuantity  # noqa: E402
from apps.treasury.models import Treasury  # noqa: E402

BASE = sys.argv[1]
OUT = os.path.join(os.path.dirname(os.getcwd()), 'out', 'ripple')
os.makedirs(OUT, exist_ok=True)
IDS = json.load(open(os.path.join(os.path.dirname(os.getcwd()), 'out', 'ids.json')))
A = IDS['A']
o = IDS['objs']['a']
PW = 'Kt-Test-2026!x'
results = []


def verdict(ok, what, ev=''):
    results.append((ok, what, ev))
    print(('PASS ' if ok else 'FAIL ') + what + ' :: ' + str(ev), flush=True)


class U:
    def __init__(self, name):
        self.w = Web(BASE, login_path='/accounts/login/').login(name, PW)

    def js(self, path, body):
        import urllib.request
        import urllib.error
        req = urllib.request.Request(BASE + path, json.dumps(body).encode(), {
            'Content-Type': 'application/json', 'X-CSRFToken': self.w.cookie('csrftoken'),
            'Referer': BASE + '/', 'X-Requested-With': 'XMLHttpRequest', 'Accept': 'application/json'})
        try:
            r = self.w.op.open(req, timeout=60)
        except urllib.error.HTTPError as e:
            r = e
        txt = r.read().decode('utf-8', 'replace')
        try:
            return r.getcode(), json.loads(txt)
        except ValueError:
            return r.getcode(), {'_raw': txt[:300], '_loc': r.headers.get('Location')}


n = [0]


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
    changed = [ln for ln in buf.getvalue().splitlines() if ln.startswith('== ')]
    print(f'--- step {n[0]} {label}: {r}\n    ' + '\n    '.join(changed), flush=True)
    return r


stock = Stock.objects.filter(tenant_id=A, is_system_default=True).first() or Stock.objects.filter(tenant_id=A).first()
for k in ('item0', 'item1', 'item2'):
    StockQuantity.objects.filter(tenant_id=A, stock=stock, item_id=o[k]).update(quantity=D('50'), opening_quantity=D('50'))
tre = Treasury.objects.filter(tenant_id=A, is_system_default=True).first()


def qty(k):
    return StockQuantity.objects.get(tenant_id=A, stock=stock, item_id=o[k]).quantity


def treasury():
    return Treasury.objects.get(pk=tre.pk).current_balance


owner = U('a_owner')
cash = U('a_cash')

# ---- 1. credit invoice: 3 x item0 @100 + 2 x item2 @130.25 = 300 + 260.50 = 560.50
T0, Q0, Q2 = treasury(), qty('item0'), qty('item2')
body = {'action': 'confirm', 'header': {'customer_id': o['cust'], 'stock_id': stock.pk, 'payment_method': 'credit',
                                       'invoice_date': '2026-12-05'},
        'lines': [{'item_id': o['item0'], 'quantity': 3, 'unit_price': '100'},
                  {'item_id': o['item2'], 'quantity': 2, 'unit_price': '130.25'}]}
r = step('credit-invoice', lambda: cash.js('/sales/create/', body))
inv = SaleInvoice.objects.filter(tenant_id=A).order_by('-pk').first()
verdict(inv is not None and inv.grand_total == D('560.50'), '1.3 invoice total = 560.50 (computed from prices)',
        inv and (inv.status, inv.grand_total, inv.paid_amount))
verdict(qty('item0') == Q0 - 3 and qty('item2') == Q2 - 2, '1.3 stock out item0 -3, item2 -2', (qty('item0'), qty('item2')))
verdict(treasury() == T0, '1.3 credit invoice does not touch the treasury', (T0, treasury()))

# ---- 2. partial cash payment 200
r = step('payment-200', lambda: owner.js(f'/sales/{inv.pk}/pay/', {'amount': '200', 'method': 'cash'}))
inv.refresh_from_db()
verdict(inv.paid_amount == D('200') and inv.remaining_amount == D('360.50'), '1.3 paid 200 / remaining 360.50',
        (inv.paid_amount, inv.remaining_amount))
verdict(treasury() == T0 + 200, '1.3 treasury +200', (T0, treasury()))

# ---- 3. overpayment and bad amounts must be rejected with no change
for amt in ('1000', '-50', '0', 'NaN', '1e20', 'abc'):
    T1 = treasury()
    c, j = owner.js(f'/sales/{inv.pk}/pay/', {'amount': amt, 'method': 'cash'})
    inv.refresh_from_db()
    verdict(c >= 400 and inv.paid_amount == D('200') and treasury() == T1, f'1.6 payment amount={amt!r} rejected, no change',
            (c, j.get('message', j.get('_raw', ''))[:120], inv.paid_amount, treasury()))

# ---- 4. six simultaneous payments of 100 on remaining 360.50 -> at most 3 may land, paid <= total
T2 = treasury()
users = [U('a_owner') for _ in range(6)]
outs = simultaneous([(lambda u=u: u.js(f'/sales/{inv.pk}/pay/', {'amount': '100', 'method': 'cash'})) for u in users])
inv.refresh_from_db()
landed = sum(1 for c, j in outs if c == 200 and j.get('success'))
verdict(inv.paid_amount <= inv.grand_total and treasury() - T2 == D(100) * landed,
        '1.7 six simultaneous payments: paid <= total and treasury = landed payments',
        (landed, inv.paid_amount, inv.grand_total, treasury() - T2))

# ---- 5. cancel the invoice (owner) and check symmetry with the state before step 1
r = step('cancel-invoice', lambda: owner.js(f'/sales/{inv.pk}/cancel/', {'reason': 'kt'}))
inv.refresh_from_db()
verdict(qty('item0') == Q0 and qty('item2') == Q2, '1.2 symmetry: stock returns after cancel', (qty('item0'), qty('item2'), inv.status))
print('treasury after cancel:', treasury(), 'before invoice:', T0, '(policy: are payments refunded on cancel?)')

# ---- 6. customer ledger balance = documents (independent): confirmed invoices - payments
from apps.sales.models import CustomerLedger  # noqa: E402
led = CustomerLedger.objects.filter(customer_id=o['cust'])
bal = sum((getattr(x, 'debit', 0) or 0) - (getattr(x, 'credit', 0) or 0) for x in led)
print('customer ledger rows:', led.count(), 'balance:', bal)

json.dump([(bool(a), b, str(c)) for a, b, c in results], open(f'{OUT}/verdicts.json', 'w'), ensure_ascii=False, indent=1)
print(json.dumps({'fail': sum(1 for r in results if not r[0]), 'pass': sum(1 for r in results if r[0])}))
