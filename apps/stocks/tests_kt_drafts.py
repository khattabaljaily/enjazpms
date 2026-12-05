"""
اختبار خطاب 2026-12-05 — KT-25: مسودة الجرد تقبل عدّاً سالباً، وتتجاهل النص بصمت، و1e20 يعطي خطأ 500؛ ومسودة الإتلاف
تقبل كمية أكبر من المتاح. التأكيد كان يرفضها، لكن المستخدم لا يعرف الخطأ إلا عنده. الآن يُرفض عند الحفظ برسالة.
فشل قبل الإصلاح.
"""
import json
from decimal import Decimal

from django.urls import reverse

from apps.core.test_utils import TenantTestCase, make_item
from apps.stocks.models import StockDestruction, StockDestructionLine, Stocktake


class DraftInputTests(TenantTestCase):
    subscription_plan = 'pro'

    def setUp(self):
        super().setUp()
        self.item = make_item(self.tenant, name='صنف المسودة', cost_price='5', selling_price='10')
        self.set_quantity(self.item, self.default_stock, 50)
        self.client.raise_request_exception = False

    def js(self, url, body):
        return self.client.post(url, json.dumps(body), content_type='application/json')

    def test_stocktake_counts_are_checked_when_saved(self):
        self.js(reverse('stocks:stocktake_create'), {'stock_id': self.default_stock.pk, 'stocktake_date': '2026-12-05'})
        st = Stocktake.objects.filter(tenant=self.tenant).latest('pk')
        line = st.lines.get(item=self.item)
        url = reverse('stocks:stocktake_save_counts', args=[st.pk])
        for bad in ('-5', 'abc', '1e20', 'NaN'):
            resp = self.js(url, {'counts': {str(line.pk): bad}})
            self.assertEqual(resp.status_code, 400, (bad, resp.content[:200]))
            self.assertIn('صنف المسودة', resp.json()['message'])
            line.refresh_from_db()
            self.assertNotEqual(line.counted_quantity, Decimal('-5'))
        self.assertEqual(self.js(url, {'counts': {str(line.pk): '40'}}).status_code, 200)
        line.refresh_from_db()
        self.assertEqual(line.counted_quantity, Decimal('40'))

    def test_destruction_cannot_exceed_available_in_the_draft(self):
        self.js(reverse('stocks:destruction_create'), {'stock_id': self.default_stock.pk, 'destruction_date': '2026-12-05',
                                                       'reason': 'expired', 'witness_name': 'kt'})
        de = StockDestruction.objects.filter(tenant=self.tenant).latest('pk')
        url = reverse('stocks:destruction_add_line', args=[de.pk])
        resp = self.js(url, {'item_id': self.item.pk, 'quantity': '9999'})
        self.assertEqual(resp.status_code, 400)
        self.assertIn('المتاح', resp.json()['message'])
        self.assertEqual(self.js(url, {'item_id': self.item.pk, 'quantity': '30'}).status_code, 200)
        # المجموع في المسودة لا يتجاوز المتاح أيضاً: 30 + 30 > 50
        self.assertEqual(self.js(url, {'item_id': self.item.pk, 'quantity': '30'}).status_code, 400)
        self.assertEqual(StockDestructionLine.objects.filter(destruction=de).count(), 1)
        for bad in ('NaN', 'Infinity', '-1', 'abc'):
            self.assertEqual(self.js(url, {'item_id': self.item.pk, 'quantity': bad}).status_code, 400, bad)


class QuantityGuardsReviewerTests(TenantTestCase):
    """المراجع الثاني (B4): كمية «NaN» في بند تحويل مخزني كانت تعطي خطأ 500؛ وأمر تصنيع بكمية سالبة كان يزيد المكوّنات
    وينقص المنتج النهائي (enjazpms). فشل قبل الإصلاح."""
    subscription_plan = 'pro'
    version_type = 'multi_stock'

    def setUp(self):
        super().setUp()
        from apps.core.test_utils import make_stock
        self.item = make_item(self.tenant, name='صنف الحرس', cost_price='5', selling_price='10')
        self.set_quantity(self.item, self.default_stock, 50)
        self.other = make_stock(self.tenant, name='مخزن ثانٍ')
        self.client.raise_request_exception = False

    def test_transfer_with_nan_quantity_is_400_and_saves_nothing(self):
        from apps.stocks.models import StockTransfer
        resp = self.client.post(reverse('stocks:transfer_create'), json.dumps({
            'from_stock': self.default_stock.pk, 'to_stock': self.other.pk, 'transfer_date': '2026-12-05',
            'lines': [{'item_id': self.item.pk, 'quantity': 'NaN'}]}), content_type='application/json')
        self.assertEqual(resp.status_code, 400, resp.content[:200])
        self.assertFalse(StockTransfer.objects.filter(tenant=self.tenant).exists())

    def test_manufacturing_order_refuses_non_positive_quantity(self):
        try:
            from apps.items.models import BOMRecipe
        except ImportError:
            self.skipTest('لا تصنيع في هذا النظام')
        from apps.stocks.models import ManufacturingOrder
        from apps.stocks.services import confirm_manufacturing_order
        recipe = BOMRecipe.objects.create(tenant=self.tenant, item=self.item)
        order = ManufacturingOrder.objects.create(tenant=self.tenant, recipe=recipe, stock=self.default_stock,
                                                  quantity=Decimal('-5'), order_date='2026-12-05')
        with self.assertRaises(ValueError):
            confirm_manufacturing_order(order)
