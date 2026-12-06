"""Enjaz Comprehensive Test — 1.6: item min_selling_price enforced by the server? (owner decision 2026-12-05: without the
free-discount permission the minimum selling price governs). Sends the request directly, bypassing the page."""
import sys
from decimal import Decimal as D
from kt_common import IDS, U, summary, verdict
from apps.items.models import Item
from apps.sales.models import SaleInvoice
from apps.stocks.models import Stock, StockQuantity
BASE = sys.argv[1]; A, o = IDS['A'], IDS['objs']['a']
Item.objects.filter(pk=o['item0']).update(min_selling_price=D('90'), selling_price=D('100'))
s = Stock.objects.filter(tenant_id=A).first()
StockQuantity.objects.filter(tenant_id=A, stock=s, item_id=o['item0']).update(quantity=D('50'))
for who in ('a_cash', 'a_owner'):
    u = U(BASE, who)
    for name, ln in (('unit_price 50 < min 90', {'unit_price': '50'}),
                     ('price 100 with 50% line discount -> 50 < min 90', {'unit_price': '100', 'discount_percent': '50'})):
        n0 = SaleInvoice.objects.filter(tenant_id=A).exclude(status='cancelled').count()
        c, j = u.js('/sales/create/', {'action': 'confirm', 'header': {'customer_id': o['cust'], 'stock_id': s.pk,
                    'payment_method': 'cash', 'invoice_date': '2026-12-05'},
                    'lines': [dict({'item_id': o['item0'], 'quantity': 1}, **ln)]})
        inv = SaleInvoice.objects.filter(tenant_id=A).order_by('-pk').first()
        made = SaleInvoice.objects.filter(tenant_id=A).exclude(status='cancelled').count() != n0
        # the owner holds the free-discount power (owner's decision): only the cashier must be refused below the minimum
        verdict(not made or who == 'a_owner', f'1.6 {who}: {name} refused by the server (owner: free discount)', f'{c} {str(j.get("message",""))[:90]} made={made}'
                + (f' {inv.invoice_number} total={inv.grand_total}' if made else ''))
        if made:
            U(BASE, 'a_owner').js(f'/sales/{inv.pk}/cancel/', {'reason': 'kt cleanup'})
summary('min_price')
