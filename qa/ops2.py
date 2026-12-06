"""Enjaz Comprehensive Test — pillar 1: stocktake, destruction, employee advance / incentive / salary under dbdiff, with expected
numbers and bad values on each field. Run like ops.py:  ... /tmp/kt_qa/ops2.py <base_url>"""
import contextlib
import io
import os
import sys
from decimal import Decimal as D

from kt_common import IDS, ROOT, U, summary, verdict
import dbdiff
from apps.employees.models import Employee
from apps.stocks.models import Stock, StockQuantity, Stocktake
from apps.treasury.models import Treasury

BASE = sys.argv[1]
A, o = IDS['A'], IDS['objs']['a']
OUT = os.path.join(ROOT, 'out', 'ops2')
os.makedirs(OUT, exist_ok=True)
stock = Stock.objects.filter(tenant_id=A, is_system_default=True).first() or Stock.objects.filter(tenant_id=A).first()
tre = Treasury.objects.filter(tenant_id=A, is_system_default=True).first()
own = U(BASE, 'a_owner')
n = [0]


def q(k):
    return StockQuantity.objects.get(tenant_id=A, stock=stock, item_id=o[k]).quantity


def bal():
    return Treasury.objects.get(pk=tre.pk).current_balance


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
    print(f'--- {n[0]} {label}: {str(r)[:200]}\n    ' + ' '.join(ln[3:] for ln in buf.getvalue().splitlines() if ln.startswith('== ')), flush=True)
    return r


def refused(c, before, after, what, j):
    verdict(400 <= c < 500 and before == after, f'1.6 {what} refused, no change',
            f'{c} {str(j.get("message", j.get("_raw", "")))[:110]} | {before} -> {after}')


# ---------- stocktake: item0 counted 40 (system 50) -> quantity becomes 40 ----------
for k in ('item0', 'item1'):
    StockQuantity.objects.filter(tenant_id=A, stock=stock, item_id=o[k]).update(quantity=D('50'))
c, j = own.js('/stocks/stocktakes/create/', {'stock_id': stock.pk, 'stocktake_date': '2026-12-05', 'notes': 'kt'})
st = Stocktake.objects.filter(tenant_id=A).order_by('-pk').first()
print('stocktake create', c, str(j)[:120], st and st.pk)
lines = {ln.item_id: ln.pk for ln in st.lines.all()} if st else {}
if st and o['item0'] in lines:
    for bad in ('-5', 'abc', '1e20'):
        before = q('item0')
        c, j = own.js(f'/stocks/stocktakes/{st.pk}/save-counts/', {'counts': {str(lines[o['item0']]): bad}})
        ln = st.lines.get(pk=lines[o['item0']])
        verdict(400 <= c < 500 or str(getattr(ln, 'counted_quantity', '')) in ('None', ''), f'1.6 stocktake count {bad} refused',
                f'{c} {str(j.get("message", j.get("_raw", "")))[:110]} saved={getattr(ln, "counted_quantity", "?")}')
    step('stocktake-save-40', lambda: own.js(f'/stocks/stocktakes/{st.pk}/save-counts/', {'counts': {str(lines[o['item0']]): '40'}}))
    step('stocktake-confirm', lambda: own.js(f'/stocks/stocktakes/{st.pk}/confirm/', {}))
    verdict(q('item0') == D('40'), '1.2 stocktake: item0 becomes the counted 40 (was 50)', q('item0'))
    verdict(q('item1') == D('50'), '1.2 stocktake: uncounted item1 unchanged (50)', q('item1'))
else:
    verdict(False, 'stocktake created with a line for item0', (c, j))

# ---------- destruction: 2 x item1 -> stock -2 ----------
before = q('item1')
c, j = own.js('/stocks/destructions/create/', {'stock_id': stock.pk, 'destruction_date': '2026-12-05', 'reason': 'expired',
                                                'witness_name': 'kt'})
from apps.stocks.models import StockDestruction  # noqa: E402
de = StockDestruction.objects.filter(tenant_id=A).order_by('-pk').first()
print('destruction create', c, str(j)[:120], de and de.pk)
if de:
    for bad in ('-2', '0', '9999', 'abc'):
        cnt = de.lines.count()
        c, j = own.js(f'/stocks/destructions/{de.pk}/add-line/', {'item_id': o['item1'], 'quantity': bad})
        verdict(400 <= c < 500 and de.lines.count() == cnt, f'1.6 destruction line quantity {bad} refused (available 50)',
                f'{c} {str(j.get("message", j.get("_raw", "")))[:110]} lines {cnt}->{de.lines.count()}')
        if de.lines.count() != cnt:
            ln = de.lines.order_by('-pk').first()
            own.js(f'/stocks/destructions/{de.pk}/lines/{ln.pk}/remove/', {})
    step('destruction-add-2', lambda: own.js(f'/stocks/destructions/{de.pk}/add-line/', {'item_id': o['item1'], 'quantity': '2'}))
    step('destruction-confirm', lambda: own.js(f'/stocks/destructions/{de.pk}/confirm/', {}))
    verdict(q('item1') == before - 2, '1.2 destruction 2 -> item1 -2', (before, q('item1')))
    step('destruction-cancel', lambda: own.js(f'/stocks/destructions/{de.pk}/cancel/', {'reason': 'kt'}))
    # by policy a CONFIRMED destruction cannot be cancelled (the service answers 400); the stock must stay as destroyed
    verdict(q('item1') == before - 2, '1.2 confirmed destruction cannot be cancelled: stock stays reduced', (before, q('item1')))

# ---------- does CONFIRM accept the bad values that were saved as drafts? ----------
StockQuantity.objects.filter(tenant_id=A, stock=stock, item_id=o['item2']).update(quantity=D('50'))
c, j = own.js('/stocks/stocktakes/create/', {'stock_id': stock.pk, 'stocktake_date': '2026-12-05', 'notes': 'kt-neg'})
st2 = Stocktake.objects.filter(tenant_id=A).order_by('-pk').first()
l2 = st2.lines.get(item_id=o['item2'])
own.js(f'/stocks/stocktakes/{st2.pk}/save-counts/', {'counts': {str(l2.pk): '-5'}})
c, j = own.js(f'/stocks/stocktakes/{st2.pk}/confirm/', {})
verdict(q('item2') >= 0, '1.6 stocktake confirmed with a count of -5 does not make stock negative',
        f'{c} {str(j.get("message", ""))[:90]} item2 50 -> {q("item2")}')
StockQuantity.objects.filter(tenant_id=A, stock=stock, item_id=o['item2']).update(quantity=D('50'))
c, j = own.js('/stocks/destructions/create/', {'stock_id': stock.pk, 'destruction_date': '2026-12-05', 'reason': 'expired', 'witness_name': 'kt'})
de2 = StockDestruction.objects.filter(tenant_id=A).order_by('-pk').first()
own.js(f'/stocks/destructions/{de2.pk}/add-line/', {'item_id': o['item2'], 'quantity': '9999'})
c, j = own.js(f'/stocks/destructions/{de2.pk}/confirm/', {})
verdict(q('item2') >= 0, '1.6 destruction of 9999 (available 50) confirmed does not make stock negative',
        f'{c} {str(j.get("message", ""))[:90]} item2 50 -> {q("item2")}')
StockQuantity.objects.filter(tenant_id=A, stock=stock, item_id=o['item2']).update(quantity=D('50'))

# ---------- employees ----------
# money for the salary comes from a real cash sale (not a direct DB edit), so the treasury equations stay valid
StockQuantity.objects.filter(tenant_id=A, stock=stock, item_id=o['item0']).update(quantity=D('100'))
own.js('/sales/create/', {'action': 'confirm', 'header': {'customer_id': o['cust'], 'stock_id': stock.pk, 'payment_method': 'cash',
       'invoice_date': '2026-12-05'}, 'lines': [{'item_id': o['item0'], 'quantity': 30, 'unit_price': '100'}]})
print('treasury funded by a cash sale of 3000:', bal())
c, j = own.js('/employees/api/create/', {'name': 'موظف KT', 'base_salary': '1000', 'salary_type': 'monthly', 'hire_date': '2026-01-01'})
emp = Employee.objects.filter(tenant_id=A, name='موظف KT').order_by('-pk').first()
print('employee create', c, str(j)[:100], emp and emp.pk)
for bad in ('-1000', 'abc'):
    c, j = own.js('/employees/api/create/', {'name': f'موظف سالب {bad}', 'base_salary': bad, 'salary_type': 'monthly'})
    e = Employee.objects.filter(tenant_id=A, name=f'موظف سالب {bad}').first()
    verdict(400 <= c < 500 and not e, f'1.6 employee base_salary {bad} refused', f'{c} {str(j.get("message", j.get("_raw", "")))[:100]} '
            f'made={bool(e)} saved_salary={e and e.base_salary}')
if emp:
    T0 = bal()
    step('advance-100', lambda: own.js('/employees/advances/api/create/', {'employee': emp.pk, 'amount': '100', 'payment_method': 'cash',
                                                                          'treasury': tre.pk, 'date': '2026-12-05'}))
    verdict(bal() == T0 - 100, '1.2 advance 100 -> treasury -100', (T0, bal()))
    for bad in ('-100', '0', 'abc'):
        b0 = bal()
        c, j = own.js('/employees/advances/api/create/', {'employee': emp.pk, 'amount': bad, 'payment_method': 'cash', 'treasury': tre.pk,
                                                          'date': '2026-12-05'})
        refused(c, b0, bal(), f'advance amount {bad}', j)
    for bad in ('-50', 'abc'):
        b0 = bal()
        c, j = own.js('/employees/incentives/api/create/', {'employee': emp.pk, 'amount': bad, 'type': 'bonus', 'payment_method': 'cash',
                                                            'treasury': tre.pk, 'date': '2026-12-05', 'description': 'kt'})
        refused(c, b0, bal(), f'incentive amount {bad}', j)
    # salary 1000 for Dec with the 100 advance deducted -> net 900 paid from treasury
    from apps.employees.models import EmployeeAdvance, EmployeeSalaryPayment  # noqa: E402
    adv = EmployeeAdvance.objects.filter(employee=emp).order_by('-pk').first()
    T1 = bal()
    r = step('salary-1000-minus-advance', lambda: own.js('/employees/salaries/api/create/', {
        'employee': emp.pk, 'base_salary': '1000', 'period_start': '2026-12-01', 'period_end': '2026-12-31', 'payment_method': 'cash',
        'treasury': tre.pk, 'selected_advance_ids': [adv.pk] if adv else []}))
    sal = EmployeeSalaryPayment.objects.filter(employee=emp).order_by('-pk').first()
    if sal and bal() == T1:
        step('salary-pay', lambda: own.js(f'/employees/salaries/api/{sal.pk}/pay/', {}))
    sal.refresh_from_db()
    verdict(bal() == T1 - 900, '1.2 salary 1000 - advance 100 -> treasury -900',
            (T1, bal(), {f.name: getattr(sal, f.name) for f in sal._meta.fields if 'salary' in f.name or 'amount' in f.name or f.name == 'status'}))
    # the same advance cannot be deducted twice (second salary for the next month)
    T2 = bal()
    c, j = own.js('/employees/salaries/api/create/', {'employee': emp.pk, 'base_salary': '1000', 'period_start': '2027-01-01',
                                                      'period_end': '2027-01-31', 'payment_method': 'cash', 'treasury': tre.pk,
                                                      'selected_advance_ids': [adv.pk] if adv else []})
    s2 = EmployeeSalaryPayment.objects.filter(employee=emp).order_by('-pk').first()
    verdict(s2 == sal or getattr(s2, 'net_salary', None) in (D('1000'), None) or 400 <= c < 500,
            '1.4 an advance already deducted is not deducted again', f'{c} {str(j.get("message", ""))[:100]} net={getattr(s2, "net_salary", "?")}')
    # salary for the same period twice
    c, j = own.js('/employees/salaries/api/create/', {'employee': emp.pk, 'base_salary': '1000', 'period_start': '2026-12-01',
                                                      'period_end': '2026-12-31', 'payment_method': 'cash', 'treasury': tre.pk})
    dup = EmployeeSalaryPayment.objects.filter(employee=emp, period_start='2026-12-01').exclude(status='cancelled').count() \
        if hasattr(EmployeeSalaryPayment, 'status') else EmployeeSalaryPayment.objects.filter(employee=emp, period_start='2026-12-01').count()
    verdict(dup <= 1, '1.4 the same employee is not paid twice for the same month', f'{c} {str(j.get("message", ""))[:100]} count={dup}')
    if dup > 1:
        s3 = EmployeeSalaryPayment.objects.filter(employee=emp, period_start='2026-12-01').order_by('-pk').first()
        b3 = bal()
        c, j = own.js(f'/employees/salaries/api/{s3.pk}/pay/', {})
        verdict(bal() == b3, '1.4 the duplicate December salary cannot be PAID a second time', f'{c} {str(j.get("message", ""))[:90]} treasury {b3}->{bal()}')
    for bad in ('-1000', 'abc'):
        b0 = bal()
        c, j = own.js('/employees/salaries/api/create/', {'employee': emp.pk, 'base_salary': bad, 'period_start': '2027-02-01',
                                                          'period_end': '2027-02-28', 'payment_method': 'cash', 'treasury': tre.pk})
        refused(c, b0, bal(), f'salary base {bad}', j)
        sb = EmployeeSalaryPayment.objects.filter(employee=emp, period_start='2027-02-01').order_by('-pk').first()
        if sb:
            print('   saved salary for base', bad, {f.name: str(getattr(sb, f.name)) for f in sb._meta.fields if 'salary' in f.name or f.name in ('status',)})
            sb.delete()
summary('ops2')
