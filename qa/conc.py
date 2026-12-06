"""Enjaz Comprehensive Test — 1.7: the same money/stock request 6 times at the same instant from 6 independent sessions.
The totals must respect the limits (balance, remaining quantity, one salary payment). Run like ops.py."""
import sys
from decimal import Decimal as D

from kt_common import IDS, U, summary, verdict
from http_driver import simultaneous
from apps.employees.models import Employee, EmployeeSalaryPayment
from apps.sales.models import SaleInvoice
from apps.stocks.models import Stock, StockQuantity
from apps.treasury.models import Treasury

BASE = sys.argv[1]
A, o = IDS['A'], IDS['objs']['a']
stock = Stock.objects.filter(tenant_id=A, is_system_default=True).first() or Stock.objects.filter(tenant_id=A).first()
tre = Treasury.objects.filter(tenant_id=A, is_system_default=True).first()
t2 = Treasury.objects.filter(tenant_id=A, name='KT خزينة 2').first()
StockQuantity.objects.filter(tenant_id=A, stock=stock, item_id=o['item0']).update(quantity=D('100'))
own = U(BASE, 'a_owner')
S = [U(BASE, 'a_owner') for _ in range(6)]


def bal(t):
    return Treasury.objects.get(pk=t.pk).current_balance


def q():
    return StockQuantity.objects.get(tenant_id=A, stock=stock, item_id=o['item0']).quantity


# money for the tests: a cash sale of 10 x 100 = 1000
own.js('/sales/create/', {'action': 'confirm', 'header': {'customer_id': o['cust'], 'stock_id': stock.pk, 'payment_method': 'cash',
       'invoice_date': '2026-12-05'}, 'lines': [{'item_id': o['item0'], 'quantity': 10, 'unit_price': '100'}]})
inv = SaleInvoice.objects.filter(tenant_id=A).order_by('-pk').first()

# 1) six transfers of 400 out of the main treasury at once: at most floor(balance/400) may land, never below zero
b1, b2 = bal(tre), bal(t2)
out = simultaneous([(lambda u=u: u.js('/treasury/api/transfer/', {'from_treasury': tre.pk, 'to_treasury': t2.pk, 'from_amount': '400',
                     'to_amount': '400', 'exchange_rate': '1', 'transfer_date': '2026-12-05'})) for u in S])
landed = sum(1 for c, j in out if c == 200 and j.get('success'))
verdict(bal(tre) >= 0 and landed <= int(b1 // 400) and bal(tre) == b1 - 400 * landed and bal(t2) == b2 + 400 * landed,
        '1.7 six simultaneous transfers of 400: never below zero, both sides match the landed count',
        f'balance before {b1}, landed {landed}, after {bal(tre)} / {bal(t2)}')

# 2) six simultaneous returns of 3 units on a sale of 10: at most 3 may land (9 <= 10)
line = inv.lines.first()
q0, tb = q(), bal(tre)
out = simultaneous([(lambda u=u: u.js(f'/sales/{inv.pk}/return/', {'action': 'confirm', 'header': {'refund_method': 'cash'},
                     'lines': [{'invoice_line_id': line.pk, 'returned_quantity': '3'}]})) for u in S])
landed = sum(1 for c, j in out if c == 200 and j.get('success', True) and '_raw' not in j)
line.refresh_from_db()
verdict(line.returned_quantity <= line.quantity and q() - q0 == line.returned_quantity,
        '1.7 six simultaneous returns of 3 on a sale of 10: returned <= sold, stock matches',
        f'returned {line.returned_quantity} of {line.quantity}; stock +{q() - q0}; treasury {tb}->{bal(tre)}; codes {[c for c, _ in out]}')

# 3) the same salary paid 6 times at once
emp = Employee.objects.filter(tenant_id=A).order_by('-pk').first()
own.js('/sales/create/', {'action': 'confirm', 'header': {'customer_id': o['cust'], 'stock_id': stock.pk, 'payment_method': 'cash',
       'invoice_date': '2026-12-05'}, 'lines': [{'item_id': o['item0'], 'quantity': 50, 'unit_price': '100'}]})
c, j = own.js('/employees/salaries/api/create/', {'employee': emp.pk, 'base_salary': '700', 'period_start': '2027-03-01',
                                                  'period_end': '2027-03-31', 'payment_method': 'cash', 'treasury': tre.pk})
sal = EmployeeSalaryPayment.objects.filter(employee=emp).order_by('-pk').first()
b = bal(tre)
out = simultaneous([(lambda u=u: u.js(f'/employees/salaries/api/{sal.pk}/pay/', {})) for u in S])
verdict(b - bal(tre) == D('700'), '1.7 the same salary paid 6 times at once leaves the treasury exactly -700',
        f'treasury {b}->{bal(tre)} codes {[c for c, _ in out]}')

# 4) six supplier payments of 300 at once: the treasury never goes below zero
b = bal(tre)
out = simultaneous([(lambda u=u: u.js('/suppliers/payments/create/', {'supplier_id': o['supp'], 'amount': '300', 'method': 'cash',
                     'treasury_id': tre.pk})) for u in S])
landed = sum(1 for c, j in out if c == 200 and j.get('success'))
verdict(bal(tre) >= 0 and bal(tre) == b - 300 * landed, '1.7 six simultaneous supplier payments of 300: treasury never negative and = landed',
        f'before {b}, landed {landed}, after {bal(tre)}')
summary('conc')
