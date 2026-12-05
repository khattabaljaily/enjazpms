"""
المراجع الثاني (B6، سابق للإصلاح): مرتجع البيع يرد الكمية × سعر الوحدة قبل أي خصم، فبيع بخصم 100% (فاتورة بصفر،
وهي مسموحة) ثم إرجاعه نقداً يُخرج من الخزينة ثمناً لم يُدفع. المردود الآن صافي ما دُفع فعلاً: خصم البند وحصة البند من
خصم الفاتورة، مع الضريبة. ومجموع المرتجعات لا يتجاوز إجمالي الفاتورة. فشل قبل الإصلاح.
"""
import json
from decimal import Decimal

from django.urls import reverse

from apps.core.test_utils import TenantTestCase, make_customer, make_item
from apps.sales.models import SaleInvoice
from apps.treasury.models import Treasury


class ReturnRefundIsNetTests(TenantTestCase):
    def setUp(self):
        super().setUp()
        self.item = make_item(self.tenant, name='صنف المرتجع', cost_price='10', selling_price='100')
        self.set_quantity(self.item, self.default_stock, 100)
        self.customer = make_customer(self.tenant, name='عميل المرتجع', credit_limit='100000')
        Treasury.objects.filter(pk=self.default_treasury.pk).update(current_balance=Decimal('5000'))

    def treasury(self):
        return Treasury.objects.get(pk=self.default_treasury.pk).current_balance

    def sell(self, qty, line=None, header=None):
        ln = {'item_id': self.item.pk, 'quantity': qty, 'unit_price': '100'}
        ln.update(line or {})
        hd = {'customer_id': self.customer.pk, 'stock_id': self.default_stock.pk, 'payment_method': 'cash',
              'invoice_date': '2026-12-05'}
        hd.update(header or {})
        resp = self.client.post(reverse('sales:invoice_create'), json.dumps({'action': 'confirm', 'header': hd,
                                                                            'lines': [ln]}), content_type='application/json')
        self.assertEqual(resp.status_code, 200, resp.content[:300])
        return SaleInvoice.objects.filter(tenant=self.tenant).latest('pk')

    def ret(self, inv, qty):
        line = inv.lines.get()
        return self.client.post(reverse('sales:return_create', args=[inv.pk]), json.dumps({
            'action': 'confirm', 'header': {'refund_method': 'cash', 'return_date': '2026-12-05'},
            'lines': [{'invoice_line_id': line.pk, 'returned_quantity': str(qty)}]}), content_type='application/json')

    def test_fully_discounted_sale_refunds_nothing(self):
        inv = self.sell(1, {'discount_percent': '100'})
        self.assertEqual(inv.grand_total, Decimal('0.00'))
        before = self.treasury()
        self.ret(inv, 1)
        self.assertEqual(self.treasury(), before, 'لا يُرد ما لم يُدفع')

    def test_invoice_discount_share_is_deducted(self):
        inv = self.sell(2, header={'invoice_discount_type': 'percent', 'invoice_discount_value': '50'})
        self.assertEqual(inv.grand_total, Decimal('100.00'))
        before = self.treasury()
        self.ret(inv, 1)
        self.assertEqual(before - self.treasury(), Decimal('50.00'))
        self.ret(inv, 1)
        self.assertEqual(before - self.treasury(), Decimal('100.00'), 'مجموع المردود = ما دُفع')

    def test_plain_sale_refunds_full_price(self):
        inv = self.sell(3)
        before = self.treasury()
        self.ret(inv, 2)
        self.assertEqual(before - self.treasury(), Decimal('200.00'))
