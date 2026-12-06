"""Enjaz Comprehensive Test — 1.7: six simultaneous sale returns of 3 units on a sale of 10 (treasury funded first). Run like ops.py."""
import sys
from decimal import Decimal as D
from kt_common import IDS, U, summary, verdict
from http_driver import simultaneous
from apps.sales.models import SaleInvoice
from apps.stocks.models import Stock, StockQuantity
from apps.treasury.models import Treasury
BASE = sys.argv[1]; A, o = IDS['A'], IDS['objs']['a']
stock = Stock.objects.filter(tenant_id=A, is_system_default=True).first() or Stock.objects.filter(tenant_id=A).first()
tre = Treasury.objects.filter(tenant_id=A, is_system_default=True).first()
StockQuantity.objects.filter(tenant_id=A, stock=stock, item_id=o['item0']).update(quantity=D('100'))
own = U(BASE, 'a_owner'); S = [U(BASE, 'a_owner') for _ in range(6)]
bal = lambda: Treasury.objects.get(pk=tre.pk).current_balance
q = lambda: StockQuantity.objects.get(tenant_id=A, stock=stock, item_id=o['item0']).quantity
own.js('/sales/create/', {'action': 'confirm', 'header': {'customer_id': o['cust'], 'stock_id': stock.pk, 'payment_method': 'cash',
       'invoice_date': '2026-12-05'}, 'lines': [{'item_id': o['item0'], 'quantity': 10, 'unit_price': '100'}]})
inv = SaleInvoice.objects.filter(tenant_id=A).order_by('-pk').first(); line = inv.lines.first()
q0, t0 = q(), bal()
out = simultaneous([(lambda u=u: u.js(f'/sales/{inv.pk}/return/', {'action': 'confirm', 'header': {'refund_method': 'cash'},
                     'lines': [{'invoice_line_id': line.pk, 'returned_quantity': '3'}]})) for u in S])
line.refresh_from_db()
verdict(line.returned_quantity <= line.quantity and q() - q0 == line.returned_quantity and t0 - bal() == line.returned_quantity * 100,
        '1.7 six simultaneous returns of 3 on a sale of 10 (treasury had money): returned <= sold, stock and refund match',
        f'returned {line.returned_quantity} of {line.quantity}; stock +{q() - q0}; refund {t0 - bal()}; codes {[c for c, _ in out]}')
summary('conc_returns')
