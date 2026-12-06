"""Enjaz Comprehensive Test — 3.5: a hostile ITEM name (as a user with add_items would save it) on the pages the owner opens."""
import sys
from decimal import Decimal as D
from kt_common import IDS, U, summary, verdict
from apps.core.test_utils import make_item
from apps.stocks.models import Stock, StockQuantity
BASE = sys.argv[1]; A = IDS['A']
PAY = '</script><script>window.KT_ITEM=1</script>'
it = make_item(__import__('apps.core.models', fromlist=['Tenant']).Tenant.objects.get(pk=A), name=PAY, cost_price='1', selling_price='2')
s = Stock.objects.filter(tenant_id=A).first()
StockQuantity.objects.filter(tenant_id=A, stock=s, item=it).update(quantity=D('0'))
ow = U(BASE, 'a_owner')
for path in ('/', '/items/', '/sales/create/', '/sales/pos/', '/stocks/'):
    c, t = ow.w.req(path)
    verdict(PAY not in t, f'3.5 hostile item name not raw on {path}', f'{c} raw={PAY in t}')
summary('xss_names')
# the |safe JSON (EXISTING_LINES) is only on the EDIT page of an invoice that contains the item
from apps.sales.models import SaleInvoice
StockQuantity.objects.filter(tenant_id=A, stock=s, item=it).update(quantity=D('5'))
c, j = ow.js('/sales/create/', {'action': 'save_draft', 'header': {'customer_id': IDS['objs']['a']['cust'], 'stock_id': s.pk,
             'payment_method': 'cash', 'invoice_date': '2026-12-05'}, 'lines': [{'item_id': it.pk, 'quantity': 1, 'unit_price': '2'}]})
inv = SaleInvoice.objects.filter(tenant_id=A).order_by('-pk').first()
c2, t = ow.w.req(f'/sales/{inv.pk}/edit/')
verdict(PAY not in t, f'3.5 hostile item name not raw on invoice EDIT page /sales/{inv.pk}/edit/', f'draft={c} {inv.status} edit={c2} raw={PAY in t}')
summary('xss_names')
