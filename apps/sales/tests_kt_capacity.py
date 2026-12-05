"""
اختبار خطاب 2026-12-05 — KT-12: كمية ضخمة (1e9) في فاتورة البيع ونقطة البيع وأمر الشراء كانت تصل إلى MySQL
فيرفضها برسالة SQL «Out of range value for column 'quantity'». الآن تُرفض قبل الكتابة برسالة تحدد الحد،
ولا يتغير شيء. فشل قبل الإصلاح.
"""
import json
from decimal import Decimal

from django.urls import reverse

from apps.core.test_utils import TenantTestCase, make_customer, make_item, make_supplier
from apps.purchases.models import PurchaseInvoice
from apps.sales.models import SaleInvoice
from apps.stocks.models import StockQuantity


class CapacityTests(TenantTestCase):
    subscription_plan = 'pro'

    def setUp(self):
        super().setUp()
        self.item = make_item(self.tenant, name='صنف السعة', cost_price='10', selling_price='20')
        self.set_quantity(self.item, self.default_stock, 50)
        self.customer = make_customer(self.tenant, name='عميل السعة', credit_limit='9999999999')
        self.supplier = make_supplier(self.tenant, name='مورد السعة')

    def state(self):
        return (StockQuantity.objects.get(stock=self.default_stock, item=self.item).quantity,
                SaleInvoice.objects.filter(tenant=self.tenant).count(),
                PurchaseInvoice.objects.filter(tenant=self.tenant).count())

    def sale(self, qty, price='20'):
        return self.client.post(reverse('sales:invoice_create'), json.dumps({'action': 'confirm', 'header': {
            'customer_id': self.customer.pk, 'stock_id': self.default_stock.pk, 'payment_method': 'credit',
            'invoice_date': '2026-12-05', 'due_date': '2026-12-05'},
            'lines': [{'item_id': self.item.pk, 'quantity': qty, 'unit_price': price}]}), content_type='application/json')

    def pos(self, qty):
        return self.client.post(reverse('sales:pos_checkout_api'), json.dumps({
            'stock_id': self.default_stock.pk, 'payment_method': 'cash', 'cash_amount': '0',
            'lines': [{'item_id': self.item.pk, 'quantity': qty, 'unit_price': '20'}]}), content_type='application/json')

    def purchase(self, qty, cost='10'):
        return self.client.post(reverse('purchases:order_create'), json.dumps({'action': 'confirm', 'header': {
            'supplier_id': self.supplier.pk, 'stock_id': self.default_stock.pk, 'payment_method': 'credit',
            'invoice_date': '2026-12-05'},
            'lines': [{'item_id': self.item.pk, 'quantity': qty, 'unit_cost': cost}]}), content_type='application/json')

    def assertCapacityRefusal(self, resp, before):
        self.assertEqual(resp.status_code, 400, resp.content.decode()[:200])
        message = resp.json()['message']
        self.assertIn('الحد الذي يقبله النظام', message)
        self.assertNotIn('column', message)
        self.assertEqual(before, self.state())

    def test_huge_quantity_refused_with_clear_message_everywhere(self):
        for qty in ('1e9', '100000000', '1e30'):
            before = self.state()
            self.assertCapacityRefusal(self.sale(qty), before)
            self.assertCapacityRefusal(self.pos(qty), before)
            self.assertCapacityRefusal(self.purchase(qty), before)

    def test_huge_line_total_refused(self):
        before = self.state()
        self.assertCapacityRefusal(self.sale('2', price='900000000000'), before)
        self.assertCapacityRefusal(self.purchase('2', cost='900000000000'), before)

    def test_large_but_valid_quantity_reaches_the_stock_check(self):
        before = self.state()
        resp = self.sale('1000000')   # ضمن السعة، أكبر من المتاح (50)
        self.assertEqual(resp.status_code, 400)
        self.assertNotIn('الحد الذي يقبله النظام', resp.json()['message'])
        self.assertEqual(before, self.state())
